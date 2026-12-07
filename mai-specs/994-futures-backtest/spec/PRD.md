# PRD：期货多空保证金回测引擎与前端适配（F6）

> 状态：草稿（待评审） | 负责人：汪小帅 | Profile：`standard` | 模板：`mai-specs/_templates/PRD.tmpl.md` | 有效需求来源：本文档（已对齐 `CN_FUTURES_MASTER_PLAN.md` F6 范围及用户确认决策）

[返回需求简报](../BRIEF.md)

## 1. 背景与目标（Why）

- **背景/痛点**：
  - 中国期货原生支持前五阶段（F1 基础域与存储、F2 三源协同、F3 夜盘行情与图表、F4 多空策略与监控、F5 双向今昨仓与逐日盯市账务内核）均已交付，用户已经能够编写并运行期货多空策略，但**无法对期货策略进行符合中国期货市场真实规则的历史回测、参数稳健性优化和滚动样本外检验（WFO）**。
  - 现有回测引擎（Tivelo `LegacySimulator`）面向 A 股单向现货（T+1、无杠杆、前复权 `adj_factor`、昨收涨跌停、按股计价），无法直接套用于中国期货的**双向多空、保证金杠杆、T+0 平今/平昨差异费率、昨结算价涨跌停、主力合约换月移仓、盘后逐日盯市与强平风控**，强行修改将破坏 A 股存量回测口径。
- **目标**：
  - 构建独立隔离的期货多空保证金回测引擎（`backend/app/backtest/futures_simulator.py`），通过 `engine.py` 按 `asset_type="futures"` 路由，完整复用 F5 `backend/app/futures/accounting.py` 账务内核，确保回测与后续模拟盘（F7）账务口径 100% 一致。
  - 参照文华财经 WH8 / CTP 及业内通用防未来函数范式，一次性打通**全市场日线回测、分钟级回测（含夜盘/日盘）、稳健参数优化、滚动样本外检验（WFO）与前端回测页全量适配**。
  - 对数据完整性坚持严格 fail-closed：缺失换月表、底层交割合约 raw 日K或分钟分区时拒绝执行并给出结构化缺失数据诊断报告，杜绝静默降级污染回测收益。
- **成功指标**：
  - 防未来函数、换月移仓双边成本、涨跌停拒单、T+0 平今费率、逐日盯市与强平边界、分钟级覆盖校验、优化/WFO 缓存隔离的自动化测试 100% 通过。
  - 现有 A 股 / ETF 回测、优化、WFO 与前端交互保持零回归。

## 2. 用户与场景（Who / When）

| 用户故事 ID | 目标用户 | 触发场景 | 用户故事：作为…我希望…以便… | 关联需求 |
|---|---|---|---|---|
| US-01 | 期货量化交易者 | 评估一条期货多空策略在历史周期的真实表现 | 作为期货交易者，我希望用 `888` 主连复权序列生成信号、用对应真实交割合约原始价撮合并在换月日自动移仓，以便获得无未来函数且计入真实移仓成本的回测收益。 | FR-01, FR-02, FR-03, FR-04, FR-05, FR-08, FR-12 |
| US-02 | 期货交易者 | 验证单个交割合约（如 `RB2610.SHFE`）的历史交易效果 | 作为期货交易者，我希望直接对具体交割合约执行不换月回测，并在合约临近到期日自动强制平仓，以便还原单合约真实生命周期。 | FR-02, FR-05, FR-08 |
| US-03 | 日内/短线期货交易者 | 验证含分钟级信号或盘中/夜盘精确撮合的期货策略 | 作为日内交易者，我希望在本地期货分钟线覆盖完整的区间内运行分钟级期货回测（含夜盘 21:00–02:30 与日盘），准确计算 T+0 当日开平与平今高手续费，以便评估真实盘中滑点与费率损耗。 | FR-10, FR-05, FR-09 |
| US-04 | 期货策略开发者 | 对比不同资金管理与风控方案 | 作为策略开发者，我希望在回测参数中选择固定手数、保证金占比或名义价值占比仓位模式，并配置触发强平线时自动减仓继续或爆仓即终止，以便检验策略在不同杠杆与风控假设下的稳健性。 | FR-06, FR-07 |
| US-05 | 期货数据使用者 | 本地历史行情或换月表不完整时启动回测 | 作为使用者，我希望在缺少换月表、底层合约日K或分钟K时系统明确拒绝回测并列出缺失的合约与日期区间，以便精准定位补数而不被错误的降级收益误导。 | FR-09, FR-13 |
| US-06 | 量化研究者 | 筛选稳健参数组合并做样本外检验 | 作为量化研究者，我希望直接对期货策略运行稳健参数优化与滚动样本外检验（WFO），以便避免参数过拟合。 | FR-11, FR-13 |
| US-07 | A 股/ETF 既有用户 | 继续使用原有股票策略回测、优化与 WFO | 作为现有用户，我希望引入期货回测后，A 股与 ETF 的所有回测参数、收益口径与页面操作完全不受影响。 | FR-14 |

## 3. 总体业务流程

### BF-01：期货日线多空保证金回测主流程

**参与者与起止**：用户从「回测 → 策略」页选择 `asset_type="futures"` 与期货策略发起回测 → 后端完成预检、信号生成、逐日真实合约撮合与逐日盯市 → 返回扩展回测报告并渲染前端结果（或返回缺失数据诊断报告）。

```mermaid
flowchart TD
    A["用户配置期货回测参数并点击开始回测"] --> B["入口预检: 拦截999指数 / 校验合约规格 / 换月表 / 底层真实合约 raw K线完整性"]
    B -->|缺失关键数据或非法标的| C["fail-closed 拒跑: 返回结构化缺失合约与日期区间报告"]
    B -->|预检通过| D["信号层: 按策略复权方式计算 888 主连复权序列或单合约序列, 生成多空信号"]
    D --> E["逐交易日循环 (t = start..end)"]
    E --> E1{"是否有 T-1 盘后触发的待执行强平?"}
    E1 -->|auto_reduce| E2["在 T 日开盘价执行 F5 plan_force_liquidation 减仓至安全线 (封板则顺延, exit_reason=forced_liquidation)"]
    E1 -->|stop_on_liquidation| O["在 T 日开盘价全平持仓并终止后续回测, 标记爆仓日"]
    E1 -->|无| F
    E2 --> F{"当日是否换月日 / 合约到期日?"}
    F -->|换月日| G["换月与信号合并决策: 若同日平仓则仅平旧; 若同日反手则平旧并在新合约开反手; 否则平旧开新 (exit_reason=rollover)"]
    F -->|到期日| H["在到期合约 raw 价强制平仓 (exit_reason=contract_expiry)"]
    F -->|普通日| I["按 entry_fill/exit_fill 处理多空信号及止损止盈 (优先平昨, 检涨跌停与保证金)"]
    G --> I
    H --> I
    I --> J["盘后调用 F5 settle_day 执行结算价逐日盯市 (缺失降级 close 并记 mark_basis)"]
    J --> K{"assess_risk: 风险度 >= force_close_ratio?"}
    K -->|是| K1["标记次交易日开盘待执行强平 (若今日为最后交易日则在收盘结清)"]
    K -->|否| L["记录当日权益/风险度/持仓快照"]
    K1 --> L
    L --> P{"是否最后一个交易日?"}
    P -->|否| E
    P -->|是| Q["汇总期货扩展指标 + 交易明细 + 权益/风险度曲线并返回前端"]
    O --> Q
```

