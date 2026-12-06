# 中国期货市场原生支持 — `mai` 分阶段实施计划与 AI Coding 约束总纲

> **文档定位**：本文件是 `tick-market-panel` 引入中国期货市场（L3 原生一等公民）的**总路线图与 AI Coding 约束基线**。
> 后续所有中国期货相关 Feature（`F1`–`F7`）在执行 `my-create-feature`、`my-create-prd`、`my-create-design`、`my-implement-code`、`my-review-code` 时，**必须先阅读并严格遵守本文档**，防止跨会话开发出现口径漂移、架构分叉或越界重构。

---

## 1. 强制阅读顺序（每次 AI 会话前置动作）

在修改任何代码或起草任何 Feature 的 PRD / 技术设计前，AI 必须按以下顺序完成上下文核对：

1. 仓库根规范：[`CONTRIBUTING.md`](../CONTRIBUTING.md)（主数据流、金融口径红线、插件化、缓存一致性、验证矩阵）。
2. 二开与扩展边界：[`docs/secondary-development.md`](../docs/secondary-development.md)（L1/L2/L3 分级与核心热点管控）。
3. 本约束总纲：`mai-specs/CN_FUTURES_MASTER_PLAN.md`。
4. 当前 Feature 上下文包：`mai-specs/NNN-<slug>/BRIEF.md` 及该包下的有效 PRD / `TECH_DESIGN.md`。
5. 执行 `git status --short --branch`，确认并保留工作区已有未提交改动。

---

## 2. 不可违背的架构红线与金融口径契约（Anti-Drift Rules）

以下规则在 `F1`–`F7` 全周期内**硬性生效**，任何单个 Feature 不得擅自修改或绕过；确需变更须先经人工确认并修订本文档。

### 2.1 架构分级与模块放置红线
- **L3 原生一等公民**：期货作为 `asset_type = "futures"` 融入主数据流，**不走 L2（`app/custom/`）另起炉灶**，禁止复制平行的仓库、图表、监控、回测或模拟盘骨架。
- **高内聚独立域 + 核心最小接线**：
  - 期货专属领域规则统一沉淀在 **`backend/app/futures/`**（代码归一、夜盘时段、合约规格、换月复权、离线导入、保证金与逐日盯市账务内核）。
  - 核心热点文件（`parquet.py`、`repository.py`、`capabilities.py`、`preferences.py`、`quote_service.py`、`pipeline.py`、`backtest/engine.py`、`strategy/paper.py`、`frontend/src/lib/api.ts`、`queryKeys.ts`、`intraday-chart.ts`）只做**最小、显式、可测试的分流接线**。
- **隔离现有股票回测内核**：期货回测新增独立撮合器 `backend/app/backtest/futures_simulator.py`，通过 `engine.py` 按 `asset_type == "futures"` 路由；**严禁在股票 `LegacySimulator` 中塞入大量 `if futures:` 分支破坏 A 股逻辑**。

### 2.2 标的代码与零品种硬编码红线
- **统一内部代码格式**：全部大写 + 标准交易所后缀（`SHFE` / `DCE` / `CZCE` / `INE` / `GFEX` / `CFFEX`）：
  - **具体交割合约**：`{PRODUCT}{YYMM}.{EXCHANGE}`，**年月统一补 4 位**（如郑商所 `MA609` 必须在数据入口归一为 `MA2609.CZCE`；`rb2610` 归一为 `RB2610.SHFE`）。
  - **主力连续合约**：`{PRODUCT}888.{EXCHANGE}`（如 `RB888.SHFE`、`IF888.CFFEX`）。
  - **品种加权指数**：`{PRODUCT}999.{EXCHANGE}`（如 `RB999.SHFE`、`IF999.CFFEX`）。
