"""Integration tests for futures quotes, contract detail, kline adjust, minute metadata, and watchlist (T4)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import futures as futures_api
from app.api import kline as kline_api
from app.api import settings as settings_api
from app.api import watchlist as watchlist_api
from app.data_providers.capability_set import CapabilitySet
from app.indicators.futures_pipeline import compute_futures_enriched
from app.parquet import (
    FUTURES_DAILY_STORAGE_SCHEMA,
    FUTURES_INSTRUMENTS_SCHEMA,
    FUTURES_MINUTE_STORAGE_SCHEMA,
    FUTURES_ROLLOVER_SCHEMA,
)
from app.repository import DataStore, KlineRepository
from app.services import preferences, watchlist
from app.services.quote_service import QuoteService


def _build_test_app(tmp_path, monkeypatch) -> tuple[TestClient, KlineRepository, QuoteService]:
    from app.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    preferences._invalidate_cache()
    monkeypatch.setattr(settings_api, "require_management", lambda: None)

    app = FastAPI()
    app.include_router(futures_api.router)
    app.include_router(kline_api.router)
    app.include_router(watchlist_api.router)
    app.include_router(settings_api.router)

    repo = KlineRepository(DataStore(tmp_path))
    qs = QuoteService()
    qs._repo = repo
    app.state.repo = repo
    app.state.quote_service = qs
    app.state.capabilities = CapabilitySet()
    return TestClient(app), repo, qs


def _seed_futures_data(repo: KlineRepository) -> None:
    inst_defaults = {
        "fee_type": "by_amount",
        "open_fee": 0.0001,
        "close_fee": 0.0001,
        "close_today_fee": 0.0,
        "listing_date": date(2025, 10, 15),
        "updated_at": 1700000000000,
    }
    inst_df = pl.DataFrame(
        [
            {
                **inst_defaults,
                "symbol": "RB888.SHFE",
                "name": "螺纹钢主力",
                "exchange": "SHFE",
                "product_id": "RB",
                "contract_type": "main",
                "multiplier": 10.0,
                "price_tick": 1.0,
                "margin_ratio": 0.1,
                "limit_ratio": 0.07,
                "session_profile": "NIGHT_2300",
                "expire_date": None,
                "underlying_symbol": "RB2605.SHFE",
            },
            {
                **inst_defaults,
                "symbol": "SC888.INE",
                "name": "原油主力",
                "exchange": "INE",
                "product_id": "SC",
                "contract_type": "main",
                "multiplier": 1000.0,
                "price_tick": 0.1,
                "margin_ratio": 0.12,
                "limit_ratio": 0.08,
                "session_profile": "NIGHT_0230",
                "expire_date": None,
                "underlying_symbol": "SC2605.INE",
            },
            {
                **inst_defaults,
                "symbol": "RB2610.SHFE",
                "name": "螺纹钢2610",
                "exchange": "SHFE",
                "product_id": "RB",
                "contract_type": "contract",
                "multiplier": 10.0,
                "price_tick": 1.0,
                "margin_ratio": 0.1,
                "limit_ratio": 0.07,
                "session_profile": "NIGHT_2300",
                "expire_date": date(2026, 4, 24),
                "underlying_symbol": None,
            },
        ],
        schema=FUTURES_INSTRUMENTS_SCHEMA,
    )
    repo.save_futures_instruments(inst_df)

    # Seed daily bars for RB888 (with rollover) and SC888 (without rollover)
    daily_rows: list[dict[str, Any]] = [
        {
            "symbol": "RB888.SHFE", "date": date(2026, 4, 8),
            "open": 3400.0, "high": 3420.0, "low": 3390.0, "close": 3410.0,
            "volume": 400000.0, "amount": 1.36e10, "quote_ts": 1775631600000,
            "open_interest": 100000.0, "settlement_price": 3405.0, "pre_settlement": 3395.0,
        },
        {
            "symbol": "RB888.SHFE", "date": date(2026, 4, 9),
            "open": 3500.0, "high": 3530.0, "low": 3490.0, "close": 3520.0,
            "volume": 500000.0, "amount": 1.76e10, "quote_ts": 1775718000000,
            "open_interest": 120000.0, "settlement_price": 3510.0, "pre_settlement": 3500.0,
        },
        {
            "symbol": "SC888.INE", "date": date(2026, 4, 9),
            "open": 550.0, "high": 560.0, "low": 548.0, "close": 555.0,
            "volume": 80000.0, "amount": 4.44e10, "quote_ts": 1775718000000,
            "open_interest": 35000.0, "settlement_price": 554.0, "pre_settlement": 550.0,
        },
    ]
    daily_df = pl.DataFrame(daily_rows, schema=FUTURES_DAILY_STORAGE_SCHEMA)
    repo.upsert_futures_daily(daily_df)
    enriched_df, _ = compute_futures_enriched(daily_df, instruments_df=inst_df)
    repo.save_futures_enriched(enriched_df)

    rollover_df = pl.DataFrame(
        [{
            "main_symbol": "RB888.SHFE",
            "trade_date": date(2026, 4, 9),
            "from_symbol": "RB2605.SHFE",
            "to_symbol": "RB2610.SHFE",
            "roll_gap": 100.0,
            "roll_ratio": 3510.0 / 3410.0,
            "source": "derived",
        }],
        schema=FUTURES_ROLLOVER_SCHEMA,
    )
    repo.upsert_futures_rollover(rollover_df)

    # Seed minute bars for RB888 on 2026-04-13 (night session from Friday 2026-04-10)
    min_df = pl.DataFrame(
        [
            {
                "symbol": "RB888.SHFE",
                "datetime": datetime(2026, 4, 10, 21, 1, 0),
                "trading_date": date(2026, 4, 13),
                "open": 3520.0, "high": 3525.0, "low": 3518.0, "close": 3522.0,
                "volume": 1000.0, "amount": 35220000.0, "open_interest": 120500.0,
            },
        ],
        schema=FUTURES_MINUTE_STORAGE_SCHEMA,
    )
    repo.upsert_futures_minute(min_df, period="1m")


class TestFuturesQuotesAndKlineApi:
    def test_quotes_filter_contract_detail_and_watchlist(self, tmp_path, monkeypatch):
        client, repo, _qs = _build_test_app(tmp_path, monkeypatch)
        _seed_futures_data(repo)

        # Default scope=main returns RB888 & SC888 (not delivery contract RB2610)
        res = client.get("/api/futures/quotes")
        assert res.status_code == 200
        data = res.json()
        syms = [r["symbol"] for r in data["rows"]]
        assert syms == ["RB888.SHFE", "SC888.INE"]

        rb = data["rows"][0]
        assert rb["underlying_symbol"] == "RB2610.SHFE"  # from rollover table
        assert rb["oi_change"] == pytest.approx(20000.0)
        assert rb["change_pct"] == pytest.approx((3520.0 - 3500.0) / 3500.0)

        # Exchange filter
        res_shfe = client.get("/api/futures/quotes", params={"exchange": "SHFE", "scope": "all"})
        assert [r["symbol"] for r in res_shfe.json()["rows"]] == ["RB2610.SHFE", "RB888.SHFE"]

        # Contract detail endpoint
        detail = client.get("/api/futures/contract/RB888.SHFE")
        assert detail.status_code == 200
        d = detail.json()
        assert d["has_rollover"] is True
        assert d["multiplier"] == pytest.approx(10.0)
        assert d["days_to_expire"] is None  # main continuous contract

        # Invalid contract -> 400
        assert client.get("/api/futures/contract/NOT_A_SYMBOL").status_code == 400

        # Add futures to watchlist -> persisted with asset_type="futures"
        add_res = client.post("/api/watchlist", json={"symbol": "RB888.SHFE"})
        assert add_res.status_code == 200
        entries = watchlist.list_symbols()
        assert entries[0]["symbol"] == "RB888.SHFE"
        assert entries[0]["asset_type"] == "futures"
        assert watchlist.list_futures_symbols() == ["RB888.SHFE"]

        # Watchlist enriched (A-share) excludes futures symbols
        wl_enr = client.get("/api/watchlist/enriched")
        assert wl_enr.status_code == 200
        assert wl_enr.json()["rows"] == []

        # Watchlist-only futures quotes returns RB888
        wl_fut = client.get("/api/futures/quotes", params={"watchlist_only": "true"})
        assert [r["symbol"] for r in wl_fut.json()["rows"]] == ["RB888.SHFE"]

    def test_kline_daily_rollover_adjust_and_fallback(self, tmp_path, monkeypatch):
        client, repo, _qs = _build_test_app(tmp_path, monkeypatch)
        _seed_futures_data(repo)

        # Raw RB888
        raw_res = client.get("/api/kline/daily", params={"symbol": "RB888.SHFE", "start_date": "2026-04-01", "end_date": "2026-04-10"})
        assert raw_res.status_code == 200
        raw_data = raw_res.json()
        assert raw_data["adjust_applied"] == "raw"
        assert raw_data["adjust_fallback"] is False
        assert raw_data["rows"][0]["close"] == pytest.approx(3410.0)
        assert "kdj_k" in raw_data["rows"][-1]

        # Back-diff RB888: 2026-04-08 is before rollover 2026-04-09 -> close + 100 = 3510
        diff_res = client.get(
            "/api/kline/daily",
            params={"symbol": "RB888.SHFE", "start_date": "2026-04-01", "end_date": "2026-04-10", "adjust": "back_diff"},
        )
        assert diff_res.status_code == 200
        diff_data = diff_res.json()
        assert diff_data["adjust_applied"] == "back_diff"
        assert diff_data["adjust_fallback"] is False
        assert diff_data["rows"][0]["close"] == pytest.approx(3510.0)
        assert diff_data["rows"][1]["close"] == pytest.approx(3520.0)

        # SC888 has no rollover -> falls back to raw with adjust_fallback=True
        fb_res = client.get(
            "/api/kline/daily",
            params={"symbol": "SC888.INE", "start_date": "2026-04-01", "end_date": "2026-04-10", "adjust": "back_ratio"},
        )
        assert fb_res.status_code == 200
        fb_data = fb_res.json()
        assert fb_data["adjust_applied"] == "raw"
        assert fb_data["adjust_fallback"] is True

    def test_kline_minute_futures_metadata_and_search(self, tmp_path, monkeypatch):
        client, repo, _qs = _build_test_app(tmp_path, monkeypatch)
        _seed_futures_data(repo)

        # Request minute for explicit trading_date 2026-04-13
        res = client.get("/api/kline/minute", params={"symbol": "RB888.SHFE", "date": "2026-04-13"})
        assert res.status_code == 200
        body = res.json()
        assert body["asset_type"] == "futures"
        assert body["trading_date"] == "2026-04-13"
        assert body["session_profile"] == "NIGHT_2300"
        assert body["multiplier"] == pytest.approx(10.0)
        assert body["price_tick"] == pytest.approx(1.0)
        # Regression for P1-1: price_limit contract must match frontend getLimitPrices (rate/limit_up/limit_down/no_limit/source)
        pl_info = body["price_limit"]
        assert pl_info["rate"] == pytest.approx(0.07)
        assert pl_info["no_limit"] is False
        assert pl_info["source"] == "futures_spec"
        assert "limit_up" in pl_info
        assert "limit_down" in pl_info
        assert len(body["rows"]) == 1
        assert body["rows"][0]["datetime"] == "2026-04-10 21:01:00"

        # Instrument search supports asset_types=futures
        sr = client.get("/api/kline/instruments/search", params={"q": "RB", "asset_types": "futures"})
        assert sr.status_code == 200
        found = {r["symbol"] for r in sr.json()["results"]}
        assert "RB888.SHFE" in found
        assert "RB2610.SHFE" in found

        # Realtime status endpoint
        st = client.get("/api/futures/realtime/status")
        assert st.status_code == 200
        assert st.json()["session_state"] == "disabled"
