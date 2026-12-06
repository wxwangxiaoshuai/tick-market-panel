"""Tests for Feature 996: Futures long/short strategy engine, basic filters, rollover adjustment, and cache consistency."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest

from app.futures.strategy_contract import (
    apply_futures_rollover_batch,
    attach_futures_derived_metrics,
    build_futures_basic_filter_expr,
    derive_four_way_from_target_position,
    normalize_futures_signals,
)
from app.parquet import FUTURES_ROLLOVER_SCHEMA
from app.services.screener import ScreenerService
from app.strategy.engine import StrategyDataContext, StrategyEngine
from app.strategy.strategy_seeds import seed_futures_builtins

# ── AC-01: Four-way signals, target_position transitions, conflict fail-closed, seed strategy ──


def test_target_position_transitions_and_fail_closed():
    """BR-01 / AC-01: verify all target_position transitions including reversal and missing prev."""
    d1, d2 = date(2026, 4, 1), date(2026, 4, 2)
    df = pl.DataFrame(
        {
            "symbol": [
                "A888.SHFE", "A888.SHFE",  # 0 -> +1 (entry_long)
                "B888.SHFE", "B888.SHFE",  # +1 -> 0 (exit_long)
                "C888.SHFE", "C888.SHFE",  # -1 -> 0 (exit_short)
                "D888.SHFE", "D888.SHFE",  # -1 -> +1 (reversal: exit_short + entry_long)
                "E888.SHFE", "E888.SHFE",  # +1 -> -1 (reversal: exit_long + entry_short)
                "F888.SHFE", "F888.SHFE",  # 0 -> 0 (no signal)
                "G888.SHFE",               # single bar, prev is None (fail-closed)
            ],
            "date": [
                d1, d2,
                d1, d2,
                d1, d2,
                d1, d2,
                d1, d2,
                d1, d2,
                d2,
            ],
            "target_position": [
                0, 1,
                1, 0,
                -1, 0,
                -1, 1,
                1, -1,
                0, 0,
                1,
            ],
        }
    )

    derived = derive_four_way_from_target_position(df).filter(pl.col("date") == d2)
    norm, hits = normalize_futures_signals(derived, strategy_id="test_tp")
    by_sym = {r["symbol"]: r for r in norm.to_dicts()}

    assert by_sym["A888.SHFE"]["signal_direction"] == "entry_long"
    assert by_sym["A888.SHFE"]["signal_directions"] == ["entry_long"]

    assert by_sym["B888.SHFE"]["signal_direction"] == "exit_long"
    assert by_sym["B888.SHFE"]["signal_directions"] == ["exit_long"]

    assert by_sym["C888.SHFE"]["signal_direction"] == "exit_short"
    assert by_sym["C888.SHFE"]["signal_directions"] == ["exit_short"]

    assert by_sym["D888.SHFE"]["signal_direction"] == "entry_long"
    assert set(by_sym["D888.SHFE"]["signal_directions"]) == {"exit_short", "entry_long"}

    assert by_sym["E888.SHFE"]["signal_direction"] == "entry_short"
    assert set(by_sym["E888.SHFE"]["signal_directions"]) == {"exit_long", "entry_short"}

    assert by_sym["F888.SHFE"]["signal_direction"] is None
    assert by_sym["F888.SHFE"]["signal_directions"] == []

    # Missing prev_target_position must be fail-closed (no signal fabricated)
    assert by_sym["G888.SHFE"]["signal_direction"] is None
    assert by_sym["G888.SHFE"]["signal_directions"] == []

    assert {h["symbol"] for h in hits["entry_long"]} == {"A888.SHFE", "D888.SHFE"}
    assert {h["symbol"] for h in hits["exit_long"]} == {"B888.SHFE", "E888.SHFE"}
    assert {h["symbol"] for h in hits["entry_short"]} == {"E888.SHFE"}
    assert {h["symbol"] for h in hits["exit_short"]} == {"C888.SHFE", "D888.SHFE"}


def test_same_bar_long_short_entry_conflict_fail_closed(caplog):
    """BR-01 / AC-01: same-bar entry_long & entry_short conflict is suppressed with WARNING."""
    df = pl.DataFrame(
        {
            "symbol": ["RB888.SHFE", "CU888.SHFE"],
            "signal_entry_long": [True, True],
            "signal_entry_short": [True, False],
        }
    )
    with caplog.at_level(logging.WARNING):
        norm, hits = normalize_futures_signals(df, strategy_id="conflict_strat")

    by_sym = {r["symbol"]: r for r in norm.to_dicts()}
    assert by_sym["RB888.SHFE"]["signal_entry_long"] is False
    assert by_sym["RB888.SHFE"]["signal_entry_short"] is False
    assert by_sym["RB888.SHFE"]["signal_direction"] is None
    assert by_sym["CU888.SHFE"]["signal_direction"] == "entry_long"
    assert [h["symbol"] for h in hits["entry_long"]] == ["CU888.SHFE"]
    assert hits["entry_short"] == []
    assert any("RB888.SHFE" in rec.message for rec in caplog.records)


def test_seed_futures_builtins_and_run_dual_ma_strategy(tmp_path: Path):
    """AC-01 / D5: seed_futures_builtins is idempotent and futures_dual_ma_trend runs end-to-end."""
    written_first = seed_futures_builtins(tmp_path)
    assert written_first >= 1
    assert (tmp_path / "strategies" / "custom" / "futures_dual_ma_trend.py").exists()
    assert (tmp_path / "strategies" / "custom" / ".futures_seeded_v1").exists()

    # Idempotent on second call (even if user deletes the file)
    (tmp_path / "strategies" / "custom" / "futures_dual_ma_trend.py").unlink()
    assert seed_futures_builtins(tmp_path) == 0
    assert not (tmp_path / "strategies" / "custom" / "futures_dual_ma_trend.py").exists()

    # Re-seed in a fresh directory and execute via StrategyEngine
    fresh_dir = tmp_path / "fresh"
    seed_futures_builtins(fresh_dir)
    engine = StrategyEngine(strategy_dirs=[fresh_dir / "strategies" / "custom"])
    assert engine.has("futures_dual_ma_trend")
    sdef = engine.get("futures_dual_ma_trend")
    assert sdef.meta["asset_types"] == ["futures"]
    assert sdef.rollover_adjust == "back_diff"
    # Must use futures basic filter, not equity DEFAULT_BASIC_FILTER
    assert "exchanges" in sdef.basic_filter
    assert "exclude_st" not in sdef.basic_filter

    # Build deterministic 25-day history where RB888 crosses up (entry_long) and CU888 crosses down (entry_short)
    base = date(2026, 3, 1)
    days = [base + timedelta(days=i) for i in range(25)]
    # RB888: downtrend first 23 days, sharp rally on last 2 days -> fast MA crosses above slow MA on day 24
    rb_closes = [100.0 - i * 0.5 for i in range(23)] + [102.0, 120.0]
    # CU888: uptrend first 23 days, sharp drop on last 2 days -> fast MA crosses below slow MA on day 24
    cu_closes = [100.0 + i * 0.5 for i in range(23)] + [98.0, 80.0]

    rows = []
    for sym, closes in (("RB888.SHFE", rb_closes), ("CU888.SHFE", cu_closes)):
        for d, c in zip(days, closes, strict=True):
            rows.append(
                {
                    "symbol": sym,
                    "name": sym,
                    "exchange": "SHFE",
                    "contract_type": "main",
                    "date": d,
                    "open": c,
                    "high": c + 1.0,
                    "low": c - 1.0,
                    "close": c,
                    "raw_close": c,
                    "volume": 50000.0,
                    "open_interest": 100000.0,
                    "oi_change": 1000.0,
                    "change_pct": 0.01,
                    "days_to_expire": None,
                }
            )
    hist = pl.DataFrame(rows)
    as_of = days[-1]
    ctx = StrategyDataContext(
        asset_type="futures",
        timeframe="1d",
        as_of=as_of,
        current=hist.filter(pl.col("date") == as_of),
        history=hist,
        rollover_adjust_applied="back_diff",
    )
    res = engine.run("futures_dual_ma_trend", ctx)
    by_sym = {r["symbol"]: r for r in res.rows}
    assert by_sym["RB888.SHFE"]["signal_direction"] == "entry_long"
    assert by_sym["CU888.SHFE"]["signal_direction"] == "entry_short"
    assert {h["symbol"] for h in res.entry_long_hits} == {"RB888.SHFE"}
    assert {h["symbol"] for h in res.entry_short_hits} == {"CU888.SHFE"}


def test_futures_engine_p0_1_exit_preserved_before_basic_filter(tmp_path: Path):
    """P0-1: exit_long/exit_short hits are extracted before liquidity basic_filter."""
    strat_file = tmp_path / "tp_exit_strat.py"
    strat_file.write_text(
        """
