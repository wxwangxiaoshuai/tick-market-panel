# 期货多空保证金回测引擎（F6）供评审的代码设计附录

> 关联主方案：[TECH_DESIGN.md](TECH_DESIGN.md) | 需求依据：[PRD.md](../spec/PRD.md) | 状态：已按评审修订（设计示意，尚未写入生产源码，未运行测试）

本文档提供 F6 核心模块的接口签名、数据结构、状态机与关键决策分支代码骨架，用于实现前的架构与正确性评审。外围样板（如日志格式、重复参数校验、UI 样式细节）已省略，关键不变量与边界分支均完整展开。

---

## 1. 期货撮合器与预检模块（`backend/app/backtest/futures_simulator.py` — 新增）

### 1.1 核心数据结构与结构化异常

```python
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Literal

import polars as pl

from app.futures.accounting import (
    FillRecord,
    FuturesAccount,
    FuturesAccountConfig,
    LockMarginMode,
    MarkBasis,
    OrderAction,
    PositionSide,
    SettlementPriceInput,
)
from app.futures.specs import FuturesInstrument, resolve_instrument_spec
from app.futures.strategy_contract import (
    FOUR_WAY_SIGNAL_COLS,
    apply_futures_rollover_batch,
    normalize_futures_signals,
)
from app.futures.symbols import parse_futures_symbol

FuturesExitReason = Literal[
    "signal",
    "reverse",
    "stop_loss",
    "take_profit",
    "max_hold_days",
    "rollover",
    "forced_liquidation",
    "contract_expiry",
    "end_of_backtest",
]


class FuturesMissingDataError(ValueError):
    """Fail-closed 预检异常：携带结构化缺失数据诊断报告供 API/前端渲染。"""

    def __init__(self, message: str, missing_data: dict[str, Any]) -> None:
        super().__init__(message)
        self.missing_data = missing_data


@dataclass(frozen=True)
class RolloverEvent:
    main_symbol: str
    trade_date: date
    from_symbol: str
    to_symbol: str


@dataclass(frozen=True)
class PreparedFuturesData:
    """一次预检生成的不可变共享数据，供单次回测、优化器与 WFO 全折复用。"""

    target_symbols: tuple[str, ...]                    # 规范化目标标的（888 主连或具体交割合约）
    main_symbols: frozenset[str]                       # 其中属于 888 主连的集合
    trading_dates: tuple[date, ...]                    # [start, end] 内升序交易日
    specs: dict[str, FuturesInstrument]                # 所有涉及合约（含底层交割合约）的有效规格
    active_contract: dict[tuple[str, date], str]       # (target_symbol, trade_date) -> 换月后（当日收盘）真实交割合约
    open_contract: dict[tuple[str, date], str]         # (target_symbol, trade_date) -> 当日开盘活跃合约（roll_close 时换月日仍为 from_symbol）
    rollover_events: dict[tuple[str, date], RolloverEvent]
    rollover_df: pl.DataFrame                          # 原始 futures_rollover 表（供各子窗按 trade_date <= sub_end 现场截断复权）
    raw_signal_panel: pl.DataFrame                     # 含 warmup 期的未复权原始信号层日K（零未来换月污染）
    raw_daily_bars: dict[tuple[str, date], dict[str, float | None]]  # 真实合约 raw OHLC + settlement + pre_settlement
    minute_enabled: bool
    minute_period: str                                 # "1m" 等
    cache_fingerprint: str                             # 含 asset_type/rollover_adjust/规格与换月表摘要


@dataclass
class _PositionMeta:
    """仅保存账务内核之外的策略层持仓元数据（不重复维护手数与盈亏）。"""

    signal_symbol: str               # 触发该仓位的策略标的（888 主连或具体合约）
    entry_date: date
    entry_price: float               # 开仓原始成交价（用于标的价格止损/止盈基准）
    peak_price: float                # 多头持仓期最高 raw_high / 空头持仓期最低 raw_low
    hold_days: int = 0
```

### 1.2 Fail-Closed 预检与换月排程（`preflight_futures_backtest`）

