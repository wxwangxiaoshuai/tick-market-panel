# 期货夜盘实时行情、指标流水线与看盘视图 技术方案

> Feature：997-futures-quotes-and-charts | 有效需求来源：[spec/PRD.md](../spec/PRD.md)（v3，2026-12-06） | Profile：standard | 模板：`mai-specs/_templates/TECH_DESIGN.tmpl.md` | 代码基线：`feat/futures-support` @ `74568078` | 状态：已评审通过

[返回需求简报](../BRIEF.md) · [查看产品规格](../spec/PRD.md) · [查看供评审代码附录](CODE_DESIGN.md)

---

## 需求依据与验收

本方案以 [spec/PRD.md](../spec/PRD.md) 为唯一需求与验收真源，完整覆盖功能需求 `FR-01 ~ FR-10`、业务规则 `BR-01 ~ BR-08`、非功能要求 `NFR-01 ~ NFR-04` 及验收标准 `AC-01 ~ AC-09`：

- **必须完成的用户路径**：
  1. 独立开启/关闭期货实时行情开关，在夜盘（21:00–02:30）与日盘（09:00–15:15）按「当前聚焦 > 期货自选 > 主力报价层 `888`」三层去重订阅池与 `session_profile` 阶梯收缩拉取实时快照，按期货 `trading_date` 原子增量写入日 K 与 `enriched` 并通过 SSE 无闪烁刷新（`AC-01`, `AC-02`, `AC-04`）；
  2. 期货 `enriched` 流水线基于 `pre_settlement` + 维表 `limit_ratio` / `price_tick` 计算涨跌停板（涨停 `floor` / 跌停 `ceil`，缺 `pre_settlement` 显式降级 `prev_close` 并打标告警），计算 `oi_change`，跳过股票换手率（`AC-03`）；
  3. 在既有 `Screener` 与 `Watchlist` 页通过资产类型切换至「期货」，浏览文华风格报价表、按交易所/主力筛选、管理持久化带 `asset_type="futures"` 的期货自选（`AC-05`）；
  4. 看盘详情弹窗支持动态夜盘+日盘分时轴（含夜盘/日盘虚线分隔与乘数均价线）、日 K 持仓量副图（OI 折线 + 日增仓柱状图）、`888` 主连复权切换（`raw` / `back_diff` / `back_ratio`，无换月表回退 `raw` 并提示 `CP-04`）与合约信息栏（含距到期 ≤ 15 交易日高亮）（`AC-06`, `AC-07`, `AC-08`）；
  5. A 股 / ETF / 指数全链路（轮询、存储、指标、API、前端缓存与图表）100% 零回归（`AC-09`）。
- **不做范围**：期货策略筛选与监控告警规则（F4）、保证金账务内核（F5）、保证金回测（F6）、模拟盘（F7）、五档盘口/逐笔 Tick 视图、多周期分钟 K 蜡烛图（5m/15m/30m/60m）。

---

## 1. 方案概述

### 1.1 设计目标和设计原则

1. **MVP 最小闭环与高复用**：
   - 复用 F1 已落地的 `symbols.py`、`sessions.py`、`specs.py`、`rollover.py`、`FUTURES_*_SCHEMA`、DuckDB 期货视图与 4 项期货能力路由矩阵，不重造域模型；
   - 复用既有 `PUT/DELETE /api/intraday/subscriptions/{client_id}` 与前端 `useQuoteSubscription` 租约机制，复用 `/api/intraday/stream` 单条 SSE 长连接；
   - 复用 `StockDataTable` 骨架、`StockPreviewDialog` 弹窗壳、`EChartsIntraday` 与 `EChartsCandlestick`。
2. **严格隔离 A 股热路径**：
   - 期货实时轮询运行在独立模块 `FuturesQuoteWorker`（独立线程、独立锁、独立偏好开关），与 A 股 `_poll_loop` 零耦合；
   - 期货指标计算独立落在 `backend/app/indicators/futures_pipeline.py`，不在 `pipeline.py` 股票公式中混入期货条件分支；
   - 前端期货看盘弹窗使用 `renderer="echarts"`，A 股/ETF/指数保持现有 `renderer="lightweight" customIndicators` 路径不变。
3. **金融口径零妥协**：
   - 昨结算价基准（`change_pct` 后端内部小数制）、按手计量、`cum_amount / (cum_volume * multiplier)` 均价线、盘中 `settlement_price` 强制 `null`、夜盘按 `trading_date` 写入绝不覆盖上一交易日、零品种硬编码、禁止静默跨源回退。

### 1.2 整体架构

