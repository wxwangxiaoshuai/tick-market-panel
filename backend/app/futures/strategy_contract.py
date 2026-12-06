"""Futures long/short strategy contract, signal normalization, filtering, and rollover adjustment.

This module isolates China futures strategy semantics (four-way long/short signals,
target_position transitions, futures-specific basic filters, main-contract 888
back-adjustment with fail-safe degradation, and pre-settlement derived metrics)
from the core equity StrategyEngine.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Literal

import polars as pl

from app.futures.rollover import apply_rollover_adjustment
from app.futures.symbols import FUTURES_EXCHANGES, parse_futures_symbol

logger = logging.getLogger(__name__)

RolloverAdjustMethod = Literal["back_diff", "back_ratio", "raw"]
VALID_ROLLOVER_ADJUST: frozenset[str] = frozenset({"back_diff", "back_ratio", "raw"})

FOUR_WAY_SIGNAL_COLS: tuple[str, ...] = (
    "signal_entry_long",
    "signal_exit_long",
    "signal_entry_short",
    "signal_exit_short",
)

DEFAULT_FUTURES_BASIC_FILTER: dict = {
    "exchanges": ["SHFE", "DCE", "CZCE", "INE", "GFEX", "CFFEX"],
    "contract_types": ["main"],
    "volume_min": None,
    "volume_max": None,
    "open_interest_min": None,
    "open_interest_max": None,
    "min_days_to_expire": None,
}


def _contract_type_expr(df: pl.DataFrame) -> pl.Expr:
    if "contract_type" in df.columns:
        return pl.col("contract_type").cast(pl.Utf8).str.to_lowercase()
    return (
        pl.when(pl.col("symbol").cast(pl.Utf8).str.contains(r"888\."))
        .then(pl.lit("main"))
        .when(pl.col("symbol").cast(pl.Utf8).str.contains(r"999\."))
        .then(pl.lit("index"))
        .otherwise(pl.lit("contract"))
    )


def _is_main_symbol(symbol: str) -> bool:
    try:
        return parse_futures_symbol(symbol).contract_type == "main"
    except ValueError:
        return "888." in symbol


def _ensure_raw_price_cols(df: pl.DataFrame) -> pl.DataFrame:
    if df.is_empty():
        out = df
        exprs = []
        for raw_col, src_col in (
            ("raw_close", "close"),
            ("raw_high", "high"),
            ("raw_low", "low"),
        ):
            if raw_col not in out.columns and src_col in out.columns:
                exprs.append(pl.col(src_col).cast(pl.Float64).alias(raw_col))
        return out.with_columns(exprs) if exprs else out

    exprs = []
    for raw_col, src_col in (
        ("raw_close", "close"),
        ("raw_high", "high"),
        ("raw_low", "low"),
    ):
        if raw_col not in df.columns and src_col in df.columns:
            exprs.append(pl.col(src_col).cast(pl.Float64).alias(raw_col))
    return df.with_columns(exprs) if exprs else df


def build_futures_basic_filter_expr(
    df: pl.DataFrame,
    bf: dict,
    *,
    as_of: date | None = None,
) -> pl.Expr | None:
    """Build futures-only basic filter expression; strictly ignores equity filter keys (BR-02)."""
    if not bf:
        return None
    exprs: list[pl.Expr] = []

    exchanges = bf.get("exchanges")
    if isinstance(exchanges, list) and exchanges:
        allowed_ex = [str(e).strip().upper() for e in exchanges if e]
        if allowed_ex:
            if "exchange" in df.columns:
                exprs.append(
                    pl.col("exchange").cast(pl.Utf8).str.to_uppercase().is_in(allowed_ex)
                )
            elif "symbol" in df.columns:
                exprs.append(
                    pl.col("symbol")
                    .cast(pl.Utf8)
                    .str.split(".")
                    .list.last()
                    .str.to_uppercase()
                    .is_in(allowed_ex)
                )

    contract_types = bf.get("contract_types")
    if isinstance(contract_types, list) and contract_types:
        allowed_ct = [str(ct).strip().lower() for ct in contract_types if ct]
        if allowed_ct:
            ct_col = _contract_type_expr(df)
            exprs.append(ct_col.is_in(allowed_ct))

    for col_name, min_key, max_key in (
        ("volume", "volume_min", "volume_max"),
        ("open_interest", "open_interest_min", "open_interest_max"),
    ):
        if col_name not in df.columns:
            continue
        if bf.get(min_key) is not None:
            exprs.append(pl.col(col_name) >= float(bf[min_key]))
        if bf.get(max_key) is not None:
            exprs.append(pl.col(col_name) <= float(bf[max_key]))

    min_days = bf.get("min_days_to_expire")
    if min_days is not None:
        min_days_int = int(min_days)
        ct_col = _contract_type_expr(df)
        if "days_to_expire" in df.columns:
            days_col = pl.col("days_to_expire")
        elif "expire_date" in df.columns and as_of is not None:
            days_col = (pl.col("expire_date").cast(pl.Date) - pl.lit(as_of)).dt.total_days()
        else:
            days_col = pl.lit(None, dtype=pl.Int64)
        # Only applies to concrete delivery contracts; 888 (main) and 999 (index) always pass.
        exprs.append(
            (ct_col != "contract") | (days_col.is_not_null() & (days_col >= min_days_int))
        )

    return pl.all_horizontal(exprs) if exprs else None


def derive_four_way_from_target_position(df: pl.DataFrame) -> pl.DataFrame:
    """Derive four-way boolean signal columns from target_position transitions (BR-01).

    If ``df`` contains multi-day history (``date`` column), call BEFORE filtering to ``as_of``
    so ``shift(1).over("symbol")`` captures the previous trading day's ``target_position``.
    When ``prev_target_position`` is missing or null, all four signals evaluate to False
    (fail-closed, never fabricating exit signals).
    """
    if "target_position" not in df.columns:
        return df

    work = df
    if "prev_target_position" not in work.columns:
        if "date" in work.columns and "symbol" in work.columns:
            work = work.sort(["symbol", "date"]).with_columns(
                pl.col("target_position")
                .cast(pl.Int8)
                .shift(1)
                .over("symbol")
                .alias("prev_target_position")
            )
        else:
            work = work.with_columns(
                pl.lit(None, dtype=pl.Int8).alias("prev_target_position")
            )

    cur = pl.col("target_position").cast(pl.Int8)
    prev = pl.col("prev_target_position").cast(pl.Int8)
    valid = cur.is_not_null() & prev.is_not_null()

    return work.with_columns(
        (valid & (prev <= 0) & (cur == 1)).alias("signal_entry_long"),
        (valid & (prev == 1) & (cur <= 0)).alias("signal_exit_long"),
        (valid & (prev >= 0) & (cur == -1)).alias("signal_entry_short"),
        (valid & (prev == -1) & (cur >= 0)).alias("signal_exit_short"),
    )


def _resolve_signal_cols(df: pl.DataFrame, signals: list[str] | None) -> list[str]:
    if not signals:
        return []
    cols: list[str] = []
    for sig in signals:
        col = sig if sig.startswith(("signal_", "csg_")) else f"signal_{sig}"
        if col in df.columns:
            cols.append(col)
    return cols


def normalize_futures_signals(
    df: pl.DataFrame,
    *,
    strategy_id: str,
    entry_long_signals: list[str] | None = None,
    exit_long_signals: list[str] | None = None,
    entry_short_signals: list[str] | None = None,
    exit_short_signals: list[str] | None = None,
    legacy_entry_signals: list[str] | None = None,
    legacy_exit_signals: list[str] | None = None,
) -> tuple[pl.DataFrame, dict[str, list[dict]]]:
    """Normalize four-way futures signals, suppress same-bar long/short entry conflicts,
    and produce row-level ``signal_direction`` / ``signal_directions`` plus per-direction hits.
    """
    empty_hits: dict[str, list[dict]] = {
        "entry_long": [],
        "exit_long": [],
        "entry_short": [],
        "exit_short": [],
    }
    if df.is_empty():
        return df, empty_hits

    has_explicit = any(c in df.columns for c in FOUR_WAY_SIGNAL_COLS)
    if has_explicit:
        work = df
    elif "target_position" in df.columns:
        work = derive_four_way_from_target_position(df)
    else:
        work = df

    # Optional signal-list mapping (explicit four-way lists or legacy ENTRY_SIGNALS / EXIT_SIGNALS)
    el_cols = _resolve_signal_cols(work, entry_long_signals or legacy_entry_signals)
    xl_cols = _resolve_signal_cols(work, exit_long_signals or legacy_exit_signals)
    es_cols = _resolve_signal_cols(work, entry_short_signals)
    xs_cols = _resolve_signal_cols(work, exit_short_signals)

    fill_exprs: list[pl.Expr] = []
    for col_name, src_cols in (
        ("signal_entry_long", el_cols),
        ("signal_exit_long", xl_cols),
        ("signal_entry_short", es_cols),
        ("signal_exit_short", xs_cols),
    ):
        if col_name not in work.columns:
            if src_cols:
                fill_exprs.append(
                    pl.any_horizontal(
                        pl.col(c).fill_null(False).cast(pl.Boolean) for c in src_cols
                    ).alias(col_name)
                )
            else:
                fill_exprs.append(pl.lit(False).alias(col_name))
    if fill_exprs:
        work = work.with_columns(fill_exprs)

    el = pl.col("signal_entry_long").fill_null(False).cast(pl.Boolean)
    xl = pl.col("signal_exit_long").fill_null(False).cast(pl.Boolean)
    es = pl.col("signal_entry_short").fill_null(False).cast(pl.Boolean)
    xs = pl.col("signal_exit_short").fill_null(False).cast(pl.Boolean)
    conflict_mask = el & es

    if "symbol" in work.columns:
        conflict_syms = (
            work.filter(conflict_mask)["symbol"].cast(pl.Utf8).unique().to_list()
        )
        if conflict_syms:
            logger.warning(
                "futures strategy %s: 同 bar 多空开仓冲突（fail-closed 清除开仓方向），合约=%s",
                strategy_id,
                conflict_syms[:10],
            )

    work = work.with_columns(
        pl.when(conflict_mask).then(pl.lit(False)).otherwise(el).alias("signal_entry_long"),
        xl.alias("signal_exit_long"),
        pl.when(conflict_mask).then(pl.lit(False)).otherwise(es).alias("signal_entry_short"),
        xs.alias("signal_exit_short"),
    )

    work = work.with_columns(
        pl.when(pl.col("signal_entry_long"))
        .then(pl.lit("entry_long"))
        .when(pl.col("signal_entry_short"))
        .then(pl.lit("entry_short"))
        .when(pl.col("signal_exit_long"))
        .then(pl.lit("exit_long"))
        .when(pl.col("signal_exit_short"))
        .then(pl.lit("exit_short"))
        .otherwise(pl.lit(None, dtype=pl.Utf8))
        .alias("signal_direction"),
        pl.concat_list(
            [
                pl.when(pl.col("signal_exit_short"))
                .then(pl.lit("exit_short"))
                .otherwise(pl.lit(None, dtype=pl.Utf8)),
                pl.when(pl.col("signal_exit_long"))
                .then(pl.lit("exit_long"))
                .otherwise(pl.lit(None, dtype=pl.Utf8)),
                pl.when(pl.col("signal_entry_long"))
                .then(pl.lit("entry_long"))
                .otherwise(pl.lit(None, dtype=pl.Utf8)),
                pl.when(pl.col("signal_entry_short"))
                .then(pl.lit("entry_short"))
                .otherwise(pl.lit(None, dtype=pl.Utf8)),
            ]
        )
        .list.drop_nulls()
        .alias("signal_directions"),
    )

    hits: dict[str, list[dict]] = {}
    if "symbol" not in work.columns:
        return work, empty_hits

    for direction, col in (
        ("entry_long", "signal_entry_long"),
        ("exit_long", "signal_exit_long"),
        ("entry_short", "signal_entry_short"),
        ("exit_short", "signal_exit_short"),
    ):
        sub = work.filter(pl.col(col))
        hits[direction] = [
            {"symbol": str(sym), "signals": [col]}
            for sym in sub["symbol"].cast(pl.Utf8).unique().to_list()
        ]
    return work, hits


def apply_futures_rollover_batch(
    df_hist: pl.DataFrame,
    rollover_df: pl.DataFrame | None,
    *,
    method: str = "back_diff",
) -> tuple[pl.DataFrame, str, tuple[str, ...]]:
    """Batch-apply rollover back-adjustment to 888 main-continuous contracts (BR-03).

    Returns:
        ``(adjusted_df, applied_method, degraded_main_symbols)``
    """
    if method not in VALID_ROLLOVER_ADJUST:
        raise ValueError(f"Unsupported rollover_adjust: {method!r}")
    if df_hist.is_empty() or method == "raw":
        return _ensure_raw_price_cols(df_hist), "raw", ()

    roll_df = rollover_df if rollover_df is not None else pl.DataFrame()
    available_mains: set[str] = (
        set(roll_df["main_symbol"].cast(pl.Utf8).unique().to_list())
        if not roll_df.is_empty() and "main_symbol" in roll_df.columns
        else set()
    )

    all_symbols = df_hist["symbol"].cast(pl.Utf8).unique().to_list()
    main_symbols = [s for s in all_symbols if _is_main_symbol(s)]
    if not main_symbols:
        return _ensure_raw_price_cols(df_hist), method, ()

    non_main_df = _ensure_raw_price_cols(df_hist.filter(~pl.col("symbol").is_in(main_symbols)))
    parts: list[pl.DataFrame] = [non_main_df] if not non_main_df.is_empty() else []
    degraded: list[str] = []

    for sym in sorted(main_symbols):
        sub = df_hist.filter(pl.col("symbol") == sym)
        if sym not in available_mains:
            degraded.append(sym)
            parts.append(_ensure_raw_price_cols(sub))
            continue
        try:
            adj_sub = apply_rollover_adjustment(sub, roll_df, method=method)  # type: ignore[arg-type]
            parts.append(adj_sub)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "futures rollover adjustment failed for %s (%s), degrading to raw: %s",
                sym,
                method,
                exc,
            )
            degraded.append(sym)
            parts.append(_ensure_raw_price_cols(sub))

    if degraded:
        logger.info(
            "futures rollover adjustment (%s): %d main symbols missing rollover data, degraded to raw: %s",
            method,
            len(degraded),
            degraded[:10],
        )

    out = (
        pl.concat(parts, how="diagonal_relaxed").sort(["symbol", "date"])
        if parts
        else df_hist
    )
    return out, method, tuple(degraded)


def attach_futures_derived_metrics(df: pl.DataFrame) -> pl.DataFrame:
    """Attach/recompute futures pre-settlement change_pct and oi_change_pct (BR-04).

    - ``change_pct``: ``(raw_close - pre_settlement) / pre_settlement``; falls back to
      ``prev_close`` only when ``pre_settlement`` is null or <= 0.
    - ``oi_change_pct``: ``oi_change / (open_interest - oi_change)``; null when
      ``prev_open_interest <= 0`` or missing (never fabricated as 0).
    """
    if df.is_empty():
        return df

    price_col = pl.col("raw_close") if "raw_close" in df.columns else pl.col("close")
    has_ps_col = "pre_settlement" in df.columns
    has_pc_col = "prev_close" in df.columns
    if has_ps_col and has_pc_col:
        base = (
            pl.when(pl.col("pre_settlement").is_not_null() & (pl.col("pre_settlement") > 0))
            .then(pl.col("pre_settlement").cast(pl.Float64))
            .when(pl.col("prev_close").is_not_null() & (pl.col("prev_close") > 0))
            .then(pl.col("prev_close").cast(pl.Float64))
            .otherwise(pl.lit(None, dtype=pl.Float64))
        )
    elif has_ps_col:
        base = (
            pl.when(pl.col("pre_settlement").is_not_null() & (pl.col("pre_settlement") > 0))
            .then(pl.col("pre_settlement").cast(pl.Float64))
            .otherwise(pl.lit(None, dtype=pl.Float64))
        )
    elif has_pc_col:
        base = (
            pl.when(pl.col("prev_close").is_not_null() & (pl.col("prev_close") > 0))
            .then(pl.col("prev_close").cast(pl.Float64))
            .otherwise(pl.lit(None, dtype=pl.Float64))
        )
    else:
        base = pl.lit(None, dtype=pl.Float64)
    change_pct_expr = (
        pl.when(base.is_not_null() & (base > 0) & price_col.is_not_null())
        .then((price_col.cast(pl.Float64) - base) / base)
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias("change_pct")
    )

    if "open_interest" in df.columns and "oi_change" in df.columns:
        prev_oi = pl.col("open_interest").cast(pl.Float64) - pl.col("oi_change").cast(pl.Float64)
        oi_pct_expr = (
            pl.when(prev_oi.is_not_null() & (prev_oi > 0) & pl.col("oi_change").is_not_null())
            .then(pl.col("oi_change").cast(pl.Float64) / prev_oi)
            .otherwise(pl.lit(None, dtype=pl.Float64))
            .alias("oi_change_pct")
        )
    else:
        oi_pct_expr = pl.lit(None, dtype=pl.Float64).alias("oi_change_pct")

    return df.with_columns(change_pct_expr, oi_pct_expr)


__all__ = [
    "DEFAULT_FUTURES_BASIC_FILTER",
    "FOUR_WAY_SIGNAL_COLS",
    "FUTURES_EXCHANGES",
    "VALID_ROLLOVER_ADJUST",
    "RolloverAdjustMethod",
    "apply_futures_rollover_batch",
    "attach_futures_derived_metrics",
    "build_futures_basic_filter_expr",
    "derive_four_way_from_target_position",
    "normalize_futures_signals",
]