```python
def _merge_date_ranges(dates: list[date], trading_dates: Sequence[date]) -> list[str]:
    """基于 trading_dates 下标连续性合并缺失交易日区间，杜绝把非连续工作日误合并。"""
    if not dates:
        return []
    pos_map = {d: i for i, d in enumerate(trading_dates)}
    ordered = sorted(set(dates))
    ranges: list[str] = []
    seg_start = prev = ordered[0]
    for cur in ordered[1:]:
        prev_idx = pos_map.get(prev)
        cur_idx = pos_map.get(cur)
        if prev_idx is not None and cur_idx is not None and cur_idx == prev_idx + 1:
            prev = cur
            continue
        ranges.append(
            seg_start.isoformat() if seg_start == prev else f"{seg_start.isoformat()} ~ {prev.isoformat()}"
        )
        seg_start = prev = cur
    ranges.append(
        seg_start.isoformat() if seg_start == prev else f"{seg_start.isoformat()} ~ {prev.isoformat()}"
    )
    return ranges


def preflight_futures_backtest(
    repo,
    config,
    strategy,
    *,
    product_overrides: dict | None = None,
    contract_overrides: dict | None = None,
) -> PreparedFuturesData:
    """严格 fail-closed 预检（FR-02, FR-09, FR-10, BR-02, BR-08）。"""
    invalid_symbols: list[dict[str, Any]] = []
    missing_specs: list[dict[str, Any]] = []
    missing_rollover: list[dict[str, Any]] = []
    missing_daily_bars: list[dict[str, Any]] = []
    missing_minute_bars: list[dict[str, Any]] = []

    # 1) 规范化标的池并拦截 999 品种加权指数
    raw_symbols = config.symbols or _resolve_default_futures_pool(repo, strategy, config.overrides)
    target_symbols: list[str] = []
    main_symbols: set[str] = set()
    for sym in raw_symbols:
        parsed = parse_futures_symbol(sym)
        if parsed.contract_type == "index":
            invalid_symbols.append({
                "symbol": parsed.symbol,
                "reason": "999_index",
                "message": f"{parsed.symbol} 为品种加权指数，不可直接交易；请改用 888 主连或具体交割合约。",
            })
            continue
        target_symbols.append(parsed.symbol)
        if parsed.contract_type == "main":
            main_symbols.add(parsed.symbol)
    target_symbols = sorted(set(target_symbols))

    # 2) 加载维表、换月表与交易日历（基于目标标的实际日K交易日）
    inst_df = repo.get_futures_instruments()
    inst_map = _index_instruments(inst_df)
    rollover_df = repo.get_futures_rollover()
    trading_dates = _resolve_futures_trading_dates(repo, target_symbols, config.start, config.end)

    # 3) 构建 888 -> 真实交割合约排程（区分开盘/收盘活跃合约），收集全部底层真实交割合约与活跃日期段
    active_contract: dict[tuple[str, date], str] = {}
    open_contract: dict[tuple[str, date], str] = {}
    rollover_events: dict[tuple[str, date], RolloverEvent] = {}
    required_contract_dates: dict[str, set[date]] = {}

    for sym in target_symbols:
        if sym in main_symbols:
            sub_roll = rollover_df.filter(pl.col("main_symbol") == sym).sort("trade_date")
            if sub_roll.is_empty():
                missing_rollover.append({"main_symbol": sym, "reason": "no_rollover_records"})
                continue
            events = [
                RolloverEvent(sym, r["trade_date"], r["from_symbol"], r["to_symbol"])
                for r in sub_roll.iter_rows(named=True)
            ]
            for d in trading_dates:
                # 确定 d 日活跃主力合约：最近 <= d 的换月目标；早于首条换月则取首条 from_symbol
                active = events[0].from_symbol
                day_ev: RolloverEvent | None = None
                for ev in events:
                    if ev.trade_date < d:
                        active = ev.to_symbol
                    elif ev.trade_date == d:
                        active = ev.to_symbol
                        day_ev = ev
                        rollover_events[(sym, d)] = ev
                        # 换月日同时需要旧合约（平旧）与新合约（开新）的当日 raw 价
                        required_contract_dates.setdefault(ev.from_symbol, set()).add(d)
                    else:
                        break
                active_contract[(sym, d)] = active
                # roll_close 时，换月日开盘信号（open_t+1）仍在旧合约执行，收盘再统一移仓至 to_symbol
                open_contract[(sym, d)] = (
                    day_ev.from_symbol if (day_ev is not None and config.roll_timing == "roll_close") else active
                )
                required_contract_dates.setdefault(active, set()).add(d)
        else:
            for d in trading_dates:
                active_contract[(sym, d)] = sym
                open_contract[(sym, d)] = sym
                required_contract_dates.setdefault(sym, set()).add(d)

    # 4) 校验全部涉及真实交割合约的核心规格（零品种硬编码）
    specs: dict[str, FuturesInstrument] = {}
    for contract in sorted(required_contract_dates):
        spec = resolve_instrument_spec(
            contract,
            synced=inst_map.get(contract),
            product_overrides=product_overrides,
            contract_overrides=contract_overrides,
        )
        missing_f: list[str] = []
        if spec.multiplier is None or spec.multiplier <= 0:
            missing_f.append("multiplier")
        if spec.price_tick is None or spec.price_tick <= 0:
            missing_f.append("price_tick")
        if spec.margin_ratio is None or not (0 < spec.margin_ratio <= 1.0):
            missing_f.append("margin_ratio")
        if missing_f:
            missing_specs.append({"symbol": contract, "missing_fields": missing_f})
        else:
            specs[contract] = spec

    # 5) 校验全部底层真实交割合约活跃日期段的 raw 日K 100% 覆盖
    contracts_list = sorted(required_contract_dates)
    raw_daily_df = (
        repo.get_futures_daily(symbols=contracts_list, start_date=config.start, end_date=config.end)
        if contracts_list and trading_dates
        else pl.DataFrame()
    )
    raw_daily_bars = _index_raw_daily_bars(raw_daily_df)
    for contract, req_dates in sorted(required_contract_dates.items()):
        miss = sorted(d for d in req_dates if (contract, d) not in raw_daily_bars)
        if miss:
            missing_daily_bars.append({
                "symbol": contract,
                "missing_count": len(miss),
                "missing_dates": [d.isoformat() for d in miss],
                "date_ranges": _merge_date_ranges(miss, trading_dates),
            })

    # 6) 分钟模式（minute_filter 或 minute_fill）外层按 trading_date 单日一次轻扫校验 100% 覆盖
    minute_enabled = strategy.execution_backend == "minute_filter" or bool(config.minute_fill)
    minute_period = getattr(strategy, "minute_period", "1m") or "1m"
    if minute_enabled and trading_dates:
        # 构造 date -> 当日必需合约集合，避免 contract × trading_date 嵌套扫盘
        req_by_date: dict[date, set[str]] = {}
        for contract, req_dates in required_contract_dates.items():
            for td in req_dates:
                req_by_date.setdefault(td, set()).add(contract)
        miss_by_contract: dict[str, list[date]] = {}
        for td in sorted(req_by_date):
            present = _list_futures_minute_symbols_on_date(repo, td, period=minute_period)
            for contract in sorted(req_by_date[td] - present):
                miss_by_contract.setdefault(contract, []).append(td)
        for contract, miss_td in sorted(miss_by_contract.items()):
            missing_minute_bars.append({
                "symbol": contract,
                "missing_count": len(miss_td),
                "missing_trading_dates": [d.isoformat() for d in miss_td],
                "date_ranges": _merge_date_ranges(miss_td, trading_dates),
            })

    if any((invalid_symbols, missing_specs, missing_rollover, missing_daily_bars, missing_minute_bars)):
        report = {
            "invalid_symbols": invalid_symbols,
            "missing_specs": missing_specs,
            "missing_rollover": missing_rollover,
            "missing_daily_bars": missing_daily_bars,
            "missing_minute_bars": missing_minute_bars,
            "suggestions": ["前往离线导入", "检查数据源设置"],
        }
        raise FuturesMissingDataError("回测中止：缺少必要的期货历史数据", report)

    # 7) 加载未复权原始信号层日K（含 warmup）；复权严格在各运行窗口按 trade_date <= window_end 执行，防未来函数泄漏
    rollover_method = config.rollover_adjust or getattr(strategy, "rollover_adjust", "back_diff")
    raw_signal_panel = _load_raw_signal_panel(repo, target_symbols, config.start, config.end, strategy)
    fingerprint = _build_futures_cache_fingerprint(repo, config, rollover_method, target_symbols)
    return PreparedFuturesData(
        target_symbols=tuple(target_symbols),
        main_symbols=frozenset(main_symbols),
        trading_dates=tuple(trading_dates),
        specs=specs,
        active_contract=active_contract,
        open_contract=open_contract,
        rollover_events=rollover_events,
        rollover_df=rollover_df,
        raw_signal_panel=raw_signal_panel,
        raw_daily_bars=raw_daily_bars,
        minute_enabled=minute_enabled,
        minute_period=minute_period,
        cache_fingerprint=fingerprint,
    )


def generate_futures_signals(
    prepared: PreparedFuturesData,
    strategy,
    config,
    *,
    window_end: date,
) -> tuple[pl.DataFrame, dict[date, dict[str, dict[str, Any]]]]:
    """复用 F4 契约生成无未来函数的四向信号与评分（P0-2 & P1-2）。

    - 支持后端: polars_expr / python_history_legacy / composite / minute_filter（matrix_native 显式报错）；
    - 严格截断: raw_signal_panel(date <= window_end) + rollover_df(trade_date <= window_end)；
    - target_position 经 derive_four_way_from_target_position 转为四向事件信号，持仓脱节后不隐式补单。
    """
    if strategy.execution_backend == "matrix_native":
        raise ValueError("期货回测暂不支持 matrix_native 后端，请使用 polars_expr 或 python_history_legacy 期货策略")
    rollover_method = config.rollover_adjust or getattr(strategy, "rollover_adjust", "back_diff")
    # 1) 截断未来换月记录与未来行情，执行后复权
    panel_cut = prepared.raw_signal_panel.filter(pl.col("date") <= window_end)
    roll_cut = prepared.rollover_df.filter(pl.col("trade_date") <= window_end)
    adj_df, _, _ = apply_futures_rollover_batch(panel_cut, roll_cut, method=rollover_method)
    # 2) 复用 F4 衍生指标（基于 pre_settlement 的 change_pct / oi_change_pct）+ 指标计算 + basic_filter + scoring
    # 3) 执行 strategy.filter_fn / filter_history_fn -> normalize_futures_signals -> 索引为 signals_by_date[d][signal_symbol]
    ...
```