**流程说明**：
- 预检严格在撮合前执行（FR-09），`999` 指数合约、核心规格缺失、换月表缺失或底层真实合约 raw 日K缺失直接 fail-closed 返回诊断报告，不进入撮合循环。
- 信号层与撮合层物理隔离（FR-03）：`888` 主连仅用于复权信号计算；所有下单、止损止盈、涨跌停校验、保证金与盯市全部作用在真实交割合约 raw 价格上。
- 盘后强平严格杜绝未来函数与状态机冲突（FR-07）：`T` 日盘后 `settle_day` 完成结算后不再回写 `T` 日订单，触发强平线后登记为 `T+1` 日开盘强平执行。
- 换月日与同日平仓/反手信号合并决策（FR-04），避免无意义的“移仓新开 → 当日平今”双重损耗。

### BF-02：期货分钟级回测流程

**参与者与起止**：用户选择分钟级期货策略或开启分钟精确撮合（`minute_fill=true`）→ 系统校验目标窗口内所有交易日（按 `trading_date`）与涉及真实合约的期货分钟分区 100% 覆盖 → 逐交易日按北京墙钟时间（夜盘 21:00–02:30 接日盘 09:00–15:15）因果回放撮合 → 日终执行逐日盯市。

```mermaid
flowchart LR
    A["发起期货分钟级回测"] --> B["覆盖率预检: 按 trading_date 检查全窗口分钟分区"]
    B -->|任意交易日/合约缺失| C["fail-closed 拒跑: 报告缺失分钟数据的合约与交易日清单"]
    B -->|100% 覆盖| D["逐交易日加载 T-1 日线窗口 + T 日完整分钟分区 (夜盘+日盘)"]
    D --> E["按分钟时间戳因果回放多空信号与盘中撮合 (T+0 计平今费率, 检分钟涨跌停)"]
    E --> F["日终复用 F5 执行结算价逐日盯市与强平判定"]
    F --> G["汇总期货报告并返回"]
```

**流程说明**：
- 严格遵循 `CONTRIBUTING.md` §3.3 与 §5.3：分钟线时间戳为北京墙钟 naive `datetime`（严禁对 `00:00–02:30` 夜盘时段套用 A 股的 naive-UTC +8h 启发式修正）；仅当分钟数据完整覆盖目标回测窗口时允许执行（FR-10）。

### BF-03：期货参数优化与滚动样本外检验（WFO）流程

**参与者与起止**：用户从「回测 → 验证」页（稳健优化 / 滚动样本外检验）选择期货策略并配置参数网格与期货回测参数 → 后端按含期货维度的缓存键加载面板与换月/规格数据 → 复用期货撮合器并行/批量评估各参数组合与各 WFO 折 → 输出参数稳健性诊断与样本外拼接曲线。

```mermaid
flowchart LR
    A["在验证页选择期货策略与网格参数"] --> B["期货数据预检 (同 BF-01)"]
    B -->|缺数| C["fail-closed 返回缺失数据报告"]
    B -->|通过| D["按期货缓存键加载共享数据与合约规格"]
    D --> E["稳健优化分段评估 / WFO 训练窗寻优 + 样本外窗验证"]
    E --> F["输出期货指标排序、参数高原/收敛徽章与样本外汇总"]
```

## 4. 功能需求（What）

### 4.1 新增需求

