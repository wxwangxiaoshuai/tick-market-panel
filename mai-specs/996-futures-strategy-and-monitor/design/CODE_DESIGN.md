# 996 供评审代码设计附录（CODE_DESIGN）

> 关联主方案：[TECH_DESIGN.md](TECH_DESIGN.md) | 性质：**设计示意与审查骨架（未写入生产源码，未执行运行验证）**

本文按模块给出核心类型签名、状态转换、边界分支与关键实现骨架，供架构与代码设计评审使用；外围样板代码（FastAPI 路由胶水、样式类名、重复 getter）已省略，关键不变量与失败处理完整展开。

---

## 1. 期货策略契约与多空归一化

**对应文件**：拟新增 `backend/app/futures/strategy_contract.py`；修改 `backend/app/strategy/engine.py`、`backend/app/strategy/seeds_futures/futures_dual_ma_trend.py`。

**Review 关注点**：
1. `target_position` 缺失前值（`prev is None`）时必须 fail-closed（全 `False`），不得虚构平仓信号；
2. 反手（`-1 → +1` / `+1 → -1`）同时产出平仓 + 开仓两个布尔信号，行级 `signal_direction` 优先展示开仓方向，完整列表放 `signal_directions`；
3. 同 bar 同时命中 `entry_long` 和 `entry_short` 时互斥清零并记录 `WARNING` 日志；
4. `min_days_to_expire` 仅对 `contract_type == "contract"` 生效，`888/999` 放行。