### 1.3 涨跌停校验、仓位手数计算与日线撮合主循环（`FuturesSimulator`）

```python
def _calc_limit_prices(bar: dict[str, float | None], spec: FuturesInstrument) -> tuple[float | None, float | None]:
    """基于 pre_settlement + limit_ratio 计算涨跌停价，按 price_tick 对齐（BR-04）。"""
    lu = bar.get("limit_up_price")
    ld = bar.get("limit_down_price")
    if lu is not None and ld is not None:
        return float(lu), float(ld)
    pre_settle = bar.get("pre_settlement")
    if not pre_settle or pre_settle <= 0 or not spec.limit_ratio or not spec.price_tick:
        return None, None
    tick = Decimal(str(spec.price_tick))
    ps = Decimal(str(pre_settle))
    ratio = Decimal(str(spec.limit_ratio))
    up_ticks = (ps * (Decimal("1") + ratio) / tick).to_integral_value(rounding=ROUND_FLOOR)
    down_ticks = (ps * (Decimal("1") - ratio) / tick).to_integral_value(rounding=ROUND_CEILING)
    return float(up_ticks * tick), float(down_ticks * tick)


def _is_limit_blocked(bar: dict[str, float | None], spec: FuturesInstrument, action: OrderAction, raw_price: float) -> bool:
    """买单触涨停/一字涨停拒单；卖单触跌停/一字跌停拒单（FR-05）。"""
    lu, ld = _calc_limit_prices(bar, spec)
    eps = 1e-9
    is_buy = action in ("open_long", "close_short", "close_today_short", "close_yesterday_short")
    o, h, l, c = bar["open"], bar["high"], bar["low"], bar["close"]
    if is_buy and lu is not None:
        one_line_up = o == h == l == c and c >= lu - eps
        return one_line_up or raw_price >= lu - eps
    if not is_buy and ld is not None:
        one_line_down = o == h == l == c and c <= ld + eps
        return one_line_down or raw_price <= ld + eps
    return False


def _calc_target_lots(
    *,
    config,
    spec: FuturesInstrument,
    raw_price: float,
    dynamic_equity: float,
    used_margin: float,
    available_cash: float,
) -> int:
    """三种仓位模式计算目标开仓手数，受全局最大保证金占用上限与可用资金双重约束（FR-06）。"""
    if dynamic_equity <= 0 or available_cash <= 0 or raw_price <= 0:
        return 0
    unit_notional = raw_price * float(spec.multiplier)
    unit_margin = unit_notional * float(spec.margin_ratio)
    if unit_margin <= 0:
        return 0

    if config.position_sizing_mode == "fixed_lots":
        desired = int(config.fixed_lots)
    elif config.position_sizing_mode == "margin_pct":
        desired = math.floor((dynamic_equity * float(config.margin_pct_per_trade)) / unit_margin)
    elif config.position_sizing_mode == "notional_pct":
        desired = math.floor((dynamic_equity * float(config.notional_pct_per_trade)) / unit_notional)
    else:
        raise ValueError(f"Unsupported position_sizing_mode: {config.position_sizing_mode!r}")

    max_margin_budget = max(0.0, dynamic_equity * float(config.max_margin_ratio) - used_margin)
    cap_by_margin = math.floor(min(max_margin_budget, available_cash) / unit_margin)
    return max(0, min(desired, cap_by_margin))


def _build_mark_prices(
    account: FuturesAccount,
    prepared: PreparedFuturesData,
    trade_date: date,
    price_field: Literal["open", "close"],
    *,
    override_prices: dict[str, float] | None = None,
) -> dict[str, float]:
    """为 F5 apply_order 构造覆盖全部当前持仓合约的同阶段 raw 盯市价（P0-1）。"""
    marks: dict[str, float] = {}
    for sym, _side in account.positions:
        if sym in marks:
            continue
        bar = prepared.raw_daily_bars.get((sym, trade_date))
        if bar is not None and bar.get(price_field) is not None and float(bar[price_field]) > 0:
            marks[sym] = float(bar[price_field])
    if override_prices:
        marks.update(override_prices)
    return marks


class FuturesSimulator:
    """独立期货多空保证金撮合器，全程复用 F5 FuturesAccount（BR-01, BR-05）。"""

    def run_daily(
        self,
        prepared: PreparedFuturesData,
        signals_by_date: dict[date, dict[str, dict[str, Any]]],
        config,
        *,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        trailing_activate: float | None = None,
        trailing_drawdown: float | None = None,
        max_hold_days: int | None = None,
        progress_cb=None,
        cancel_event=None,
    ) -> dict[str, Any]:
        account = FuturesAccount(
            FuturesAccountConfig(
                initial_capital=float(config.initial_capital),
                lock_margin_mode=config.lock_margin_mode,
                warning_ratio=float(config.warning_ratio),
                force_close_ratio=float(config.force_close_ratio),
                fee_multiplier=float(config.fee_multiplier),
            )
        )
        pos_meta: dict[tuple[str, PositionSide], _PositionMeta] = {}
        pending_force_close = False
        pending_rollovers: dict[tuple[str, PositionSide], RolloverEvent] = {}
        liquidated = False
        liquidation_date: date | None = None

        # 统计计数器
        counters = {
            "rollover_count": 0,
            "rollover_cost": 0.0,
            "forced_liquidation_count": 0,
            "close_fallback_days": 0,
            "limit_reject_count": 0,
            "margin_reject_count": 0,
            "close_today_fee": 0.0,
            "total_commission": 0.0,
            "total_slippage": 0.0,
        }
        trades: list[dict[str, Any]] = []
        equity_curve: list[dict[str, Any]] = []

        dates = prepared.trading_dates
        for idx, t in enumerate(dates):
            if cancel_event is not None and cancel_event.is_set():
                return {"error": "cancelled"}

            day_events: list[str] = []
            # 1) 执行 T-1 盘后登记的待强平指令（T 日开盘价复核后再执行，防未来函数 & 守 F5 状态机）
            if pending_force_close:
                pending_force_close, did_force_fill, did_liquidate = self._execute_pending_force_close(
                    account=account,
                    prepared=prepared,
                    trade_date=t,
                    config=config,
                    pos_meta=pos_meta,
                    trades=trades,
                    counters=counters,
                )
                if did_force_fill:
                    day_events.append("forced_liquidation")
                if did_liquidate:
                    # stop_on_liquidation 全平后仍调用 F5 settle_day 落账当日盈亏与手续费再记录终态快照
                    self._settle_and_record_day(account, prepared, t, equity_curve, counters, day_events)
                    liquidated = True
                    liquidation_date = t
                    break

            # 2) 开盘阶段：open_t+1 信号来自 T-1；roll_open 换月与同日信号合并决策
            open_signals = signals_by_date.get(dates[idx - 1], {}) if (idx > 0 and config.entry_fill == "open_t+1") else {}
            consumed_open: set[str] = set()
            if config.roll_timing == "roll_open" or pending_rollovers:
                consumed_open = self._process_rollovers_with_signal_merge(
                    account=account,
                    prepared=prepared,
                    trade_date=t,
                    price_field="open",
                    day_signals=open_signals,
                    pos_meta=pos_meta,
                    pending_rollovers=pending_rollovers,
                    config=config,
                    trades=trades,
                    counters=counters,
                    day_events=day_events,
                )
            if config.entry_fill == "open_t+1" and open_signals:
                # 使用 prepared.open_contract[(sig_sym, t)]，保证 roll_close 时开盘仍在 from_symbol 下单
                self._execute_signals(
                    account, prepared, t, "open", open_signals, pos_meta, config, trades, counters,
                    skip_symbols=consumed_open, contract_map=prepared.open_contract,
                )

            # 3) 盘中标的价格止损 / 止盈 / 移动止盈（保守：同日同时触发时止损优先）
            self._check_intraday_stops(
                account=account,
                prepared=prepared,
                trade_date=t,
                pos_meta=pos_meta,
                config=config,
                stop_loss=stop_loss,
                take_profit=take_profit,
                trailing_activate=trailing_activate,
                trailing_drawdown=trailing_drawdown,
                trades=trades,
                counters=counters,
            )

            # 4) 收盘阶段：具体交割合约到期强平 + max_hold_days + roll_close 换月 + close_t 信号
            self._check_contract_expiry_and_max_hold(
                account, prepared, t, idx, pos_meta, config, max_hold_days, trades, counters
            )
            close_signals = signals_by_date.get(t, {}) if config.entry_fill == "close_t" else {}
            if config.roll_timing == "roll_close":
                self._process_rollovers_with_signal_merge(
                    account=account,
                    prepared=prepared,
                    trade_date=t,
                    price_field="close",
                    day_signals=close_signals,
                    pos_meta=pos_meta,
                    pending_rollovers=pending_rollovers,
                    config=config,
                    trades=trades,
                    counters=counters,
                    day_events=day_events,
                )
            if config.entry_fill == "close_t" and close_signals:
                self._execute_signals(
                    account, prepared, t, "close", close_signals, pos_meta, config, trades, counters
                )

            # 5) 盘后逐日盯市：直接传 SettlementPriceInput 给 F5 settle_day(prices=...)，消费其 mark_basis 与 risk
            settle_res = self._settle_and_record_day(
                account, prepared, t, equity_curve, counters, day_events
            )
            if settle_res.risk.is_force_close or settle_res.risk.is_bankrupt:
                if idx == len(dates) - 1:
                    if config.force_close_policy == "stop_on_liquidation" or settle_res.risk.is_bankrupt:
                        liquidated = True
                        liquidation_date = t
                else:
                    pending_force_close = True

            # 递增持仓交易日数
            for meta in pos_meta.values():
                meta.hold_days += 1

        return self._build_output(
            config=config,
            equity_curve=equity_curve,
            trades=trades,
            counters=counters,
            liquidated=liquidated,
            liquidation_date=liquidation_date,
        )

    def _settle_and_record_day(self, account, prepared, t, equity_curve, counters, day_events):
        """复用 F5 settle_day(trade_date=t, specs=..., prices=...)，不重写结算价降级公式（P0-1）。"""
        prices: dict[str, SettlementPriceInput] = {}
        for sym in sorted({k[0] for k in account.positions}):
            bar = prepared.raw_daily_bars.get((sym, t))
            if bar is None:
                raise FuturesMissingDataError(
                    f"持仓合约 {sym} 在 {t.isoformat()} 缺少日K行情，无法执行日终盯市",
                    {"missing_daily_bars": [{"symbol": sym, "missing_count": 1, "missing_dates": [t.isoformat()], "date_ranges": [t.isoformat()]}]},
                )
            prices[sym] = SettlementPriceInput(
                settlement_price=bar.get("settlement_price"),
                close=bar.get("close"),
            )
        res = account.settle_day(trade_date=t, specs=prepared.specs, prices=prices)
        has_fallback = any(b == "close_fallback" for b in res.mark_basis.values())
        if has_fallback:
            counters["close_fallback_days"] += 1
        equity_curve.append({
            "date": t.isoformat(),
            "value": res.settled_balance,
            "margin_used": res.used_margin,
            "available_cash": res.available_cash,
            "risk_ratio": res.risk.risk_ratio,
            "daily_mtm_pnl": res.total_mtm_pnl_today,
            "cumulative_open_pnl": res.open_unrealized_pnl,
            "mark_basis": "close_fallback" if has_fallback else "settlement",
            "events": list(day_events),
        })
        return res

    def run_minute(
        self,
        repo,
        prepared: PreparedFuturesData,
        signal_panel: pl.DataFrame,
        signals_by_date: dict[date, dict[str, dict[str, Any]]],
        strategy,
        config,
        **kwargs,
    ) -> dict[str, Any]:
        """期货分钟级回放骨架（P1-3）：严守北京墙钟夜盘顺序、trade_date=t 与主连 symbol 对齐。"""
        # 对每个 trading_date t in prepared.trading_dates:
        # 1) 构造当日加载合约并集: load_syms = active_contracts_on_t | {k[0] for k in account.positions}
        # 2) mdf = repo.get_futures_minute(trading_date=t, symbols=sorted(load_syms), period=prepared.minute_period)
        #    按 (datetime, symbol) 升序遍历（21:00–23:59 -> 00:00–02:30 -> 09:00–15:15，绝不 +8h）
        # 3) 若 strategy.execution_backend == "minute_filter":
        #    - daily_win = signal_panel.filter(pl.col("date") < t)  # 严格截止 T-1
        #    - 将当日活跃真实合约分钟K的 symbol 映射为 signal_symbol（888 主连），调用 filter_minute_history_fn
        # 4) 分钟循环内：
        #    - 首根有效分钟开盘: 执行 T-1 pending_force_close 及 roll_open 换月合并
        #    - 逐分钟推进: 执行上一分钟触发的信号 / 盘中止损止盈 / 盘中风险度强平（均传 trade_date=t，allow_stale_mark=True）
        #    - 末根有效分钟收盘: 执行到期强平与 roll_close 换月合并；若末根分钟触发强平则登记至 T+1 首根分钟开盘
        # 5) 日终调用 self._settle_and_record_day(account, prepared, t, ...) 完成逐日盯市
        ...
```