| 需求编号 | 触发条件 | 输入 | 预期行为 | 输出/结果 | 关联需求编号 |
|---|---|---|---|---|---|
| FR-01 | 用户发起 `asset_type="futures"` 的策略回测、优化或 WFO 请求 | 策略回测请求（含 `asset_type="futures"` 及期货配置项） | 在 `BacktestEngine` / 策略回测入口按 `asset_type == "futures"` 路由至新增独立撮合器 `backend/app/backtest/futures_simulator.py`，全程复用 F5 `backend/app/futures/accounting.py` 执行账务、保证金、滑点、费率与盯市计算；不进入 A 股 `LegacySimulator`。 | 期货回测按独立撮合器执行，返回标准兼容 + 期货扩展字段的回测结果；A 股路径完全隔离。 | FR-02~FR-12 |
| FR-02 | 用户选择全市场任意 6 大交易所期货标的（单标的或多标的组合） | `symbols`（`888` 主连合约、具体交割合约，或策略筛选池）及 `futures_instruments` 维表 | 支持两种可交易标的模式并拦截不可交易指数：<br>1. **`888` 主连模式**：通过 `futures_rollover` 将每个交易日映射至当前主力真实交割合约，换月日自动移仓；<br>2. **具体交割合约模式**（如 `RB2610.SHFE`）：直接在该合约上撮合、不换月，到达 `expire_date`（或可配提前 `expiry_close_days_before` 个交易日，默认 `0` 即到期日收盘前）仍持仓则强制平仓（`exit_reason="contract_expiry"`）；<br>3. **`999` 品种指数拦截**：若标的池包含 `999` 品种加权指数（如 `RB999.SHFE`），直接 fail-closed 拒跑并提示不可直接交易（COPY-09）。<br>所有合约乘数、最小变动价位、保证金率、手续费率、涨跌停比例均从 `futures_instruments` 读取，严禁品种硬编码。 | 全市场 6 大交易所（SHFE/DCE/CZCE/INE/GFEX/CFFEX）主连与具体合约均可准确回测，不可交易指数被显式拦截。 | FR-03, FR-04, FR-09, BR-02 |
| FR-03 | 期货 `888` 主连策略进入信号计算与撮合阶段 | `888` 主连日K、`futures_rollover` 换月表、策略复权方式（`back_diff` 默认 / `back_ratio` / `raw`）、底层真实交割合约 raw 日K | 严格隔离信号价格与撮合价格：<br>1. 信号层使用 `futures_rollover` 计算的后复权连续序列（默认价差复权 `back_diff`，支持策略级配置）生成多空信号（`signal_entry_long` / `signal_exit_long` / `signal_entry_short` / `signal_exit_short` 或 `target_position`）；<br>2. 撮合层只使用对应交易日活跃真实交割合约的 **raw 原始价** 执行成交、止损止盈、涨跌停判定与逐日盯市，严禁用复权价撮合。 | 杜绝移仓跳空污染技术指标信号，同时保证每一笔成交价格均为真实合约可成交原始价。 | FR-02, FR-04, BR-03 |
| FR-04 | 回测推进至 `futures_rollover` 记录的换月交易日，且当前持有旧主力合约仓位 | 换月事件 `(trade_date, from_symbol, to_symbol)`、当前旧合约持仓、当日策略信号、换月时点配置 `roll_timing` | 在换月日执行**换月与同日信号合并决策**，杜绝无意义的“先移仓新开 → 同日平今”双重损耗：<br>1. 若当日策略对旧持仓发出**平仓信号**：直接平掉旧主力 `from_symbol`（`exit_reason="signal"`），**不再开新主力**；<br>2. 若当日策略发出**反手信号**：直接平掉旧主力 `from_symbol`（`exit_reason="reverse"`），并在新主力 `to_symbol` 上直接开立**反手方向**仓位；<br>3. 若无平仓/反手信号：显式执行两笔真实移仓交易——按旧主力 `from_symbol` 当日对应时点 raw 价平旧仓（`exit_reason="rollover"`，按今/昨仓计费率与 tick 滑点），再按新主力 `to_symbol` 同时点 raw 价开同方向新仓（重新核验保证金，不足时按可用资金下调手数或拒开并记录告警）；<br>4. `roll_timing` 默认 **`roll_open`（换月日开盘价）**，可选 **`roll_close`（换月日收盘价）**；若任一腿涨跌停封板不可成交，延迟至下一可成交交易日继续完成移仓并记录事件。 | 交易明细清晰记录换月平仓与开仓记录，双边手续费与滑点准确计入移仓成本，且同日信号不产生多余平今磨损。 | FR-02, FR-03, FR-12 |
| FR-05 | 策略产生多空开仓/平仓/反手信号，或持仓触发止损/止盈/最大持仓天数 | 信号方向、目标仓位、`entry_fill`/`exit_fill`、`slippage_ticks`（默认 `1`）、`fee_multiplier`（默认 `1.0`）、`stop_loss`/`take_profit`/`trailing_take_profit_*`/`max_hold_days`、合约 OHLC、`pre_settlement`、`limit_ratio` | 1. **成交时点**：日线信号默认 **`open_t+1`（次日开盘价成交，无未来函数）**，兼容 `close_t`（当日收盘价，前端显式标注风险）；<br>2. **T+0、费率与滑点口径**：支持当日开平并按 F5 计平今费率，默认净持仓语义（反手拆腿先平后开、优先平昨）；滑点按 F5 `slippage_ticks`（`price_tick` 整数跳 + `Decimal` 对齐），手续费按维表费率 × `fee_multiplier`，忽略股票 `stamp_tax_pct` 与 `slippage_bps`；<br>3. **多空止损/止盈口径**：`stop_loss`、`take_profit`、`trailing_take_profit_activate/drawdown` 均按**合约标的价格变动百分比**计算（非杠杆保证金收益率）——多头价格下跌触发止损、上涨触发止盈；空头价格上涨触发止损、下跌触发止盈；到达 `max_hold_days` 时平仓；<br>4. **涨跌停拒单**：基于 `pre_settlement` 与 `limit_ratio` 判定，一字涨停或买入价触涨停板禁止开多/平空，一字跌停或卖出价触跌停板禁止开空/平多，记录拒单计数与明细。 | 撮合结果严格满足防未来函数、F5 费率/滑点契约、多空标的价格止损止盈与涨跌停板约束。 | FR-01, FR-08, BR-04, BR-05 |
| FR-06 | 用户配置期货回测的资金与仓位分配方式 | `position_sizing_mode`（`fixed_lots` / `margin_pct` / `notional_pct`）、`fixed_lots`、`margin_pct_per_trade`、`notional_pct_per_trade`、`max_positions`、`max_margin_ratio`（账户最大保证金占用上限） | 参照文华财经 WH8 / 业内通用期货仓位管理范式计算目标开仓手数（向下取整，至少 1 手，不足 1 手保证金则拒单）：<br>1. **固定手数（`fixed_lots`）**：每次开仓固定 N 手；<br>2. **保证金占比（`margin_pct`，默认）**：按 `floor((动态权益 * 单标的保证金占比) / 单手开仓保证金)` 计算手数，并受全局最大保证金占用比例与可用资金双重约束；<br>3. **名义价值占比（`notional_pct`）**：按 `floor((动态权益 * 目标名义杠杆/占比) / (价格 * 乘数))` 计算手数，同样受可用资金与保证金上限约束。 | 三种仓位模式计算精确、可复现，杜绝出现非整数手或超保证金开仓。 | FR-01, FR-13 |
| FR-07 | 盘后逐日盯市后（或分钟回测盘中盯市后）账户风险度达到强平阈值 | `force_close_policy`（`auto_reduce` 默认 / `stop_on_liquidation`）、F5 `FuturesAccountConfig` 参数：`warning_ratio`（默认 `0.80`）、`force_close_ratio`（默认 `1.00`）、`lock_margin_mode`（默认 `max_side` 单边大边，可选 `both_sides` 双边全额） | 1. **执行时点防未来函数（对齐 CTP 追保强平与 F5 交易日状态机）**：<br>&nbsp;&nbsp;- **日线回测**：`T` 日盘后 `settle_day` 结算完成后调用 `assess_risk()`，若 `risk_ratio >= force_close_ratio`，登记待强平并在 **`T+1` 交易日开盘价**执行强平（避免结算后在 `T` 日回写订单触发 `STALE_TRADE_DATE`；若 `T+1` 开盘涨跌停封板则顺延至下一可成交日；若 `T` 为回测最后一日则在回测结束时结清）；<br>&nbsp;&nbsp;- **分钟级回测**：盘中某分钟实时盯市触发强平阈值，在**下一分钟开盘价**立即执行强平；<br>2. **默认模式 `auto_reduce`**：调用 F5 `FuturesAccount.plan_force_liquidation(target_ratio=warning_ratio, slippage_ticks=...)` 逐笔强平直至风险度回落至安全线以下，记录 `exit_reason="forced_liquidation"` 后继续后续回测；<br>3. **可选模式 `stop_on_liquidation`**：在强平执行时点全平所有持仓并立即终止回测，记录爆仓日期与爆仓状态；若权益归零或穿仓（≤ 0），两种模式均停止开新仓并标记爆仓。 | 强平逻辑既严格无未来函数、遵守 F5 状态机守卫，又支持用户切换“减仓继续”与“爆仓即止”。 | FR-01, FR-08, FR-12 |
| FR-08 | 每个交易日撮合结束进入盘后结算 | 当日活跃合约 `settlement_price`（若缺失则取当日 `close`）、F5 账务引擎实例 | 调用 F5 `settle_day` 按 `settlement_price` 执行逐日盯市无负债结算：浮盈划入可用资金、浮亏从可用资金扣除、次日重置盯市基准价并保留 `open_avg_price`；当合约当日缺少 `settlement_price` 时显式降级为 `close` 并打标 `mark_basis="close_fallback"`，累计「结算价降级天数」并在报告中显式告警。 | 净值曲线同时准确反映逐日盯市动态权益、当日盯市盈亏与逐笔持仓浮盈；无静默失真。 | FR-01, FR-07, FR-12, BR-06 |
| FR-09 | 回测、优化或 WFO 预检阶段发现标的非法或数据不完整 | 目标 `symbols`、日期区间 `[start, end]`、是否分钟级、本地 `futures_instruments` / `futures_rollover` / 日K / 分钟K 分区 | 严格执行 **fail-closed 拒跑**，不得静默降级用主连 raw 价替代真实合约撮合或跳过缺失日：<br>1. 拦截 `999` 不可交易品种指数（FR-02）；<br>2. 检查每个目标标的及底层交割合约的核心规格（乘数、最小变动价位、保证金率）是否齐全；<br>3. `888` 主连模式检查 `futures_rollover` 是否存在且覆盖 `[start, end]`，并推导全区间所需全部底层真实交割合约及其活跃日期段；<br>4. 检查所有涉及的真实交割合约在对应活跃日期段的 raw 日K（以及分钟回测时的 `trading_date` 分钟分区）是否完整；<br>5. 任一项缺失即返回 HTTP 400（或任务失败事件）+ **结构化缺失数据诊断对象 `missing_data`**，包含：`invalid_symbols`（不可交易指数等）、`missing_specs`（缺规格合约）、`missing_rollover`（缺换月表主连）、`missing_daily_bars`（`[{symbol, missing_dates, date_ranges, missing_count}]`）、`missing_minute_bars`（`[{symbol, missing_trading_dates, date_ranges, missing_count}]`）及恢复建议文案。 | 数据缺失或标的不合规时立即阻止错误回测，前端可直接展示精确到「合约 + 缺失日期区间」的诊断表，引导用户补数。 | FR-02, FR-10, FR-11, FR-13 |
| FR-10 | 用户对期货分钟级策略（`minute_filter`）或开启分钟精确撮合（`minute_fill=true`）的期货策略发起回测 | 期货策略（`minute_filter` 或日线信号 + `minute_fill`）、`[start, end]`、本地 `kline_futures_minute` 按 `trading_date` 分区 | 1. 解除 `_guard_minute_strategy_backtest` 的“仅 A 股”限制，支持 `asset_type="futures"`；<br>2. **数据契约与覆盖强检**：无论 `minute_filter`（盘中/夜盘分钟策略逐分钟生成多空信号）还是 `minute_fill=true`（日线信号 + 盘中/夜盘分钟精确止损止盈与撮合），均按 `trading_date` 预检全部活跃真实交割合约（主连映射后的底层交割合约，或指定的具体交割合约）在目标窗口内的分钟分区 100% 覆盖；缺失任一交易日/合约即 fail-closed 拒跑并输出 `missing_minute_bars`；<br>3. **夜盘北京墙钟与换月时点**：逐交易日加载截止 `T-1` 的日线窗口（防未来函数）+ `T` 日完整分钟分区（前一日 21:00–23:00、凌晨 00:00–02:30 及日盘 09:00–15:15 北京墙钟 naive 时间），**严禁对 `00:00–02:30` 套用 A 股 naive-UTC +8h 折算**；换月日若配置 `roll_open`，在 `trading_date` 首根有效分钟K开盘价移仓（有夜盘即夜盘开盘 21:00，无夜盘即日盘开盘 09:00），`roll_close` 在当日最后一根分钟K收盘价移仓；<br>4. 盘中触发开平/反手/止损/风险度强平按下一分钟开盘价（或信号触发分钟收盘价，依 `exit_fill` 配置）以真实合约 raw 价撮合，当日开平按 F5 今仓计平今费率；日终按 `settlement_price` 执行逐日盯市。 | 完整打通中国期货夜盘+日盘分钟策略与分钟精确撮合，明确区分两类分钟模式、夜盘换月时点与 T+0 平今成本。 | FR-01, FR-05, FR-07, FR-09, BR-07 |
| FR-11 | 用户在「回测 → 验证」页对期货策略发起稳健参数优化（`robust_optimizer` / `optimizer`）或滚动样本外检验（`walkforward`） | 期货策略 ID、参数网格、优化目标、期货回测配置项（仓位模式、换月时点、滑点跳数、费率倍数、强平策略等）、`asset_type="futures"` | 1. 参数优化与 WFO 全链路支持 `asset_type="futures"` 并透传期货配置项至 `futures_simulator`；<br>2. **模式边界**：期货单次回测、稳健优化与 WFO 统一使用 **`mode="position"`**（真实保证金与换月组合回测），不支持无保证金语义的 `mode="full"`（传入 `mode="full"` 时 fail-closed 报错提示）；<br>3. 共享面板/矩阵缓存键纳入期货专属维度（`asset_type`、复权方式、换月表与合约规格版本/摘要、强平与保证金模式、滑点跳数与费率倍数），杜绝跨模式串缓存；<br>4. 保持每折（fold）完整覆盖与防未来函数隔离，结果行补充期货核心风控指标（最高风险度、移仓成本、平今费占比、强平次数）。 | 用户可直接对期货多空策略执行稳健参数优化与 WFO，复用现有参数高原/收敛诊断与样本外汇总视图。 | FR-01, FR-09, FR-13 |
| FR-12 | 期货单次回测完成，生成报告与交易明细 | `futures_simulator` 完整运行轨迹（每日快照、成交记录、盯市记录、告警事件） | 在复用现有 `stats_v2` 通用指标（年化收益、夏普、索提诺、最大回撤、卡玛、胜率、盈亏比等）基础上，扩展期货专属报告块 `futures_metrics`：<br>1. **风险与资金**：最高风险度（`max_risk_ratio`）、平均保证金占用率（`avg_margin_ratio`）、强平次数（`forced_liquidation_count`）、是否爆仓（`liquidated` 及 `liquidation_date`）；<br>2. **多空分项**：多头总收益/交易数/胜率（`long_pnl` / `long_trades` / `long_win_rate`）、空头总收益/交易数/胜率（`short_pnl` / `short_trades` / `short_win_rate`）；<br>3. **移仓与费用**：移仓次数（`rollover_count`）、移仓总成本（手续费+滑点 `rollover_cost`）、平今手续费金额与占总手续费比例（`close_today_fee` / `close_today_fee_ratio`）、总手续费与总滑点；<br>4. **数据质量与口径**：结算价降级天数（`close_fallback_days`）、涨跌停拒单次数（`limit_reject_count`）、保证金不足拒单次数（`margin_reject_count`）；<br>5. **曲线与明细**：每日净值序列补充 `margin_used`、`available_cash`、`risk_ratio`、`daily_mtm_pnl`、`cumulative_open_pnl`；交易明细每条记录包含 `side`（`long`/`short`）、`contract_symbol`（真实交割合约）、`signal_symbol`（若来自主连）、`lots`（手数）、`offset_flag`（开/平昨/平今）、`exit_reason`（含 `rollover` / `forced_liquidation` / `contract_expiry`）、`commission`、`slippage`、`realized_pnl`。 | 报告全面呈现中国期货回测的核心盈亏结构、成本损耗、杠杆风险与数据降级告警。 | FR-01, FR-04, FR-07, FR-08, FR-13 |
| FR-13 | 用户访问前端「回测」页并选择期货资产或期货策略 | `frontend/src/pages/Backtest.tsx`、`StrategyBacktest.tsx`、`StrategyOptimizer.tsx`、`StrategyWalkForward.tsx`、`api.ts`、`queryKeys.ts` | 1. **资产类型与策略联动**：支持切换或自动识别 `asset_type="futures"`（选中期货策略时自动切至期货配置态，A 股策略保持原态）；<br>2. **期货参数区**：展示标的模式（主连/具体合约）、复权方式（价差/比率/不复权）、仓位模式（保证金占比/固定手数/名义价值占比）、成交与换月时点（次日开盘/当日收盘；换月开盘/换月收盘）、滑点跳数（`slippage_ticks`）与费率倍数（`fee_multiplier`）、分钟回测开关、锁仓保证金模式（单边大边/双边全额）、强平策略（自动减仓继续/爆仓即终止）及 `warning_ratio`/`force_close_ratio`；隐藏无意义的 A 股专属项（印花税、`slippage_bps`）与不适用于期货的 `mode="full"` 选项；<br>3. **报告与图表区**：新增期货专属指标概览栏（最高风险度、多/空收益拆分、移仓次数与成本、平今费占比、结算价降级天数）、净值图支持叠加/切换「风险度 & 保证金占用」副轴、交易明细表支持方向徽标（多/空）与换月/强平/到期原因标签；<br>4. **缺失数据诊断面板**：当后端返回 fail-closed `missing_data` 时，以结构化告警卡片展示不可交易指数拦截、缺失换月表及缺失日K/分钟K的合约与日期区间，并提供跳转「设置 → 离线导入/数据源」的快捷入口；<br>5. **验证页与候选方案适配**：`StrategyOptimizer.tsx` 与 `StrategyWalkForward.tsx` 支持选择期货策略并透传期货回测参数，结果表展示期货风控列；期货回测保存为研究候选方案（`ResearchCandidate`）及「载入复测」时完整保留并还原 `asset_type="futures"` 与期货参数快照。 | 前端完整承载期货日线/分钟回测、优化、WFO、候选沉淀与缺失数据诊断，风格与现有暗/亮色设计体系一致。 | FR-01~FR-12, UI-01~UI-03 |