import polars as pl
META = {"id": "tp_exit_strat", "name": "TP测试", "asset_types": ["futures"], "timeframes": ["1d"]}
EXECUTION_BACKEND = "python_history_legacy"
BASIC_FILTER = {"exchanges": ["SHFE"], "contract_types": ["main"], "volume_min": 100000}

def filter_history(df: pl.DataFrame, params: dict) -> pl.DataFrame:
    return df
""",
        encoding="utf-8",
    )
    engine = StrategyEngine(strategy_dirs=[tmp_path])
    d1, d2 = date(2026, 4, 1), date(2026, 4, 2)
    hist = pl.DataFrame(
        {
            "symbol": ["RB888.SHFE", "RB888.SHFE"],
            "exchange": ["SHFE", "SHFE"],
            "contract_type": ["main", "main"],
            "date": [d1, d2],
            "close": [3500.0, 3400.0],
            "volume": [200000.0, 500.0],  # day 2 volume below volume_min=100000
            "open_interest": [100000.0, 90000.0],
            "target_position": [1, 0],  # +1 -> 0 exit_long
        }
    )
    ctx = StrategyDataContext(
        asset_type="futures",
        timeframe="1d",
        as_of=d2,
        current=hist.filter(pl.col("date") == d2),
        history=hist,
    )
    res = engine.run("tp_exit_strat", ctx)
    # Exit hit must be preserved even though volume=500 < volume_min=100000
    assert [h["symbol"] for h in res.exit_long_hits] == ["RB888.SHFE"]
    assert res.entry_long_hits == []


# ── AC-02: Futures basic filter & equity filter isolation ──


def test_futures_basic_filter_and_equity_isolation():
    """BR-02 / AC-02: filter exchanges, contract_types, volume, OI, min_days_to_expire; ignore A-share keys."""
    as_of = date(2026, 4, 1)
    df = pl.DataFrame(
        {
            "symbol": [
                "RB888.SHFE",   # main, SHFE, high vol/oi, days_to_expire=None -> PASS
                "RB999.SHFE",   # index, SHFE -> filtered out by contract_types=["main","contract"]
                "RB2604.SHFE",  # contract, 3 days to expire -> filtered out by min_days_to_expire=10
                "RB2606.SHFE",  # contract, 60 days to expire -> PASS
                "IF888.CFFEX",  # main, CFFEX -> filtered out by exchanges=["SHFE","DCE"]
                "M888.DCE",     # main, DCE, low volume -> filtered out by volume_min
            ],
            "exchange": ["SHFE", "SHFE", "SHFE", "SHFE", "CFFEX", "DCE"],
            "contract_type": ["main", "index", "contract", "contract", "main", "main"],
            "volume": [50000.0, 50000.0, 50000.0, 50000.0, 50000.0, 100.0],
            "open_interest": [80000.0, 80000.0, 80000.0, 80000.0, 80000.0, 80000.0],
            "days_to_expire": [None, None, 3, 60, None, None],
        }
    )
    bf = {
        "exchanges": ["SHFE", "DCE"],
        "contract_types": ["main", "contract"],
        "volume_min": 1000,
        "open_interest_min": 5000,
        "min_days_to_expire": 10,
        # Residual A-share keys must be completely ignored without error
        "exclude_st": True,
        "boards": ["主板"],
        "market_cap_min": 1e12,
        "turnover_min": 5.0,
    }
    expr = build_futures_basic_filter_expr(df, bf, as_of=as_of)
    assert expr is not None
    filtered = df.filter(expr)
    assert set(filtered["symbol"].to_list()) == {"RB888.SHFE", "RB2606.SHFE"}


# ── AC-03: Main contract 888 rollover adjustment & fail-safe degradation ──


def test_rollover_batch_adjustment_and_degradation():
    """BR-03 / AC-03: back_diff vs back_ratio vs raw on RB888, fail-safe degradation on CU888."""
    d1, d2 = date(2026, 4, 1), date(2026, 4, 2)
    df_hist = pl.DataFrame(
        {
            "symbol": ["RB888.SHFE", "RB888.SHFE", "CU888.SHFE", "CU888.SHFE"],
            "date": [d1, d2, d1, d2],
            "open": [3400.0, 3510.0, 70000.0, 70500.0],
            "high": [3420.0, 3530.0, 70200.0, 70800.0],
            "low": [3390.0, 3490.0, 69800.0, 70100.0],
            "close": [3400.0, 3500.0, 70000.0, 70600.0],
            "pre_settlement": [3380.0, 3450.0, 69900.0, 70100.0],
            "open_interest": [100000.0, 110000.0, 50000.0, 50000.0],
            "oi_change": [2000.0, 10000.0, 0.0, 0.0],
        }
    )
    rollover_df = pl.DataFrame(
        {
            "main_symbol": ["RB888.SHFE"],
            "trade_date": [d2],
            "from_symbol": ["RB2605.SHFE"],
            "to_symbol": ["RB2610.SHFE"],
            "roll_gap": [100.0],
            "roll_ratio": [3500.0 / 3400.0],
            "source": ["derived"],
        },
        schema=FUTURES_ROLLOVER_SCHEMA,
    )

    adj_diff, method_diff, deg_diff = apply_futures_rollover_batch(
        df_hist, rollover_df, method="back_diff"
    )
    assert method_diff == "back_diff"
    assert deg_diff == ("CU888.SHFE",)
    rb_d1_diff = adj_diff.filter((pl.col("symbol") == "RB888.SHFE") & (pl.col("date") == d1))
    assert rb_d1_diff["close"][0] == pytest.approx(3500.0)
    assert rb_d1_diff["raw_close"][0] == pytest.approx(3400.0)
    # Degraded CU888 keeps raw close
    cu_d1_diff = adj_diff.filter((pl.col("symbol") == "CU888.SHFE") & (pl.col("date") == d1))
    assert cu_d1_diff["close"][0] == pytest.approx(70000.0)

    adj_ratio, method_ratio, deg_ratio = apply_futures_rollover_batch(
        df_hist, rollover_df, method="back_ratio"
    )
    assert method_ratio == "back_ratio"
    assert deg_ratio == ("CU888.SHFE",)
    rb_d1_ratio = adj_ratio.filter((pl.col("symbol") == "RB888.SHFE") & (pl.col("date") == d1))
    assert rb_d1_ratio["close"][0] == pytest.approx(3400.0 * (3500.0 / 3400.0))

    adj_raw, method_raw, deg_raw = apply_futures_rollover_batch(
        df_hist, rollover_df, method="raw"
    )
    assert method_raw == "raw"
    assert deg_raw == ()
    rb_d1_raw = adj_raw.filter((pl.col("symbol") == "RB888.SHFE") & (pl.col("date") == d1))
    assert rb_d1_raw["close"][0] == pytest.approx(3400.0)

    # Verify pre_settlement change_pct and oi_change_pct (BR-04)
    metrics = attach_futures_derived_metrics(adj_diff)
    rb_d2 = metrics.filter((pl.col("symbol") == "RB888.SHFE") & (pl.col("date") == d2))
    assert rb_d2["change_pct"][0] == pytest.approx((3500.0 - 3450.0) / 3450.0)
    assert rb_d2["oi_change_pct"][0] == pytest.approx(10000.0 / 100000.0)


# ── AC-11: Futures history cache key isolation & invalidation ──


def test_futures_history_cache_isolation_by_rollover_method():
    """AC-11: ScreenerService history cache isolates rollover_adjust and clears cleanly."""
    from app.services import screener as screener_mod

    ScreenerService.clear_history_cache("futures")
    d = date(2026, 4, 2)
    df1 = pl.DataFrame({"symbol": ["RB888.SHFE"], "close": [3500.0]})
    df2 = pl.DataFrame({"symbol": ["RB888.SHFE"], "close": [3400.0]})
    screener_mod._history_cache[("futures", d, 60, "back_diff")] = (1e12, df1, ())
    screener_mod._history_cache[("futures", d, 60, "raw")] = (1e12, df2, ())
    screener_mod._history_cache[("stock", d, 60, "")] = (1e12, df1, ())

    assert len([k for k in screener_mod._history_cache if k[0] == "futures"]) == 2
    ScreenerService.clear_history_cache("futures")
    assert len([k for k in screener_mod._history_cache if k[0] == "futures"]) == 0
    # Stock cache must remain untouched
    assert ("stock", d, 60, "") in screener_mod._history_cache
    ScreenerService.clear_history_cache()


def test_join_instruments_days_to_expire_per_row_date():
    """P2-4: multi-day history rows compute days_to_expire relative to each row's date."""
    from app.services.screener import _join_instruments

    d1, d2 = date(2026, 4, 1), date(2026, 4, 5)
    df = pl.DataFrame(
        {
            "symbol": ["RB2605.SHFE", "RB2605.SHFE", "RB888.SHFE"],
            "date": [d1, d2, d2],
            "close": [3500.0, 3550.0, 3560.0],
        }
    )
    inst = pl.DataFrame(
        {
            "symbol": ["RB2605.SHFE", "RB888.SHFE"],
            "name": ["螺纹2605", "螺纹主连"],
            "exchange": ["SHFE", "SHFE"],
            "contract_type": ["contract", "main"],
            "expire_date": [date(2026, 4, 15), None],
        }
    )
    joined = _join_instruments(df, inst, asset_type="futures", as_of=d2)
    rows = {(r["symbol"], r["date"]): r["days_to_expire"] for r in joined.to_dicts()}
    assert rows[("RB2605.SHFE", d1)] == 14
    assert rows[("RB2605.SHFE", d2)] == 10
    assert rows[("RB888.SHFE", d2)] is None


