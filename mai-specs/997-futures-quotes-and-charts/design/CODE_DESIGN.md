# 期货夜盘实时行情、指标流水线与看盘视图 — 供评审代码设计（Code Design）

> 所属方案：[TECH_DESIGN.md](TECH_DESIGN.md) | 状态：设计示意（尚未写入生产源码，未执行测试） | 用途：供架构与代码评审核对核心数据结构、状态机不变量、边界分支与金融口径

---

## 1. 夜盘会话状态机与三层订阅池

### 1.1 会话活跃判定与安全交易日解析

- **拟修改文件**：`backend/app/futures/sessions.py`（复用现有 `SessionProfile`、`SESSION_TEMPLATES`、`ensure_beijing_naive`、`resolve_trading_date`、`has_night_session_on`）
- **审查重点**：
  1. 现有 `_build_trading_day_checker` 对有界 `trading_days` 集合在 `d > max_day` 时抛 `ValueError`，因此新增 `build_unbounded_trading_day_fn(known_days)`：在 `[min_day, max_day]` 查表，超过 `max_day` 回退 `d.weekday() < 5`，所有实时/API 入口统一传 `is_trading_day_fn=`；
  2. 跨零点夜盘（`00:00–02:30`）必须检验**前一自然日**的 `has_night_session_on(prev_cal, profile)`；
  3. `resolve_active_trading_date` 显式判断 `06:00 <= t < 18:00 and not checker(cal)` 才向前回退至最近已完成交易日，绝不用宽泛 `except ValueError` 吞掉日历越界异常。

```python
# 设计示意：backend/app/futures/sessions.py（新增纯函数，零全局状态）
from datetime import date, datetime, time, timedelta
from typing import Callable, Collection


def build_unbounded_trading_day_fn(
    known_trading_days: Collection[date] | None,
) -> Callable[[date], bool]:
    """将有限历史交易日集合转为无界判定器：已知区间内精确查表，超过 max_day 回退工作日。"""
    days = frozenset(known_trading_days) if known_trading_days else frozenset()
    if not days:
        return lambda d: d.weekday() < 5
    min_day, max_day = min(days), max(days)

    def _check(d: date) -> bool:
        if min_day <= d <= max_day:
            return d in days
        return d.weekday() < 5

    return _check


def _in_window(t: time, start: time, end: time) -> bool:
    """闭区间判定；end == time(0, 0) 表示 24:00（即当晚 23:59:59.999999）。"""
    if end == time(0, 0):
        return t >= start
    return start <= t <= end


def is_profile_active_at(
    dt: datetime,
    profile: SessionProfile | str,
    *,
    trading_days: Collection[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
) -> bool:
    """判断北京时刻 dt 是否处于该 SessionProfile 的开盘窗口内。"""
    bj = ensure_beijing_naive(dt)
    prof = SessionProfile(profile)
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    t = bj.time()
    cal = bj.date()

    for win in SESSION_TEMPLATES[prof]:
        if not win.is_night:
            if checker(cal) and _in_window(t, win.start, win.end):
                return True
        elif win.start >= NIGHT_START_CUTOFF:
            # 夜盘前半段（21:00 ~ 23:00 / 24:00）：检查当日傍晚是否有夜盘
            if has_night_session_on(cal, prof, is_trading_day_fn=checker):
                if _in_window(t, win.start, win.end):
                    return True
        else:
            # 夜盘凌晨段（00:00 ~ 01:00 / 02:30）：检查前一自然日傍晚是否有夜盘
            prev_cal = cal - timedelta(days=1)
            if has_night_session_on(prev_cal, prof, is_trading_day_fn=checker):
                if _in_window(t, win.start, win.end):
                    return True
    return False


def active_profiles_at(
    dt: datetime,
    *,
    trading_days: Collection[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
) -> tuple[str, frozenset[SessionProfile]]:
    """返回 (session_state, active_profiles)。

    - 10:20 -> ('day_trading', {CFFEX_EQUITY, CFFEX_BOND})（商品休盘、中金所连续交易）
    - 12:00 / 03:00 -> ('closed', frozenset())
    - 21:15 -> ('night_trading', {NIGHT_2300, NIGHT_0100, NIGHT_0230})
    - 23:30 -> ('night_trading', {NIGHT_0100, NIGHT_0230})
    - 01:30 -> ('night_trading', {NIGHT_0230})
    """
    bj = ensure_beijing_naive(dt)
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    active = frozenset(
        p for p in SessionProfile
        if is_profile_active_at(bj, p, is_trading_day_fn=checker)
    )
    if not active:
        return "closed", active
    t = bj.time()
    is_night = t >= NIGHT_START_CUTOFF or t < EARLY_MORNING_CUTOFF
    return ("night_trading" if is_night else "day_trading"), active


def resolve_active_trading_date(
    dt: datetime,
    *,
    trading_days: Collection[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
) -> date:
    """面向实时快照与前端分时默认日期的安全交易日解析。

    - 交易日白天 / 夜盘（含周五夜盘与周六凌晨）：严格同 resolve_trading_date；
    - 周末/节假日白天（06:00 <= t < 18:00 且非交易日）：显式向前回退至最近已完成交易日。
    """
    bj = ensure_beijing_naive(dt)
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    t, cal = bj.time(), bj.date()
    if EARLY_MORNING_CUTOFF <= t < NIGHT_START_CUTOFF and not checker(cal):
        cur = cal - timedelta(days=1)
        for _ in range(30):
            if checker(cur):
                return cur
            cur -= timedelta(days=1)
        return cal
    return resolve_trading_date(bj, is_trading_day_fn=checker)
```