### 4.2 变更需求

| 需求编号 | 触发条件 | 输入 | 预期行为 | 输出/结果 | 关联需求编号 |
|---|---|---|---|---|---|
| FR-14 | 用户对 A 股或 ETF 执行策略回测、信号回测、因子回测、稳健优化或 WFO | 既有 `asset_type="stock"` / `"etf"` 请求（不含期货新增字段） | 原行为保持不变 → 期货新增请求字段全部提供向后兼容默认值；未传或 `asset_type != "futures"` 时完整沿用原有 `LegacySimulator`、原有 `stats_v2` 响应结构与前端既有交互，不改变任何股票撮合语义、收益数值或缓存键。 | A 股 / ETF 全链路测试与历史候选方案（`ResearchCandidate`）100% 兼容、零回归。 | FR-01, FR-11, FR-13 |

## 5. UI 视觉与交互

### UI-01：策略回测页 — 期货参数配置、报告与缺失数据诊断

**设计依据与原型**：
- 静态 HTML 高保真原型：[spec/prototype/index.html](prototype/index.html)（含状态切换栏：`默认成功态` / `结算价降级与强平告警态` / `缺失数据拒跑诊断态` / `稳健优化与 WFO 期货态`）
- 宿主设计规范与样式基线：[mai-specs/_ui/PROTOTYPE_BASELINE.md](../../_ui/PROTOTYPE_BASELINE.md)、[mai-specs/_ui/base.css](../../_ui/base.css)、[frontend/src/index.css](../../../frontend/src/index.css)
- 参考宿主页面：[frontend/src/pages/Backtest.tsx](../../../frontend/src/pages/Backtest.tsx)、[frontend/src/pages/backtest/StrategyBacktest.tsx](../../../frontend/src/pages/backtest/StrategyBacktest.tsx)、[frontend/src/pages/backtest/StrategyOptimizer.tsx](../../../frontend/src/pages/backtest/StrategyOptimizer.tsx)

