"""Tests for F2 offline futures historical importer, rollover derivation, and CLI (AC-01..AC-05)."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from app.futures.offline_import import (
    MAX_WEB_UPLOAD_BYTES,
    OfflineImportValidationError,
    PayloadTooLargeError,
    apply_import,
    derive_rollover_from_daily,
    inspect_file,
    resolve_token_path,
    stage_upload,
)
from app.futures.offline_import import (
    main as cli_main,
)
from app.repository import DataStore, KlineRepository


def _make_repo(tmp_path: Path) -> KlineRepository:
    return KlineRepository(DataStore(data_dir=tmp_path))


def test_ac01_inspect_symbol_tz_night_session_and_decade_boundary(tmp_path: Path):
    repo = _make_repo(tmp_path / "data")
    csv_path = tmp_path / "sample_5m.csv"
    csv_path.write_text(
        "instrument_id,datetime,open,high,low,close,vol\n"
        "SHFE.rb2610,2026-10-09 21:05:00,3500,3510,3495,3505,120\n"
        "SHFE.rb2610,2026-10-09 21:10:00,3505,3515,3500,3512,130\n"
        "CZCE.MA609,2026-10-12T01:05:00Z,2500,2510,2490,2505,80\n"
        "CZCE.MA609,2026-10-12T01:10:00Z,2505,2512,2500,2510,90\n",
        encoding="utf-8",
    )

    rep = inspect_file(
        csv_path,
        dataset_type="minute",
        period="5m",
        preset="auto",
        repo=repo,
    )
    assert rep["can_apply"] is True
    assert rep["errors"] == []
    assert rep["tz_converted_count"] == 2
    assert any("北京时间" in w for w in rep["warnings"])
    assert rep["symbols"] == ["MA2609.CZCE", "RB2610.SHFE"]
    assert rep["date_range"] == ["2026-10-12", "2026-10-12"]
    # Verify normalized preview rows
    rb_row = next(r for r in rep["preview_rows"] if r["symbol"] == "RB2610.SHFE")
    ma_row = next(r for r in rep["preview_rows"] if r["symbol"] == "MA2609.CZCE")
    assert rb_row["trading_date"] == "2026-10-12"
    assert ma_row["datetime"] == "2026-10-12T09:05:00"
    # Read-only inspect writes nothing to formal storage
    assert repo.get_futures_minute(date(2026, 10, 12), period="5m").is_empty()

    # CZCE 3-digit contract decade boundary: 2016 vs 2026 in same daily file
    decade_csv = tmp_path / "czce_decade.csv"
    decade_csv.write_text(
        "symbol,date,open,high,low,close,volume\n"
        "CZCE.MA609,2016-05-10,2000,2020,1990,2010,500\n"
        "CZCE.MA609,2026-05-10,2500,2520,2490,2510,600\n",
        encoding="utf-8",
    )
    d_rep = inspect_file(decade_csv, dataset_type="daily", repo=repo)
    assert d_rep["can_apply"] is True
    assert d_rep["symbols"] == ["MA1609.CZCE", "MA2609.CZCE"]


def test_ac02_bad_rows_and_period_mismatch_block_without_corrupting_partition(tmp_path: Path):
    repo = _make_repo(tmp_path / "data")
    # Seed valid existing 1m partition
    good_csv = tmp_path / "good_1m.csv"
    good_csv.write_text(
        "symbol,datetime,open,high,low,close,volume\n"
        "RB2610.SHFE,2026-10-12 09:01:00,3500,3505,3498,3502,100\n"
        "RB2610.SHFE,2026-10-12 09:02:00,3502,3506,3500,3504,110\n"
        "RB2610.SHFE,2026-10-12 09:03:00,3504,3508,3501,3507,120\n"
        "RB2610.SHFE,2026-10-12 09:04:00,3507,3510,3505,3509,130\n",
        encoding="utf-8",
    )
    apply_import(repo, local_path=good_csv, dataset_type="minute", period="1m")
    part_file = (
        repo.store.data_dir
        / "kline_futures_minute"
        / "period=1m"
        / "date=2026-10-12"
        / "part.parquet"
    )
    hash_before = hashlib.sha256(part_file.read_bytes()).hexdigest()

    # 1) Bad symbol + Saturday daytime + negative volume + OHLC inversion
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text(
        "symbol,datetime,open,high,low,close,volume\n"
        "XX2610,2026-10-12 09:05:00,3500,3510,3495,3505,100\n"
        "RB2610.SHFE,2026-10-10 10:00:00,3500,3510,3495,3505,100\n"
        "RB2610.SHFE,2026-10-12 09:06:00,3500,3510,3495,3505,-5\n"
        "RB2610.SHFE,2026-10-12 09:07:00,3500,3490,3510,3505,100\n",
        encoding="utf-8",
    )
    token, staged = stage_upload(repo.store.data_dir, "bad.csv", bad_csv.read_bytes())
    rep = inspect_file(staged, dataset_type="minute", period="1m", repo=repo, import_token=token)
    assert rep["can_apply"] is False
    assert len(rep["errors"]) == 4

    with pytest.raises(OfflineImportValidationError) as exc_info:
        apply_import(repo, import_token=token, dataset_type="minute", period="1m")
    assert len(exc_info.value.errors) == 4
    # Partition byte-for-byte unchanged
    assert hashlib.sha256(part_file.read_bytes()).hexdigest() == hash_before
    # Token is preserved after Pass 1 failure so user can adjust mapping and retry
    resolved_path, _ = resolve_token_path(repo.store.data_dir, token)
    assert resolved_path.is_file()

    # 2) Period mismatch: 15m data imported as 1m -> blocked
    m15_csv = tmp_path / "m15.csv"
    m15_csv.write_text(
        "symbol,datetime,open,high,low,close,volume\n"
        "RB2610.SHFE,2026-10-12 09:00:00,3500,3510,3495,3505,100\n"
        "RB2610.SHFE,2026-10-12 09:15:00,3505,3515,3500,3510,100\n"
        "RB2610.SHFE,2026-10-12 09:30:00,3510,3520,3505,3515,100\n"
        "RB2610.SHFE,2026-10-12 09:45:00,3515,3525,3510,3520,100\n",
        encoding="utf-8",
    )
    rep_mismatch = inspect_file(m15_csv, dataset_type="minute", period="1m", repo=repo)
    assert rep_mismatch["can_apply"] is False
    assert any(e["field"] == "period" for e in rep_mismatch["errors"])

    # 3) Period mismatch: 1m data imported as 15m -> blocked
    rep_finer = inspect_file(good_csv, dataset_type="minute", period="15m", repo=repo)
    assert rep_finer["can_apply"] is False
    assert any(e["field"] == "period" for e in rep_finer["errors"])

    # 4) Valid 30m data WITH China futures 10:15 truncated 15m bar -> ALLOWED (P0-1 regression)
    m30_trunc_csv = tmp_path / "m30_trunc.csv"
    m30_trunc_csv.write_text(
        "symbol,datetime,open,high,low,close,volume\n"
        "RB2610.SHFE,2026-10-12 09:00:00,3500,3510,3495,3505,100\n"
        "RB2610.SHFE,2026-10-12 09:30:00,3505,3515,3500,3510,100\n"
        "RB2610.SHFE,2026-10-12 10:00:00,3510,3520,3505,3515,100\n"
        "RB2610.SHFE,2026-10-12 10:15:00,3515,3520,3510,3518,50\n"
        "RB2610.SHFE,2026-10-12 10:30:00,3518,3525,3512,3522,100\n"
        "RB2610.SHFE,2026-10-12 11:00:00,3522,3530,3518,3528,100\n"
        "RB2610.SHFE,2026-10-12 13:30:00,3528,3535,3525,3530,100\n"
        "RB2610.SHFE,2026-10-12 14:00:00,3530,3540,3528,3535,100\n"
        "RB2610.SHFE,2026-10-12 14:30:00,3535,3545,3530,3540,100\n",
        encoding="utf-8",
    )
    rep_30m = inspect_file(m30_trunc_csv, dataset_type="minute", period="30m", repo=repo)
    assert rep_30m["can_apply"] is True


def test_ac03_and_ac04_idempotency_conflict_policy_and_cli_parity(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    daily_csv = tmp_path / "daily.csv"
    daily_csv.write_text(
        "symbol,date,open,high,low,close,volume,open_interest,settlement_price\n"
        "SHFE.rb2610,2026-10-12,3500,3520,3490,3510,1000,50000,3508\n",
        encoding="utf-8",
    )
    # CLI dry-run
    rc = cli_main(["--type", "daily", "--dry-run", "--data-dir", str(data_dir), str(daily_csv)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["dry_run"] is True

    # CLI apply
    rc2 = cli_main(["--type", "daily", "--data-dir", str(data_dir), str(daily_csv)])
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["results"][0]["inserted"] == 1

    # Re-apply with fill_missing -> skipped=1
    rc3 = cli_main(
        ["--type", "daily", "--conflict", "fill_missing", "--data-dir", str(data_dir), str(daily_csv)]
    )
    assert rc3 == 0
    out3 = json.loads(capsys.readouterr().out)
    assert out3["results"][0]["skipped"] == 1

    # Invalid file -> non-zero exit code
    bad_csv = tmp_path / "bad_daily.csv"
    bad_csv.write_text("symbol,date,open,high,low,close,volume\nBAD,2026-10-12,1,2,1,1,1\n", encoding="utf-8")
    rc4 = cli_main(["--type", "daily", "--data-dir", str(data_dir), str(bad_csv)])
    assert rc4 == 1
    capsys.readouterr()


def test_ac05_derive_rollover_from_daily_confirm_days_and_volume_fallback(tmp_path: Path):
    repo = _make_repo(tmp_path / "data")
    # Seed an existing rollover for another product to verify non-destructive merge
    repo.upsert_futures_rollover(
        pl.DataFrame(
            {
                "main_symbol": ["CU888.SHFE"],
                "trade_date": [date(2026, 7, 1)],
                "from_symbol": ["CU2608.SHFE"],
                "to_symbol": ["CU2609.SHFE"],
                "roll_gap": [100.0],
                "roll_ratio": [1.001],
                "source": ["import"],
            }
        )
    )

    # RB has open_interest; day2 single-day spike should NOT trigger; day4+day5 confirm_days=2 triggers on day5
    days = [
        date(2026, 8, 3),
        date(2026, 8, 4),
        date(2026, 8, 5),
        date(2026, 8, 6),
        date(2026, 8, 7),
    ]
    rows = [
        # RB2610 vs RB2701 (with open_interest)
        ("RB2610.SHFE", days[0], 3500.0, 1000.0, 50000.0),
        ("RB2701.SHFE", days[0], 3550.0, 400.0, 30000.0),
        ("RB2610.SHFE", days[1], 3510.0, 1000.0, 45000.0),
        ("RB2701.SHFE", days[1], 3560.0, 900.0, 46000.0),  # 1-day spike only
        ("RB2610.SHFE", days[2], 3505.0, 1000.0, 47000.0),
        ("RB2701.SHFE", days[2], 3555.0, 800.0, 44000.0),  # reverts
        ("RB2610.SHFE", days[3], 3500.0, 900.0, 40000.0),
        ("RB2701.SHFE", days[3], 3560.0, 1100.0, 48000.0),  # day 1 of lead
        ("RB2610.SHFE", days[4], 3495.0, 800.0, 35000.0),
        ("RB2701.SHFE", days[4], 3565.0, 1300.0, 52000.0),  # day 2 -> confirmed!
        # MA2609 vs MA2701 (open_interest all None -> falls back to volume)
        ("MA2609.CZCE", days[0], 2500.0, 5000.0, None),
        ("MA2701.CZCE", days[0], 2520.0, 2000.0, None),
        ("MA2609.CZCE", days[3], 2510.0, 3000.0, None),
        ("MA2701.CZCE", days[3], 2530.0, 4000.0, None),
        ("MA2609.CZCE", days[4], 2515.0, 2500.0, None),
        ("MA2701.CZCE", days[4], 2540.0, 5000.0, None),
    ]
    daily_df = pl.DataFrame(
        [
            {
                "symbol": sym,
                "date": d,
                "open": c,
                "high": c + 10.0,
                "low": c - 10.0,
                "close": c,
                "volume": vol,
                "open_interest": oi,
            }
            for sym, d, c, vol, oi in rows
        ]
    )
    repo.upsert_futures_daily(daily_df)

    res = derive_rollover_from_daily(repo, confirm_days=2)
    assert res["products_processed"] == 2
    assert res["events_written"] == 2
    assert any("MA888.CZCE" in w and "成交量" in w for w in res["warnings"])

    rb_roll = repo.get_futures_rollover("RB888.SHFE")
    assert rb_roll.height == 1
    assert rb_roll["trade_date"][0] == days[4]
    assert rb_roll["from_symbol"][0] == "RB2610.SHFE"
    assert rb_roll["to_symbol"][0] == "RB2701.SHFE"
    assert rb_roll["source"][0] == "derived"
    assert rb_roll["roll_gap"][0] == pytest.approx(60.0)  # prior day overlap: 3560 - 3500

    # Existing CU888.SHFE untouched
    assert repo.get_futures_rollover("CU888.SHFE").height == 1


def test_security_token_traversal_and_size_limit(tmp_path: Path):
    with pytest.raises(ValueError, match="无效的 import_token"):
        resolve_token_path(tmp_path, "../secrets")
    with pytest.raises(PayloadTooLargeError):
        stage_upload(tmp_path, "huge.csv", b"a" * (MAX_WEB_UPLOAD_BYTES + 1))
    with pytest.raises(ValueError, match="不支持的文件格式"):
        stage_upload(tmp_path, "bad.exe", b"abc")
