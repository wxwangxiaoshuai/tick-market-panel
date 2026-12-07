"""Comprehensive unit & integration tests for China futures margin backtest (AC-01~AC-08, NFR-01)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from app.backtest.engine import BacktestEngine
from app.backtest.futures_simulator import (
    FuturesMissingDataError,
    FuturesSimulator,
    generate_futures_signals,
    preflight_futures_backtest,
)
from app.backtest.strategy import StrategyBacktestConfig, StrategyBacktestService
from app.repository import DataStore, KlineRepository
from app.strategy.engine import StrategyDef, StrategyEngine


def _make_repo(tmp_path: Path) -> tuple[DataStore, KlineRepository]:
    store = DataStore(tmp_path, defer_database=True)
    return store, KlineRepository(store)


def _seed_instruments(repo: KlineRepository, rows: list[dict]) -> None:
    repo.save_futures_instruments(pl.DataFrame(rows))


def _rb_inst(
    symbol: str,
    *,
    contract_type: str = "contract",
    multiplier: float = 10.0,
    price_tick: float = 1.0,
    margin_ratio: float = 0.10,
    limit_ratio: float = 0.08,
    fee_type: str = "per_lot",
    open_fee: float = 5.0,
    close_fee: float = 5.0,
    close_today_fee: float = 15.0,
    expire_date: date | None = None,
) -> dict:
    return {
        "symbol": symbol,
        "exchange": "SHFE",
        "product_id": "RB",
        "contract_type": contract_type,
        "name": symbol,
        "multiplier": multiplier,
        "price_tick": price_tick,
        "margin_ratio": margin_ratio,
        "limit_ratio": limit_ratio,
        "session_profile": "NIGHT_2300",
        "fee_type": fee_type,
        "open_fee": open_fee,
        "close_fee": close_fee,
        "close_today_fee": close_today_fee,
        "listing_date": date(2025, 1, 1),
        "expire_date": expire_date,
        "underlying_symbol": None,
        "updated_at": 1,
    }


def _bar(
    symbol: str,
    d: date,
    o: float,
    h: float,
    lo: float,
    c: float,
    *,
    settlement_price: float | None = None,
    pre_settlement: float | None = None,
    volume: float = 10000.0,
    open_interest: float = 50000.0,
) -> dict:
    return {
        "symbol": symbol,
        "date": d,
        "open": o,
        "high": h,
        "low": lo,
        "close": c,
        "volume": volume,
        "amount": c * volume * 10.0,
        "open_interest": open_interest,
        "oi_change": 0.0,
        "settlement_price": settlement_price,
        "pre_settlement": pre_settlement if pre_settlement is not None else o,
    }


def _make_dummy_strategy(
    strategy_id: str,
    filter_history_fn,
    *,
    rollover_adjust: str = "back_diff",
    risk: dict | None = None,
) -> StrategyDef:
    r = risk or {}
    return StrategyDef(
        meta={
            "id": strategy_id,
            "name": strategy_id,
            "asset_types": ["futures"],
            "timeframes": ["1d"],
            "params": [],
            "risk": r,
        },
        basic_filter={},
        entry_signals=[],
        exit_signals=[],
        stop_loss=r.get("stop_loss"),
        trailing_stop=None,
        trailing_take_profit_activate=None,
        trailing_take_profit_drawdown=None,
        max_hold_days=None,
        filter_fn=None,
        filter_history_fn=filter_history_fn,
        source="custom",
        execution_backend="python_history_legacy",
        take_profit=r.get("take_profit"),
        rollover_adjust=rollover_adjust,
        lookback_days=10,
    )


def _trading_days(start: date, count: int) -> list[date]:
    out: list[date] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


# ================================================================
# AC-01: Signal/fill separation + no look-ahead perturbation invariance
# ================================================================


def test_ac01_signal_fill_separation_and_no_lookahead(tmp_path: Path):
    store, repo = _make_repo(tmp_path)
    try:
        days = _trading_days(date(2026, 1, 5), 6)
        _seed_instruments(
            repo,
            [
                _rb_inst("RB888.SHFE", contract_type="main"),
                _rb_inst("RB2605.SHFE"),
                _rb_inst("RB2610.SHFE"),
            ],
        )
        # Rollover on day 4 with a big +200 price gap between RB2605 (3500) and RB2610 (3700)
        repo.save_futures_rollover(
            pl.DataFrame(
                [
                    {
                        "main_symbol": "RB888.SHFE",
                        "trade_date": days[4],
                        "from_symbol": "RB2605.SHFE",
                        "to_symbol": "RB2610.SHFE",
                        "roll_gap": 200.0,
                        "roll_ratio": 3700.0 / 3500.0,
                    }
                ]
            )
        )
        # Main contract tracks RB2605 on days 0..3 and RB2610 on days 4..5
        daily_rows = [
            _bar("RB888.SHFE", days[0], 3500, 3520, 3490, 3510, settlement_price=3505, pre_settlement=3500),
            _bar("RB888.SHFE", days[1], 3510, 3540, 3500, 3530, settlement_price=3525, pre_settlement=3505),
            _bar("RB888.SHFE", days[2], 3530, 3560, 3520, 3550, settlement_price=3545, pre_settlement=3525),
            _bar("RB888.SHFE", days[3], 3550, 3570, 3540, 3560, settlement_price=3555, pre_settlement=3545),
            _bar("RB888.SHFE", days[4], 3760, 3780, 3750, 3770, settlement_price=3765, pre_settlement=3755),
            _bar("RB888.SHFE", days[5], 3770, 3790, 3760, 3780, settlement_price=3775, pre_settlement=3765),
            # Real contract RB2605 (raw price ~3500, NOT back-adjusted 3700!)
            _bar("RB2605.SHFE", days[0], 3500, 3520, 3490, 3510, settlement_price=3505, pre_settlement=3500),
            _bar("RB2605.SHFE", days[1], 3510, 3540, 3500, 3530, settlement_price=3525, pre_settlement=3505),
            _bar("RB2605.SHFE", days[2], 3530, 3560, 3520, 3550, settlement_price=3545, pre_settlement=3525),
            _bar("RB2605.SHFE", days[3], 3550, 3570, 3540, 3560, settlement_price=3555, pre_settlement=3545),
            _bar("RB2605.SHFE", days[4], 3560, 3580, 3550, 3570, settlement_price=3565, pre_settlement=3555),
            # Real contract RB2610
            _bar("RB2610.SHFE", days[4], 3760, 3780, 3750, 3770, settlement_price=3765, pre_settlement=3755),
            _bar("RB2610.SHFE", days[5], 3770, 3790, 3760, 3780, settlement_price=3775, pre_settlement=3765),
        ]
        repo.save_futures_daily(pl.DataFrame(daily_rows))

        def _sig_fn(df: pl.DataFrame, params: dict) -> pl.DataFrame:
            return df.with_columns(
                (pl.col("date") == days[0]).alias("signal_entry_long"),
                (pl.col("date") == days[2]).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            )

        strat = _make_dummy_strategy("test_ac01", _sig_fn)
        cfg = StrategyBacktestConfig(
            strategy_id="test_ac01",
            symbols=["RB888.SHFE"],
            start=days[0],
            end=days[3],
            asset_type="futures",
            entry_fill="open_t+1",
            position_sizing_mode="fixed_lots",
            fixed_lots=2,
            slippage_ticks=1,
        )
        prepared = preflight_futures_backtest(repo, cfg, strat)
        _, sigs = generate_futures_signals(prepared, strat, cfg, window_end=days[3])
        sim = FuturesSimulator()
        out = sim.run_daily(prepared, sigs, cfg)

        assert len(out["trades"]) == 1
        tr = out["trades"][0]
        assert tr["contract_symbol"] == "RB2605.SHFE"
        assert tr["signal_symbol"] == "RB888.SHFE"
        assert tr["entry_date"] == days[1].isoformat()
        assert tr["exit_date"] == days[3].isoformat()
        # Filled at raw RB2605 open (3510) + 1 tick slippage = 3511 (NOT adjusted 3710!)
        assert tr["entry_price"] == pytest.approx(3511.0)
        # Exited at raw RB2605 open (3550) - 1 tick slippage = 3549
        assert tr["exit_price"] == pytest.approx(3549.0)

        # Future perturbation invariance: mutating days[4..5] & rollover on days[4] must not alter days[0..3]
        repo.save_futures_rollover(
            pl.DataFrame(
                [
                    {
                        "main_symbol": "RB888.SHFE",
                        "trade_date": days[4],
                        "from_symbol": "RB2605.SHFE",
                        "to_symbol": "RB2610.SHFE",
                        "roll_gap": 999.0,
                        "roll_ratio": 1.5,
                    }
                ]
            )
        )
        prepared2 = preflight_futures_backtest(repo, cfg, strat)
        _, sigs2 = generate_futures_signals(prepared2, strat, cfg, window_end=days[3])
        out2 = sim.run_daily(prepared2, sigs2, cfg)
        assert out2["trades"] == out["trades"]
        assert out2["equity_curve"] == out["equity_curve"]
    finally:
        store.close()


# ================================================================
# AC-02: Rollover bilateral cost & 3-branch same-day signal merge
# ================================================================


@pytest.mark.parametrize("scenario", ["roll_open", "roll_close", "same_day_exit", "same_day_reverse"])
def test_ac02_rollover_and_signal_merge(tmp_path: Path, scenario: str):
    store, repo = _make_repo(tmp_path)
    try:
        days = _trading_days(date(2026, 2, 2), 5)
        _seed_instruments(
            repo,
            [
                _rb_inst("RB888.SHFE", contract_type="main", open_fee=5.0, close_fee=5.0, close_today_fee=15.0),
                _rb_inst("RB2605.SHFE", open_fee=5.0, close_fee=5.0, close_today_fee=15.0),
                _rb_inst("RB2610.SHFE", open_fee=5.0, close_fee=5.0, close_today_fee=15.0),
            ],
        )
        repo.save_futures_rollover(
            pl.DataFrame(
                [
                    {
                        "main_symbol": "RB888.SHFE",
                        "trade_date": days[2],
                        "from_symbol": "RB2605.SHFE",
                        "to_symbol": "RB2610.SHFE",
                        "roll_gap": 100.0,
                        "roll_ratio": 1.03,
                    }
                ]
            )
        )
        rows = []
        for i, d in enumerate(days):
            rows.append(_bar("RB888.SHFE", d, 3500 + i * 10, 3520 + i * 10, 3490 + i * 10, 3510 + i * 10, settlement_price=3505 + i * 10, pre_settlement=3500 + i * 10))
            if i <= 2:
                rows.append(_bar("RB2605.SHFE", d, 3500 + i * 10, 3520 + i * 10, 3490 + i * 10, 3510 + i * 10, settlement_price=3505 + i * 10, pre_settlement=3500 + i * 10))
            if i >= 2:
                rows.append(_bar("RB2610.SHFE", d, 3600 + i * 10, 3620 + i * 10, 3590 + i * 10, 3610 + i * 10, settlement_price=3605 + i * 10, pre_settlement=3600 + i * 10))
        repo.save_futures_daily(pl.DataFrame(rows))

        def _sig_fn(df: pl.DataFrame, params: dict) -> pl.DataFrame:
            el = pl.col("date") == days[0]
            xl = pl.lit(False)
            es = pl.lit(False)
            xs = pl.lit(False)
            if scenario == "same_day_exit":
                # Signal on days[1] executes at open of days[2] (rollover day)
                xl = pl.col("date") == days[1]
            elif scenario == "same_day_reverse":
                es = pl.col("date") == days[1]
            return df.with_columns(
                el.alias("signal_entry_long"),
                xl.alias("signal_exit_long"),
                es.alias("signal_entry_short"),
                xs.alias("signal_exit_short"),
            )

        strat = _make_dummy_strategy(f"test_ac02_{scenario}", _sig_fn)
        cfg = StrategyBacktestConfig(
            strategy_id=f"test_ac02_{scenario}",
            symbols=["RB888.SHFE"],
            start=days[0],
            end=days[4],
            asset_type="futures",
            entry_fill="open_t+1",
            roll_timing="roll_close" if scenario == "roll_close" else "roll_open",
            position_sizing_mode="fixed_lots",
            fixed_lots=2,
            slippage_ticks=1,
        )
        prepared = preflight_futures_backtest(repo, cfg, strat)
        _, sigs = generate_futures_signals(prepared, strat, cfg, window_end=days[4])
        out = FuturesSimulator().run_daily(prepared, sigs, cfg)
        fm = out["futures_metrics"]

        if scenario in ("roll_open", "roll_close"):
            assert fm["rollover_count"] == 1
            # 2 lots * (close_fee 5 + open_fee 5) + 2 lots * 10 mult * 1 tick * 2 legs = 20 + 40 = 60
            assert fm["rollover_cost"] == pytest.approx(60.0)
            assert any(t["exit_reason"] == "rollover" and t["contract_symbol"] == "RB2605.SHFE" for t in out["trades"])
            assert "rollover" in out["equity_curve"][2]["events"]
        elif scenario == "same_day_exit":
            assert fm["rollover_count"] == 0
            assert len(out["trades"]) == 1
            assert out["trades"][0]["exit_reason"] == "signal"
            assert out["trades"][0]["contract_symbol"] == "RB2605.SHFE"
        elif scenario == "same_day_reverse":
            assert fm["rollover_count"] == 0
            assert len(out["trades"]) == 1
            assert out["trades"][0]["exit_reason"] == "reverse"
            assert out["trades"][0]["contract_symbol"] == "RB2605.SHFE"
            # Verify short position is held on RB2610 (non-zero margin on days[2])
            assert out["equity_curve"][2]["margin_used"] > 0
    finally:
        store.close()


# ================================================================
# AC-03: Concrete contract no rollover + contract_expiry force close
# ================================================================


def test_ac03_concrete_contract_expiry_force_close(tmp_path: Path):
    store, repo = _make_repo(tmp_path)
    try:
        days = _trading_days(date(2026, 3, 2), 5)
        _seed_instruments(repo, [_rb_inst("RB2605.SHFE", expire_date=days[3])])
        repo.save_futures_daily(
            pl.DataFrame(
                [
                    _bar("RB2605.SHFE", d, 3500 - i * 10, 3510 - i * 10, 3490 - i * 10, 3500 - i * 10, settlement_price=3500 - i * 10, pre_settlement=3500)
                    for i, d in enumerate(days)
                ]
            )
        )

        def _sig_fn(df: pl.DataFrame, params: dict) -> pl.DataFrame:
            # Enter short on days[0], and try to enter again on days[3] (after expiry!)
            return df.with_columns(
                pl.lit(False).alias("signal_entry_long"),
                pl.lit(False).alias("signal_exit_long"),
                pl.col("date").is_in([days[0], days[3]]).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            )

        strat = _make_dummy_strategy("test_ac03", _sig_fn)
        cfg = StrategyBacktestConfig(
            strategy_id="test_ac03",
            symbols=["RB2605.SHFE"],
            start=days[0],
            end=days[4],
            asset_type="futures",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            slippage_ticks=0,
        )
        prepared = preflight_futures_backtest(repo, cfg, strat)
        _, sigs = generate_futures_signals(prepared, strat, cfg, window_end=days[4])
        out = FuturesSimulator().run_daily(prepared, sigs, cfg)

        assert len(out["trades"]) == 1
        assert out["trades"][0]["side"] == "short"
        assert out["trades"][0]["exit_reason"] == "contract_expiry"
        assert out["trades"][0]["exit_date"] == days[3].isoformat()
        # No new position opened on days[4] after expiry
        assert out["equity_curve"][4]["margin_used"] == 0.0
    finally:
        store.close()


# ================================================================
# AC-04: Limit-up block, T+0 close_today_fee, short stop_loss & take_profit
# ================================================================


def test_ac04_limit_block_t0_fee_and_short_stops(tmp_path: Path):
    store, repo = _make_repo(tmp_path)
    try:
        days = _trading_days(date(2026, 4, 1), 6)
        _seed_instruments(
            repo,
            [_rb_inst("RB2610.SHFE", open_fee=5.0, close_fee=5.0, close_today_fee=25.0, limit_ratio=0.05)],
        )
        # days[1]: one-line limit up (3500 * 1.05 = 3675) -> buy blocked!
        # days[2]: normal open 3600 -> short entry; high 3700 (>= 3600 * 1.02 = 3672) -> T+0 stop_loss same day!
        # days[4]: short entry at 3600; days[5]: low 3450 (<= 3600 * 0.97 = 3492) -> take_profit!
        repo.save_futures_daily(
            pl.DataFrame(
                [
                    _bar("RB2610.SHFE", days[0], 3500, 3510, 3490, 3500, settlement_price=3500, pre_settlement=3500),
                    _bar("RB2610.SHFE", days[1], 3675, 3675, 3675, 3675, settlement_price=3675, pre_settlement=3500),
                    _bar("RB2610.SHFE", days[2], 3600, 3700, 3590, 3650, settlement_price=3650, pre_settlement=3675),
                    _bar("RB2610.SHFE", days[3], 3600, 3610, 3590, 3600, settlement_price=3600, pre_settlement=3650),
                    _bar("RB2610.SHFE", days[4], 3600, 3610, 3590, 3600, settlement_price=3600, pre_settlement=3600),
                    _bar("RB2610.SHFE", days[5], 3580, 3590, 3450, 3480, settlement_price=3480, pre_settlement=3600),
                ]
            )
        )

        def _sig_fn(df: pl.DataFrame, params: dict) -> pl.DataFrame:
            return df.with_columns(
                (pl.col("date") == days[0]).alias("signal_entry_long"),   # attempts open on limit-up days[1]
                pl.lit(False).alias("signal_exit_long"),
                pl.col("date").is_in([days[1], days[3]]).alias("signal_entry_short"),  # opens on days[2] & days[4]
                pl.lit(False).alias("signal_exit_short"),
            )

        strat = _make_dummy_strategy(
            "test_ac04",
            _sig_fn,
            risk={"stop_loss": 0.02, "take_profit": 0.03},
        )
        cfg = StrategyBacktestConfig(
            strategy_id="test_ac04",
            symbols=["RB2610.SHFE"],
            start=days[0],
            end=days[5],
            asset_type="futures",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            slippage_ticks=1,
        )
        prepared = preflight_futures_backtest(repo, cfg, strat)
        _, sigs = generate_futures_signals(prepared, strat, cfg, window_end=days[5])
        out = FuturesSimulator().run_daily(
            prepared, sigs, cfg, stop_loss=0.02, take_profit=0.03
        )
        fm = out["futures_metrics"]

        # Limit-up blocked the long entry on days[1]
        assert fm["limit_reject_count"] == 1
        # Two short trades closed: first by T+0 stop_loss, second by T+1 take_profit
        assert len(out["trades"]) == 2
        assert out["trades"][0]["exit_reason"] == "stop_loss"
        assert out["trades"][0]["offset_flag"] == "close_today"
        assert out["trades"][1]["exit_reason"] == "take_profit"
        assert out["trades"][1]["offset_flag"] == "close_yesterday"
        # Close-today fee = 25.0; total_commission = 5 (open1) + 25 (ct1) + 5 (open2) + 5 (cy2) = 40.0
        assert fm["close_today_fee"] == pytest.approx(25.0)
        assert fm["total_commission"] == pytest.approx(40.0)
        assert fm["close_today_fee_ratio"] == pytest.approx(25.0 / 40.0)
    finally:
        store.close()


# ================================================================
# AC-05: Three position sizing modes & margin_reject_count
# ================================================================


@pytest.mark.parametrize(
    ("mode", "extra", "expected_lots"),
    [
        ("fixed_lots", {"fixed_lots": 3}, 3),
        # equity=100_000, unit_notional=4000*10=40_000, unit_margin=4000 -> floor(100_000*0.20 / 4000) = 5
        ("margin_pct", {"margin_pct_per_trade": 0.20}, 5),
        # floor(100_000*0.80 / 40_000) = 2
        ("notional_pct", {"notional_pct_per_trade": 0.80}, 2),
    ],
)
def test_ac05_position_sizing_modes(tmp_path: Path, mode: str, extra: dict, expected_lots: int):
    store, repo = _make_repo(tmp_path)
    try:
        days = _trading_days(date(2026, 5, 4), 4)
        _seed_instruments(repo, [_rb_inst("RB2610.SHFE", multiplier=10.0, margin_ratio=0.10, open_fee=0.0, close_fee=0.0, close_today_fee=0.0)])
        repo.save_futures_daily(
            pl.DataFrame(
                [_bar("RB2610.SHFE", d, 4000, 4010, 3990, 4000, settlement_price=4000, pre_settlement=4000) for d in days]
            )
        )

        def _sig_fn(df: pl.DataFrame, params: dict) -> pl.DataFrame:
            return df.with_columns(
                (pl.col("date") == days[0]).alias("signal_entry_long"),
                (pl.col("date") == days[2]).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            )

        strat = _make_dummy_strategy("test_ac05", _sig_fn)
        cfg = StrategyBacktestConfig(
            strategy_id="test_ac05",
            symbols=["RB2610.SHFE"],
            start=days[0],
            end=days[3],
            asset_type="futures",
            initial_capital=100_000.0,
            position_sizing_mode=mode,
            slippage_ticks=0,
            **extra,
        )
        prepared = preflight_futures_backtest(repo, cfg, strat)
        _, sigs = generate_futures_signals(prepared, strat, cfg, window_end=days[3])
        out = FuturesSimulator().run_daily(prepared, sigs, cfg)
        assert len(out["trades"]) == 1
        assert out["trades"][0]["lots"] == expected_lots

        # Insufficient capital (< 1 lot margin = 4000) -> margin_reject_count == 1
        cfg_low = StrategyBacktestConfig(
            strategy_id="test_ac05",
            symbols=["RB2610.SHFE"],
            start=days[0],
            end=days[3],
            asset_type="futures",
            initial_capital=1_000.0,
            position_sizing_mode=mode,
            slippage_ticks=0,
            **extra,
        )
        out_low = FuturesSimulator().run_daily(prepared, sigs, cfg_low)
        assert len(out_low["trades"]) == 0
        assert out_low["futures_metrics"]["margin_reject_count"] == 1
    finally:
        store.close()


# ================================================================
# AC-06 & AC-07: Dual force-close policy at T+1 open + settlement fallback
# ================================================================


@pytest.mark.parametrize("policy", ["auto_reduce", "stop_on_liquidation"])
def test_ac06_and_ac07_force_close_and_settlement_fallback(tmp_path: Path, policy: str):
    store, repo = _make_repo(tmp_path)
    try:
        days = _trading_days(date(2026, 6, 1), 5)
        _seed_instruments(
            repo,
            [_rb_inst("RB2610.SHFE", multiplier=10.0, margin_ratio=0.10, limit_ratio=0.30, open_fee=0.0, close_fee=0.0, close_today_fee=0.0)],
        )
        # Capital = 50_000, buy 10 lots at 4000 -> margin = 40_000 (risk=80%)
        # days[1] settlement drops to 3850 -> loss = 15_000, equity = 35_000, margin = 38_500 -> risk = 110% >= 100%!
        # days[2] open = 3850 -> T+1 open executes force close!
        # days[2] and days[3] omit settlement_price -> close_fallback!
        repo.save_futures_daily(
            pl.DataFrame(
                [
                    _bar("RB2610.SHFE", days[0], 4000, 4010, 3990, 4000, settlement_price=4000, pre_settlement=4000),
                    _bar("RB2610.SHFE", days[1], 4000, 4010, 3840, 3850, settlement_price=3850, pre_settlement=4000),
                    _bar("RB2610.SHFE", days[2], 3850, 3860, 3840, 3850, settlement_price=None, pre_settlement=3850),
                    _bar("RB2610.SHFE", days[3], 3860, 3880, 3850, 3870, settlement_price=None, pre_settlement=3850),
                    _bar("RB2610.SHFE", days[4], 3870, 3890, 3860, 3880, settlement_price=3880, pre_settlement=3870),
                ]
            )
        )

        def _sig_fn(df: pl.DataFrame, params: dict) -> pl.DataFrame:
            return df.with_columns(
                (pl.col("date") == days[0]).alias("signal_entry_long"),
                pl.lit(False).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            )

        strat = _make_dummy_strategy("test_ac06", _sig_fn)
        cfg = StrategyBacktestConfig(
            strategy_id="test_ac06",
            symbols=["RB2610.SHFE"],
            start=days[0],
            end=days[4],
            asset_type="futures",
            initial_capital=50_000.0,
            position_sizing_mode="fixed_lots",
            fixed_lots=10,
            max_margin_ratio=0.90,
            slippage_ticks=0,
            warning_ratio=0.80,
            force_close_ratio=1.00,
            force_close_policy=policy,
        )
        prepared = preflight_futures_backtest(repo, cfg, strat)
        _, sigs = generate_futures_signals(prepared, strat, cfg, window_end=days[4])
        out = FuturesSimulator().run_daily(prepared, sigs, cfg)
        fm = out["futures_metrics"]

        assert fm["forced_liquidation_count"] >= 1
        fc_trades = [t for t in out["trades"] if t["exit_reason"] == "forced_liquidation"]
        assert len(fc_trades) >= 1
        # Executed strictly on T+1 (days[2]) open, never T (days[1])
        assert fc_trades[0]["exit_date"] == days[2].isoformat()

        if policy == "auto_reduce":
            assert fm["liquidated"] is False
            assert len(out["equity_curve"]) == 5
            # Remaining position settled on days[2] & days[3] without settlement_price -> 2 close_fallback_days
            assert fm["close_fallback_days"] == 2
            assert out["equity_curve"][2]["mark_basis"] == "close_fallback"
            assert out["equity_curve"][3]["mark_basis"] == "close_fallback"
        else:
            assert fm["liquidated"] is True
            assert fm["liquidation_date"] == days[2].isoformat()
            # Stopped immediately after days[2] settlement
            assert len(out["equity_curve"]) == 3
            assert fc_trades[0]["lots"] == 10
    finally:
        store.close()


# ================================================================
# AC-08: Fail-closed missing_data diagnostics (999 index, rollover, daily bars, specs)
# ================================================================


def test_ac08_fail_closed_diagnostics(tmp_path: Path):
    store, repo = _make_repo(tmp_path)
    try:
        days = _trading_days(date(2026, 7, 1), 4)
        _seed_instruments(
            repo,
            [
                _rb_inst("RB888.SHFE", contract_type="main"),
                _rb_inst("RB2610.SHFE", multiplier=None, price_tick=None, margin_ratio=None),
            ],
        )
        repo.save_futures_daily(
            pl.DataFrame(
                [_bar("RB888.SHFE", d, 3500, 3510, 3490, 3500, settlement_price=3500, pre_settlement=3500) for d in days]
            )
        )

        strat = _make_dummy_strategy("test_ac08", lambda df, p: df)

        # (a) 999 index rejected + (b) 888 missing rollover
        cfg = StrategyBacktestConfig(
            strategy_id="test_ac08",
            symbols=["RB999.SHFE", "RB888.SHFE"],
            start=days[0],
            end=days[3],
            asset_type="futures",
        )
        with pytest.raises(FuturesMissingDataError) as exc_info:
            preflight_futures_backtest(repo, cfg, strat)
        rep = exc_info.value.missing_data
        assert any(item["symbol"] == "RB999.SHFE" and item["reason"] == "999_index" for item in rep["invalid_symbols"])
        assert any(item["main_symbol"] == "RB888.SHFE" for item in rep["missing_rollover"])

        # (c) Underlying contract missing 3 daily bars + missing specs
        repo.save_futures_rollover(
            pl.DataFrame(
                [
                    {
                        "main_symbol": "RB888.SHFE",
                        "trade_date": days[0],
                        "from_symbol": "RB2605.SHFE",
                        "to_symbol": "RB2610.SHFE",
                        "roll_gap": 0.0,
                        "roll_ratio": 1.0,
                    }
                ]
            )
        )
        # Only 1 of 4 days present for RB2610.SHFE
        repo.save_futures_daily(
            pl.DataFrame(
                [_bar("RB2610.SHFE", days[0], 3500, 3510, 3490, 3500, settlement_price=3500, pre_settlement=3500)]
            )
        )
        cfg2 = StrategyBacktestConfig(
            strategy_id="test_ac08",
            symbols=["RB888.SHFE"],
            start=days[0],
            end=days[3],
            asset_type="futures",
        )
        with pytest.raises(FuturesMissingDataError) as exc_info2:
            preflight_futures_backtest(repo, cfg2, strat)
        rep2 = exc_info2.value.missing_data
        assert any(item["symbol"] == "RB2610.SHFE" for item in rep2["missing_specs"])
        miss_daily = next(item for item in rep2["missing_daily_bars"] if item["symbol"] == "RB2610.SHFE")
        assert miss_daily["missing_count"] == 3
        assert miss_daily["date_ranges"] == [f"{days[1].isoformat()} ~ {days[3].isoformat()}"]

        # Verify StrategyBacktestService catches FuturesMissingDataError & returns structured missing_data
        s_engine = StrategyEngine(strategy_dirs=[])
        s_engine._strategies["test_ac08"] = strat
        svc = StrategyBacktestService(BacktestEngine(repo), s_engine)
        res = svc.run(cfg2)
        assert res.error is not None
        assert res.missing_data is not None
        assert res.missing_data["missing_daily_bars"]

        # Verify mode="full" rejected fail-closed
        cfg_full = StrategyBacktestConfig(
            strategy_id="test_ac08",
            symbols=["RB888.SHFE"],
            start=days[0],
            end=days[3],
            asset_type="futures",
            mode="full",
        )
        res_full = svc.run(cfg_full)
        assert res_full.error is not None
        assert "mode='position'" in res_full.error
    finally:
        store.close()


def test_p1_1_service_run_respects_negative_stop_loss_and_overrides(tmp_path: Path):
    """P1-1: StrategyBacktestService._run_futures must honor StrategyDef.stop_loss (including
    negative values like -0.02) and top-level config.overrides (stop_loss, max_hold_days)."""
    store, repo = _make_repo(tmp_path)
    try:
        days = [date(2026, 6, 1) + timedelta(days=i) for i in range(6)]
        _seed_instruments(repo, [_rb_inst("RB2610.SHFE")])
        bars = [
            _bar("RB2610.SHFE", days[0], 4000, 4010, 3990, 4000, settlement_price=4000, pre_settlement=4000),
            # Day 1: entry at open 4000; intraday low 3990 (no stop yet)
            _bar("RB2610.SHFE", days[1], 4000, 4010, 3990, 4005, settlement_price=4005, pre_settlement=4000),
            # Day 2: dips to 3910 (-2.25% <= -2% stop_loss)
            _bar("RB2610.SHFE", days[2], 3990, 4000, 3910, 3950, settlement_price=3950, pre_settlement=4005),
            _bar("RB2610.SHFE", days[3], 3950, 3960, 3940, 3955, settlement_price=3955, pre_settlement=3950),
            _bar("RB2610.SHFE", days[4], 3955, 3965, 3945, 3960, settlement_price=3960, pre_settlement=3955),
            _bar("RB2610.SHFE", days[5], 3960, 3970, 3950, 3965, settlement_price=3965, pre_settlement=3960),
        ]
        repo.save_futures_daily(pl.DataFrame(bars))

        def _entry_d0(df: pl.DataFrame, params: dict) -> pl.DataFrame:
            return df.with_columns(
                (pl.col("date") == days[0]).alias("signal_entry_long"),
                pl.lit(False).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            )

        # Case A: negative StrategyDef.stop_loss = -0.02 with empty meta["risk"]
        strat_a = StrategyDef(
            meta={"id": "test_p1_1_a", "name": "test_p1_1_a", "asset_types": ["futures"], "timeframes": ["1d"], "params": []},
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
            filter_history_fn=_entry_d0,
            lookback_days=5,
        )
        s_engine = StrategyEngine(strategy_dirs=[])
        s_engine._strategies["test_p1_1_a"] = strat_a
        svc = StrategyBacktestService(BacktestEngine(repo), s_engine)

        cfg_a = StrategyBacktestConfig(
            strategy_id="test_p1_1_a",
            symbols=["RB2610.SHFE"],
            start=days[0],
            end=days[5],
            asset_type="futures",
            entry_fill="open_t+1",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            slippage_ticks=0,
        )
        res_a = svc.run(cfg_a)
        assert res_a.error is None
        assert len(res_a.trades) == 1
        assert res_a.trades[0]["exit_reason"] == "stop_loss"
        assert res_a.trades[0]["exit_date"] == days[2].isoformat()
        assert res_a.trades[0]["exit_price"] == pytest.approx(3920.0)

        # Case B: overrides={"stop_loss": None, "max_hold_days": 2} disables stop_loss and triggers max_hold_days
        cfg_b = StrategyBacktestConfig(
            strategy_id="test_p1_1_a",
            symbols=["RB2610.SHFE"],
            start=days[0],
            end=days[5],
            asset_type="futures",
            entry_fill="open_t+1",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            slippage_ticks=0,
            overrides={"stop_loss": None, "max_hold_days": 2},
        )
        res_b = svc.run(cfg_b)
        assert res_b.error is None
        assert len(res_b.trades) == 1
        assert res_b.trades[0]["exit_reason"] == "max_hold_days"
        assert res_b.trades[0]["exit_date"] == days[2].isoformat()

        # Case C: strategy has stop_loss=None, top-level overrides={"stop_loss": -0.02} triggers stop_loss
        strat_c = StrategyDef(
            meta={"id": "test_p1_1_c", "name": "test_p1_1_c", "asset_types": ["futures"], "timeframes": ["1d"], "params": []},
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
            filter_history_fn=_entry_d0,
            lookback_days=5,
        )
        s_engine._strategies["test_p1_1_c"] = strat_c
        cfg_c = StrategyBacktestConfig(
            strategy_id="test_p1_1_c",
            symbols=["RB2610.SHFE"],
            start=days[0],
            end=days[5],
            asset_type="futures",
            entry_fill="open_t+1",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            slippage_ticks=0,
            overrides={"stop_loss": -0.02},
        )
        res_c = svc.run(cfg_c)
        assert res_c.error is None
        assert len(res_c.trades) == 1
        assert res_c.trades[0]["exit_reason"] == "stop_loss"
    finally:
        store.close()


def test_p1_2_runtime_missing_data_error_has_all_six_keys(tmp_path: Path):
    """P1-2: Runtime FuturesMissingDataError must always carry all 6 diagnostic keys."""
    required_keys = {
        "invalid_symbols",
        "missing_specs",
        "missing_rollover",
        "missing_daily_bars",
        "missing_minute_bars",
        "suggestions",
    }
    err = FuturesMissingDataError(
        "runtime missing bar",
        {"missing_daily_bars": [{"symbol": "RB2610.SHFE", "missing_count": 1, "missing_dates": ["2026-06-02"], "date_ranges": ["2026-06-02"]}]},
    )
    assert set(err.missing_data.keys()) == required_keys
    assert err.missing_data["invalid_symbols"] == []
    assert err.missing_data["missing_specs"] == []
    assert err.missing_data["missing_rollover"] == []
    assert err.missing_data["missing_minute_bars"] == []
    assert len(err.missing_data["missing_daily_bars"]) == 1
    assert err.missing_data["suggestions"]

    # Also verify runtime settle_day missing bar raises complete 6-key dict
    store, repo = _make_repo(tmp_path)
    try:
        days = [date(2026, 6, 1) + timedelta(days=i) for i in range(3)]
        _seed_instruments(repo, [_rb_inst("RB2610.SHFE")])
        repo.save_futures_daily(
            pl.DataFrame(
                [
                    _bar("RB2610.SHFE", days[0], 3500, 3510, 3490, 3500, settlement_price=3500, pre_settlement=3500),
                    _bar("RB2610.SHFE", days[1], 3500, 3510, 3490, 3500, settlement_price=3500, pre_settlement=3500),
                    _bar("RB2610.SHFE", days[2], 3500, 3510, 3490, 3500, settlement_price=3500, pre_settlement=3500),
                ]
            )
        )
        strat = _make_dummy_strategy(
            "test_p1_2",
            lambda df, p: df.with_columns(
                (pl.col("date") == days[0]).alias("signal_entry_long"),
                pl.lit(False).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            ),
        )
        cfg = StrategyBacktestConfig(
            strategy_id="test_p1_2",
            symbols=["RB2610.SHFE"],
            start=days[0],
            end=days[2],
            asset_type="futures",
            entry_fill="open_t+1",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            slippage_ticks=0,
        )
        prepared = preflight_futures_backtest(repo, cfg, strat)
        _, sigs = generate_futures_signals(prepared, strat, cfg, window_end=cfg.end)
        # Simulate runtime missing bar on day 2
        prepared.raw_daily_bars.pop(("RB2610.SHFE", days[2]))
        with pytest.raises(FuturesMissingDataError) as exc_info:
            FuturesSimulator().run_daily(prepared, sigs, cfg)
        assert set(exc_info.value.missing_data.keys()) == required_keys
        assert exc_info.value.missing_data["missing_daily_bars"][0]["symbol"] == "RB2610.SHFE"
    finally:
        store.close()


def test_p1_4_roll_close_with_other_symbol_pending_rollover_does_not_roll_early(tmp_path: Path):
    """P1-4: With roll_timing='roll_close', when symbol A has a deferred pending_rollover from T-1,
    symbol B's scheduled rollover on day T must still execute at T close, NOT T open."""
    store, repo = _make_repo(tmp_path)
    try:
        days = [date(2026, 7, 1) + timedelta(days=i) for i in range(4)]
        _seed_instruments(
            repo,
            [
                _rb_inst("RB888.SHFE", contract_type="main"),
                _rb_inst("RB2605.SHFE"),
                _rb_inst("RB2610.SHFE"),
                {**_rb_inst("CU888.SHFE", contract_type="main"), "product_id": "CU"},
                {**_rb_inst("CU2605.SHFE"), "product_id": "CU"},
                {**_rb_inst("CU2610.SHFE"), "product_id": "CU"},
            ],
        )
        # RB rolls on day 1 (limit-down blocks close on day 1 -> deferred to day 2 open);
        # CU rolls on day 2 (scheduled for day 2 close!)
        repo.save_futures_rollover(
            pl.DataFrame(
                [
                    {
                        "main_symbol": "RB888.SHFE",
                        "trade_date": days[1],
                        "from_symbol": "RB2605.SHFE",
                        "to_symbol": "RB2610.SHFE",
                        "roll_gap": 0.0,
                        "roll_ratio": 1.0,
                    },
                    {
                        "main_symbol": "CU888.SHFE",
                        "trade_date": days[2],
                        "from_symbol": "CU2605.SHFE",
                        "to_symbol": "CU2610.SHFE",
                        "roll_gap": 0.0,
                        "roll_ratio": 1.0,
                    },
                ]
            )
        )
        rows = []
        for idx, d in enumerate(days):
            rows.append(_bar("RB888.SHFE", d, 3500, 3510, 3490, 3500, settlement_price=3500, pre_settlement=3500))
            rows.append(_bar("CU888.SHFE", d, 5000, 5010, 4990, 5000, settlement_price=5000, pre_settlement=5000))
            if idx == 1:
                # RB2605 limit-down on day 1 close (pre_settlement=3500, limit_down=3220) -> blocks long close
                rows.append(_bar("RB2605.SHFE", d, 3500, 3500, 3220, 3220, settlement_price=3220, pre_settlement=3500))
            else:
                rows.append(_bar("RB2605.SHFE", d, 3400, 3420, 3380, 3410, settlement_price=3410, pre_settlement=3400))
            rows.append(_bar("RB2610.SHFE", d, 3450, 3470, 3430, 3460, settlement_price=3460, pre_settlement=3450))
            if idx == 2:
                # Distinct open (5100) vs close (5300) on CU2605/CU2610 on day 2
                rows.append(_bar("CU2605.SHFE", d, 5100, 5350, 5050, 5300, settlement_price=5300, pre_settlement=5000))
                rows.append(_bar("CU2610.SHFE", d, 5150, 5400, 5100, 5350, settlement_price=5350, pre_settlement=5050))
            else:
                rows.append(_bar("CU2605.SHFE", d, 5000, 5020, 4980, 5000, settlement_price=5000, pre_settlement=5000))
                rows.append(_bar("CU2610.SHFE", d, 5050, 5070, 5030, 5050, settlement_price=5050, pre_settlement=5050))
        repo.save_futures_daily(pl.DataFrame(rows))

        strat = _make_dummy_strategy(
            "test_p1_4",
            lambda df, p: df.with_columns(
                (pl.col("date") == days[0]).alias("signal_entry_long"),
                pl.lit(False).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            ),
        )
        cfg = StrategyBacktestConfig(
            strategy_id="test_p1_4",
            symbols=["RB888.SHFE", "CU888.SHFE"],
            start=days[0],
            end=days[3],
            asset_type="futures",
            entry_fill="close_t",
            roll_timing="roll_close",
            position_sizing_mode="fixed_lots",
            fixed_lots=1,
            slippage_ticks=0,
            initial_capital=1_000_000.0,
        )
        prepared = preflight_futures_backtest(repo, cfg, strat)
        _, sigs = generate_futures_signals(prepared, strat, cfg, window_end=cfg.end)
        out = FuturesSimulator().run_daily(prepared, sigs, cfg)

        rb_roll = [t for t in out["trades"] if t["symbol"] == "RB2605.SHFE" and t["exit_reason"] == "rollover"]
        cu_roll = [t for t in out["trades"] if t["symbol"] == "CU2605.SHFE" and t["exit_reason"] == "rollover"]
        assert len(rb_roll) == 1
        assert rb_roll[0]["exit_date"] == days[2].isoformat()
        assert rb_roll[0]["exit_price"] == pytest.approx(3400.0)  # retried at day 2 open
        assert len(cu_roll) == 1
        assert cu_roll[0]["exit_date"] == days[2].isoformat()
        # CU must roll at day 2 CLOSE (5300.0), NOT day 2 OPEN (5100.0)!
        assert cu_roll[0]["exit_price"] == pytest.approx(5300.0)
    finally:
        store.close()


