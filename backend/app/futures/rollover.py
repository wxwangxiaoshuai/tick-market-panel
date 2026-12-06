"""Main-contract rollover detection and back-adjusted continuous series computation.

Signal generation uses back-adjusted main continuous prices (additive ``back_diff``
or multiplicative ``back_ratio``), while execution/backtest fills strictly use
unadjusted raw prices of the underlying delivery contract.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

import polars as pl

from app.futures.symbols import parse_futures_symbol
from app.parquet import FUTURES_ROLLOVER_SCHEMA


def _empty_rollover_df() -> pl.DataFrame:
    return pl.DataFrame(schema=FUTURES_ROLLOVER_SCHEMA)


def detect_rollover_events(
    daily_df: pl.DataFrame,
    *,
    main_symbol: str,
    metric: Literal["volume", "open_interest"] = "open_interest",
    confirm_days: int = 1,
    source: str = "derived",
) -> pl.DataFrame:
    """Detect main-contract rollover events from delivery-contract daily bars.

    Rules:
    - Only delivery contracts (``contract_type == "contract"``) of the same
      ``(product_id, exchange)`` as *main_symbol* are considered; ``888/999``
      continuous rows and other products are filtered out.
    - On each trading date, the candidate leader is the contract with the highest
      *metric* (tie-broken by higher ``volume``, then later ``contract_code``).
    - Contract expiry month never rolls backward (``candidate_code > active_code``).
    - When ``confirm_days > 1``, a candidate must lead for ``confirm_days``
      consecutive trading dates; the emitted ``trade_date`` is the confirmation
      date itself (never back-dated, preventing look-ahead bias).
    - ``roll_gap = to_close - from_close`` and ``roll_ratio = to_close / from_close``
      use the prior trading date's overlapping closes when available, otherwise
      the switch date's overlapping closes. Non-positive prices fail closed.
    """
    if metric not in ("volume", "open_interest"):
        raise ValueError(f"Unsupported rollover metric: {metric!r}")
    if confirm_days < 1:
        raise ValueError(f"confirm_days must be >= 1, got {confirm_days}")

    target = parse_futures_symbol(main_symbol)
    if target.contract_type != "main":
        raise ValueError(f"main_symbol must be a 888 main contract, got {main_symbol!r}")

    if daily_df.is_empty():
        return _empty_rollover_df()

    required = {"symbol", "date", "close", "volume", "open_interest"}
    missing = required - set(daily_df.columns)
    if missing:
        raise ValueError(f"daily_df missing required columns: {sorted(missing)}")

    # Parse symbols once and filter to delivery contracts of the same product & exchange.
    sym_meta: dict[str, str] = {}
    for sym in daily_df["symbol"].unique().to_list():
        try:
            parsed = parse_futures_symbol(str(sym))
        except ValueError:
            continue
        if (
            parsed.contract_type == "contract"
            and parsed.product_id == target.product_id
            and parsed.exchange == target.exchange
        ):
            sym_meta[str(sym)] = parsed.contract_code

    if not sym_meta:
        return _empty_rollover_df()

    filtered = daily_df.filter(pl.col("symbol").is_in(list(sym_meta.keys()))).sort(
        ["date", "symbol"]
    )
    if filtered.is_empty():
        return _empty_rollover_df()

    # Build per-date map: date -> {symbol: (metric_val, volume_val, close_val, contract_code)}
    by_date: dict[date, dict[str, tuple[float, float, float, str]]] = {}
    for row in filtered.select(
        [
            pl.col("date"),
            pl.col("symbol"),
            pl.col(metric).alias("_metric"),
            pl.col("volume"),
            pl.col("close"),
        ]
    ).iter_rows():
        d, sym, m_val, vol_val, close_val = row
        if close_val is None:
            continue
        m_num = float(m_val) if m_val is not None else 0.0
        v_num = float(vol_val) if vol_val is not None else 0.0
        by_date.setdefault(d, {})[str(sym)] = (
            m_num,
            v_num,
            float(close_val),
            sym_meta[str(sym)],
        )

    dates = sorted(by_date.keys())
    if not dates:
        return _empty_rollover_df()

    def _pick_leader(day_map: dict[str, tuple[float, float, float, str]]) -> str:
        return max(
            day_map.keys(),
            key=lambda s: (day_map[s][0], day_map[s][1], day_map[s][3]),
        )

    active_sym = _pick_leader(by_date[dates[0]])
    active_code = sym_meta[active_sym]
    pending_sym: str | None = None
    pending_streak = 0
    events: list[dict[str, object]] = []

    for idx in range(1, len(dates)):
        cur_date = dates[idx]
        prev_date = dates[idx - 1]
        cur_map = by_date[cur_date]
        prev_map = by_date[prev_date]

        leader = _pick_leader(cur_map)
        leader_code = sym_meta[leader]

        if leader == active_sym or leader_code <= active_code:
            pending_sym = None
            pending_streak = 0
            continue

        if leader == pending_sym:
            pending_streak += 1
        else:
            pending_sym = leader
            pending_streak = 1

        if pending_streak < confirm_days:
            continue

        # Compute gap/ratio from prior day's overlapping closes if available, else cur_date.
        if active_sym in prev_map and leader in prev_map:
            from_close = prev_map[active_sym][2]
            to_close = prev_map[leader][2]
        elif active_sym in cur_map and leader in cur_map:
            from_close = cur_map[active_sym][2]
            to_close = cur_map[leader][2]
        else:
            raise ValueError(
                f"Cannot compute rollover gap on {cur_date.isoformat()}: "
                f"no overlapping closes for {active_sym} -> {leader}"
            )

        if from_close <= 0 or to_close <= 0:
            raise ValueError(
                f"Non-positive close price on rollover {cur_date.isoformat()}: "
                f"from_close={from_close}, to_close={to_close}"
            )

        events.append({
            "main_symbol": target.symbol,
            "trade_date": cur_date,
            "from_symbol": active_sym,
            "to_symbol": leader,
            "roll_gap": to_close - from_close,
            "roll_ratio": to_close / from_close,
            "source": source,
        })
        active_sym = leader
        active_code = leader_code
        pending_sym = None
        pending_streak = 0

    if not events:
        return _empty_rollover_df()
    return pl.DataFrame(events, schema=FUTURES_ROLLOVER_SCHEMA)


def apply_rollover_adjustment(
    main_df: pl.DataFrame,
    rollover_df: pl.DataFrame,
    *,
    method: Literal["back_diff", "back_ratio"] = "back_diff",
) -> pl.DataFrame:
    """Back-adjust a main-continuous OHLC series using rollover events.

    Preserves ``raw_close``, ``raw_high``, ``raw_low`` as unadjusted raw prices.
    Adjustments are accumulated from the latest rollover backward so the most
    recent contract segment always matches raw prices exactly:
    - ``back_diff``:  for every event with ``trade_date > row.date``, add ``roll_gap``.
    - ``back_ratio``: for every event with ``trade_date > row.date``, multiply by ``roll_ratio``.
    """
    if method not in ("back_diff", "back_ratio"):
        raise ValueError(f"Unsupported adjustment method: {method!r}")

    if main_df.is_empty():
        out = main_df.clone()
        for raw_col, src_col in (
            ("raw_close", "close"),
            ("raw_high", "high"),
            ("raw_low", "low"),
        ):
            if raw_col not in out.columns and src_col in out.columns:
                out = out.with_columns(pl.col(src_col).cast(pl.Float64).alias(raw_col))
        return out

    required = {"date", "open", "high", "low", "close"}
    missing = required - set(main_df.columns)
    if missing:
        raise ValueError(f"main_df missing required columns: {sorted(missing)}")

    # Ensure raw price columns exist and reflect unadjusted prices.
    raw_exprs: list[pl.Expr] = []
    if "raw_close" not in main_df.columns:
        raw_exprs.append(pl.col("close").cast(pl.Float64).alias("raw_close"))
    if "raw_high" not in main_df.columns:
        raw_exprs.append(pl.col("high").cast(pl.Float64).alias("raw_high"))
    if "raw_low" not in main_df.columns:
        raw_exprs.append(pl.col("low").cast(pl.Float64).alias("raw_low"))
    result = main_df.with_columns(raw_exprs) if raw_exprs else main_df.clone()

    if rollover_df.is_empty():
        return result

    if "symbol" in result.columns:
        main_syms = set(result["symbol"].unique().to_list())
        if len(main_syms) > 1:
            raise ValueError(
                "apply_rollover_adjustment expects a single main_symbol DataFrame"
            )
        only_sym = next(iter(main_syms))
        events = rollover_df.filter(pl.col("main_symbol") == only_sym)
    else:
        events = rollover_df

    if events.is_empty():
        return result

    ordered_events = events.sort("trade_date", descending=True).select(
        ["trade_date", "roll_gap", "roll_ratio"]
    )
    price_cols = ("open", "high", "low", "close")

    if method == "back_diff":
        adj_expr = pl.lit(0.0, dtype=pl.Float64)
        for trade_date, roll_gap, _ in ordered_events.iter_rows():
            if roll_gap is None:
                raise ValueError(f"Missing roll_gap on {trade_date}")
            adj_expr = adj_expr + pl.when(pl.col("date") < trade_date).then(
                float(roll_gap)
            ).otherwise(0.0)
        return result.with_columns([
            (pl.col(c).cast(pl.Float64) + adj_expr).alias(c) for c in price_cols
        ])

    factor_expr = pl.lit(1.0, dtype=pl.Float64)
    for trade_date, _, roll_ratio in ordered_events.iter_rows():
        if roll_ratio is None or float(roll_ratio) <= 0:
            raise ValueError(f"Invalid roll_ratio {roll_ratio!r} on {trade_date}")
        factor_expr = factor_expr * pl.when(pl.col("date") < trade_date).then(
            float(roll_ratio)
        ).otherwise(1.0)
    return result.with_columns([
        (pl.col(c).cast(pl.Float64) * factor_expr).alias(c) for c in price_cols
    ])
