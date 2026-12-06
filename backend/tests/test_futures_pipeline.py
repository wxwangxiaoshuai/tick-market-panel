"""Tests for futures enriched indicators pipeline (T2 / AC-03)."""

from __future__ import annotations

import logging
from datetime import date

import polars as pl
import pytest

from app.indicators.futures_pipeline import (
    compute_futures_enriched,
    compute_futures_enriched_incremental,
)
from app.parquet import FUTURES_DAILY_STORAGE_SCHEMA, FUTURES_ENRICHED_STORAGE_SCHEMA


def _make_instruments(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows)


def _make_daily(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema=FUTURES_DAILY_STORAGE_SCHEMA)


class TestFuturesEnrichedPipeline:
    """AC-03: pre_settlement limits (floor/ceil), oi_change, skip turnover_rate, degradation."""

    def test_ac03_exact_limits_oi_change_and_no_turnover_rate(self):
        instruments = _make_instruments([
            {"symbol": "RB888.SHFE", "limit_ratio": 0.07, "price_tick": 1.0},
        ])
        daily = _make_daily([
            {
                "symbol": "RB888.SHFE",
                "date": date(2026, 4, 8),
                "open": 3480.0,
                "high": 3510.0,
                "low": 3470.0,
                "close": 3505.0,
                "volume": 500000.0,
                "amount": 1.75e10,
                "quote_ts": 1775631600000,
                "open_interest": 100000.0,
                "settlement_price": 3500.0,
                "pre_settlement": 3490.0,
            },
            {
                "symbol": "RB888.SHFE",
                "date": date(2026, 4, 9),
                "open": 3505.0,
                "high": 3550.0,
                "low": 3495.0,
                "close": 3540.0,
                "volume": 620000.0,
                "amount": 2.19e10,
                "quote_ts": 1775718000000,
                "open_interest": 120000.0,
                "settlement_price": 3530.0,
                "pre_settlement": 3500.0,
            },
        ])

        enriched, degraded = compute_futures_enriched(daily, instruments_df=instruments)
        assert list(enriched.columns) == list(FUTURES_ENRICHED_STORAGE_SCHEMA.keys())
        assert "turnover_rate" not in enriched.columns
        assert degraded == set()

        day1 = enriched.filter(pl.col("date") == date(2026, 4, 8)).to_dicts()[0]
        day2 = enriched.filter(pl.col("date") == date(2026, 4, 9)).to_dicts()[0]

        # Day 1 has no previous day -> oi_change is None
        assert day1["oi_change"] is None
        # Day 2 exact assertions from AC-03
        assert day2["limit_up_price"] == pytest.approx(3745.0)
        assert day2["limit_down_price"] == pytest.approx(3255.0)
        assert day2["oi_change"] == pytest.approx(20000.0)
        assert day2["raw_close"] == pytest.approx(3540.0)

    def test_floor_ceil_rounding_across_price_ticks(self):
        instruments = _make_instruments([
            {"symbol": "A1.SHFE", "limit_ratio": 0.07, "price_tick": 1.0},
            {"symbol": "A2.DCE", "limit_ratio": 0.06, "price_tick": 0.5},
            {"symbol": "A3.CFFEX", "limit_ratio": 0.10, "price_tick": 0.2},
            {"symbol": "A4.SHFE", "limit_ratio": 0.08, "price_tick": 0.02},
            {"symbol": "A5.CFFEX", "limit_ratio": 0.02, "price_tick": 0.005},
        ])
        daily = _make_daily([
            {
                "symbol": "A1.SHFE", "date": date(2026, 4, 9),
                "open": 3501.0, "high": 3510.0, "low": 3490.0, "close": 3501.0,
                "volume": 100.0, "amount": 100.0, "quote_ts": 0,
                "open_interest": 1000.0, "settlement_price": None, "pre_settlement": 3501.0,
            },
            {
                "symbol": "A2.DCE", "date": date(2026, 4, 9),
                "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0,
                "volume": 100.0, "amount": 100.0, "quote_ts": 0,
                "open_interest": 1000.0, "settlement_price": None, "pre_settlement": 101.5,
            },
            {
                "symbol": "A3.CFFEX", "date": date(2026, 4, 9),
                "open": 4000.0, "high": 4000.0, "low": 4000.0, "close": 4000.0,
                "volume": 100.0, "amount": 100.0, "quote_ts": 0,
                "open_interest": 1000.0, "settlement_price": None, "pre_settlement": 4000.4,
            },
            {
                "symbol": "A4.SHFE", "date": date(2026, 4, 9),
                "open": 500.0, "high": 500.0, "low": 500.0, "close": 500.0,
                "volume": 100.0, "amount": 100.0, "quote_ts": 0,
                "open_interest": 1000.0, "settlement_price": None, "pre_settlement": 500.12,
            },
            {
                "symbol": "A5.CFFEX", "date": date(2026, 4, 9),
                "open": 105.0, "high": 105.0, "low": 105.0, "close": 105.0,
                "volume": 100.0, "amount": 100.0, "quote_ts": 0,
                "open_interest": 1000.0, "settlement_price": None, "pre_settlement": 105.125,
            },
        ])

        enriched, _ = compute_futures_enriched(daily, instruments_df=instruments)
        by_sym = {r["symbol"]: r for r in enriched.to_dicts()}

        # 3501 * 1.07 = 3746.07 -> floor(1.0) = 3746.0; 3501 * 0.93 = 3255.93 -> ceil(1.0) = 3256.0
        assert by_sym["A1.SHFE"]["limit_up_price"] == pytest.approx(3746.0)
        assert by_sym["A1.SHFE"]["limit_down_price"] == pytest.approx(3256.0)

        # 101.5 * 1.06 = 107.59 -> floor(0.5) = 107.5; 101.5 * 0.94 = 95.41 -> ceil(0.5) = 95.5
        assert by_sym["A2.DCE"]["limit_up_price"] == pytest.approx(107.5)
        assert by_sym["A2.DCE"]["limit_down_price"] == pytest.approx(95.5)

        # 4000.4 * 1.10 = 4400.44 -> floor(0.2) = 4400.4; 4000.4 * 0.90 = 3600.36 -> ceil(0.2) = 3600.4
        assert by_sym["A3.CFFEX"]["limit_up_price"] == pytest.approx(4400.4)
        assert by_sym["A3.CFFEX"]["limit_down_price"] == pytest.approx(3600.4)

        # 500.12 * 1.08 = 540.1296 -> floor(0.02) = 540.12; 500.12 * 0.92 = 460.1104 -> ceil(0.02) = 460.12
        assert by_sym["A4.SHFE"]["limit_up_price"] == pytest.approx(540.12)
        assert by_sym["A4.SHFE"]["limit_down_price"] == pytest.approx(460.12)

        # 105.125 * 1.02 = 107.2275 -> floor(0.005) = 107.225; 105.125 * 0.98 = 103.0225 -> ceil(0.005) = 103.025
        assert by_sym["A5.CFFEX"]["limit_up_price"] == pytest.approx(107.225)
        assert by_sym["A5.CFFEX"]["limit_down_price"] == pytest.approx(103.025)

    def test_missing_pre_settlement_degrades_to_prev_close_with_warning(self, caplog):
        instruments = _make_instruments([
            {"symbol": "CU888.SHFE", "limit_ratio": 0.08, "price_tick": 10.0},
        ])
        daily = _make_daily([
            {
                "symbol": "CU888.SHFE", "date": date(2026, 4, 8),
                "open": 70000.0, "high": 70500.0, "low": 69800.0, "close": 70000.0,
                "volume": 1000.0, "amount": 3.5e8, "quote_ts": 0,
                "open_interest": 50000.0, "settlement_price": 70100.0, "pre_settlement": 69900.0,
            },
            {
                "symbol": "CU888.SHFE", "date": date(2026, 4, 9),
                "open": 70100.0, "high": 70600.0, "low": 70000.0, "close": 70400.0,
                "volume": 1200.0, "amount": 4.2e8, "quote_ts": 0,
                "open_interest": 52000.0, "settlement_price": None, "pre_settlement": None,
            },
        ])

        with caplog.at_level(logging.WARNING, logger="app.indicators.futures_pipeline"):
            enriched, degraded = compute_futures_enriched(daily, instruments_df=instruments)

        assert degraded == {"CU888.SHFE"}
        assert any("pre_settlement" in rec.message for rec in caplog.records)
        day2 = enriched.filter(pl.col("date") == date(2026, 4, 9)).to_dicts()[0]
        # prev_close = 70000 -> +8% = 75600, -8% = 64400
        assert day2["limit_up_price"] == pytest.approx(75600.0)
        assert day2["limit_down_price"] == pytest.approx(64400.0)
        assert day2["oi_change"] == pytest.approx(2000.0)

    def test_incremental_matches_full(self):
        instruments = _make_instruments([
            {"symbol": "RB888.SHFE", "limit_ratio": 0.07, "price_tick": 1.0},
        ])
        today = _make_daily([
            {
                "symbol": "RB888.SHFE", "date": date(2026, 4, 9),
                "open": 3505.0, "high": 3550.0, "low": 3495.0, "close": 3540.0,
                "volume": 620000.0, "amount": 2.19e10, "quote_ts": 1775718000000,
                "open_interest": 120000.0, "settlement_price": None, "pre_settlement": 3500.0,
            },
        ])
        prev_day = pl.DataFrame({
            "symbol": ["RB888.SHFE"],
            "prev_close": [3505.0],
            "prev_open_interest": [100000.0],
        })
        enriched, degraded = compute_futures_enriched_incremental(
            today, prev_day_df=prev_day, instruments_df=instruments
        )
        assert degraded == set()
        row = enriched.to_dicts()[0]
        assert row["limit_up_price"] == pytest.approx(3745.0)
        assert row["limit_down_price"] == pytest.approx(3255.0)
        assert row["oi_change"] == pytest.approx(20000.0)
