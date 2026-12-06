"""Unit tests for China futures accounting kernel (F5: backend/app/futures/accounting.py).

Covers AC-01 ~ AC-13, NFR-01 ~ NFR-03, and all P0/P1/P2 design-review boundaries.
"""

from __future__ import annotations

import json
import math
import time
from datetime import date, datetime

import pytest

from app.futures import (
    FillEvent,
    FuturesAccount,
    FuturesAccountConfig,
    FuturesInstrument,
    SettlementEvent,
    SettlementPriceInput,
    replay_events,
)


def _rb_spec(**overrides) -> FuturesInstrument:
    base = dict(
        symbol="RB2610.SHFE",
        exchange="SHFE",
        product_id="RB",
        contract_type="contract",
        multiplier=10.0,
        price_tick=1.0,
        margin_ratio=0.10,
        fee_type="per_lot",
        open_fee=3.0,
        close_fee=3.0,
        close_today_fee=6.0,
    )
    base.update(overrides)
    return FuturesInstrument(**base)


def _if_spec(**overrides) -> FuturesInstrument:
    base = dict(
        symbol="IF2606.CFFEX",
        exchange="CFFEX",
        product_id="IF",
        contract_type="contract",
        multiplier=300.0,
        price_tick=0.2,
        margin_ratio=0.12,
        fee_type="by_amount",
        open_fee=0.000023,
        close_fee=0.000023,
        close_today_fee=0.00023,
    )
    base.update(overrides)
    return FuturesInstrument(**base)


def _cu_spec(**overrides) -> FuturesInstrument:
    base = dict(
        symbol="CU2610.SHFE",
        exchange="SHFE",
        product_id="CU",
        contract_type="contract",
        multiplier=5.0,
        price_tick=10.0,
        margin_ratio=0.10,
        fee_type="per_lot",
        open_fee=5.0,
        close_fee=5.0,
        close_today_fee=10.0,
    )
    base.update(overrides)
    return FuturesInstrument(**base)


def _assert_equity_conservation(account: FuturesAccount, snap) -> None:
    """BR-05 strong invariant: both P&L accounting methods match within 1e-6."""
    mtm_equity = (
        snap.settled_balance
        + snap.realized_mtm_pnl_today
        + snap.mtm_unrealized_pnl_today
        - snap.fees_today
    )
    assert snap.dynamic_equity == pytest.approx(mtm_equity, abs=1e-6)
    open_net = (
        snap.cumulative_realized_open_pnl
        + snap.open_unrealized_pnl
        - snap.cumulative_fees
    )
    assert (snap.dynamic_equity - account.config.initial_capital) == pytest.approx(
        open_net, abs=1e-6
    )


# ---------------------------------------------------------------------------
# AC-01: Bidirectional lock & max_side vs both_sides margin modes
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("mode", "expected_margin"),
    [("max_side", 10_560.0), ("both_sides", 17_600.0)],
)
def test_ac01_lock_positions_and_margin_modes(mode: str, expected_margin: float) -> None:
    rb = _rb_spec()
    acc = FuturesAccount(
        FuturesAccountConfig(initial_capital=100_000.0, lock_margin_mode=mode)  # type: ignore[arg-type]
    )
    d1 = date(2026, 5, 6)

    r1 = acc.apply_order(
        symbol="RB2610.SHFE",
        action="open_long",
        qty=2,
        raw_price=3500.0,
        spec=rb,
        trade_date=d1,
    )
    assert r1.accepted
    r2 = acc.apply_order(
        symbol="RB2610.SHFE",
        action="open_short",
        qty=3,
        raw_price=3520.0,
        spec=rb,
        trade_date=d1,
    )
    assert r2.accepted

    snap = acc.snapshot(specs={"RB2610.SHFE": rb}, mark_prices={"RB2610.SHFE": 3520.0})
    assert len(snap.positions) == 2
    long_p = acc.positions[("RB2610.SHFE", "long")]
    short_p = acc.positions[("RB2610.SHFE", "short")]
    assert (long_p.today_qty, long_p.yd_qty, long_p.open_avg_price) == (2, 0, 3500.0)
    assert (short_p.today_qty, short_p.yd_qty, short_p.open_avg_price) == (3, 0, 3520.0)
    assert snap.used_margin == pytest.approx(expected_margin, abs=1e-6)
    assert snap.cumulative_fees == pytest.approx(15.0, abs=1e-6)
    assert snap.dynamic_equity == pytest.approx(100_385.0, abs=1e-6)
    _assert_equity_conservation(acc, snap)


# ---------------------------------------------------------------------------
# AC-02: T+0 intraday open/close with close_today_fee & tick slippage
# ---------------------------------------------------------------------------
def test_ac02_intraday_close_today_fee_and_tick_slippage() -> None:
    rb = _rb_spec()
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    d1 = date(2026, 5, 6)

    r_open = acc.apply_order(
        symbol="RB2610.SHFE",
        action="open_long",
        qty=2,
        raw_price=3500.0,
        spec=rb,
        trade_date=d1,
        slippage_ticks=2,
    )
    assert r_open.accepted
    assert r_open.fills[0].fill_price == pytest.approx(3502.0)
    assert r_open.fills[0].commission == pytest.approx(6.0)

    r_close = acc.apply_order(
        symbol="RB2610.SHFE",
        action="close_long",
        qty=2,
        raw_price=3550.0,
        spec=rb,
        trade_date=d1,
        slippage_ticks=2,
    )
    assert r_close.accepted
    fill = r_close.fills[0]
    assert fill.fill_price == pytest.approx(3548.0)
    assert (fill.closed_yd_qty, fill.closed_today_qty) == (0, 2)
    assert fill.commission == pytest.approx(12.0)
    assert fill.close_today_fee_cost == pytest.approx(12.0)
    assert fill.realized_mtm_pnl == pytest.approx(920.0)

    snap = r_close.snapshot
    assert snap is not None
    assert snap.dynamic_equity == pytest.approx(100_902.0, abs=1e-6)
    assert snap.used_margin == 0.0
    assert not acc.positions
    _assert_equity_conservation(acc, snap)


