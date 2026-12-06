"""期货双均线多空趋势策略（通用预置种子策略，零品种硬编码）。

基于主连换月复权后的 close 向量化计算快/慢均线多空趋势：
- 快线上穿慢线（金叉）→ 开多（若前期持空则同步平空反手）
- 快线下穿慢线（死叉）→ 开空（若前期持多则同步平多反手）
"""

import polars as pl

META = {
    "id": "futures_dual_ma_trend",
    "name": "期货双均线多空趋势",
    "description": "基于换月复权收盘价计算快慢双均线金叉/死叉，输出标准四向多空信号（开多/平多/开空/平空）与目标仓位，适用于全市场期货合约。",
    "tags": ["期货", "趋势", "多空", "均线"],
    "asset_types": ["futures"],
    "timeframes": ["1d"],
    "params": [
        {
            "id": "fast_period",
            "label": "快均线周期",
            "type": "int",
            "default": 5,
            "min": 2,
            "max": 60,
        },
        {
            "id": "slow_period",
            "label": "慢均线周期",
            "type": "int",
            "default": 20,
            "min": 5,
            "max": 250,
        },
    ],
    "scoring": {
        "volume": 0.4,
        "open_interest": 0.4,
        "change_pct": 0.2,
    },
    "order_by": "score",
    "descending": True,
    "limit": 100,
}

EXECUTION_BACKEND = "python_history_legacy"
LOOKBACK_DAYS = 60
ROLLOVER_ADJUST = "back_diff"

BASIC_FILTER = {
    "exchanges": ["SHFE", "DCE", "CZCE", "INE", "GFEX", "CFFEX"],
    "contract_types": ["main"],
    "volume_min": None,
    "volume_max": None,
    "open_interest_min": None,
    "open_interest_max": None,
    "min_days_to_expire": None,
}


def filter_history(df: pl.DataFrame, params: dict) -> pl.DataFrame:
    """向量化计算双均线多空目标仓位与四向交叉信号。"""
    fast = max(2, int(params.get("fast_period", 5)))
    slow = max(fast + 1, int(params.get("slow_period", 20)))

    work = df.sort(["symbol", "date"]).with_columns(
        pl.col("close").cast(pl.Float64).rolling_mean(window_size=fast).over("symbol").alias("_ma_fast"),
        pl.col("close").cast(pl.Float64).rolling_mean(window_size=slow).over("symbol").alias("_ma_slow"),
    )

    valid_ma = pl.col("_ma_fast").is_not_null() & pl.col("_ma_slow").is_not_null()
    target_pos = (
        pl.when(valid_ma & (pl.col("_ma_fast") > pl.col("_ma_slow")))
        .then(pl.lit(1, dtype=pl.Int8))
        .when(valid_ma & (pl.col("_ma_fast") < pl.col("_ma_slow")))
        .then(pl.lit(-1, dtype=pl.Int8))
        .when(valid_ma)
        .then(pl.lit(0, dtype=pl.Int8))
        .otherwise(pl.lit(None, dtype=pl.Int8))
    )

    work = work.with_columns(target_pos.alias("target_position"))
    work = work.with_columns(
        pl.col("target_position").shift(1).over("symbol").alias("prev_target_position")
    )

    cur = pl.col("target_position")
    prev = pl.col("prev_target_position")
    trans_valid = cur.is_not_null() & prev.is_not_null()

    return work.with_columns(
        (trans_valid & (prev <= 0) & (cur == 1)).alias("signal_entry_long"),
        (trans_valid & (prev == 1) & (cur <= 0)).alias("signal_exit_long"),
        (trans_valid & (prev >= 0) & (cur == -1)).alias("signal_entry_short"),
        (trans_valid & (prev == -1) & (cur >= 0)).alias("signal_exit_short"),
    ).drop(["_ma_fast", "_ma_slow"])