```mermaid
flowchart TB
    subgraph Backend["后端（FastAPI + Polars + Parquet/DuckDB）"]
        Pref["preferences.py<br/>新增 4 项期货实时偏好"]
        Demand["QuoteDemand<br/>放行期货代码 / 隔离焦点租约"]
        Sess["futures/sessions.py<br/>+ 时段活跃判定 & 阶梯收缩"]
        Worker["FuturesQuoteWorker<br/>独立轮询线程 & 内存快照"]
        Pipe["indicators/futures_pipeline.py<br/>昨结涨跌停 + oi_change"]
        Repo["KlineRepository<br/>+ futures 读路径分流"]
        API["api/futures.py + api/kline.py<br/>+ api/watchlist.py + api/settings.py"]
        SSE["QuoteSubscriber<br/>+ futures_quotes_updated 事件"]
    end

    subgraph Frontend["前端（React + TanStack Query + ECharts）"]
        Stream["useQuoteStream.ts<br/>监听 futures_quotes_updated"]
        Panel["FuturesQuotesPanel.tsx<br/>Screener & Watchlist 共用报价/状态/筛选"]
        InfoBar["FuturesInfoBar.tsx<br/>合约规格 + 涨跌停 + 到期高亮"]
        ChartLib["intraday-chart.ts<br/>+ session_profile 轴 & 乘数均价"]
        Charts["EChartsIntraday + EChartsCandlestick<br/>夜盘分界线 / OI+增仓副图 / 888复权"]
    end

    Pref --> Worker
    Demand --> Worker
    Sess --> Worker
    Worker --> Pipe
    Worker --> Repo
    Worker --> SSE
    Repo --> API
    Worker --> API
    SSE -->|"/api/intraday/stream"| Stream
    Stream -->|精准 invalidate| Panel
    Stream -->|精准 invalidate| Charts
    API --> Panel
    API --> InfoBar
    API --> Charts
    ChartLib --> Charts
```

### 1.3 关键决策与 Review 索引