# ---------------------------------------------------------------------------
# AC-03: Overnight close_yesterday + mixed yd/today yesterday-first split
# ---------------------------------------------------------------------------
def test_ac03_mixed_yd_today_yesterday_first_and_dual_pnl() -> None:
    rb = _rb_spec()
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    d1, d2 = date(2026, 5, 6), date(2026, 5, 7)

    assert acc.apply_order(
        symbol="RB2610.SHFE", action="open_long", qty=2, raw_price=3500.0, spec=rb, trade_date=d1
    ).accepted
    acc.settle_day(
        trade_date=d1,
        specs={"RB2610.SHFE": rb},
        prices={"RB2610.SHFE": SettlementPriceInput(settlement_price=3540.0)},
    )
    assert acc.apply_order(
        symbol="RB2610.SHFE", action="open_long", qty=2, raw_price=3560.0, spec=rb, trade_date=d2
    ).accepted
    pos_mid = acc.positions[("RB2610.SHFE", "long")]
    assert (pos_mid.yd_qty, pos_mid.today_qty) == (2, 2)
    assert pos_mid.open_avg_price == pytest.approx(3530.0)
    assert pos_mid.today_open_avg == pytest.approx(3560.0)

    res = acc.apply_order(
        symbol="RB2610.SHFE", action="close_long", qty=3, raw_price=3580.0, spec=rb, trade_date=d2
    )
    assert res.accepted
    fill = res.fills[0]
    assert (fill.closed_yd_qty, fill.closed_today_qty) == (2, 1)
    assert fill.close_yd_fee_cost == pytest.approx(6.0)
    assert fill.close_today_fee_cost == pytest.approx(6.0)
    assert fill.commission == pytest.approx(12.0)
    assert fill.realized_mtm_pnl == pytest.approx(1000.0)
    assert fill.realized_open_pnl == pytest.approx(1500.0)

    snap = res.snapshot
    assert snap is not None
    assert snap.open_unrealized_pnl == pytest.approx(500.0)
    assert snap.cumulative_fees == pytest.approx(24.0)
    assert snap.dynamic_equity == pytest.approx(101_976.0, abs=1e-6)
    _assert_equity_conservation(acc, snap)

    rem = acc.positions[("RB2610.SHFE", "long")]
    assert (rem.yd_qty, rem.today_qty) == (0, 1)
    assert rem.prev_settlement is None
    assert rem.today_open_avg == pytest.approx(3560.0)
    assert rem.open_avg_price == pytest.approx(3530.0)


# ---------------------------------------------------------------------------
# AC-04: Net target reversal (yesterday-first, split-leg) & lock convergence
# ---------------------------------------------------------------------------
def test_ac04_net_target_reversal_and_lock_convergence() -> None:
    rb = _rb_spec()
    d1, d2 = date(2026, 5, 6), date(2026, 5, 7)

    # Scenario A: sufficient funds reversal (1 yd + 1 today long -> -2 short)
    acc_a = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    acc_a.apply_order(symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d1)
    acc_a.settle_day(trade_date=d1, specs={"RB2610.SHFE": rb}, prices={"RB2610.SHFE": SettlementPriceInput(3500.0)})
    acc_a.apply_order(symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d2)

    res_a = acc_a.apply_net_target(
        symbol="RB2610.SHFE", target_net_qty=-2, raw_price=3520.0, spec=rb, trade_date=d2
    )
    assert res_a.accepted
    assert len(res_a.fills) == 2
    assert res_a.fills[0].action == "close_long"
    assert (res_a.fills[0].closed_yd_qty, res_a.fills[0].closed_today_qty) == (1, 1)
    assert res_a.fills[1].action == "open_short"
    assert res_a.fills[1].qty == 2
    assert set(acc_a.positions.keys()) == {("RB2610.SHFE", "short")}
    assert acc_a.positions[("RB2610.SHFE", "short")].today_qty == 2

    # Scenario B: close succeeds, new open rejected (close leg NOT rolled back)
    acc_b = FuturesAccount(FuturesAccountConfig(initial_capital=10_000.0))
    acc_b.apply_order(symbol="RB2610.SHFE", action="open_long", qty=2, raw_price=3500.0, spec=rb, trade_date=d1)
    res_b = acc_b.apply_net_target(
        symbol="RB2610.SHFE", target_net_qty=-10, raw_price=3500.0, spec=rb, trade_date=d1
    )
    assert not res_b.accepted
    assert len(res_b.fills) == 1
    assert res_b.fills[0].action == "close_long"
    assert res_b.rejection is not None
    assert res_b.rejection.reason == "INSUFFICIENT_MARGIN"
    assert res_b.snapshot is not None
    assert not acc_b.positions

    # Scenario C: locked (long 2 + short 1) -> target_net_qty = +3
    acc_c = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    acc_c.apply_order(symbol="RB2610.SHFE", action="open_long", qty=2, raw_price=3500.0, spec=rb, trade_date=d1)
    acc_c.apply_order(symbol="RB2610.SHFE", action="open_short", qty=1, raw_price=3510.0, spec=rb, trade_date=d1)
    res_c = acc_c.apply_net_target(
        symbol="RB2610.SHFE", target_net_qty=3, raw_price=3520.0, spec=rb, trade_date=d1
    )
    assert res_c.accepted
    assert [f.action for f in res_c.fills] == ["close_short", "open_long"]
    assert [f.qty for f in res_c.fills] == [1, 1]
    assert set(acc_c.positions.keys()) == {("RB2610.SHFE", "long")}
    assert acc_c.positions[("RB2610.SHFE", "long")].total_qty == 3


# ---------------------------------------------------------------------------
# AC-05: Multi-day MTM settlement & dual-P&L equity conservation
# ---------------------------------------------------------------------------
def test_ac05_daily_mtm_settlement_and_equity_conservation() -> None:
    rb = _rb_spec()
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    d1, d2 = date(2026, 5, 6), date(2026, 5, 7)

    acc.apply_order(symbol="RB2610.SHFE", action="open_long", qty=2, raw_price=3500.0, spec=rb, trade_date=d1)

    s1 = acc.settle_day(
        trade_date=d1,
        specs={"RB2610.SHFE": rb},
        prices={"RB2610.SHFE": SettlementPriceInput(settlement_price=3600.0)},
    )
    assert s1.settled_balance == pytest.approx(101_994.0, abs=1e-6)
    assert s1.used_margin == pytest.approx(7_200.0, abs=1e-6)
    assert s1.available_cash == pytest.approx(94_794.0, abs=1e-6)
    assert s1.open_unrealized_pnl == pytest.approx(2_000.0, abs=1e-6)
    pos = acc.positions[("RB2610.SHFE", "long")]
    assert (pos.yd_qty, pos.today_qty, pos.prev_settlement, pos.open_avg_price) == (
        2,
        0,
        3600.0,
        3500.0,
    )
    _assert_equity_conservation(
        acc, acc.snapshot(specs={"RB2610.SHFE": rb}, mark_prices={"RB2610.SHFE": 3600.0})
    )

    s2 = acc.settle_day(
        trade_date=d2,
        specs={"RB2610.SHFE": rb},
        prices={"RB2610.SHFE": SettlementPriceInput(settlement_price=3450.0)},
    )
    assert s2.settled_balance == pytest.approx(98_994.0, abs=1e-6)
    assert s2.open_unrealized_pnl == pytest.approx(-1_000.0, abs=1e-6)
    _assert_equity_conservation(
        acc, acc.snapshot(specs={"RB2610.SHFE": rb}, mark_prices={"RB2610.SHFE": 3450.0})
    )