> **Review 重点 1**：
> - `run_minute()` 所有 `account.apply_order(...)` 必须传 **`trade_date=t`**（即 `trading_date`，绝不传 `bar.datetime.date()`），避免夜盘 21:00（前一日自然日）触发 F5 `STALE_TRADE_DATE`。
> - 换月合并消费掉的同日信号通过 `consumed_open` / `consumed_close` 传给 `_execute_signals(..., skip_symbols=...)`，杜绝重复下单。

---

## 2. 配置模型与路由接线（`strategy.py` & `engine.py` — 修改）

```python
# backend/app/backtest/strategy.py — StrategyBacktestConfig 新增具默认值字段（片段）
@dataclass
class StrategyBacktestConfig:
    # ... 既有 A 股/ETF 字段完全不变 ...
    # 期货专属参数（仅 asset_type == "futures" 生效，向后兼容默认）
    rollover_adjust: Literal["back_diff", "back_ratio", "raw"] | None = None
    roll_timing: Literal["roll_open", "roll_close"] = "roll_open"
    position_sizing_mode: Literal["margin_pct", "fixed_lots", "notional_pct"] = "margin_pct"
    fixed_lots: int = 1
    margin_pct_per_trade: float = 0.20
    notional_pct_per_trade: float = 0.50
    max_margin_ratio: float = 0.80
    slippage_ticks: int = 1
    fee_multiplier: float = 1.0
    lock_margin_mode: Literal["max_side", "both_sides"] = "max_side"
    warning_ratio: float = 0.80
    force_close_ratio: float = 1.00
    force_close_policy: Literal["auto_reduce", "stop_on_liquidation"] = "auto_reduce"
    expiry_close_days_before: int = 0


# StrategyBacktestResult 新增可选字段
@dataclass
class StrategyBacktestResult:
    # ... 既有字段不变 ...
    futures_metrics: dict | None = None
    missing_data: dict | None = None


# StrategyBacktestService._run() 路由入口
if config.asset_type == "futures":
    return self._run_futures(
        config=config,
        strategy=s,
        run_id=run_id,
        t0=t0,
        progress_cb=progress_cb,
        cancel_event=cancel_event,
        prepared_futures=prepared_futures,
        result_policy=result_policy,
    )
```