### 1.2 三层去重订阅池与租约隔离

- **拟修改文件**：`backend/app/services/quote_demand.py`
- **拟新增文件**：`backend/app/services/futures_quote_worker.py`
- **审查重点**：
  1. `QuoteDemand.symbols()` 必须过滤掉期货代码，确保 A 股 `_wanted_quotes()` 行为零变化；
  2. 截断严格遵循 `当前聚焦 > 期货自选 > 主力报价层`，且先按 `active_profiles` 过滤再计入上限，避免休盘品种挤占夜盘活跃品种名额。

```python
# 设计示意：backend/app/services/quote_demand.py（局部变更）
from app.futures.symbols import is_futures_symbol

def _is_valid_symbol(s: str) -> bool:
    return bool(_SYMBOL.fullmatch(s) or is_futures_symbol(s))

# subscribe() 中将 _SYMBOL.fullmatch(s) 改为 _is_valid_symbol(s)
# symbols() 返回值过滤非期货：
#   return {s for s in merged if not is_futures_symbol(s)}

def focus_futures_symbols(self) -> list[str]:
    """仅返回当前未过期 client lease 中的期货合约（已按代码排序保证确定性）。"""
    now = time.monotonic()
    with self._lock:
        self._expire(now)
        syms = {s for _, group in self._leases.values() for s in group if is_futures_symbol(s)}
    return sorted(syms)
```

```python
# 设计示意：backend/app/services/futures_quote_worker.py（三层订阅池构建）
from dataclasses import dataclass

@dataclass(frozen=True)
class SubscriptionPlan:
    symbols: list[str]
    candidate_count: int
    limit: int
    truncated: bool


def build_subscription_pool(
    *,
    focus_symbols: list[str],
    watchlist_symbols: list[str],
    main_symbols: list[str],
    include_main: bool,
    active_profiles: frozenset[SessionProfile],
    profile_map: dict[str, SessionProfile],
    limit: int,
) -> SubscriptionPlan:
    """按 当前聚焦 > 期货自选 > 主力报价层(可选) 去重、按活跃时段过滤并按上限截断。"""
    if not active_profiles or limit <= 0:
        return SubscriptionPlan(symbols=[], candidate_count=0, limit=limit, truncated=False)

    ordered_layers: list[list[str]] = [focus_symbols, watchlist_symbols]
    if include_main:
        ordered_layers.append(main_symbols)

    seen: set[str] = set()
    active_candidates: list[str] = []
    for layer in ordered_layers:
        for raw_sym in layer:
            sym = raw_sym.strip().upper()
            if not sym or sym in seen:
                continue
            seen.add(sym)
            prof = profile_map.get(sym)
            if prof is None:
                # 维表尚未同步该合约时，按交易所默认结构性时段兜底（不硬编码品种）
                prof = _fallback_profile_for_exchange(sym)
            if prof in active_profiles:
                active_candidates.append(sym)

    candidate_count = len(active_candidates)
    truncated = candidate_count > limit
    return SubscriptionPlan(
        symbols=active_candidates[:limit],
        candidate_count=candidate_count,
        limit=limit,
        truncated=truncated,
    )
```

---

## 2. 期货实时轮询与增量刷新热路径

