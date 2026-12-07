"""Integration tests for futures minute backtest: night sessions, rollover, T+0, fail-closed (AC-09)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from app.backtest.engine import BacktestEngine
from app.backtest.futures_simulator import FuturesMissingDataError, preflight_futures_backtest
from app.backtest.strategy import StrategyBacktestConfig, StrategyBacktestService
from app.repository import DataStore, KlineRepository
from app.strategy.engine import StrategyDef, StrategyEngine


def _rb_inst(symbol: str, *, contract_type: str = "contract") -> dict:
    return {
        "symbol": symbol,
        "exchange": "SHFE",
        "product_id": "RB",
        "contract_type": contract_type,
        "name": symbol,
        "multiplier": 10.0,
        "price_tick": 1.0,
        "margin_ratio": 0.10,
        "limit_ratio": 0.08,
        "session_profile": "NIGHT_0230",
        "fee_type": "per_lot",
        "open_fee": 5.0,
        "close_fee": 5.0,
        "close_today_fee": 20.0,
        "listing_date": date(2025, 1, 1),
        "expire_date": None,
        "underlying_symbol": None,
        "updated_at": 1,
    }


def _dbar(symbol: str, d: date, px: float) -> dict:
    return {
        "symbol": symbol,
        "date": d,
        "open": px,
        "high": px + 20.0,
        "low": px - 20.0,
        "close": px,
        "volume": 10000.0,
        "amount": px * 10000.0 * 10.0,
        "open_interest": 50000.0,
        "oi_change": 0.0,
        "settlement_price": px,
        "pre_settlement": px,
    }


def _mbar(symbol: str, dt: datetime, td: date, o: float, h: float, lo: float, c: float) -> dict:
    return {
        "symbol": symbol,
        "datetime": dt,
        "trading_date": td,
        "open": o,
        "high": h,
        "low": lo,
        "close": c,
        "volume": 100.0,
        "amount": c * 100.0 * 10.0,
        "open_interest": 50000.0,
    }


def test_ac09_minute_filter_night_session_t0_and_no_utc8_shift(tmp_path: Path):
    """AC-09: Night session 21:00 -> 00:30 -> 02:30 -> 09:00 stays Beijing wall-clock;
    open in night session and close in day session of same trading_date pays close_today_fee;
    daily window passed to minute_filter is strictly < trading_date.
    """
    store = DataStore(tmp_path, defer_database=True)
    repo = KlineRepository(store)
    try:
        td1 = date(2026, 8, 4)  # Tuesday (night starts Mon 2026-08-03 21:00)
        td2 = date(2026, 8, 5)  # Wednesday (night starts Tue 2026-08-04 21:00)
        repo.save_futures_instruments(
            pl.DataFrame(
                [
                    _rb_inst("RB888.SHFE", contract_type="main"),
                    _rb_inst("RB2610.SHFE"),
                ]
            )
        )
        repo.save_futures_rollover(
            pl.DataFrame(
                [
                    {
                        "main_symbol": "RB888.SHFE",
                        "trade_date": td1,
                        "from_symbol": "RB2610.SHFE",
                        "to_symbol": "RB2610.SHFE",
                        "roll_gap": 0.0,
                        "roll_ratio": 1.0,
                    }
                ]
            )
        )
        repo.save_futures_daily(
            pl.DataFrame(
                [
                    _dbar("RB888.SHFE", td1 - timedelta(days=1), 3500.0),
                    _dbar("RB888.SHFE", td1, 3520.0),
                    _dbar("RB888.SHFE", td2, 3540.0),
                    _dbar("RB2610.SHFE", td1, 3520.0),
                    _dbar("RB2610.SHFE", td2, 3540.0),
                ]
            )
        )

        # Save minute bars for td1 & td2 including overnight 00:30 & 02:00 (must NOT be +8h shifted)
        min_rows = [
            # td1: Mon 21:00 -> Tue 00:30 -> Tue 02:00 -> Tue 09:00 -> Tue 09:05
            _mbar("RB2610.SHFE", datetime(2026, 8, 3, 21, 0), td1, 3500, 3505, 3495, 3502),
            _mbar("RB2610.SHFE", datetime(2026, 8, 4, 0, 30), td1, 3505, 3510, 3500, 3508),
            _mbar("RB2610.SHFE", datetime(2026, 8, 4, 2, 0), td1, 3510, 3515, 3505, 3512),
            _mbar("RB2610.SHFE", datetime(2026, 8, 4, 9, 0), td1, 3520, 3525, 3515, 3522),
            _mbar("RB2610.SHFE", datetime(2026, 8, 4, 9, 5), td1, 3525, 3530, 3520, 3528),
            # td2
            _mbar("RB2610.SHFE", datetime(2026, 8, 4, 21, 0), td2, 3530, 3535, 3525, 3532),
            _mbar("RB2610.SHFE", datetime(2026, 8, 5, 9, 0), td2, 3540, 3545, 3535, 3542),
        ]
        repo.save_futures_minute(pl.DataFrame(min_rows), period="1m")

        observed_daily_max_dates: list[date | None] = []
        observed_dts: list[datetime] = []

        def _min_fn(history: pl.DataFrame, params: dict, daily: pl.DataFrame | None = None) -> pl.DataFrame:
            if daily is not None and not daily.is_empty():
                observed_daily_max_dates.append(daily["date"].max())
            else:
                observed_daily_max_dates.append(None)
            dts = history["datetime"].to_list()
            observed_dts.extend(dts)
            # Trigger entry_long at 21:00 (fills at 00:30 open) and exit_long at 02:00 (fills at 09:00 open)
            return history.with_columns(
                (pl.col("datetime") == datetime(2026, 8, 3, 21, 0)).alias("signal_entry_long"),
                (pl.col("datetime") == datetime(2026, 8, 4, 2, 0)).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            )

        strat = StrategyDef(
            meta={"id": "test_fut_min", "name": "test_fut_min", "asset_types": ["futures"], "timeframes": ["1m"], "params": []},
            basic_filter={},
            entry_signals=[],
            exit_signals=[],
            stop_loss=None,
            trailing_stop=None,
            trailing_take_profit_activate=None,
            trailing_take_profit_drawdown=None,
            max_hold_days=None,
            filter_fn=None,
            filter_history_fn=None,
            source="custom",
            execution_backend="minute_filter",
            filter_minute_history_fn=_min_fn,
            lookback_days=5,
        )
        s_engine = StrategyEngine(strategy_dirs=[])
        s_engine._strategies["test_fut_min"] = strat
        svc = StrategyBacktestService(BacktestEngine(repo), s_engine)

        cfg = StrategyBacktestConfig(
            strategy_id="test_fut_min",
            symbols=["RB888.SHFE"],
            start=td1,
            end=td2,
            asset_type="futures",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            slippage_ticks=0,
        )
        res = svc.run(cfg)
        assert res.error is None
        assert res.futures_metrics is not None
        # Daily window strictly < trading_date (no look-ahead)
        assert observed_daily_max_dates[0] == td1 - timedelta(days=1)
        assert observed_daily_max_dates[1] == td1
        # Night timestamps 00:30 & 02:00 preserved as Beijing wall-clock (not shifted to 08:30 / 10:00)
        assert datetime(2026, 8, 4, 0, 30) in observed_dts
        assert datetime(2026, 8, 4, 2, 0) in observed_dts
        # Opened at 00:30 (3505) and closed at 09:00 (3520) on same trading_date td1 -> close_today_fee = 20.0
        assert len(res.trades) == 1
        assert res.trades[0]["entry_price"] == pytest.approx(3505.0)
        assert res.trades[0]["exit_price"] == pytest.approx(3520.0)
        assert res.trades[0]["offset_flag"] == "close_today"
        assert res.futures_metrics["close_today_fee"] == pytest.approx(20.0)
    finally:
        store.close()


def test_ac09_missing_minute_partition_fail_closed(tmp_path: Path):
    store = DataStore(tmp_path, defer_database=True)
    repo = KlineRepository(store)
    try:
        td1 = date(2026, 8, 10)
        td2 = date(2026, 8, 11)
        repo.save_futures_instruments(pl.DataFrame([_rb_inst("RB2610.SHFE")]))
        repo.save_futures_daily(pl.DataFrame([_dbar("RB2610.SHFE", td1, 3500.0), _dbar("RB2610.SHFE", td2, 3510.0)]))
        # Only td1 has minute data; td2 is missing!
        repo.save_futures_minute(
            pl.DataFrame([_mbar("RB2610.SHFE", datetime(2026, 8, 10, 9, 0), td1, 3500, 3505, 3495, 3500)]),
            period="1m",
        )
        strat = StrategyDef(
            meta={"id": "test_fut_min_miss", "name": "test_fut_min_miss", "asset_types": ["futures"], "timeframes": ["1d"], "params": []},
            basic_filter={},
            entry_signals=[],
            exit_signals=[],
            stop_loss=None,
            trailing_stop=None,
            trailing_take_profit_activate=None,
            trailing_take_profit_drawdown=None,
            max_hold_days=None,
            filter_fn=None,
            source="custom",
            execution_backend="python_history_legacy",
            filter_history_fn=lambda df, p: df,
            lookback_days=5,
        )
        cfg = StrategyBacktestConfig(
            strategy_id="test_fut_min_miss",
            symbols=["RB2610.SHFE"],
            start=td1,
            end=td2,
            asset_type="futures",
            minute_fill=True,
        )
        with pytest.raises(FuturesMissingDataError) as exc_info:
            preflight_futures_backtest(repo, cfg, strat)
        miss = exc_info.value.missing_data["missing_minute_bars"]
        assert len(miss) == 1
        assert miss[0]["symbol"] == "RB2610.SHFE"
        assert miss[0]["missing_trading_dates"] == [td2.isoformat()]
    finally:
        store.close()


def test_ac09_minute_fill_daily_signal_intraday_stop_and_night_roll_open(tmp_path: Path):
    """AC-09: minute_fill=True with daily strategy executes night 21:00 roll_open and
    triggers intraday minute stop_loss on the exact minute bar."""
    store = DataStore(tmp_path, defer_database=True)
    repo = KlineRepository(store)
    try:
        td0 = date(2026, 8, 3)
        td1 = date(2026, 8, 4)
        td2 = date(2026, 8, 5)
        repo.save_futures_instruments(
            pl.DataFrame(
                [
                    _rb_inst("RB888.SHFE", contract_type="main"),
                    _rb_inst("RB2605.SHFE"),
                    _rb_inst("RB2610.SHFE"),
                ]
            )
        )
        # Rollover from RB2605 -> RB2610 on td2
        repo.save_futures_rollover(
            pl.DataFrame(
                [
                    {
                        "main_symbol": "RB888.SHFE",
                        "trade_date": td2,
                        "from_symbol": "RB2605.SHFE",
                        "to_symbol": "RB2610.SHFE",
                        "roll_gap": 100.0,
                        "roll_ratio": 1.0,
                    }
                ]
            )
        )
        repo.save_futures_daily(
            pl.DataFrame(
                [
                    _dbar("RB888.SHFE", td0, 3500.0),
                    _dbar("RB888.SHFE", td1, 3510.0),
                    _dbar("RB888.SHFE", td2, 3600.0),
                    _dbar("RB2605.SHFE", td0, 3500.0),
                    _dbar("RB2605.SHFE", td1, 3510.0),
                    _dbar("RB2605.SHFE", td2, 3520.0),
                    _dbar("RB2610.SHFE", td0, 3600.0),
                    _dbar("RB2610.SHFE", td1, 3610.0),
                    _dbar("RB2610.SHFE", td2, 3620.0),
                ]
            )
        )
        # Minute bars:
        # td0: 21:00, 09:00
        # td1: open_t+1 enters RB2605 at 2026-08-03 21:00 open 3500
        # td2: roll_open rolls RB2605->RB2610 at 2026-08-04 21:00 open (3520 -> 3620),
        #      then at 2026-08-05 09:05 RB2610 drops to 3500 (-3.3% <= -2% stop_loss) -> triggers minute stop_loss!
        min_rows = [
            _mbar("RB2605.SHFE", datetime(2026, 8, 2, 21, 0), td0, 3500, 3505, 3495, 3500),
            _mbar("RB2605.SHFE", datetime(2026, 8, 3, 9, 0), td0, 3500, 3505, 3495, 3500),
            _mbar("RB2605.SHFE", datetime(2026, 8, 3, 21, 0), td1, 3500, 3510, 3495, 3505),
            _mbar("RB2605.SHFE", datetime(2026, 8, 4, 9, 0), td1, 3505, 3515, 3500, 3510),
            _mbar("RB2605.SHFE", datetime(2026, 8, 4, 21, 0), td2, 3520, 3525, 3515, 3520),
            _mbar("RB2605.SHFE", datetime(2026, 8, 5, 9, 5), td2, 3520, 3525, 3515, 3520),
            _mbar("RB2610.SHFE", datetime(2026, 8, 4, 21, 0), td2, 3620, 3625, 3615, 3620),
            _mbar("RB2610.SHFE", datetime(2026, 8, 5, 9, 5), td2, 3610, 3615, 3500, 3510),
        ]
        repo.save_futures_minute(pl.DataFrame(min_rows), period="1m")

        strat = StrategyDef(
            meta={"id": "test_min_fill", "name": "test_min_fill", "asset_types": ["futures"], "timeframes": ["1d"], "params": []},
            basic_filter={},
            entry_signals=[],
            exit_signals=[],
            stop_loss=-0.02,
            trailing_stop=None,
            trailing_take_profit_activate=None,
            trailing_take_profit_drawdown=None,
            max_hold_days=None,
            filter_fn=None,
            source="custom",
            execution_backend="python_history_legacy",
            filter_history_fn=lambda df, p: df.with_columns(
                (pl.col("date") == td0).alias("signal_entry_long"),
                pl.lit(False).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            ),
            lookback_days=5,
        )
        s_engine = StrategyEngine(strategy_dirs=[])
        s_engine._strategies["test_min_fill"] = strat
        svc = StrategyBacktestService(BacktestEngine(repo), s_engine)

        cfg = StrategyBacktestConfig(
            strategy_id="test_min_fill",
            symbols=["RB888.SHFE"],
            start=td0,
            end=td2,
            asset_type="futures",
            minute_fill=True,
            entry_fill="open_t+1",
            roll_timing="roll_open",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            slippage_ticks=0,
        )
        res = svc.run(cfg)
        assert res.error is None
        roll_trades = [t for t in res.trades if t["exit_reason"] == "rollover"]
        stop_trades = [t for t in res.trades if t["exit_reason"] == "stop_loss"]
        assert len(roll_trades) == 1
        assert roll_trades[0]["symbol"] == "RB2605.SHFE"
        assert roll_trades[0]["exit_date"] == "2026-08-04 21:00:00"
        assert roll_trades[0]["exit_price"] == pytest.approx(3520.0)
        assert len(stop_trades) == 1
        assert stop_trades[0]["symbol"] == "RB2610.SHFE"
        assert stop_trades[0]["exit_date"] == "2026-08-05 09:05:00"
        # 3620 * 0.98 = 3547.6 -> rounded to price_tick=1.0 -> 3548.0 by F5 FuturesAccount
        assert stop_trades[0]["exit_price"] == pytest.approx(3548.0)
    finally:
        store.close()


def test_p1_3_minute_filter_target_position_cross_day_exit(tmp_path: Path):
    """P1-3: target_position minute_filter holding 1 at end of day 1 and switching to 0 on day 2
    bar 0 must emit exit_long and close the position instead of staying stuck."""
    store = DataStore(tmp_path, defer_database=True)
    repo = KlineRepository(store)
    try:
        td1 = date(2026, 8, 12)
        td2 = date(2026, 8, 13)
        repo.save_futures_instruments(pl.DataFrame([_rb_inst("RB2610.SHFE")]))
        repo.save_futures_daily(
            pl.DataFrame([_dbar("RB2610.SHFE", td1, 3500.0), _dbar("RB2610.SHFE", td2, 3550.0)])
        )
        repo.save_futures_minute(
            pl.DataFrame(
                [
                    _mbar("RB2610.SHFE", datetime(2026, 8, 12, 9, 0), td1, 3500, 3505, 3495, 3500),
                    _mbar("RB2610.SHFE", datetime(2026, 8, 12, 9, 1), td1, 3501, 3506, 3499, 3501),
                    _mbar("RB2610.SHFE", datetime(2026, 8, 12, 9, 5), td1, 3502, 3508, 3500, 3505),
                    _mbar("RB2610.SHFE", datetime(2026, 8, 13, 9, 0), td2, 3540, 3545, 3535, 3542),
                    _mbar("RB2610.SHFE", datetime(2026, 8, 13, 9, 5), td2, 3550, 3555, 3545, 3550),
                ]
            ),
            period="1m",
        )

        def _tp_fn(history: pl.DataFrame, params: dict) -> pl.DataFrame:
            # Day 1: 09:00 -> 0, 09:01 & 09:05 -> 1 (enters at 09:05 open);
            # Day 2: 09:00 -> 0 (cross-day 1 -> 0 transition triggers exit_long, fills at 09:05 open)
            return history.with_columns(
                pl.when(
                    (pl.col("datetime") >= datetime(2026, 8, 12, 9, 1))
                    & (pl.col("datetime") < datetime(2026, 8, 13, 0, 0))
                )
                .then(pl.lit(1, dtype=pl.Int8))
                .otherwise(pl.lit(0, dtype=pl.Int8))
                .alias("target_position")
            )

        strat = StrategyDef(
            meta={"id": "test_tp_cross_day", "name": "test_tp_cross_day", "asset_types": ["futures"], "timeframes": ["1m"], "params": []},
            basic_filter={},
            entry_signals=[],
            exit_signals=[],
            stop_loss=None,
            trailing_stop=None,
            trailing_take_profit_activate=None,
            trailing_take_profit_drawdown=None,
            max_hold_days=None,
            filter_fn=None,
            filter_history_fn=None,
            filter_minute_history_fn=_tp_fn,
            source="custom",
            execution_backend="minute_filter",
            lookback_days=5,
        )
        s_engine = StrategyEngine(strategy_dirs=[])
        s_engine._strategies["test_tp_cross_day"] = strat
        svc = StrategyBacktestService(BacktestEngine(repo), s_engine)

        cfg = StrategyBacktestConfig(
            strategy_id="test_tp_cross_day",
            symbols=["RB2610.SHFE"],
            start=td1,
            end=td2,
            asset_type="futures",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            slippage_ticks=0,
        )
        res = svc.run(cfg)
        assert res.error is None
        assert len(res.trades) == 1
        assert res.trades[0]["exit_reason"] == "signal"
        assert res.trades[0]["entry_price"] == pytest.approx(3502.0)
        assert res.trades[0]["exit_price"] == pytest.approx(3550.0)
        assert res.trades[0]["exit_date"] == "2026-08-13 09:05:00"
    finally:
        store.close()


def test_p1_3_mixed_night_and_day_only_symbols_no_early_fill_or_future_mark(tmp_path: Path):
    """P1-3: Mixed night-session (RB, 21:00) + day-only (IF, 09:30) minute backtest must NOT
    fill IF at 21:00 or leak IF's daily close during RB's night session."""
    store = DataStore(tmp_path, defer_database=True)
    repo = KlineRepository(store)
    try:
        td0 = date(2026, 8, 17)
        td1 = date(2026, 8, 18)
        if_inst = {
            **_rb_inst("IF2609.CFFEX"),
            "exchange": "CFFEX",
            "product_id": "IF",
            "multiplier": 300.0,
            "price_tick": 0.2,
            "margin_ratio": 0.12,
            "limit_ratio": 0.10,
            "session_profile": "CFFEX_EQUITY",
        }
        repo.save_futures_instruments(pl.DataFrame([_rb_inst("RB2610.SHFE"), if_inst]))
        # Give IF a deliberately different daily open (4200) and close (4500) vs its 09:30 minute open (4010)
        # so any daily fallback would be immediately visible.
        repo.save_futures_daily(
            pl.DataFrame(
                [
                    _dbar("RB2610.SHFE", td0, 3500.0),
                    _dbar("RB2610.SHFE", td1, 3520.0),
                    _dbar("IF2609.CFFEX", td0, 4000.0),
                    {
                        **_dbar("IF2609.CFFEX", td1, 4500.0),
                        "open": 4200.0,
                        "close": 4500.0,
                        "settlement_price": 4500.0,
                        "pre_settlement": 4000.0,
                    },
                ]
            )
        )
        repo.save_futures_minute(
            pl.DataFrame(
                [
                    _mbar("RB2610.SHFE", datetime(2026, 8, 16, 21, 0), td0, 3500, 3505, 3495, 3500),
                    _mbar("IF2609.CFFEX", datetime(2026, 8, 17, 9, 30), td0, 4000, 4005, 3995, 4000),
                    # td1: RB opens at 21:00 night; IF opens at 09:30 day (with open=4010)
                    _mbar("RB2610.SHFE", datetime(2026, 8, 17, 21, 0), td1, 3510, 3515, 3505, 3512),
                    _mbar("RB2610.SHFE", datetime(2026, 8, 18, 9, 30), td1, 3515, 3520, 3510, 3518),
                    _mbar("RB2610.SHFE", datetime(2026, 8, 18, 15, 0), td1, 3518, 3525, 3515, 3520),
                    _mbar("IF2609.CFFEX", datetime(2026, 8, 18, 9, 30), td1, 4010, 4015, 4005, 4012),
                    _mbar("IF2609.CFFEX", datetime(2026, 8, 18, 15, 0), td1, 4020, 4025, 4015, 4022),
                ]
            ),
            period="1m",
        )

        strat = StrategyDef(
            meta={"id": "test_mixed_sessions", "name": "test_mixed_sessions", "asset_types": ["futures"], "timeframes": ["1d"], "params": []},
            basic_filter={},
            entry_signals=[],
            exit_signals=[],
            stop_loss=None,
            trailing_stop=None,
            trailing_take_profit_activate=None,
            trailing_take_profit_drawdown=None,
            max_hold_days=1,
            filter_fn=None,
            source="custom",
            execution_backend="python_history_legacy",
            filter_history_fn=lambda df, p: df.with_columns(
                (pl.col("date") == td0).alias("signal_entry_long"),
                pl.lit(False).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            ),
            lookback_days=5,
        )
        s_engine = StrategyEngine(strategy_dirs=[])
        s_engine._strategies["test_mixed_sessions"] = strat
        svc = StrategyBacktestService(BacktestEngine(repo), s_engine)

        cfg = StrategyBacktestConfig(
            strategy_id="test_mixed_sessions",
            symbols=["RB2610.SHFE", "IF2609.CFFEX"],
            start=td0,
            end=td1,
            asset_type="futures",
            minute_fill=True,
            entry_fill="open_t+1",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            initial_capital=1_000_000.0,
            slippage_ticks=0,
        )
        res = svc.run(cfg)
        assert res.error is None
        by_sym = {t["symbol"]: t for t in res.trades}
        assert set(by_sym.keys()) == {"RB2610.SHFE", "IF2609.CFFEX"}
        # RB filled at 21:00 night open (3510), IF filled at 09:30 day open (4010, NOT 4200 daily open!)
        assert by_sym["RB2610.SHFE"]["entry_price"] == pytest.approx(3510.0)
        assert by_sym["IF2609.CFFEX"]["entry_price"] == pytest.approx(4010.0)
        # IF closed at its 15:00 minute close (4022), NOT daily close 4500
        assert by_sym["IF2609.CFFEX"]["exit_price"] == pytest.approx(4022.0)
        assert by_sym["IF2609.CFFEX"]["exit_date"] == "2026-08-18 15:00:00"
    finally:
        store.close()