| 页面区域/控件 | 新增/变更 | 对照原型/设计的功能与交互说明 | 关联需求 |
|---|---|---|---|
| 左侧参数栏 — 市场/策略选择 | 变更 | 支持按「A 股 / ETF / 期货」筛选或选中期货策略自动进入期货配置态；明确展示「期货多空保证金引擎」标识，隐藏 A 股印花税等无关项。 | FR-13, FR-14 |
| 左侧参数栏 — 期货专属配置分组 | 新增 | 分组收纳：复权信号方式（价差复权/比率复权/不复权）、仓位分配（保证金占比/固定手数/名义价值占比 + 数值输入）、成交与换月时点（信号成交点 + 换月移仓时点）、分钟级回测开关、保证金与风控（单边大边/双边全额、强平策略：自动减仓继续 / 爆仓即止、强平风险度阈值）。 | FR-04, FR-05, FR-06, FR-07, FR-10, FR-13 |
| 右侧报告区 — 顶部告警横幅 | 新增 | 按需出现：若存在 `close_fallback_days > 0` 显示黄色提示（说明缺失结算价天数已按收盘价降级盯市）；若触发强平/爆仓显示红色提示（说明强平次数或爆仓日期）。无异常时不占位。 | FR-07, FR-08, FR-12 |
| 右侧报告区 — 期货扩展指标栏 | 新增 | 紧邻通用绩效 KPI 下方，紧凑展示：最高风险度（超 80% 警告色、超 100% 危险色）、多头盈亏 / 胜率、空头盈亏 / 胜率、移仓次数与成本、平今手续费占比、涨跌停/保证金拒单次数。所有数字使用等宽字体 `.mono`。 | FR-12, FR-13 |
| 右侧报告区 — 净值与风险度图表 | 变更 | 复用 `StrategyNavChart` 外壳，期货态支持切换/叠加「账户风险度（%）与保证金占用」副轴，并在换月日、强平日标注事件点。 | FR-12, FR-13 |
| 右侧报告区 — 交易明细表 | 变更 | 期货态列调整为：日期/时间、合约（显示真实交割合约，悬停或副标显示对应主连）、方向（红「多」/绿「空」徽标）、开平动作（开仓/平昨/平今/换月/强平/到期）、手数（手）、成交价（raw）、手续费/滑点、逐笔盈亏、状态/原因。 | FR-04, FR-12, FR-13 |
| 右侧报告区 — 缺失数据拒跑诊断面板 | 新增 | 后端返回 fail-closed 缺失数据错误时替换空白错误条，以结构化表格分块列出：缺失合约规格、缺失换月表的主连、缺失 raw 日K/分钟K 的具体合约与日期区间，底部提供「前往离线导入」与「检查数据源设置」快捷按钮。 | FR-09, FR-13 |

### UI-02：验证页（稳健优化 / 滚动样本外检验）— 期货适配

| 页面区域/控件 | 新增/变更 | 对照原型/设计的功能与交互说明 | 关联需求 |
|---|---|---|---|
| 优化 / WFO 参数区 | 变更 | 选中期货策略时展开精简期货回测参数折叠区（仓位模式、换月时点、强平策略、分钟回测开关），并在提交时透传至后端优化与 WFO 接口。 | FR-11, FR-13 |
| 优化 / WFO 结果表 | 变更 | 期货策略结果表追加「最高风险度」「移仓成本」「强平次数」等关键风控列，便于筛选高收益且未濒临强平的稳健参数组。 | FR-11, FR-12, FR-13 |

**状态与反馈**：
- **默认/空态**：未运行回测时展示配置引导，不显示无意义占位 KPI；
- **运行中态**：沿用现有 SSE 进度条与「停止回测」按钮，按阶段提示「预检数据 → 生成信号 → 逐日/分钟撮合 → 汇总报告」；
- **数据缺失拒跑态**：展示结构化缺失数据诊断面板（列明合约与缺失日期区间），提供恢复入口，保留用户当前表单参数不清空；
- **告警态**：结算价降级、触发强平或爆仓时在报告顶部以清晰告警条提示，不阻断查看完整明细；
- **切换资产态**：在 A 股 / ETF / 期货策略间切换时自动重置不兼容的局部配置并更新 `queryKeys`，避免串用前一次回测结果。

## 6. 业务规则与约束（Rules）