```python
# [设计示意] backend/app/futures/strategy_contract.py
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
    "exchanges": sorted(FUTURES_EXCHANGES),
    "contract_types": ["main"],
    "volume_min": None,
    "volume_max": None,
    "open_interest_min": None,
    "open_interest_max": None,
    "min_days_to_expire": None,
}


def build_futures_basic_filter_expr(
    df: pl.DataFrame,
    bf: dict,
    *,
    as_of: date | None = None,
) -> pl.Expr | None:
    """期货专属基础过滤表达式：严格忽略 A 股过滤键（BR-02）。"""
    exprs: list[pl.Expr] = []

    exchanges = bf.get("exchanges")
    if isinstance(exchanges, list) and exchanges:
        allowed_ex = [str(e).strip().upper() for e in exchanges if e]
        if "exchange" in df.columns:
            exprs.append(pl.col("exchange").cast(pl.Utf8).str.to_uppercase().is_in(allowed_ex))
        else:
            # 兜底：从标准代码后缀 {PRODUCT}{CODE}.{EXCHANGE} 提取交易所
            exprs.append(pl.col("symbol").cast(pl.Utf8).str.split(".").list.last().is_in(allowed_ex))

    contract_types = bf.get("contract_types")
    if isinstance(contract_types, list) and contract_types:
        allowed_ct = [str(ct).strip().lower() for ct in contract_types if ct]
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
        # 仅对具体交割合约生效，888(main)/999(index) 始终放行
        exprs.append(
            (ct_col != "contract")
            | (days_col.is_not_null() & (days_col >= min_days_int))
        )

    return pl.all_horizontal(exprs) if exprs else None


def _contract_type_expr(df: pl.DataFrame) -> pl.Expr:
    if "contract_type" in df.columns:
        return pl.col("contract_type").cast(pl.Utf8).str.to_lowercase()
    return (
        pl.when(pl.col("symbol").str.contains(r"888\."))
        .then(pl.lit("main"))
        .when(pl.col("symbol").str.contains(r"999\."))
        .then(pl.lit("index"))
        .otherwise(pl.lit("contract"))
    )


def derive_four_way_from_target_position(df: pl.DataFrame) -> pl.DataFrame:
    """从 target_position 跃迁派生四向布尔列（BR-01）。

    前提：若 df 含多日历史（date 列），须在过滤 as_of 前调用，或已预计算 prev_target_position。
    无 prev_target_position 或 prev 为 null 时，全部派生为 False（fail-closed）。
    """
    if "target_position" not in df.columns:
        return df

    work = df
    if "prev_target_position" not in work.columns:
        if "date" in work.columns:
            work = work.sort(["symbol", "date"]).with_columns(
                pl.col("target_position").cast(pl.Int8).shift(1).over("symbol").alias("prev_target_position")
            )
        else:
            work = work.with_columns(pl.lit(None, dtype=pl.Int8).alias("prev_target_position"))

    cur = pl.col("target_position").cast(pl.Int8)
    prev = pl.col("prev_target_position").cast(pl.Int8)
    valid = cur.is_not_null() & prev.is_not_null()

    return work.with_columns(
        (valid & (prev <= 0) & (cur == 1)).alias("signal_entry_long"),
        (valid & (prev == 1) & (cur <= 0)).alias("signal_exit_long"),
        (valid & (prev >= 0) & (cur == -1)).alias("signal_entry_short"),
        (valid & (prev == -1) & (cur >= 0)).alias("signal_exit_short"),
    )


def normalize_futures_signals(
    df: pl.DataFrame,
    *,
    strategy_id: str,
) -> tuple[pl.DataFrame, dict[str, list[dict]]]:
    """统一归一化四向信号列，拦截同 bar 多空开仓冲突，生成行级方向与四向命中列表。"""
    if df.is_empty():
        empty_hits = {k: [] for k in ("entry_long", "exit_long", "entry_short", "exit_short")}
        return df, empty_hits

    has_explicit = any(c in df.columns for c in FOUR_WAY_SIGNAL_COLS)
    work = df if has_explicit else derive_four_way_from_target_position(df)

    # 补齐缺失的四向列为 False
    missing_exprs = [
        pl.lit(False).alias(col) for col in FOUR_WAY_SIGNAL_COLS if col not in work.columns
    ]
    if missing_exprs:
        work = work.with_columns(missing_exprs)

    # 布尔归一化 + 同 bar 多空开仓互斥冲突检测（fail-closed）
    el = pl.col("signal_entry_long").fill_null(False).cast(pl.Boolean)
    xl = pl.col("signal_exit_long").fill_null(False).cast(pl.Boolean)
    es = pl.col("signal_entry_short").fill_null(False).cast(pl.Boolean)
    xs = pl.col("signal_exit_short").fill_null(False).cast(pl.Boolean)
    conflict_mask = el & es

    conflict_syms = work.filter(conflict_mask)["symbol"].cast(pl.Utf8).unique().to_list()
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

    # 行级主方向标签（开仓优先于反手附带的平仓）
    work = work.with_columns(
        pl.when(pl.col("signal_entry_long")).then(pl.lit("entry_long"))
        .when(pl.col("signal_entry_short")).then(pl.lit("entry_short"))
        .when(pl.col("signal_exit_long")).then(pl.lit("exit_long"))
        .when(pl.col("signal_exit_short")).then(pl.lit("exit_short"))
        .otherwise(pl.lit(None, dtype=pl.Utf8))
        .alias("signal_direction")
    )

    hits: dict[str, list[dict]] = {}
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


# [设计示意] backend/app/strategy/engine.py — 期货路径精确执行顺序（闭环 P0-1）
def _run_futures_strategy(
    self,
    strategy_id: str,
    s: StrategyDef,
    context: StrategyDataContext,
    *,
    pool: list[str] | None,
    params: dict,
    overrides: dict,
    started_at: float,
) -> StrategyResult:
    as_of = context.as_of
    scoring = effective_scoring(s.meta.get("scoring"), overrides)
    scoring_directions = effective_scoring_directions(overrides)
    current, history = self._materialize_scoring_frames(context.current, context.history, scoring)

    # 1) filter_history 策略：在完整多日窗口求值 → 先派生 target_position 跃迁 → 再切片至 as_of
    if s.filter_history_fn:
        if history is None or history.is_empty():
            return StrategyResult(
                as_of=as_of,
                strategy_id=strategy_id,
                rollover_adjust_applied=context.rollover_adjust_applied,
                rollover_adjust_degraded=bool(context.rollover_adjust_degraded_symbols),
                rollover_adjust_degraded_symbols=list(context.rollover_adjust_degraded_symbols),
            )
        df = s.filter_history_fn(history, params)
        if not any(c in df.columns for c in FOUR_WAY_SIGNAL_COLS) and "target_position" in df.columns:
            df = derive_four_way_from_target_position(df)
        if "date" in df.columns:
            df = df.filter(pl.col("date") == as_of)
    else:
        df = current if current is not None else pl.DataFrame()

    if df.is_empty():
        return StrategyResult(
            as_of=as_of,
            strategy_id=strategy_id,
            rollover_adjust_applied=context.rollover_adjust_applied,
            rollover_adjust_degraded=bool(context.rollover_adjust_degraded_symbols),
            rollover_adjust_degraded_symbols=list(context.rollover_adjust_degraded_symbols),
        )

    # 2) 全量当日帧归一化：先提取平仓信号（防止已持仓合约的平多/平空被开仓流动性过滤误杀）
    df_all_today, pre_hits = normalize_futures_signals(df, strategy_id=strategy_id)
    exit_long_hits = pre_hits["exit_long"]
    exit_short_hits = pre_hits["exit_short"]

    # 3) 期货基础过滤（仅消费期货键，忽略 A 股过滤键）+ pool 过滤
    bf = dict(s.basic_filter) if s.basic_filter else {}
    if overrides.get("basic_filter"):
        bf.update(overrides["basic_filter"])
    if bf and bf.get("enabled", True):
        f_expr = build_futures_basic_filter_expr(df_all_today, bf, as_of=as_of)
        df = df_all_today.filter(f_expr) if f_expr is not None else df_all_today
    else:
        df = df_all_today

    if pool:
        df = df.filter(pl.col("symbol").is_in(pool))

    # 4) 单日 polars_expr 策略过滤（如适用）
    if s.filter_fn:
        df = df.filter(s.filter_fn(df, params))
        df, post_hits = normalize_futures_signals(df, strategy_id=strategy_id)
    else:
        # 多空四向策略保留任一方向命中行
        df = df.filter(pl.col("signal_direction").is_not_null())
        _, post_hits = normalize_futures_signals(df, strategy_id=strategy_id)

    entry_long_hits = post_hits["entry_long"]
    entry_short_hits = post_hits["entry_short"]
    # 5) 通用评分排序、截断与结果封装（复用既有 _apply_scoring / _result_limit）
    ...
```

