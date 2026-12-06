"""Pure-mock tests for TqSdk free-tier China futures plugin (AC-06)."""
from __future__ import annotations

import threading
import time
from datetime import UTC, date, datetime
from types import SimpleNamespace

import polars as pl
import pytest

from app import secrets_store
from app.data_providers.base import ProviderRequestError
from app.plugins.tqsdk.provider import (
    TqSdkProvider,
    _derive_margin_ratio,
    availability,
    probe_credentials,
)


class FakeTqApi:
    def __init__(self, *, fail_once: bool = False):
        self.thread_name = threading.current_thread().name
        self.closed = False
        self.fail_once = fail_once
        self.kline_calls: list[tuple[str, int, int]] = []

    def query_quotes(self, ins_class: str = "FUTURE"):
        assert ins_class == "FUTURE"
        return ["SHFE.rb2610", "KQ.m@SHFE.rb"]

    def get_quote(self, sym: str):
        if self.fail_once:
            self.fail_once = False
            raise ConnectionError("websocket disconnected")
        if sym == "SHFE.rb2610":
            return SimpleNamespace(
                instrument_name="螺纹钢2610",
                volume_multiple=10.0,
                price_tick=1.0,
                margin=3500.0,  # TqSdk Quote.margin is RMB/lot (3500 / (3500 * 10) = 0.10)
                expire_datetime=int(datetime(2026, 10, 15, 7, 0, tzinfo=UTC).timestamp() * 1e9),
                underlying_symbol=None,
                last_price=3570.0,
                open=3500.0,
                highest=3580.0,
                lowest=3490.0,
                volume=12000.0,
                open_interest=50000.0,
                pre_settlement=3500.0,
                settlement=3540.0,
                upper_limit=3780.0,
                lower_limit=3220.0,
            )
        return SimpleNamespace(
            instrument_name="螺纹钢主连",
            volume_multiple=10.0,
            price_tick=1.0,
            margin=None,
            expire_datetime=0,
            underlying_symbol="SHFE.rb2610",
            last_price=3570.0,
            open=3500.0,
            highest=3580.0,
            lowest=3490.0,
            volume=12000.0,
            open_interest=50000.0,
            pre_settlement=0.0,
            settlement=None,
            upper_limit=None,
            lower_limit=None,
        )

    def get_kline_serial(self, sym: str, duration_seconds: int, data_length: int = 200):
        self.kline_calls.append((sym, duration_seconds, data_length))
        # Friday 2026-10-09 21:05 Beijing = 2026-10-09 13:05 UTC
        dt_night_ns = int(datetime(2026, 10, 9, 13, 5, tzinfo=UTC).timestamp() * 1e9)
        # Monday 2026-10-12 09:15 Beijing = 2026-10-12 01:15 UTC
        dt_day_ns = int(datetime(2026, 10, 12, 1, 15, tzinfo=UTC).timestamp() * 1e9)
        return [
            {
                "datetime": dt_night_ns,
                "open": 3500.0,
                "high": 3510.0,
                "low": 3495.0,
                "close": 3505.0,
                "volume": 100.0,
                "close_oi": 50000.0,
            },
            {
                "datetime": dt_day_ns,
                "open": 3505.0,
                "high": 3520.0,
                "low": 3500.0,
                "close": 3515.0,
                "volume": 200.0,
                "close_oi": 0.0,  # Zero open interest must be preserved as 0.0, not None
            },
        ]

    def close(self):
        self.closed = True


def test_availability_missing_dep_and_missing_creds(monkeypatch):
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    ok, msg = availability()
    assert ok is False and "tqsdk" in msg

    monkeypatch.setattr("importlib.util.find_spec", lambda name: object())
    monkeypatch.setattr(secrets_store, "get_env_backed_secret", lambda k, e: "")
    ok2, msg2 = availability()
    assert ok2 is False and "快期" in msg2

    monkeypatch.setattr(secrets_store, "get_env_backed_secret", lambda k, e: "val")
    ok3, msg3 = availability()
    assert ok3 is True and msg3 == "ok"


def test_probe_credentials_success_failure_and_timeout():
    ok, msg = probe_credentials(
        {"tqsdk_user": "u", "tqsdk_password": "p"},
        api_factory=lambda u, p: FakeTqApi(),
    )
    assert ok is True and msg == "ok"

    def _auth_fail(u, p):
        raise ValueError("invalid auth")

    ok2, msg2 = probe_credentials(
        {"tqsdk_user": "u", "tqsdk_password": "p"},
        api_factory=_auth_fail,
    )
    assert ok2 is False and "鉴权失败" in msg2

    def _slow_factory(u, p):
        time.sleep(0.5)
        return FakeTqApi()

    ok3, msg3 = probe_credentials(
        {"tqsdk_user": "u", "tqsdk_password": "p"},
        api_factory=_slow_factory,
        timeout=0.05,
    )
    assert ok3 is False and "超时" in msg3