# ---------------------------------------------------------------------------
# AC-06: Settlement price fallback & dual-missing fail-closed atomicity
# ---------------------------------------------------------------------------
def test_ac06_settlement_fallback_and_fail_closed_atomicity() -> None:
    rb = _rb_spec()
    d1 = date(2026, 5, 6)

    # Scenario A: close fallback
    acc_a = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    acc_a.apply_order(symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d1)
    res_a = acc_a.settle_day(
        trade_date=d1,
        specs={"RB2610.SHFE": rb},
        prices={"RB2610.SHFE": SettlementPriceInput(settlement_price=None, close=3550.0)},
    )
    assert res_a.mark_basis == {"RB2610.SHFE": "close_fallback"}
    assert res_a.effective_prices == {"RB2610.SHFE": 3550.0}

    # Scenario B: both missing -> ValueError & zero mutation
    acc_b = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    acc_b.apply_order(symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d1)
    before = acc_b.to_dict()
    with pytest.raises(ValueError, match="结算价与收盘价均缺失"):
        acc_b.settle_day(
            trade_date=d1,
            specs={"RB2610.SHFE": rb},
            prices={"RB2610.SHFE": SettlementPriceInput(settlement_price=None, close=0.0)},
        )
    assert acc_b.to_dict() == before


# ---------------------------------------------------------------------------
# AC-07: by_amount commission & fee_multiplier
# ---------------------------------------------------------------------------
def test_ac07_by_amount_commission_and_multiplier() -> None:
    if_spec = _if_spec()
    acc = FuturesAccount(
        FuturesAccountConfig(initial_capital=500_000.0, fee_multiplier=1.1)
    )
    d1 = date(2026, 5, 6)

    r_open = acc.apply_order(
        symbol="IF2606.CFFEX", action="open_long", qty=1, raw_price=4000.0, spec=if_spec, trade_date=d1
    )
    assert r_open.accepted
    assert r_open.fills[0].commission == pytest.approx(30.36, abs=1e-6)

    r_close = acc.apply_order(
        symbol="IF2606.CFFEX", action="close_long", qty=1, raw_price=4010.0, spec=if_spec, trade_date=d1
    )
    assert r_close.accepted
    assert r_close.fills[0].commission == pytest.approx(304.359, abs=1e-6)


# ---------------------------------------------------------------------------
# AC-08: Insufficient margin, warning, force-close, deterministic plan & bankruptcy
# ---------------------------------------------------------------------------
def test_ac08_risk_levels_force_liquidation_and_bankruptcy() -> None:
    cu = _cu_spec()  # margin @ 70000: 1 * 70000 * 5 * 0.1 = 35,000
    rb = _rb_spec()  # margin @ 3500: 1 * 3500 * 10 * 0.1 = 3,500
    specs = {"CU2610.SHFE": cu, "RB2610.SHFE": rb}
    acc = FuturesAccount(
        FuturesAccountConfig(initial_capital=50_000.0, warning_ratio=0.80, force_close_ratio=1.00)
    )
    d1 = date(2026, 5, 6)

    assert acc.apply_order(
        symbol="CU2610.SHFE", action="open_long", qty=1, raw_price=70_000.0, spec=cu, trade_date=d1
    ).accepted
    assert acc.apply_order(
        symbol="RB2610.SHFE",
        action="open_long",
        qty=1,
        raw_price=3_500.0,
        spec=rb,
        trade_date=d1,
        specs=specs,
        mark_prices={"CU2610.SHFE": 70_000.0, "RB2610.SHFE": 3_500.0},
    ).accepted

    # Scenario A: insufficient margin reject
    before = acc.to_dict()
    rej = acc.apply_order(
        symbol="CU2610.SHFE",
        action="open_long",
        qty=1,
        raw_price=70_000.0,
        spec=cu,
        trade_date=d1,
        specs=specs,
        mark_prices={"CU2610.SHFE": 70_000.0, "RB2610.SHFE": 3_500.0},
    )
    assert not rej.accepted
    assert rej.rejection is not None and rej.rejection.reason == "INSUFFICIENT_MARGIN"
    assert rej.snapshot is None
    assert acc.to_dict() == before

    # Scenario B: warning (0.80 <= risk_ratio < 1.00)
    marks_warn = {"CU2610.SHFE": 69_000.0, "RB2610.SHFE": 3_500.0}
    risk_warn = acc.assess_risk(specs=specs, mark_prices=marks_warn)
    assert risk_warn.is_warning and not risk_warn.is_force_close and not risk_warn.is_bankrupt
    assert acc.plan_force_liquidation(specs=specs, mark_prices=marks_warn) == []

    # Scenario C: force close (risk_ratio >= 1.00) -> prioritize largest margin (CU)
    marks_fc = {"CU2610.SHFE": 66_000.0, "RB2610.SHFE": 3_500.0}
    risk_fc = acc.assess_risk(specs=specs, mark_prices=marks_fc)
    assert risk_fc.is_force_close and risk_fc.margin_deficit > 0 and not risk_fc.is_bankrupt

    snap_before = acc.to_dict()
    plan = acc.plan_force_liquidation(specs=specs, mark_prices=marks_fc)
    assert acc.to_dict() == snap_before  # read-only guarantee
    assert len(plan) == 1
    assert plan[0].symbol == "CU2610.SHFE"
    assert plan[0].projected_risk_ratio < 1.0

    # Scenario D: bankruptcy (dynamic_equity < 0)
    marks_bk = {"CU2610.SHFE": 55_000.0, "RB2610.SHFE": 3_500.0}
    risk_bk = acc.assess_risk(specs=specs, mark_prices=marks_bk)
    assert math.isinf(risk_bk.risk_ratio)
    assert risk_bk.is_force_close and risk_bk.is_bankrupt
    bk_plan = acc.plan_force_liquidation(specs=specs, mark_prices=marks_bk)
    assert len(bk_plan) == 2  # closes all positions and terminates cleanly