- **数据边界双向映射**：TqSdk（`SHFE.rb2610` / `KQ.m@SHFE.rb`）、AkShare（`RB0` / `rb2610`）及离线 CSV/Parquet 的外部代码格式，**只能在数据源插件或离线导入器边界转换**，严禁渗透到仓储、指标、策略、回测或前端层。
- **零品种硬编码（通用产品原则）**：严禁在业务代码中 `if product == "RB"` 硬编码乘数、最小变动价位、保证金率、手续费率或夜盘收盘时间。所有参数必须从 `futures_instruments` 维表读取（动态同步自 TqSdk 或回退交易所基础配置表 + 用户覆盖）。

### 2.3 金融数学、单位与账务红线
- **比率与百分比**：数据源入口 `change_pct` 统一为**小数制**（`0.025` 表示 `2.5%`）。严禁“小于 1 就乘 100”等启发式猜测。
- **成交量与合约乘数**：期货 `volume` 与 `open_interest` 统一以**手（contract）**计量。前端分时均价线按 `amount / (volume * multiplier)` 计算，**严禁沿用 A 股的 `volume * 100`**；`amount` 或 `multiplier` 缺失时返回 `null`（不绘均价线），不得伪造。
- **涨跌停与涨跌幅基准**：中国期货涨跌停板与涨跌幅以**昨结算价（`pre_settlement`）**为基准，而非股票的昨收盘价；仅当数据源明确缺失 `pre_settlement` 时才允许降级使用 `prev_close`，且必须记录明确标记/告警。
- **信号与撮合分离（防未来函数 & 防移仓价差污染）**：
  - 主连合约无股票 `adj_factor`，采用 `futures_rollover` 换月表计算复权序列用于**信号生成**；
  - 回测撮合必须使用真实交割合约的 **raw 原始价**，并在换月日显式执行「平旧主力 + 开新主力」，计入双边手续费与滑点。
- **统一双向今昨仓 + 逐日盯市口径（回测与模拟盘共用 `backend/app/futures/accounting.py`）**：
  - 持仓主键 `(symbol, side)`（`long` / `short`），拆分为 `today_qty`（今仓）与 `yd_qty`（昨仓）；
  - 策略默认**净持仓语义**（反手先平后开、**优先平昨**省平今高手续费），底层与手动下单支持锁仓及显式 `close_today` / `close_yesterday`；
  - 盘后按 `settlement_price` 执行**逐日盯市无负债结算**（浮盈/浮亏划转余额，次日重置盯市基准价并保留 `open_avg_price`）；缺失结算价时显式降级为 `close` 并打标 `mark_basis="close_fallback"`；
  - UI 与统计同时输出**盯市盈亏（当日盈亏）**与**逐笔浮盈（持仓盈亏）**。

### 2.4 时区、夜盘与交易日归属红线
- 分钟线 `datetime` 统一为**北京墙钟时间（naive `datetime`）**，严禁存储或输出 UTC。
- 期货分钟线 Parquet 目录分区键为**期货交易日（`trading_date`）**而非自然日：
  - `>= 18:00` 的夜盘归属**下一个交易日**（周五夜盘归属下周一，节前最后交易日无夜盘）；
  - `< 06:00` 的凌晨夜盘（00:00–02:30）归属当日（若为交易日）或下一个交易日（如周六凌晨归属下周一）；
  - 同一交易日的完整分时 = 夜盘时段（如有）+ 日盘时段，单分区即可读全。

### 2.5 数据源路由、三源协同与 A 股零回归红线
- **期货能力族独立路由**：在 `capabilities.py` 新增 `futures_instruments`、`futures_daily`、`futures_minute`、`futures_realtime`，`tf_tier` 为 `None`（不与 TickFlow 套餐耦合），与 A 股路由完全并行、互不抢占。
- **三源职责清晰**：
  - **离线导入器**：深历史日K / 分钟K / 换月表的本地底座（幂等落盘）；
  - **天勤免费版（TqSdk）**：主合约维表、盘中/夜盘实时快照、近期分钟K；
  - **AkShare**：免费日K、主连日K、结算价与持仓量补齐。