| 规则 ID | 业务规则、状态流转、权限或数据约束 | 关联需求 |
|---|---|---|
| BR-01 | **独立撮合器隔离**：期货回测必须独立实现于 `backend/app/backtest/futures_simulator.py`，通过 `engine.py` 按 `asset_type == "futures"` 路由；严禁在股票 `LegacySimulator` 中添加期货分支破坏 A 股逻辑。 | FR-01, FR-14 |
| BR-02 | **标的代码归一与零品种硬编码**：所有输入与输出代码统一大写带交易所后缀（`RB2610.SHFE`、`MA2609.CZCE`、`RB888.SHFE`）；所有合约乘数、最小变动价位、保证金率、手续费率、涨跌停比例必须来自 `futures_instruments` 维表（含用户覆盖），严禁在代码中硬编码任何品种参数。 | FR-02 |
| BR-03 | **信号与撮合分离（防未来函数 & 防移仓价差污染）**：`888` 主连复权序列仅用于信号层；撮合层严格使用真实交割合约 raw 原始价；日线信号默认次日开盘（`open_t+1`）成交；分钟级回测的日线条件窗口严格截止 `T-1`。 | FR-03, FR-05, FR-10 |
| BR-04 | **单位与涨跌停口径**：期货 `volume` 与 `open_interest` 一律按**手**计量（严禁乘 100）；`change_pct` 入口统一小数制；涨跌停价严格基于昨结算价 `pre_settlement` + `limit_ratio` 计算。 | FR-05 |
| BR-05 | **统一账务内核**：双向持仓 `(symbol, side)`、今/昨仓拆分、净持仓反手先平后开且优先平昨、差异费率（按手/按成交额，开仓/平昨/平今）、`Decimal` 对齐 tick 滑点、单边大边/双边全额保证金模式、强平计划与逐日盯市，全部直接调用 F5 `backend/app/futures/accounting.py`，严禁在回测层重写第二套账务公式。 | FR-01, FR-05, FR-07, FR-08 |
| BR-06 | **结算价缺失显式降级**：盘后逐日盯市优先使用真实合约当日 `settlement_price`；缺失时允许降级为当日 `close`，但必须打标 `mark_basis="close_fallback"`、累加 `close_fallback_days` 并在报告中显式告警。 | FR-08, FR-12 |
| BR-07 | **期货分钟时间与 `trading_date` 归属**：期货分钟线 `datetime` 为北京墙钟 naive 时间，`>= 18:00` 夜盘及 `00:00–02:30` 凌晨夜盘均归属同一期货交易日 `trading_date`；回放逻辑严禁对 `00:00–02:30` 套用 A 股 naive-UTC +8h 转换。 | FR-10 |
| BR-08 | **缺失数据 fail-closed**：缺少核心合约规格、主连缺少 `futures_rollover` 换月表、底层真实交割合约在活跃期缺少 raw 日K、或分钟级回测缺少目标窗口任意交易日分钟分区时，一律拒绝执行并返回结构化缺失数据报告，禁止静默降级用主连价撮合或静默跳过缺失日。 | FR-09, FR-10 |
| BR-09 | **缓存键与并发一致性**：PanelCache、优化器与 WFO 共享矩阵的缓存键必须覆盖 `asset_type`、复权方式、换月表与合约规格版本/修改时间及期货撮合配置；切换资产或策略后前端 `queryKeys` 必须隔离。 | FR-11, FR-13, FR-14 |
| BR-10 | **多源与安全边界**：回测只通过 `DataStore` / `KlineRepository` 读取本地标准化 Parquet/DuckDB 数据，严禁在回测层或 API 层直接请求第三方行情 SDK 或绕过仓储读裸文件。 | FR-01, FR-09 |

| 非功能 ID | 性能、可靠性、安全或可访问性要求 | 适用条件与验证口径 |
|---|---|---|
| NFR-01 | **结果确定性**：相同输入、相同历史数据与规格下，期货日线回测、分钟回测、优化与 WFO 的净值、交易明细与指标必须 100% 比特级/数值级可复现（无隐式 `datetime.now` 或字典无序遍历漂移）。 | 连续两次运行同一配置断言数值与交易序列完全一致。 |
| NFR-02 | **计算性能**：单品种 3 年日线回测耗时控制在 2 秒内；10 品种 1 年日线回测控制在 5 秒内；优化/WFO 复用共享数据面板不重复全量扫盘。 | 本地测试集基准计时验证，无逐行 Polars 重复扫描。 |
| NFR-03 | **A 股零回归**：现有 `backend/tests/` 中所有回测、优化、WFO、策略测试全部通过，前端 `pnpm build` 零错误。 | `uv run pytest` + `uv run ruff check` + `pnpm build` + `git diff --check`。 |
| NFR-04 | **响应式与可访问性**：前端回测页期货参数区、指标栏与缺失数据诊断面板在常见桌面（1440px）与窄屏（≤1024px）下无重叠、无关键按钮截断、表单控件具备 `label`/`aria-label` 与键盘焦点样式。 | 静态原型检查 + 实机浏览器暗/亮色及窄屏核验。 |

## 7. 范围与边界（Scope）

- **包含**：
  - 独立期货回测撮合器 `backend/app/backtest/futures_simulator.py` 与 `engine.py` / `strategy.py` / `api/backtest.py` 路由接入（FR-01~FR-09）；
  - 全市场 6 大交易所 `888` 主连（自动映射底层真实合约 + 换月移仓）与具体交割合约（到期强平）日线回测（FR-02~FR-08）；
  - 期货分钟级策略回放与分钟精确撮合（`minute_replay.py` 期货适配 + `trading_date` 覆盖强检，FR-10）；
  - 期货稳健参数优化（`optimizer.py` / `robust_optimizer.py`）与滚动样本外检验（`walkforward.py`）全链路打通（FR-11）；
  - 期货扩展回测报告指标与前端回测页（策略页 + 验证页 + 缺失数据诊断面板）全量适配（FR-12, FR-13）；
  - A 股 / ETF 既有回测全链路向后兼容与零回归（FR-14）。
- **不包含**：
  - 期货模拟盘账户持久化、盘中实时快照自动跟单与盘后定时盯市任务（归属下一阶段 **F7 `futures-paper-trading`**）；
  - 实盘期货柜台 / CTP 下单接口；
  - 期货因子挖掘（`FactorBacktest` / `MiningWorkbench`）与引擎研究快照回测的期货扩展（如需扩展另立需求）；
  - 改动 A 股 `LegacySimulator` 撮合口径。
- **依赖**：
  - F1（`999-futures-foundation`）：`symbols.py`、`sessions.py`、`specs.py`、`rollover.py` 及期货 Parquet/DuckDB 存储分区（已完成）；
  - F4（`996-futures-strategy-and-monitor`）：期货多空策略信号契约与基础过滤（已完成）；
  - F5（`995-futures-margin-accounting`）：`backend/app/futures/accounting.py` 双向今昨仓与逐日盯市纯计算账务内核（已完成）。

## 8. 研发资源

| 资源 ID | 类型 | 实际链接/路径或本文位置 | 用途/关联需求 | 确认与核验状态 |
|---|---|---|---|---|
| RES-01 | 静态高保真原型 | [spec/prototype/index.html](prototype/index.html) | 前端策略回测（默认态/告警态/缺失数据拒跑态）与验证页期货态参考（UI-01, UI-02, FR-13） | 本阶段产出 |
| RES-02 | 总纲约束基线 | [context/CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) | 架构红线、口径契约与 F6 DoD | 已核验 |
| RES-03 | F5 账务内核 | [backend/app/futures/accounting.py](../../../backend/app/futures/accounting.py) | F6 直接复用的双向今昨仓、保证金、费率、强平计划与逐日盯市内核 | 已核验 |
| RES-04 | 换月复权模块 | [backend/app/futures/rollover.py](../../../backend/app/futures/rollover.py) | 换月事件检测与后复权连续序列计算 | 已核验 |

### 最终文案

