"""API + Worker end-to-end tests for futures backtest, robust optimize, and WFO (AC-08, AC-10)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import backtest as backtest_api
from app.config import settings
from app.repository import DataStore, KlineRepository
from app.strategy.engine import StrategyEngine

_REQUIRED_MISSING_KEYS = {
    "invalid_symbols",
    "missing_specs",
    "missing_rollover",
    "missing_daily_bars",
    "missing_minute_bars",
    "suggestions",
}

_TEST_FUTURES_STRATEGY = '''"""Minimal custom futures strategy for API/worker E2E tests."""
import polars as pl

META = {
    "id": "test_api_futures_e2e",
    "name": "Test API Futures E2E",
    "description": "Minimal futures strategy for E2E API/worker tests",
    "asset_types": ["futures"],
    "timeframes": ["1d"],
    "params": [
        {"id": "n", "name": "N", "type": "int", "default": 5, "min": 2, "max": 20, "step": 1},
    ],
}

BASIC_FILTER = {}
ENTRY_SIGNALS = []
EXIT_SIGNALS = []
LOOKBACK_DAYS = 5


def filter_history(df: pl.DataFrame, params: dict) -> pl.DataFrame:
    return df.with_columns(
        pl.lit(False).alias("signal_entry_long"),
        pl.lit(False).alias("signal_exit_long"),
        pl.lit(False).alias("signal_entry_short"),
        pl.lit(False).alias("signal_exit_short"),
    )
'''


def _parse_sse_events(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    cur_event = "message"
    cur_data: list[str] = []
    for line in raw_text.splitlines():
        if line.startswith("event:"):
            cur_event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            cur_data.append(line.split(":", 1)[1].strip())
        elif not line.strip() and cur_data:
            payload = json.loads("\n".join(cur_data))
            events.append((cur_event, payload))
            cur_event = "message"
            cur_data = []
    if cur_data:
        events.append((cur_event, json.loads("\n".join(cur_data))))
    return events


@pytest.fixture()
def futures_api_client(tmp_path: Path, monkeypatch):
    """Real FastAPI TestClient wired to an isolated tmp_path data_dir with a custom futures strategy."""
    strat_dir = tmp_path / "strategies" / "custom"
    strat_dir.mkdir(parents=True, exist_ok=True)
    (strat_dir / "test_api_futures_e2e.py").write_text(_TEST_FUTURES_STRATEGY, encoding="utf-8")

    store = DataStore(tmp_path, defer_database=True)
    repo = KlineRepository(store)
    # Seed minimal instrument so RB999.SHFE triggers 999_index diagnostic cleanly
    repo.save_futures_instruments(
        pl.DataFrame(
            [
                {
                    "symbol": "RB999.SHFE",
                    "exchange": "SHFE",
                    "product_id": "RB",
                    "contract_type": "index",
                    "name": "RB999",
                    "multiplier": 10.0,
                    "price_tick": 1.0,
                    "margin_ratio": 0.10,
                    "limit_ratio": 0.08,
                    "session_profile": "NIGHT_2300",
                    "fee_type": "per_lot",
                    "open_fee": 5.0,
                    "close_fee": 5.0,
                    "close_today_fee": 15.0,
                    "listing_date": date(2025, 1, 1),
                    "expire_date": None,
                    "underlying_symbol": None,
                    "updated_at": 1,
                }
            ]
        )
    )

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "backtest_range_guard", False)
    backtest_api._running_jobs.clear()

    app = FastAPI()
    app.state.repo = repo
    app.state.strategy_engine = StrategyEngine(strategy_dirs=[strat_dir])
    app.include_router(backtest_api.router)
    client = TestClient(app, raise_server_exceptions=False)
    try:
        yield client
    finally:
        backtest_api._running_jobs.clear()
        store.close()


def test_api_futures_mode_full_rejected_with_http_400(futures_api_client: TestClient):
    """AC-10: mode='full' with asset_type='futures' returns HTTP 400 on all 4 backtest endpoints."""
    # 1) POST /api/backtest/strategy/run
    resp_run = futures_api_client.post(
        "/api/backtest/strategy/run",
        json={
            "strategy_id": "test_api_futures_e2e",
            "symbols": ["RB888.SHFE"],
            "start": "2026-01-05",
            "end": "2026-03-05",
            "asset_type": "futures",
            "mode": "full",
        },
    )
    assert resp_run.status_code == 400, resp_run.text
    assert "mode='position'" in str(resp_run.json()["detail"])

    # 2) GET /api/backtest/strategy/stream
    resp_stream = futures_api_client.get(
        "/api/backtest/strategy/stream",
        params={
            "strategy_id": "test_api_futures_e2e",
            "symbols": "RB888.SHFE",
            "start": "2026-01-05",
            "end": "2026-03-05",
            "asset_type": "futures",
            "mode": "full",
        },
    )
    assert resp_stream.status_code == 400, resp_stream.text
    assert "mode='position'" in str(resp_stream.json()["detail"])

    # 3) GET /api/backtest/optimize-robust/stream
    resp_opt = futures_api_client.get(
        "/api/backtest/optimize-robust/stream",
        params={
            "strategy_id": "test_api_futures_e2e",
            "symbols": "RB888.SHFE",
            "start": "2026-01-05",
            "end": "2026-06-30",
            "param_grid": json.dumps({"n": [5]}),
            "asset_type": "futures",
            "mode": "full",
        },
    )
    assert resp_opt.status_code == 400, resp_opt.text
    assert "mode='position'" in str(resp_opt.json()["detail"])

    # 4) GET /api/backtest/walkforward/stream
    resp_wf = futures_api_client.get(
        "/api/backtest/walkforward/stream",
        params={
            "strategy_id": "test_api_futures_e2e",
            "symbols": "RB888.SHFE",
            "start": "2026-01-05",
            "end": "2026-06-30",
            "param_grid": json.dumps({"n": [5]}),
            "asset_type": "futures",
            "mode": "full",
        },
    )
    assert resp_wf.status_code == 400, resp_wf.text
    assert "mode='position'" in str(resp_wf.json()["detail"])


def test_api_worker_run_and_streams_propagate_missing_data_without_traceback(
    futures_api_client: TestClient,
):
    """AC-08: Real worker subprocess propagates structured 6-key missing_data to HTTP 400
    (POST /strategy/run) and SSE event:error (strategy/optimize-robust/walkforward streams)
    without leaking Python tracebacks."""
    # 1) POST /api/backtest/strategy/run -> HTTP 400 with full 6-key missing_data
    resp_run = futures_api_client.post(
        "/api/backtest/strategy/run",
        json={
            "strategy_id": "test_api_futures_e2e",
            "symbols": ["RB999.SHFE"],
            "start": "2026-01-05",
            "end": "2026-03-05",
            "asset_type": "futures",
            "mode": "position",
        },
    )
    assert resp_run.status_code == 400, resp_run.text
    assert "Traceback" not in resp_run.text
    detail = resp_run.json()["detail"]
    assert isinstance(detail, dict)
    assert "missing_data" in detail
    md = detail["missing_data"]
    assert set(md.keys()) == _REQUIRED_MISSING_KEYS
    assert any(item["symbol"] == "RB999.SHFE" and item["reason"] == "999_index" for item in md["invalid_symbols"])

    # 2) GET /api/backtest/strategy/stream -> SSE event: error with missing_data
    resp_s = futures_api_client.get(
        "/api/backtest/strategy/stream",
        params={
            "strategy_id": "test_api_futures_e2e",
            "symbols": "RB999.SHFE",
            "start": "2026-01-05",
            "end": "2026-03-05",
            "asset_type": "futures",
            "mode": "position",
        },
    )
    assert resp_s.status_code == 200, resp_s.text
    assert "Traceback" not in resp_s.text
    err_events = [p for ev, p in _parse_sse_events(resp_s.text) if ev == "error"]
    assert len(err_events) == 1
    assert set(err_events[0]["missing_data"].keys()) == _REQUIRED_MISSING_KEYS
    assert any(
        item["symbol"] == "RB999.SHFE" and item["reason"] == "999_index"
        for item in err_events[0]["missing_data"]["invalid_symbols"]
    )

    # 3) GET /api/backtest/optimize-robust/stream -> SSE event: error with missing_data
    resp_opt = futures_api_client.get(
        "/api/backtest/optimize-robust/stream",
        params={
            "strategy_id": "test_api_futures_e2e",
            "symbols": "RB999.SHFE",
            "start": "2025-01-05",
            "end": "2026-06-30",
            "param_grid": json.dumps({"n": [5]}),
            "k_segments": 3,
            "asset_type": "futures",
            "mode": "position",
        },
    )
    assert resp_opt.status_code == 200, resp_opt.text
    assert "Traceback" not in resp_opt.text
    err_opt = [p for ev, p in _parse_sse_events(resp_opt.text) if ev == "error"]
    assert len(err_opt) == 1
    assert set(err_opt[0]["missing_data"].keys()) == _REQUIRED_MISSING_KEYS
    assert any(
        item["symbol"] == "RB999.SHFE" and item["reason"] == "999_index"
        for item in err_opt[0]["missing_data"]["invalid_symbols"]
    )

    # 4) GET /api/backtest/walkforward/stream -> SSE event: error with missing_data
    resp_wf = futures_api_client.get(
        "/api/backtest/walkforward/stream",
        params={
            "strategy_id": "test_api_futures_e2e",
            "symbols": "RB999.SHFE",
            "start": "2025-01-05",
            "end": "2026-06-30",
            "param_grid": json.dumps({"n": [5]}),
            "train_days": 90,
            "test_days": 30,
            "step_days": 30,
            "asset_type": "futures",
            "mode": "position",
        },
    )
    assert resp_wf.status_code == 200, resp_wf.text
    assert "Traceback" not in resp_wf.text
    err_wf = [p for ev, p in _parse_sse_events(resp_wf.text) if ev == "error"]
    assert len(err_wf) == 1
    assert set(err_wf[0]["missing_data"].keys()) == _REQUIRED_MISSING_KEYS
    assert any(
        item["symbol"] == "RB999.SHFE" and item["reason"] == "999_index"
        for item in err_wf[0]["missing_data"]["invalid_symbols"]
    )


def test_api_job_key_changes_when_futures_parameters_change():
    """AC-10: Changing futures-specific parameters produces distinct API job_key values."""
    base_kwargs = {
        "rollover_adjust": "back_diff",
        "roll_timing": "roll_open",
        "position_sizing_mode": "margin_pct",
        "fixed_lots": 1,
        "margin_pct_per_trade": 0.20,
        "notional_pct_per_trade": 0.50,
        "max_margin_ratio": 0.80,
        "slippage_ticks": 1,
        "fee_multiplier": 1.0,
        "lock_margin_mode": "max_side",
        "warning_ratio": 0.80,
        "force_close_ratio": 1.00,
        "force_close_policy": "auto_reduce",
        "expiry_close_days_before": 0,
    }
    common = (
        "test_api_futures_e2e",
        "RB888.SHFE",
        "2026-01-05",
        "2026-03-05",
        "next_open",
        "open_t+1",
        "close_t",
        0.001,
        0.0,
        5,
        1.0,
        100000.0,
        "equal_weight",
        "",
        "",
        "position",
        5,
        0.0003,
        0.0005,
    )
    k0 = backtest_api._make_job_key(*common, asset_type="futures", futures_kwargs=base_kwargs)
    k_roll = backtest_api._make_job_key(
        *common, asset_type="futures", futures_kwargs={**base_kwargs, "roll_timing": "roll_close"}
    )
    k_slip = backtest_api._make_job_key(
        *common, asset_type="futures", futures_kwargs={**base_kwargs, "slippage_ticks": 3}
    )
    k_lock = backtest_api._make_job_key(
        *common,
        asset_type="futures",
        futures_kwargs={**base_kwargs, "lock_margin_mode": "both_sides"},
    )
    assert len({k0, k_roll, k_slip, k_lock}) == 4
