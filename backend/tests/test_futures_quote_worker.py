"""Tests for FuturesQuoteWorker, 3-tier subscription pool, night-session isolation & benchmark (T3 / AC-01, AC-04, NFR-01)."""

from __future__ import annotations

import time
from datetime import date, datetime
from typing import Any

import polars as pl
import pytest

from app.futures.sessions import SessionProfile
from app.parquet import FUTURES_DAILY_STORAGE_SCHEMA, FUTURES_INSTRUMENTS_SCHEMA
from app.repository import DataStore, KlineRepository
from app.services import preferences
from app.services.futures_quote_worker import FuturesQuoteWorker, build_subscription_pool
from app.services.quote_demand import QuoteDemand
from app.services.quote_service import QuoteService


def _seed_instruments(repo: KlineRepository, rows: list[dict[str, Any]]) -> None:
    defaults = {
        "name": "测试合约",
        "exchange": "SHFE",
        "product_id": "RB",
        "contract_type": "main",
        "multiplier": 10.0,
        "price_tick": 1.0,
        "margin_ratio": 0.1,
        "limit_ratio": 0.07,
        "session_profile": "NIGHT_2300",
        "fee_type": "by_amount",
        "open_fee": 0.0001,
        "close_fee": 0.0001,
        "close_today_fee": 0.0,
        "listing_date": None,
        "expire_date": None,
        "underlying_symbol": None,
        "updated_at": 1700000000000,
    }
    full_rows = [{**defaults, **r} for r in rows]
    df = pl.DataFrame(full_rows, schema=FUTURES_INSTRUMENTS_SCHEMA)
    repo.save_futures_instruments(df)


class _MockFuturesProvider:
    def __init__(self, records: list[dict[str, Any]] | None = None, *, error: Exception | None = None):
        self.records = records or []
        self.error = error
        self.calls: list[list[str]] = []

    def get_futures_realtime(self, symbols: list[str]) -> list[dict[str, Any]]:
        self.calls.append(list(symbols))
        if self.error is not None:
            raise self.error
        return self.records


class TestSubscriptionPoolAC01:
    """AC-01: 3-tier deduplicated subscription pool & A-share QuoteDemand isolation."""

    def test_priority_dedup_and_truncation(self):
        active = frozenset({SessionProfile.NIGHT_2300})
        mains = [f"M{i:02d}888.SHFE" for i in range(10)]
        profile_map = {s: SessionProfile.NIGHT_2300 for s in ["RB2610.SHFE", "HC888.SHFE", "AG888.SHFE", "M00888.SHFE", *mains]}

        plan = build_subscription_pool(
            focus_symbols=["RB2610.SHFE"],
            watchlist_symbols=["HC888.SHFE", "AG888.SHFE", "M00888.SHFE"],
            main_symbols=mains,
            include_main=True,
            active_profiles=active,
            profile_map=profile_map,
            limit=5,
        )
        assert plan.symbols == [
            "RB2610.SHFE",   # focus (1)
            "HC888.SHFE",    # watchlist (1)
            "AG888.SHFE",    # watchlist (2)
            "M00888.SHFE",   # watchlist (3, also in mains -> deduped)
            "M01888.SHFE",   # first non-dup main (5th)
        ]
        assert plan.candidate_count == 13
        assert plan.truncated is True
        assert plan.limit == 5

    def test_quote_demand_isolates_futures_from_stock_symbols(self, tmp_path):
        demand = QuoteDemand()
        demand.subscribe("client-1", ["000001.SZ", "RB888.SHFE", "IF888.CFFEX"])
        assert demand.focus_futures_symbols() == ["IF888.CFFEX", "RB888.SHFE"]
        assert demand.symbols(tmp_path) == {"000001.SZ"}

        demand.unsubscribe("client-1")
        assert demand.focus_futures_symbols() == []