- **拟新增文件**：`backend/app/services/futures_quote_worker.py`
- **审查重点**：
  1. 网络拉取 `provider.get_futures_realtime(plan.symbols)` 必须在锁外执行；
  2. 盘中/夜盘写入日 K 强制 `settlement_price = None`，严禁伪造官方结算价；
  3. 交易日以服务端 `default_td = resolve_trading_date(now_bj, is_trading_day_fn=...)` 为权威（仅当供应商返回 `trading_date >= default_td` 才采信），周五夜盘落入下周一分区，绝不覆盖周五日盘；
  4. 异常时保留 `_latest_quotes` 不清空，切状态为 `degraded`，绝不静默切换数据源。

```python
# 设计示意：backend/app/services/futures_quote_worker.py（单轮拉取核心分支）
class FuturesQuoteWorker:
    def _poll_once(self, now_bj: datetime) -> bool:
        """执行单轮期货快照拉取与增量刷新；返回是否广播了新行情。"""
        # 1. 能力路由校验（不静默跨源回退）
        provider_name = preferences.get_futures_realtime_provider()
        provider = self._resolve_provider(provider_name)
        if provider is None:
            self._set_status(
                session_state="unavailable",
                provider_name=provider_name,
                provider_usable=False,
                degraded_reason=None,
            )
            return False

        # 2. 会话状态机判定（使用无界 is_trading_day_fn，防止夜盘查次日抛 ValueError）
        is_td_fn = self._get_trading_day_fn_cached()
        session_state, active_profiles = active_profiles_at(now_bj, is_trading_day_fn=is_td_fn)
        if session_state == "closed":
            self._flush_pending_to_disk_if_needed()
            self._set_status(
                session_state="closed",
                next_open=next_open_label(now_bj, is_trading_day_fn=is_td_fn),
                provider_name=provider_name,
                provider_usable=True,
                subscribed_count=0,
                candidate_count=0,
                truncated=False,
            )
            return False

        # 3. 构建三层订阅池（读缓存维表 + 自选 + 焦点租约）
        plan = self._build_current_plan(active_profiles)
        if not plan.symbols:
            self._set_status(
                session_state=session_state,
                provider_name=provider_name,
                provider_usable=True,
                subscribed_count=0,
                candidate_count=0,
                truncated=False,
            )
            return False

        # 4. 锁外拉取快照（异常隔离：保留上次有效缓存）
        try:
            raw_records = provider.get_futures_realtime(plan.symbols)
            if raw_records is None:
                raise RuntimeError("provider returned None")
        except Exception as exc:  # noqa: BLE001
            logger.warning("期货实时行情拉取失败（保留上次有效快照）: %s", type(exc).__name__)
            self._set_status(
                session_state="degraded",
                provider_name=provider_name,
                provider_usable=True,
                subscribed_count=len(plan.symbols),
                candidate_count=plan.candidate_count,
                truncated=plan.truncated,
                degraded_reason=f"{type(exc).__name__}: {str(exc)[:120]}",
            )
            return False

        # 5. 标准化与按期货 trading_date 归属（服务端 default_td 为权威，盘中强制 settlement_price=None）
        now_ms = int(now_bj.timestamp() * 1000)
        default_td = resolve_trading_date(now_bj, is_trading_day_fn=is_td_fn)
        # 仅当供应商返回的 trading_date >= default_td 时才采信，防止第三方源夜盘误填自然日污染周五日K
        daily_rows = self._normalize_live_rows(raw_records, authoritative_td=default_td, quote_ts=now_ms)
        if not daily_rows:
            return False

        # 6. 增量计算期货 enriched（仅 join 内存 _prev_day_cache，O(N) 不扫全历史）
        daily_df = pl.DataFrame(daily_rows, schema=FUTURES_DAILY_STORAGE_SCHEMA)
        prev_day_df = self._get_prev_day_frame(default_td)
        specs_df = self._get_resolved_specs_frame()
        enriched_df, degraded_syms = compute_futures_enriched_incremental(
            daily_df, prev_day_df=prev_day_df, instruments_df=specs_df
        )

        # 7. 原子替换内存快照（只合并更新本轮合约，不丢失休盘/历史有效合约）
        self._atomic_merge_snapshot(enriched_df, degraded_syms=degraded_syms)

        # 8. 节流落盘（仅 upsert 当前 trading_date 分区，不碰历史分区）
        self._persist_live_frames(daily_df, enriched_df, force=False)

        # 9. 更新运行态并广播独立 SSE 事件
        self._set_status(
            session_state=session_state,
            next_open=None,
            provider_name=provider_name,
            provider_usable=True,
            subscribed_count=len(plan.symbols),
            candidate_count=plan.candidate_count,
            truncated=plan.truncated,
            degraded_reason=None,
            last_update=now_ms,
        )
        self._on_updated()  # 触发 QuoteService._broadcast_futures_quote_updated()
        return True
```