```python
# backend/app/backtest/engine.py — BacktestEngine 新增期货入口
def simulate_futures(
    self,
    prepared: PreparedFuturesData,
    signals_by_date: dict[date, dict[str, dict[str, Any]]],
    config: StrategyBacktestConfig,
    **kwargs,
) -> dict[str, Any]:
    from app.backtest.futures_simulator import FuturesSimulator

    sim = FuturesSimulator()
    if prepared.minute_enabled:
        return sim.run_minute(self.repo, prepared, signals_by_date, config, **kwargs)
    return sim.run_daily(prepared, signals_by_date, config, **kwargs)
```

---

## 3. API / Worker 透传与缓存键隔离（`api/backtest.py` & `worker.py` & `candidates.py` — 修改）

```python
# backend/app/api/backtest.py
_FUTURES_BT_FIELDS = (
    "rollover_adjust",
    "roll_timing",
    "position_sizing_mode",
    "fixed_lots",
    "margin_pct_per_trade",
    "notional_pct_per_trade",
    "max_margin_ratio",
    "slippage_ticks",
    "fee_multiplier",
    "lock_margin_mode",
    "warning_ratio",
    "force_close_ratio",
    "force_close_policy",
    "expiry_close_days_before",
)

# _make_job_key / _make_opt_job_key / _make_wf_job_key:
# 仅 asset_type == "futures" 时追加期货参数与维表/换月表/覆盖配置指纹（P1-4），A 股 job_key 零变化
if asset_type == "futures":
    meta_fp = _futures_metadata_fingerprint(settings.data_dir)
    raw += "|futures=" + json.dumps(futures_kwargs, sort_keys=True) + f"|meta={meta_fp}"

# backend/app/backtest/worker.py — BacktestWorkerError 与 _worker_entry 透传 missing_data（P1-1）
class BacktestWorkerError(RuntimeError):
    def __init__(self, message: str, *, code: str = "WORKER_INTERRUPTED", missing_data: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.missing_data = missing_data

# _worker_entry except 分支:
if isinstance(exc, FuturesMissingDataError):
    event_queue.put({
        "type": "error",
        "code": "FUTURES_MISSING_DATA",
        "message": str(exc),
        "missing_data": exc.missing_data,
    })

# backend/app/api/backtest.py — _BacktestJob / _finish_job 与 SSE event: error 统一透传 missing_data
# 1) _BacktestJob.missing_data: dict | None = None；_finish_job(..., missing_data=...)
# 2) SSE 结束分支（单次回测 job.result 与优化/WFO job.error 两条路径均透传）:
if job.error:
    err_payload = {"message": job.error}
    if job.missing_data:
        err_payload["missing_data"] = job.missing_data
    yield f"event: error\ndata: {json.dumps(err_payload, ensure_ascii=False, default=str)}\n\n"
elif error:
    err_payload = {"message": error}
    missing = r.get("missing_data") if isinstance(r, dict) else getattr(r, "missing_data", None)
    if missing:
        err_payload["missing_data"] = missing
    yield f"event: error\ndata: {json.dumps(err_payload, ensure_ascii=False, default=str)}\n\n"

# 3) 同步入口 POST /api/backtest/strategy/run:
# StrategyBacktestRequest 同步新增 14 个期货字段；若 result.get("missing_data") 非空，raise HTTPException(400, detail={"message": result["error"], "missing_data": result["missing_data"]})
```