class TestFuturesWorkerAC04:
    """AC-04: Night session trading_date isolation, settlement_price=None, SSE & degraded fallback."""

    def test_friday_night_isolation_and_error_preserves_snapshot(self, tmp_path, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "data_dir", tmp_path)
        preferences._invalidate_cache()
        preferences.save({"futures_realtime_provider": "tqsdk"})
        preferences.set_futures_realtime_prefs(enabled=True, subscribe_main_contracts=True, subscribe_limit=120)

        repo = KlineRepository(DataStore(tmp_path))
        _seed_instruments(repo, [
            {"symbol": "RB888.SHFE", "name": "螺纹钢主力", "session_profile": "NIGHT_2300", "limit_ratio": 0.07, "price_tick": 1.0},
        ])

        # Seed Friday 2026-04-10 completed daily bar with official settlement_price
        friday = date(2026, 4, 10)
        monday = date(2026, 4, 13)
        fri_df = pl.DataFrame([{
            "symbol": "RB888.SHFE",
            "date": friday,
            "open": 3480.0,
            "high": 3510.0,
            "low": 3470.0,
            "close": 3505.0,
            "volume": 500000.0,
            "amount": 1.75e10,
            "quote_ts": 1775804400000,
            "open_interest": 100000.0,
            "settlement_price": 3500.0,
            "pre_settlement": 3490.0,
        }], schema=FUTURES_DAILY_STORAGE_SCHEMA)
        repo.upsert_futures_daily(fri_df)

        # Provider returns Friday night live quote (even with wrong natural-date trading_date=friday!)
        mock_provider = _MockFuturesProvider([
            {
                "symbol": "RB888.SHFE",
                "trading_date": friday.isoformat(),  # stale natural date should be overridden by authoritative Monday
                "last_price": 3540.0,
                "open": 3510.0,
                "high": 3550.0,
                "low": 3505.0,
                "volume": 80000.0,
                "amount": 2.832e9,
                "open_interest": 120000.0,
                "pre_settlement": 3500.0,
                "settlement_price": 3540.0,  # must be forced to None intraday
            }
        ])

        qs = QuoteService()
        sub = qs.subscribe()
        demand = QuoteDemand()
        worker = FuturesQuoteWorker(
            get_repo=lambda: repo,
            quote_demand=demand,
            on_updated=qs._broadcast_futures_quote_updated,
            provider_resolver=lambda name: mock_provider if name == "tqsdk" else None,
        )

        # Friday 21:30 night session
        ok = worker._poll_once(datetime(2026, 4, 10, 21, 30))
        assert ok is True
        worker._flush_pending_to_disk_if_needed(force=True)

        # Verify SSE signal: futures_quote_updated=True, quote_updated=False
        ev = sub.pop()
        assert ev["futures_quote_updated"] is True
        assert ev["quote_updated"] is False

        # Verify Friday completed daily bar is untouched with official settlement_price=3500.0
        fri_after = repo.get_futures_daily(symbols=["RB888.SHFE"], start_date=friday, end_date=friday)
        assert len(fri_after) == 1
        assert fri_after["settlement_price"][0] == pytest.approx(3500.0)
        assert fri_after["close"][0] == pytest.approx(3505.0)

        # Verify Monday partition received the night-session bar with settlement_price=None
        mon_after = repo.get_futures_daily(symbols=["RB888.SHFE"], start_date=monday, end_date=monday)
        assert len(mon_after) == 1
        assert mon_after["close"][0] == pytest.approx(3540.0)
        assert mon_after["settlement_price"][0] is None

        # Verify enriched & in-memory snapshot
        snap = worker.get_latest_quote("RB888.SHFE")
        assert snap is not None
        assert snap["trading_date"] == monday.isoformat()
        assert snap["limit_up_price"] == pytest.approx(3745.0)
        assert snap["limit_down_price"] == pytest.approx(3255.0)
        assert snap["oi_change"] == pytest.approx(20000.0)
        assert snap["change_pct"] == pytest.approx(40.0 / 3500.0)

        # Now inject provider timeout/error -> snapshot preserved, status becomes degraded
        mock_provider.error = TimeoutError("upstream timeout")
        ok2 = worker._poll_once(datetime(2026, 4, 10, 21, 31))
        assert ok2 is False
        st = worker.status()
        assert st["session_state"] == "degraded"
        assert "TimeoutError" in (st["degraded_reason"] or "")
        # Previous valid snapshot is NOT cleared
        assert worker.get_latest_quote("RB888.SHFE")["last_price"] == pytest.approx(3540.0)

    def test_nfr01_120_contracts_incremental_under_200ms(self, tmp_path, monkeypatch):
        from app.config import settings

        monkeypatch.setattr(settings, "data_dir", tmp_path)
        preferences._invalidate_cache()
        preferences.save({"futures_realtime_provider": "tqsdk"})
        preferences.set_futures_realtime_prefs(enabled=True, subscribe_main_contracts=True, subscribe_limit=120)

        repo = KlineRepository(DataStore(tmp_path))
        syms = [f"{chr(65 + i // 26)}{chr(65 + i % 26)}888.SHFE" for i in range(120)]
        _seed_instruments(repo, [
            {"symbol": s, "product_id": s[:2], "session_profile": "NIGHT_2300", "limit_ratio": 0.07, "price_tick": 1.0}
            for s in syms
        ])

        records = [
            {
                "symbol": s,
                "last_price": 3500.0 + i,
                "open": 3490.0 + i,
                "high": 3520.0 + i,
                "low": 3480.0 + i,
                "volume": 10000.0 + i * 10,
                "amount": (3500.0 + i) * (10000.0 + i * 10) * 10.0,
                "open_interest": 50000.0 + i * 100,
                "pre_settlement": 3495.0 + i,
            }
            for i, s in enumerate(syms)
        ]
        mock_provider = _MockFuturesProvider(records)
        worker = FuturesQuoteWorker(
            get_repo=lambda: repo,
            quote_demand=QuoteDemand(),
            on_updated=lambda: None,
            provider_resolver=lambda name: mock_provider if name == "tqsdk" else None,
        )

        # Warm up prev_day_cache on round 1, measure steady-state hot-path round 2
        assert worker._poll_once(datetime(2026, 4, 8, 21, 15)) is True
        t0 = time.perf_counter()
        assert worker._poll_once(datetime(2026, 4, 8, 21, 16)) is True
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert len(worker.get_latest_quotes()) == 120
        assert elapsed_ms < 200.0, f"Expected < 200ms for 120 contracts, got {elapsed_ms:.1f}ms"

    def test_default_resolve_provider_uses_custom_registry(self, monkeypatch):
        """Regression for P0-1: _default_resolve_provider must resolve real custom providers without swallowing ImportError."""
        from types import SimpleNamespace

        from app.data_providers.custom import loader as custom_loader
        from app.services.futures_quote_worker import _default_resolve_provider

        class _FakeRealtimeProvider:
            config = SimpleNamespace(datasets={"futures_realtime": {}})

            def get_futures_realtime(self, symbols: list[str]) -> list[dict[str, Any]]:
                return []

        class _NoRealtimeProvider:
            config = SimpleNamespace(datasets={"futures_daily": {}})

        fake = _FakeRealtimeProvider()
        monkeypatch.setitem(custom_loader._PROVIDERS, "tqsdk_test", fake)
        monkeypatch.setitem(custom_loader._PROVIDERS, "daily_only_test", _NoRealtimeProvider())

        assert _default_resolve_provider("tqsdk_test") is fake
        assert _default_resolve_provider("daily_only_test") is None
        assert _default_resolve_provider("nonexistent_source") is None
        assert _default_resolve_provider("") is None
