"""Futures enriched indicators pipeline (FR-03, BR-03, BR-04, BR-06).

Computes futures-specific enriched columns from raw futures daily bars and
``futures_instruments`` contract specifications:
- ``limit_up_price``: ``floor(base * (1 + limit_ratio) / price_tick + 1e-9) * price_tick``
- ``limit_down_price``: ``ceil(base * (1 - limit_ratio) / price_tick - 1e-9) * price_tick``
  where ``base`` is ``pre_settlement`` (or explicitly degraded to ``prev_close``
  with a warning log and degraded symbol tracking when ``pre_settlement`` is missing/<=0).
- ``oi_change``: ``open_interest - prev_open_interest`` (null on first day or missing input).
- Skips stock ``turnover_rate`` and A-share adjustment factor calculations.
"""

from __future__ import annotations

import logging

import polars as pl

from app.parquet import FUTURES_ENRICHED_STORAGE_SCHEMA

logger = logging.getLogger(__name__)
_EPS = 1e-9


def compute_futures_limits_exprs() -> tuple[pl.Expr, pl.Expr, pl.Expr]:
    """Return ``(limit_up_expr, limit_down_expr, pre_settlement_degraded_expr)``.

    Expects ``pre_settlement``, ``prev_close``, ``limit_ratio``, and ``price_tick`` columns.
    """
    has_pre_settle = pl.col("pre_settlement").is_not_null() & (pl.col("pre_settlement") > 0)
    has_prev_close = pl.col("prev_close").is_not_null() & (pl.col("prev_close") > 0)
    degraded_expr = (~has_pre_settle) & has_prev_close

    base_price = (
        pl.when(has_pre_settle)
        .then(pl.col("pre_settlement"))
        .when(has_prev_close)
        .then(pl.col("prev_close"))
        .otherwise(pl.lit(None, dtype=pl.Float64))
    )

    valid_limit = (
        base_price.is_not_null()
        & pl.col("limit_ratio").is_not_null()
        & (pl.col("limit_ratio") > 0)
        & pl.col("price_tick").is_not_null()
        & (pl.col("price_tick") > 0)
    )

    limit_up = (
        pl.when(valid_limit)
        .then(
            ((base_price * (1.0 + pl.col("limit_ratio")) / pl.col("price_tick")) + _EPS).floor()
            * pl.col("price_tick")
        )
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .round(8)
        .alias("limit_up_price")
    )
    limit_down = (
        pl.when(valid_limit)
        .then(
            ((base_price * (1.0 - pl.col("limit_ratio")) / pl.col("price_tick")) - _EPS).ceil()
            * pl.col("price_tick")
        )
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .round(8)
        .alias("limit_down_price")
    )
    return limit_up, limit_down, degraded_expr.alias("_pre_settlement_degraded")


def _attach_futures_limits_and_oi(
    df: pl.DataFrame,
    instruments_df: pl.DataFrame | None,
) -> tuple[pl.DataFrame, set[str]]:
    """Attach limit prices, raw price mirrors, and ``oi_change`` to a frame with prev_close/prev_open_interest."""
    if instruments_df is not None and not instruments_df.is_empty():
        spec_cols = (
            instruments_df.select(["symbol", "limit_ratio", "price_tick"])
            .unique(subset=["symbol"], keep="last")
        )
        work = df.join(spec_cols, on="symbol", how="left")
    else:
        work = df.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("limit_ratio"),
            pl.lit(None, dtype=pl.Float64).alias("price_tick"),
        )

    limit_up, limit_down, degraded_expr = compute_futures_limits_exprs()
    oi_change = (
        pl.when(
            pl.col("open_interest").is_not_null() & pl.col("prev_open_interest").is_not_null()
        )
        .then(pl.col("open_interest") - pl.col("prev_open_interest"))
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias("oi_change")
    )

    out = work.with_columns(
        pl.col("close").alias("raw_close"),
        pl.col("high").alias("raw_high"),
        pl.col("low").alias("raw_low"),
        oi_change,
        limit_up,
        limit_down,
        degraded_expr,
    )

    degraded_syms = set(
        out.filter(pl.col("_pre_settlement_degraded"))["symbol"].unique().to_list()
    )
    if degraded_syms:
        logger.warning(
            "期货 enriched 涨跌停计算缺少有效 pre_settlement，已降级使用 prev_close（%d 个合约，示例: %s）",
            len(degraded_syms),
            sorted(degraded_syms)[:5],
        )

    final_df = out.select([
        pl.col(col).cast(dtype) if col in out.columns else pl.lit(None, dtype=dtype).alias(col)
        for col, dtype in FUTURES_ENRICHED_STORAGE_SCHEMA.items()
    ])
    return final_df, degraded_syms


def compute_futures_enriched(
    daily_df: pl.DataFrame,
    instruments_df: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, set[str]]:
    """Compute futures enriched daily bars across a full or windowed history."""
    if daily_df.is_empty():
        return pl.DataFrame(schema=FUTURES_ENRICHED_STORAGE_SCHEMA), set()
    sorted_df = daily_df.sort(["symbol", "date"]).with_columns(
        pl.col("close").shift(1).over("symbol").alias("prev_close"),
        pl.col("open_interest").shift(1).over("symbol").alias("prev_open_interest"),
    )
    return _attach_futures_limits_and_oi(sorted_df, instruments_df)


def compute_futures_enriched_incremental(
    today_df: pl.DataFrame,
    *,
    prev_day_df: pl.DataFrame | None,
    instruments_df: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, set[str]]:
    """Hot-path incremental futures enriched computation using pre-cached prev-day columns."""
    if today_df.is_empty():
        return pl.DataFrame(schema=FUTURES_ENRICHED_STORAGE_SCHEMA), set()
    if prev_day_df is not None and not prev_day_df.is_empty():
        joined = today_df.join(
            prev_day_df.select(["symbol", "prev_close", "prev_open_interest"]).unique(
                subset=["symbol"], keep="last"
            ),
            on="symbol",
            how="left",
        )
    else:
        joined = today_df.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("prev_close"),
            pl.lit(None, dtype=pl.Float64).alias("prev_open_interest"),
        )
    return _attach_futures_limits_and_oi(joined, instruments_df)