> **Review 重点 2**：
> - `strategy_stream` 中 `if minute_fill:` 处的 `Cap.KLINE_MINUTE_BATCH` 与 `repo.earliest_minute_date()` 校验需改为 `if minute_fill and asset_type != "futures":`，避免期货本地离线导入的分钟数据被 A 股能力/最早日期误拦。
> - `optimize_robust_stream` 与 `walkforward_stream` 在 `asset_type == "futures" and mode == "full"` 时立即 `raise HTTPException(400, detail="期货回测仅支持保证金持仓模式 (mode='position')")`。
> - `worker.py` 捕获 `FuturesMissingDataError` 时在 `event_queue` 中附带 `missing_data`，`run_worker_task` 抛出携带 `missing_data` 的异常供 `api/backtest.py` 写入 `_BacktestJob` 并经 SSE 推送。

---

## 4. 优化与 WFO 共享准备与缓存隔离（`optimizer.py`, `robust_optimizer.py`, `walkforward.py` — 修改）

```python
# 在 StrategyOptimizer.optimize / RobustOptimizeService.robust_optimize / WalkForwardService.run 入口：
prepared_futures = None
if cfg.backtest_kwargs.get("asset_type") == "futures":
    if cfg.backtest_kwargs.get("mode", "position") == "full":
        raise ValueError("期货回测仅支持保证金持仓模式 (mode='position')")
    from app.backtest.futures_simulator import preflight_futures_backtest

    full_cfg = StrategyBacktestConfig(
        strategy_id=cfg.strategy_id,
        symbols=cfg.symbols,
        start=cfg.start,
        end=cfg.end,
        params=cfg.base_params,
        overrides=cfg.overrides,
        **cfg.backtest_kwargs,
    )
    # 一次全区间预检，缺数直接 fail-closed 抛 FuturesMissingDataError
    prepared_futures = preflight_futures_backtest(
        self.service.engine.repo, full_cfg, s
    )
```