---

## 2. 主连批量换月复权与降级

**对应文件**：拟新增 `backend/app/futures/strategy_contract.py`（续）；修改 `backend/app/services/screener.py`。

**Review 关注点**：
1. 复权必须在 `compute_indicators` **之前**执行，保证均线/MACD/动量基于复权价，而 `raw_close/raw_high/raw_low` 保留原价；
2. 仅对 `888` 主连执行换月复权；缺少 `futures_rollover` 记录的主连逐个降级为 `raw` 并收集到 `degraded_symbols`，绝不抛异常中断；
3. 期货 `change_pct` 与 `oi_change_pct` 在指标计算后按 `pre_settlement` / `prev_open_interest` 口径显式校正。

```python
# [设计示意] backend/app/futures/strategy_contract.py (续)
def apply_futures_rollover_batch(
    df_hist: pl.DataFrame,
    rollover_df: pl.DataFrame | None,
    *,
    method: str = "back_diff",
) -> tuple[pl.DataFrame, str, tuple[str, ...]]:
    """对期货多合约历史日K批量执行 888 主连换月复权（BR-03）。

    Returns:
        (adjusted_df, applied_method, degraded_main_symbols)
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
        adj_sub = apply_rollover_adjustment(sub, roll_df, method=method)
        parts.append(adj_sub)

    out = pl.concat(parts, how="diagonal_relaxed").sort(["symbol", "date"]) if parts else df_hist
    return out, method, tuple(degraded)


def attach_futures_derived_metrics(df: pl.DataFrame) -> pl.DataFrame:
    """校正期货昨结涨跌幅与持仓量变化率（BR-04）。

    - change_pct: (raw_close - pre_settlement) / pre_settlement；缺 pre_settlement 降级 prev_close
    - oi_change_pct: oi_change / prev_open_interest；prev_open_interest <= 0 或缺失返回 null
    """
    if df.is_empty():
        return df

    price_col = pl.col("raw_close") if "raw_close" in df.columns else pl.col("close")
    has_pre_settle = (
        pl.col("pre_settlement").is_not_null() & (pl.col("pre_settlement") > 0)
        if "pre_settlement" in df.columns
        else pl.lit(False)
    )
    has_prev_close = (
        pl.col("prev_close").is_not_null() & (pl.col("prev_close") > 0)
        if "prev_close" in df.columns
        else pl.lit(False)
    )
    base = (
        pl.when(has_pre_settle).then(pl.col("pre_settlement"))
        .when(has_prev_close).then(pl.col("prev_close"))
        .otherwise(pl.lit(None, dtype=pl.Float64))
    )
    change_pct_expr = (
        pl.when(base.is_not_null() & (base > 0))
        .then((price_col - base) / base)
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias("change_pct")
    )

    if "open_interest" in df.columns and "oi_change" in df.columns:
        prev_oi = pl.col("open_interest") - pl.col("oi_change")
        oi_pct_expr = (
            pl.when(prev_oi.is_not_null() & (prev_oi > 0) & pl.col("oi_change").is_not_null())
            .then(pl.col("oi_change") / prev_oi)
            .otherwise(pl.lit(None, dtype=pl.Float64))
            .alias("oi_change_pct")
        )
    else:
        oi_pct_expr = pl.lit(None, dtype=pl.Float64).alias("oi_change_pct")

    return df.with_columns(change_pct_expr, oi_pct_expr)
```