| 文案 ID | 位置/触发状态 | 最终文字 | 变量与格式规则 |
|---|---|---|---|
| COPY-01 | 缺失数据拒跑面板标题 | `回测中止：缺少必要的期货历史数据` | 固定文案 |
| COPY-02 | 缺失数据拒跑副说明 | `为防止复权价差或跳空失真，期货回测不降级使用主连价格撮合。请补齐以下数据后重试：` | 固定文案 |
| COPY-03 | 缺失日K/分钟K行提示 | `{symbol} 缺失 {missing_count} 个交易日（{date_ranges}）` | `date_ranges` 合并连续区间，如 `2026-03-02 ~ 2026-03-10` |
| COPY-04 | 结算价降级顶部告警 | `本次回测有 {close_fallback_days} 个交易日缺失合约结算价，已按当日收盘价降级执行逐日盯市。` | `close_fallback_days > 0` 时显示 |
| COPY-05 | 强平自动减仓顶部告警 | `回测期间触发 {forced_liquidation_count} 次风险度强平（自动减仓继续），请核查杠杆与保证金设置。` | `auto_reduce` 且 `forced_liquidation_count > 0` |
| COPY-06 | 爆仓终止顶部告警 | `账户于 {liquidation_date} 触发强平线并已全平终止回测（最高风险度 {max_risk_ratio}%）。` | `stop_on_liquidation` 且 `liquidated=true` |
| COPY-07 | `close_t` 成交时点提示 | `当日收盘价成交假设信号生成与收盘成交同步，实盘可能存在滑点偏差；建议使用「次日开盘价」。` | 选择 `close_t` 时展示精简提示 |
| COPY-08 | 缺失数据恢复按钮 | `前往离线导入` / `检查数据源设置` | 分别跳转设置页导入中心与数据源页 |
| COPY-09 | `999` 指数拦截提示 | `{symbol} 为品种加权指数，不可直接交易；请改用 888 主连或具体交割合约。` | `invalid_symbols` 触发时展示 |

### 业务枚举与预置数据

| 枚举/字段 | 值 | 显示名/含义 | 默认、排序、停用或空值规则 |
|---|---|---|---|
| `position_sizing_mode` | `margin_pct` / `fixed_lots` / `notional_pct` | 保证金占比 / 固定手数 / 名义价值占比 | 默认 `margin_pct`（单标的默认 `20%`）；`fixed_lots` 默认 `1` 手 |
| `entry_fill`（期货日线） | `open_t+1` / `close_t` | 次日开盘价 / 当日收盘价 | 默认 `open_t+1` |
| `roll_timing` | `roll_open` / `roll_close` | 换月日开盘价 / 换月日收盘价 | 默认 `roll_open`（分钟级取 `trading_date` 首根有效分钟开盘） |
| `slippage_ticks` / `fee_multiplier` | 非负整数 / 非负浮点数 | 滑点跳数（按 `price_tick`） / 维表费率倍数 | 默认 `1` tick / `1.0` 倍（对齐 F5 `FuturesAccountConfig`） |
| `force_close_policy` | `auto_reduce` / `stop_on_liquidation` | 强平自动减仓继续（复用 F5 `plan_force_liquidation`） / 爆仓全平终止 | 默认 `auto_reduce` |
| `warning_ratio` / `force_close_ratio` | `(0, +∞)` 且 `force_close_ratio >= warning_ratio` | 预警与减仓目标风险度 / 强平触发风险度 | 默认 `0.80` / `1.00`（对齐 F5 `FuturesAccountConfig`） |
| `lock_margin_mode` | `max_side` / `both_sides` | 单边大边（文华/CTP 默认） / 双边全额 | 默认 `max_side` |
| `futures_exit_reason` | `signal` / `reverse` / `stop_loss` / `take_profit` / `max_hold_days` / `rollover` / `forced_liquidation` / `contract_expiry` / `end_of_backtest` | 信号平仓 / 反手平仓 / 止损平仓 / 止盈平仓 / 到期持仓上限 / 换月移仓 / 风险度强平 / 合约到期强平 / 回测结束平仓 | 每笔平仓明细必填 |
| `mark_basis` | `settlement` / `close_fallback` | 结算价盯市 / 收盘价降级盯市 | 缺失 `settlement_price` 时记 `close_fallback` |

## 9. 验收标准（Acceptance Criteria）

### AC-01：信号与撮合分离及防未来函数

**关联**：FR-01, FR-03, FR-05, BR-03

- **Given**：存在 `RB888.SHFE` 主连复权日K、`futures_rollover` 换月表及底层真实交割合约（`RB2605.SHFE`、`RB2610.SHFE`）raw 日K，且两者在换月前存在明显价差。
- **When**：使用默认 `entry_fill="open_t+1"` 运行一条期货多空策略回测。
- **Then**：信号严格基于复权连续序列在 `T` 日收盘后产生；成交严格发生在 `T+1` 日开盘价，且成交价为真实交割合约的 **raw 原始价**（加上方向性 tick 滑点），而非复权价；修改 `T+2` 日及之后数据不影响 `T+1` 日之前的任何信号与成交。
- **验证方式**：单元测试固定样本精确数值断言 + 未来数据扰动不变性测试。

### AC-02：换月移仓双边成本、精确盈亏与同日信号合并

**关联**：FR-04, FR-12, BR-05

- **Given**：账户在换月日前一日持有 `RB2605.SHFE` 多头 2 手，换月日由 `RB2605.SHFE` 切换至 `RB2610.SHFE`，两合约当日 raw 开盘价与手续费/滑点已知。
- **When**：分别测试三种换月日场景：(a) 无平仓/反手信号（分别验证 `roll_open` 与 `roll_close`）；(b) 换月日同日出现平多信号；(c) 换月日同日出现反手开空信号。
- **Then**：
  - (a) 显式生成 `RB2605.SHFE` 平多（`exit_reason="rollover"`）与 `RB2610.SHFE` 开多，双边费用与滑点计入 `rollover_cost`，`rollover_count == 1`，权益满足账务守恒；
  - (b) 仅平掉 `RB2605.SHFE`（`exit_reason="signal"`），不在 `RB2610.SHFE` 开仓；
  - (c) 平掉 `RB2605.SHFE`（`exit_reason="reverse"`）并直接在 `RB2610.SHFE` 开立空仓，不产生多余的移仓开多再平今磨损。
- **验证方式**：单元测试固定样本精确数值断言。

### AC-03：具体交割合约不换月与到期强平

**关联**：FR-02, FR-12

- **Given**：用户指定具体交割合约 `RB2605.SHFE`（`expire_date` 落在回测区间内），且到期日仍持有空头仓位。
- **When**：运行单合约回测。
- **Then**：不查询换月移仓，在到期日（或配置的提前平仓日）按合约 raw 价强制平仓，记录 `exit_reason="contract_expiry"`，且到期日之后不再对该合约开新仓。
- **验证方式**：单元测试断言成交记录与持仓归零。

### AC-04：涨跌停板不可成交、T+0 平今费率与多空标的价格止损止盈

**关联**：FR-05, BR-04, BR-05

- **Given**：合约某交易日一字涨停（`open == high == low == close >= limit_up_price`，基于 `pre_settlement`）；另一交易日策略当日开仓并当日平仓（T+0，平今费率高于平昨费率）；空头持仓配置 `stop_loss=0.02`、`take_profit=0.03`（标的价格变动百分比）。
- **When**：执行回测撮合。
- **Then**：一字涨停日开多/平空订单被拒绝且 `limit_reject_count` 加 1；当日开平订单按 F5 `accounting.py` 计收平今手续费，`close_today_fee` 与 `close_today_fee_ratio` 精确等于理论值；空头持仓在标的价格上涨 ≥ 2% 时触发止损（`exit_reason="stop_loss"`）、下跌 ≥ 3% 时触发止盈（`exit_reason="take_profit"`），滑点严格按 `slippage_ticks` 与 `price_tick` 对齐。
- **验证方式**：单元测试数值断言。

