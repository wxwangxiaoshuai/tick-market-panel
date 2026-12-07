"""Integration tests for futures optimizer, robust optimizer, WFO, and cache isolation (AC-10)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from app.backtest.engine import BacktestEngine
from app.backtest.futures_simulator import futures_metadata_fingerprint
from app.backtest.optimizer import OptimizeConfig, StrategyOptimizer
from app.backtest.robust_optimizer import RobustOptimizeConfig, RobustOptimizeService
from app.backtest.strategy import StrategyBacktestService
from app.backtest.walkforward import WalkForwardConfig, WalkForwardService
from app.repository import DataStore, KlineRepository
from app.strategy.engine import StrategyDef, StrategyEngine


def _trading_days(start: date, count: int) -> list[date]:
    out: list[date] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _seed_trend_futures_repo(tmp_path: Path):
    store = DataStore(tmp_path, defer_database=True)
    repo = KlineRepository(store)
    days = _trading_days(date(2025, 1, 2), 180)
    repo.save_futures_instruments(
        pl.DataFrame(
            [
                {
                    "symbol": "RB2610.SHFE",
                    "exchange": "SHFE",
                    "product_id": "RB",
                    "contract_type": "contract",
                    "name": "RB2610.SHFE",
                    "multiplier": 10.0,
                    "price_tick": 1.0,
                    "margin_ratio": 0.10,
                    "limit_ratio": 0.10,
                    "session_profile": "DAY_COMMODITY",
                    "fee_type": "per_lot",
                    "open_fee": 3.0,
                    "close_fee": 3.0,
                    "close_today_fee": 9.0,
                    "listing_date": date(2024, 1, 1),
                    "expire_date": None,
                    "underlying_symbol": None,
                    "updated_at": 1,
                }
            ]
        )
    )
    # Construct oscillating trend so dual-MA produces multiple trades across segments/folds
    import math

    rows = []
    for i, d in enumerate(days):
        px = 3500.0 + 180.0 * math.sin(i / 7.0) + i * 0.5
        rows.append(
            {
                "symbol": "RB2610.SHFE",
                "date": d,
                "open": px,
                "high": px + 15.0,
                "low": px - 15.0,
                "close": px + 5.0,
                "volume": 20000.0,
                "amount": px * 20000.0 * 10.0,
                "open_interest": 80000.0,
                "oi_change": 0.0,
                "settlement_price": px + 4.0,
                "pre_settlement": px,
            }
        )
    repo.save_futures_daily(pl.DataFrame(rows))

    def _ma_fn(df: pl.DataFrame, params: dict) -> pl.DataFrame:
        fast = int(params.get("fast", 3))
        slow = int(params.get("slow", 8))
        w = df.sort(["symbol", "date"]).with_columns(
            pl.col("close").rolling_mean(fast).over("symbol").alias("_f"),
            pl.col("close").rolling_mean(slow).over("symbol").alias("_s"),
        )
        tp = (
            pl.when(pl.col("_f") > pl.col("_s"))
            .then(pl.lit(1, dtype=pl.Int8))
            .when(pl.col("_f") < pl.col("_s"))
            .then(pl.lit(-1, dtype=pl.Int8))
            .otherwise(pl.lit(None, dtype=pl.Int8))
        )
        return w.with_columns(tp.alias("target_position")).drop(["_f", "_s"])

    strat = StrategyDef(
        meta={
            "id": "fut_opt_ma",
            "name": "fut_opt_ma",
            "asset_types": ["futures"],
            "timeframes": ["1d"],
            "params": [
                {"id": "fast", "type": "int", "default": 3, "min": 2, "max": 20},
                {"id": "slow", "type": "int", "default": 8, "min": 4, "max": 60},
            ],
        },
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
        filter_history_fn=_ma_fn,
        lookback_days=20,
    )
    s_engine = StrategyEngine(strategy_dirs=[])
    s_engine._strategies["fut_opt_ma"] = strat
    svc = StrategyBacktestService(BacktestEngine(repo), s_engine)
    return store, repo, s_engine, svc, days


def test_ac10_futures_robust_optimize_and_wfo_and_mode_guard(tmp_path: Path):
    store, repo, s_engine, svc, days = _seed_trend_futures_repo(tmp_path)
    try:
        bt_kwargs = {
            "asset_type": "futures",
            "mode": "position",
            "position_sizing_mode": "fixed_lots",
            "fixed_lots": 1,
            "slippage_ticks": 1,
        }

        # 1) RobustOptimizeService on futures
        robust = RobustOptimizeService(svc, s_engine)
        rcfg = RobustOptimizeConfig(
            strategy_id="fut_opt_ma",
            symbols=["RB2610.SHFE"],
            start=days[20],
            end=days[-1],
            param_grid={"fast": [3, 5], "slow": [8, 12]},
            objective="sharpe",
            k_segments=2,
            min_trades_total=1,
            stage2_top_n=2,
            backtest_kwargs=bt_kwargs,
        )
        r_out = robust.robust_optimize(rcfg)
        assert r_out["n_combinations"] == 4
        assert r_out["n_completed"] == 4
        assert r_out["results"][0].get("futures_metrics") is not None
        assert "max_risk_ratio" in r_out["results"][0]["futures_metrics"]

        # 2) mode="full" rejected fail-closed in robust optimizer
        rcfg_full = RobustOptimizeConfig(
            strategy_id="fut_opt_ma",
            symbols=["RB2610.SHFE"],
            start=days[20],
            end=days[-1],
            param_grid={"fast": [3]},
            objective="sharpe",
            k_segments=2,
            backtest_kwargs={**bt_kwargs, "mode": "full"},
        )
        with pytest.raises(ValueError, match="mode='position'"):
            robust.robust_optimize(rcfg_full)

        # 3) WalkForwardService on futures
        opt = StrategyOptimizer(svc, s_engine)
        wf = WalkForwardService(opt, svc, s_engine)
        wf_cfg = WalkForwardConfig(
            strategy_id="fut_opt_ma",
            symbols=["RB2610.SHFE"],
            start=days[20],
            end=days[-1],
            param_grid={"fast": [3, 5], "slow": [8]},
            objective="sharpe",
            train_days=80,
            test_days=40,
            step_days=40,
            min_trades_oos=1,
            backtest_kwargs=bt_kwargs,
        )
        wf_out = wf.run(wf_cfg)
        assert wf_out["n_folds"] >= 1
        assert "max_risk_ratio" in wf_out["folds"][0]["oos_stats"]
        assert wf_out["folds"][0].get("oos_futures_metrics") is not None

        # 4) mode="full" rejected fail-closed in WFO & Optimizer
        with pytest.raises(ValueError, match="mode='position'"):
            wf.run(
                WalkForwardConfig(
                    strategy_id="fut_opt_ma",
                    symbols=["RB2610.SHFE"],
                    start=days[20],
                    end=days[-1],
                    param_grid={"fast": [3]},
                    objective="sharpe",
                    train_days=80,
                    test_days=40,
                    step_days=40,
                    backtest_kwargs={**bt_kwargs, "mode": "full"},
                )
            )
        with pytest.raises(ValueError, match="mode='position'"):
            opt.optimize(
                OptimizeConfig(
                    strategy_id="fut_opt_ma",
                    symbols=["RB2610.SHFE"],
                    start=days[20],
                    end=days[-1],
                    param_grid={"fast": [3]},
                    objective="sharpe",
                    backtest_kwargs={**bt_kwargs, "mode": "full"},
                )
            )

        # 5) Metadata fingerprint changes immediately when futures_instruments.parquet is updated
        fp1 = futures_metadata_fingerprint(tmp_path)
        inst_df = repo.get_futures_instruments().with_columns(pl.lit(0.15).alias("margin_ratio"))
        repo.save_futures_instruments(inst_df)
        fp2 = futures_metadata_fingerprint(tmp_path)
        assert fp1 != fp2
    finally:
        store.close()