> 省略边界说明：`_normalize_live_rows` 中过滤 `last_price is None or not math.isfinite(last_price) or last_price <= 0` 的单条脏数据；`_persist_live_frames` 按 `FLUSH_INTERVAL_S = 15.0` 节流写盘，在 `stop()` 或进入 `closed` 时 `force=True` 强制落盘。

---

## 3. 期货 `enriched` 指标流水线

- **拟新增文件**：`backend/app/indicators/futures_pipeline.py`
- **审查重点**：
  1. `limit_up_price` 向下取整 `floor`、`limit_down_price` 向上取整 `ceil`，且通过 `1e-9` 容差消除二进制浮点表示误差；
  2. `pre_settlement` 缺失或 `<= 0` 时仅显式降级 `prev_close`，记录告警日志并向调用方返回 `degraded_symbols`；
  3. 输出列严格匹配 `FUTURES_ENRICHED_STORAGE_SCHEMA`，不计算 `turnover_rate`。

```python
# 设计示意：backend/app/indicators/futures_pipeline.py
import logging
import polars as pl
from app.parquet import FUTURES_ENRICHED_STORAGE_SCHEMA

logger = logging.getLogger(__name__)
_EPS = 1e-9


def _attach_futures_limits_and_oi(
    df: pl.DataFrame,
    instruments_df: pl.DataFrame | None,
) -> tuple[pl.DataFrame, set[str]]:
    """要求 df 已含 prev_close、prev_open_interest 列。"""
    if instruments_df is not None and not instruments_df.is_empty():
        spec_cols = instruments_df.select(["symbol", "limit_ratio", "price_tick"]).unique(
            subset=["symbol"], keep="last"
        )
        work = df.join(spec_cols, on="symbol", how="left")
    else:
        work = df.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("limit_ratio"),
            pl.lit(None, dtype=pl.Float64).alias("price_tick"),
        )

    has_pre_settle = pl.col("pre_settlement").is_not_null() & (pl.col("pre_settlement") > 0)
    has_prev_close = pl.col("prev_close").is_not_null() & (pl.col("prev_close") > 0)
    degraded_expr = (~has_pre_settle) & has_prev_close

    base_price = pl.when(has_pre_settle).then(pl.col("pre_settlement")).when(has_prev_close).then(
        pl.col("prev_close")
    ).otherwise(pl.lit(None, dtype=pl.Float64))

    valid_limit = (
        base_price.is_not_null()
        & pl.col("limit_ratio").is_not_null()
        & (pl.col("limit_ratio") > 0)
        & pl.col("price_tick").is_not_null()
        & (pl.col("price_tick") > 0)
    )

    limit_up = (
        pl.when(valid_limit)
        .then(((base_price * (1.0 + pl.col("limit_ratio")) / pl.col("price_tick")) + _EPS).floor() * pl.col("price_tick"))
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .round(8)
        .alias("limit_up_price")
    )
    limit_down = (
        pl.when(valid_limit)
        .then(((base_price * (1.0 - pl.col("limit_ratio")) / pl.col("price_tick")) - _EPS).ceil() * pl.col("price_tick"))
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .round(8)
        .alias("limit_down_price")
    )
    oi_change = (
        pl.when(pl.col("open_interest").is_not_null() & pl.col("prev_open_interest").is_not_null())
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
        degraded_expr.alias("_pre_settlement_degraded"),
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
        pl.col(col).cast(dtype) for col, dtype in FUTURES_ENRICHED_STORAGE_SCHEMA.items()
    ])
    return final_df, degraded_syms


def compute_futures_enriched(
    daily_df: pl.DataFrame,
    instruments_df: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, set[str]]:
    """全量/窗口计算期货 enriched（按 symbol, date 排序，跳过换手率与股票复权）。"""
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
    prev_day_df: pl.DataFrame,
    instruments_df: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, set[str]]:
    """实时轮询增量热路径：仅 join 上一交易日的 prev_close 与 prev_open_interest。"""
    if today_df.is_empty():
        return pl.DataFrame(schema=FUTURES_ENRICHED_STORAGE_SCHEMA), set()
    joined = today_df.join(
        prev_day_df.select(["symbol", "prev_close", "prev_open_interest"]),
        on="symbol",
        how="left",
    )
    return _attach_futures_limits_and_oi(joined, instruments_df)
```

