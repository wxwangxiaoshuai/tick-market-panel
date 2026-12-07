"""Independent China futures long/short margin backtest simulator (F6).

Strictly isolated from the A-share/ETF Tivelo ``LegacySimulator`` (BR-01).
Reuses F5 ``FuturesAccount`` as the single source of truth for bidirectional
positions, today/yesterday split, commission/slippage, margin, force-liquidation
planning, and daily MTM settlement (BR-05).
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any, Literal

import polars as pl
from tivelo_backtest.legacy.simulator import LegacySimulator, TradeRecord

from app.futures.accounting import (
    FillRecord,
    FuturesAccount,
    FuturesAccountConfig,
    OrderAction,
    PositionSide,
    SettlementPriceInput,
)
from app.futures.specs import FuturesInstrument, resolve_instrument_spec
from app.futures.strategy_contract import (
    FOUR_WAY_SIGNAL_COLS,
    apply_futures_rollover_batch,
    attach_futures_derived_metrics,
    build_futures_basic_filter_expr,
    derive_four_way_from_target_position,
    normalize_futures_signals,
)
from app.futures.symbols import parse_futures_symbol
from app.indicators.pipeline import compute_all
from app.parquet import scan_futures_minute_parquet
from app.strategy.scoring import (
    SCORING_DIRECTION_LOW,
    effective_scoring,
    effective_scoring_directions,
    materialize_scoring_columns,
    scoring_value_expr,
)

logger = logging.getLogger(__name__)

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

FUTURES_CONFIG_FIELDS: tuple[str, ...] = (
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

_EPS = 1e-9
_BUY_ACTIONS: frozenset[str] = frozenset(
    {"open_long", "close_short", "close_today_short", "close_yesterday_short"}
)


def _make_missing_data_report(
    *,
    invalid_symbols: list[dict[str, Any]] | None = None,
    missing_specs: list[dict[str, Any]] | None = None,
    missing_rollover: list[dict[str, Any]] | None = None,
    missing_daily_bars: list[dict[str, Any]] | None = None,
    missing_minute_bars: list[dict[str, Any]] | None = None,
    suggestions: list[str] | None = None,
) -> dict[str, Any]:
    """Construct a complete 6-key missing-data diagnostic report for fail-closed errors."""
    return {
        "invalid_symbols": list(invalid_symbols or []),
        "missing_specs": list(missing_specs or []),
        "missing_rollover": list(missing_rollover or []),
        "missing_daily_bars": list(missing_daily_bars or []),
        "missing_minute_bars": list(missing_minute_bars or []),
        "suggestions": (
            list(suggestions)
            if suggestions is not None
            else ["前往离线导入", "检查数据源设置"]
        ),
    }


class FuturesMissingDataError(ValueError):
    """Fail-closed preflight/runtime error carrying structured missing-data diagnostics."""

    def __init__(self, message: str, missing_data: dict[str, Any]) -> None:
        super().__init__(message)
        raw = missing_data or {}
        self.missing_data = _make_missing_data_report(
            invalid_symbols=raw.get("invalid_symbols"),
            missing_specs=raw.get("missing_specs"),
            missing_rollover=raw.get("missing_rollover"),
            missing_daily_bars=raw.get("missing_daily_bars"),
            missing_minute_bars=raw.get("missing_minute_bars"),
            suggestions=raw.get("suggestions"),
        )


@dataclass(frozen=True)
class RolloverEvent:
    main_symbol: str
    trade_date: date
    from_symbol: str
    to_symbol: str


@dataclass(frozen=True)
class PreparedFuturesData:
    """Immutable shared data prepared once per backtest / optimizer / WFO run."""

    target_symbols: tuple[str, ...]
    main_symbols: frozenset[str]
    trading_dates: tuple[date, ...]
    specs: dict[str, FuturesInstrument]
    active_contract: dict[tuple[str, date], str]
    open_contract: dict[tuple[str, date], str]
    rollover_events: dict[tuple[str, date], RolloverEvent]
    rollover_df: pl.DataFrame
    raw_signal_panel: pl.DataFrame
    raw_daily_bars: dict[tuple[str, date], dict[str, float | None]]
    minute_enabled: bool
    minute_period: str
    cache_fingerprint: str

    def slice_window(self, start: date, end: date) -> PreparedFuturesData:
        """Return a shallow window-sliced view without copying raw tables."""
        dates = tuple(d for d in self.trading_dates if start <= d <= end)
        return PreparedFuturesData(
            target_symbols=self.target_symbols,
            main_symbols=self.main_symbols,
            trading_dates=dates,
            specs=self.specs,
            active_contract=self.active_contract,
            open_contract=self.open_contract,
            rollover_events=self.rollover_events,
            rollover_df=self.rollover_df,
            raw_signal_panel=self.raw_signal_panel,
            raw_daily_bars=self.raw_daily_bars,
            minute_enabled=self.minute_enabled,
            minute_period=self.minute_period,
            cache_fingerprint=self.cache_fingerprint,
        )


@dataclass
class _PositionMeta:
    """Strategy-layer metadata outside F5 accounting (lots & PnL live in F5)."""

    signal_symbol: str
    entry_date: date
    entry_price: float
    peak_price: float
    hold_days: int = 0
    entry_score: float | None = None


# ================================================================
# Metadata fingerprint & helpers
# ================================================================


def futures_metadata_fingerprint(data_dir: Path | None) -> str:
    """Lightweight fingerprint of futures_instruments, futures_rollover, and prefs overrides."""
    parts: list[str] = []
    if data_dir is not None:
        for fname in ("futures_instruments.parquet", "futures_rollover.parquet"):
            p = data_dir / fname
            try:
                st = p.stat()
                parts.append(f"{fname}:{st.st_mtime_ns}:{st.st_size}")
            except OSError:
                parts.append(f"{fname}:missing")
    try:
        from app.services import preferences

        prefs = preferences.load()
        overrides_payload = {
            k: prefs[k]
            for k in sorted(prefs)
            if "futures" in k and ("override" in k or "spec" in k)
        }
        if overrides_payload:
            parts.append(
                "prefs:" + json.dumps(overrides_payload, sort_keys=True, default=str)
            )
    except Exception:  # noqa: BLE001
        pass
    return hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()[:12]


def _merge_date_ranges(dates: list[date], trading_dates: Sequence[date]) -> list[str]:
    """Merge consecutive missing trading dates by index in ``trading_dates``."""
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
            seg_start.isoformat()
            if seg_start == prev
            else f"{seg_start.isoformat()} ~ {prev.isoformat()}"
        )
        seg_start = prev = cur
    ranges.append(
        seg_start.isoformat()
        if seg_start == prev
        else f"{seg_start.isoformat()} ~ {prev.isoformat()}"
    )
    return ranges


def _index_instruments(inst_df: pl.DataFrame) -> dict[str, dict[str, Any]]:
    if inst_df.is_empty():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in inst_df.iter_rows(named=True):
        sym = str(row.get("symbol") or "").strip().upper()
        if sym:
            out[sym] = row
    return out


def _resolve_default_futures_pool(repo, strategy, overrides: dict | None) -> list[str]:
    """Derive default tradable futures pool from local instruments & basic_filter."""
    inst_df = repo.get_futures_instruments()
    if inst_df.is_empty():
        return []
    bf: dict[str, Any] = dict(getattr(strategy, "basic_filter", None) or {})
    if overrides and isinstance(overrides.get("basic_filter"), dict):
        bf.update(overrides["basic_filter"])
    # Default to main (888) contracts when contract_types not explicitly set.
    if not bf.get("contract_types"):
        bf["contract_types"] = ["main"]
    exchanges = bf.get("exchanges")
    contract_types = bf.get("contract_types")
    work = inst_df
    if isinstance(exchanges, list) and exchanges and "exchange" in work.columns:
        allowed_ex = [str(e).strip().upper() for e in exchanges if e]
        if allowed_ex:
            work = work.filter(
                pl.col("exchange").cast(pl.Utf8).str.to_uppercase().is_in(allowed_ex)
            )
    if (
        isinstance(contract_types, list)
        and contract_types
        and "contract_type" in work.columns
    ):
        allowed_ct = [
            str(ct).strip().lower()
            for ct in contract_types
            if ct and str(ct).strip().lower() != "index"
        ]
        if allowed_ct:
            work = work.filter(
                pl.col("contract_type")
                .cast(pl.Utf8)
                .str.to_lowercase()
                .is_in(allowed_ct)
            )
    elif "contract_type" in work.columns:
        work = work.filter(
            pl.col("contract_type").cast(pl.Utf8).str.to_lowercase() != "index"
        )
    if work.is_empty():
        return []
    return sorted(work["symbol"].cast(pl.Utf8).unique().to_list())


def _resolve_futures_trading_dates(
    repo, target_symbols: list[str], start: date, end: date
) -> list[date]:
    if not target_symbols:
        return []
    df = repo.get_futures_daily(
        symbols=target_symbols, start_date=start, end_date=end
    )
    if df.is_empty():
        return []
    return sorted(df["date"].unique().to_list())


def _index_raw_daily_bars(
    raw_daily_df: pl.DataFrame,
) -> dict[tuple[str, date], dict[str, float | None]]:
    if raw_daily_df.is_empty():
        return {}
    bars: dict[tuple[str, date], dict[str, float | None]] = {}
    cols = set(raw_daily_df.columns)
    for row in raw_daily_df.iter_rows(named=True):
        sym = str(row["symbol"]).strip().upper()
        dt = row["date"]
        bars[(sym, dt)] = {
            "open": float(row["open"]) if row.get("open") is not None else None,
            "high": float(row["high"]) if row.get("high") is not None else None,
            "low": float(row["low"]) if row.get("low") is not None else None,
            "close": float(row["close"]) if row.get("close") is not None else None,
            "volume": float(row["volume"]) if row.get("volume") is not None else None,
            "open_interest": (
                float(row["open_interest"])
                if "open_interest" in cols and row.get("open_interest") is not None
                else None
            ),
            "settlement_price": (
                float(row["settlement_price"])
                if "settlement_price" in cols
                and row.get("settlement_price") is not None
                else None
            ),
            "pre_settlement": (
                float(row["pre_settlement"])
                if "pre_settlement" in cols and row.get("pre_settlement") is not None
                else None
            ),
            "limit_up_price": (
                float(row["limit_up_price"])
                if "limit_up_price" in cols and row.get("limit_up_price") is not None
                else None
            ),
            "limit_down_price": (
                float(row["limit_down_price"])
                if "limit_down_price" in cols
                and row.get("limit_down_price") is not None
                else None
            ),
        }
    return bars


def _list_futures_minute_symbols_on_date(
    repo, trading_date: date, *, period: str = "1m"
) -> set[str]:
    """Single lightweight scan of one trading_date minute partition (symbol column only)."""
    part_file = repo._futures_minute_partition_file(
        trading_date, period=period, for_write=False
    )
    if part_file is None or not part_file.exists():
        return set()
    df = (
        scan_futures_minute_parquet(str(part_file), glob=False)
        .filter(pl.col("trading_date") == trading_date)
        .select("symbol")
        .unique()
        .collect()
    )
    if df.is_empty():
        return set()
    return {str(s).strip().upper() for s in df["symbol"].to_list() if s}


def _load_raw_signal_panel(
    repo,
    target_symbols: list[str],
    start: date,
    end: date,
    strategy,
) -> pl.DataFrame:
    lookback = max(int(getattr(strategy, "lookback_days", 60) or 60), 60)
    warmup_start = start - timedelta(days=int(lookback * 1.8) + 30)
    df = repo.get_futures_daily(
        symbols=target_symbols, start_date=warmup_start, end_date=end
    )
    if df.is_empty():
        return df
    return df.sort(["symbol", "date"])


def _build_futures_cache_fingerprint(
    repo,
    config,
    rollover_method: str,
    target_symbols: Sequence[str],
) -> str:
    data_dir = getattr(getattr(repo, "store", None), "data_dir", None)
    meta_fp = futures_metadata_fingerprint(data_dir)
    cfg_payload = {
        "asset_type": "futures",
        "rollover_method": rollover_method,
        "target_symbols": sorted(target_symbols),
        "meta": meta_fp,
    }
    for k in FUTURES_CONFIG_FIELDS:
        cfg_payload[k] = getattr(config, k, None)
    return hashlib.md5(
        json.dumps(cfg_payload, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:16]


# ================================================================
# Preflight & Signal Generation
# ================================================================


def preflight_futures_backtest(
    repo,
    config,
    strategy,
    *,
    product_overrides: dict | None = None,
    contract_overrides: dict | None = None,
) -> PreparedFuturesData:
    """Strict fail-closed preflight check (FR-02, FR-09, FR-10, BR-02, BR-08)."""
    invalid_symbols: list[dict[str, Any]] = []
    missing_specs: list[dict[str, Any]] = []
    missing_rollover: list[dict[str, Any]] = []
    missing_daily_bars: list[dict[str, Any]] = []
    missing_minute_bars: list[dict[str, Any]] = []

    raw_symbols = (
        list(config.symbols)
        if config.symbols
        else _resolve_default_futures_pool(repo, strategy, config.overrides)
    )
    target_symbols: list[str] = []
    main_symbols: set[str] = set()
    for sym in raw_symbols:
        try:
            parsed = parse_futures_symbol(sym)
        except ValueError as exc:
            invalid_symbols.append(
                {
                    "symbol": str(sym),
                    "reason": "invalid_symbol",
                    "message": f"非法期货合约代码 {sym}: {exc}",
                }
            )
            continue
        if parsed.contract_type == "index":
            invalid_symbols.append(
                {
                    "symbol": parsed.symbol,
                    "reason": "999_index",
                    "message": (
                        f"{parsed.symbol} 为品种加权指数，不可直接交易；"
                        "请改用 888 主连或具体交割合约。"
                    ),
                }
            )
            continue
        target_symbols.append(parsed.symbol)
        if parsed.contract_type == "main":
            main_symbols.add(parsed.symbol)
    target_symbols = sorted(set(target_symbols))

    inst_df = repo.get_futures_instruments()
    inst_map = _index_instruments(inst_df)
    rollover_df = repo.get_futures_rollover()
    trading_dates = _resolve_futures_trading_dates(
        repo, target_symbols, config.start, config.end
    )

    active_contract: dict[tuple[str, date], str] = {}
    open_contract: dict[tuple[str, date], str] = {}
    rollover_events: dict[tuple[str, date], RolloverEvent] = {}
    required_contract_dates: dict[str, set[date]] = {}

    for sym in target_symbols:
        if sym in main_symbols:
            sub_roll = (
                rollover_df.filter(pl.col("main_symbol") == sym).sort("trade_date")
                if not rollover_df.is_empty() and "main_symbol" in rollover_df.columns
                else pl.DataFrame()
            )
            if sub_roll.is_empty():
                missing_rollover.append(
                    {"main_symbol": sym, "reason": "no_rollover_records"}
                )
                continue
            events = [
                RolloverEvent(
                    sym,
                    r["trade_date"],
                    str(r["from_symbol"]).strip().upper(),
                    str(r["to_symbol"]).strip().upper(),
                )
                for r in sub_roll.iter_rows(named=True)
            ]
            for d in trading_dates:
                active = events[0].from_symbol
                day_ev: RolloverEvent | None = None
                for ev in events:
                    if ev.trade_date < d:
                        active = ev.to_symbol
                    elif ev.trade_date == d:
                        active = ev.to_symbol
                        day_ev = ev
                        rollover_events[(sym, d)] = ev
                        required_contract_dates.setdefault(ev.from_symbol, set()).add(d)
                    else:
                        break
                active_contract[(sym, d)] = active
                open_contract[(sym, d)] = (
                    day_ev.from_symbol
                    if (day_ev is not None and config.roll_timing == "roll_close")
                    else active
                )
                required_contract_dates.setdefault(active, set()).add(d)
        else:
            for d in trading_dates:
                active_contract[(sym, d)] = sym
                open_contract[(sym, d)] = sym
                required_contract_dates.setdefault(sym, set()).add(d)

    # Validate core contract specs for all required real delivery contracts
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

    # Validate 100% raw daily bar coverage on all required real delivery contracts
    contracts_list = sorted(required_contract_dates)
    raw_daily_df = (
        repo.get_futures_daily(
            symbols=contracts_list, start_date=config.start, end_date=config.end
        )
        if contracts_list and trading_dates
        else pl.DataFrame()
    )
    raw_daily_bars = _index_raw_daily_bars(raw_daily_df)
    for contract, req_dates in sorted(required_contract_dates.items()):
        miss = sorted(d for d in req_dates if (contract, d) not in raw_daily_bars)
        if miss:
            missing_daily_bars.append(
                {
                    "symbol": contract,
                    "missing_count": len(miss),
                    "missing_dates": [d.isoformat() for d in miss],
                    "date_ranges": _merge_date_ranges(miss, trading_dates),
                }
            )

    # Validate 100% minute partition coverage (single light scan per trading_date)
    minute_enabled = (
        getattr(strategy, "execution_backend", None) == "minute_filter"
        or bool(getattr(config, "minute_fill", False))
    )
    minute_period = getattr(strategy, "minute_period", None) or "1m"
    if minute_enabled and trading_dates:
        req_by_date: dict[date, set[str]] = {}
        for contract, req_dates in required_contract_dates.items():
            for td in req_dates:
                req_by_date.setdefault(td, set()).add(contract)
        miss_by_contract: dict[str, list[date]] = {}
        for td in sorted(req_by_date):
            present = _list_futures_minute_symbols_on_date(
                repo, td, period=minute_period
            )
            for contract in sorted(req_by_date[td] - present):
                miss_by_contract.setdefault(contract, []).append(td)
        for contract, miss_td in sorted(miss_by_contract.items()):
            missing_minute_bars.append(
                {
                    "symbol": contract,
                    "missing_count": len(miss_td),
                    "missing_trading_dates": [d.isoformat() for d in miss_td],
                    "date_ranges": _merge_date_ranges(miss_td, trading_dates),
                }
            )

    if any(
        (
            invalid_symbols,
            missing_specs,
            missing_rollover,
            missing_daily_bars,
            missing_minute_bars,
        )
    ):
        report = {
            "invalid_symbols": invalid_symbols,
            "missing_specs": missing_specs,
            "missing_rollover": missing_rollover,
            "missing_daily_bars": missing_daily_bars,
            "missing_minute_bars": missing_minute_bars,
            "suggestions": ["前往离线导入", "检查数据源设置"],
        }
        raise FuturesMissingDataError("回测中止：缺少必要的期货历史数据", report)

    if not target_symbols or not trading_dates:
        report = {
            "invalid_symbols": invalid_symbols,
            "missing_specs": missing_specs,
            "missing_rollover": missing_rollover,
            "missing_daily_bars": [
                {
                    "symbol": sym,
                    "missing_count": 0,
                    "missing_dates": [],
                    "date_ranges": [
                        f"{config.start.isoformat()} ~ {config.end.isoformat()}"
                    ],
                }
                for sym in (target_symbols or raw_symbols)
            ],
            "missing_minute_bars": missing_minute_bars,
            "suggestions": ["前往离线导入", "检查数据源设置"],
        }
        raise FuturesMissingDataError("回测中止：缺少必要的期货历史数据", report)

    rollover_method = config.rollover_adjust or getattr(
        strategy, "rollover_adjust", "back_diff"
    )
    raw_signal_panel = _load_raw_signal_panel(
        repo, target_symbols, config.start, config.end, strategy
    )
    fingerprint = _build_futures_cache_fingerprint(
        repo, config, rollover_method, target_symbols
    )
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


def _merge_strategy_params(strategy, config_params: dict | None) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for p in strategy.meta.get("params", []) or []:
        if isinstance(p, dict) and p.get("id") is not None:
            merged[str(p["id"])] = p.get("default")
    if config_params:
        merged.update(config_params)
    return merged


def _effective_signal_list(
    overrides: dict | None, key: str, default_val: list[str] | None
) -> list[str] | None:
    if overrides and key in overrides and overrides[key] is not None:
        return list(overrides[key])
    return list(default_val) if default_val else None


def generate_futures_signals(
    prepared: PreparedFuturesData,
    strategy,
    config,
    *,
    window_end: date,
) -> tuple[pl.DataFrame, dict[date, dict[str, dict[str, Any]]]]:
    """Generate look-ahead-free four-way signals & scores reusing F4 contract (P0-2, P1-2).

    Returns ``(adjusted_signal_panel, signals_by_date)``.
    """
    backend = getattr(strategy, "execution_backend", "polars_expr")
    if backend == "matrix_native":
        raise ValueError(
            "期货回测暂不支持 matrix_native 后端，请使用 polars_expr 或 python_history_legacy 期货策略"
        )

    rollover_method = config.rollover_adjust or getattr(
        strategy, "rollover_adjust", "back_diff"
    )
    panel_cut = prepared.raw_signal_panel.filter(pl.col("date") <= window_end)
    if panel_cut.is_empty():
        return panel_cut, {}

    roll_cut = (
        prepared.rollover_df.filter(pl.col("trade_date") <= window_end)
        if not prepared.rollover_df.is_empty()
        and "trade_date" in prepared.rollover_df.columns
        else prepared.rollover_df
    )
    adj_df, _, _ = apply_futures_rollover_batch(
        panel_cut, roll_cut, method=rollover_method
    )
    # Run indicator pipeline on adjusted prices, then re-attach pre_settlement change_pct / oi_change_pct
    adj_df = compute_all(adj_df)
    adj_df = attach_futures_derived_metrics(adj_df)

    # For minute_filter strategies, daily panel is only used as T-1 context; signals come from minute replay
    if backend == "minute_filter":
        return adj_df, {}

    params = _merge_strategy_params(strategy, config.params)
    overrides = config.overrides or {}
    scoring = effective_scoring(strategy.meta.get("scoring"), overrides)
    scoring_dirs = effective_scoring_directions(overrides)
    if scoring:
        adj_df = materialize_scoring_columns(adj_df, scoring)

    work = adj_df
    if getattr(strategy, "filter_history_fn", None) is not None:
        work = strategy.filter_history_fn(work, params)
        if (
            not any(c in work.columns for c in FOUR_WAY_SIGNAL_COLS)
            and "target_position" in work.columns
        ):
            work = derive_four_way_from_target_position(work)
    elif getattr(strategy, "filter_fn", None) is not None:
        mask = strategy.filter_fn(work, params)
        if isinstance(mask, pl.Expr):
            work = work.with_columns(mask.fill_null(False).alias("__f_match"))
        else:
            work = work.with_columns(pl.Series("__f_match", mask).fill_null(False))
        if not any(c in work.columns for c in FOUR_WAY_SIGNAL_COLS):
            work = work.with_columns(pl.col("__f_match").alias("signal_entry_long"))
        work = work.drop("__f_match")

    strategy_id = str(strategy.meta.get("id") or config.strategy_id)
    work, _ = normalize_futures_signals(
        work,
        strategy_id=strategy_id,
        entry_long_signals=_effective_signal_list(
            overrides, "entry_long_signals", getattr(strategy, "entry_long_signals", None)
        ),
        exit_long_signals=_effective_signal_list(
            overrides, "exit_long_signals", getattr(strategy, "exit_long_signals", None)
        ),
        entry_short_signals=_effective_signal_list(
            overrides,
            "entry_short_signals",
            getattr(strategy, "entry_short_signals", None),
        ),
        exit_short_signals=_effective_signal_list(
            overrides, "exit_short_signals", getattr(strategy, "exit_short_signals", None)
        ),
        legacy_entry_signals=_effective_signal_list(
            overrides, "entry_signals", getattr(strategy, "entry_signals", None)
        ),
        legacy_exit_signals=_effective_signal_list(
            overrides, "exit_signals", getattr(strategy, "exit_signals", None)
        ),
    )

    # Apply futures basic filter ONLY to entry signals (never suppress exits for held positions)
    bf: dict[str, Any] = dict(getattr(strategy, "basic_filter", None) or {})
    if overrides.get("basic_filter"):
        bf.update(overrides["basic_filter"])
    if bf and bf.get("enabled", True):
        bf_expr = build_futures_basic_filter_expr(work, bf)
        if bf_expr is not None:
            work = work.with_columns(
                (pl.col("signal_entry_long") & bf_expr.fill_null(False)).alias(
                    "signal_entry_long"
                ),
                (pl.col("signal_entry_short") & bf_expr.fill_null(False)).alias(
                    "signal_entry_short"
                ),
            )

    # Materialize score for deterministic multi-symbol ranking
    order_by = str(strategy.meta.get("order_by") or "score")
    if scoring:
        score_expr = scoring_value_expr(scoring, scoring_dirs, work.columns)
        if score_expr is not None:
            work = work.with_columns(score_expr.alias("__score"))
        else:
            work = work.with_columns(pl.lit(0.0).alias("__score"))
    elif order_by in work.columns:
        sign = -1.0 if scoring_dirs.get(order_by) == SCORING_DIRECTION_LOW else 1.0
        work = work.with_columns(
            (pl.col(order_by).cast(pl.Float64).fill_null(0.0) * sign).alias("__score")
        )
    else:
        work = work.with_columns(pl.lit(0.0).alias("__score"))

    # Keep only rows with at least one active signal inside the window
    sig_mask = (
        pl.col("signal_entry_long")
        | pl.col("signal_exit_long")
        | pl.col("signal_entry_short")
        | pl.col("signal_exit_short")
    )
    sig_df = work.filter(sig_mask).select(
        [
            "symbol",
            "date",
            "signal_entry_long",
            "signal_exit_long",
            "signal_entry_short",
            "signal_exit_short",
            "__score",
        ]
    )

    signals_by_date: dict[date, dict[str, dict[str, Any]]] = {}
    for row in sig_df.iter_rows(named=True):
        d = row["date"]
        sym = str(row["symbol"]).strip().upper()
        signals_by_date.setdefault(d, {})[sym] = {
            "entry_long": bool(row["signal_entry_long"]),
            "exit_long": bool(row["signal_exit_long"]),
            "entry_short": bool(row["signal_entry_short"]),
            "exit_short": bool(row["signal_exit_short"]),
            "score": float(row["__score"]) if row["__score"] is not None else 0.0,
        }
    return adj_df, signals_by_date


# ================================================================
# Limit-price check, sizing, and mark_prices helpers
# ================================================================


def _calc_limit_prices(
    bar: Mapping[str, float | None], spec: FuturesInstrument
) -> tuple[float | None, float | None]:
    """Compute limit_up/limit_down from pre_settlement + limit_ratio aligned to price_tick."""
    lu = bar.get("limit_up_price")
    ld = bar.get("limit_down_price")
    if lu is not None and ld is not None:
        return float(lu), float(ld)
    pre_settle = bar.get("pre_settlement")
    if (
        pre_settle is None
        or pre_settle <= 0
        or spec.limit_ratio is None
        or spec.limit_ratio <= 0
        or spec.price_tick is None
        or spec.price_tick <= 0
    ):
        return None, None
    tick = Decimal(str(spec.price_tick))
    ps = Decimal(str(pre_settle))
    ratio = Decimal(str(spec.limit_ratio))
    up_ticks = (ps * (Decimal("1") + ratio) / tick).to_integral_value(
        rounding=ROUND_FLOOR
    )
    down_ticks = (ps * (Decimal("1") - ratio) / tick).to_integral_value(
        rounding=ROUND_CEILING
    )
    return float(up_ticks * tick), float(down_ticks * tick)


def _is_limit_blocked(
    bar: Mapping[str, float | None],
    spec: FuturesInstrument,
    action: OrderAction,
    raw_price: float,
) -> bool:
    """Block buy orders at limit-up / one-line limit-up; sell orders at limit-down."""
    lu, ld = _calc_limit_prices(bar, spec)
    is_buy = action in _BUY_ACTIONS
    o, h, lo, c = bar.get("open"), bar.get("high"), bar.get("low"), bar.get("close")
    ohlc_valid = o is not None and h is not None and lo is not None and c is not None
    if is_buy and lu is not None:
        one_line_up = ohlc_valid and (o == h == lo == c) and float(c) >= lu - _EPS
        return one_line_up or raw_price >= lu - _EPS
    if not is_buy and ld is not None:
        one_line_down = ohlc_valid and (o == h == lo == c) and float(c) <= ld + _EPS
        return one_line_down or raw_price <= ld + _EPS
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
    """Compute target entry lots under fixed_lots / margin_pct / notional_pct (FR-06)."""
    if dynamic_equity <= 0 or available_cash <= 0 or raw_price <= 0:
        return 0
    unit_notional = raw_price * float(spec.multiplier)
    unit_margin = unit_notional * float(spec.margin_ratio)
    if unit_margin <= 0:
        return 0

    mode = config.position_sizing_mode
    if mode == "fixed_lots":
        desired = max(0, int(config.fixed_lots))
    elif mode == "margin_pct":
        desired = math.floor(
            (dynamic_equity * float(config.margin_pct_per_trade)) / unit_margin
        )
    elif mode == "notional_pct":
        desired = math.floor(
            (dynamic_equity * float(config.notional_pct_per_trade)) / unit_notional
        )
    else:
        raise ValueError(f"Unsupported position_sizing_mode: {mode!r}")

    max_margin_budget = max(
        0.0, dynamic_equity * float(config.max_margin_ratio) - used_margin
    )
    cap_by_margin = math.floor(min(max_margin_budget, available_cash) / unit_margin)
    return max(0, min(desired, cap_by_margin))


def _build_mark_prices(
    account: FuturesAccount,
    prepared: PreparedFuturesData,
    trade_date: date,
    price_field: Literal["open", "close"],
    *,
    override_prices: Mapping[str, float] | None = None,
    fallback_marks: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """Build complete mark_prices for all held contracts for F5 apply_order (P0-1)."""
    marks: dict[str, float] = {}
    for sym, _side in account.positions:
        if sym in marks:
            continue
        if fallback_marks is not None:
            fm = fallback_marks.get(sym)
            if fm is not None and float(fm) > 0:
                marks[sym] = float(fm)
                continue
            # Minute mode: never leak daily close/open of trade_date for a contract
            # that has not yet had a minute bar today; use prior settlement if available.
            bar = prepared.raw_daily_bars.get((sym, trade_date))
            if bar is not None:
                pre_px = bar.get("pre_settlement")
                if pre_px is not None and float(pre_px) > 0:
                    marks[sym] = float(pre_px)
            continue
        bar = prepared.raw_daily_bars.get((sym, trade_date))
        if bar is not None:
            px = bar.get(price_field) or bar.get("close") or bar.get("open")
            if px is not None and float(px) > 0:
                marks[sym] = float(px)
    if override_prices:
        for k, v in override_prices.items():
            marks[k] = float(v)
    return marks


def _offset_flag_from_fill(fill: FillRecord) -> str:
    if fill.action in ("open_long", "open_short"):
        return "open"
    if fill.closed_yd_qty > 0 and fill.closed_today_qty > 0:
        return "close_mixed"
    if fill.closed_today_qty > 0:
        return "close_today"
    return "close_yesterday"


def _fill_slippage_cost(fill: FillRecord, spec: FuturesInstrument) -> float:
    return abs(fill.fill_price - fill.raw_price) * float(spec.multiplier) * fill.qty


def _record_fill_counters(
    counters: dict[str, Any], fill: FillRecord, spec: FuturesInstrument
) -> float:
    slip_cost = _fill_slippage_cost(fill, spec)
    counters["total_commission"] += fill.commission
    counters["close_today_fee"] += fill.close_today_fee_cost
    counters["total_slippage"] += slip_cost
    return slip_cost


def _make_close_trade_dict(
    *,
    fill: FillRecord,
    spec: FuturesInstrument,
    meta: _PositionMeta | None,
    exit_reason: FuturesExitReason,
    exit_time: str | None = None,
) -> dict[str, Any]:
    entry_price = meta.entry_price if meta is not None else fill.fill_price
    entry_date = meta.entry_date if meta is not None else fill.trade_date
    duration = meta.hold_days if meta is not None else 0
    sig_sym = meta.signal_symbol if meta is not None else None
    direction = 1.0 if fill.side == "long" else -1.0
    notional_entry = entry_price * float(spec.multiplier) * fill.qty
    pnl_pct = (
        direction * (fill.fill_price - entry_price) / entry_price
        if entry_price > 0
        else 0.0
    )
    slip_cost = _fill_slippage_cost(fill, spec)
    return {
        "symbol": fill.symbol,
        "contract_symbol": fill.symbol,
        "signal_symbol": sig_sym if sig_sym != fill.symbol else None,
        "side": fill.side,
        "lots": fill.qty,
        "shares": fill.qty,
        "offset_flag": _offset_flag_from_fill(fill),
        "entry_date": entry_date.isoformat(),
        "exit_date": exit_time or fill.trade_date.isoformat(),
        "entry_price": round(entry_price, 6),
        "exit_price": round(fill.fill_price, 6),
        "entry_value": round(notional_entry, 2),
        "exit_value": round(fill.fill_price * float(spec.multiplier) * fill.qty, 2),
        "pnl_pct": round(pnl_pct, 6),
        "pnl_amount": round(fill.realized_open_pnl - fill.commission, 2),
        "realized_pnl": round(fill.realized_open_pnl - fill.commission, 2),
        "commission": round(fill.commission, 4),
        "slippage": round(slip_cost, 4),
        "duration": duration,
        "exit_reason": exit_reason,
        "entry_score": meta.entry_score if meta is not None else None,
    }


def _expiry_close_date(
    expire_date: date | None,
    trading_dates: Sequence[date],
    days_before: int,
) -> date | None:
    if expire_date is None:
        return None
    if days_before <= 0:
        return expire_date
    prior = [d for d in trading_dates if d <= expire_date]
    if not prior:
        return expire_date
    idx = max(0, len(prior) - 1 - days_before)
    return prior[idx]


# ================================================================
# FuturesSimulator
# ================================================================


class FuturesSimulator:
    """Independent futures long/short margin simulator reusing F5 FuturesAccount."""

    def _close_position(
        self,
        *,
        account: FuturesAccount,
        prepared: PreparedFuturesData,
        sym: str,
        side: PositionSide,
        qty: int,
        raw_price: float,
        bar: Mapping[str, float | None],
        trade_date: date,
        mark_prices: Mapping[str, float],
        config,
        pos_meta: dict[tuple[str, PositionSide], _PositionMeta],
        trades: list[dict[str, Any]],
        counters: dict[str, Any],
        exit_reason: FuturesExitReason,
        check_limit: bool = True,
        allow_stale_mark: bool = False,
        exit_time: str | None = None,
    ) -> FillRecord | None:
        spec = prepared.specs[sym]
        action: OrderAction = "close_long" if side == "long" else "close_short"
        if check_limit and _is_limit_blocked(bar, spec, action, raw_price):
            counters["limit_reject_count"] += 1
            return None
        res = account.apply_order(
            symbol=sym,
            action=action,
            qty=qty,
            raw_price=raw_price,
            spec=spec,
            trade_date=trade_date,
            slippage_ticks=int(config.slippage_ticks),
            specs=prepared.specs,
            mark_prices=mark_prices,
            allow_stale_mark=allow_stale_mark,
        )
        if not res.accepted or not res.fills:
            return None
        fill = res.fills[0]
        _record_fill_counters(counters, fill, spec)
        meta = pos_meta.get((sym, side))
        trades.append(
            _make_close_trade_dict(
                fill=fill,
                spec=spec,
                meta=meta,
                exit_reason=exit_reason,
                exit_time=exit_time,
            )
        )
        if (sym, side) not in account.positions:
            pos_meta.pop((sym, side), None)
        return fill

    def _open_position(
        self,
        *,
        account: FuturesAccount,
        prepared: PreparedFuturesData,
        sym: str,
        signal_symbol: str,
        side: PositionSide,
        qty: int,
        raw_price: float,
        bar: Mapping[str, float | None],
        trade_date: date,
        mark_prices: Mapping[str, float],
        config,
        pos_meta: dict[tuple[str, PositionSide], _PositionMeta],
        counters: dict[str, Any],
        entry_score: float | None = None,
        check_limit: bool = True,
        allow_stale_mark: bool = False,
    ) -> FillRecord | None:
        if qty <= 0:
            return None
        spec = prepared.specs[sym]
        action: OrderAction = "open_long" if side == "long" else "open_short"
        if check_limit and _is_limit_blocked(bar, spec, action, raw_price):
            counters["limit_reject_count"] += 1
            return None
        marks = dict(mark_prices)
        marks[sym] = raw_price
        res = account.apply_order(
            symbol=sym,
            action=action,
            qty=qty,
            raw_price=raw_price,
            spec=spec,
            trade_date=trade_date,
            slippage_ticks=int(config.slippage_ticks),
            specs=prepared.specs,
            mark_prices=marks,
            allow_stale_mark=allow_stale_mark,
        )
        if not res.accepted or not res.fills:
            if res.rejection and res.rejection.reason == "INSUFFICIENT_MARGIN":
                counters["margin_reject_count"] += 1
            return None
        fill = res.fills[0]
        _record_fill_counters(counters, fill, spec)
        pos = account.positions.get((sym, side))
        existing_meta = pos_meta.get((sym, side))
        if existing_meta is None:
            pos_meta[(sym, side)] = _PositionMeta(
                signal_symbol=signal_symbol,
                entry_date=trade_date,
                entry_price=pos.open_avg_price if pos is not None else fill.fill_price,
                peak_price=fill.fill_price,
                hold_days=0,
                entry_score=entry_score,
            )
        else:
            if pos is not None:
                existing_meta.entry_price = pos.open_avg_price
        return fill

    def _execute_pending_force_close(
        self,
        *,
        account: FuturesAccount,
        prepared: PreparedFuturesData,
        trade_date: date,
        config,
        pos_meta: dict[tuple[str, PositionSide], _PositionMeta],
        trades: list[dict[str, Any]],
        counters: dict[str, Any],
        bars_override: Mapping[str, Mapping[str, float | None]] | None = None,
        fallback_marks: Mapping[str, float] | None = None,
        price_field: Literal["open", "close"] = "open",
        allow_stale_mark: bool = False,
        exit_time: str | None = None,
    ) -> tuple[bool, bool, bool]:
        """Execute pending force-close at next open after re-checking risk (P0-1).

        Returns ``(still_pending, did_force_fill, did_liquidate)``.
        """
        if not account.positions:
            return False, False, False

        def _get_bar(sym: str) -> Mapping[str, float | None] | None:
            if bars_override is not None:
                return bars_override.get(sym)
            return prepared.raw_daily_bars.get((sym, trade_date))

        override_marks: dict[str, float] = {}
        for sym, _side in account.positions:
            b = _get_bar(sym)
            if b is not None:
                px = b.get(price_field) or b.get("close") or b.get("open")
                if px is not None and float(px) > 0:
                    override_marks[sym] = float(px)

        marks = _build_mark_prices(
            account,
            prepared,
            trade_date,
            price_field,
            override_prices=override_marks,
            fallback_marks=fallback_marks,
        )
        risk = account.assess_risk(
            specs=prepared.specs,
            mark_prices=marks,
            allow_stale_mark=allow_stale_mark,
        )
        if not risk.is_force_close and not risk.is_bankrupt:
            return False, False, False

        did_fill = False
        if config.force_close_policy == "stop_on_liquidation":
            unpriced_remaining = False
            for sym, side in sorted(list(account.positions.keys())):
                pos = account.positions.get((sym, side))
                if pos is None or pos.total_qty <= 0:
                    continue
                b = _get_bar(sym)
                if b is None:
                    unpriced_remaining = True
                    continue
                px = b.get(price_field) or b.get("close") or b.get("open")
                if px is None or float(px) <= 0:
                    unpriced_remaining = True
                    continue
                fill = self._close_position(
                    account=account,
                    prepared=prepared,
                    sym=sym,
                    side=side,
                    qty=pos.total_qty,
                    raw_price=float(px),
                    bar=b,
                    trade_date=trade_date,
                    mark_prices=marks,
                    config=config,
                    pos_meta=pos_meta,
                    trades=trades,
                    counters=counters,
                    exit_reason="forced_liquidation",
                    check_limit=False,
                    allow_stale_mark=allow_stale_mark,
                    exit_time=exit_time,
                )
                if fill is not None:
                    did_fill = True
            if did_fill:
                counters["forced_liquidation_count"] += 1
            if unpriced_remaining and account.positions:
                return True, did_fill, False
            return False, did_fill, True

        # auto_reduce mode: call F5 plan_force_liquidation
        instructions = account.plan_force_liquidation(
            specs=prepared.specs,
            mark_prices=marks,
            target_ratio=float(config.warning_ratio),
            slippage_ticks=int(config.slippage_ticks),
            allow_stale_mark=allow_stale_mark,
        )
        if not instructions:
            return False, False, False

        still_blocked = False
        for inst in instructions:
            pos = account.positions.get((inst.symbol, inst.side))
            if pos is None or pos.total_qty <= 0:
                continue
            b = _get_bar(inst.symbol)
            if b is None:
                still_blocked = True
                continue
            px = b.get(price_field) or b.get("close") or b.get("open")
            if px is None or float(px) <= 0:
                still_blocked = True
                continue
            fill = self._close_position(
                account=account,
                prepared=prepared,
                sym=inst.symbol,
                side=inst.side,
                qty=min(inst.qty, pos.total_qty),
                raw_price=float(px),
                bar=b,
                trade_date=trade_date,
                mark_prices=marks,
                config=config,
                pos_meta=pos_meta,
                trades=trades,
                counters=counters,
                exit_reason="forced_liquidation",
                check_limit=True,
                allow_stale_mark=allow_stale_mark,
                exit_time=exit_time,
            )
            if fill is None:
                still_blocked = True
            else:
                did_fill = True

        if did_fill:
            counters["forced_liquidation_count"] += 1

        if still_blocked and account.positions:
            post_risk = account.assess_risk(
                specs=prepared.specs,
                mark_prices=marks,
                allow_stale_mark=allow_stale_mark,
            )
            return (
                bool(post_risk.is_force_close or post_risk.is_bankrupt),
                did_fill,
                False,
            )
        return False, did_fill, False

    def _process_rollovers_with_signal_merge(
        self,
        *,
        account: FuturesAccount,
        prepared: PreparedFuturesData,
        trade_date: date,
        price_field: Literal["open", "close"],
        day_signals: Mapping[str, dict[str, Any]],
        pos_meta: dict[tuple[str, PositionSide], _PositionMeta],
        pending_rollovers: dict[tuple[str, PositionSide], RolloverEvent],
        pending_roll_opens: dict[tuple[str, PositionSide], tuple[str, int]],
        config,
        trades: list[dict[str, Any]],
        counters: dict[str, Any],
        day_events: list[str],
        bars_override: Mapping[str, Mapping[str, float | None]] | None = None,
        fallback_marks: Mapping[str, float] | None = None,
        include_scheduled: bool = True,
        only_symbols: set[str] | None = None,
        allow_stale_mark: bool = False,
        exit_time: str | None = None,
    ) -> set[str]:
        """Handle rollover & same-day signal merge (FR-04). Returns consumed signal_symbols."""
        consumed: set[str] = set()

        def _get_bar(sym: str) -> Mapping[str, float | None] | None:
            if bars_override is not None:
                return bars_override.get(sym)
            return prepared.raw_daily_bars.get((sym, trade_date))

        # 1) Retry deferred new-leg opens from a prior day where to_symbol was limit-blocked
        for key in sorted(list(pending_roll_opens.keys())):
            to_sym, side = key
            if only_symbols is not None and to_sym not in only_symbols:
                continue
            sig_sym, desired_lots = pending_roll_opens[key]
            bar_to = _get_bar(to_sym)
            if bar_to is None:
                if bars_override is not None:
                    continue
                raise FuturesMissingDataError(
                    f"换月顺延新合约 {to_sym} 在 {trade_date.isoformat()} 缺少行情，无法补开",
                    _make_missing_data_report(
                        missing_daily_bars=[
                            {
                                "symbol": to_sym,
                                "missing_count": 1,
                                "missing_dates": [trade_date.isoformat()],
                                "date_ranges": [trade_date.isoformat()],
                            }
                        ]
                    ),
                )
            px_to = bar_to.get(price_field) or bar_to.get("close") or bar_to.get("open")
            if px_to is None or float(px_to) <= 0:
                continue
            marks = _build_mark_prices(
                account,
                prepared,
                trade_date,
                price_field,
                override_prices={to_sym: float(px_to)},
                fallback_marks=fallback_marks,
            )
            snap = account.snapshot(
                specs=prepared.specs,
                mark_prices=marks,
                allow_stale_mark=allow_stale_mark,
            )
            spec_to = prepared.specs[to_sym]
            unit_margin = float(px_to) * float(spec_to.multiplier) * float(spec_to.margin_ratio)
            max_lots = (
                math.floor(max(0.0, snap.available_cash) / unit_margin)
                if unit_margin > 0
                else 0
            )
            lots = min(desired_lots, max_lots)
            if lots <= 0:
                counters["margin_reject_count"] += 1
                pending_roll_opens.pop(key, None)
                continue
            fill_open = self._open_position(
                account=account,
                prepared=prepared,
                sym=to_sym,
                signal_symbol=sig_sym,
                side=side,
                qty=lots,
                raw_price=float(px_to),
                bar=bar_to,
                trade_date=trade_date,
                mark_prices=marks,
                config=config,
                pos_meta=pos_meta,
                counters=counters,
                allow_stale_mark=allow_stale_mark,
            )
            if fill_open is not None:
                counters["rollover_cost"] += fill_open.commission + _fill_slippage_cost(
                    fill_open, spec_to
                )
                pending_roll_opens.pop(key, None)
                if "rollover" not in day_events:
                    day_events.append("rollover")

        # 2) Collect today's scheduled rollover events + pending deferred rollovers
        work_items: list[tuple[str, PositionSide, RolloverEvent]] = []
        for (sym, side), ev in sorted(pending_rollovers.items()):
            if (sym, side) in account.positions and (
                only_symbols is None or sym in only_symbols
            ):
                work_items.append((sym, side, ev))
        if include_scheduled:
            for (sym, side) in sorted(list(account.positions.keys())):
                if only_symbols is not None and sym not in only_symbols:
                    continue
                meta = pos_meta.get((sym, side))
                if meta is None:
                    continue
                ev = prepared.rollover_events.get((meta.signal_symbol, trade_date))
                if ev is not None and ev.from_symbol == sym and (sym, side) not in pending_rollovers:
                    work_items.append((sym, side, ev))

        for sym, side, ev in work_items:
            pos = account.positions.get((sym, side))
            if pos is None or pos.total_qty <= 0:
                pending_rollovers.pop((sym, side), None)
                continue
            bar_from = _get_bar(ev.from_symbol)
            if bar_from is None:
                if bars_override is not None:
                    continue
                raise FuturesMissingDataError(
                    f"换月旧合约 {ev.from_symbol} 在 {trade_date.isoformat()} 缺少行情，无法执行移仓",
                    _make_missing_data_report(
                        missing_daily_bars=[
                            {
                                "symbol": ev.from_symbol,
                                "missing_count": 1,
                                "missing_dates": [trade_date.isoformat()],
                                "date_ranges": [trade_date.isoformat()],
                            }
                        ]
                    ),
                )
            px_from = (
                bar_from.get(price_field)
                or bar_from.get("close")
                or bar_from.get("open")
            )
            if px_from is None or float(px_from) <= 0:
                continue

            sig = day_signals.get(ev.main_symbol, {})
            has_same_exit = bool(
                sig.get("exit_long") if side == "long" else sig.get("exit_short")
            )
            has_reverse = bool(
                sig.get("entry_short") if side == "long" else sig.get("entry_long")
            )
            reverse_side: PositionSide = "short" if side == "long" else "long"
            old_qty = pos.total_qty

            override_marks = {ev.from_symbol: float(px_from)}
            bar_to = _get_bar(ev.to_symbol)
            px_to: float | None = None
            if bar_to is not None:
                raw_to = (
                    bar_to.get(price_field)
                    or bar_to.get("close")
                    or bar_to.get("open")
                )
                if raw_to is not None and float(raw_to) > 0:
                    px_to = float(raw_to)
                    override_marks[ev.to_symbol] = px_to

            marks = _build_mark_prices(
                account,
                prepared,
                trade_date,
                price_field,
                override_prices=override_marks,
                fallback_marks=fallback_marks,
            )

            # Branch (b): same-day exit without reverse -> close old only
            if has_same_exit and not has_reverse:
                fill_close = self._close_position(
                    account=account,
                    prepared=prepared,
                    sym=ev.from_symbol,
                    side=side,
                    qty=old_qty,
                    raw_price=float(px_from),
                    bar=bar_from,
                    trade_date=trade_date,
                    mark_prices=marks,
                    config=config,
                    pos_meta=pos_meta,
                    trades=trades,
                    counters=counters,
                    exit_reason="signal",
                    check_limit=True,
                    allow_stale_mark=allow_stale_mark,
                    exit_time=exit_time,
                )
                if fill_close is not None:
                    pending_rollovers.pop((sym, side), None)
                    consumed.add(ev.main_symbol)
                else:
                    pending_rollovers[(sym, side)] = ev
                continue

            # Branch (c): same-day reverse -> close old (reverse) + open reverse on to_symbol
            if has_reverse:
                fill_close = self._close_position(
                    account=account,
                    prepared=prepared,
                    sym=ev.from_symbol,
                    side=side,
                    qty=old_qty,
                    raw_price=float(px_from),
                    bar=bar_from,
                    trade_date=trade_date,
                    mark_prices=marks,
                    config=config,
                    pos_meta=pos_meta,
                    trades=trades,
                    counters=counters,
                    exit_reason="reverse",
                    check_limit=True,
                    allow_stale_mark=allow_stale_mark,
                    exit_time=exit_time,
                )
                if fill_close is None:
                    pending_rollovers[(sym, side)] = ev
                    continue
                pending_rollovers.pop((sym, side), None)
                consumed.add(ev.main_symbol)
                if bar_to is not None and px_to is not None:
                    snap = account.snapshot(
                        specs=prepared.specs,
                        mark_prices=marks,
                        allow_stale_mark=allow_stale_mark,
                    )
                    if not snap.risk.is_bankrupt:
                        lots = _calc_target_lots(
                            config=config,
                            spec=prepared.specs[ev.to_symbol],
                            raw_price=px_to,
                            dynamic_equity=snap.dynamic_equity,
                            used_margin=snap.used_margin,
                            available_cash=snap.available_cash,
                        )
                        if lots > 0:
                            self._open_position(
                                account=account,
                                prepared=prepared,
                                sym=ev.to_symbol,
                                signal_symbol=ev.main_symbol,
                                side=reverse_side,
                                qty=lots,
                                raw_price=px_to,
                                bar=bar_to,
                                trade_date=trade_date,
                                mark_prices=marks,
                                config=config,
                                pos_meta=pos_meta,
                                counters=counters,
                                entry_score=sig.get("score"),
                                allow_stale_mark=allow_stale_mark,
                            )
                        else:
                            counters["margin_reject_count"] += 1
                continue

            # Branch (a): standard rollover -> close old (rollover) + open same-side on to_symbol
            fill_close = self._close_position(
                account=account,
                prepared=prepared,
                sym=ev.from_symbol,
                side=side,
                qty=old_qty,
                raw_price=float(px_from),
                bar=bar_from,
                trade_date=trade_date,
                mark_prices=marks,
                config=config,
                pos_meta=pos_meta,
                trades=trades,
                counters=counters,
                exit_reason="rollover",
                check_limit=True,
                allow_stale_mark=allow_stale_mark,
                exit_time=exit_time,
            )
            if fill_close is None:
                pending_rollovers[(sym, side)] = ev
                continue

            pending_rollovers.pop((sym, side), None)
            counters["rollover_count"] += 1
            counters["rollover_cost"] += fill_close.commission + _fill_slippage_cost(
                fill_close, prepared.specs[ev.from_symbol]
            )
            if "rollover" not in day_events:
                day_events.append("rollover")

            if bar_to is None or px_to is None:
                raise FuturesMissingDataError(
                    f"换月新合约 {ev.to_symbol} 在 {trade_date.isoformat()} 缺少行情，无法完成移仓",
                    _make_missing_data_report(
                        missing_daily_bars=[
                            {
                                "symbol": ev.to_symbol,
                                "missing_count": 1,
                                "missing_dates": [trade_date.isoformat()],
                                "date_ranges": [trade_date.isoformat()],
                            }
                        ]
                    ),
                )
            snap = account.snapshot(
                specs=prepared.specs,
                mark_prices=marks,
                allow_stale_mark=allow_stale_mark,
            )
            spec_to = prepared.specs[ev.to_symbol]
            unit_margin = px_to * float(spec_to.multiplier) * float(spec_to.margin_ratio)
            max_lots = (
                math.floor(max(0.0, snap.available_cash) / unit_margin)
                if unit_margin > 0
                else 0
            )
            lots = min(old_qty, max_lots)
            if lots <= 0:
                counters["margin_reject_count"] += 1
                continue
            fill_open = self._open_position(
                account=account,
                prepared=prepared,
                sym=ev.to_symbol,
                signal_symbol=ev.main_symbol,
                side=side,
                qty=lots,
                raw_price=px_to,
                bar=bar_to,
                trade_date=trade_date,
                mark_prices=marks,
                config=config,
                pos_meta=pos_meta,
                counters=counters,
                allow_stale_mark=allow_stale_mark,
            )
            if fill_open is not None:
                counters["rollover_cost"] += fill_open.commission + _fill_slippage_cost(
                    fill_open, spec_to
                )
            else:
                # If new leg was limit-blocked, defer new-leg open to next trading day
                action_open: OrderAction = "open_long" if side == "long" else "open_short"
                if _is_limit_blocked(bar_to, spec_to, action_open, px_to):
                    pending_roll_opens[(ev.to_symbol, side)] = (ev.main_symbol, lots)

        return consumed

    def _execute_signals(
        self,
        *,
        account: FuturesAccount,
        prepared: PreparedFuturesData,
        trade_date: date,
        price_field: Literal["open", "close"],
        signals: Mapping[str, dict[str, Any]],
        pos_meta: dict[tuple[str, PositionSide], _PositionMeta],
        config,
        trades: list[dict[str, Any]],
        counters: dict[str, Any],
        expired_contracts: set[str],
        skip_symbols: set[str] | None = None,
        contract_map: Mapping[tuple[str, date], str] | None = None,
        bars_override: Mapping[str, Mapping[str, float | None]] | None = None,
        fallback_marks: Mapping[str, float] | None = None,
        allow_stale_mark: bool = False,
        exit_time: str | None = None,
    ) -> None:
        cmap = contract_map if contract_map is not None else prepared.active_contract
        skipped = skip_symbols or set()

        def _get_bar(sym: str) -> Mapping[str, float | None] | None:
            if bars_override is not None:
                return bars_override.get(sym)
            return prepared.raw_daily_bars.get((sym, trade_date))

        # Phase 1: Exits first (frees margin and respects net-position close-before-open)
        for sig_sym in sorted(signals.keys()):
            if sig_sym in skipped:
                continue
            sig = signals[sig_sym]
            contract = cmap.get((sig_sym, trade_date))
            if contract is None:
                continue
            bar = _get_bar(contract)
            if bar is None:
                continue
            px = bar.get(price_field) or bar.get("close") or bar.get("open")
            if px is None or float(px) <= 0:
                continue
            raw_px = float(px)
            marks = _build_mark_prices(
                account,
                prepared,
                trade_date,
                price_field,
                override_prices={contract: raw_px},
                fallback_marks=fallback_marks,
            )

            # Close long on exit_long or reverse (entry_short)
            long_pos = account.positions.get((contract, "long"))
            if long_pos is not None and (sig.get("exit_long") or sig.get("entry_short")):
                reason: FuturesExitReason = (
                    "reverse" if sig.get("entry_short") else "signal"
                )
                self._close_position(
                    account=account,
                    prepared=prepared,
                    sym=contract,
                    side="long",
                    qty=long_pos.total_qty,
                    raw_price=raw_px,
                    bar=bar,
                    trade_date=trade_date,
                    mark_prices=marks,
                    config=config,
                    pos_meta=pos_meta,
                    trades=trades,
                    counters=counters,
                    exit_reason=reason,
                    check_limit=True,
                    allow_stale_mark=allow_stale_mark,
                    exit_time=exit_time,
                )

            # Close short on exit_short or reverse (entry_long)
            short_pos = account.positions.get((contract, "short"))
            if short_pos is not None and (sig.get("exit_short") or sig.get("entry_long")):
                reason = "reverse" if sig.get("entry_long") else "signal"
                self._close_position(
                    account=account,
                    prepared=prepared,
                    sym=contract,
                    side="short",
                    qty=short_pos.total_qty,
                    raw_price=raw_px,
                    bar=bar,
                    trade_date=trade_date,
                    mark_prices=marks,
                    config=config,
                    pos_meta=pos_meta,
                    trades=trades,
                    counters=counters,
                    exit_reason=reason,
                    check_limit=True,
                    allow_stale_mark=allow_stale_mark,
                    exit_time=exit_time,
                )

        # Phase 2: Entries sorted deterministically by (-score, signal_symbol)
        entry_candidates: list[tuple[float, str, PositionSide, str]] = []
        for sig_sym, sig in signals.items():
            if sig_sym in skipped:
                continue
            contract = cmap.get((sig_sym, trade_date))
            if contract is None or contract in expired_contracts:
                continue
            score = float(sig.get("score") or 0.0)
            if sig.get("entry_long") and not sig.get("entry_short"):
                if (contract, "long") not in account.positions and (
                    contract,
                    "short",
                ) not in account.positions:
                    entry_candidates.append((-score, sig_sym, "long", contract))
            elif (
                sig.get("entry_short")
                and not sig.get("entry_long")
                and (contract, "short") not in account.positions
                and (contract, "long") not in account.positions
            ):
                entry_candidates.append((-score, sig_sym, "short", contract))

        entry_candidates.sort(key=lambda x: (x[0], x[1]))
        max_pos = max(1, int(getattr(config, "max_positions", 10) or 10))
        for neg_score, sig_sym, side, contract in entry_candidates:
            if len(account.positions) >= max_pos:
                break
            bar = _get_bar(contract)
            if bar is None:
                continue
            px = bar.get(price_field) or bar.get("close") or bar.get("open")
            if px is None or float(px) <= 0:
                continue
            raw_px = float(px)
            marks = _build_mark_prices(
                account,
                prepared,
                trade_date,
                price_field,
                override_prices={contract: raw_px},
                fallback_marks=fallback_marks,
            )
            snap = account.snapshot(
                specs=prepared.specs,
                mark_prices=marks,
                allow_stale_mark=allow_stale_mark,
            )
            if snap.risk.is_bankrupt:
                break
            spec = prepared.specs[contract]
            lots = _calc_target_lots(
                config=config,
                spec=spec,
                raw_price=raw_px,
                dynamic_equity=snap.dynamic_equity,
                used_margin=snap.used_margin,
                available_cash=snap.available_cash,
            )
            if lots <= 0:
                counters["margin_reject_count"] += 1
                continue
            self._open_position(
                account=account,
                prepared=prepared,
                sym=contract,
                signal_symbol=sig_sym,
                side=side,
                qty=lots,
                raw_price=raw_px,
                bar=bar,
                trade_date=trade_date,
                mark_prices=marks,
                config=config,
                pos_meta=pos_meta,
                counters=counters,
                entry_score=-neg_score,
                check_limit=True,
                allow_stale_mark=allow_stale_mark,
            )

    def _check_intraday_stops(
        self,
        *,
        account: FuturesAccount,
        prepared: PreparedFuturesData,
        trade_date: date,
        pos_meta: dict[tuple[str, PositionSide], _PositionMeta],
        config,
        stop_loss: float | None,
        take_profit: float | None,
        trailing_activate: float | None,
        trailing_drawdown: float | None,
        trades: list[dict[str, Any]],
        counters: dict[str, Any],
        bars_override: Mapping[str, Mapping[str, float | None]] | None = None,
        fallback_marks: Mapping[str, float] | None = None,
        allow_stale_mark: bool = False,
        exit_time: str | None = None,
    ) -> None:
        """Underlying raw-price stop-loss / take-profit / trailing stop (FR-05)."""
        if not account.positions:
            return
        sl_pct = abs(float(stop_loss)) if stop_loss is not None else 0.0
        tp_pct = float(take_profit) if take_profit is not None else 0.0
        if (
            sl_pct <= 0.0
            and tp_pct <= 0.0
            and (trailing_activate is None or trailing_drawdown is None)
        ):
            return

        for sym, side in sorted(list(account.positions.keys())):
            pos = account.positions.get((sym, side))
            meta = pos_meta.get((sym, side))
            if pos is None or meta is None or pos.total_qty <= 0:
                continue
            bar = (
                bars_override.get(sym)
                if bars_override is not None
                else prepared.raw_daily_bars.get((sym, trade_date))
            )
            if bar is None:
                continue
            o, h, lo, c = (
                bar.get("open"),
                bar.get("high"),
                bar.get("low"),
                bar.get("close"),
            )
            if o is None or h is None or lo is None or c is None:
                continue
            o_f, h_f, lo_f = float(o), float(h), float(lo)
            entry_p = meta.entry_price
            if entry_p <= 0:
                continue

            trigger_reason: FuturesExitReason | None = None
            trigger_price: float | None = None

            if side == "long":
                meta.peak_price = max(meta.peak_price, h_f)
                # Conservative: check stop_loss first
                if sl_pct > 0.0:
                    sl_p = entry_p * (1.0 - sl_pct)
                    if lo_f <= sl_p + _EPS:
                        trigger_reason = "stop_loss"
                        trigger_price = min(o_f, sl_p)
                if (
                    trigger_reason is None
                    and trailing_activate is not None
                    and trailing_drawdown is not None
                    and trailing_drawdown > 0
                    and meta.peak_price >= entry_p * (1.0 + float(trailing_activate)) - _EPS
                ):
                    tr_p = meta.peak_price * (1.0 - float(trailing_drawdown))
                    if lo_f <= tr_p + _EPS:
                        trigger_reason = "take_profit"
                        trigger_price = min(o_f, tr_p)
                if trigger_reason is None and tp_pct > 0.0:
                    tp_p = entry_p * (1.0 + tp_pct)
                    if h_f >= tp_p - _EPS:
                        trigger_reason = "take_profit"
                        trigger_price = max(o_f, tp_p)
            else:
                # Short position: price rising -> stop_loss, price falling -> take_profit
                meta.peak_price = min(meta.peak_price, lo_f)
                if sl_pct > 0.0:
                    sl_p = entry_p * (1.0 + sl_pct)
                    if h_f >= sl_p - _EPS:
                        trigger_reason = "stop_loss"
                        trigger_price = max(o_f, sl_p)
                if (
                    trigger_reason is None
                    and trailing_activate is not None
                    and trailing_drawdown is not None
                    and trailing_drawdown > 0
                    and meta.peak_price <= entry_p * (1.0 - float(trailing_activate)) + _EPS
                ):
                    tr_p = meta.peak_price * (1.0 + float(trailing_drawdown))
                    if h_f >= tr_p - _EPS:
                        trigger_reason = "take_profit"
                        trigger_price = max(o_f, tr_p)
                if trigger_reason is None and tp_pct > 0.0:
                    tp_p = entry_p * (1.0 - tp_pct)
                    if lo_f <= tp_p + _EPS:
                        trigger_reason = "take_profit"
                        trigger_price = min(o_f, tp_p)

            if trigger_reason is not None and trigger_price is not None and trigger_price > 0:
                marks = _build_mark_prices(
                    account,
                    prepared,
                    trade_date,
                    "open",
                    override_prices={sym: trigger_price},
                    fallback_marks=fallback_marks,
                )
                self._close_position(
                    account=account,
                    prepared=prepared,
                    sym=sym,
                    side=side,
                    qty=pos.total_qty,
                    raw_price=trigger_price,
                    bar=bar,
                    trade_date=trade_date,
                    mark_prices=marks,
                    config=config,
                    pos_meta=pos_meta,
                    trades=trades,
                    counters=counters,
                    exit_reason=trigger_reason,
                    check_limit=True,
                    allow_stale_mark=allow_stale_mark,
                    exit_time=exit_time,
                )

    def _check_contract_expiry_and_max_hold(
        self,
        *,
        account: FuturesAccount,
        prepared: PreparedFuturesData,
        trade_date: date,
        pos_meta: dict[tuple[str, PositionSide], _PositionMeta],
        config,
        max_hold_days: int | None,
        trades: list[dict[str, Any]],
        counters: dict[str, Any],
        expired_contracts: set[str],
        bars_override: Mapping[str, Mapping[str, float | None]] | None = None,
        fallback_marks: Mapping[str, float] | None = None,
        allow_stale_mark: bool = False,
        exit_time: str | None = None,
    ) -> None:
        # Mark any concrete delivery contracts whose expiry close date <= trade_date
        for sym in prepared.target_symbols:
            if sym in prepared.main_symbols:
                continue
            spec = prepared.specs.get(sym)
            if spec is not None and spec.expire_date is not None:
                close_dt = _expiry_close_date(
                    spec.expire_date,
                    prepared.trading_dates,
                    int(config.expiry_close_days_before),
                )
                if close_dt is not None and trade_date >= close_dt:
                    expired_contracts.add(sym)

        for sym, side in sorted(list(account.positions.keys())):
            pos = account.positions.get((sym, side))
            meta = pos_meta.get((sym, side))
            if pos is None or meta is None or pos.total_qty <= 0:
                continue
            reason: FuturesExitReason | None = None
            if sym in expired_contracts and meta.signal_symbol not in prepared.main_symbols:
                reason = "contract_expiry"
            elif max_hold_days is not None and max_hold_days > 0 and (meta.hold_days + 1) >= max_hold_days:
                reason = "max_hold_days"
            if reason is None:
                continue
            bar = (
                bars_override.get(sym)
                if bars_override is not None
                else prepared.raw_daily_bars.get((sym, trade_date))
            )
            if bar is None:
                continue
            px = bar.get("close") or bar.get("open")
            if px is None or float(px) <= 0:
                continue
            marks = _build_mark_prices(
                account,
                prepared,
                trade_date,
                "close",
                override_prices={sym: float(px)},
                fallback_marks=fallback_marks,
            )
            self._close_position(
                account=account,
                prepared=prepared,
                sym=sym,
                side=side,
                qty=pos.total_qty,
                raw_price=float(px),
                bar=bar,
                trade_date=trade_date,
                mark_prices=marks,
                config=config,
                pos_meta=pos_meta,
                trades=trades,
                counters=counters,
                exit_reason=reason,
                check_limit=(reason != "contract_expiry"),
                allow_stale_mark=allow_stale_mark,
                exit_time=exit_time,
            )

    def _settle_and_record_day(
        self,
        account: FuturesAccount,
        prepared: PreparedFuturesData,
        t: date,
        equity_curve: list[dict[str, Any]],
        counters: dict[str, Any],
        day_events: list[str],
    ):
        """Invoke F5 settle_day(trade_date=t, specs=..., prices=...) directly (P0-1)."""
        prices: dict[str, SettlementPriceInput] = {}
        for sym in sorted({k[0] for k in account.positions}):
            bar = prepared.raw_daily_bars.get((sym, t))
            if bar is None:
                raise FuturesMissingDataError(
                    f"持仓合约 {sym} 在 {t.isoformat()} 缺少日K行情，无法执行日终盯市",
                    _make_missing_data_report(
                        missing_daily_bars=[
                            {
                                "symbol": sym,
                                "missing_count": 1,
                                "missing_dates": [t.isoformat()],
                                "date_ranges": [t.isoformat()],
                            }
                        ]
                    ),
                )
            prices[sym] = SettlementPriceInput(
                settlement_price=bar.get("settlement_price"),
                close=bar.get("close"),
            )
        res = account.settle_day(trade_date=t, specs=prepared.specs, prices=prices)
        has_fallback = any(b == "close_fallback" for b in res.mark_basis.values())
        if has_fallback:
            counters["close_fallback_days"] += 1
        equity_curve.append(
            {
                "date": t.isoformat(),
                "value": round(res.settled_balance, 2),
                "margin_used": round(res.used_margin, 2),
                "available_cash": round(res.available_cash, 2),
                "risk_ratio": round(res.risk.risk_ratio, 6),
                "daily_mtm_pnl": round(res.total_mtm_pnl_today, 2),
                "cumulative_open_pnl": round(res.open_unrealized_pnl, 2),
                "mark_basis": "close_fallback" if has_fallback else "settlement",
                "events": list(day_events),
            }
        )
        return res

    def _build_output(
        self,
        *,
        config,
        equity_curve: list[dict[str, Any]],
        trades: list[dict[str, Any]],
        counters: dict[str, Any],
        liquidated: bool,
        liquidation_date: date | None,
        include_monte_carlo: bool = True,
    ) -> dict[str, Any]:
        equity_values = [float(p["value"]) for p in equity_curve]
        risk_ratios = [float(p["risk_ratio"]) for p in equity_curve]
        exposure_values = [
            min(1.0, max(0.0, float(p["risk_ratio"]))) for p in equity_curve
        ]
        # Safe equity series for stats_v2 when account went <= 0 on liquidation
        safe_equity = [max(v, 1e-6) for v in equity_values]
        trade_records = [
            TradeRecord(
                symbol=str(tr["symbol"]),
                entry_date=str(tr["entry_date"]),
                exit_date=str(tr["exit_date"]),
                entry_price=float(tr["entry_price"]),
                exit_price=float(tr["exit_price"]),
                pnl_pct=float(tr["pnl_pct"]),
                duration=int(tr["duration"]),
                exit_reason=str(tr["exit_reason"]),
                lots=int(tr["lots"]),
                pnl_amount=float(tr["realized_pnl"]),
            )
            for tr in trades
        ]
        stats = LegacySimulator._calc_portfolio_stats_from_values(
            safe_equity,
            exposure_values,
            trade_records,
            float(config.initial_capital),
            include_monte_carlo=include_monte_carlo,
        )
        # Preserve true final equity / total return if bankrupt (<= 0)
        if equity_values and equity_values[-1] <= 0:
            final_eq = equity_values[-1]
            stats["final_equity"] = round(final_eq, 2)
            stats["total_return"] = round(
                final_eq / float(config.initial_capital) - 1.0, 4
            )

        # Drawdown curve
        drawdown_curve: list[dict[str, Any]] = []
        peak = float(config.initial_capital)
        for p in equity_curve:
            v = float(p["value"])
            peak = max(peak, v)
            dd = (v / peak - 1.0) if peak > 0 else -1.0
            drawdown_curve.append({"date": p["date"], "drawdown": round(dd, 6)})

        # Long / short breakdown
        long_trs = [t for t in trades if t["side"] == "long"]
        short_trs = [t for t in trades if t["side"] == "short"]
        long_pnl = sum(float(t["realized_pnl"]) for t in long_trs)
        short_pnl = sum(float(t["realized_pnl"]) for t in short_trs)
        long_wins = sum(1 for t in long_trs if float(t["realized_pnl"]) > 0)
        short_wins = sum(1 for t in short_trs if float(t["realized_pnl"]) > 0)

        total_comm = float(counters["total_commission"])
        close_today_fee = float(counters["close_today_fee"])
        futures_metrics = {
            "max_risk_ratio": round(max(risk_ratios) if risk_ratios else 0.0, 6),
            "avg_margin_ratio": round(
                (sum(risk_ratios) / len(risk_ratios)) if risk_ratios else 0.0, 6
            ),
            "forced_liquidation_count": int(counters["forced_liquidation_count"]),
            "liquidated": bool(liquidated),
            "liquidation_date": liquidation_date.isoformat()
            if liquidation_date is not None
            else None,
            "long_pnl": round(long_pnl, 2),
            "long_trades": len(long_trs),
            "long_win_rate": round(long_wins / len(long_trs), 4) if long_trs else 0.0,
            "short_pnl": round(short_pnl, 2),
            "short_trades": len(short_trs),
            "short_win_rate": (
                round(short_wins / len(short_trs), 4) if short_trs else 0.0
            ),
            "rollover_count": int(counters["rollover_count"]),
            "rollover_cost": round(float(counters["rollover_cost"]), 2),
            "close_today_fee": round(close_today_fee, 4),
            "close_today_fee_ratio": (
                round(close_today_fee / total_comm, 4) if total_comm > 0 else 0.0
            ),
            "total_commission": round(total_comm, 4),
            "total_slippage": round(float(counters["total_slippage"]), 4),
            "close_fallback_days": int(counters["close_fallback_days"]),
            "limit_reject_count": int(counters["limit_reject_count"]),
            "margin_reject_count": int(counters["margin_reject_count"]),
        }

        # Per-symbol stats summary
        by_sym: dict[str, list[dict[str, Any]]] = {}
        for tr in trades:
            by_sym.setdefault(str(tr["symbol"]), []).append(tr)
        per_symbol_stats = []
        for sym in sorted(by_sym):
            trs = by_sym[sym]
            n = len(trs)
            wins = sum(1 for t in trs if float(t["realized_pnl"]) > 0)
            total_pnl = sum(float(t["realized_pnl"]) for t in trs)
            avg_pnl_pct = sum(float(t["pnl_pct"]) for t in trs) / n if n else 0.0
            per_symbol_stats.append(
                {
                    "symbol": sym,
                    "n_trades": n,
                    "win_rate": round(wins / n, 4) if n else 0.0,
                    "avg_pnl": round(avg_pnl_pct, 4),
                    "total_pnl": round(total_pnl, 2),
                }
            )

        return {
            "stats": stats,
            "equity_curve": equity_curve,
            "drawdown_curve": drawdown_curve,
            "trades": trades,
            "per_symbol_stats": per_symbol_stats,
            "futures_metrics": futures_metrics,
        }

    # ----------------------------------------------------------------
    # Daily Simulation Loop
    # ----------------------------------------------------------------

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
        progress_cb: Callable[[dict], None] | None = None,
        cancel_event=None,
        include_monte_carlo: bool = True,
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
        pending_roll_opens: dict[tuple[str, PositionSide], tuple[str, int]] = {}
        expired_contracts: set[str] = set()
        liquidated = False
        liquidation_date: date | None = None

        counters: dict[str, Any] = {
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
        total_days = len(dates)
        for idx, t in enumerate(dates):
            if cancel_event is not None and cancel_event.is_set():
                return {"error": "cancelled"}

            day_events: list[str] = []

            # 1) Execute T-1 pending force close at T open after re-checking risk
            if pending_force_close:
                pending_force_close, did_force_fill, did_liquidate = (
                    self._execute_pending_force_close(
                        account=account,
                        prepared=prepared,
                        trade_date=t,
                        config=config,
                        pos_meta=pos_meta,
                        trades=trades,
                        counters=counters,
                    )
                )
                if did_force_fill:
                    day_events.append("forced_liquidation")
                if did_liquidate:
                    self._settle_and_record_day(
                        account, prepared, t, equity_curve, counters, day_events
                    )
                    liquidated = True
                    liquidation_date = t
                    break

            # 2) Open phase: open_t+1 signals come from T-1; roll_open + signal merge
            open_signals = (
                signals_by_date.get(dates[idx - 1], {})
                if (idx > 0 and config.entry_fill == "open_t+1")
                else {}
            )
            consumed_open: set[str] = set()
            if (
                config.roll_timing == "roll_open"
                or pending_rollovers
                or pending_roll_opens
            ):
                consumed_open = self._process_rollovers_with_signal_merge(
                    account=account,
                    prepared=prepared,
                    trade_date=t,
                    price_field="open",
                    day_signals=open_signals,
                    pos_meta=pos_meta,
                    pending_rollovers=pending_rollovers,
                    pending_roll_opens=pending_roll_opens,
                    config=config,
                    trades=trades,
                    counters=counters,
                    day_events=day_events,
                    include_scheduled=(config.roll_timing == "roll_open"),
                )
            if config.entry_fill == "open_t+1" and open_signals:
                self._execute_signals(
                    account=account,
                    prepared=prepared,
                    trade_date=t,
                    price_field="open",
                    signals=open_signals,
                    pos_meta=pos_meta,
                    config=config,
                    trades=trades,
                    counters=counters,
                    expired_contracts=expired_contracts,
                    skip_symbols=consumed_open,
                    contract_map=prepared.open_contract,
                )

            # 3) Intraday stops (underlying raw price)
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

            # 4) Close phase: expiry + max_hold_days + roll_close + close_t signals
            self._check_contract_expiry_and_max_hold(
                account=account,
                prepared=prepared,
                trade_date=t,
                pos_meta=pos_meta,
                config=config,
                max_hold_days=max_hold_days,
                trades=trades,
                counters=counters,
                expired_contracts=expired_contracts,
            )
            close_signals = (
                signals_by_date.get(t, {}) if config.entry_fill == "close_t" else {}
            )
            consumed_close: set[str] = set()
            if config.roll_timing == "roll_close":
                consumed_close = self._process_rollovers_with_signal_merge(
                    account=account,
                    prepared=prepared,
                    trade_date=t,
                    price_field="close",
                    day_signals=close_signals,
                    pos_meta=pos_meta,
                    pending_rollovers=pending_rollovers,
                    pending_roll_opens=pending_roll_opens,
                    config=config,
                    trades=trades,
                    counters=counters,
                    day_events=day_events,
                )
            if config.entry_fill == "close_t" and close_signals:
                self._execute_signals(
                    account=account,
                    prepared=prepared,
                    trade_date=t,
                    price_field="close",
                    signals=close_signals,
                    pos_meta=pos_meta,
                    config=config,
                    trades=trades,
                    counters=counters,
                    expired_contracts=expired_contracts,
                    skip_symbols=consumed_close,
                    contract_map=prepared.active_contract,
                )

            # 5) End-of-day MTM settlement via F5 settle_day
            settle_res = self._settle_and_record_day(
                account, prepared, t, equity_curve, counters, day_events
            )
            if settle_res.risk.is_force_close or settle_res.risk.is_bankrupt:
                if idx == total_days - 1:
                    if (
                        config.force_close_policy == "stop_on_liquidation"
                        or settle_res.risk.is_bankrupt
                    ):
                        liquidated = True
                        liquidation_date = t
                else:
                    pending_force_close = True

            for meta in pos_meta.values():
                meta.hold_days += 1

            if progress_cb is not None and (idx % 20 == 0 or idx == total_days - 1):
                progress_cb(
                    {
                        "day": idx + 1,
                        "total": total_days,
                        "date": t.isoformat(),
                        "equity": round(settle_res.settled_balance, 2),
                    }
                )

        return self._build_output(
            config=config,
            equity_curve=equity_curve,
            trades=trades,
            counters=counters,
            liquidated=liquidated,
            liquidation_date=liquidation_date,
            include_monte_carlo=include_monte_carlo,
        )

    # ----------------------------------------------------------------
    # Minute Simulation Loop (minute_filter & minute_fill)
    # ----------------------------------------------------------------

    def run_minute(
        self,
        repo,
        prepared: PreparedFuturesData,
        signal_panel: pl.DataFrame,
        signals_by_date: dict[date, dict[str, dict[str, Any]]],
        strategy,
        config,
        *,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        trailing_activate: float | None = None,
        trailing_drawdown: float | None = None,
        max_hold_days: int | None = None,
        progress_cb: Callable[[dict], None] | None = None,
        cancel_event=None,
        include_monte_carlo: bool = True,
    ) -> dict[str, Any]:
        """Futures minute replay preserving Beijing wall-clock night sessions (FR-10, BR-07)."""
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
        pending_roll_opens: dict[tuple[str, PositionSide], tuple[str, int]] = {}
        expired_contracts: set[str] = set()
        liquidated = False
        liquidation_date: date | None = None

        counters: dict[str, Any] = {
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

        is_minute_filter = getattr(strategy, "execution_backend", None) == "minute_filter"
        minute_fn = getattr(strategy, "filter_minute_history_fn", None)
        params = _merge_strategy_params(strategy, config.params)
        overrides = config.overrides or {}
        accepts_daily = False
        if minute_fn is not None:
            sig = inspect.signature(minute_fn)
            accepts_daily = "daily" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD
                for p in sig.parameters.values()
            )

        dates = prepared.trading_dates
        total_days = len(dates)
        last_target_pos_by_sym: dict[str, int] = {}

        for idx, t in enumerate(dates):
            if cancel_event is not None and cancel_event.is_set():
                return {"error": "cancelled"}

            day_events: list[str] = []
            # Union of active contracts, open contracts, and any currently held contracts (P0-2)
            load_syms: set[str] = {k[0] for k in account.positions}
            for s in prepared.target_symbols:
                ac = prepared.active_contract.get((s, t))
                oc = prepared.open_contract.get((s, t))
                if ac:
                    load_syms.add(ac)
                if oc:
                    load_syms.add(oc)
                ev = prepared.rollover_events.get((s, t))
                if ev is not None:
                    load_syms.add(ev.from_symbol)
                    load_syms.add(ev.to_symbol)

            mdf = repo.get_futures_minute(
                trading_date=t,
                symbols=sorted(load_syms),
                period=prepared.minute_period,
            )
            if mdf.is_empty():
                raise FuturesMissingDataError(
                    f"交易日 {t.isoformat()} 缺少期货分钟数据",
                    _make_missing_data_report(
                        missing_minute_bars=[
                            {
                                "symbol": sym,
                                "missing_count": 1,
                                "missing_trading_dates": [t.isoformat()],
                                "date_ranges": [t.isoformat()],
                            }
                            for sym in sorted(load_syms)
                        ]
                    ),
                )

            # Build minute-level signals for minute_filter strategies
            minute_signals_by_dt: dict[datetime, dict[str, dict[str, Any]]] = {}
            if is_minute_filter and minute_fn is not None:
                daily_win = (
                    signal_panel.filter(pl.col("date") < t)
                    if not signal_panel.is_empty()
                    else signal_panel
                )
                # Map real active contract -> signal_symbol (888 main) so minute_filter aligns
                # with daily_win and excludes old rollover leg from polluting the signal panel.
                contract_to_sig: dict[str, str] = {}
                for s in prepared.target_symbols:
                    c_sym = prepared.active_contract.get((s, t))
                    if c_sym:
                        contract_to_sig[c_sym] = s
                mapped_mdf = (
                    mdf.filter(pl.col("symbol").is_in(list(contract_to_sig.keys())))
                    .with_columns(
                        pl.col("symbol")
                        .replace_strict(contract_to_sig, default=pl.col("symbol"))
                        .alias("symbol")
                    )
                    .sort(["symbol", "datetime"])
                )
                if accepts_daily:
                    res_m = minute_fn(mapped_mdf, params, daily=daily_win)
                else:
                    res_m = minute_fn(mapped_mdf, params)
                if (
                    not any(c in res_m.columns for c in FOUR_WAY_SIGNAL_COLS)
                    and "target_position" in res_m.columns
                ):
                    res_m = res_m.sort(["symbol", "datetime"])
                    shifted = (
                        pl.col("target_position")
                        .cast(pl.Int8)
                        .shift(1)
                        .over("symbol")
                    )
                    if last_target_pos_by_sym:
                        prev_seed = pl.col("symbol").replace_strict(
                            last_target_pos_by_sym,
                            default=0,
                            return_dtype=pl.Int8,
                        )
                        prev_expr = shifted.fill_null(prev_seed)
                    else:
                        prev_expr = shifted
                    res_m = res_m.with_columns(prev_expr.alias("prev_target_position"))
                    for row in (
                        res_m.group_by("symbol")
                        .agg(pl.col("target_position").cast(pl.Int8).last().alias("last_tp"))
                        .iter_rows(named=True)
                    ):
                        if row["last_tp"] is not None:
                            last_target_pos_by_sym[str(row["symbol"]).strip().upper()] = int(
                                row["last_tp"]
                            )
                    res_m = derive_four_way_from_target_position(res_m)
                res_m, _ = normalize_futures_signals(
                    res_m,
                    strategy_id=str(strategy.meta.get("id") or config.strategy_id),
                    entry_long_signals=_effective_signal_list(
                        overrides,
                        "entry_long_signals",
                        getattr(strategy, "entry_long_signals", None),
                    ),
                    exit_long_signals=_effective_signal_list(
                        overrides,
                        "exit_long_signals",
                        getattr(strategy, "exit_long_signals", None),
                    ),
                    entry_short_signals=_effective_signal_list(
                        overrides,
                        "entry_short_signals",
                        getattr(strategy, "entry_short_signals", None),
                    ),
                    exit_short_signals=_effective_signal_list(
                        overrides,
                        "exit_short_signals",
                        getattr(strategy, "exit_short_signals", None),
                    ),
                    legacy_entry_signals=_effective_signal_list(
                        overrides,
                        "entry_signals",
                        getattr(strategy, "entry_signals", None),
                    ),
                    legacy_exit_signals=_effective_signal_list(
                        overrides,
                        "exit_signals",
                        getattr(strategy, "exit_signals", None),
                    ),
                )
                sig_mask = (
                    pl.col("signal_entry_long")
                    | pl.col("signal_exit_long")
                    | pl.col("signal_entry_short")
                    | pl.col("signal_exit_short")
                )
                for row in (
                    res_m.filter(sig_mask)
                    .select(
                        [
                            "datetime",
                            "symbol",
                            "signal_entry_long",
                            "signal_exit_long",
                            "signal_entry_short",
                            "signal_exit_short",
                        ]
                    )
                    .iter_rows(named=True)
                ):
                    dt_val = row["datetime"]
                    sym_val = str(row["symbol"]).strip().upper()
                    minute_signals_by_dt.setdefault(dt_val, {})[sym_val] = {
                        "entry_long": bool(row["signal_entry_long"]),
                        "exit_long": bool(row["signal_exit_long"]),
                        "entry_short": bool(row["signal_entry_short"]),
                        "exit_short": bool(row["signal_exit_short"]),
                        "score": 0.0,
                    }

            # Group raw minute bars by Beijing wall-clock naive datetime ascending
            # (21:00-23:59 -> 00:00-02:30 -> 09:00-15:15, never applying +8h!)
            bars_by_dt: dict[datetime, dict[str, dict[str, float | None]]] = {}
            for row in mdf.sort(["datetime", "symbol"]).iter_rows(named=True):
                dt_val = row["datetime"]
                sym_val = str(row["symbol"]).strip().upper()
                daily_ref = prepared.raw_daily_bars.get((sym_val, t)) or {}
                bars_by_dt.setdefault(dt_val, {})[sym_val] = {
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]) if row.get("volume") is not None else 0.0,
                    "pre_settlement": daily_ref.get("pre_settlement"),
                    "limit_up_price": daily_ref.get("limit_up_price"),
                    "limit_down_price": daily_ref.get("limit_down_price"),
                }

            sorted_dts = sorted(bars_by_dt.keys())
            if not sorted_dts:
                continue

            first_dt_by_sym: dict[str, datetime] = {}
            last_dt_by_sym: dict[str, datetime] = {}
            for dt_k in sorted_dts:
                for sym_k in bars_by_dt[dt_k]:
                    if sym_k not in first_dt_by_sym:
                        first_dt_by_sym[sym_k] = dt_k
                    last_dt_by_sym[sym_k] = dt_k

            open_signals = (
                signals_by_date.get(dates[idx - 1], {})
                if (not is_minute_filter and idx > 0 and config.entry_fill == "open_t+1")
                else {}
            )
            close_signals_all = (
                signals_by_date.get(t, {})
                if (not is_minute_filter and config.entry_fill == "close_t")
                else {}
            )
            pending_min_signals: dict[str, dict[str, Any]] = {}
            pending_min_force_close = False
            latest_marks: dict[str, float] = {}
            did_liquidate_today = False

            for m_idx, dt_val in enumerate(sorted_dts):
                cur_bars = bars_by_dt[dt_val]
                dt_str = dt_val.isoformat(sep=" ")
                for sym_k, b_val in cur_bars.items():
                    if b_val.get("open") is not None:
                        latest_marks[sym_k] = float(b_val["open"])

                opening_syms = {
                    sym_k for sym_k in cur_bars if first_dt_by_sym.get(sym_k) == dt_val
                }
                closing_syms = {
                    sym_k for sym_k in cur_bars if last_dt_by_sym.get(sym_k) == dt_val
                }

                # T-1 pending force close: execute as soon as held contracts open
                if pending_force_close and any(
                    sym_k in cur_bars for sym_k, _side in account.positions
                ):
                    pending_force_close, did_force_fill, did_liquidate = (
                        self._execute_pending_force_close(
                            account=account,
                            prepared=prepared,
                            trade_date=t,
                            config=config,
                            pos_meta=pos_meta,
                            trades=trades,
                            counters=counters,
                            bars_override=cur_bars,
                            fallback_marks=latest_marks,
                            price_field="open",
                            allow_stale_mark=True,
                            exit_time=dt_str,
                        )
                    )
                    if did_force_fill and "forced_liquidation" not in day_events:
                        day_events.append("forced_liquidation")
                    if did_liquidate:
                        self._settle_and_record_day(
                            account, prepared, t, equity_curve, counters, day_events
                        )
                        liquidated = True
                        liquidation_date = t
                        did_liquidate_today = True
                        break

                # Per-contract first valid minute: roll_open + daily open_t+1 signals
                if opening_syms:
                    cur_open_signals = {
                        sig_sym: sig
                        for sig_sym, sig in open_signals.items()
                        if prepared.open_contract.get((sig_sym, t)) in opening_syms
                    }
                    consumed_open: set[str] = set()
                    if (
                        config.roll_timing == "roll_open"
                        or pending_rollovers
                        or pending_roll_opens
                    ):
                        consumed_open = self._process_rollovers_with_signal_merge(
                            account=account,
                            prepared=prepared,
                            trade_date=t,
                            price_field="open",
                            day_signals=cur_open_signals,
                            pos_meta=pos_meta,
                            pending_rollovers=pending_rollovers,
                            pending_roll_opens=pending_roll_opens,
                            config=config,
                            trades=trades,
                            counters=counters,
                            day_events=day_events,
                            bars_override=cur_bars,
                            fallback_marks=latest_marks,
                            include_scheduled=(config.roll_timing == "roll_open"),
                            only_symbols=opening_syms,
                            allow_stale_mark=True,
                            exit_time=dt_str,
                        )
                    if cur_open_signals:
                        self._execute_signals(
                            account=account,
                            prepared=prepared,
                            trade_date=t,
                            price_field="open",
                            signals=cur_open_signals,
                            pos_meta=pos_meta,
                            config=config,
                            trades=trades,
                            counters=counters,
                            expired_contracts=expired_contracts,
                            skip_symbols=consumed_open,
                            contract_map=prepared.open_contract,
                            bars_override=cur_bars,
                            fallback_marks=latest_marks,
                            allow_stale_mark=True,
                            exit_time=dt_str,
                        )

                # Execute intraday minute-triggered force close at next minute open
                if pending_min_force_close:
                    pending_min_force_close, did_force_fill, did_liquidate = (
                        self._execute_pending_force_close(
                            account=account,
                            prepared=prepared,
                            trade_date=t,
                            config=config,
                            pos_meta=pos_meta,
                            trades=trades,
                            counters=counters,
                            bars_override=cur_bars,
                            fallback_marks=latest_marks,
                            price_field="open",
                            allow_stale_mark=True,
                            exit_time=dt_str,
                        )
                    )
                    if did_force_fill and "forced_liquidation" not in day_events:
                        day_events.append("forced_liquidation")
                    if did_liquidate:
                        self._settle_and_record_day(
                            account, prepared, t, equity_curve, counters, day_events
                        )
                        liquidated = True
                        liquidation_date = t
                        did_liquidate_today = True
                        break

                # Execute previous minute's signals at current minute open (per-symbol ready)
                if pending_min_signals:
                    ready_min_signals = {
                        sig_sym: sig
                        for sig_sym, sig in pending_min_signals.items()
                        if prepared.active_contract.get((sig_sym, t)) in cur_bars
                    }
                    if ready_min_signals:
                        self._execute_signals(
                            account=account,
                            prepared=prepared,
                            trade_date=t,
                            price_field="open",
                            signals=ready_min_signals,
                            pos_meta=pos_meta,
                            config=config,
                            trades=trades,
                            counters=counters,
                            expired_contracts=expired_contracts,
                            contract_map=prepared.active_contract,
                            bars_override=cur_bars,
                            fallback_marks=latest_marks,
                            allow_stale_mark=True,
                            exit_time=dt_str,
                        )
                        for sig_sym in ready_min_signals:
                            pending_min_signals.pop(sig_sym, None)

                # Check intraday stops on current minute OHLC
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
                    bars_override=cur_bars,
                    fallback_marks=latest_marks,
                    allow_stale_mark=True,
                    exit_time=dt_str,
                )

                # Update latest mark prices to bar close
                for sym_k, b_val in cur_bars.items():
                    if b_val.get("close") is not None:
                        latest_marks[sym_k] = float(b_val["close"])

                # Queue minute_filter signals generated on this bar for next minute open
                bar_sigs = minute_signals_by_dt.get(dt_val)
                if bar_sigs:
                    pending_min_signals.update(bar_sigs)

                # Check intraday risk for minute force-close (execute on next minute open)
                if account.positions:
                    risk_m = account.assess_risk(
                        specs=prepared.specs,
                        mark_prices=latest_marks,
                        allow_stale_mark=True,
                    )
                    if risk_m.is_force_close or risk_m.is_bankrupt:
                        if m_idx < len(sorted_dts) - 1:
                            pending_min_force_close = True
                        else:
                            pending_force_close = True

                # Per-contract last valid minute: expiry + max_hold + roll_close + close_t
                if closing_syms:
                    close_bars = {
                        sym_k: cur_bars[sym_k] for sym_k in closing_syms if sym_k in cur_bars
                    }
                    self._check_contract_expiry_and_max_hold(
                        account=account,
                        prepared=prepared,
                        trade_date=t,
                        pos_meta=pos_meta,
                        config=config,
                        max_hold_days=max_hold_days,
                        trades=trades,
                        counters=counters,
                        expired_contracts=expired_contracts,
                        bars_override=close_bars,
                        fallback_marks=latest_marks,
                        allow_stale_mark=True,
                        exit_time=dt_str,
                    )
                    cur_close_signals = {
                        sig_sym: sig
                        for sig_sym, sig in close_signals_all.items()
                        if prepared.active_contract.get((sig_sym, t)) in closing_syms
                    }
                    consumed_close: set[str] = set()
                    if config.roll_timing == "roll_close":
                        consumed_close = self._process_rollovers_with_signal_merge(
                            account=account,
                            prepared=prepared,
                            trade_date=t,
                            price_field="close",
                            day_signals=cur_close_signals,
                            pos_meta=pos_meta,
                            pending_rollovers=pending_rollovers,
                            pending_roll_opens=pending_roll_opens,
                            config=config,
                            trades=trades,
                            counters=counters,
                            day_events=day_events,
                            bars_override=cur_bars,
                            fallback_marks=latest_marks,
                            include_scheduled=True,
                            only_symbols=closing_syms,
                            allow_stale_mark=True,
                            exit_time=dt_str,
                        )
                    if cur_close_signals:
                        self._execute_signals(
                            account=account,
                            prepared=prepared,
                            trade_date=t,
                            price_field="close",
                            signals=cur_close_signals,
                            pos_meta=pos_meta,
                            config=config,
                            trades=trades,
                            counters=counters,
                            expired_contracts=expired_contracts,
                            skip_symbols=consumed_close,
                            contract_map=prepared.active_contract,
                            bars_override=cur_bars,
                            fallback_marks=latest_marks,
                            allow_stale_mark=True,
                            exit_time=dt_str,
                        )

            if did_liquidate_today:
                break

            # End-of-day MTM settlement
            settle_res = self._settle_and_record_day(
                account, prepared, t, equity_curve, counters, day_events
            )
            if settle_res.risk.is_force_close or settle_res.risk.is_bankrupt:
                if idx == total_days - 1:
                    if (
                        config.force_close_policy == "stop_on_liquidation"
                        or settle_res.risk.is_bankrupt
                    ):
                        liquidated = True
                        liquidation_date = t
                else:
                    pending_force_close = True

            for meta in pos_meta.values():
                meta.hold_days += 1

            if progress_cb is not None and (idx % 10 == 0 or idx == total_days - 1):
                progress_cb(
                    {
                        "day": idx + 1,
                        "total": total_days,
                        "date": t.isoformat(),
                        "equity": round(settle_res.settled_balance, 2),
                    }
                )

        return self._build_output(
            config=config,
            equity_curve=equity_curve,
            trades=trades,
            counters=counters,
            liquidated=liquidated,
            liquidation_date=liquidation_date,
            include_monte_carlo=include_monte_carlo,
        )