# ---------------------------------------------------------------------------
# AC-09: Invalid spec fail-closed & unit-isolated fee fallback
# ---------------------------------------------------------------------------
def test_ac09_invalid_spec_and_unit_isolated_fee_fallback() -> None:
    acc = FuturesAccount(
        FuturesAccountConfig(
            initial_capital=500_000.0,
            default_per_lot_fee=2.0,
            default_by_amount_fee=0.0001,
        )
    )
    d1 = date(2026, 5, 6)

    for bad_spec, ticks in (
        (_rb_spec(multiplier=None), 0),
        (_rb_spec(margin_ratio=None), 0),
        (_rb_spec(price_tick=None), 1),
    ):
        res = acc.apply_order(
            symbol="RB2610.SHFE",
            action="open_long",
            qty=1,
            raw_price=3500.0,
            spec=bad_spec,
            trade_date=d1,
            slippage_ticks=ticks,
        )
        assert not res.accepted
        assert res.rejection is not None and res.rejection.reason == "INVALID_SPEC"
        assert not acc.positions

    # (4) per_lot: open_fee=None -> 2.0, close_today_fee=None -> close_fee=5.0
    rb_fb = _rb_spec(open_fee=None, close_fee=5.0, close_today_fee=None)
    r_open = acc.apply_order(
        symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb_fb, trade_date=d1
    )
    assert r_open.accepted and r_open.fills[0].fee_fallback
    assert r_open.fills[0].commission == pytest.approx(2.0)

    r_close = acc.apply_order(
        symbol="RB2610.SHFE", action="close_long", qty=1, raw_price=3510.0, spec=rb_fb, trade_date=d1
    )
    assert r_close.accepted and r_close.fills[0].fee_fallback
    assert r_close.fills[0].commission == pytest.approx(5.0)

    # (5) by_amount: open_fee=None -> MUST use default_by_amount_fee=0.0001 (NOT 2.0)
    if_fb = _if_spec(open_fee=None, close_fee=None, close_today_fee=None)
    r_if = acc.apply_order(
        symbol="IF2606.CFFEX", action="open_long", qty=1, raw_price=4000.0, spec=if_fb, trade_date=d1
    )
    assert r_if.accepted and r_if.fills[0].fee_fallback
    assert r_if.fills[0].commission == pytest.approx(1 * 4000.0 * 300.0 * 0.0001)


# ---------------------------------------------------------------------------
# AC-10: Explicit close_today / close_yesterday insufficient position
# ---------------------------------------------------------------------------
def test_ac10_explicit_close_today_yesterday_insufficient_position() -> None:
    rb = _rb_spec()
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    d1, d2 = date(2026, 5, 6), date(2026, 5, 7)

    acc.apply_order(symbol="RB2610.SHFE", action="open_long", qty=2, raw_price=3500.0, spec=rb, trade_date=d1)
    acc.settle_day(trade_date=d1, specs={"RB2610.SHFE": rb}, prices={"RB2610.SHFE": SettlementPriceInput(3500.0)})
    before = acc.to_dict()

    for act, qty in (("close_today_long", 1), ("close_yesterday_long", 3)):
        res = acc.apply_order(
            symbol="RB2610.SHFE",
            action=act,  # type: ignore[arg-type]
            qty=qty,
            raw_price=3510.0,
            spec=rb,
            trade_date=d2,
        )
        assert not res.accepted
        assert res.rejection is not None and res.rejection.reason == "INSUFFICIENT_POSITION"
        assert acc.to_dict() == before


# ---------------------------------------------------------------------------
# AC-11: Serialization round-trip & deterministic event replay
# ---------------------------------------------------------------------------
def test_ac11_serialization_and_deterministic_replay() -> None:
    rb = _rb_spec()
    cfg = FuturesAccountConfig(initial_capital=100_000.0)
    acc = FuturesAccount(cfg)
    d1, d2 = date(2026, 5, 6), date(2026, 5, 7)
    events: list[FillEvent | SettlementEvent] = []

    for act, qty, px, td in (
        ("open_long", 2, 3500.0, d1),
        ("open_long", 1, 3530.0, d1),
        ("close_today_long", 1, 3540.0, d1),
    ):
        res = acc.apply_order(
            symbol="RB2610.SHFE", action=act, qty=qty, raw_price=px, spec=rb, trade_date=td  # type: ignore[arg-type]
        )
        assert res.accepted
        events.append(FillEvent.from_fill_record(res.fills[0]))

    p1 = {"RB2610.SHFE": SettlementPriceInput(settlement_price=3550.0)}
    acc.settle_day(trade_date=d1, specs={"RB2610.SHFE": rb}, prices=p1)
    events.append(SettlementEvent(trade_date=d1, prices=p1))

    # Day2 reversal + explicit lock
    r_rev = acc.apply_net_target(
        symbol="RB2610.SHFE", target_net_qty=-2, raw_price=3560.0, spec=rb, trade_date=d2
    )
    assert r_rev.accepted
    events.extend(FillEvent.from_fill_record(f) for f in r_rev.fills)

    r_lock = acc.apply_order(
        symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3570.0, spec=rb, trade_date=d2
    )
    assert r_lock.accepted
    events.append(FillEvent.from_fill_record(r_lock.fills[0]))

    s1_dict = acc.to_dict()
    s2 = FuturesAccount.from_dict(json.loads(json.dumps(s1_dict)))
    s3 = replay_events(cfg, events, specs={"rb2610.shfe": rb})  # also verifies lowercase key compat

    assert s2.to_dict() == s1_dict
    assert s3.to_dict() == s1_dict
    marks = {"RB2610.SHFE": 3580.0}
    snap1 = acc.snapshot(specs={"RB2610.SHFE": rb}, mark_prices=marks)
    snap2 = s2.snapshot(specs={"RB2610.SHFE": rb}, mark_prices=marks)
    snap3 = s3.snapshot(specs={"RB2610.SHFE": rb}, mark_prices=marks)
    assert snap1 == snap2 == snap3
    _assert_equity_conservation(acc, snap1)