---

## 4. 前端动态分时轴、乘数均价与 OI 副图

### 4.1 6 类 `session_profile` 分时轴骨架与乘数均价线

- **拟修改文件**：`frontend/src/lib/intraday-chart.ts`
- **审查重点**：
  1. `NIGHT_0100` / `NIGHT_0230` 跨零点（`21:00–23:59` 衔接 `00:00–01:00/02:30`），无重复槽位；
  2. 夜盘与日盘交界处返回精确 `daySplitIndex`，供 `EChartsIntraday` 绘制淡虚线分隔；
  3. 期货均价线严格校验 `multiplier > 0` 且**全部前序与当根 `amount` 有限**，任一缺失/无效时整条返回全 `null`（绝不回退 `volume * 100`）；A 股/ETF 原逻辑 100% 不变。

```ts
// 设计示意：frontend/src/lib/intraday-chart.ts（新增与扩展）
export type FuturesSessionProfile =
  | 'DAY_COMMODITY'
  | 'NIGHT_2300'
  | 'NIGHT_0100'
  | 'NIGHT_0230'
  | 'CFFEX_EQUITY'
  | 'CFFEX_BOND'

export interface FuturesSessionAxis {
  times: string[]
  /** 夜盘切入日盘的第一个槽位索引（如 '09:00'）；纯日盘品种为 null */
  daySplitIndex: number | null
}

function rangeMinutes(startH: number, startM: number, endH: number, endM: number): string[] {
  const out: string[] = []
  const start = startH * 60 + startM
  const end = endH * 60 + endM
  for (let m = start; m <= end; m++) {
    const h = Math.floor(m / 60) % 24
    const mm = m % 60
    out.push(`${String(h).padStart(2, '0')}:${String(mm).padStart(2, '0')}`)
  }
  return out
}

const COMMODITY_DAY_SLOTS = [
  ...rangeMinutes(9, 0, 10, 15),
  ...rangeMinutes(10, 30, 11, 30),
  ...rangeMinutes(13, 30, 15, 0),
]

export function generateFuturesSessionAxis(profile: FuturesSessionProfile): FuturesSessionAxis {
  switch (profile) {
    case 'DAY_COMMODITY':
      return { times: [...COMMODITY_DAY_SLOTS], daySplitIndex: null }
    case 'NIGHT_2300': {
      const night = rangeMinutes(21, 0, 23, 0)
      return { times: [...night, ...COMMODITY_DAY_SLOTS], daySplitIndex: night.length }
    }
    case 'NIGHT_0100': {
      const night = [...rangeMinutes(21, 0, 23, 59), ...rangeMinutes(0, 0, 1, 0)]
      return { times: [...night, ...COMMODITY_DAY_SLOTS], daySplitIndex: night.length }
    }
    case 'NIGHT_0230': {
      const night = [...rangeMinutes(21, 0, 23, 59), ...rangeMinutes(0, 0, 2, 30)]
      return { times: [...night, ...COMMODITY_DAY_SLOTS], daySplitIndex: night.length }
    }
    case 'CFFEX_EQUITY':
      return {
        times: [...rangeMinutes(9, 30, 11, 30), ...rangeMinutes(13, 0, 15, 0)],
        daySplitIndex: null,
      }
    case 'CFFEX_BOND':
      return {
        times: [...rangeMinutes(9, 30, 11, 30), ...rangeMinutes(13, 0, 15, 15)],
        daySplitIndex: null,
      }
  }
}

export function computeIntradayAverage(
  data: MinuteKlineRow[],
  assetType?: 'stock' | 'etf' | 'index' | 'futures',
  multiplier?: number | null,
): (number | null)[] {
  if (assetType === 'index') return data.map(() => null)

  if (assetType === 'futures') {
    if (multiplier == null || !Number.isFinite(multiplier) || multiplier <= 0) {
      return data.map(() => null)
    }
    // 严格遵守 BR-05 / AC-06：任意行缺失有效 amount 时整条均价线置 null 不绘线
    const allAmountValid = data.every(
      row => row.amount != null && Number.isFinite(row.amount) && row.amount >= 0,
    )
    if (!allAmountValid) return data.map(() => null)

    let cumVol = 0
    let cumAmt = 0
    return data.map(row => {
      cumVol += row.volume
      cumAmt += row.amount as number
      return cumVol > 0 ? cumAmt / (cumVol * multiplier) : null
    })
  }

  // 既有 A 股 / ETF 路径保持 100% 不变
  let volume = 0
  let amount = 0
  let amountValid = true
  return data.map(row => {
    if (row.amount == null || !Number.isFinite(row.amount)) amountValid = false
    else amount += row.amount
    volume += row.volume * 100
    return amountValid && volume > 0 ? amount / volume : null
  })
}

export function pricePrecisionFromTick(priceTick?: number | null): number {
  if (priceTick == null || !Number.isFinite(priceTick) || priceTick <= 0) return 2
  const text = priceTick.toFixed(6).replace(/0+$/, '')
  const dot = text.indexOf('.')
  return dot === -1 ? 0 : text.length - dot - 1
}
```