def test_ac06_t1_open_limit_block_defers_force_close(tmp_path: Path):
    """AC-06: When T-1 EOD triggers pending_force_close and T open is limit-down (blocking long close),
    auto_reduce defers force-close to T+1 open and executes there."""
    store, repo = _make_repo(tmp_path)
    try:
        days = [date(2026, 7, 10) + timedelta(days=i) for i in range(4)]
        _seed_instruments(repo, [_rb_inst("RB2610.SHFE", margin_ratio=0.10, limit_ratio=0.08)])
        # Initial capital 45_000; open 10 lots at 4000 -> margin 40_000 (risk 0.889)
        # Day 1 settles at 3900 -> loss 10_000 -> equity 35_000, margin 39_000 -> risk 1.114 >= 1.0 -> pending_force_close
        # Day 2 open is limit-down (3900 * 0.92 = 3588) -> blocks long close -> deferred
        # Day 3 opens at 3600 (not limit-down since pre_settlement=3588) -> force close executes on day 3 open!
        repo.save_futures_daily(
            pl.DataFrame(
                [
                    _bar("RB2610.SHFE", days[0], 4000, 4010, 3990, 4000, settlement_price=4000, pre_settlement=4000),
                    _bar("RB2610.SHFE", days[1], 4000, 4000, 3890, 3900, settlement_price=3900, pre_settlement=4000),
                    _bar("RB2610.SHFE", days[2], 3588, 3588, 3588, 3588, settlement_price=3588, pre_settlement=3900),
                    _bar("RB2610.SHFE", days[3], 3600, 3620, 3590, 3610, settlement_price=3610, pre_settlement=3588),
                ]
            )
        )
        strat = _make_dummy_strategy(
            "test_ac06_defer",
            lambda df, p: df.with_columns(
                (pl.col("date") == days[0]).alias("signal_entry_long"),
                pl.lit(False).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            ),
        )
        cfg = StrategyBacktestConfig(
            strategy_id="test_ac06_defer",
            symbols=["RB2610.SHFE"],
            start=days[0],
            end=days[3],
            asset_type="futures",
            entry_fill="close_t",
            position_sizing_mode="fixed_lots",
            fixed_lots=10,
            initial_capital=45_000.0,
            max_margin_ratio=0.95,
            warning_ratio=0.80,
            force_close_ratio=1.00,
            force_close_policy="auto_reduce",
            slippage_ticks=0,
        )
        prepared = preflight_futures_backtest(repo, cfg, strat)
        _, sigs = generate_futures_signals(prepared, strat, cfg, window_end=cfg.end)
        out = FuturesSimulator().run_daily(prepared, sigs, cfg)
        fc_trades = [t for t in out["trades"] if t["exit_reason"] == "forced_liquidation"]
        assert len(fc_trades) >= 1
        # Blocked on day 2, executed on day 3 open
        assert fc_trades[0]["exit_date"] == days[3].isoformat()
        assert fc_trades[0]["exit_price"] == pytest.approx(3600.0)
        assert out["futures_metrics"]["limit_reject_count"] >= 1
    finally:
        store.close()


