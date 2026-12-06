"""Tests for F2 multi-period futures minute partitions, upsert stats, and legacy 1m migration."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import polars as pl
import pytest

from app.parquet import FUTURES_MINUTE_STORAGE_SCHEMA
from app.repository import DataStore, KlineRepository


def _make_repo(tmp_path: Path) -> KlineRepository:
    store = DataStore(data_dir=tmp_path)
    return KlineRepository(store)


def _minute_df(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows).select(
        [
            pl.col(c).cast(dtype) if c in rows[0] else pl.lit(None, dtype=dtype).alias(c)
            for c, dtype in FUTURES_MINUTE_STORAGE_SCHEMA.items()
        ]
    )


def test_multiperiod_isolation_and_duckdb_period_column(tmp_path: Path):
    repo = _make_repo(tmp_path)
    td = date(2026, 10, 12)
    df_1m = _minute_df(
        [
            {
                "symbol": "RB2610.SHFE",
                "datetime": datetime(2026, 10, 12, 9, 1),
                "trading_date": td,
                "open": 3500.0,
                "high": 3510.0,
                "low": 3495.0,
                "close": 3505.0,
                "volume": 100.0,
            }
        ]
    )
    df_15m = _minute_df(
        [
            {
                "symbol": "RB2610.SHFE",
                "datetime": datetime(2026, 10, 12, 9, 15),
                "trading_date": td,
                "open": 3500.0,
                "high": 3520.0,
                "low": 3490.0,
                "close": 3518.0,
                "volume": 1500.0,
            }
        ]
    )

    s1 = repo.upsert_futures_minute(df_1m, period="1m")
    s15 = repo.upsert_futures_minute(df_15m, period="15m")

    assert s1.inserted == 1 and s1.overwritten == 0 and s1.skipped == 0
    assert s1.partitions == ("period=1m/date=2026-10-12",)
    assert s15.partitions == ("period=15m/date=2026-10-12",)

    # Isolated reads
    out_1m = repo.get_futures_minute(td, period="1m")
    out_15m = repo.get_futures_minute(td, period="15m")
    out_5m = repo.get_futures_minute(td, period="5m")
    assert out_1m.height == 1 and out_1m["close"][0] == 3505.0
    assert out_15m.height == 1 and out_15m["close"][0] == 3518.0
    assert out_5m.is_empty()

    # Range reads isolated by period
    assert repo.get_futures_minute_range(td, td, period="1m").height == 1
    assert repo.get_futures_minute_range(td, td, period="15m").height == 1
    assert repo.get_futures_minute_range(td, td, period="30m").is_empty()

    # DuckDB view exposes hive partition column 'period'
    rows = repo.store.db.execute(
        "SELECT period, count(*) FROM kline_futures_minute GROUP BY period ORDER BY period"
    ).fetchall()
    assert rows == [("15m", 1), ("1m", 1)]

    with pytest.raises(ValueError, match="Unsupported futures minute period"):
        repo.get_futures_minute(td, period="3m")


def test_legacy_f1_1m_read_fallback_and_seamless_migration_merge(tmp_path: Path):
    repo = _make_repo(tmp_path)
    td = date(2026, 10, 12)
    # Simulate F1 legacy partition file directly under kline_futures_minute/date=YYYY-MM-DD/part.parquet
    legacy_dir = tmp_path / "kline_futures_minute" / f"date={td.isoformat()}"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_file = legacy_dir / "part.parquet"
    legacy_df = _minute_df(
        [
            {
                "symbol": "AU2606.SHFE",
                "datetime": datetime(2026, 10, 12, 9, 1),
                "trading_date": td,
                "open": 580.0,
                "high": 581.0,
                "low": 579.0,
                "close": 580.5,
                "volume": 50.0,
            }
        ]
    )
    legacy_df.write_parquet(legacy_file)

    # Read 1m falls back to legacy; 15m does NOT read legacy
    assert repo.get_futures_minute(td, period="1m").height == 1
    assert repo.get_futures_minute_range(td, td, period="1m").height == 1
    assert repo.get_futures_minute(td, period="15m").is_empty()
    assert repo.get_futures_minute_range(td, td, period="15m").is_empty()

    # Writing new 1m symbol on same day migrates legacy row + merges new row + removes legacy file
    new_df = _minute_df(
        [
            {
                "symbol": "RB2610.SHFE",
                "datetime": datetime(2026, 10, 12, 9, 1),
                "trading_date": td,
                "open": 3500.0,
                "high": 3505.0,
                "low": 3498.0,
                "close": 3502.0,
                "volume": 200.0,
            }
        ]
    )
    stats = repo.upsert_futures_minute(new_df, period="1m", conflict_policy="overwrite")
    assert stats.inserted == 1 and stats.overwritten == 0
    assert not legacy_file.exists()
    modern_file = tmp_path / "kline_futures_minute" / "period=1m" / f"date={td.isoformat()}" / "part.parquet"
    assert modern_file.exists()

    merged = repo.get_futures_minute(td, period="1m")
    assert sorted(merged["symbol"].to_list()) == ["AU2606.SHFE", "RB2610.SHFE"]


def test_upsert_conflict_policies_daily_minute_rollover(tmp_path: Path):
    repo = _make_repo(tmp_path)
    d1 = date(2026, 10, 12)
    base_daily = pl.DataFrame(
        {
            "symbol": ["RB2610.SHFE", "RB2701.SHFE"],
            "date": [d1, d1],
            "open": [3500.0, 3550.0],
            "high": [3520.0, 3570.0],
            "low": [3490.0, 3540.0],
            "close": [3510.0, 3560.0],
            "volume": [1000.0, 800.0],
        }
    )
    s1 = repo.upsert_futures_daily(base_daily, conflict_policy="overwrite")
    assert (s1.inserted, s1.overwritten, s1.skipped) == (2, 0, 0)

    # fill_missing skips overlapping key, inserts new key
    incoming_daily = pl.DataFrame(
        {
            "symbol": ["RB2610.SHFE", "MA2609.CZCE"],
            "date": [d1, d1],
            "open": [9999.0, 2500.0],
            "high": [9999.0, 2520.0],
            "low": [9999.0, 2490.0],
            "close": [9999.0, 2510.0],
            "volume": [9999.0, 600.0],
        }
    )
    s2 = repo.upsert_futures_daily(incoming_daily, conflict_policy="fill_missing")
    assert (s2.inserted, s2.overwritten, s2.skipped) == (1, 0, 1)
    daily_now = repo.get_futures_daily()
    assert daily_now.height == 3
    assert daily_now.filter(pl.col("symbol") == "RB2610.SHFE")["close"][0] == 3510.0

    # overwrite updates overlapping key, preserves non-overlapping
    s3 = repo.upsert_futures_daily(incoming_daily, conflict_policy="overwrite")
    assert (s3.inserted, s3.overwritten, s3.skipped) == (0, 2, 0)
    daily_after = repo.get_futures_daily()
    assert daily_after.height == 3
    assert daily_after.filter(pl.col("symbol") == "RB2610.SHFE")["close"][0] == 9999.0

    # rollover merges across products without wiping existing products
    r1 = pl.DataFrame(
        {
            "main_symbol": ["RB888.SHFE"],
            "trade_date": [date(2026, 8, 1)],
            "from_symbol": ["RB2610.SHFE"],
            "to_symbol": ["RB2701.SHFE"],
            "roll_gap": [50.0],
            "roll_ratio": [1.014],
            "source": ["import"],
        }
    )
    r2 = pl.DataFrame(
        {
            "main_symbol": ["MA888.CZCE"],
            "trade_date": [date(2026, 8, 2)],
            "from_symbol": ["MA2609.CZCE"],
            "to_symbol": ["MA2701.CZCE"],
            "roll_gap": [20.0],
            "roll_ratio": [1.008],
            "source": ["derived"],
        }
    )
    rs1 = repo.upsert_futures_rollover(r1, conflict_policy="overwrite")
    rs2 = repo.upsert_futures_rollover(r2, conflict_policy="overwrite")
    assert rs1.inserted == 1 and rs2.inserted == 1
    all_roll = repo.get_futures_rollover()
    assert sorted(all_roll["main_symbol"].to_list()) == ["MA888.CZCE", "RB888.SHFE"]