### 4.2 K 线持仓量（OI 折线 + 日增仓柱）双轴副图（适配 `EChartsCandlestick` 动态 `yAxes` 分配）

- **拟修改文件**：`frontend/src/components/EChartsCandlestick.tsx`、`frontend/src/lib/chart-indicators.ts`
- **审查重点**：
  1. 现有 `EChartsCandlestick.tsx:669-713` 硬编码 `const yAxisIdx = i + 1`，无法直接承载双轴副图；须改为 `leftYAxisIdx = yAxes.length` 动态分配，并在 `SubChartDef` 增加可选 `rightYAxisConfig`，通过系列临时属性 `yAxisSlot?: 'left' | 'right'` 绑定左右轴（渲染前剥离），确保同时开启「持仓量 + 成交量/MACD」时后续副图轴索引零错位；
  2. `oi` 副图在 `SUB_CHART_META` 标记 `futuresOnly: true`，股票/ETF 工具栏自动过滤；
  3. 同步新增可选 `priceTick?: number | null` prop，优先使用 `pricePrecisionFromTick(priceTick)` 格式化主图与光标价格。

```ts
// 设计示意：frontend/src/components/EChartsCandlestick.tsx（SubChartDef 与动态 yAxis 分配）
interface SubChartDef {
  label: string
  buildSeries: (data: OHLC[], context: SubChartContext) => Array<Record<string, any> & { yAxisSlot?: 'left' | 'right' }>
  yAxisConfig?: Record<string, any>
  rightYAxisConfig?: Record<string, any>
}

// 副图循环改造（替代原 const yAxisIdx = i + 1）：
activeSubDefs.forEach((def, i) => {
  const gridIdx = i + 1
  const xAxisIdx = i + 1
  const leftYAxisIdx = yAxes.length
  yAxes.push({ gridIndex: gridIdx, ...baseSubYAxis, ...(def.yAxisConfig ?? {}) })

  let rightYAxisIdx = leftYAxisIdx
  if (def.rightYAxisConfig) {
    rightYAxisIdx = yAxes.length
    yAxes.push({
      gridIndex: gridIdx,
      position: 'right',
      splitLine: { show: false },
      ...def.rightYAxisConfig,
    })
  }

  def.buildSeries(data, subContext).forEach(({ yAxisSlot, ...s }) => {
    series.push({
      ...s,
      xAxisIndex: xAxisIdx,
      yAxisIndex: yAxisSlot === 'right' ? rightYAxisIdx : leftYAxisIdx,
    })
  })
})

// 新增 SUB_CHARTS['oi']：
oi: {
  label: '持仓量',
  yAxisConfig: {
    scale: true,
    splitNumber: 2,
    axisLabel: { fontSize: 10, formatter: (v: number) => fmtBigNum(v) },
  },
  rightYAxisConfig: {
    splitNumber: 2,
    axisLabel: { fontSize: 10, formatter: (v: number) => fmtSignedBigNum(v) },
  },
  buildSeries: (data) => [
    {
      name: '日增仓',
      type: 'bar',
      yAxisSlot: 'right',
      barMaxWidth: 6,
      data: data.map(d => ({
        value: d.oi_change ?? null,
        itemStyle: {
          color: (d.oi_change ?? 0) >= 0 ? 'rgba(239, 68, 68, 0.55)' : 'rgba(34, 197, 94, 0.55)',
        },
      })),
    },
    {
      name: '持仓量',
      type: 'line',
      yAxisSlot: 'left',
      showSymbol: false,
      lineStyle: { width: 1.5, color: '#f59e0b' },
      data: data.map(d => d.open_interest ?? null),
    },
  ],
}
```