def test_ac06_t1_favorable_gap_cancels_force_close(tmp_path: Path):
    """AC-06: When T-1 EOD triggers pending_force_close but T open gaps favorably so risk ratio
    drops below force_close_ratio, no forced_liquidation trade or counter is recorded."""
    store, repo = _make_repo(tmp_path)
    try:
        days = [date(2026, 7, 20) + timedelta(days=i) for i in range(3)]
        _seed_instruments(repo, [_rb_inst("RB2610.SHFE", margin_ratio=0.10, limit_ratio=0.08)])
        # Day 0: open 10 lots long at 4000, capital 45_000
        # Day 1: drops to 3900 -> risk 1.114 >= 1.0 -> pending_force_close
        # Day 2: gaps UP to 4150 at open -> equity ~60_000, margin 41_500 -> risk ~0.69 < 1.0 -> safe!
        repo.save_futures_daily(
            pl.DataFrame(
                [
                    _bar("RB2610.SHFE", days[0], 4000, 4010, 3990, 4000, settlement_price=4000, pre_settlement=4000),
                    _bar("RB2610.SHFE", days[1], 4000, 4000, 3890, 3900, settlement_price=3900, pre_settlement=4000),
                    _bar("RB2610.SHFE", days[2], 4150, 4170, 4140, 4160, settlement_price=4160, pre_settlement=3900),
                ]
            )
        )
        strat = _make_dummy_strategy(
            "test_ac06_gap_ok",
            lambda df, p: df.with_columns(
                (pl.col("date") == days[0]).alias("signal_entry_long"),
                pl.lit(False).alias("signal_exit_long"),
                pl.lit(False).alias("signal_entry_short"),
                pl.lit(False).alias("signal_exit_short"),
            ),
        )
        cfg = StrategyBacktestConfig(
            strategy_id="test_ac06_gap_ok",
            symbols=["RB2610.SHFE"],
            start=days[0],
            end=days[2],
            asset_type="futures",
            entry_fill="close_t",
            position_sizing_mode="fixed_lots",
            fixed_lots=10,
            initial_capital=45_000.0,
            max_margin_ratio=0.95,
            warning_ratio=0.80,
            force_close_ratio=1.00,
            force_close_policy="auto_reduce",
            slippage_ticks=0,
        )
        prepared = preflight_futures_backtest(repo, cfg, strat)
        _, sigs = generate_futures_signals(prepared, strat, cfg, window_end=cfg.end)
        out = FuturesSimulator().run_daily(prepared, sigs, cfg)
        assert not any(t["exit_reason"] == "forced_liquidation" for t in out["trades"])
        assert out["futures_metrics"]["forced_liquidation_count"] == 0
    finally:
        store.close()