- **禁止静默跨源回退**：选定源失败、缺权限或超免费版历史深度时必须明确报错或降级提示，严禁在 Provider 内部静默切到另一个数据源。
- **A 股零回归**：现有 `stock / etf / index` 目录、Parquet Schema、能力偏好、策略 JSON、股票模拟盘（旧账户无 `account_type` 默认视为 `"equity"`）与回测结果必须保持 100% 兼容。

### 2.6 严格禁止的 AI Anti-Patterns
1. **禁止跳过 Feature 范围“顺手实现下一阶段”**（例如在 `F1` 里提前写回测代码，或在 `F3` 里顺手重构股票监控页）。
2. **禁止在未查证源码前虚构接口、路径或已有扩展点**。
3. **禁止直接绕过 `DataStore` / Provider 在 API 或页面层读本地文件或调第三方 SDK**。
4. **禁止在行情轮询线程内做阻塞全量重算、慢速磁盘全扫或同步 Webhook 投递**。
5. **禁止手工编造 `mai-specs/NNN-slug/` 目录或手改 `ROADMAP.md` 跳过 `my-create-feature` 初始化脚本**。
6. **禁止用无断言的“API 返回 200”代替金融数值断言测试**；所有插件测试不得依赖真实网络与真实账号。

---

## 3. 目标模块与数据契约地图（固定锚点）

> 后续各 Feature 严格按此路径落位，不另起平行目录或重复命名。

### 3.1 新增后端模块
| 路径 | 职责 | 归属 Feature |
| --- | --- | --- |
| `backend/app/futures/symbols.py` | 合约代码解析、统一大写、郑商所 3→4 位补齐、`888/999` 识别与各源双向映射 | `F1` |
| `backend/app/futures/sessions.py` | 交易时段模板（`DAY_COMMODITY` / `NIGHT_2300` / `NIGHT_0100` / `NIGHT_0230` / `CFFEX_EQUITY` / `CFFEX_BOND`）与夜盘 `trading_date` 归属 | `F1` |
| `backend/app/futures/specs.py` | 合约规格维表模型、交易所默认兜底规则与用户覆盖合并 | `F1` |
| `backend/app/futures/rollover.py` | 主力连续映射、换月日检测、价差/比率复权计算 | `F1` |
| `backend/app/futures/offline_import.py` | CSV/Parquet 离线历史数据预检（字段映射/代码归一/夜盘校验）与幂等原子写入 | `F2` |
| `backend/app/api/futures.py` | 期货维表、换月、离线导入（`inspect/apply`）等专属 API | `F2` |
| `backend/app/plugins/tqsdk/` | 天勤免费版数据源插件（独立线程隔离 `TqApi`、先探后存、软失败） | `F2` |
| `backend/app/plugins/akshare_futures/` | AkShare 期货数据源插件（免费日K、主连、结算价、持仓量） | `F2` |
| `backend/app/futures/accounting.py` | 双向持仓+今昨仓、保证金、差异费率、tick 滑点、结算价逐日盯市纯计算内核 | `F5` |
| `backend/app/backtest/futures_simulator.py` | 期货多空保证金回测撮合器（含 T+0、涨跌停拒单、换月移仓） | `F6` |
| `backend/app/strategy/paper_futures.py` | 期货模拟盘账户撮合、盘后逐日盯市与自动跟单适配 | `F7` |

### 3.2 新增本地存储分区（`data/` 下，不提交 Git）
| 路径 | 分区/形态 | 关键扩展列（在标准列基础上） |
| --- | --- | --- |
| `data/futures_instruments.parquet` | 单文件原子写 | `exchange, product_id, contract_type, multiplier, price_tick, margin_ratio, limit_ratio, session_profile, fee_type, open_fee, close_fee, close_today_fee, listing_date, expire_date, underlying_symbol` |
| `data/futures_rollover.parquet` | 单文件原子写 | `main_symbol, trade_date, from_symbol, to_symbol, roll_gap, roll_ratio, source` |
| `data/kline_futures_daily/` | `date=YYYY-MM-DD/part.parquet` | `open_interest, settlement_price, pre_settlement` |
| `data/kline_futures_daily_enriched/` | `date=YYYY-MM-DD/part.parquet` | `open_interest, settlement_price, pre_settlement, oi_change, limit_up_price, limit_down_price` |
| `data/kline_futures_minute/` | `date=YYYY-MM-DD/part.parquet`（按 `trading_date`） | `open_interest, trading_date` |