| 决策 | 推荐及理由 | 代价与备选 | 待判断事项/确认状态 | 详情 |
| ---- | ---------- | ---------- | ------------------- | ---- |
| **D1：独立 `FuturesQuoteWorker` 组合进 `QuoteService`** | `quote_service.py` 已逾 2400 行，将期货轮询状态机、三层订阅池、增量刷新与故障隔离独立为 `futures_quote_worker.py`，由 `QuoteService` 组合持有并统一启停，彻底隔离 A 股 `_poll_loop` | 多 1 个模块文件；备选直接塞入 `quote_service.py` 会显著放大回归与锁竞争风险 | 已按 MVP 边界确定 | [2.3.1](#231-期货实时轮询与会话状态机) · [CODE_DESIGN#1](CODE_DESIGN.md#1-夜盘会话状态机与三层订阅池) |
| **D2：复用 `/api/intraday/stream` 并新增 `futures_quotes_updated` 事件** | 复用既有 SSE 长连接（不增加浏览器连接占用），但用独立事件名避免期货 3s 推送误触发 A 股 `watchlist-enriched` / `screener-cached` 重刷 | 前端 `useQuoteStream` 需新增 1 个事件监听器；备选复用 `quotes_updated` 会导致双栖用户 A 股页面被期货高频误刷 | 已确定（符合 NFR-02/03） | [2.1.3](#213-接口设计) · [2.3.4](#234-前端看盘视图与图表升级) |
| **D3：盘中实时快照写盘强制 `settlement_price = None` 且按 `trading_date` 隔离** | 实测 `TqSdk._fetch_realtime` 不保证返回 `trading_date` 且盘中 `settlement` 字段可能含未定稿值；由后端按 `resolve_trading_date(now_bj)` 归属交易日并强制盘中 `settlement_price=None`，严格守住 BR-01 与 AC-04 | 官方结算价需待盘后同步任务写入；备选信任供应商盘中字段存在污染正式结算价风险 | 已对齐 PRD FR-02 / BR-01 | [2.3.1](#231-期货实时轮询与会话状态机) · [CODE_DESIGN#2](CODE_DESIGN.md#2-期货实时轮询与增量刷新热路径) |
| **D4：期货看盘弹窗采用 `renderer="echarts"`，股票/ETF 维持 `lightweight`** | `EChartsIntraday` 原生支持动态分类轴与夜盘/日盘 `markLine`，`EChartsCandlestick` 原生支持双轴 `oi` 副图；A 股现有 Lightweight + 自定义指标体系零改动、零回归 | 期货暂不接入自定义指标编辑器（F4 再评估）；备选同时改造 `LightweightIntraday` 与 `LightweightDaily` 改动面翻倍且易引入 A 股回归 | 已确定（符合 MVP 减法原则） | [2.3.4](#234-前端看盘视图与图表升级) · [CODE_DESIGN#4](CODE_DESIGN.md#4-前端动态分时轴乘数均价与-oi-副图) |
| **D5：`watchlist.parquet` 增量扩展可选 `asset_type` 列，期货自选独立成表** | 读旧文件无 `asset_type` 列时按 `is_futures_symbol` 自动补齐（非期货留 `None`），写入期货时显式落盘 `"futures"`；`Watchlist` 页通过「股票/ETF｜期货」切换独立渲染，避免混表口径冲突 | `watchlist.parquet` 新增 1 列（100% 向后兼容）；备选独立新建 `futures_watchlist.parquet` 会割裂分组管理与备份恢复链路 | 已对齐 PRD FR-04 / AC-05 | [2.1.1](#211-数据结构设计) · [2.3.3](#233-仓库与后端-api-分流) |

---

## 2. 详细设计方案

### 2.1 核心结构设计

#### 2.1.1 数据结构设计

全部期货行情存储沿用 F1 已定义的 `backend/app/parquet.py` 契约，**不新增表或修改既有期货 Parquet Schema**，仅做以下最小扩展：

1. **复用已有期货 Parquet Schema（只读/写入对齐，无字段变更）**：
   - `FUTURES_INSTRUMENTS_SCHEMA`：`symbol, name, exchange, product_id, contract_type, multiplier, price_tick, margin_ratio, limit_ratio, session_profile, fee_type, open_fee, close_fee, close_today_fee, listing_date, expire_date, underlying_symbol, updated_at`
   - `FUTURES_DAILY_STORAGE_SCHEMA`：`symbol, date, open, high, low, close, volume, amount, quote_ts, open_interest, settlement_price, pre_settlement`
   - `FUTURES_ENRICHED_STORAGE_SCHEMA`：`symbol, date, open, high, low, close, volume, amount, raw_close, raw_high, raw_low, open_interest, settlement_price, pre_settlement, oi_change, limit_up_price, limit_down_price, quote_ts`
   - `FUTURES_MINUTE_STORAGE_SCHEMA`：`symbol, datetime, trading_date, open, high, low, close, volume, amount, open_interest`
   - `FUTURES_ROLLOVER_SCHEMA`：`main_symbol, trade_date, from_symbol, to_symbol, roll_gap, roll_ratio, source`
2. **向后兼容扩展 `watchlist.parquet`（`backend/app/services/watchlist.py`）**：
   - `_ENTRY_SCHEMA` 新增列 `"asset_type": pl.Utf8`。
   - 读取旧文件缺少该列时，自动派生：`is_futures_symbol(symbol)` 填充 `"futures"`，其余保持 `None`（不破坏旧单测与 A 股逻辑）。
   - 写入时若 `asset_type` 未显式传入且 `is_futures_symbol(symbol)` 为真，自动写入 `"futures"`。
3. **内存快照与运行态结构（`FuturesQuoteWorker`）**：
   - `_latest_quotes: dict[str, dict[str, Any]]`：按 `symbol` 存储最新一帧标准化期货快照（含 `trading_date`, `last_price`, `open`, `high`, `low`, `volume`, `amount`, `open_interest`, `pre_settlement`, `pre_settlement_degraded`, `oi_change`, `limit_up_price`, `limit_down_price`, `change_pct`, `change`, `quote_ts`），每次轮询构建新字典后**原子替换引用**。
   - `_prev_day_cache: tuple[date, dict[str, tuple[float | None, float | None]]]`：缓存 `(trading_date, {symbol: (prev_close, prev_open_interest)})`，仅在 `trading_date` 切换或维表/日K刷新时从 Parquet 重建一次，彻底避免热路径每轮扫盘。

#### 2.1.2 数据流设计

**实时轮询增量刷新主链路与失败路径**：

1. **正常路径**：
   `定时器/开关唤醒` → 校验 `futures_realtime` 能力 → `active_profiles_at(now_bj)` 判定开休盘 → `build_subscription_pool`（Focus Lease > 期货自选 > 主力 `888`，按活跃时段过滤并截断上限）→ `provider.get_futures_realtime(symbols)` → 逐条校验清洗 + `resolve_trading_date(now_bj)` + 强制 `settlement_price=None` → `compute_futures_enriched_incremental`（join `_prev_day_cache` & `specs`）→ 原子替换 `_latest_quotes` → 节流/分区写盘 `upsert_futures_daily` + `save_futures_enriched`（仅写当日 `trading_date` 分区）→ 广播 SSE `futures_quotes_updated` → 前端精准失效 `futures-quotes` / `futures-realtime-status` / 当前焦点 `futures-contract` & `kline-minute` 并原位更新日 K 尾部。
2. **失败与降级路径**：
   - 未配置 `futures_realtime` 或插件不可用：`session_state="unavailable"`，不发起拉取，不静默切源；前端展示 `CP-01` 并引导数据源设置。
   - 休盘时段（如 `11:30–13:00` 全市场午休、`15:15–21:00`、`02:30–09:00`、周末/节假；注：`10:15–10:30` 为商品休盘但中金所开盘）：`session_state="closed"`，保留上次 `_latest_quotes` 不清空，计算 `next_open`（`CP-03`），线程休眠等待下一检查周期。
   - Provider 抛出异常/超时/返回 `None`：捕获异常并记录脱敏日志，`session_state="degraded"`，`degraded_reason` 仅含脱敏错误类型/摘要（`CP-05`），**保留上一帧 `_latest_quotes` 不清空**，绝不影响 A 股线程。
   - 单条快照脏数据（`last_price <= 0` 或 `None`）：跳过该条并计入 debug 日志，同批次其余正常合约照常刷新。

#### 2.1.3 接口设计

##### 后端新增 / 变更 HTTP & SSE 契约

| 端点 | 方法 | 变更类型 | 请求参数 / Body | 响应契约关键字段与错误行为 |
| ---- | ---- | -------- | --------------- | -------------------------- |
| `/api/futures/quotes` | GET | 新增 | `exchange?: ALL\|SHFE\|...`, `scope?: main\|all` (默认 `main`), `q?: string`, `watchlist_only?: bool`, `group_id?: string` | `{ rows: FuturesQuoteRow[], trading_date: str \| null, as_of: int \| null, total: int }`；`change_pct` 为小数制（`0.025` = `2.5%`）；每行含 `symbol, name, exchange, product_id, contract_type, last_price, open, high, low, pre_settlement, pre_settlement_degraded, change, change_pct, volume, amount, open_interest, oi_change, limit_up_price, limit_down_price, underlying_symbol, multiplier, price_tick, margin_ratio, expire_date, days_to_expire, session_profile, in_watchlist, group_ids, quote_ts` |
| `/api/futures/contract/{symbol}` | GET | 新增 | 路径参数 `symbol`（经 `normalize_futures_symbol` 校验，非法返回 400） | 单合约完整信息栏数据（同 `FuturesQuoteRow` + `active_trading_date: str \| null`, `has_rollover: bool`, `fee_type`, `open_fee`, `close_fee`, `close_today_fee`）；合约不存在维表且无行情时返回 404 |
| `/api/futures/realtime/status` | GET | 新增 | 无 | `{ enabled: bool, running: bool, session_state: 'day_trading'\|'night_trading'\|'closed'\|'disabled'\|'unavailable'\|'degraded', active_session_label: str, next_open: str \| null, subscribed_count: int, candidate_count: int, limit: int, truncated: bool, degraded_reason: str \| null, last_update: int \| null, provider_name: str, provider_usable: bool, interval_s: float, subscribe_main_contracts: bool }` |
| `/api/settings/preferences/futures-realtime` | PUT | 新增 | `{ enabled?: bool, interval_s?: float, subscribe_main_contracts?: bool, subscribe_limit?: int }`；**权限**：挂载 `dependencies=_MANAGE`（`Depends(require_management)`） | 校验区间（`interval_s ∈ [1.0, 60.0]`, `subscribe_limit ∈ [10, 500]`），原子保存至 `preferences.json` 并调用 `quote_service.apply_futures_config()`，返回最新状态 |
| `/api/kline/daily` | GET | 扩展 | 新增可选 `adjust?: 'raw'\|'back_diff'\|'back_ratio'`（默认 `'raw'`） | `asset_type == "futures"` 时：当未传 `end_date` 或 `end >= cn_today()` 时自动将查询右界扩展至 `max(end, active_trading_date)`，`_latest_live_candle` 按 `active_trading_date` 匹配夜盘最新行；`888` 主连按 `adjust` 调用 `apply_rollover_adjustment`，无换月记录回退 `raw` 并返回 `adjust_applied: 'raw', adjust_fallback: true`；**在复权之后**即时计算单合约 `MA5/10/20/60` 与 `MACD/RSI/KDJ/BOLL`（避免复权价格与指标/未复权 `pre_settlement` 跨口径混算）；非期货路径 100% 不变 |
| `/api/kline/daily/latest` | GET | 扩展 | `symbol` | `asset_type == "futures"` 时优先返回内存实时快照（匹配 `active_trading_date`），回退最新 enriched 行 |
| `/api/kline/minute` | GET | 扩展 | `symbol`, `date?`, `live?` | `asset_type == "futures"` 时缺省 `date` 自动解析 `resolve_active_trading_date(now_bj)`；响应附加 `trading_date`, `session_profile`, `multiplier`, `price_tick`, `pre_settlement`, `pre_settlement_degraded`, `price_limit` |
| `/api/kline/instruments/search` | GET | 扩展 | `q`, `asset_types` | `asset_types` 包含 `"futures"` 时追加匹配 `futures_instruments`（按 `symbol`/`product_id`/`name` 模糊匹配） |
| `/api/watchlist/enriched` | GET | 最小隔离 | 既有参数不变 | 过滤排除 `is_futures_symbol(sym)`，避免期货代码误入股票 enriched 管道 |
| `/api/intraday/subscriptions/{client_id}` | PUT / DELETE | 扩展 | `{ symbols: string[] }` | `QuoteDemand` 放行合法期货代码，期货焦点与 A 股焦点在读取侧按 `is_futures_symbol` 隔离 |
| `/api/intraday/stream` | GET (SSE) | 扩展 | 无 | 新增事件 `event: futures_quotes_updated\ndata: {"rev": <int>, "ts": <int>}\n\n`，与 `quotes_updated` 完全隔离 |

### 2.2 配置变更

所有新增配置均落盘于现有 `data/user_data/preferences.json`（`backend/app/services/preferences.py`），无新配置文件、无敏感字段：

| 配置项 | 当前用途与来源 | 默认值/缺失行为 | 生效时机 |
| ------ | -------------- | --------------- | -------- |
| `futures_realtime_enabled` | 期货实时轮询独立总开关（与 A 股 `realtime_quotes_enabled` 解耦） | `false`（旧配置缺失时默认关闭，不自动开启轮询） | 调 `PUT /api/settings/preferences/futures-realtime` 后立即启停线程 |
| `futures_realtime_interval` | 期货实时轮询间隔（秒） | `3.0`（校验范围 `1.0 ~ 60.0`） | 下一轮等待立即生效 |
| `futures_subscribe_main_contracts` | 是否将主力连续合约（`888`）纳入第三层主力报价池 | `true` | 下次构建订阅池立即生效 |
| `futures_subscribe_limit` | 期货实时订阅池上限（防超出 TqSdk 免费版负载） | `120`（校验范围 `10 ~ 500`） | 下次构建订阅池立即生效 |

---

### 2.3 分模块详细设计

#### 2.3.1 期货实时轮询与会话状态机

- **涉及文件**：
  - 修改 `backend/app/futures/sessions.py`：新增 `build_unbounded_trading_day_fn`、`is_profile_active_at`、`active_profiles_at`、`next_open_label`、`resolve_active_trading_date`。
  - 修改 `backend/app/services/quote_demand.py`：放行 `is_futures_symbol`，新增 `focus_futures_symbols()`，`symbols()` 仅返回非期货标的。
  - 新增 `backend/app/services/futures_quote_worker.py`：`build_subscription_pool`、`FuturesQuoteWorker`（独立线程、状态机、增量刷新、节流落盘、异常隔离）。
  - 修改 `backend/app/services/quote_service.py`：组合 `self._futures_worker`，在 `start/stop` 同步生命周期，新增 `futures_status()` / `apply_futures_config()` / `_broadcast_futures_quote_updated()`；`QuoteSubscriber` 新增 `futures_quote_updated` 信号位。
- **关键不变量**：
  1. **无界交易日历判定（防夜盘越界崩溃）**：`sessions.py` 现有 `_build_trading_day_checker` 对有界 `trading_days` 集合在 `d > max_day` 时会 fail-closed 抛 `ValueError`，因此 `FuturesQuoteWorker` 与 API 严禁直接传 `trading_days=repo.get_trading_dates()`，必须经 `build_unbounded_trading_day_fn(known_days)` 构建无界判定器（`min_day <= d <= max_day` 查表，超出 `max_day` 安全回退 `d.weekday() < 5`）并以 `is_trading_day_fn=` 传入；`resolve_active_trading_date` 显式判断白天非交易日才向前回退，绝不用宽泛 `except ValueError` 吞掉异常。
  2. 夜盘凌晨（`00:00–02:30`）判断是否活跃时，必须校验**前一自然日**的 `has_night_session_on(prev_cal, profile)`，从而正确处理周五夜盘跨周六凌晨（周六凌晨活跃，归属下周一 `trading_date`）与节前最后交易日无夜盘（次日凌晨也不活跃）。
  3. **服务端 `trading_date` 权威归属**：实时轮询热路径统一以服务端 `default_td = resolve_trading_date(now_bj, is_trading_day_fn=...)` 为权威（仅当供应商返回 `trading_date >= default_td` 时才采信），防范第三方源夜盘误填自然日污染周五已完成日 K。
  4. 写盘节流：内存快照每轮（如 3s）立即原子替换并广播 SSE；Parquet 落盘复用 `repo.upsert_futures_daily` 与 `repo.save_futures_enriched`（已核实底层走 `_optimistic_upsert_partition` 按 `(symbol, date)` merge-upsert，不会覆盖同日其他合约），按 15s 节流 + 休盘/停止前强制 flush。
- **代码设计**：见 [CODE_DESIGN.md#1](CODE_DESIGN.md#1-夜盘会话状态机与三层订阅池) 与 [CODE_DESIGN.md#2](CODE_DESIGN.md#2-期货实时轮询与增量刷新热路径)。

#### 2.3.2 期货指标流水线

- **涉及文件**：
  - 新增 `backend/app/indicators/futures_pipeline.py`：`compute_futures_limits_exprs`、`compute_futures_enriched`、`compute_futures_enriched_incremental`。
  - 修改 `backend/app/indicators/pipeline.py`：`recompute_daily_symbols` 增加 `asset_type == "futures"` 显式分流，调用 `compute_futures_enriched` 并通过 `repo.save_futures_enriched` 落盘。
- **核心规则**：
  - `limit_up_price` = `floor((base * (1 + limit_ratio)) / price_tick + 1e-9) * price_tick`
  - `limit_down_price` = `ceil((base * (1 - limit_ratio)) / price_tick - 1e-9) * price_tick`
  - 当 `pre_settlement` 缺失或 `<= 0` 且 `prev_close > 0` 时，使用 `prev_close` 作为 `base`，输出日志 `logger.warning("期货涨跌停计算缺少昨结算价，降级使用昨收: ...")`，并在接口层返回 `pre_settlement_degraded=True`。
  - `oi_change = open_interest - prev_open_interest`（首日或任一为空置 `null`）。
  - 显式跳过 `turnover_rate`（不参与计算，`FUTURES_ENRICHED_STORAGE_SCHEMA` 不包含该列）。
- **代码设计**：见 [CODE_DESIGN.md#3](CODE_DESIGN.md#3-期货-enriched-指标流水线)。

#### 2.3.3 仓库与后端 API 分流

- **涉及文件**：
  - 修改 `backend/app/repository.py`：`resolve_asset_type` 优先识别 `is_futures_symbol` -> `"futures"`；`get_instruments_asset` / `get_daily_asset` / `get_enriched_latest_asset` 补齐 `"futures"` 分支。
  - 修改 `backend/app/services/watchlist.py`：`_ENTRY_SCHEMA` 增量兼容 `asset_type` 列；新增 `list_futures_symbols() -> list[str]` 供订阅池与期货自选表快速读取。
  - 修改 `backend/app/api/futures.py`：新增 `GET /api/futures/quotes`、`GET /api/futures/contract/{symbol}`、`GET /api/futures/realtime/status`。
  - 修改 `backend/app/api/kline.py`：`/daily` 支持 `futures` + `adjust` 复权与无换月回退；`/daily/latest` 支持 `futures`；`/minute` 支持 `futures` + 活跃 `trading_date` + 元信息返回；`/instruments/search` 支持 `futures`。
  - 修改 `backend/app/api/watchlist.py`：`/enriched` 排除期货代码；`add` / `add_batch` 透传/自动识别 `asset_type="futures"`。
  - 修改 `backend/app/api/intraday.py`：SSE 流增加 `futures_quotes_updated` 推送。
  - 修改 `backend/app/api/settings.py`：`GET /preferences` 增加 4 项期货实时偏好；新增 `PUT /preferences/futures-realtime`。
- **关键细节**：
  - `days_to_expire` 计算：若 `contract_type != "contract"` 或 `expire_date is None` 返回 `None`（前端展示「连续」或「—」）；否则基于交易日历统计 `(active_trading_date, expire_date]` 区间内的交易日数（已过期返回 `0`）。
  - `GET /api/futures/quotes` 主力映射：优先取 `futures_rollover` 中该 `888` 主连最新一条记录的 `to_symbol`，若无换月表则回退 `futures_instruments.underlying_symbol`。

#### 2.3.4 前端看盘视图与图表升级

- **涉及文件**：
  - 修改 `frontend/src/lib/intraday-chart.ts`、`frontend/src/lib/kline.ts`：新增 `FuturesSessionProfile`、`generateFuturesSessionAxis`、`pricePrecisionFromTick`；扩展 `computeIntradayAverage` 支持 `assetType === 'futures'` 与 `multiplier`（缺 `amount` 或无效 `multiplier` 返回全 `null`）；`kline.ts` 的 `minuteRefetchInterval` 对 `d.asset_type === 'futures'` 跳过 A 股 `>= '15:00' && >= '15:30'` 停表逻辑（仅在查看历史 `date < active_trading_date` 时停表，防止夜盘 21:05 首帧永久停表）。
  - 修改 `frontend/src/lib/api.ts`、`frontend/src/lib/queryKeys.ts`、`frontend/src/lib/useQuoteStream.ts`：补全 `'futures'` 类型与 4 个期货 API、新增 `QK.futuresQuotes` / `QK.futuresRealtimeStatus` / `QK.futuresContract`、扩展 `QK.kline` 包含 `adjust`；`useQuoteStream.ts` 监听 `futures_quotes_updated` 时**不受 A 股 `enabledRef.current` 门控**（保证关闭 A 股开关仅开期货时正常推送），焦点日 K 尾部合并对期货放行 `end >= cnToday()` 时的夜盘次日行，同时 A 股 `quotes_updated` 遍历 `focusSymbols()` 时过滤掉 `!isFuturesSymbol(sym)`。
  - 新增 `frontend/src/components/FuturesQuotesPanel.tsx`：共用于 `Screener`（`mode="market"`）与 `Watchlist`（`mode="watchlist"`），含实时状态条（`CP-01 ~ CP-07`）、交易所/主力筛选栏、期货报价表（复用 `StockDataTable`，支持排序、搜合约加自选、点击打开 `StockPreviewDialog`）。
  - 新增 `frontend/src/components/FuturesInfoBar.tsx`：弹窗顶部期货规格与风控信息栏（昨结算、降级标 `CP-06`、涨跌停、持仓量、日增仓、主力映射、乘数、保证金率、距到期天数 ≤ 15 高亮）。
  - 修改 `frontend/src/components/EChartsIntraday.tsx`：支持期货动态 `sessionProfile` 轴、夜盘/日盘竖向淡虚线分隔与微标、昨结基准与乘数均价线（缺失显示 `均价 —`）、可选 `priceTick`（优先 `pricePrecisionFromTick(priceTick)`）。
  - 修改 `frontend/src/components/EChartsCandlestick.tsx`、`frontend/src/lib/chart-indicators.ts`、`frontend/src/lib/chart-types.ts`、`frontend/src/components/StockDailyKChart.tsx`：改造 `EChartsCandlestick` 副图循环为基于 `yAxes.length` 的动态索引分配，在 `SubChartDef` 新增可选 `rightYAxisConfig` 与系列 `yAxisSlot?: 'left' | 'right'`，接入 `oi` 双轴副图（左轴 OI 折线 + 右轴 `oi_change` 红绿柱）与可选 `priceTick` 精度；新增 `888` 主连 `raw / back_diff / back_ratio` 复权切换器及无换月回退 `CP-04` 提示。
  - 修改 `frontend/src/components/StockPreviewDialogContent.tsx`、`frontend/src/components/StockPanel.tsx`、`frontend/src/components/StockIntradayChart.tsx`：识别期货合约时顶部渲染 `FuturesInfoBar`；日 K 使用 `renderer="echarts"` + `customIndicators={false}`；**弹窗「分时」Tab（`view === 'intraday'`）对期货隐藏多日选择器并直接渲染单日 `<StockIntradayChart renderer="echarts" assetType="futures" date={null} />`（不走按自然日切分的 `StockMultiDayIntradayChart`）**；`StockIntradayChart` 在 `assetType === 'futures'` 时放行 `date == null`（`enabled: !!symbol`，以接口返回的 `trading_date` 展示），`StockPanel` 未手动点选历史日 K 时传 `date={null}`；复用 `useQuoteSubscription` 租约。
  - 修改 `frontend/src/pages/Screener.tsx`、`frontend/src/pages/Watchlist.tsx`：顶栏资产切换器接入「期货」视图。
- **代码设计**：见 [CODE_DESIGN.md#4](CODE_DESIGN.md#4-前端动态分时轴乘数均价与-oi-副图)。

---

### 2.4 供评审的代码设计（for review check）

本次变更涉及跨前后端 4 个高风险核心逻辑（夜盘跨日状态机与订阅池截断、实时快照增量写盘与故障隔离、昨结算价涨跌停 `floor/ceil` 与 `oi_change` 流水线、前端动态夜盘轴与乘数均价线）。为保持主文清晰可读，完整代码骨架、签名、不变量与待审问题统一维护于同目录代码附录：[CODE_DESIGN.md](CODE_DESIGN.md)。

| 评审模块 | 对应附录章节 | 重点审查问题 |
| -------- | ------------ | ------------ |
| 夜盘会话状态机与三层订阅池 | [CODE_DESIGN.md#1](CODE_DESIGN.md#1-夜盘会话状态机与三层订阅池) | 周六凌晨归属下周一、节前无夜盘拦截、23:00/01:00 阶梯收缩、超限截断顺序 |
| 实时轮询与增量刷新热路径 | [CODE_DESIGN.md#2](CODE_DESIGN.md#2-期货实时轮询与增量刷新热路径) | 盘中 `settlement_price=None`、夜盘不覆盖周五日K、异常保留旧快照、锁外网络请求 |
| 期货 `enriched` 指标流水线 | [CODE_DESIGN.md#3](CODE_DESIGN.md#3-期货-enriched-指标流水线) | `floor/ceil` 浮点误差防护、`pre_settlement` 缺失降级打标、`oi_change` 跨日计算 |
| 前端分时轴、乘数均价与 OI 副图 | [CODE_DESIGN.md#4](CODE_DESIGN.md#4-前端动态分时轴乘数均价与-oi-副图) | 6 类 `session_profile` 槽位与分界索引、缺 `amount` 返回全 `null`、双轴 OI 副图 |

---

## 3. 风险评估

| 风险与触发条件 | 影响 | 缓解措施 | 验证方式 |
| -------------- | ---- | -------- | -------- |
| **夜盘跨日写盘污染上一交易日日K**：周五 21:30 快照若误用自然日 `cn_today()` 写入 `kline_futures_daily`，将覆盖周五已结算日K | 周五正式 `settlement_price` 与日K被覆盖，历史数据损坏（P0） | 强制使用 `resolve_trading_date(now_bj)` 确定分区日期；写盘层断言盘中 `settlement_price=None`；周五夜盘落入下周一分区 | `AC-04` 集成单测（固定时间周五 21:30，断言周五分区原样未变） |
| **浮点精度误差导致涨跌停板偏离 1 个 tick**：如 `3500 * 1.07 / 1.0` 二进制浮点略小于整数时直接 `floor` 会少 1 tick | 涨跌停板价偏差 1 个最小变动价位，影响风控与信号（P1） | 计算时加减 `1e-9` 容差后再 `floor` / `ceil` 并按 `price_tick` 精度四舍五入 | `AC-03` 覆盖 `price_tick = 1.0 / 0.5 / 0.2 / 0.02 / 0.005` 边界单测 |
| **TqSdk 免费版订阅超限或断连阻塞**：订阅全市场合约导致连接卡死或异常拖垮主进程 | 实时行情中断或波及 A 股行情（P1） | 默认上限 120 + 三层优先级截断 + 夜盘阶梯收缩；独立 `FuturesQuoteWorker` 线程 + 超时捕获 + 保留旧快照 | `AC-01`, `AC-02`, `AC-04`（Mock 超时/抛异常 + A 股轮询并发回归） |
| **前端分时图沿用 A 股 100 股系数或自然日 `cnToday`**：夜盘打开分时请求周五日期或均价偏差 10 倍 | 夜盘分时空图/错图，均价线完全失真（P1） | 期货分时默认不传 `date`，由后端返回活跃 `trading_date` 与 `session_profile` / `multiplier`；前端 `computeIntradayAverage` 显式走 `multiplier` 且缺 `amount` 返回全 `null` | `AC-06` Vitest 精确数值断言 + 浏览器夜盘模拟核验 |
| **前端缓存串用**：切换股票/期货或切换主连复权方式时复用旧 TanStack Query 缓存 | 展示错误资产或错误复权价格（P2） | `QK.kline` 纳入 `adjust` 维度；期货报价与自选使用独立 `QK.futuresQuotes`；SSE 使用独立 `futures_quotes_updated` 事件 | `AC-05`, `AC-07` 前后端联调与切换实测 |

---

## 4. 兼容性考量

| 端与版本/协议组合 | 是否兼容及依据 | breaking change / 旧端行为 | 是否需配套发版与上线顺序 |
| ----------------- | -------------- | -------------------------- | ------------------------ |
| 历史 `data/user_data/preferences.json` | 完全兼容：4 个新字段均有安全默认值（`futures_realtime_enabled=False`） | 无；旧配置读取后自动关闭期货轮询，A 股配置不变 | 无需迁移 |
| 历史 `data/user_data/watchlist.parquet` | 完全兼容：`_read_entries` 自动检测缺失 `asset_type` 列并补齐（非期货为 `None`） | 无；旧自选条目正常读取与保存 | 无需迁移 |
| F1/F2 已生成的 `kline_futures_*` 与 `futures_instruments/rollover` Parquet | 完全兼容：直接复用 `FUTURES_*_SCHEMA`，不修改列定义 | 无 | 无顺序要求 |
| 既有 A 股 / ETF / 指数 API 与前端页面 | 完全兼容：`/api/kline/*` 新增 `adjust` 参数默认 `'raw'` 且仅对期货生效；`/api/intraday/stream` 新增事件名旧客户端自动忽略 | 无 | 前后端同批发布即可 |

---

## 5. 任务分解

| 任务 | 关联模块/决策 | 变更文件（新增/修改/删除） | 前置依赖 | 交付物与验收条件 |
| ---- | ------------- | -------------------------- | -------- | ---------------- |
| **T1：夜盘会话状态机与期货偏好配置** | D1 / FR-01, FR-10, BR-01 | 修改 `backend/app/futures/sessions.py`、`backend/app/services/preferences.py`、`backend/app/api/settings.py`（挂载 `dependencies=_MANAGE`）；新增 `backend/tests/test_futures_sessions_realtime.py` | 无 | 完成 `build_unbounded_trading_day_fn`、`is_profile_active_at`、`active_profiles_at`、`next_open_label`、`resolve_active_trading_date` 与 4 项独立偏好；通过 `AC-02`（含 `10:20` 中金所、`12:00` 午休、`03:00` 与夜盘跨日）单测 |
| **T2：期货 `enriched` 指标流水线** | FR-03, BR-03, BR-04, BR-06 | 新增 `backend/app/indicators/futures_pipeline.py`、`backend/tests/test_futures_pipeline.py`；修改 `backend/app/indicators/pipeline.py` | 无 | 完成昨结涨跌停（`floor/ceil` + 降级打标）、`oi_change`、跳过换手率及增量计算函数；通过 `AC-03` 数值与降级单测 |
| **T3：期货实时轮询引擎与 SSE 通道** | D1, D2, D3 / FR-01, FR-02, FR-08, BR-02, BR-08 | 修改 `backend/app/services/quote_demand.py`、`backend/app/services/quote_service.py`、`backend/app/api/intraday.py`；新增 `backend/app/services/futures_quote_worker.py`、`backend/tests/test_futures_quote_worker.py` | T1, T2 | 完成三层订阅池截断、独立线程轮询、夜盘跨日写盘、盘中 `settlement_price=None`、异常保留旧快照及 `futures_quotes_updated` SSE；通过 `AC-01`, `AC-04` 与 120 合约 < 200ms 基准测试 |
| **T4：仓库分流、自选兼容与期货/K线 API** | D5 / FR-04 ~ FR-07, FR-09 | 修改 `backend/app/repository.py`、`backend/app/services/watchlist.py`、`backend/app/api/futures.py`、`backend/app/api/kline.py`、`backend/app/api/watchlist.py`；新增 `backend/tests/test_futures_quotes_api.py` | T2, T3 | 完成 `/api/futures/quotes`、`/contract/{symbol}`、`/realtime/status`，`/kline/daily` 主连复权与回退、`/kline/minute` 活跃交易日与元信息、`watchlist` 持久化 `asset_type="futures"`；通过后端 API 集成测试与既有股票测试全绿 |
| **T5：前端动态分时轴、乘数均价与 API/SSE 接入** | D2, D4 / FR-05, FR-08 | 修改 `frontend/src/lib/intraday-chart.ts`、`frontend/src/lib/kline.ts`、`frontend/src/lib/api.ts`、`frontend/src/lib/queryKeys.ts`、`frontend/src/lib/useQuoteStream.ts`；新增 `frontend/src/lib/futures-intraday.test.ts` | T4 | 完成 6 类 `session_profile` 轴骨架与 `daySplitIndex`、乘数均价线（缺 `amount`/`multiplier` 全 `null`）、`minuteRefetchInterval` 期货夜盘放行、`futures_quotes_updated` 独立监听与夜盘尾部合并；通过 `AC-06` Vitest 单测 |
| **T6：前端期货报价/自选面板与资产切换** | D5 / FR-04, FR-08, UI-01 | 新增 `frontend/src/components/FuturesQuotesPanel.tsx`；修改 `frontend/src/pages/Screener.tsx`、`frontend/src/pages/Watchlist.tsx` | T5 | 完成 `Screener`（股票/ETF/期货）与 `Watchlist`（股票/ETF｜期货）切换、状态条（`CP-01~07`）、交易所/主力筛选、文华风格报价表与自选增删；通过 `AC-05` 联调实测 |
| **T7：前端合约信息栏、夜盘分时与 K 线 OI/复权** | D4 / FR-05, FR-06, FR-07, UI-02 | 新增 `frontend/src/components/FuturesInfoBar.tsx`；修改 `frontend/src/components/EChartsIntraday.tsx`、`frontend/src/components/EChartsCandlestick.tsx`、`frontend/src/lib/chart-indicators.ts`、`frontend/src/lib/chart-types.ts`、`frontend/src/components/StockDailyKChart.tsx`、`frontend/src/components/StockPreviewDialogContent.tsx`、`frontend/src/components/StockPanel.tsx`、`frontend/src/components/StockIntradayChart.tsx` | T5, T6 | 完成夜盘/日盘分界虚线、OI+增仓双轴副图、`888` 主连复权切换与 `CP-04` 回退提示、合约信息栏（≤15 天到期高亮、1440px/390px 响应式）；通过 `AC-07`, `AC-08` 实测 |
| **T8：全链路回归验证与工程门禁** | FR-09, NFR-03 | 无业务代码变更（按需补齐回归测试） | T1 ~ T7 | 运行后端受影响与既有股票/ETF/指数 `pytest`、`uv run ruff check`、前端 Vitest、`pnpm build`、`git diff --check`，满足 `AC-09` |

### 测试计划缺口提示

当前 Feature 尚未建立 `tests/TEST_PLAN.md`。本次新增了跨夜盘跨日写入、三层订阅池截断、SSE 独立事件精准失效、前端动态夜盘分时轴与 `888` 主连复权回退等端到端业务交互路径，建议在方案评审通过后由编排者按需安排 `my-create-test-plan` 补齐端到端与 UI 验收用例（后端单测与 Vitest 单测已纳入 T1–T8 实施任务）。