### AC-05：仓位分配三种范式精确计算

**关联**：FR-06

- **Given**：固定初始资金、合约乘数与保证金率，分别配置 `fixed_lots=3`、`margin_pct=0.20`、`notional_pct=0.50`。
- **When**：触发开仓信号。
- **Then**：三种模式开仓手数分别精确等于 `3`、`floor(equity * 0.20 / unit_margin)`、`floor(equity * 0.50 / (price * multiplier))`；当可用资金不足 1 手保证金时拒单并累加 `margin_reject_count`。
- **验证方式**：单元测试参数化数值断言。

### AC-06：强平策略双模式与次日开盘防未来函数执行

**关联**：FR-07, FR-08, FR-12, BR-05

- **Given**：构造剧烈不利行情使账户在 `T` 日盘后 `settle_day` 结算后风险度超过 `force_close_ratio=1.0`（且 `T` 非最后交易日）。
- **When**：分别以 `force_close_policy="auto_reduce"`（默认）和 `"stop_on_liquidation"` 运行日线回测。
- **Then**：
  - `T` 日盘后结算后不在 `T` 日回写订单（不触发 F5 `STALE_TRADE_DATE`）；
  - `auto_reduce` 在 **`T+1` 日开盘价**调用 F5 `plan_force_liquidation(target_ratio=warning_ratio)` 减仓至安全风险度，记录 `exit_reason="forced_liquidation"`、`forced_liquidation_count >= 1`，后续交易日继续正常回测；
  - `stop_on_liquidation` 在 **`T+1` 日开盘价**全平所有持仓并立即终止回测，`liquidated == True` 且记录准确 `liquidation_date`，之后不再产生任何交易。
- **验证方式**：单元测试双模式对比断言（含 `T+1` 封板顺延边界）。

### AC-07：结算价逐日盯市与缺失降级标注

**关联**：FR-08, FR-12, BR-06

- **Given**：回测区间内部分交易日含 `settlement_price`，其中 2 个交易日 `settlement_price` 为空（但有 `close`）。
- **When**：运行回测。
- **Then**：有结算价的日期严格按 `settlement_price` 盯市划转可用资金；缺失结算价的 2 天按 `close` 降级盯市并打标 `mark_basis="close_fallback"`，报告输出 `close_fallback_days == 2`。
- **验证方式**：单元测试数值与字段断言。

### AC-08：非法标的与缺失数据严格 fail-closed 诊断报告

**关联**：FR-02, FR-09, BR-08

- **Given**：以下 4 种异常场景之一：(a) 标的池传入 `999` 品种指数（如 `RB999.SHFE`）；(b) `888` 主连缺失 `futures_rollover`；(c) 某底层交割合约在活跃期缺失 3 天 raw 日K；(d) 分钟级回测某交易日缺失分钟分区。
- **When**：调用回测、优化或 WFO API。
- **Then**：接口拒绝执行（HTTP 400 / 任务明确失败），严禁静默降级撮合；响应 `missing_data` 准确列出不可交易标的、缺失类型、合约代码、缺失天数与合并后的缺失日期区间。
- **验证方式**：后端服务与 API 负例测试。

### AC-09：期货分钟级回测（夜盘 + 日盘全覆盖、夜盘换月与 T+0）

**关联**：FR-10, BR-07

- **Given**：本地 `kline_futures_minute` 完整覆盖回测窗口所有 `trading_date`，包含前一日 21:00–23:00 及次日 00:00–02:30 凌晨夜盘与 09:00–15:00 日盘北京墙钟分钟K。
- **When**：分别运行期货分钟策略（`minute_filter`）及开启 `minute_fill=true` 的日线期货策略回测。
- **Then**：`00:00–02:30` 时间戳保持北京墙钟不被误加 8 小时；日线条件窗口仅含 `T-1`；换月日 `roll_open` 在 `trading_date` 首根有效分钟开盘（有夜盘即 21:00）移仓；盘中触发成交或强平按分钟 raw 价撮合，夜盘开仓、同交易日日盘平仓按今仓计平今费率；盘后执行逐日盯市。
- **验证方式**：后端分钟回测集成测试（含夜盘跨零点与换月样本）。

### AC-10：期货参数优化与滚动样本外检验（WFO）及模式边界

**关联**：FR-11, BR-09

- **Given**：一条带可调参数的期货多空策略与完整历史数据。
- **When**：分别通过 API / 服务运行期货稳健参数优化与 WFO（`mode="position"`），以及传入 `mode="full"` 的负例请求。
- **Then**：`mode="position"` 下每组参数与每个样本外折均通过 `futures_simulator` 计算，缓存键包含期货维度不与 A 股或不同复权/风控参数串缓存，返回结果含期货风控指标与稳健性诊断；`mode="full"` 被显式拒跑（HTTP 400）并说明期货仅支持保证金持仓回测模式。
- **验证方式**：后端优化器与 WFO 集成测试（含负例）。

### AC-11：前端回测页（策略 + 验证）适配与状态闭环

**关联**：FR-13, UI-01, UI-02, NFR-04

- **Given**：后端期货回测、优化、WFO 接口就绪。
- **When**：用户在「回测 → 策略」与「回测 → 验证」页分别选择期货策略运行成功、触发缺失数据拒跑、触发结算价降级/强平告警，以及切回 A 股策略。
- **Then**：期货参数区、期货扩展指标栏、风险度副轴、多空/换月交易明细及缺失数据诊断面板均准确渲染；切回 A 股策略后界面与查询缓存完全还原无残留；`pnpm build` 零错误。
- **验证方式**：`pnpm build` + 前端单测 + 浏览器暗/亮色与窄屏实测。

### AC-12：A 股与 ETF 全链路零回归

**关联**：FR-14, BR-01, NFR-03

- **Given**：仓库现有 A 股 / ETF 策略回测、信号回测、因子回测、优化器、WFO 测试套件。
- **When**：完成全部 F6 改造后运行既有测试套件与代码检查。
- **Then**：所有既有 A 股 / ETF 测试 100% 通过，`ruff check` 零新增告警，`git diff --check` 无异常。
- **验证方式**：`uv run pytest` + `uv run ruff check` + `git diff --check`。

## 待确认事项

无（F6 核心业务口径及复评发现的 6 项边界问题——强平次日开盘执行、多空标的价格止损止盈与 `mode="position"` 边界、F5 滑点/费率/方法名对齐、换月与同日信号合并决策、分钟级夜盘换月时点与数据契约、`999` 指数拦截与候选方案还原——均已确认并写入本规格）。

## 变更记录

| 日期 | 变更及依据 | 影响的编号/范围 |
|---|---|---|
| 2026-12-06 | 依据代码交叉复评意见修订 6 项关键口径：盘后强平改为次交易日开盘执行（防未来函数及 F5 状态机冲突）；补充多空标的价格止损止盈口径与期货仅支持 `mode="position"`；对齐 F5 `slippage_ticks`/`fee_multiplier`/`warning_ratio`/`force_close_ratio`/`plan_force_liquidation`；定义换月与同日平仓/反手信号合并优先级；明确分钟级夜盘换月时点与两类分钟模式契约；补充 `999` 指数拦截与候选方案参数还原。 | BF-01, FR-02, FR-04, FR-05, FR-07, FR-09, FR-10, FR-11, FR-13, 第 8 节, AC-02/04/06/08/09/10 |