---

## 3. 期货监控规则引擎与重启恢复

**对应文件**：修改 `backend/app/strategy/monitor_rules.py`、`backend/app/strategy/monitor.py`、`backend/app/services/futures_quote_worker.py`、`backend/app/services/quote_service.py`。

**Review 关注点**：
1. 规则校验拦截期货非法类型（禁止 `ladder/sector/abnormal/volume_delta`）与非法 `expire_lead_days`（必须在 `1..60`）；
2. `trading_date` 去重覆盖夜盘跨零点（23:55 与次日 00:05 同属周二 `trading_date`），重启后通过 `restore_futures_dedup_state` 从 `alerts.jsonl` 恢复；
3. 短周期 `cooldown_seconds` 使用单调时钟（或测试注入 `mono_now`）计算流逝秒数，跨 00:00 不清零；
4. `futures_lifecycle` 直读维表/换月表，不受 120 实时订阅上限限制；
5. 告警正文严格中文化，无英文内部枚举泄露。

```python
# [设计示意] backend/app/strategy/monitor_rules.py (增量校验片段)
FUTURES_RULE_TYPES = frozenset({"strategy", "signal", "price", "futures_lifecycle"})
FUTURES_SCOPES = frozenset({"symbols", "watchlist_group", "all_main", "all"})
FUTURES_LIFECYCLE_SCOPES = frozenset({"symbols", "watchlist_group", "all_main"})
FUTURES_STRATEGY_NOTIFY_EVENTS = frozenset({
    "entry_long", "exit_long", "entry_short", "exit_short",
    "pool_entry", "pool_exit",
})


def _validate_futures_rule(rule: dict) -> None:
    rtype = rule.get("type")
    if rtype not in FUTURES_RULE_TYPES:
        raise ValueError(f"期货监控仅支持 {sorted(FUTURES_RULE_TYPES)} 类型")
    scope = rule.get("scope", "symbols")
    if rtype == "futures_lifecycle":
        if scope not in FUTURES_LIFECYCLE_SCOPES:
            raise ValueError("到期与换月提醒仅支持指定合约、期货自选或全部主力合约")
        notify_expire = bool(rule.get("notify_expire", True))
        notify_rollover = bool(rule.get("notify_rollover", True))
        if not notify_expire and not notify_rollover:
            raise ValueError("到期与换月提醒至少勾选一项（临近到期提醒或主力换月提醒）")
        if notify_expire:
            lead = rule.get("expire_lead_days", 10)
            if isinstance(lead, bool) or not isinstance(lead, int) or not (1 <= lead <= 60):
                raise ValueError("临近到期提前天数必须是 1 到 60 之间的整数")
    elif scope not in FUTURES_SCOPES:
        raise ValueError(f"期货监控不支持作用域 {scope!r}")
```