def test_tqsdk_provider_thread_isolation_datasets_free_limit_and_reconnect(monkeypatch):
    monkeypatch.setattr(secrets_store, "get_env_backed_secret", lambda k, e: "demo")
    created: list[FakeTqApi] = []

    def _factory(u: str, p: str) -> FakeTqApi:
        api = FakeTqApi(fail_once=(len(created) == 0))
        created.append(api)
        return api

    provider = TqSdkProvider(api_factory=_factory)
    assert set(provider.config.datasets.keys()) == {
        "futures_instruments",
        "futures_daily",
        "futures_minute",
        "futures_realtime",
    }

    # First call hits disconnect -> fails closed and closes worker
    with pytest.raises(ProviderRequestError, match="不自动切换其他源"):
        provider.get_futures_realtime(["RB2610.SHFE"])
    assert len(created) == 1
    assert created[0].closed is True
    assert created[0].thread_name == "tqsdk-worker"

    # Second call lazily recreates worker and succeeds
    rt = provider.get_futures_realtime(["RB2610.SHFE", "RB888.SHFE"])
    assert len(created) == 2
    assert rt[0]["symbol"] == "RB2610.SHFE"
    assert rt[0]["change_pct"] == pytest.approx(0.02)  # (3570 - 3500) / 3500 decimal ratio
    assert rt[1]["symbol"] == "RB888.SHFE"
    assert rt[1]["change_pct"] is None  # pre_settlement <= 0 -> None

    # Instruments: Quote.margin (RMB/lot) must be converted to decimal margin_ratio
    inst = provider.get_futures_instruments()
    assert sorted(inst["symbol"].to_list()) == ["RB2610.SHFE", "RB888.SHFE"]
    rb2610 = inst.filter(pl.col("symbol") == "RB2610.SHFE")
    rb888 = inst.filter(pl.col("symbol") == "RB888.SHFE")
    assert rb2610["margin_ratio"][0] == pytest.approx(0.1)
    assert rb888["margin_ratio"][0] is None
    assert rb888["underlying_symbol"][0] == "RB2610.SHFE"

    # Minute 15m (checks Beijing naive + Friday night -> Monday trading_date + zero close_oi preserved)
    m15 = provider.get_futures_minute(["RB2610.SHFE"], period="15m")
    assert m15.height == 2
    assert created[1].kline_calls[-1][1] == 900
    assert m15["datetime"][0] == datetime(2026, 10, 9, 21, 5)
    assert m15["trading_date"][0] == date(2026, 10, 12)
    assert m15["open_interest"][1] == 0.0

    # Free-tier >8000 bars explicitly rejected (never silently truncated)
    with pytest.raises(ProviderRequestError, match="8000"):
        provider.get_futures_minute(
            ["RB2610.SHFE"],
            start_dt=datetime(2025, 1, 1, 9, 0),
            end_dt=datetime(2026, 1, 1, 15, 0),
            period="1m",
        )

    # Clean shutdown closes worker thread
    provider.close()
    assert created[1].closed is True


def test_derive_margin_ratio_unit_conversion_and_boundaries():
    # Normal: 3500 RMB/lot / (3500 * 10) = 0.10
    assert _derive_margin_ratio(3500.0, 10.0, 3500.0, 3570.0) == pytest.approx(0.1)
    # Fallback to last_price when pre_settlement is missing/zero
    assert _derive_margin_ratio(3570.0, 10.0, None, 3570.0) == pytest.approx(0.1)
    assert _derive_margin_ratio(3570.0, 10.0, 0.0, 3570.0) == pytest.approx(0.1)
    # Missing price/multiplier/margin or out-of-range ratio -> None (fail closed)
    assert _derive_margin_ratio(None, 10.0, 3500.0, 3570.0) is None
    assert _derive_margin_ratio(3500.0, None, 3500.0, 3570.0) is None
    assert _derive_margin_ratio(3500.0, 10.0, 0.0, 0.0) is None
    assert _derive_margin_ratio(50000.0, 10.0, 3500.0, 3570.0) is None  # ratio > 1.0 rejected
