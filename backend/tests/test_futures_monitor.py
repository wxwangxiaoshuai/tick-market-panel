"""Tests for Feature 996: Futures realtime monitoring, lifecycle alerts, overnight dedup, and hot-path isolation."""

from __future__ import annotations

import threading
import time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest

from app.futures.strategy_contract import attach_futures_derived_metrics
from app.parquet import FUTURES_ROLLOVER_SCHEMA
from app.services import alert_store
from app.services.quote_service import SOURCE_LABELS, QuoteService, _body_with_quote
from app.strategy import monitor_rules
from app.strategy.engine import StrategyEngine
from app.strategy.monitor import MonitorRuleEngine

# ── Rule validation tests (FR-07, FR-10) ──


def test_futures_rule_validation():
    # Valid futures_lifecycle rule
    r = monitor_rules.normalize(
        {
            "id": "fut_life_1",
            "name": "期货到期换月",
            "type": "futures_lifecycle",
            "asset_type": "futures",
            "scope": "watchlist_group",
            "group_id": None,
            "notify_expire": True,
            "notify_rollover": True,
            "expire_lead_days": 10,
        }
    )
    monitor_rules.validate(r)

    # Invalid expire_lead_days = 0
    bad_lead = dict(r, expire_lead_days=0)
    with pytest.raises(ValueError, match="1 到 60"):
        monitor_rules.validate(bad_lead)

    # Invalid: neither expire nor rollover checked
    bad_none = dict(r, notify_expire=False, notify_rollover=False)
    with pytest.raises(ValueError, match="至少勾选一项"):
        monitor_rules.validate(bad_none)

    # Invalid rule type for futures (e.g. ladder)
    bad_type = monitor_rules.normalize(
        {
            "id": "fut_bad_type",
            "name": "非法类型",
            "type": "ladder",
            "asset_type": "futures",
            "scope": "all",
        }
    )
    with pytest.raises(ValueError, match="期货监控仅支持"):
        monitor_rules.validate(bad_type)

    # futures_lifecycle disallowed for stock
    bad_stock = monitor_rules.normalize(
        {
            "id": "stk_bad_life",
            "name": "股票非法到期",
            "type": "futures_lifecycle",
            "asset_type": "stock",
            "scope": "symbols",
            "symbols": ["000001.SZ"],
        }
    )
    with pytest.raises(ValueError, match="仅支持期货"):
        monitor_rules.validate(bad_stock)

    # P2-2: notify_events must be isolated by asset_type
    bad_stock_ev = monitor_rules.normalize(
        {
            "id": "stk_bad_ev",
            "name": "股票非法空头事件",
            "type": "strategy",
            "asset_type": "stock",
            "scope": "all",
            "strategy_id": "s1",
            "notify_events": ["entry_short"],
        }
    )
    with pytest.raises(ValueError, match="非法事件"):
        monitor_rules.validate(bad_stock_ev)

    bad_fut_ev = monitor_rules.normalize(
        {
            "id": "fut_bad_ev",
            "name": "期货非法股票事件",
            "type": "strategy",
            "asset_type": "futures",
            "scope": "all",
            "strategy_id": "futures_dual_ma_trend",
            "notify_events": ["buy_signal"],
        }
    )
    with pytest.raises(ValueError, match="非法事件"):
        monitor_rules.validate(bad_fut_ev)


# ── AC-05 & AC-08: Overnight strategy monitoring, trading_date dedup, restart recovery, monotonic cooldown ──


def _make_short_strategy(tmp_path: Path) -> StrategyEngine:
    strat_file = tmp_path / "fut_short_strat.py"
    strat_file.write_text(
        """
import polars as pl
META = {"id": "fut_short_strat", "name": "期货空头突破", "asset_types": ["futures"], "timeframes": ["1d"]}
EXECUTION_BACKEND = "python_history_legacy"
BASIC_FILTER = {"exchanges": ["SHFE"], "contract_types": ["main"]}

def filter_history(df: pl.DataFrame, params: dict) -> pl.DataFrame:
    return df.with_columns(
        pl.lit(False).alias("signal_entry_long"),
        pl.lit(False).alias("signal_exit_long"),
        (pl.col("close") < 3500.0).alias("signal_entry_short"),
        pl.lit(False).alias("signal_exit_short"),
    )
""",
        encoding="utf-8",
    )
    return StrategyEngine(strategy_dirs=[tmp_path])


