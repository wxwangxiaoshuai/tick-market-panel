"""Pure in-memory China futures accounting kernel (F5).

Provides a side-effect-free, deterministic single source of truth shared by
futures backtesting (F6) and futures paper trading (F7):

- Bidirectional positions keyed by ``(symbol, side)`` with today / yesterday split
- Explicit 8-action order execution & signed net-target translation (close-first,
  yesterday-first, lock-position convergence, split-leg independent validation)
- Directional tick slippage aligned via ``Decimal`` & unit-isolated fee fallback
- Wenhua / CTP margin modes (``max_side`` default, ``both_sides`` optional) and
  post-trade available-cash simulation check
- Dual P&L accounting (intraday MTM P&L + cumulative open-price P&L) obeying
  strict equity conservation invariants
- Trade-date state-machine guard & two-phase atomic daily MTM settlement
- Risk assessment & read-only deterministic force-liquidation planning
- Lossless JSON snapshot serialization & deterministic event replay

Zero disk I/O, zero network I/O, zero implicit wall-clock calls (``datetime.now``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal, TypeVar

from app.futures.specs import FuturesInstrument
from app.futures.symbols import normalize_futures_symbol

PositionSide = Literal["long", "short"]
OrderAction = Literal[
    "open_long",
    "open_short",
    "close_long",
    "close_short",
    "close_today_long",
    "close_yesterday_long",
    "close_today_short",
    "close_yesterday_short",
]
LockMarginMode = Literal["max_side", "both_sides"]
MarkBasis = Literal["settlement", "close_fallback"]
RejectReason = Literal[
    "INVALID_SPEC",
    "INVALID_QTY",
    "INVALID_PRICE",
    "INSUFFICIENT_MARGIN",
    "INSUFFICIENT_POSITION",
    "STALE_TRADE_DATE",
    "UNSETTLED_PRIOR_DAY",
]
PositionKey = tuple[str, PositionSide]

_T = TypeVar("_T")
_EPS = 1e-9
_SCHEMA_VERSION = 1

_BUY_ACTIONS: frozenset[str] = frozenset(
    {"open_long", "close_short", "close_today_short", "close_yesterday_short"}
)
_SELL_ACTIONS: frozenset[str] = frozenset(
    {"open_short", "close_long", "close_today_long", "close_yesterday_long"}
)
_OPEN_ACTIONS: frozenset[str] = frozenset({"open_long", "open_short"})
_CLOSE_ACTIONS: frozenset[str] = frozenset(
    {
        "close_long",
        "close_short",
        "close_today_long",
        "close_yesterday_long",
        "close_today_short",
        "close_yesterday_short",
    }
)
_ALL_ACTIONS: frozenset[str] = _OPEN_ACTIONS | _CLOSE_ACTIONS
_ACTION_SIDE: dict[str, PositionSide] = {
    "open_long": "long",
    "close_long": "long",
    "close_today_long": "long",
    "close_yesterday_long": "long",
    "open_short": "short",
    "close_short": "short",
    "close_today_short": "short",
    "close_yesterday_short": "short",
}


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strict_date(value: Any) -> bool:
    """Reject ``datetime`` subclass instances (``issubclass(datetime, date)``)."""
    return isinstance(value, date) and not isinstance(value, datetime)


def _is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _upper_keys(mapping: Mapping[str, _T] | None) -> dict[str, _T]:
    if not mapping:
        return {}
    result: dict[str, _T] = {}
    for k, v in mapping.items():
        if isinstance(k, str):
            norm_k = k.strip().upper()
            if norm_k:
                result[norm_k] = v
    return result


def _direction(side: PositionSide) -> int:
    return 1 if side == "long" else -1


def _validate_core_spec(spec: FuturesInstrument | None) -> str | None:
    if spec is None:
        return "合约规格缺失"
    if not _is_finite_number(spec.multiplier) or float(spec.multiplier) <= 0:
        return f"合约 {spec.symbol} 缺失有效合约乘数 multiplier"
    if (
        not _is_finite_number(spec.margin_ratio)
        or float(spec.margin_ratio) <= 0
        or float(spec.margin_ratio) > 1.0
    ):
        return f"合约 {spec.symbol} 保证金率 margin_ratio 非法（须在 (0, 1] 区间）"
    if spec.fee_type not in ("per_lot", "by_amount"):
        return f"合约 {spec.symbol} 不支持的手续费类型 fee_type={spec.fee_type!r}"
    return None


def _align_fill_price(
    raw_price: float,
    *,
    action: OrderAction,
    slippage_ticks: int,
    price_tick: float | None,
) -> float | None:
    """Apply directional tick slippage and align to price_tick; returns None if invalid."""
    if not _is_finite_number(raw_price) or float(raw_price) <= 0:
        return None
    if price_tick is None:
        return float(raw_price)
    sign = 1 if action in _BUY_ACTIONS else -1
    raw_d = Decimal(str(float(raw_price)))
    tick_d = Decimal(str(float(price_tick)))
    shifted = raw_d + (Decimal(sign * slippage_ticks) * tick_d)
    ticks = (shifted / tick_d).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    aligned = float(ticks * tick_d)
    if not math.isfinite(aligned) or aligned <= 0:
        return None
    return aligned


def _calc_commission(
    *,
    spec: FuturesInstrument,
    fill_price: float,
    open_qty: int,
    closed_yd_qty: int,
    closed_today_qty: int,
    fee_multiplier: float,
    default_per_lot_fee: float,
    default_by_amount_fee: float,
) -> tuple[float, float, float, float, bool] | None:
    """BR-04 & BR-07: unit-isolated fee fallback chain (per_lot vs by_amount)."""
    default_rate = (
        default_per_lot_fee if spec.fee_type == "per_lot" else default_by_amount_fee
    )
    fallback = False

    def _rate(leg: Literal["open", "close_yd", "close_today"]) -> float | None:
        nonlocal fallback
        if leg == "open":
            if spec.open_fee is not None:
                return spec.open_fee
            fallback = True
            return default_rate
        if leg == "close_yd":
            if spec.close_fee is not None:
                return spec.close_fee
            fallback = True
            return default_rate
        if spec.close_today_fee is not None:
            return spec.close_today_fee
        fallback = True
        if spec.close_fee is not None:
            return spec.close_fee
        return default_rate

    def _leg_cost(qty: int, rate: float) -> float:
        if qty == 0:
            return 0.0
        if spec.fee_type == "per_lot":
            return qty * rate * fee_multiplier
        return qty * fill_price * float(spec.multiplier) * rate * fee_multiplier

    open_cost = 0.0
    yd_cost = 0.0
    today_cost = 0.0
    for leg_name, leg_qty in (
        ("open", open_qty),
        ("close_yd", closed_yd_qty),
        ("close_today", closed_today_qty),
    ):
        if leg_qty <= 0:
            continue
        r = _rate(leg_name)
        if not _is_finite_number(r) or float(r) < 0:
            return None
        cost = _leg_cost(leg_qty, float(r))
        if leg_name == "open":
            open_cost = cost
        elif leg_name == "close_yd":
            yd_cost = cost
        else:
            today_cost = cost
    return (open_cost + yd_cost + today_cost, open_cost, yd_cost, today_cost, fallback)


def _position_mtm_unrealized(
    pos: FuturesPosition, mark_price: float, multiplier: float
) -> float:
    d = _direction(pos.side)
    pnl = 0.0
    if pos.yd_qty > 0:
        assert pos.prev_settlement is not None
        pnl += pos.yd_qty * (mark_price - pos.prev_settlement) * multiplier * d
    if pos.today_qty > 0:
        assert pos.today_open_avg is not None
        pnl += pos.today_qty * (mark_price - pos.today_open_avg) * multiplier * d
    return pnl


def _position_open_unrealized(
    pos: FuturesPosition, mark_price: float, multiplier: float
) -> float:
    d = _direction(pos.side)
    return pos.total_qty * (mark_price - pos.open_avg_price) * multiplier * d


@dataclass(frozen=True)
class FuturesAccountConfig:
    """Configuration and risk/fee parameters for a futures account."""

    initial_capital: float
    lock_margin_mode: LockMarginMode = "max_side"
    warning_ratio: float = 0.80
    force_close_ratio: float = 1.00
    fee_multiplier: float = 1.0
    default_per_lot_fee: float = 0.0
    default_by_amount_fee: float = 0.0

    def __post_init__(self) -> None:
        if not _is_finite_number(self.initial_capital) or float(self.initial_capital) <= 0:
            raise ValueError("initial_capital 必须为大于 0 的有限数值")
        if self.lock_margin_mode not in ("max_side", "both_sides"):
            raise ValueError(f"不支持的 lock_margin_mode: {self.lock_margin_mode!r}")
        if not _is_finite_number(self.warning_ratio) or float(self.warning_ratio) <= 0:
            raise ValueError("warning_ratio 必须为大于 0 的有限数值")
        if (
            not _is_finite_number(self.force_close_ratio)
            or float(self.force_close_ratio) < float(self.warning_ratio)
        ):
            raise ValueError("force_close_ratio 必须大于等于 warning_ratio 且为有限数值")
        if not _is_finite_number(self.fee_multiplier) or float(self.fee_multiplier) < 0:
            raise ValueError("fee_multiplier 必须为非负有限数值")
        if (
            not _is_finite_number(self.default_per_lot_fee)
            or float(self.default_per_lot_fee) < 0
        ):
            raise ValueError("default_per_lot_fee 必须为非负有限数值")
        if (
            not _is_finite_number(self.default_by_amount_fee)
            or float(self.default_by_amount_fee) < 0
        ):
            raise ValueError("default_by_amount_fee 必须为非负有限数值")


@dataclass
class FuturesPosition:
    """Mutable single-side futures position with today / yesterday split."""

    symbol: str
    side: PositionSide
    today_qty: int
    yd_qty: int
    open_avg_price: float
    today_open_avg: float | None = None
    prev_settlement: float | None = None

    @property
    def total_qty(self) -> int:
        return self.today_qty + self.yd_qty

    def clone(self) -> FuturesPosition:
        return FuturesPosition(
            symbol=self.symbol,
            side=self.side,
            today_qty=self.today_qty,
            yd_qty=self.yd_qty,
            open_avg_price=self.open_avg_price,
            today_open_avg=self.today_open_avg,
            prev_settlement=self.prev_settlement,
        )


@dataclass(frozen=True)
class OrderRejection:
    """Structured rejection payload returned on fail-closed order refusal."""

    symbol: str
    action: str
    requested_qty: int
    reason: RejectReason
    message: str


@dataclass(frozen=True)
class FillRecord:
    """Executed single-leg fill detail."""

    trade_date: date
    symbol: str
    action: OrderAction
    side: PositionSide
    qty: int
    raw_price: float
    fill_price: float
    slippage_ticks: int
    closed_yd_qty: int
    closed_today_qty: int
    commission: float
    open_fee_cost: float
    close_yd_fee_cost: float
    close_today_fee_cost: float
    fee_fallback: bool
    realized_mtm_pnl: float
    realized_open_pnl: float


@dataclass(frozen=True)
class PositionSnapshot:
    """Immutable valuation view for a single ``(symbol, side)`` position."""

    symbol: str
    side: PositionSide
    today_qty: int
    yd_qty: int
    total_qty: int
    open_avg_price: float
    today_open_avg: float | None
    prev_settlement: float | None
    mark_price: float
    used_margin_single_side: float
    mtm_unrealized_pnl: float
    open_unrealized_pnl: float


@dataclass(frozen=True)
class RiskAssessment:
    """Account risk evaluation result."""

    risk_ratio: float
    is_warning: bool
    is_force_close: bool
    is_bankrupt: bool
    margin_deficit: float
    used_margin: float
    dynamic_equity: float
    available_cash: float


@dataclass(frozen=True)
class AccountSnapshot:
    """Wenhua / CTP standard account valuation snapshot."""

    settled_balance: float
    dynamic_equity: float
    used_margin: float
    available_cash: float
    realized_mtm_pnl_today: float
    mtm_unrealized_pnl_today: float
    total_mtm_pnl_today: float
    open_unrealized_pnl: float
    cumulative_realized_open_pnl: float
    fees_today: float
    cumulative_fees: float
    risk: RiskAssessment
    contract_margins: dict[str, float]
    positions: tuple[PositionSnapshot, ...]
    stale_mark_symbols: tuple[str, ...] = ()


@dataclass(frozen=True)
class OrderExecutionResult:
    """Unified return object for ``apply_order`` and ``apply_net_target``."""

    accepted: bool
    fills: tuple[FillRecord, ...]
    rejection: OrderRejection | None
    snapshot: AccountSnapshot | None
    stale_mark_symbols: tuple[str, ...] = ()


@dataclass(frozen=True)
class ForceCloseInstruction:
    """Read-only deterministic liquidation suggestion leg."""

    symbol: str
    side: PositionSide
    action: OrderAction
    qty: int
    closed_yd_qty: int
    closed_today_qty: int
    estimated_price: float
    estimated_commission: float
    projected_risk_ratio: float


@dataclass(frozen=True)
class SettlementPriceInput:
    """End-of-day price input for a single held contract."""

    settlement_price: float | None = None
    close: float | None = None


@dataclass(frozen=True)
class DailySettlementResult:
    """End-of-day MTM settlement report."""

    trade_date: date
    mark_basis: dict[str, MarkBasis]
    effective_prices: dict[str, float]
    prev_settled_balance: float
    settled_balance: float
    realized_mtm_pnl_today: float
    mtm_unrealized_pnl_today: float
    total_mtm_pnl_today: float
    open_unrealized_pnl: float
    fees_today: float
    used_margin: float
    available_cash: float
    risk: RiskAssessment


@dataclass(frozen=True)
class FillEvent:
    """Historical fill event used for deterministic ledger replay."""

    trade_date: date
    symbol: str
    action: OrderAction
    qty: int
    fill_price: float
    commission: float
    closed_yd_qty: int = 0
    closed_today_qty: int = 0
    fee_fallback: bool = False

    @classmethod
    def from_fill_record(cls, fill: FillRecord) -> FillEvent:
        return cls(
            trade_date=fill.trade_date,
            symbol=fill.symbol,
            action=fill.action,
            qty=fill.qty,
            fill_price=fill.fill_price,
            commission=fill.commission,
            closed_yd_qty=fill.closed_yd_qty,
            closed_today_qty=fill.closed_today_qty,
            fee_fallback=fill.fee_fallback,
        )


@dataclass(frozen=True)
class SettlementEvent:
    """Historical end-of-day settlement event used for replay."""

    trade_date: date
    prices: Mapping[str, SettlementPriceInput]


class FuturesAccount:
    """Pure in-memory China futures account state machine."""

    def __init__(self, config: FuturesAccountConfig) -> None:
        self.config: FuturesAccountConfig = config
        self.settled_balance: float = float(config.initial_capital)
        self.realized_mtm_pnl_today: float = 0.0
        self.fees_today: float = 0.0
        self.cumulative_realized_open_pnl: float = 0.0
        self.cumulative_fees: float = 0.0
        self.positions: dict[PositionKey, FuturesPosition] = {}
        self.current_trade_date: date | None = None
        self.last_settled_date: date | None = None

    def _clone(self) -> FuturesAccount:
        cloned = FuturesAccount(self.config)
        cloned.settled_balance = self.settled_balance
        cloned.realized_mtm_pnl_today = self.realized_mtm_pnl_today
        cloned.fees_today = self.fees_today
        cloned.cumulative_realized_open_pnl = self.cumulative_realized_open_pnl
        cloned.cumulative_fees = self.cumulative_fees
        cloned.positions = {k: v.clone() for k, v in self.positions.items()}
        cloned.current_trade_date = self.current_trade_date
        cloned.last_settled_date = self.last_settled_date
        return cloned

    def _check_order_trade_date(self, trade_date: date) -> tuple[RejectReason, str] | None:
        if not _is_strict_date(trade_date):
            return ("STALE_TRADE_DATE", f"交易日参数非法（须为 date 且非 datetime）: {trade_date!r}")
        if self.last_settled_date is not None and trade_date <= self.last_settled_date:
            return (
                "STALE_TRADE_DATE",
                f"交易日 {trade_date} 不晚于已结算日 {self.last_settled_date}",
            )
        if self.current_trade_date is not None:
            if trade_date < self.current_trade_date:
                return (
                    "STALE_TRADE_DATE",
                    f"交易日 {trade_date} 早于当前交易日 {self.current_trade_date}",
                )
            if trade_date > self.current_trade_date:
                has_unsettled = (
                    any(pos.today_qty > 0 for pos in self.positions.values())
                    or abs(self.realized_mtm_pnl_today) > _EPS
                    or abs(self.fees_today) > _EPS
                )
                if has_unsettled:
                    return (
                        "UNSETTLED_PRIOR_DAY",
                        f"上一交易日 {self.current_trade_date} 存在未结转今仓或当日盈亏/手续费，请先执行 settle_day",
                    )
        return None

    def _resolve_stale_mark_price(self, symbol: str) -> float:
        """Deterministic fallback order: (sym, 'long') then (sym, 'short').

        Prefer non-None ``prev_settlement`` across sides; if no yesterday
        position exists on either side, prefer ``long.today_open_avg`` then
        ``short.today_open_avg``.
        """
        long_pos = self.positions.get((symbol, "long"))
        short_pos = self.positions.get((symbol, "short"))
        for pos in (long_pos, short_pos):
            if pos is not None and pos.prev_settlement is not None:
                return pos.prev_settlement
        for pos in (long_pos, short_pos):
            if pos is not None and pos.today_open_avg is not None:
                return pos.today_open_avg
        raise ValueError(f"合约 {symbol} 缺少可用盯市基准价")

    def _resolve_held_specs_and_marks(
        self,
        *,
        specs: Mapping[str, FuturesInstrument],
        mark_prices: Mapping[str, float],
        allow_stale_mark: bool,
        raise_on_invalid_spec: bool = True,
    ) -> tuple[dict[str, FuturesInstrument], dict[str, float], tuple[str, ...]] | str:
        """Validate all held symbols' specs & mark prices before mutation or valuation."""
        norm_specs = _upper_keys(specs)
        norm_marks = _upper_keys(mark_prices)
        held_symbols = sorted({k[0] for k in self.positions})
        resolved_specs: dict[str, FuturesInstrument] = {}
        resolved_marks: dict[str, float] = {}
        stale_symbols: list[str] = []

        for sym in held_symbols:
            spec = norm_specs.get(sym)
            spec_err = _validate_core_spec(spec)
            if spec_err is not None:
                if raise_on_invalid_spec:
                    raise ValueError(spec_err)
                return spec_err
            assert spec is not None
            resolved_specs[sym] = spec

            raw_mark = norm_marks.get(sym)
            if _is_finite_number(raw_mark) and float(raw_mark) > 0:
                resolved_marks[sym] = float(raw_mark)
            elif allow_stale_mark:
                resolved_marks[sym] = self._resolve_stale_mark_price(sym)
                stale_symbols.append(sym)
            else:
                raise ValueError(f"合约 {sym} 缺失有效盯市价")

        return (resolved_specs, resolved_marks, tuple(stale_symbols))

    def _compute_risk(
        self, *, dynamic_equity: float, used_margin: float
    ) -> RiskAssessment:
        available_cash = dynamic_equity - used_margin
        if dynamic_equity < -_EPS:
            risk_ratio = math.inf
            is_bankrupt = True
            is_force_close = True
            is_warning = True
        elif dynamic_equity <= _EPS:
            is_bankrupt = False
            if used_margin > _EPS:
                risk_ratio = math.inf
                is_force_close = True
                is_warning = True
            else:
                risk_ratio = 0.0
                is_force_close = False
                is_warning = False
        else:
            risk_ratio = used_margin / dynamic_equity if used_margin > 0 else 0.0
            is_bankrupt = False
            is_warning = risk_ratio >= self.config.warning_ratio - _EPS
            is_force_close = risk_ratio >= self.config.force_close_ratio - _EPS

        margin_deficit = max(
            0.0, used_margin / self.config.force_close_ratio - dynamic_equity
        )
        return RiskAssessment(
            risk_ratio=risk_ratio,
            is_warning=is_warning,
            is_force_close=is_force_close,
            is_bankrupt=is_bankrupt,
            margin_deficit=margin_deficit,
            used_margin=used_margin,
            dynamic_equity=dynamic_equity,
            available_cash=available_cash,
        )

    def _build_snapshot_from_resolved(
        self,
        *,
        resolved_specs: Mapping[str, FuturesInstrument],
        resolved_marks: Mapping[str, float],
        stale_mark_symbols: tuple[str, ...],
    ) -> AccountSnapshot:
        pos_snapshots: list[PositionSnapshot] = []
        side_margins: dict[str, dict[PositionSide, float]] = {}
        mtm_unrealized_total = 0.0
        open_unrealized_total = 0.0

        for key in sorted(self.positions):
            pos = self.positions[key]
            spec = resolved_specs[pos.symbol]
            mark = resolved_marks[pos.symbol]
            mult = float(spec.multiplier)
            margin_ratio = float(spec.margin_ratio)

            mtm_u = _position_mtm_unrealized(pos, mark, mult)
            open_u = _position_open_unrealized(pos, mark, mult)
            single_margin = pos.total_qty * mark * mult * margin_ratio

            mtm_unrealized_total += mtm_u
            open_unrealized_total += open_u
            side_margins.setdefault(pos.symbol, {})[pos.side] = single_margin

            pos_snapshots.append(
                PositionSnapshot(
                    symbol=pos.symbol,
                    side=pos.side,
                    today_qty=pos.today_qty,
                    yd_qty=pos.yd_qty,
                    total_qty=pos.total_qty,
                    open_avg_price=pos.open_avg_price,
                    today_open_avg=pos.today_open_avg,
                    prev_settlement=pos.prev_settlement,
                    mark_price=mark,
                    used_margin_single_side=single_margin,
                    mtm_unrealized_pnl=mtm_u,
                    open_unrealized_pnl=open_u,
                )
            )

        contract_margins: dict[str, float] = {}
        for sym in sorted(side_margins):
            long_m = side_margins[sym].get("long", 0.0)
            short_m = side_margins[sym].get("short", 0.0)
            if self.config.lock_margin_mode == "max_side":
                contract_margins[sym] = max(long_m, short_m)
            else:
                contract_margins[sym] = long_m + short_m

        used_margin = sum(contract_margins.values())
        total_mtm_today = self.realized_mtm_pnl_today + mtm_unrealized_total
        dynamic_equity = self.settled_balance + total_mtm_today - self.fees_today
        risk = self._compute_risk(
            dynamic_equity=dynamic_equity, used_margin=used_margin
        )
        return AccountSnapshot(
            settled_balance=self.settled_balance,
            dynamic_equity=dynamic_equity,
            used_margin=used_margin,
            available_cash=risk.available_cash,
            realized_mtm_pnl_today=self.realized_mtm_pnl_today,
            mtm_unrealized_pnl_today=mtm_unrealized_total,
            total_mtm_pnl_today=total_mtm_today,
            open_unrealized_pnl=open_unrealized_total,
            cumulative_realized_open_pnl=self.cumulative_realized_open_pnl,
            fees_today=self.fees_today,
            cumulative_fees=self.cumulative_fees,
            risk=risk,
            contract_margins=contract_margins,
            positions=tuple(pos_snapshots),
            stale_mark_symbols=stale_mark_symbols,
        )

    def snapshot(
        self,
        *,
        specs: Mapping[str, FuturesInstrument],
        mark_prices: Mapping[str, float],
        allow_stale_mark: bool = False,
    ) -> AccountSnapshot:
        """Return an immutable dual-P&L account snapshot (pure read)."""
        resolved = self._resolve_held_specs_and_marks(
            specs=specs,
            mark_prices=mark_prices,
            allow_stale_mark=allow_stale_mark,
            raise_on_invalid_spec=True,
        )
        assert not isinstance(resolved, str)
        resolved_specs, resolved_marks, stale_symbols = resolved
        return self._build_snapshot_from_resolved(
            resolved_specs=resolved_specs,
            resolved_marks=resolved_marks,
            stale_mark_symbols=stale_symbols,
        )

    def assess_risk(
        self,
        *,
        specs: Mapping[str, FuturesInstrument],
        mark_prices: Mapping[str, float],
        allow_stale_mark: bool = False,
    ) -> RiskAssessment:
        """Evaluate account risk ratio, warning, force-close and bankruptcy status."""
        return self.snapshot(
            specs=specs, mark_prices=mark_prices, allow_stale_mark=allow_stale_mark
        ).risk

    def _split_close_quantities(
        self, pos: FuturesPosition | None, action: OrderAction, qty: int
    ) -> tuple[int, int] | str:
        if pos is None or pos.total_qty <= 0:
            return "无对应方向可平持仓"
        if action in ("close_long", "close_short"):
            if pos.total_qty < qty:
                return f"可平总仓位不足：需要 {qty} 手，当前 {pos.total_qty} 手"
            closed_yd = min(pos.yd_qty, qty)
            closed_today = qty - closed_yd
            return (closed_yd, closed_today)
        if action in ("close_today_long", "close_today_short"):
            if pos.today_qty < qty:
                return f"可平今仓不足：需要 {qty} 手，当前今仓 {pos.today_qty} 手"
            return (0, qty)
        if pos.yd_qty < qty:
            return f"可平昨仓不足：需要 {qty} 手，当前昨仓 {pos.yd_qty} 手"
        return (qty, 0)

    def _book_open(
        self,
        *,
        symbol: str,
        side: PositionSide,
        qty: int,
        fill_price: float,
        commission: float,
        trade_date: date,
    ) -> None:
        key: PositionKey = (symbol, side)
        pos = self.positions.get(key)
        if pos is None:
            self.positions[key] = FuturesPosition(
                symbol=symbol,
                side=side,
                today_qty=qty,
                yd_qty=0,
                open_avg_price=fill_price,
                today_open_avg=fill_price,
                prev_settlement=None,
            )
        else:
            old_total = pos.total_qty
            old_today = pos.today_qty
            pos.open_avg_price = (
                old_total * pos.open_avg_price + qty * fill_price
            ) / (old_total + qty)
            today_cost = (
                old_today * pos.today_open_avg
                if old_today > 0 and pos.today_open_avg is not None
                else 0.0
            )
            pos.today_open_avg = (today_cost + qty * fill_price) / (old_today + qty)
            pos.today_qty += qty

        self.fees_today += commission
        self.cumulative_fees += commission
        self.current_trade_date = trade_date

    def _book_close(
        self,
        *,
        symbol: str,
        side: PositionSide,
        closed_yd: int,
        closed_today: int,
        fill_price: float,
        multiplier: float,
        commission: float,
        trade_date: date,
    ) -> tuple[float, float]:
        key: PositionKey = (symbol, side)
        pos = self.positions[key]
        qty = closed_yd + closed_today
        d = _direction(side)

        realized_mtm = 0.0
        if closed_yd > 0:
            assert pos.prev_settlement is not None
            realized_mtm += closed_yd * (fill_price - pos.prev_settlement) * multiplier * d
        if closed_today > 0:
            assert pos.today_open_avg is not None
            realized_mtm += closed_today * (fill_price - pos.today_open_avg) * multiplier * d

        realized_open = qty * (fill_price - pos.open_avg_price) * multiplier * d

        pos.yd_qty -= closed_yd
        pos.today_qty -= closed_today
        if pos.yd_qty == 0:
            pos.prev_settlement = None
        if pos.today_qty == 0:
            pos.today_open_avg = None
        if pos.total_qty == 0:
            del self.positions[key]

        self.realized_mtm_pnl_today += realized_mtm
        self.cumulative_realized_open_pnl += realized_open
        self.fees_today += commission
        self.cumulative_fees += commission
        self.current_trade_date = trade_date
        return (realized_mtm, realized_open)

    def _reject(
        self,
        *,
        symbol: str,
        action: str,
        qty: int,
        reason: RejectReason,
        message: str,
    ) -> OrderExecutionResult:
        return OrderExecutionResult(
            accepted=False,
            fills=(),
            rejection=OrderRejection(
                symbol=symbol,
                action=action,
                requested_qty=qty,
                reason=reason,
                message=message,
            ),
            snapshot=None,
            stale_mark_symbols=(),
        )

    def apply_order(
        self,
        *,
        symbol: str,
        action: OrderAction,
        qty: int,
        raw_price: float,
        spec: FuturesInstrument,
        trade_date: date,
        slippage_ticks: int = 0,
        specs: Mapping[str, FuturesInstrument] | None = None,
        mark_prices: Mapping[str, float] | None = None,
        allow_stale_mark: bool = False,
    ) -> OrderExecutionResult:
        """Execute an explicit 8-action order with fail-closed validation."""
        if action not in _ALL_ACTIONS:
            return self._reject(
                symbol=str(symbol),
                action=str(action),
                qty=qty if _is_strict_int(qty) else 0,
                reason="INVALID_SPEC",
                message=f"不支持的委托动作: {action!r}",
            )

        if not _is_strict_int(qty) or qty <= 0:
            return self._reject(
                symbol=str(symbol),
                action=action,
                qty=qty if _is_strict_int(qty) else 0,
                reason="INVALID_QTY",
                message="委托手数必须为正整数",
            )

        date_err = self._check_order_trade_date(trade_date)
        if date_err is not None:
            return self._reject(
                symbol=str(symbol),
                action=action,
                qty=qty,
                reason=date_err[0],
                message=date_err[1],
            )

        if not isinstance(symbol, str):
            return self._reject(
                symbol=str(symbol),
                action=action,
                qty=qty,
                reason="INVALID_SPEC",
                message=f"合约代码必须为字符串: {symbol!r}",
            )

        try:
            canonical_symbol = normalize_futures_symbol(
                symbol, ref_year=trade_date.year
            )
        except ValueError as exc:
            return self._reject(
                symbol=symbol,
                action=action,
                qty=qty,
                reason="INVALID_SPEC",
                message=f"合约代码非法: {exc}",
            )

        spec_err = _validate_core_spec(spec)
        if spec_err is not None:
            return self._reject(
                symbol=canonical_symbol,
                action=action,
                qty=qty,
                reason="INVALID_SPEC",
                message=spec_err,
            )

        if not _is_strict_int(slippage_ticks) or slippage_ticks < 0:
            return self._reject(
                symbol=canonical_symbol,
                action=action,
                qty=qty,
                reason="INVALID_SPEC",
                message="slippage_ticks 必须为非负整数",
            )

        if slippage_ticks > 0 and (
            not _is_finite_number(spec.price_tick) or float(spec.price_tick) <= 0
        ):
            return self._reject(
                symbol=canonical_symbol,
                action=action,
                qty=qty,
                reason="INVALID_SPEC",
                message=f"合约 {canonical_symbol} 缺失有效 price_tick，无法施加滑点",
            )

        fill_price = _align_fill_price(
            raw_price,
            action=action,
            slippage_ticks=slippage_ticks,
            price_tick=spec.price_tick if _is_finite_number(spec.price_tick) and float(spec.price_tick) > 0 else None,
        )
        if fill_price is None:
            return self._reject(
                symbol=canonical_symbol,
                action=action,
                qty=qty,
                reason="INVALID_PRICE",
                message="委托价格或滑点后成交价非法（必须为正有限数值）",
            )

        # Pre-validate ALL held positions' specs & mark_prices BEFORE any mutation
        eff_specs = _upper_keys(specs)
        eff_specs[canonical_symbol] = spec
        eff_marks = _upper_keys(mark_prices)
        if canonical_symbol not in eff_marks:
            eff_marks[canonical_symbol] = float(raw_price)

        pre_resolved = self._resolve_held_specs_and_marks(
            specs=eff_specs,
            mark_prices=eff_marks,
            allow_stale_mark=allow_stale_mark,
            raise_on_invalid_spec=False,
        )
        if isinstance(pre_resolved, str):
            return self._reject(
                symbol=canonical_symbol,
                action=action,
                qty=qty,
                reason="INVALID_SPEC",
                message=pre_resolved,
            )

        side = _ACTION_SIDE[action]
        is_open = action in _OPEN_ACTIONS

        if is_open:
            comm_res = _calc_commission(
                spec=spec,
                fill_price=fill_price,
                open_qty=qty,
                closed_yd_qty=0,
                closed_today_qty=0,
                fee_multiplier=self.config.fee_multiplier,
                default_per_lot_fee=self.config.default_per_lot_fee,
                default_by_amount_fee=self.config.default_by_amount_fee,
            )
            if comm_res is None:
                return self._reject(
                    symbol=canonical_symbol,
                    action=action,
                    qty=qty,
                    reason="INVALID_SPEC",
                    message=f"合约 {canonical_symbol} 开仓费率非法",
                )
            commission, open_cost, yd_cost, today_cost, fee_fallback = comm_res

            # Post-trade available-cash simulation check (BR-03)
            trial = self._clone()
            trial._book_open(
                symbol=canonical_symbol,
                side=side,
                qty=qty,
                fill_price=fill_price,
                commission=commission,
                trade_date=trade_date,
            )
            trial_snap = trial.snapshot(
                specs=eff_specs,
                mark_prices=eff_marks,
                allow_stale_mark=allow_stale_mark,
            )
            if trial_snap.available_cash < -_EPS:
                return self._reject(
                    symbol=canonical_symbol,
                    action=action,
                    qty=qty,
                    reason="INSUFFICIENT_MARGIN",
                    message=(
                        f"可用资金不足：成交后可用资金为 {trial_snap.available_cash:.2f}，"
                        f"低于 0（占用保证金 {trial_snap.used_margin:.2f}）"
                    ),
                )

            self._book_open(
                symbol=canonical_symbol,
                side=side,
                qty=qty,
                fill_price=fill_price,
                commission=commission,
                trade_date=trade_date,
            )
            fill = FillRecord(
                trade_date=trade_date,
                symbol=canonical_symbol,
                action=action,
                side=side,
                qty=qty,
                raw_price=float(raw_price),
                fill_price=fill_price,
                slippage_ticks=slippage_ticks,
                closed_yd_qty=0,
                closed_today_qty=0,
                commission=commission,
                open_fee_cost=open_cost,
                close_yd_fee_cost=yd_cost,
                close_today_fee_cost=today_cost,
                fee_fallback=fee_fallback,
                realized_mtm_pnl=0.0,
                realized_open_pnl=0.0,
            )
            post_snap = self.snapshot(
                specs=eff_specs,
                mark_prices=eff_marks,
                allow_stale_mark=allow_stale_mark,
            )
            return OrderExecutionResult(
                accepted=True,
                fills=(fill,),
                rejection=None,
                snapshot=post_snap,
                stale_mark_symbols=post_snap.stale_mark_symbols,
            )

        # Close path
        pos = self.positions.get((canonical_symbol, side))
        split = self._split_close_quantities(pos, action, qty)
        if isinstance(split, str):
            return self._reject(
                symbol=canonical_symbol,
                action=action,
                qty=qty,
                reason="INSUFFICIENT_POSITION",
                message=split,
            )
        closed_yd, closed_today = split

        comm_res = _calc_commission(
            spec=spec,
            fill_price=fill_price,
            open_qty=0,
            closed_yd_qty=closed_yd,
            closed_today_qty=closed_today,
            fee_multiplier=self.config.fee_multiplier,
            default_per_lot_fee=self.config.default_per_lot_fee,
            default_by_amount_fee=self.config.default_by_amount_fee,
        )
        if comm_res is None:
            return self._reject(
                symbol=canonical_symbol,
                action=action,
                qty=qty,
                reason="INVALID_SPEC",
                message=f"合约 {canonical_symbol} 平仓费率非法",
            )
        commission, open_cost, yd_cost, today_cost, fee_fallback = comm_res

        realized_mtm, realized_open = self._book_close(
            symbol=canonical_symbol,
            side=side,
            closed_yd=closed_yd,
            closed_today=closed_today,
            fill_price=fill_price,
            multiplier=float(spec.multiplier),
            commission=commission,
            trade_date=trade_date,
        )
        fill = FillRecord(
            trade_date=trade_date,
            symbol=canonical_symbol,
            action=action,
            side=side,
            qty=qty,
            raw_price=float(raw_price),
            fill_price=fill_price,
            slippage_ticks=slippage_ticks,
            closed_yd_qty=closed_yd,
            closed_today_qty=closed_today,
            commission=commission,
            open_fee_cost=open_cost,
            close_yd_fee_cost=yd_cost,
            close_today_fee_cost=today_cost,
            fee_fallback=fee_fallback,
            realized_mtm_pnl=realized_mtm,
            realized_open_pnl=realized_open,
        )
        post_snap = self.snapshot(
            specs=eff_specs,
            mark_prices=eff_marks,
            allow_stale_mark=allow_stale_mark,
        )
        return OrderExecutionResult(
            accepted=True,
            fills=(fill,),
            rejection=None,
            snapshot=post_snap,
            stale_mark_symbols=post_snap.stale_mark_symbols,
        )

    def apply_net_target(
        self,
        *,
        symbol: str,
        target_net_qty: int,
        raw_price: float,
        spec: FuturesInstrument,
        trade_date: date,
        slippage_ticks: int = 0,
        specs: Mapping[str, FuturesInstrument] | None = None,
        mark_prices: Mapping[str, float] | None = None,
        allow_stale_mark: bool = False,
    ) -> OrderExecutionResult:
        """Translate a signed net target position into close-first / open-second legs."""
        if not _is_strict_int(target_net_qty):
            return self._reject(
                symbol=str(symbol),
                action="net_target",
                qty=0,
                reason="INVALID_QTY",
                message="target_net_qty 必须为整数",
            )

        date_err = self._check_order_trade_date(trade_date)
        if date_err is not None:
            return self._reject(
                symbol=str(symbol),
                action="net_target",
                qty=abs(target_net_qty),
                reason=date_err[0],
                message=date_err[1],
            )

        if not isinstance(symbol, str):
            return self._reject(
                symbol=str(symbol),
                action="net_target",
                qty=abs(target_net_qty),
                reason="INVALID_SPEC",
                message=f"合约代码必须为字符串: {symbol!r}",
            )

        try:
            canonical_symbol = normalize_futures_symbol(
                symbol, ref_year=trade_date.year
            )
        except ValueError as exc:
            return self._reject(
                symbol=symbol,
                action="net_target",
                qty=abs(target_net_qty),
                reason="INVALID_SPEC",
                message=f"合约代码非法: {exc}",
            )

        spec_err = _validate_core_spec(spec)
        if spec_err is not None:
            return self._reject(
                symbol=canonical_symbol,
                action="net_target",
                qty=abs(target_net_qty),
                reason="INVALID_SPEC",
                message=spec_err,
            )

        if not _is_strict_int(slippage_ticks) or slippage_ticks < 0:
            return self._reject(
                symbol=canonical_symbol,
                action="net_target",
                qty=abs(target_net_qty),
                reason="INVALID_SPEC",
                message="slippage_ticks 必须为非负整数",
            )

        if slippage_ticks > 0 and (
            not _is_finite_number(spec.price_tick) or float(spec.price_tick) <= 0
        ):
            return self._reject(
                symbol=canonical_symbol,
                action="net_target",
                qty=abs(target_net_qty),
                reason="INVALID_SPEC",
                message=f"合约 {canonical_symbol} 缺失有效 price_tick，无法施加滑点",
            )

        if not _is_finite_number(raw_price) or float(raw_price) <= 0:
            return self._reject(
                symbol=canonical_symbol,
                action="net_target",
                qty=abs(target_net_qty),
                reason="INVALID_PRICE",
                message="委托基准价非法（必须为正有限数值）",
            )

        eff_specs = _upper_keys(specs)
        eff_specs[canonical_symbol] = spec
        eff_marks = _upper_keys(mark_prices)
        if canonical_symbol not in eff_marks:
            eff_marks[canonical_symbol] = float(raw_price)

        long_pos = self.positions.get((canonical_symbol, "long"))
        short_pos = self.positions.get((canonical_symbol, "short"))
        long_qty = long_pos.total_qty if long_pos is not None else 0
        short_qty = short_pos.total_qty if short_pos is not None else 0

        fills: list[FillRecord] = []
        last_snap: AccountSnapshot | None = None

        if target_net_qty == 0:
            if long_qty == 0 and short_qty == 0:
                noop_res = self._resolve_held_specs_and_marks(
                    specs=eff_specs,
                    mark_prices=eff_marks,
                    allow_stale_mark=allow_stale_mark,
                    raise_on_invalid_spec=False,
                )
                if isinstance(noop_res, str):
                    return self._reject(
                        symbol=canonical_symbol,
                        action="net_target",
                        qty=0,
                        reason="INVALID_SPEC",
                        message=noop_res,
                    )
                cur_snap = self._build_snapshot_from_resolved(
                    resolved_specs=noop_res[0],
                    resolved_marks=noop_res[1],
                    stale_mark_symbols=noop_res[2],
                )
                return OrderExecutionResult(
                    accepted=True,
                    fills=(),
                    rejection=None,
                    snapshot=cur_snap,
                    stale_mark_symbols=cur_snap.stale_mark_symbols,
                )
            # Fixed deterministic order for locked flat target: close long first, then short
            for close_action, close_qty in (
                ("close_long", long_qty),
                ("close_short", short_qty),
            ):
                if close_qty <= 0:
                    continue
                res = self.apply_order(
                    symbol=canonical_symbol,
                    action=close_action,  # type: ignore[arg-type]
                    qty=close_qty,
                    raw_price=raw_price,
                    spec=spec,
                    trade_date=trade_date,
                    slippage_ticks=slippage_ticks,
                    specs=eff_specs,
                    mark_prices=eff_marks,
                    allow_stale_mark=allow_stale_mark,
                )
                if not res.accepted:
                    return OrderExecutionResult(
                        accepted=False,
                        fills=tuple(fills),
                        rejection=res.rejection,
                        snapshot=last_snap,
                        stale_mark_symbols=last_snap.stale_mark_symbols if last_snap else (),
                    )
                fills.extend(res.fills)
                last_snap = res.snapshot
            assert last_snap is not None
            return OrderExecutionResult(
                accepted=True,
                fills=tuple(fills),
                rejection=None,
                snapshot=last_snap,
                stale_mark_symbols=last_snap.stale_mark_symbols,
            )

        if target_net_qty > 0:
            opp_action: OrderAction = "close_short"
            opp_qty = short_qty
            same_qty = long_qty
            open_action: OrderAction = "open_long"
            reduce_action: OrderAction = "close_long"
            desired_qty = target_net_qty
        else:
            opp_action = "close_long"
            opp_qty = long_qty
            same_qty = short_qty
            open_action = "open_short"
            reduce_action = "close_short"
            desired_qty = -target_net_qty

        # Leg 1: close opposite side completely (yesterday-first)
        if opp_qty > 0:
            leg1 = self.apply_order(
                symbol=canonical_symbol,
                action=opp_action,
                qty=opp_qty,
                raw_price=raw_price,
                spec=spec,
                trade_date=trade_date,
                slippage_ticks=slippage_ticks,
                specs=eff_specs,
                mark_prices=eff_marks,
                allow_stale_mark=allow_stale_mark,
            )
            if not leg1.accepted:
                return leg1
            fills.extend(leg1.fills)
            last_snap = leg1.snapshot

        # Leg 2: adjust target side (open or reduce)
        if same_qty < desired_qty:
            leg2 = self.apply_order(
                symbol=canonical_symbol,
                action=open_action,
                qty=desired_qty - same_qty,
                raw_price=raw_price,
                spec=spec,
                trade_date=trade_date,
                slippage_ticks=slippage_ticks,
                specs=eff_specs,
                mark_prices=eff_marks,
                allow_stale_mark=allow_stale_mark,
            )
            if not leg2.accepted:
                # Keep leg 1 fills intact without rollback (BR-03)
                return OrderExecutionResult(
                    accepted=False,
                    fills=tuple(fills),
                    rejection=leg2.rejection,
                    snapshot=last_snap,
                    stale_mark_symbols=last_snap.stale_mark_symbols if last_snap else (),
                )
            fills.extend(leg2.fills)
            last_snap = leg2.snapshot
        elif same_qty > desired_qty:
            leg2 = self.apply_order(
                symbol=canonical_symbol,
                action=reduce_action,
                qty=same_qty - desired_qty,
                raw_price=raw_price,
                spec=spec,
                trade_date=trade_date,
                slippage_ticks=slippage_ticks,
                specs=eff_specs,
                mark_prices=eff_marks,
                allow_stale_mark=allow_stale_mark,
            )
            if not leg2.accepted:
                return OrderExecutionResult(
                    accepted=False,
                    fills=tuple(fills),
                    rejection=leg2.rejection,
                    snapshot=last_snap,
                    stale_mark_symbols=last_snap.stale_mark_symbols if last_snap else (),
                )
            fills.extend(leg2.fills)
            last_snap = leg2.snapshot
        elif not fills:
            # Pure no-op: do NOT mutate current_trade_date; keep INVALID_SPEC rejection contract
            noop_res = self._resolve_held_specs_and_marks(
                specs=eff_specs,
                mark_prices=eff_marks,
                allow_stale_mark=allow_stale_mark,
                raise_on_invalid_spec=False,
            )
            if isinstance(noop_res, str):
                return self._reject(
                    symbol=canonical_symbol,
                    action="net_target",
                    qty=abs(target_net_qty),
                    reason="INVALID_SPEC",
                    message=noop_res,
                )
            cur_snap = self._build_snapshot_from_resolved(
                resolved_specs=noop_res[0],
                resolved_marks=noop_res[1],
                stale_mark_symbols=noop_res[2],
            )
            return OrderExecutionResult(
                accepted=True,
                fills=(),
                rejection=None,
                snapshot=cur_snap,
                stale_mark_symbols=cur_snap.stale_mark_symbols,
            )

        assert last_snap is not None
        return OrderExecutionResult(
            accepted=True,
            fills=tuple(fills),
            rejection=None,
            snapshot=last_snap,
            stale_mark_symbols=last_snap.stale_mark_symbols,
        )

    def plan_force_liquidation(
        self,
        *,
        specs: Mapping[str, FuturesInstrument],
        mark_prices: Mapping[str, float],
        target_ratio: float | None = None,
        slippage_ticks: int = 0,
        allow_stale_mark: bool = False,
    ) -> list[ForceCloseInstruction]:
        """Generate a deterministic read-only liquidation plan (never mutates self)."""
        effective_target = (
            self.config.force_close_ratio if target_ratio is None else target_ratio
        )
        if not _is_finite_number(effective_target) or float(effective_target) <= 0:
            raise ValueError("target_ratio 必须为大于 0 的有限数值")
        effective_target_f = float(effective_target)

        if not _is_strict_int(slippage_ticks) or slippage_ticks < 0:
            raise ValueError("slippage_ticks 必须为非负整数")

        norm_specs = _upper_keys(specs)
        if slippage_ticks > 0:
            for sym in sorted({k[0] for k in self.positions}):
                spec = norm_specs.get(sym)
                if (
                    spec is None
                    or not _is_finite_number(spec.price_tick)
                    or float(spec.price_tick) <= 0
                ):
                    raise ValueError(
                        f"合约 {sym} 缺失有效 price_tick，无法执行带滑点强平模拟"
                    )

        init_snap = self.snapshot(
            specs=norm_specs,
            mark_prices=mark_prices,
            allow_stale_mark=allow_stale_mark,
        )
        if not init_snap.risk.is_force_close or not self.positions:
            return []

        # Freeze effective marks before simulation loop to prevent fallback jumps
        resolved_marks: dict[str, float] = {
            p.symbol: p.mark_price for p in init_snap.positions
        }
        sim = self._clone()
        sim_date = self.current_trade_date or self.last_settled_date or date(2000, 1, 1)

        instructions: list[ForceCloseInstruction] = []
        last_mergeable = False

        while sim.positions:
            snap = sim.snapshot(
                specs=norm_specs,
                mark_prices=resolved_marks,
                allow_stale_mark=False,
            )
            if (
                not snap.risk.is_bankrupt
                and snap.risk.risk_ratio < effective_target_f - _EPS
            ):
                break

            if sim.config.lock_margin_mode == "max_side":
                sym = min(
                    snap.contract_margins.keys(),
                    key=lambda s: (-snap.contract_margins[s], s),
                )
                long_pos = sim.positions.get((sym, "long"))
                short_pos = sim.positions.get((sym, "short"))
                long_qty = long_pos.total_qty if long_pos is not None else 0
                short_qty = short_pos.total_qty if short_pos is not None else 0
                if long_qty > short_qty:
                    step_legs: list[tuple[str, PositionSide, OrderAction]] = [
                        (sym, "long", "close_long")
                    ]
                    mergeable = True
                elif short_qty > long_qty:
                    step_legs = [(sym, "short", "close_short")]
                    mergeable = True
                else:
                    # Locked equal lots: paired close (long 1 + short 1) to release margin
                    step_legs = [
                        (sym, "long", "close_long"),
                        (sym, "short", "close_short"),
                    ]
                    mergeable = False
            else:
                top_pos = min(
                    snap.positions,
                    key=lambda p: (-p.used_margin_single_side, p.symbol, p.side),
                )
                close_act: OrderAction = (
                    "close_long" if top_pos.side == "long" else "close_short"
                )
                step_legs = [(top_pos.symbol, top_pos.side, close_act)]
                mergeable = True

            for leg_sym, leg_side, leg_action in step_legs:
                spec = norm_specs[leg_sym]
                mark = resolved_marks[leg_sym]
                fill_price = _align_fill_price(
                    mark,
                    action=leg_action,
                    slippage_ticks=slippage_ticks,
                    price_tick=(
                        spec.price_tick
                        if _is_finite_number(spec.price_tick)
                        and float(spec.price_tick) > 0
                        else None
                    ),
                )
                if fill_price is None:
                    raise ValueError(
                        f"合约 {leg_sym} 强平模拟滑点后价格非法（<= 0）"
                    )

                pos = sim.positions[(leg_sym, leg_side)]
                closed_yd = 1 if pos.yd_qty > 0 else 0
                closed_today = 1 - closed_yd

                comm_res = _calc_commission(
                    spec=spec,
                    fill_price=fill_price,
                    open_qty=0,
                    closed_yd_qty=closed_yd,
                    closed_today_qty=closed_today,
                    fee_multiplier=sim.config.fee_multiplier,
                    default_per_lot_fee=sim.config.default_per_lot_fee,
                    default_by_amount_fee=sim.config.default_by_amount_fee,
                )
                if comm_res is None:
                    raise ValueError(f"合约 {leg_sym} 平仓费率非法")
                commission = comm_res[0]

                sim._book_close(
                    symbol=leg_sym,
                    side=leg_side,
                    closed_yd=closed_yd,
                    closed_today=closed_today,
                    fill_price=fill_price,
                    multiplier=float(spec.multiplier),
                    commission=commission,
                    trade_date=sim_date,
                )
                after_snap = sim.snapshot(
                    specs=norm_specs,
                    mark_prices=resolved_marks,
                    allow_stale_mark=False,
                )

                if (
                    mergeable
                    and last_mergeable
                    and instructions
                    and instructions[-1].symbol == leg_sym
                    and instructions[-1].side == leg_side
                    and instructions[-1].action == leg_action
                ):
                    prev = instructions[-1]
                    instructions[-1] = ForceCloseInstruction(
                        symbol=prev.symbol,
                        side=prev.side,
                        action=prev.action,
                        qty=prev.qty + 1,
                        closed_yd_qty=prev.closed_yd_qty + closed_yd,
                        closed_today_qty=prev.closed_today_qty + closed_today,
                        estimated_price=fill_price,
                        estimated_commission=prev.estimated_commission + commission,
                        projected_risk_ratio=after_snap.risk.risk_ratio,
                    )
                else:
                    instructions.append(
                        ForceCloseInstruction(
                            symbol=leg_sym,
                            side=leg_side,
                            action=leg_action,
                            qty=1,
                            closed_yd_qty=closed_yd,
                            closed_today_qty=closed_today,
                            estimated_price=fill_price,
                            estimated_commission=commission,
                            projected_risk_ratio=after_snap.risk.risk_ratio,
                        )
                    )
                last_mergeable = mergeable

        return instructions

    def settle_day(
        self,
        *,
        trade_date: date,
        specs: Mapping[str, FuturesInstrument] | None = None,
        prices: Mapping[str, SettlementPriceInput] | None = None,
    ) -> DailySettlementResult:
        """Two-phase atomic daily MTM settlement (supports flat-account settlement)."""
        if not _is_strict_date(trade_date):
            raise ValueError(f"交易日参数非法（须为 date 且非 datetime）: {trade_date!r}")
        if self.last_settled_date is not None and trade_date <= self.last_settled_date:
            raise ValueError(
                f"交易日 {trade_date} 不晚于上次已结算日 {self.last_settled_date}"
            )
        if self.current_trade_date is not None and trade_date != self.current_trade_date:
            raise ValueError(
                f"结算交易日 {trade_date} 与当前未结转交易日 {self.current_trade_date} 不一致"
            )

        norm_specs = _upper_keys(specs)
        norm_prices = _upper_keys(prices)
        effective_prices: dict[str, float] = {}
        mark_basis: dict[str, MarkBasis] = {}
        resolved_specs: dict[str, FuturesInstrument] = {}

        # Phase 1: Validate ALL held symbols before ANY mutation
        for sym in sorted({k[0] for k in self.positions}):
            spec = norm_specs.get(sym)
            spec_err = _validate_core_spec(spec)
            if spec_err is not None:
                raise ValueError(f"日终结算失败：{spec_err}")
            assert spec is not None
            resolved_specs[sym] = spec

            px_in = norm_prices.get(sym)
            if (
                px_in is not None
                and _is_finite_number(px_in.settlement_price)
                and float(px_in.settlement_price) > 0
            ):
                effective_prices[sym] = float(px_in.settlement_price)
                mark_basis[sym] = "settlement"
            elif (
                px_in is not None
                and _is_finite_number(px_in.close)
                and float(px_in.close) > 0
            ):
                effective_prices[sym] = float(px_in.close)
                mark_basis[sym] = "close_fallback"
            else:
                raise ValueError(
                    f"合约 {sym} 结算价与收盘价均缺失或无效，拒绝执行日终结算"
                )

        # Phase 2: Atomic in-memory commit (works for both held and flat accounts)
        mtm_unrealized_today = sum(
            _position_mtm_unrealized(
                pos, effective_prices[pos.symbol], float(resolved_specs[pos.symbol].multiplier)
            )
            for pos in self.positions.values()
        )
        prev_settled = self.settled_balance
        realized_today = self.realized_mtm_pnl_today
        fees_today = self.fees_today
        total_mtm_today = realized_today + mtm_unrealized_today

        self.settled_balance = prev_settled + total_mtm_today - fees_today
        for pos in self.positions.values():
            pos.yd_qty += pos.today_qty
            pos.today_qty = 0
            pos.prev_settlement = effective_prices[pos.symbol]
            pos.today_open_avg = None
            # pos.open_avg_price is preserved across days permanently

        self.realized_mtm_pnl_today = 0.0
        self.fees_today = 0.0
        self.last_settled_date = trade_date
        self.current_trade_date = None

        post_snap = self._build_snapshot_from_resolved(
            resolved_specs=resolved_specs,
            resolved_marks=effective_prices,
            stale_mark_symbols=(),
        )
        return DailySettlementResult(
            trade_date=trade_date,
            mark_basis=mark_basis,
            effective_prices=effective_prices,
            prev_settled_balance=prev_settled,
            settled_balance=self.settled_balance,
            realized_mtm_pnl_today=realized_today,
            mtm_unrealized_pnl_today=mtm_unrealized_today,
            total_mtm_pnl_today=total_mtm_today,
            open_unrealized_pnl=post_snap.open_unrealized_pnl,
            fees_today=fees_today,
            used_margin=post_snap.used_margin,
            available_cash=post_snap.available_cash,
            risk=post_snap.risk,
        )

    def apply_fill_event(
        self,
        event: FillEvent,
        spec: FuturesInstrument,
    ) -> FillRecord:
        """Apply a historical fill event deterministically (skips margin re-check)."""
        if event.action not in _ALL_ACTIONS:
            raise ValueError(f"不支持的重放动作: {event.action!r}")
        if not _is_strict_int(event.qty) or event.qty <= 0:
            raise ValueError("重放成交手数必须为正整数")
        if not _is_finite_number(event.fill_price) or float(event.fill_price) <= 0:
            raise ValueError("重放成交价必须为正有限数值")
        if not _is_finite_number(event.commission) or float(event.commission) < 0:
            raise ValueError("重放手续费必须为非负有限数值")

        if not _is_strict_int(event.closed_yd_qty) or event.closed_yd_qty < 0:
            raise ValueError("重放 closed_yd_qty 必须为非负整数")
        if not _is_strict_int(event.closed_today_qty) or event.closed_today_qty < 0:
            raise ValueError("重放 closed_today_qty 必须为非负整数")

        date_err = self._check_order_trade_date(event.trade_date)
        if date_err is not None:
            raise ValueError(f"重放交易日校验失败（{date_err[0]}）：{date_err[1]}")

        if not isinstance(event.symbol, str):
            raise ValueError(f"重放合约代码必须为字符串: {event.symbol!r}")
        canonical_symbol = normalize_futures_symbol(
            event.symbol, ref_year=event.trade_date.year
        )
        spec_err = _validate_core_spec(spec)
        if spec_err is not None:
            raise ValueError(f"重放规格校验失败：{spec_err}")

        side = _ACTION_SIDE[event.action]
        fill_price = float(event.fill_price)
        commission = float(event.commission)

        if event.action in _OPEN_ACTIONS:
            if event.closed_yd_qty != 0 or event.closed_today_qty != 0:
                raise ValueError("开仓重放事件不得携带非零平昨/平今手数")
            self._book_open(
                symbol=canonical_symbol,
                side=side,
                qty=event.qty,
                fill_price=fill_price,
                commission=commission,
                trade_date=event.trade_date,
            )
            return FillRecord(
                trade_date=event.trade_date,
                symbol=canonical_symbol,
                action=event.action,
                side=side,
                qty=event.qty,
                raw_price=fill_price,
                fill_price=fill_price,
                slippage_ticks=0,
                closed_yd_qty=0,
                closed_today_qty=0,
                commission=commission,
                open_fee_cost=commission,
                close_yd_fee_cost=0.0,
                close_today_fee_cost=0.0,
                fee_fallback=event.fee_fallback,
                realized_mtm_pnl=0.0,
                realized_open_pnl=0.0,
            )

        # Close replay
        pos = self.positions.get((canonical_symbol, side))
        split = self._split_close_quantities(pos, event.action, event.qty)
        if isinstance(split, str):
            raise ValueError(f"重放平仓失败：{split}")
        closed_yd, closed_today = split

        if (event.closed_yd_qty != 0 or event.closed_today_qty != 0) and (
            event.closed_yd_qty != closed_yd or event.closed_today_qty != closed_today
        ):
            raise ValueError(
                f"重放平仓今昨拆扣不一致：事件 ({event.closed_yd_qty}昨/{event.closed_today_qty}今) "
                f"!= 账户 ({closed_yd}昨/{closed_today}今)"
            )

        # Attribute commission to close_yd / close_today fee breakdown deterministically
        if closed_yd > 0 and closed_today == 0:
            yd_cost, today_cost = commission, 0.0
        elif closed_today > 0 and closed_yd == 0:
            yd_cost, today_cost = 0.0, commission
        else:
            est = _calc_commission(
                spec=spec,
                fill_price=fill_price,
                open_qty=0,
                closed_yd_qty=closed_yd,
                closed_today_qty=closed_today,
                fee_multiplier=self.config.fee_multiplier,
                default_per_lot_fee=self.config.default_per_lot_fee,
                default_by_amount_fee=self.config.default_by_amount_fee,
            )
            if est is not None and est[0] > _EPS:
                yd_cost = commission * (est[2] / est[0])
                today_cost = commission - yd_cost
            else:
                yd_cost, today_cost = 0.0, 0.0

        realized_mtm, realized_open = self._book_close(
            symbol=canonical_symbol,
            side=side,
            closed_yd=closed_yd,
            closed_today=closed_today,
            fill_price=fill_price,
            multiplier=float(spec.multiplier),
            commission=commission,
            trade_date=event.trade_date,
        )
        return FillRecord(
            trade_date=event.trade_date,
            symbol=canonical_symbol,
            action=event.action,
            side=side,
            qty=event.qty,
            raw_price=fill_price,
            fill_price=fill_price,
            slippage_ticks=0,
            closed_yd_qty=closed_yd,
            closed_today_qty=closed_today,
            commission=commission,
            open_fee_cost=0.0,
            close_yd_fee_cost=yd_cost,
            close_today_fee_cost=today_cost,
            fee_fallback=event.fee_fallback,
            realized_mtm_pnl=realized_mtm,
            realized_open_pnl=realized_open,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize account state into a pure JSON-compatible dict."""
        return {
            "schema_version": _SCHEMA_VERSION,
            "config": {
                "initial_capital": self.config.initial_capital,
                "lock_margin_mode": self.config.lock_margin_mode,
                "warning_ratio": self.config.warning_ratio,
                "force_close_ratio": self.config.force_close_ratio,
                "fee_multiplier": self.config.fee_multiplier,
                "default_per_lot_fee": self.config.default_per_lot_fee,
                "default_by_amount_fee": self.config.default_by_amount_fee,
            },
            "settled_balance": self.settled_balance,
            "realized_mtm_pnl_today": self.realized_mtm_pnl_today,
            "fees_today": self.fees_today,
            "cumulative_realized_open_pnl": self.cumulative_realized_open_pnl,
            "cumulative_fees": self.cumulative_fees,
            "current_trade_date": (
                self.current_trade_date.isoformat()
                if self.current_trade_date is not None
                else None
            ),
            "last_settled_date": (
                self.last_settled_date.isoformat()
                if self.last_settled_date is not None
                else None
            ),
            "positions": [
                {
                    "symbol": pos.symbol,
                    "side": pos.side,
                    "today_qty": pos.today_qty,
                    "yd_qty": pos.yd_qty,
                    "open_avg_price": pos.open_avg_price,
                    "today_open_avg": pos.today_open_avg,
                    "prev_settlement": pos.prev_settlement,
                }
                for _, pos in sorted(self.positions.items())
            ],
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> FuturesAccount:
        """Restore account state from ``to_dict()`` with strict invariant checks."""
        if not isinstance(payload, Mapping):
            raise ValueError("反序列化载荷必须为字典映射")
        ver = payload.get("schema_version")
        if not _is_strict_int(ver) or ver != _SCHEMA_VERSION:
            raise ValueError(f"不支持的 schema_version: {ver!r}")

        raw_cfg = payload.get("config")
        if not isinstance(raw_cfg, Mapping):
            raise ValueError("缺少合法的 config 配置对象")
        config = FuturesAccountConfig(
            initial_capital=raw_cfg.get("initial_capital"),  # type: ignore[arg-type]
            lock_margin_mode=raw_cfg.get("lock_margin_mode", "max_side"),
            warning_ratio=raw_cfg.get("warning_ratio", 0.80),
            force_close_ratio=raw_cfg.get("force_close_ratio", 1.00),
            fee_multiplier=raw_cfg.get("fee_multiplier", 1.0),
            default_per_lot_fee=raw_cfg.get("default_per_lot_fee", 0.0),
            default_by_amount_fee=raw_cfg.get("default_by_amount_fee", 0.0),
        )

        account = cls(config)
        for field_name in (
            "settled_balance",
            "realized_mtm_pnl_today",
            "fees_today",
            "cumulative_realized_open_pnl",
            "cumulative_fees",
        ):
            val = payload.get(field_name)
            if not _is_finite_number(val):
                raise ValueError(f"字段 {field_name} 必须为有限数值")
            setattr(account, field_name, float(val))

        if account.fees_today < 0 or account.cumulative_fees < 0:
            raise ValueError("手续费字段不得为负数")

        raw_cur = payload.get("current_trade_date")
        raw_last = payload.get("last_settled_date")
        if raw_cur is not None and not isinstance(raw_cur, str):
            raise ValueError(f"current_trade_date 必须为 ISO 日期字符串或 None: {raw_cur!r}")
        if raw_last is not None and not isinstance(raw_last, str):
            raise ValueError(f"last_settled_date 必须为 ISO 日期字符串或 None: {raw_last!r}")
        account.current_trade_date = (
            date.fromisoformat(raw_cur) if raw_cur is not None else None
        )
        account.last_settled_date = (
            date.fromisoformat(raw_last) if raw_last is not None else None
        )
        if (
            account.current_trade_date is not None
            and account.last_settled_date is not None
            and account.current_trade_date <= account.last_settled_date
        ):
            raise ValueError(
                f"日期顺序非法：current_trade_date ({account.current_trade_date}) "
                f"必须晚于 last_settled_date ({account.last_settled_date})"
            )

        raw_positions = payload.get("positions", [])
        if not isinstance(raw_positions, list):
            raise ValueError("positions 必须为列表")

        for item in raw_positions:
            if not isinstance(item, Mapping):
                raise ValueError("持仓项必须为字典")
            sym = item.get("symbol")
            side = item.get("side")
            if not isinstance(sym, str) or not sym.strip():
                raise ValueError("持仓合约代码非法")
            sym = sym.strip().upper()
            if side not in ("long", "short"):
                raise ValueError(f"持仓方向非法: {side!r}")
            key: PositionKey = (sym, side)
            if key in account.positions:
                raise ValueError(f"存在重复持仓键: {key!r}")

            today_qty = item.get("today_qty")
            yd_qty = item.get("yd_qty")
            if (
                not _is_strict_int(today_qty)
                or not _is_strict_int(yd_qty)
                or today_qty < 0
                or yd_qty < 0
                or (today_qty + yd_qty) <= 0
            ):
                raise ValueError(f"持仓 {key} 手数非法")

            open_avg = item.get("open_avg_price")
            today_avg = item.get("today_open_avg")
            prev_settle = item.get("prev_settlement")

            if not _is_finite_number(open_avg) or float(open_avg) <= 0:
                raise ValueError(f"持仓 {key} open_avg_price 非法")
            if today_qty > 0:
                if not _is_finite_number(today_avg) or float(today_avg) <= 0:
                    raise ValueError(f"持仓 {key} 有今仓时 today_open_avg 必须为正有限数值")
            elif today_avg is not None:
                raise ValueError(f"持仓 {key} 无今仓时 today_open_avg 必须为 None")
            if yd_qty > 0:
                if not _is_finite_number(prev_settle) or float(prev_settle) <= 0:
                    raise ValueError(f"持仓 {key} 有昨仓时 prev_settlement 必须为正有限数值")
            elif prev_settle is not None:
                raise ValueError(f"持仓 {key} 无昨仓时 prev_settlement 必须为 None")

            account.positions[key] = FuturesPosition(
                symbol=sym,
                side=side,
                today_qty=today_qty,
                yd_qty=yd_qty,
                open_avg_price=float(open_avg),
                today_open_avg=float(today_avg) if today_avg is not None else None,
                prev_settlement=float(prev_settle) if prev_settle is not None else None,
            )

        if account.current_trade_date is None and (
            any(pos.today_qty > 0 for pos in account.positions.values())
            or abs(account.realized_mtm_pnl_today) > _EPS
            or abs(account.fees_today) > _EPS
        ):
            raise ValueError(
                "存在未结转今仓或当日盈亏/手续费时，current_trade_date 不得为 None"
            )

        return account


def replay_events(
    config: FuturesAccountConfig,
    events: Sequence[FillEvent | SettlementEvent],
    specs: Mapping[str, FuturesInstrument],
) -> FuturesAccount:
    """Deterministically reconstruct a ``FuturesAccount`` from an event sequence."""
    account = FuturesAccount(config)
    norm_specs = _upper_keys(specs)
    for event in events:
        if isinstance(event, FillEvent):
            if not _is_strict_date(event.trade_date):
                raise ValueError(
                    f"重放交易日参数非法（须为 date 且非 datetime）: {event.trade_date!r}"
                )
            if not isinstance(event.symbol, str):
                raise ValueError(f"重放合约代码必须为字符串: {event.symbol!r}")
            canonical_sym = normalize_futures_symbol(
                event.symbol, ref_year=event.trade_date.year
            )
            spec = norm_specs.get(canonical_sym)
            if spec is None:
                raise ValueError(f"重放缺失合约 {canonical_sym} 的规格")
            account.apply_fill_event(event, spec)
        elif isinstance(event, SettlementEvent):
            account.settle_day(
                trade_date=event.trade_date,
                specs=norm_specs,
                prices=event.prices,
            )
        else:
            raise ValueError(f"不支持的重放事件类型: {type(event).__name__}")
    return account


__all__ = [
    "AccountSnapshot",
    "DailySettlementResult",
    "FillEvent",
    "FillRecord",
    "ForceCloseInstruction",
    "FuturesAccount",
    "FuturesAccountConfig",
    "FuturesPosition",
    "LockMarginMode",
    "MarkBasis",
    "OrderAction",
    "OrderExecutionResult",
    "OrderRejection",
    "PositionKey",
    "PositionSide",
    "PositionSnapshot",
    "RejectReason",
    "RiskAssessment",
    "SettlementEvent",
    "SettlementPriceInput",
    "replay_events",
]