# ---------------------------------------------------------------------------
# AC-12: max_side lock liquidation (large-side first & paired) + stale mark
# ---------------------------------------------------------------------------
def test_ac12_max_side_lock_liquidation_and_missing_marks() -> None:
    rb = _rb_spec()
    cu = _cu_spec()
    d1 = date(2026, 5, 6)

    # Scenario A: max_side long 3 / short 1 -> close large side (long) first
    acc_a = FuturesAccount(FuturesAccountConfig(initial_capital=12_000.0, lock_margin_mode="max_side"))
    acc_a.apply_order(symbol="RB2610.SHFE", action="open_long", qty=3, raw_price=3500.0, spec=rb, trade_date=d1)
    acc_a.apply_order(symbol="RB2610.SHFE", action="open_short", qty=1, raw_price=3500.0, spec=rb, trade_date=d1)
    # Price drops -> long loses 3*100*10=-3000, short gains +1000 -> net -2000 -> eq ~9988, margin 3*3400=10200 -> risk>1
    plan_a = acc_a.plan_force_liquidation(
        specs={"RB2610.SHFE": rb}, mark_prices={"RB2610.SHFE": 3400.0}, slippage_ticks=1
    )
    assert len(plan_a) == 1
    assert plan_a[0].side == "long"
    assert plan_a[0].action == "close_long"
    assert plan_a[0].projected_risk_ratio < 1.0

    # Scenario B: max_side locked equal (long 2 / short 2) -> paired close (long 1 + short 1)
    acc_b = FuturesAccount(FuturesAccountConfig(initial_capital=7_100.0, lock_margin_mode="max_side"))
    assert acc_b.apply_order(
        symbol="RB2610.SHFE", action="open_long", qty=2, raw_price=3500.0, spec=rb, trade_date=d1
    ).accepted
    assert acc_b.apply_order(
        symbol="RB2610.SHFE", action="open_short", qty=2, raw_price=3500.0, spec=rb, trade_date=d1
    ).accepted
    # Price rises to 3600 -> equity unchanged (7088), margin = 2*3600 = 7200 -> risk > 1.0
    plan_b = acc_b.plan_force_liquidation(
        specs={"RB2610.SHFE": rb}, mark_prices={"RB2610.SHFE": 3600.0}, slippage_ticks=1
    )
    assert len(plan_b) == 2
    assert [(i.side, i.qty) for i in plan_b] == [("long", 1), ("short", 1)]
    assert plan_b[1].projected_risk_ratio < 1.0

    # Scenario C: multi-contract missing mark -> fail-closed by default, stale fallback when enabled
    acc_c = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    specs = {"RB2610.SHFE": rb, "CU2610.SHFE": cu}
    acc_c.apply_order(symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d1)
    acc_c.apply_order(
        symbol="CU2610.SHFE",
        action="open_long",
        qty=1,
        raw_price=70_000.0,
        spec=cu,
        trade_date=d1,
        specs=specs,
        mark_prices={"RB2610.SHFE": 3500.0, "CU2610.SHFE": 70_000.0},
    )

    with pytest.raises(ValueError, match="缺失有效盯市价"):
        acc_c.snapshot(specs=specs, mark_prices={"CU2610.SHFE": 70_000.0})

    before_c = acc_c.to_dict()
    with pytest.raises(ValueError, match="缺失有效盯市价"):
        acc_c.apply_order(
            symbol="CU2610.SHFE",
            action="close_long",
            qty=1,
            raw_price=70_100.0,
            spec=cu,
            trade_date=d1,
            specs=specs,
            mark_prices={"CU2610.SHFE": 70_100.0},
        )
    # P1-1: close path failed before mutation -> zero dirty state
    assert acc_c.to_dict() == before_c

    stale_snap = acc_c.snapshot(
        specs=specs, mark_prices={"CU2610.SHFE": 70_000.0}, allow_stale_mark=True
    )
    assert stale_snap.stale_mark_symbols == ("RB2610.SHFE",)


# ---------------------------------------------------------------------------
# AC-13: Trade-date state-machine guard & flat-account settlement
# ---------------------------------------------------------------------------
def test_ac13_trade_date_guards_and_flat_settlement() -> None:
    rb = _rb_spec()
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    d1, d2, d3 = date(2026, 5, 6), date(2026, 5, 7), date(2026, 5, 8)

    # Scenario A: flat-account EOD settlement
    acc.apply_order(symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d1)
    acc.apply_order(symbol="RB2610.SHFE", action="close_long", qty=1, raw_price=3550.0, spec=rb, trade_date=d1)
    s1 = acc.settle_day(trade_date=d1, prices={})
    assert s1.settled_balance == pytest.approx(100_491.0, abs=1e-6)
    assert acc.realized_mtm_pnl_today == 0.0
    assert acc.fees_today == 0.0
    assert acc.last_settled_date == d1
    assert acc.current_trade_date is None

    # Scenario B: duplicate settlement raises ValueError
    with pytest.raises(ValueError, match="不晚于上次已结算日"):
        acc.settle_day(trade_date=d1, prices={})

    # Scenario D: stale trade_date order rejected
    r_stale = acc.apply_order(
        symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d1
    )
    assert not r_stale.accepted
    assert r_stale.rejection is not None and r_stale.rejection.reason == "STALE_TRADE_DATE"

    # Scenario C: unsettled prior day rejected
    assert acc.apply_order(
        symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d2
    ).accepted
    r_unsettled = acc.apply_order(
        symbol="RB2610.SHFE", action="close_long", qty=1, raw_price=3510.0, spec=rb, trade_date=d3
    )
    assert not r_unsettled.accepted
    assert r_unsettled.rejection is not None and r_unsettled.rejection.reason == "UNSETTLED_PRIOR_DAY"

    # P0-1: settle_day skipping Day2 directly to Day3 must fail-closed
    with pytest.raises(ValueError, match="与当前未结转交易日"):
        acc.settle_day(
            trade_date=d3,
            specs={"RB2610.SHFE": rb},
            prices={"RB2610.SHFE": SettlementPriceInput(3510.0)},
        )