```python
# [设计示意] backend/app/strategy/monitor.py (期货重启恢复 + 生命周期评估 + 文案格式化)
FUTURES_DIRECTION_LABELS: dict[str, str] = {
    "entry_long": "开多",
    "exit_long": "平多",
    "entry_short": "开空",
    "exit_short": "平空",
    "pool_entry": "进入策略结果",
    "pool_exit": "移出策略结果",
}


class MonitorRuleEngine:
    # 现有属性省略，新增：
    # self._history_loader_futures: Callable[[_dt.date, int, str], tuple[pl.DataFrame, tuple[str, ...]]] | None = None
    # self._futures_instruments_loader: Callable[[], pl.DataFrame] | None = None
    # self._futures_rollover_loader: Callable[[], pl.DataFrame] | None = None
    # self._futures_lifecycle_seen: dict[tuple[str, str, str], str] = {}   # (rule_id, symbol, ev_type) -> td_iso
    # self._futures_lifecycle_eval_key: tuple[str, int] | None = None      # (td_iso, rules_version)

    def restore_futures_dedup_state(self, data_dir: Path, trading_date: _dt.date) -> int:
        """重启恢复：从 AlertStore 加载当前 trading_date 已发出的期货去重键（BR-06, AC-08）。"""
        from app.services import alert_store

        td_iso = trading_date.isoformat()
        restored = 0
        for ev in alert_store.list_recent(data_dir, days=2):
            if ev.get("asset_type") != "futures" or ev.get("trading_date") != td_iso:
                continue
            rule_id = str(ev.get("rule_id") or "")
            symbol = str(ev.get("symbol") or "")
            ev_type = str(ev.get("type") or "")
            if not rule_id or not symbol or not ev_type:
                continue
            if ev.get("source") == "strategy" and ev.get("strategy_id"):
                key = (rule_id, str(ev["strategy_id"]), "futures", ev_type, symbol)
                self._strategy_signal_seen[key] = td_iso
                restored += 1
            elif ev.get("source") == "futures_lifecycle":
                self._futures_lifecycle_seen[(rule_id, symbol, ev_type)] = td_iso
                restored += 1
        return restored

    def evaluate_futures_lifecycle(
        self,
        trading_date: _dt.date,
        *,
        now: float | None = None,
    ) -> list[dict]:
        """评估期货合约临近到期与主力换月提醒（BR-05, AC-07）。"""
        td_iso = trading_date.isoformat()
        eval_key = (td_iso, self._rules_version)
        if self._futures_lifecycle_eval_key == eval_key:
            return []

        rules = [
            r for r in list(self._rules.values())
            if r.get("enabled", True)
            and r.get("asset_type") == "futures"
            and r.get("type") == "futures_lifecycle"
        ]
        if not rules:
            self._futures_lifecycle_eval_key = eval_key
            return []

        inst_df = self._futures_instruments_loader() if self._futures_instruments_loader else pl.DataFrame()
        roll_df = self._futures_rollover_loader() if self._futures_rollover_loader else pl.DataFrame()
        ts_now = time.time() if now is None else now
        events: list[dict] = []

        for rule in rules:
            try:
                scope_syms = self._resolve_futures_lifecycle_scope(rule, inst_df)
                if not scope_syms:
                    continue
                # 1. 临近到期提醒
                if rule.get("notify_expire", True) and not inst_df.is_empty():
                    lead_days = int(rule.get("expire_lead_days", 10))
                    for row in inst_df.filter(pl.col("symbol").is_in(list(scope_syms))).iter_rows(named=True):
                        exp = row.get("expire_date")
                        if not isinstance(exp, _dt.date):
                            continue
                        remain = (exp - trading_date).days
                        if not (0 <= remain <= lead_days):
                            continue
                        sym = str(row["symbol"])
                        seen_key = (rule["id"], sym, "futures_expire")
                        if self._futures_lifecycle_seen.get(seen_key) == td_iso:
                            continue
                        self._futures_lifecycle_seen[seen_key] = td_iso
                        msg = (
                            f"合约临近到期（剩余 {remain} 天，到期日 {exp.isoformat()}），"
                            "请留意移仓或平仓风险"
                        )
                        events.append(self._build_futures_lifecycle_event(
                            rule, "futures_expire", sym, row.get("name"), msg, td_iso, ts_now
                        ))
                # 2. 主力换月提醒
                if rule.get("notify_rollover", True) and not roll_df.is_empty():
                    today_rolls = roll_df.filter(pl.col("trade_date") == trading_date)
                    for row in today_rolls.iter_rows(named=True):
                        main_sym = str(row.get("main_symbol") or "")
                        from_sym = str(row.get("from_symbol") or "")
                        to_sym = str(row.get("to_symbol") or "")
                        if not (main_sym in scope_syms or from_sym in scope_syms or to_sym in scope_syms):
                            continue
                        seen_key = (rule["id"], main_sym, "futures_rollover")
                        if self._futures_lifecycle_seen.get(seen_key) == td_iso:
                            continue
                        self._futures_lifecycle_seen[seen_key] = td_iso
                        msg = f"主力合约已由 {from_sym} 切换至 {to_sym}（交易日 {td_iso}）"
                        events.append(self._build_futures_lifecycle_event(
                            rule, "futures_rollover", main_sym, self._name_map.get(main_sym), msg, td_iso, ts_now
                        ))
            except Exception as exc:  # noqa: BLE001
                logger.warning("期货生命周期规则评估失败 %s: %s", rule.get("id"), exc)

        self._futures_lifecycle_eval_key = eval_key
        return events

    def _new_futures_strategy_signals(
        self,
        pool_key: tuple[str, str, str],
        event_type: str,
        trading_date: _dt.date,
        hits: list[dict],
    ) -> set[str]:
        """期货四向策略信号去重（闭环 P1-2）：以 trading_date + _strategy_signal_seen 为权威判据。

        - 不吞首轮新信号（满足 AC-05）；
        - 同一 trading_date 内已发过或重启恢复预填的键直接抑制（满足 AC-08）；
        - 跨新 trading_date 自动重置。
        """
        rule_id, strategy_id, asset_type = pool_key
        td_iso = trading_date.isoformat()
        fresh: set[str] = set()
        for hit in hits:
            sym = str(hit.get("symbol") or "")
            if not sym:
                continue
            seen_key = (rule_id, strategy_id, asset_type, event_type, sym)
            if self._strategy_signal_seen.get(seen_key) == td_iso:
                continue
            self._strategy_signal_seen[seen_key] = td_iso
            fresh.add(sym)
        return fresh


# [设计示意] backend/app/api/screener.py:561 — 防止期货/ETF 污染股票盘后缓存（闭环 P1-1）
# if req.timeframe == "1d" and req.asset_type == "stock":
#     _update_cache_strategy(...)

# [设计示意] backend/app/services/quote_service.py:64 — 防止期货中文文案重复拼接现价（闭环 P1-2）
def _body_with_quote(body: str, ev: dict) -> str:
    if "现价 " in body:
        return body
    quote_tail = format_alert_quote(ev.get("price"), ev.get("change_pct"))
    if not quote_tail or body.endswith(quote_tail):
        return body
    return f"{body} · {quote_tail}"
```