def test_futures_strategy_night_monitor_and_restart_dedup(tmp_path: Path):
    """AC-05 & AC-08: night session fires immediately with COPY-04, dedups across 00:00 and process restart, resets next trading_date."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    strat_engine = _make_short_strategy(tmp_path)

    td_tue = date(2026, 4, 7)  # Monday 23:55 & Tuesday 00:05 & Tuesday 10:00 all belong to Tue trading_date
    td_wed = date(2026, 4, 8)  # Tuesday 21:05 belongs to Wed trading_date

    hist_df = pl.DataFrame(
        {
            "symbol": ["RB888.SHFE"],
            "name": ["螺纹钢主连"],
            "exchange": ["SHFE"],
            "contract_type": ["main"],
            "date": [date(2026, 4, 3)],
            "close": [3550.0],
            "raw_close": [3550.0],
            "volume": [100000.0],
            "open_interest": [200000.0],
        }
    )
    live_snap = pl.DataFrame(
        {
            "symbol": ["RB888.SHFE"],
            "name": ["螺纹钢主连"],
            "exchange": ["SHFE"],
            "contract_type": ["main"],
            "close": [3420.0],
            "raw_close": [3420.0],
            "pre_settlement": [3480.0],
            "change_pct": [(3420.0 - 3480.0) / 3480.0],
            "volume": [120000.0],
            "open_interest": [210000.0],
            "oi_change": [10000.0],
        }
    )

    rule = monitor_rules.normalize(
        {
            "id": "fut_strat_1",
            "name": "夜盘空头监控",
            "type": "strategy",
            "asset_type": "futures",
            "scope": "all_main",
            "strategy_id": "fut_short_strat",
            "notify_events": ["entry_long", "entry_short"],
            "cooldown_seconds": 0,
            "enabled": True,
        }
    )

    def _build_engine() -> MonitorRuleEngine:
        eng = MonitorRuleEngine()
        eng.set_strategy_engine(strat_engine)
        eng.set_data_dir(data_dir)
        eng.set_history_loader_futures(lambda td, lb, roll="back_diff": (hist_df, ()))
        eng.set_rules([rule])
        return eng

    # 1) Monday 23:55 (td_tue) -> fires immediately (AC-05)
    eng1 = _build_engine()
    events_2355 = eng1.evaluate(live_snap, asset_type="futures", reset_strategy_results=False, trading_date=td_tue, mono_now=1000.0)
    assert len(events_2355) == 1
    ev = events_2355[0]
    assert ev["type"] == "entry_short"
    assert ev["asset_type"] == "futures"
    assert ev["trading_date"] == "2026-04-07"
    assert "策略「期货空头突破」触发开空信号" in ev["message"]
    assert "现价 3420" in ev["message"]
    assert "-1.72%" in ev["message"]
    # No internal enum leakage (AC-09)
    assert "entry_short" not in ev["message"]
    # _body_with_quote must NOT duplicate 现价
    assert _body_with_quote(ev["message"], ev) == ev["message"]

    # Persist to AlertStore (simulating live runtime)
    alert_store.append_many(data_dir, events_2355)

    # 2) Tuesday 00:05 (same td_tue) -> suppressed by trading_date dedup
    events_0005 = eng1.evaluate(live_snap, asset_type="futures", reset_strategy_results=False, trading_date=td_tue, mono_now=1600.0)
    assert events_0005 == []

    # 3) Simulated process restart at Tuesday 10:00 (same td_tue) -> rebuild engine + restore from AlertStore
    eng2 = _build_engine()
    restored = eng2.restore_futures_dedup_state(data_dir, td_tue)
    assert restored >= 1
    events_1000 = eng2.evaluate(live_snap, asset_type="futures", reset_strategy_results=False, trading_date=td_tue, mono_now=2000.0)
    assert events_1000 == []

    # 4) Tuesday 21:05 (new trading_date = td_wed) -> state resets, fires again!
    events_2105 = eng2.evaluate(live_snap, asset_type="futures", reset_strategy_results=False, trading_date=td_wed, mono_now=5000.0)
    assert len(events_2105) == 1
    assert events_2105[0]["trading_date"] == "2026-04-08"


# ── AC-06: Limit-up / OI surge & pre_settlement fallback + prev_oi<=0 null ──


def test_futures_limit_up_oi_surge_and_pre_settlement_degradation():
    """AC-06 / BR-04: pre_settlement change_pct, degraded note, and null oi_change_pct when prev_oi <= 0."""
    raw_df = pl.DataFrame(
        {
            "symbol": ["RB888.SHFE", "CU888.SHFE", "AU888.SHFE"],
            "name": ["螺纹钢主连", "沪铜主连", "沪金主连"],
            "close": [3745.0, 71000.0, 560.0],
            "raw_close": [3745.0, 71000.0, 560.0],
            "pre_settlement": [3500.0, None, 550.0],
            "prev_close": [3520.0, 70000.0, 550.0],
            "open_interest": [215000.0, 115000.0, 10000.0],
            "oi_change": [15000.0, 15000.0, 10000.0],  # AU888 prev_oi = 0 -> oi_change_pct must be None
            "signal_limit_up": [True, False, False],
            "_pre_settlement_degraded": [False, True, False],
        }
    )
    snap = attach_futures_derived_metrics(raw_df)
    by_sym = {r["symbol"]: r for r in snap.to_dicts()}
    assert by_sym["RB888.SHFE"]["change_pct"] == pytest.approx((3745.0 - 3500.0) / 3500.0)
    assert by_sym["CU888.SHFE"]["change_pct"] == pytest.approx((71000.0 - 70000.0) / 70000.0)
    assert by_sym["RB888.SHFE"]["oi_change_pct"] == pytest.approx(15000.0 / 200000.0)
    assert by_sym["AU888.SHFE"]["oi_change_pct"] is None

    eng = MonitorRuleEngine()
    limit_rule = monitor_rules.normalize(
        {
            "id": "fut_limit_up",
            "name": "期货涨停",
            "type": "signal",
            "asset_type": "futures",
            "scope": "all",
            "conditions": [{"field": "signal_limit_up", "op": "truth"}],
            "cooldown_seconds": 0,
        }
    )
    oi_rule = monitor_rules.normalize(
        {
            "id": "fut_oi_surge",
            "name": "持仓量异动",
            "type": "price",
            "asset_type": "futures",
            "scope": "all",
            "conditions": [{"field": "oi_change_pct", "op": ">=", "value": 0.05}],
            "cooldown_seconds": 60,
        }
    )
    eng.set_rules([limit_rule, oi_rule])

    td = date(2026, 4, 7)
    events = eng.evaluate(snap, asset_type="futures", reset_strategy_results=False, trading_date=td, mono_now=100.0)

    limit_evs = [e for e in events if e["rule_id"] == "fut_limit_up"]
    assert len(limit_evs) == 1
    assert limit_evs[0]["symbol"] == "RB888.SHFE"
    assert "涨停预警" in limit_evs[0]["message"]
    assert "持仓 215000手（增仓 +15000手）" in limit_evs[0]["message"]

    oi_evs = {e["symbol"]: e for e in events if e["rule_id"] == "fut_oi_surge"}
    assert set(oi_evs.keys()) == {"RB888.SHFE", "CU888.SHFE"}
    # AU888 has prev_oi == 0 -> oi_change_pct is None -> must NOT fire
    assert "AU888.SHFE" not in oi_evs
    # CU888 has _pre_settlement_degraded=True -> must include fallback note
    assert oi_evs["CU888.SHFE"]["pre_settlement_degraded"] is True
    assert "（昨结缺失，按昨收参考）" in oi_evs["CU888.SHFE"]["message"]

    # Monotonic cooldown: 30s later (mono_now=130) suppressed; 61s later (mono_now=161) fires again
    events_cd = eng.evaluate(snap, asset_type="futures", reset_strategy_results=False, trading_date=td, mono_now=130.0)
    assert [e for e in events_cd if e["rule_id"] == "fut_oi_surge"] == []
    events_after = eng.evaluate(snap, asset_type="futures", reset_strategy_results=False, trading_date=td, mono_now=161.0)
    assert len([e for e in events_after if e["rule_id"] == "fut_oi_surge"]) == 2


# ── AC-07: Futures lifecycle (expiry + main rollover) ──


def test_futures_lifecycle_expire_and_rollover():
    """AC-07 / BR-05: expiry alert for <=10d delivery contracts and rollover alert, deduplicated per trading_date."""
    td = date(2026, 4, 7)
    inst_df = pl.DataFrame(
        {
            "symbol": ["RB2605.SHFE", "RB2610.SHFE", "RB888.SHFE"],
            "name": ["螺纹钢2605", "螺纹钢2610", "螺纹钢主连"],
            "contract_type": ["contract", "contract", "main"],
            "expire_date": [td + timedelta(days=7), td + timedelta(days=120), None],
        }
    )
    roll_df = pl.DataFrame(
        {
            "main_symbol": ["RB888.SHFE"],
            "trade_date": [td],
            "from_symbol": ["RB2605.SHFE"],
            "to_symbol": ["RB2610.SHFE"],
            "roll_gap": [80.0],
            "roll_ratio": [1.02],
            "source": ["derived"],
        },
        schema=FUTURES_ROLLOVER_SCHEMA,
    )

    eng = MonitorRuleEngine()
    eng.set_futures_instruments_loader(lambda: inst_df)
    eng.set_futures_rollover_loader(lambda: roll_df)
    eng.set_futures_watchlist_loader(lambda gid: {"RB2605.SHFE", "RB2610.SHFE", "RB888.SHFE"})
    eng.set_rules(
        [
            monitor_rules.normalize(
                {
                    "id": "fut_life_watch",
                    "name": "到期换月提醒",
                    "type": "futures_lifecycle",
                    "asset_type": "futures",
                    "scope": "watchlist_group",
                    "group_id": None,
                    "notify_expire": True,
                    "notify_rollover": True,
                    "expire_lead_days": 10,
                }
            )
        ]
    )

    evs = eng.evaluate_futures_lifecycle(trading_date=td)
    by_type = {e["type"]: e for e in evs}
    assert set(by_type.keys()) == {"futures_expire", "futures_rollover"}

    exp_ev = by_type["futures_expire"]
    assert exp_ev["symbol"] == "RB2605.SHFE"
    assert "剩余 7 天" in exp_ev["message"]
    assert "futures_lifecycle" not in exp_ev["message"]

    roll_ev = by_type["futures_rollover"]
    assert roll_ev["symbol"] == "RB888.SHFE"
    assert "RB2605.SHFE" in roll_ev["message"]
    assert "RB2610.SHFE" in roll_ev["message"]

    # Repeated evaluation on the same trading_date produces no duplicates
    assert eng.evaluate_futures_lifecycle(trading_date=td) == []


# ── AC-09 & AC-11: Hot-path short-circuit, async webhook non-blocking, rule hot-reload ──


def test_quote_service_futures_monitor_short_circuit_and_non_blocking_webhook(monkeypatch):
    """AC-09 & AC-11: zero futures rules short-circuits; slow 3s webhook does not block callback; disabling rule stops firing."""
    eng = MonitorRuleEngine()
    qs = QuoteService()
    qs._app_state = SimpleNamespace(monitor_engine=eng)

    snap = pl.DataFrame(
        {
            "symbol": ["RB888.SHFE"],
            "name": ["螺纹钢主连"],
            "close": [3600.0],
            "raw_close": [3600.0],
            "pre_settlement": [3500.0],
            "open_interest": [100000.0],
            "oi_change": [5000.0],
            "signal_limit_up": [True],
        }
    )

    # 1) No futures rules -> short-circuits immediately
    assert qs._evaluate_futures_monitors(snap, date(2026, 4, 7), set()) == []

    # 2) Add enabled futures rule with webhook channel; simulate 3s slow webhook delivery
    rule = monitor_rules.normalize(
        {
            "id": "fut_slow_wh",
            "name": "慢Webhook测试",
            "type": "signal",
            "asset_type": "futures",
            "scope": "all",
            "conditions": [{"field": "signal_limit_up", "op": "truth"}],
            "cooldown_seconds": 0,
            "webhook_channels": ["feishu"],
            "enabled": True,
        }
    )
    eng.set_rules([rule])

    webhook_started = threading.Event()

    def slow_send(*args, **kwargs):
        webhook_started.set()
        time.sleep(3.0)

    monkeypatch.setattr("app.services.preferences.get_feishu_webhook_url", lambda: "https://example.invalid/hook")
    monkeypatch.setattr("app.services.webhook_adapter.send_feishu", slow_send, raising=False)
    monkeypatch.setattr(qs, "_maybe_send_system_notifications", lambda alerts: None)
    monkeypatch.setattr(qs, "_broadcast_alerts", lambda alerts: None)

    t0 = time.perf_counter()
    events = qs._evaluate_futures_monitors(snap, date(2026, 4, 7), set())
    elapsed = time.perf_counter() - t0
    assert len(events) == 1
    # Must return immediately (well under 1s, never waiting for 3s webhook)
    assert elapsed < 1.0
    # Verify async webhook actually started on background executor (no false positive, P2-1)
    assert webhook_started.wait(timeout=1.0) is True

    # 3) AC-11: Disable rule atomically -> next round does not fire
    eng.set_rules([{**rule, "enabled": False}])
    assert qs._evaluate_futures_monitors(snap, date(2026, 4, 7), set()) == []


def test_real_incremental_pipeline_hot_path_limit_up_and_prev_close_fallback(monkeypatch):
    """P1-1: real compute_futures_enriched_incremental output (without prev_close / signal_limit_up)
    must trigger limit-up and degraded prev_close fallback through QuoteService._evaluate_futures_monitors."""
    from app.indicators.futures_pipeline import compute_futures_enriched_incremental
    from app.parquet import FUTURES_DAILY_STORAGE_SCHEMA

    td = date(2026, 4, 7)
    daily_df = pl.DataFrame(
        [
            {
                "symbol": "RB888.SHFE",
                "date": td,
                "open": 3600.0,
                "high": 3745.0,
                "low": 3590.0,
                "close": 3745.0,
                "volume": 100000.0,
                "amount": 3.7e9,
                "open_interest": 200000.0,
                "settlement_price": 3700.0,
                "pre_settlement": 3500.0,
            },
            {
                "symbol": "CU888.SHFE",
                "date": td,
                "open": 70500.0,
                "high": 72500.0,
                "low": 70200.0,
                "close": 72100.0,
                "volume": 50000.0,
                "amount": 1.8e10,
                "open_interest": 100000.0,
                "settlement_price": 71800.0,
                "pre_settlement": None,  # missing pre_settlement -> degraded
            },
        ],
        schema=FUTURES_DAILY_STORAGE_SCHEMA,
    )
    prev_day_df = pl.DataFrame(
        {
            "symbol": ["RB888.SHFE", "CU888.SHFE"],
            "prev_close": [3510.0, 70000.0],
            "prev_open_interest": [190000.0, 95000.0],
        }
    )
    specs_df = pl.DataFrame(
        {
            "symbol": ["RB888.SHFE", "CU888.SHFE"],
            "limit_ratio": [0.07, 0.07],
            "price_tick": [1.0, 10.0],
        }
    )
    enriched_df, degraded_syms = compute_futures_enriched_incremental(
        daily_df, prev_day_df=prev_day_df, instruments_df=specs_df
    )
    assert "prev_close" not in enriched_df.columns
    assert "signal_limit_up" not in enriched_df.columns
    assert "CU888.SHFE" in degraded_syms

    eng = MonitorRuleEngine()
    eng.set_rules(
        [
            monitor_rules.normalize(
                {
                    "id": "fut_lu_real",
                    "name": "实盘涨停",
                    "type": "signal",
                    "asset_type": "futures",
                    "scope": "all",
                    "conditions": [{"field": "signal_limit_up", "op": "truth"}],
                    "cooldown_seconds": 0,
                }
            ),
            monitor_rules.normalize(
                {
                    "id": "fut_deg_pct",
                    "name": "降级涨幅",
                    "type": "price",
                    "asset_type": "futures",
                    "scope": "symbols",
                    "symbols": ["CU888.SHFE"],
                    "conditions": [{"field": "change_pct", "op": ">=", "value": 0.02}],
                    "cooldown_seconds": 0,
                }
            ),
        ]
    )

    qs = QuoteService()
    qs._app_state = SimpleNamespace(monitor_engine=eng)
    # Use real FuturesQuoteWorker._atomic_merge_snapshot to verify end-to-end prev_close contract (P1-1)
    qs._futures_worker._atomic_merge_snapshot(
        enriched_df, prev_day_df=prev_day_df, degraded_syms=degraded_syms
    )
    assert qs._futures_worker.get_latest_quotes()["CU888.SHFE"]["prev_close"] == 70000.0
    monkeypatch.setattr(qs, "_broadcast_alerts", lambda alerts: None)
    monkeypatch.setattr(qs, "_maybe_send_system_notifications", lambda alerts: None)
    monkeypatch.setattr(qs, "_maybe_send_webhook", lambda events, e: None)

    events = qs._evaluate_futures_monitors(enriched_df, td, degraded_syms)
    by_rule = {e["rule_id"]: e for e in events}
    assert "fut_lu_real" in by_rule
    assert by_rule["fut_lu_real"]["symbol"] == "RB888.SHFE"
    assert "fut_deg_pct" in by_rule
    assert by_rule["fut_deg_pct"]["change_pct"] == pytest.approx((72100.0 - 70000.0) / 70000.0)
    assert "（昨结缺失，按昨收参考）" in by_rule["fut_deg_pct"]["message"]


def test_source_labels_and_concurrent_reset_isolation_and_startup_signature():
    """P1-2, P1-3, P1-4: Chinese SOURCE_LABELS, no premature stock result publish, valid resolve_trading_date signature."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.futures.sessions import build_unbounded_trading_day_fn, resolve_trading_date

    # P1-2: Chinese title for futures_lifecycle
    assert SOURCE_LABELS.get("futures_lifecycle") == "到期与换月"

    # P1-3: startup signature check (no TypeError)
    td_fn = build_unbounded_trading_day_fn([date(2026, 4, 7)])
    td = resolve_trading_date(datetime(2026, 4, 6, 22, 30, tzinfo=ZoneInfo("Asia/Shanghai")), is_trading_day_fn=td_fn)
    assert td == date(2026, 4, 7)

    # P1-4: futures round (reset_strategy_results=False) must NOT publish half-built stock _building_strategy_results
    eng = MonitorRuleEngine()
    eng._latest_strategy_results = {"stock_strat": {"total": 5, "as_of": "2026-04-07", "rows": []}}
    eng._building_strategy_results = {}  # simulate stock round in progress
    eng.set_rules(
        [
            monitor_rules.normalize(
                {
                    "id": "fut_conc",
                    "name": "并发测试",
                    "type": "price",
                    "asset_type": "futures",
                    "scope": "all",
                    "conditions": [{"field": "close", "op": ">", "value": 0}],
                    "cooldown_seconds": 0,
                }
            )
        ]
    )
    snap = pl.DataFrame({"symbol": ["RB888.SHFE"], "close": [3500.0], "change_pct": [0.01]})
    eng.evaluate(snap, asset_type="futures", reset_strategy_results=False, trading_date=date(2026, 4, 7))
    assert "stock_strat" in eng._latest_strategy_results