---

## 4. 分阶段 Feature 实施计划（`F1`–`F7`）

> **编号说明**：按 [`mai-specs/README.md`](./README.md) 规范，实际目录编号 `NNN` 由 `my-create-feature` 初始化脚本自动计算（从 `999` 递减），下文 `F1`–`F7` 为逻辑顺序代号，初始化时请使用下表推荐的 `slug`。

```mermaid
flowchart LR
    F1["F1: futures-foundation\n核心域 / 存储 / 路由"]
    F2["F2: futures-data-sources\n离线导入 / TqSdk / AkShare"]
    F3["F3: futures-quotes-and-charts\n夜盘实时 / 指标 / 图表"]
    F4["F4: futures-strategy-and-monitor\n多空策略 / 盘中监控"]
    F5["F5: futures-margin-accounting\n双向今昨仓 & 逐日盯市内核"]
    F6["F6: futures-backtest\n多空保证金回测"]
    F7["F7: futures-paper-trading\n期货模拟盘 & 自动跟单"]

    F1 --> F2 --> F3 --> F4
    F1 --> F5
    F4 --> F6
    F5 --> F6
    F3 --> F7
    F4 --> F7
    F5 --> F7
```

---

### `F1` — 期货核心域模型、存储分区与能力路由
- **推荐 Slug**：`futures-foundation` ｜ **优先级**：`P0` ｜ **Profile**：`standard` ｜ **前置依赖**：无
- **推荐 `mai` 阶段**：`my-create-feature` → `my-create-design` → `my-review-design` → `my-implement-code` → `my-review-code`
- **In-Scope**：
  - 实现 `backend/app/futures/{symbols,sessions,specs,rollover}.py`。
  - 扩展 `backend/app/parquet.py` 与 `backend/app/repository.py` 支持 `futures` 日K、enriched、分钟K（按 `trading_date`）、合约维表、换月表读写及 DuckDB 视图。
  - 扩展 `backend/app/data_providers/capabilities.py`、`preferences.py`、`api/settings.py` 增加 4 个期货独立能力族。
- **Out-of-Scope**：不写第三方数据源网络请求、不改前端图表、不碰策略/回测/模拟盘。
- **完成标准（DoD）**：
  - 覆盖 6 大交易所代码归一（含郑商所 3→4 位边界、跨世纪/跨年边界、`888/999`）、夜盘跨周五/节假日归属、换月复权、Parquet 读写、能力矩阵单测全部通过；
  - 现有 A 股 `repository` / `capabilities` / `settings` 测试全绿，`ruff check` 零新增告警。

---

### `F2` — 期货三源协同（离线导入 / TqSdk 免费版 / AkShare）
- **推荐 Slug**：`futures-data-sources` ｜ **优先级**：`P0` ｜ **Profile**：`standard` ｜ **前置依赖**：`F1`
- **推荐 `mai` 阶段**：`my-create-feature` → `my-create-prd` → `my-create-design` → `my-review-design` → `my-implement-code` → `my-review-code` → `my-create-test-plan`
- **In-Scope**：
  - 离线历史数据导入器（`offline_import.py` + `api/futures.py` 的 `inspect/apply` + CLI + 前端导入入口）：支持 CSV/Parquet 预检映射、代码归一、夜盘 `trading_date` 校验、幂等覆盖/补缺、主连换月表导入或基于日K成交量/持仓量自动推导。
  - `backend/app/plugins/tqsdk/`（天勤免费版）：`plugin.yaml`、`TqApi` 专用线程隔离、快期凭据先探后存、合约维表/实时快照/近期分钟K/日K 契约与免费版边界显式提示。
  - `backend/app/plugins/akshare_futures/`（AkShare）：`plugin.yaml`、免费日K/主连日K/结算价/持仓量与维表补齐。
  - `kline_sync.py` 接入 `asset_type="futures"` 同步与前端设置页期货能力矩阵分组展示。