---

## 4. 前端核心类型与状态流转示意

**对应文件**：`frontend/src/lib/api.ts`、`frontend/src/pages/Screener.tsx`、`frontend/src/components/monitor/RuleEditor.tsx`。

**Review 关注点**：
1. 所有新增类型字段均可选（`?`），保证存量股票/ETF 组件零编译错误；
2. `Screener.tsx` 切换 `assetType` 时清空 `activeStrategy` 与 `result`，防止跨资产结果串台；
3. `RuleEditor.tsx` 切换至 `futures` 时自动重置不兼容字段并收紧表单校验。

```ts
// [设计示意] frontend/src/lib/api.ts (增量类型定义)
export type FuturesSignalDirection = 'entry_long' | 'exit_long' | 'entry_short' | 'exit_short'
export type RolloverAdjustMethod = 'back_diff' | 'back_ratio' | 'raw'

export type StrategyNotifyEvent =
  | 'buy_signal' | 'sell_signal' | 'pool_entry' | 'pool_exit'
  | 'entry_long' | 'exit_long' | 'entry_short' | 'exit_short'

export interface ScreenerResult {
  as_of: string
  strategy: string | null
  rows: any[]
  total: number
  elapsed_ms: number
  rollover_adjust_applied?: RolloverAdjustMethod | null
  rollover_adjust_degraded?: boolean
  rollover_adjust_degraded_symbols?: string[]
}

export interface StrategyDetail {
  // ... 既有字段不变
  rollover_adjust?: RolloverAdjustMethod
  entry_long_signals?: string[]
  exit_long_signals?: string[]
  entry_short_signals?: string[]
  exit_short_signals?: string[]
}

export interface MonitorRule {
  // ... 既有字段不变
  type:
    | 'strategy' | 'signal' | 'price' | 'market' | 'ladder'
    | 'sector' | 'abnormal' | 'volume_delta' | 'date' | 'futures_lifecycle'
  asset_type?: 'stock' | 'etf' | 'index' | 'futures'
  scope: 'symbols' | 'all' | 'sector' | 'watchlist_group' | 'all_main'
  notify_expire?: boolean
  notify_rollover?: boolean
  expire_lead_days?: number
}

export interface AlertEvent {
  // ... 既有字段不变
  asset_type?: 'stock' | 'etf' | 'index' | 'futures'
  trading_date?: string
  pre_settlement_degraded?: boolean
}
```
