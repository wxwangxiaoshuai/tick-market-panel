"""Pure-mock tests for AkShare China futures plugin (AC-07)."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import polars as pl
import pytest

from app.data_providers.base import ProviderRequestError
from app.plugins.akshare_futures.provider import AkShareFuturesProvider, availability


def test_akshare_availability(monkeypatch):
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    ok, msg = availability()
    assert ok is False and "akshare" in msg

    monkeypatch.setattr("importlib.util.find_spec", lambda name: object())
    ok2, msg2 = availability()
    assert ok2 is True and msg2 == "ok"


def test_akshare_daily_main_and_delivery_preserves_pre_settlement_before_slicing():
    main_calls: list[str] = []
    contract_calls: list[str] = []

    def futures_main_sina(symbol: str):
        main_calls.append(symbol)
        return [
            {"日期": "2026-10-09", "开盘价": 3480, "最高价": 3510, "最低价": 3470, "收盘价": 3500, "成交量": 1000, "持仓量": 50000, "动态结算价": 3495},
            {"日期": "2026-10-12", "开盘价": 3500, "最高价": 3530, "最低价": 3490, "收盘价": 3520, "成交量": 1200, "持仓量": 52000, "动态结算价": 3515},
        ]

    def futures_zh_daily_sina(symbol: str):
        contract_calls.append(symbol)
        return [
            {"date": "2026-10-09", "open": 2480, "high": 2510, "low": 2470, "close": 2500, "volume": 800, "hold": 30000, "settle": 2490},
            {"date": "2026-10-12", "open": 2500, "high": 2530, "low": 2490, "close": 2520, "volume": 900, "hold": 31000, "settle": 2510},
        ]

    fake_ak = SimpleNamespace(
        futures_main_sina=futures_main_sina,
        futures_zh_daily_sina=futures_zh_daily_sina,
    )
    provider = AkShareFuturesProvider(ak_module=fake_ak)
    assert set(provider.config.datasets.keys()) == {"futures_daily", "futures_instruments"}

    # Slice starting 2026-10-12 -> pre_settlement MUST still equal 2026-10-09's settlement_price
    df = provider.get_futures_daily(
        ["RB888.SHFE", "MA2609.CZCE"],
        start_date=date(2026, 10, 12),
        end_date=date(2026, 10, 12),
    )
    assert main_calls == ["RB0"]
    assert contract_calls == ["MA2609"]
    assert df.height == 2
    rb = df.filter(pl.col("symbol") == "RB888.SHFE")
    ma = df.filter(pl.col("symbol") == "MA2609.CZCE")
    assert rb["settlement_price"][0] == 3515.0
    assert rb["pre_settlement"][0] == 3495.0
    assert rb["open_interest"][0] == 52000.0
    assert ma["settlement_price"][0] == 2510.0
    assert ma["pre_settlement"][0] == 2490.0


def test_akshare_999_index_and_empty_error_fail_closed():
    def _empty(symbol: str):
        return []

    def _boom(symbol: str):
        raise RuntimeError("upstream 503")

    provider_empty = AkShareFuturesProvider(
        ak_module=SimpleNamespace(futures_main_sina=_empty, futures_zh_daily_sina=_empty)
    )
    with pytest.raises(ProviderRequestError):
        provider_empty.get_futures_daily(["RB999.SHFE"])
    with pytest.raises(ProviderRequestError, match="不自动切换其他源"):
        provider_empty.get_futures_daily(["RB888.SHFE"])

    provider_err = AkShareFuturesProvider(
        ak_module=SimpleNamespace(futures_main_sina=_boom, futures_zh_daily_sina=_boom)
    )
    with pytest.raises(ProviderRequestError, match="upstream 503"):
        provider_err.get_futures_daily(["RB888.SHFE"])


def test_akshare_instruments_specs_fallback():
    fake_ak = SimpleNamespace(
        futures_display_main_sina=lambda: [
            {"symbol": "RB0", "exchange": "上期所", "name": "螺纹钢连续"},
            {"symbol": "MA0", "exchange": "郑商所", "name": "甲醇连续"},
        ]
    )
    provider = AkShareFuturesProvider(ak_module=fake_ak)
    inst = provider.get_futures_instruments()
    assert sorted(inst["symbol"].to_list()) == ["MA888.CZCE", "RB888.SHFE"]
    rb = inst.filter(pl.col("symbol") == "RB888.SHFE")
    # Exchange structural defaults applied via specs.py; numeric fields stay None (zero hardcoding)
    assert rb["fee_type"][0] == "by_amount"
    assert rb["session_profile"][0] == "DAY_COMMODITY"
    assert rb["multiplier"][0] is None