# ---------------------------------------------------------------------------
# Design-review P0/P1/P2 boundary tests & NFR-03 performance benchmark
# ---------------------------------------------------------------------------
def test_review_boundaries_liquidation_freeze_and_slippage_checks() -> None:
    rb = _rb_spec()
    d1, d2 = date(2026, 5, 6), date(2026, 5, 7)

    # P0-2: allow_stale_mark=True freezes mark price before liquidation loop
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=7_000.0))
    acc.apply_order(symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d1)
    acc.settle_day(trade_date=d1, specs={"RB2610.SHFE": rb}, prices={"RB2610.SHFE": SettlementPriceInput(3400.0)})
    acc.apply_order(symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3600.0, spec=rb, trade_date=d2)
    # Mark missing -> frozen to prev_settlement=3400 (equity ~ 6000 - 2000 - 6 = 3994, margin 2*3400=6800 -> risk>1)
    plan = acc.plan_force_liquidation(
        specs={"RB2610.SHFE": rb}, mark_prices={}, allow_stale_mark=True
    )
    assert len(plan) == 1
    assert plan[0].estimated_price == pytest.approx(3400.0)
    assert plan[0].qty == 1

    # P0-3: slippage_ticks > 0 with missing price_tick raises ValueError
    rb_no_tick = _rb_spec(price_tick=None)
    with pytest.raises(ValueError, match="price_tick"):
        acc.plan_force_liquidation(
            specs={"RB2610.SHFE": rb_no_tick},
            mark_prices={"RB2610.SHFE": 3300.0},
            slippage_ticks=1,
        )

    # P0-3: extreme low mark where fill_price <= 0 raises ValueError
    with pytest.raises(ValueError, match="滑点后价格非法"):
        acc.plan_force_liquidation(
            specs={"RB2610.SHFE": rb},
            mark_prices={"RB2610.SHFE": 1.0},
            slippage_ticks=2,
        )


def test_review_boundaries_stale_order_net_zero_noop_and_from_dict() -> None:
    rb = _rb_spec()
    d1 = date(2026, 5, 6)

    # P1-3: allow_stale_mark=True deterministic order (long before short) regardless of insertion order
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    acc.apply_order(symbol="RB2610.SHFE", action="open_short", qty=1, raw_price=3520.0, spec=rb, trade_date=d1)
    acc.apply_order(symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d1)
    snap_live = acc.snapshot(specs={"RB2610.SHFE": rb}, mark_prices={}, allow_stale_mark=True)
    snap_restored = FuturesAccount.from_dict(acc.to_dict()).snapshot(
        specs={"RB2610.SHFE": rb}, mark_prices={}, allow_stale_mark=True
    )
    assert snap_live.positions[0].mark_price == pytest.approx(3500.0)
    assert snap_live == snap_restored

    # P1-4: target_net_qty == 0 on locked position closes long first then short
    res_flat = acc.apply_net_target(
        symbol="RB2610.SHFE", target_net_qty=0, raw_price=3510.0, spec=rb, trade_date=d1
    )
    assert res_flat.accepted
    assert [f.action for f in res_flat.fills] == ["close_long", "close_short"]

    # P1-4: pure no-op does not mutate current_trade_date
    acc_noop = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    res_noop = acc_noop.apply_net_target(
        symbol="RB2610.SHFE", target_net_qty=0, raw_price=3500.0, spec=rb, trade_date=d1
    )
    assert res_noop.accepted and res_noop.fills == () and res_noop.snapshot is not None
    assert acc_noop.current_trade_date is None

    # P2-1: from_dict rejects bad schema_version, NaN, and invalid date ordering
    bad = acc.to_dict()
    bad["schema_version"] = 999
    with pytest.raises(ValueError, match="schema_version"):
        FuturesAccount.from_dict(bad)

    bad_nan = acc.to_dict()
    bad_nan["settled_balance"] = float("nan")
    with pytest.raises(ValueError, match="有限数值"):
        FuturesAccount.from_dict(bad_nan)

    bad_date = acc.to_dict()
    bad_date["last_settled_date"] = "2026-05-06"
    bad_date["current_trade_date"] = "2026-05-06"
    with pytest.raises(ValueError, match="日期顺序非法"):
        FuturesAccount.from_dict(bad_date)


def test_czce_3digit_symbol_and_nfr03_performance() -> None:
    ma = FuturesInstrument(
        symbol="MA2609.CZCE",
        exchange="CZCE",
        product_id="MA",
        contract_type="contract",
        multiplier=10.0,
        price_tick=1.0,
        margin_ratio=0.10,
        fee_type="per_lot",
        open_fee=2.0,
        close_fee=2.0,
        close_today_fee=6.0,
    )
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=200_000.0))
    d1 = date(2026, 5, 6)

    # 3-digit CZCE symbol expanded deterministically via trade_date.year
    r_czce = acc.apply_order(
        symbol="MA609.CZCE", action="open_long", qty=1, raw_price=2500.0, spec=ma, trade_date=d1
    )
    assert r_czce.accepted
    assert r_czce.fills[0].symbol == "MA2609.CZCE"

    # NFR-03: average single call < 0.1ms (1000 iterations < 100ms)
    acc_perf = FuturesAccount(FuturesAccountConfig(initial_capital=1_000_000.0))
    rb = _rb_spec()
    t0 = time.perf_counter()
    for _ in range(500):
        acc_perf.apply_order(
            symbol="RB2610.SHFE", action="open_long", qty=1, raw_price=3500.0, spec=rb, trade_date=d1
        )
        acc_perf.apply_order(
            symbol="RB2610.SHFE", action="close_long", qty=1, raw_price=3505.0, spec=rb, trade_date=d1
        )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert (elapsed_ms / 1000.0) < 0.1, f"Avg call took {elapsed_ms / 1000.0:.4f}ms (>= 0.1ms)"