- **Out-of-Scope**：不实现盘中持续轮询（归 `F3`）、不改 K 线/分时图表（归 `F3`）。
- **完成标准（DoD）**：
  - 无真实网络与账号的 Mock 契约测试（字段/单位转换、空数据、软失败、超时/断连隔离）；
  - 离线导入幂等测试（重复导入不产生重复行、坏行明确报错不污染分区）；
  - `pytest` + `ruff check` + 前端 `pnpm build` 通过。

---

### `F3` — 期货夜盘实时行情、指标流水线与看盘视图
- **推荐 Slug**：`futures-quotes-and-charts` ｜ **优先级**：`P1` ｜ **Profile**：`standard` ｜ **前置依赖**：`F1`, `F2`
- **推荐 `mai` 阶段**：`my-create-feature` → `my-create-prd` → `my-create-design` → `my-review-design` → `my-implement-code` → `my-review-code` → `my-review-ux` → `my-create-test-plan`
- **In-Scope**：
  - `QuoteService` 新增期货独立轮询开关与夜盘/日盘会话状态机，行情更新触发期货日K与 enriched 增量刷新及 SSE 推送。
  - `indicators/pipeline.py` 适配 `asset_type="futures"`：基于 `pre_settlement` + 维表 `limit_ratio` 计算涨跌停、计算 `oi_change`、跳过股票换手率。
  - 前端：期货行情列表/自选支持；`intraday-chart.ts` 按 `session_profile` 动态生成夜盘+日盘分时轴、按 `multiplier` 算均价线；K 线副图支持切换持仓量与期货信息栏（昨结算价、持仓量、增仓、主力合约、乘数、保证金率）。
- **Out-of-Scope**：不含多空策略筛选与监控规则（归 `F4`）、不含回测与模拟盘（归 `F6`/`F7`）。
- **完成标准（DoD）**：
  - 期货 enriched 指标与结算价涨跌停数值断言测试；
  - 前端动态分时轴（含夜盘 21:00–02:30 与 10:15–10:30 断点）与 `multiplier` 均价线单测；
  - `pytest` + `ruff check` + `pnpm build` 通过，无刷新闪烁。

---

### `F4` — 期货多空策略引擎与盘中监控告警
- **推荐 Slug**：`futures-strategy-and-monitor` ｜ **优先级**：`P1` ｜ **Profile**：`standard` ｜ **前置依赖**：`F3`
- **推荐 `mai` 阶段**：`my-create-feature` → `my-create-prd` → `my-create-design` → `my-review-design` → `my-implement-code` → `my-review-code`
- **In-Scope**：
  - 策略引擎扩展向后兼容的多空信号契约：`signal_entry_long` / `signal_exit_long` / `signal_entry_short` / `signal_exit_short`（或 `target_position ∈ {+1, -1, 0}`）。
  - 期货基础过滤（交易所、合约类型、成交量、持仓量、距到期天数），隔离 A 股专属过滤项。
  - 盘中/夜盘多空信号监控、涨跌停/持仓量异动与合约临近到期/换月提醒，复用现有去重、冷却与飞书/企微/系统通知链路。
- **Out-of-Scope**：不实现资金撮合与保证金计算（归 `F5`/`F6`/`F7`）。
- **完成标准（DoD）**：
  - 期货多空策略执行与过滤单测、A 股存量策略零回归测试；
  - 监控触发、去重与中文通知文案单测 + `pnpm build` 通过。