def test_run_all_groups_futures_strategies_by_rollover_adjust(tmp_path: Path):
    """P1-6: POST /api/strategies/run-all groups futures strategies by effective rollover_adjust."""
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import strategy as strategy_api

    (tmp_path / "strat_diff.py").write_text(
        """
import polars as pl
META = {"id": "strat_diff", "name": "差值复权策略", "asset_types": ["futures"], "timeframes": ["1d"]}
ROLLOVER_ADJUST = "back_diff"
def filter(df: pl.DataFrame, params: dict) -> pl.Expr:
    return pl.col("close") > 0
""",
        encoding="utf-8",
    )
    (tmp_path / "strat_raw.py").write_text(
        """
import polars as pl
META = {"id": "strat_raw", "name": "不复权策略", "asset_types": ["futures"], "timeframes": ["1d"]}
ROLLOVER_ADJUST = "raw"
def filter(df: pl.DataFrame, params: dict) -> pl.Expr:
    return pl.col("close") > 0
""",
        encoding="utf-8",
    )
    engine = StrategyEngine(strategy_dirs=[tmp_path])
    seen_groups: list[tuple[list[str], str]] = []

    def fake_build_context(self, eng, as_of, sids, **kwargs):
        roll = getattr(eng.get(sids[0]), "rollover_adjust", "back_diff")
        seen_groups.append((list(sids), roll))
        cur = pl.DataFrame(
            {
                "symbol": ["RB888.SHFE"],
                "exchange": ["SHFE"],
                "contract_type": ["main"],
                "date": [as_of],
                "close": [3500.0],
                "volume": [10000.0],
                "open_interest": [20000.0],
            }
        )
        return StrategyDataContext(
            asset_type="futures",
            timeframe="1d",
            as_of=as_of,
            current=cur,
            rollover_adjust_applied=roll,
        )

    app = FastAPI()
    app.state.repo = SimpleNamespace(store=SimpleNamespace(data_dir=tmp_path))
    app.state.strategy_engine = engine
    app.include_router(strategy_api.router)

    from unittest.mock import patch

    with patch.object(ScreenerService, "build_strategy_context", fake_build_context):
        client = TestClient(app)
        resp = client.post(
            "/api/strategies/run-all",
            json={"as_of": "2026-04-07", "asset_type": "futures", "timeframe": "1d"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body["results"].keys()) == {"strat_diff", "strat_raw"}
    assert {roll for _, roll in seen_groups} == {"back_diff", "raw"}