# ---------------------------------------------------------------------------
# Code-review P1/P2 regressions & coverage gap tests
# ---------------------------------------------------------------------------
def test_p1_1_reject_datetime_subclass_and_non_str_symbol() -> None:
    rb = _rb_spec()
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    dt = datetime(2026, 5, 6, 9, 30)

    r_dt = acc.apply_order(
        symbol="RB2610.SHFE",
        action="open_long",
        qty=1,
        raw_price=3500.0,
        spec=rb,
        trade_date=dt,  # type: ignore[arg-type]
    )
    assert not r_dt.accepted
    assert r_dt.rejection is not None and r_dt.rejection.reason == "STALE_TRADE_DATE"

    with pytest.raises(ValueError, match="非 datetime"):
        acc.settle_day(trade_date=dt, prices={})  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="非 datetime"):
        replay_events(
            acc.config,
            [
                FillEvent(
                    trade_date=dt,  # type: ignore[arg-type]
                    symbol="RB2610.SHFE",
                    action="open_long",
                    qty=1,
                    fill_price=3500.0,
                    commission=3.0,
                )
            ],
            specs={"RB2610.SHFE": rb},
        )

    # P2-1: non-str symbol returns INVALID_SPEC in apply_order and ValueError in replay
    r_sym = acc.apply_order(
        symbol=123,  # type: ignore[arg-type]
        action="open_long",
        qty=1,
        raw_price=3500.0,
        spec=rb,
        trade_date=date(2026, 5, 6),
    )
    assert not r_sym.accepted
    assert r_sym.rejection is not None and r_sym.rejection.reason == "INVALID_SPEC"

    with pytest.raises(ValueError, match="合约代码必须为字符串"):
        replay_events(
            acc.config,
            [
                FillEvent(
                    trade_date=date(2026, 5, 6),
                    symbol=123,  # type: ignore[arg-type]
                    action="open_long",
                    qty=1,
                    fill_price=3500.0,
                    commission=3.0,
                )
            ],
            specs={"RB2610.SHFE": rb},
        )


def test_p1_2_from_dict_strict_integrity_checks() -> None:
    rb = _rb_spec()
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    acc.apply_order(
        symbol="RB2610.SHFE",
        action="open_long",
        qty=1,
        raw_price=3500.0,
        spec=rb,
        trade_date=date(2026, 5, 6),
    )
    valid = acc.to_dict()

    # bool True must not bypass schema_version == 1
    bad_ver = {**valid, "schema_version": True}
    with pytest.raises(ValueError, match="schema_version"):
        FuturesAccount.from_dict(bad_ver)

    # missing initial_capital raises ValueError (not KeyError)
    bad_cfg = {**valid, "config": {}}
    with pytest.raises(ValueError, match="initial_capital"):
        FuturesAccount.from_dict(bad_cfg)

    # non-str date raises ValueError (not TypeError)
    bad_date_type = {**valid, "current_trade_date": 20260506}
    with pytest.raises(ValueError, match="ISO 日期字符串"):
        FuturesAccount.from_dict(bad_date_type)

    # unsettled today_qty > 0 with current_trade_date=None raises ValueError
    bad_unsettled = {**valid, "current_trade_date": None}
    with pytest.raises(ValueError, match="current_trade_date 不得为 None"):
        FuturesAccount.from_dict(bad_unsettled)

    # duplicate position key
    bad_dup = {**valid, "positions": [valid["positions"][0], valid["positions"][0]]}
    with pytest.raises(ValueError, match="重复持仓键"):
        FuturesAccount.from_dict(bad_dup)

    # negative fees
    bad_fee = {**valid, "fees_today": -1.0}
    with pytest.raises(ValueError, match="不得为负数"):
        FuturesAccount.from_dict(bad_fee)

    # today_qty == 0 with non-None today_open_avg
    bad_pos = {
        **valid,
        "positions": [
            {
                "symbol": "RB2610.SHFE",
                "side": "long",
                "today_qty": 0,
                "yd_qty": 1,
                "open_avg_price": 3500.0,
                "today_open_avg": 3500.0,
                "prev_settlement": 3500.0,
            }
        ],
    }
    with pytest.raises(ValueError, match="today_open_avg 必须为 None"):
        FuturesAccount.from_dict(bad_pos)


def test_p1_3_net_target_noop_missing_other_spec_returns_invalid_spec() -> None:
    rb = _rb_spec()
    cu = _cu_spec()
    d1 = date(2026, 5, 6)
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=200_000.0))
    assert acc.apply_order(
        symbol="CU2610.SHFE", action="open_long", qty=1, raw_price=70_000.0, spec=cu, trade_date=d1
    ).accepted

    # target_net_qty == 0 no-op on RB while held CU spec is missing -> INVALID_SPEC (not ValueError)
    r_zero = acc.apply_net_target(
        symbol="RB2610.SHFE", target_net_qty=0, raw_price=3500.0, spec=rb, trade_date=d1, specs={}
    )
    assert not r_zero.accepted
    assert r_zero.rejection is not None and r_zero.rejection.reason == "INVALID_SPEC"

    # Non-zero target no-op on CU while held RB spec is missing -> INVALID_SPEC
    assert acc.apply_order(
        symbol="RB2610.SHFE",
        action="open_long",
        qty=2,
        raw_price=3500.0,
        spec=rb,
        trade_date=d1,
        specs={"CU2610.SHFE": cu, "RB2610.SHFE": rb},
        mark_prices={"CU2610.SHFE": 70_000.0, "RB2610.SHFE": 3500.0},
    ).accepted
    r_nonzero = acc.apply_net_target(
        symbol="CU2610.SHFE", target_net_qty=1, raw_price=70_000.0, spec=cu, trade_date=d1, specs={}
    )
    assert not r_nonzero.accepted
    assert r_nonzero.rejection is not None and r_nonzero.rejection.reason == "INVALID_SPEC"


