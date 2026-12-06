"""Tests for China futures sync (zero cross-source fallback) and /api/futures endpoints (AC-04, AC-08)."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import polars as pl
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import futures as futures_api
from app.api.auth import require_management
from app.data_providers import capabilities
from app.data_providers import custom as custom_sources
from app.data_providers.base import ProviderRequestError
from app.repository import DataStore, KlineRepository
from app.services import preferences


def _make_client(tmp_path: Path, *, allow_manage: bool = True) -> tuple[TestClient, KlineRepository]:
    repo = KlineRepository(DataStore(data_dir=tmp_path))
    app = FastAPI()
    app.state.repo = repo
    if allow_manage:
        app.dependency_overrides[require_management] = lambda: None
    app.include_router(futures_api.router)
    return TestClient(app), repo


def test_ac08_futures_sync_strict_no_cross_source_fallback(monkeypatch, tmp_path: Path):
    client, _repo = _make_client(tmp_path)
    tq_calls = 0
    ak_calls = 0

    class FakeAk:
        config = SimpleNamespace(datasets={"futures_daily": {}})

        def get_futures_daily(self, symbols, start_date=None, end_date=None):
            nonlocal ak_calls
            ak_calls += 1
            raise ProviderRequestError("akshare network error")

    class FakeTq:
        config = SimpleNamespace(datasets={"futures_daily": {}, "futures_instruments": {}})

        def get_futures_daily(self, symbols, start_date=None, end_date=None):
            nonlocal tq_calls
            tq_calls += 1
            return pl.DataFrame()

    providers = {"akshare_futures": FakeAk(), "tqsdk": FakeTq()}
    monkeypatch.setattr(custom_sources, "provider_has_dataset", lambda n, ds: n in providers and ds in providers[n].config.datasets)
    monkeypatch.setattr(custom_sources, "get_provider", lambda n: providers[n])

    # Case 1: unconfigured ("") -> 400 and 0 provider calls
    monkeypatch.setattr(capabilities, "capability_gate", lambda cap: (False, "期货日K ← 未配置"))
    monkeypatch.setattr(preferences, "get_futures_daily_provider", lambda: "")
    r_unconf = client.post("/api/futures/sync", json={"sync_type": "daily", "symbols": ["RB888.SHFE"]})
    assert r_unconf.status_code == 400
    assert ak_calls == 0 and tq_calls == 0

    # Case 2: routed to akshare_futures -> fails with 502, MUST NOT fall back to tqsdk
    monkeypatch.setattr(capabilities, "capability_gate", lambda cap: (True, "期货日K ← akshare_futures"))
    monkeypatch.setattr(preferences, "get_futures_daily_provider", lambda: "akshare_futures")
    r_fail = client.post("/api/futures/sync", json={"sync_type": "daily", "symbols": ["RB888.SHFE"]})
    assert r_fail.status_code == 502
    assert ak_calls == 1
    assert tq_calls == 0


def test_futures_sync_filters_expired_contracts_by_default(monkeypatch, tmp_path: Path):
    client, repo = _make_client(tmp_path)
    seen_symbols: list[list[str]] = []

    class OkAk:
        config = SimpleNamespace(datasets={"futures_daily": {}})

        def get_futures_daily(self, symbols, start_date=None, end_date=None):
            seen_symbols.append(list(symbols))
            return pl.DataFrame(
                {
                    "symbol": [symbols[0]],
                    "date": [date(2026, 10, 12)],
                    "open": [3500.0],
                    "high": [3520.0],
                    "low": [3490.0],
                    "close": [3510.0],
                    "volume": [1000.0],
                }
            )

    monkeypatch.setattr(capabilities, "capability_gate", lambda cap: (True, "ok"))
    monkeypatch.setattr(preferences, "get_futures_daily_provider", lambda: "akshare_futures")
    monkeypatch.setattr(custom_sources, "provider_has_dataset", lambda n, ds: True)
    monkeypatch.setattr(custom_sources, "get_provider", lambda n: OkAk())

    # Empty instruments -> 400 guidance
    r_empty = client.post("/api/futures/sync", json={"sync_type": "daily"})
    assert r_empty.status_code == 400

    # Seed one expired and one active instrument
    repo.save_futures_instruments(
        pl.DataFrame(
            {
                "symbol": ["RB2001.SHFE", "RB2701.SHFE"],
                "exchange": ["SHFE", "SHFE"],
                "product_id": ["RB", "RB"],
                "contract_type": ["contract", "contract"],
                "expire_date": [date(2020, 1, 15), date.today() + timedelta(days=365)],
            }
        )
    )
    r_ok = client.post("/api/futures/sync", json={"sync_type": "daily"})
    assert r_ok.status_code == 200
    assert seen_symbols == [["RB2701.SHFE"]]


def test_futures_api_import_derive_query_and_auth_boundary(tmp_path: Path):
    # Without management permission: write endpoints return 403, read endpoints return 200
    unauth_client, _ = _make_client(tmp_path / "unauth", allow_manage=False)
    assert unauth_client.get("/api/futures/instruments").status_code == 200
    assert unauth_client.get("/api/futures/rollover").status_code == 200
    assert unauth_client.post("/api/futures/sync", json={"sync_type": "instruments"}).status_code == 403
    assert unauth_client.post("/api/futures/rollover/derive", json={}).status_code == 403

    # Authorized client full import + derive + query flow
    client, _ = _make_client(tmp_path / "auth", allow_manage=True)
    csv_bytes = (
        b"symbol,date,open,high,low,close,volume,open_interest\n"
        b"SHFE.rb2610,2026-08-03,3500,3520,3490,3510,1000,50000\n"
        b"SHFE.rb2701,2026-08-03,3550,3570,3540,3560,400,30000\n"
        b"SHFE.rb2610,2026-08-04,3500,3520,3490,3505,900,40000\n"
        b"SHFE.rb2701,2026-08-04,3550,3570,3540,3565,1100,48000\n"
        b"SHFE.rb2610,2026-08-05,3490,3510,3480,3500,800,35000\n"
        b"SHFE.rb2701,2026-08-05,3560,3580,3550,3570,1200,52000\n"
    )

    r_insp = client.post(
        "/api/futures/import/inspect",
        data={"dataset_type": "daily", "preset": "auto"},
        files={"file": ("rb_daily.csv", csv_bytes, "text/csv")},
    )
    assert r_insp.status_code == 200
    insp = r_insp.json()
    assert insp["can_apply"] is True
    assert insp["import_token"]

    r_app = client.post(
        "/api/futures/import/apply",
        json={
            "import_token": insp["import_token"],
            "dataset_type": "daily",
            "column_map": insp["column_map"],
            "conflict_policy": "overwrite",
        },
    )
    assert r_app.status_code == 200
    assert r_app.json()["inserted"] == 6

    r_drv = client.post("/api/futures/rollover/derive", json={"confirm_days": 2})
    assert r_drv.status_code == 200
    assert r_drv.json()["events_written"] == 1

    r_roll = client.get("/api/futures/rollover", params={"main_symbol": "RB888.SHFE"})
    assert r_roll.status_code == 200
    assert r_roll.json()["total"] == 1
    assert r_roll.json()["items"][0]["source"] == "derived"


def test_futures_minute_sync_preserves_friday_night_for_monday_trading_date(monkeypatch, tmp_path: Path):
    client, repo = _make_client(tmp_path)
    seen_window: list[tuple[datetime | None, datetime | None]] = []

    class FakeMinTq:
        config = SimpleNamespace(datasets={"futures_minute": {}})

        def get_futures_minute(self, symbols, start_dt=None, end_dt=None, *, period="1m"):
            seen_window.append((start_dt, end_dt))
            all_rows = pl.DataFrame(
                {
                    "symbol": [symbols[0], symbols[0], symbols[0]],
                    "datetime": [
                        datetime(2026, 10, 9, 21, 5),   # Friday night -> Monday 2026-10-12
                        datetime(2026, 10, 12, 9, 5),   # Monday day -> Monday 2026-10-12
                        datetime(2026, 10, 12, 21, 5),  # Monday night -> Tuesday 2026-10-13
                    ],
                    "trading_date": [
                        date(2026, 10, 12),
                        date(2026, 10, 12),
                        date(2026, 10, 13),
                    ],
                    "open": [3500.0, 3510.0, 3520.0],
                    "high": [3510.0, 3520.0, 3530.0],
                    "low": [3495.0, 3505.0, 3515.0],
                    "close": [3505.0, 3515.0, 3525.0],
                    "volume": [100.0, 200.0, 150.0],
                }
            )
            if start_dt is not None:
                all_rows = all_rows.filter(pl.col("datetime") >= start_dt)
            if end_dt is not None:
                all_rows = all_rows.filter(pl.col("datetime") <= end_dt)
            return all_rows

    monkeypatch.setattr(capabilities, "capability_gate", lambda cap: (True, "ok"))
    monkeypatch.setattr(preferences, "get_futures_minute_provider", lambda: "tqsdk")
    monkeypatch.setattr(custom_sources, "provider_has_dataset", lambda n, ds: True)
    monkeypatch.setattr(custom_sources, "get_provider", lambda n: FakeMinTq())

    resp = client.post(
        "/api/futures/sync",
        json={
            "sync_type": "minute",
            "symbols": ["RB2610.SHFE"],
            "start_date": "2026-10-12",
            "end_date": "2026-10-12",
            "period": "5m",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["rows_written"] == 2
    assert seen_window[0][0] is not None and seen_window[0][0] <= datetime(2026, 10, 9, 21, 5)
    stored_mon = repo.get_futures_minute(date(2026, 10, 12), period="5m")
    assert stored_mon["datetime"].to_list() == [
        datetime(2026, 10, 9, 21, 5),
        datetime(2026, 10, 12, 9, 5),
    ]
    stored_tue = repo.get_futures_minute(date(2026, 10, 13), period="5m")
    assert stored_tue.is_empty()