> **Review 重点 3**：
> - `PreparedFuturesData` 仅缓存未复权的 `raw_signal_panel` 与原始 `rollover_df`；在被某个子窗口（如稳健优化的第 k 段或 WFO 的单折训练/测试窗 `[sub_start, sub_end]`）使用时，只按 `[sub_start, sub_end]` 切片 `trading_dates` 并按 `trade_date <= sub_end` 截断 `rollover_df` 后现场复权与算信号，确保既不重复扫盘、又严格杜绝未来换月价差泄漏到历史折（P0-2）。
> - `BacktestResultPolicy.optimizer_trial` 下 `_run_futures` 可省略 `trades`/`equity_curve`，但始终保留轻量的 `futures_metrics` 字典；`RobustOptimizeService` 对 K 段按 `max(max_risk_ratio)`、`sum(rollover_cost)`、`sum(forced_liquidation_count)`、`any(liquidated)` 确定性聚合（P2-2）。
> - `PreparedFuturesData.cache_fingerprint` 与 API 层 `_futures_metadata_fingerprint` 均包含 `futures_instruments.parquet`、`futures_rollover.parquet` 的 `(mtime_ns, size)` 及 `preferences` 覆盖摘要，用户更新规格或换月表后缓存自动失效（P1-4）。

---