def test_p1_4_apply_fill_event_negative_and_mixed_fee_split() -> None:
    rb = _rb_spec()
    d1, d2 = date(2026, 5, 6), date(2026, 5, 7)
    acc = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))

    # Negative validation cases
    with pytest.raises(ValueError, match="不支持的重放动作"):
        acc.apply_fill_event(
            FillEvent(d1, "RB2610.SHFE", "bad_act", 1, 3500.0, 3.0), rb  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="正整数"):
        acc.apply_fill_event(FillEvent(d1, "RB2610.SHFE", "open_long", 0, 3500.0, 3.0), rb)
    with pytest.raises(ValueError, match="正有限数值"):
        acc.apply_fill_event(FillEvent(d1, "RB2610.SHFE", "open_long", 1, -1.0, 3.0), rb)
    with pytest.raises(ValueError, match="非负有限数值"):
        acc.apply_fill_event(FillEvent(d1, "RB2610.SHFE", "open_long", 1, 3500.0, -0.5), rb)
    with pytest.raises(ValueError, match="非负整数"):
        acc.apply_fill_event(
            FillEvent(d1, "RB2610.SHFE", "open_long", 1, 3500.0, 3.0, closed_yd_qty=True), rb  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="不得携带非零"):
        acc.apply_fill_event(
            FillEvent(d1, "RB2610.SHFE", "open_long", 1, 3500.0, 3.0, closed_today_qty=1), rb
        )
    with pytest.raises(ValueError, match="重放平仓失败"):
        acc.apply_fill_event(FillEvent(d1, "RB2610.SHFE", "close_long", 1, 3500.0, 3.0), rb)

    # Mixed yd + today close replay fee attribution & mismatch check
    acc.apply_fill_event(FillEvent(d1, "RB2610.SHFE", "open_long", 1, 3500.0, 3.0), rb)
    acc.settle_day(trade_date=d1, specs={"RB2610.SHFE": rb}, prices={"RB2610.SHFE": SettlementPriceInput(3520.0)})
    acc.apply_fill_event(FillEvent(d2, "RB2610.SHFE", "open_long", 1, 3540.0, 3.0), rb)

    with pytest.raises(ValueError, match="拆扣不一致"):
        acc.apply_fill_event(
            FillEvent(d2, "RB2610.SHFE", "close_long", 2, 3560.0, 9.0, closed_yd_qty=2, closed_today_qty=0),
            rb,
        )

    rec = acc.apply_fill_event(
        FillEvent(d2, "RB2610.SHFE", "close_long", 2, 3560.0, 9.0, closed_yd_qty=1, closed_today_qty=1),
        rb,
    )
    # close_fee=3, close_today_fee=6 -> 3/9 and 6/9 proportional split
    assert rec.close_yd_fee_cost == pytest.approx(3.0)
    assert rec.close_today_fee_cost == pytest.approx(6.0)
    assert rec.raw_price == pytest.approx(3560.0)
    assert rec.slippage_ticks == 0


def test_p1_4_liquidation_transition_both_sides_and_net_reduce() -> None:
    rb = _rb_spec()
    d1, d2 = date(2026, 5, 6), date(2026, 5, 7)

    # max_side transition: long 3 / short 1 -> close large side 2 (merged qty=2) -> paired (long 1, short 1) NOT merged
    acc_tr = FuturesAccount(FuturesAccountConfig(initial_capital=11_000.0, lock_margin_mode="max_side"))
    assert acc_tr.apply_order(
        symbol="RB2610.SHFE", action="open_long", qty=3, raw_price=3500.0, spec=rb, trade_date=d1
    ).accepted
    assert acc_tr.apply_order(
        symbol="RB2610.SHFE", action="open_short", qty=1, raw_price=3500.0, spec=rb, trade_date=d1
    ).accepted
    # Drop to 3000 -> net loss -2*500*10=-10000 -> equity ~988 < 1*3000=3000 -> must close 2 long then paired (1 long, 1 short)
    plan_tr = acc_tr.plan_force_liquidation(
        specs={"RB2610.SHFE": rb}, mark_prices={"RB2610.SHFE": 3000.0}
    )
    assert [(i.side, i.qty) for i in plan_tr] == [("long", 2), ("long", 1), ("short", 1)]

    # both_sides liquidation branch
    acc_bs = FuturesAccount(FuturesAccountConfig(initial_capital=15_000.0, lock_margin_mode="both_sides"))
    assert acc_bs.apply_order(
        symbol="RB2610.SHFE", action="open_long", qty=2, raw_price=3500.0, spec=rb, trade_date=d1
    ).accepted
    assert acc_bs.apply_order(
        symbol="RB2610.SHFE", action="open_short", qty=2, raw_price=3500.0, spec=rb, trade_date=d1
    ).accepted
    # Mark rises to 3900 -> equity ~14988, both_sides margin = 4*3900 = 15600 -> risk > 1.0
    plan_bs = acc_bs.plan_force_liquidation(
        specs={"RB2610.SHFE": rb}, mark_prices={"RB2610.SHFE": 3900.0}
    )
    assert len(plan_bs) == 1
    assert plan_bs[0].side == "long"  # tie-break by ("RB2610.SHFE", "long") < ("RB2610.SHFE", "short")
    assert plan_bs[0].projected_risk_ratio < 1.0

    # apply_net_target same-side reduce & non-zero no-op (does not mutate current_trade_date)
    acc_net = FuturesAccount(FuturesAccountConfig(initial_capital=100_000.0))
    assert acc_net.apply_order(
        symbol="RB2610.SHFE", action="open_long", qty=3, raw_price=3500.0, spec=rb, trade_date=d1
    ).accepted
    acc_net.settle_day(
        trade_date=d1, specs={"RB2610.SHFE": rb}, prices={"RB2610.SHFE": SettlementPriceInput(3500.0)}
    )
    assert acc_net.current_trade_date is None

    r_noop = acc_net.apply_net_target(
        symbol="RB2610.SHFE", target_net_qty=3, raw_price=3510.0, spec=rb, trade_date=d2
    )
    assert r_noop.accepted and r_noop.fills == () and r_noop.snapshot is not None
    assert acc_net.current_trade_date is None  # no-op keeps current_trade_date untouched

    r_reduce = acc_net.apply_net_target(
        symbol="RB2610.SHFE", target_net_qty=1, raw_price=3520.0, spec=rb, trade_date=d2
    )
    assert r_reduce.accepted and len(r_reduce.fills) == 1
    assert r_reduce.fills[0].action == "close_long" and r_reduce.fills[0].qty == 2
    assert acc_net.positions[("RB2610.SHFE", "long")].total_qty == 1

    # apply_order negative boundaries: INVALID_QTY, INVALID_PRICE (slippage <= 0), margin_ratio > 1.0
    for bad_qty in (0, -2, True):
        r_q = acc_net.apply_order(
            symbol="RB2610.SHFE", action="open_long", qty=bad_qty, raw_price=3500.0, spec=rb, trade_date=d2  # type: ignore[arg-type]
        )
        assert not r_q.accepted and r_q.rejection is not None and r_q.rejection.reason == "INVALID_QTY"

    r_p = acc_net.apply_order(
        symbol="RB2610.SHFE", action="open_short", qty=1, raw_price=1.0, spec=rb, trade_date=d2, slippage_ticks=2
    )
    assert not r_p.accepted and r_p.rejection is not None and r_p.rejection.reason == "INVALID_PRICE"

    r_mr = acc_net.apply_order(
        symbol="RB2610.SHFE",
        action="open_long",
        qty=1,
        raw_price=3500.0,
        spec=_rb_spec(margin_ratio=1.2),
        trade_date=d2,
    )
    assert not r_mr.accepted and r_mr.rejection is not None and r_mr.rejection.reason == "INVALID_SPEC"