---

### `F5` — 期货双向今昨仓与逐日盯市账务内核
- **推荐 Slug**：`futures-margin-accounting` ｜ **优先级**：`P0` ｜ **Profile**：`standard` ｜ **前置依赖**：`F1`（可与 `F2`/`F3`/`F4` 并行）
- **推荐 `mai` 阶段**：`my-create-feature` → `my-create-design` → `my-review-design` → `my-implement-code` → `my-review-code`
- **In-Scope**：
  - 纯计算模块 `backend/app/futures/accounting.py`（无磁盘 I/O、无网络依赖）：
    - 双向持仓 `(symbol, side)` + 今/昨仓（`today_qty` / `yd_qty`）；
    - 默认净持仓翻译（反手先平后开、优先平昨）+ 显式锁仓/平今/平昨；
    - 保证金占用、可用资金、风险度、强平触发判定；
    - 按手/按成交额费率、开仓/平昨/平今差异费率、按 `price_tick` 滑点；
    - 盘后按 `settlement_price` 逐日盯市（缺失显式降级 `close` 并记 `mark_basis="close_fallback"`），同步输出盯市盈亏与逐笔浮盈。
- **Out-of-Scope**：不接具体回测循环（归 `F6`）、不接模拟盘持久化与 API（归 `F7`）。
- **完成标准（DoD）**：
  - 固定样本精确数值断言测试全绿：多空双开、T+0 当日开平（平今费率）、隔夜平昨（平昨费率）、反手优先平昨、逐日盯市资金划转（浮盈增可用、浮亏扣可用）、结算价缺失降级、保证金不足拒单与强平边界。

---

### `F6` — 期货多空保证金回测引擎与前端适配
- **推荐 Slug**：`futures-backtest` ｜ **优先级**：`P1` ｜ **Profile**：`standard` ｜ **前置依赖**：`F4`, `F5`
- **推荐 `mai` 阶段**：`my-create-feature` → `my-create-prd` → `my-create-design` → `my-review-design` → `my-implement-code` → `my-review-code` → `my-create-test-plan`
- **In-Scope**：
  - 新增 `backend/app/backtest/futures_simulator.py`，在 `engine.py` 按 `asset_type="futures"` 路由；复用 `F5` 账务内核与现有绩效统计/参数优化框架。
  - 信号（复权主连）与撮合（真实合约 raw 价）严格隔离；支持 T+0、涨跌停板不可成交、换月日自动平旧开新移仓（`exit_reason="rollover"`）并计入移仓成本。
  - 回测报告扩展期货指标（最高风险度、多/空分项收益、移仓次数与成本、平今手续费占比、结算价降级天数）及前端回测页参数/图表适配。
- **Out-of-Scope**：不改动 A 股 `LegacySimulator` 的撮合口径。
- **完成标准（DoD）**：
  - 防未来函数测试、换月移仓精确盈亏与成本断言、涨跌停拒单、A 股回测回归测试全绿 + `pnpm build` 通过。

---

### `F7` — 期货模拟盘与策略自动跟单
- **推荐 Slug**：`futures-paper-trading` ｜ **优先级**：`P1` ｜ **Profile**：`standard` ｜ **前置依赖**：`F3`, `F4`, `F5`
- **推荐 `mai` 阶段**：`my-create-feature` → `my-create-prd` → `my-create-design` → `my-review-design` → `my-implement-code` → `my-review-code` → `my-review-ux` → `my-create-test-plan`
- **In-Scope**：
  - 扩展 `backend/app/strategy/paper.py` 账户元数据增加 `account_type: "equity" | "futures"`（旧账户默认 `"equity"`）并新增 `paper_futures.py`（复用 `F5` 账务内核与 `fills.jsonl` 唯一定账源）。
  - 支持手动下单与策略自动跟单（`paper_watch`）：开多/平多/开空/平空、平今/平昨、盘中/夜盘按实时快照撮合、盘后自动执行逐日盯市结算写入 `nav/`、临近到期/换月提醒。
  - 前端模拟盘页适配：创建期货模拟账户、多空双行持仓、今/昨仓展示、盯市盈亏与逐笔浮盈双列、保证金与风险度仪表。