## 5. 前端 TypeScript 契约与 SSE 诊断解析（`api.ts`、`backtestTask.ts`、`robustTask.ts`、`walkforwardTask.ts` — 修改）

```typescript
// frontend/src/lib/api.ts
export interface FuturesMissingDataReport {
  invalid_symbols: { symbol: string; reason: string; message: string }[]
  missing_specs: { symbol: string; missing_fields: string[] }[]
  missing_rollover: { main_symbol: string; reason: string }[]
  missing_daily_bars: { symbol: string; missing_count: number; missing_dates: string[]; date_ranges: string[] }[]
  missing_minute_bars: { symbol: string; missing_count: number; missing_trading_dates: string[]; date_ranges: string[] }[]
  suggestions: string[]
}

export interface FuturesMetrics {
  max_risk_ratio: number
  avg_margin_ratio: number
  forced_liquidation_count: number
  liquidated: boolean
  liquidation_date: string | null
  long_pnl: number
  long_trades: number
  long_win_rate: number
  short_pnl: number
  short_trades: number
  short_win_rate: number
  rollover_count: number
  rollover_cost: number
  close_today_fee: number
  close_today_fee_ratio: number
  total_commission: number
  total_slippage: number
  close_fallback_days: number
  limit_reject_count: number
  margin_reject_count: number
}

// BacktestTask / RobustTask / WalkForwardTask 统一扩展 missingData 与 HTTP 400 probe（P1-1）
export interface BacktestTask {
  id: number
  snapshotId?: string
  isPending: boolean
  result: StrategyBacktestResult | null
  progress: BacktestProgress | null
  error: string | null
  missingData: FuturesMissingDataReport | null
  reconnecting: boolean
}

export interface RobustTask {
  id: number
  isPending: boolean
  result: RobustResult | null
  progress: RobustProgress | null
  error: string | null
  missingData: FuturesMissingDataReport | null
}

export interface WalkForwardTask {
  id: number
  isPending: boolean
  result: WalkForwardResult | null
  progress: WFProgress | null
  error: string | null
  missingData: FuturesMissingDataReport | null
}
```