- **Out-of-Scope**：不接实盘券商/CTP 下单接口。
- **完成标准（DoD）**：
  - 期货模拟盘完整生命周期集成测试（开仓→盘中浮盈→盘后盯市结算→次日平昨→反手→风险度预警）+ 股票旧账户迁移与兼容回归全绿 + `pnpm build` 通过。

---

## 5. `mai` 标准执行 SOP 与防飘逸 Prompt 模板

### 5.1 单个 Feature 的标准执行流
1. **初始化 Feature**：执行 `my-create-feature`，将本文件 `mai-specs/CN_FUTURES_MASTER_PLAN.md` 作为上下文材料登记进该 Feature。
2. **隔离工作区（推荐）**：执行 `my-create-worktree`，基于当前 `main` 为该 Feature 创建独立分支与 worktree。
3. **需求与设计**：
   - 有页面/交互变更的 Feature（`F2/F3/F4/F6/F7`）：先 `my-create-prd`，再 `my-create-design` → `my-review-design`；
   - 纯后端基座 Feature（`F1/F5`）：直接 `my-create-design` → `my-review-design`。
4. **编码实现**：设计评审无 P0/P1 阻塞后，执行 `my-implement-code`。
5. **代码与体验审查**：执行 `my-review-code`（含前端重要交互的加跑 `my-review-ux`）。
6. **测试验收与结项**：关键里程碑执行 `my-create-test-plan`，全部验证通过后合并分支并更新 `mai-specs/ROADMAP.md`。

### 5.2 启动任意 Feature 时的推荐 Prompt 模板（直接复制使用）

```text
请严格按照 mai-specs/CN_FUTURES_MASTER_PLAN.md 中的架构红线、金融口径契约和阶段边界，
以及根目录 CONTRIBUTING.md 和 docs/secondary-development.md 的规范，
使用 my-create-feature 初始化【F1 / futures-foundation】（替换为你当前要做的阶段）。

约束：
1. 严格限定在当前 Feature 的 In-Scope 范围内，严禁提前实现后续 Feature 的功能或顺手重构无关代码。
2. 所有标的代码、单位、夜盘交易日、保证金与逐日盯市口径必须与总纲第 2 节保持 100% 一致。
3. 先读取真实源码与现有测试，再进行设计或修改，不得虚构接口或路径。
4. 完成后按总纲的 DoD 执行实际测试、ruff 检查、前端构建（如适用）及 git diff --check。
```

---

## 6. 每个 Feature 合并前强制自检表（Gate Checklist）

- [ ] **范围受控**：改动严格落在当前 Feature 的 In-Scope，无跨阶段偷跑、无无关格式化或重构。
- [ ] **口径核验**：`change_pct` 小数制、期货 `volume` 按手不乘 100、涨跌停按 `pre_settlement`、夜盘按 `trading_date` 分区、无品种硬编码。
- [ ] **A 股零回归**：现有 `stock / etf / index` 相关测试全部通过，旧配置与旧模拟盘账户兼容可读。
- [ ] **缓存与并发**：数据写入链路同步核对持久化原子写、内存缓存/世代号、DuckDB 视图、SSE 与前端 `queryKeys`。
- [ ] **失败隔离**：数据源失败、缺凭据、空数据、结算价缺失均有显式降级或 fail-closed 测试，不静默跨源、不伪造金融数字。
- [ ] **验证实跑**：已真实执行以下命令并全部通过：
  - `cd backend && uv run pytest <受影响及新增测试> -q`
  - `cd backend && uv run ruff check <改动文件>`
  - `cd frontend && pnpm build`（涉及前端改动时）
  - `git diff --check`
