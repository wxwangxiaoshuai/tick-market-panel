# PRD：期货双向今昨仓与逐日盯市账务内核（F5）

> 状态：draft | 负责人：汪小帅 | Profile：standard | 模板：`mai-specs/_templates/PRD.tmpl.md`
> 有效需求来源：[BRIEF.md](../BRIEF.md)、[CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) 及 2026-12-06 需求对齐确认结论

[返回需求简报](../BRIEF.md)

## 1. 背景与目标（Why）

- **背景/痛点**：
  - `tick-market-panel` 已完成中国期货 L3 原生支持的前四个阶段（F1 核心域模型与合约规格 `specs.py`、F2 三源协同数据接入、F3 夜盘实时行情与看盘视图、F4 多空策略引擎与盘中监控）。
  - 接下来进入期货多空保证金回测引擎（F6）与期货模拟盘（F7）开发前，缺少一套独立、无副作用、符合中国期货市场实盘与文华财经通用口径的账务计算内核。若 F6 与 F7 各自实现保证金、平今/平昨手续费与逐日盯市逻辑，必然导致回测与模拟盘账务口径漂移、双口径盈亏对不上、或与现有 A 股股票账务耦合。
- **目标**：
  - 构建纯计算模块 `backend/app/futures/accounting.py`（无磁盘 I/O、无网络请求、无隐式系统时钟），作为 F6 回测与 F7 模拟盘的**唯一账务真源**。
  - 完整支持中国期货双向持仓与今昨仓拆分、净持仓优先平昨与显式锁仓/平今/平昨、文华财经与 CTP 业内通用保证金与双口径盈亏（当日盯市盈亏 / 累计逐笔浮盈）、差异费率与 tick 滑点、盘后无负债逐日盯市结算，以及风险度评估与确定性强平计划生成。
- **成功指标**：
  - F5 内核在固定样本下所有金融数值断言（含双口径权益守恒恒等式、平今/平昨费率拆分、逐日盯市资金划转、结算价降级、强平边界与重放一致性）100% 精确通过。
  - F6 与 F7 接入后无需重复实现任何保证金、盈亏或盯市结算公式。

## 2. 用户与场景（Who / When）

| 用户故事 ID | 目标用户 | 触发场景 | 用户故事：作为…我希望…以便… | 关联需求 |
|---|---|---|---|---|
| US-01 | 期货回测引擎（F6） | 逐 bar / 换月日执行多空信号撮合 | 作为期货回测引擎，我希望输入策略净持仓意图或四向多空信号，由账务内核自动拆解为先平后开、优先平昨的成交腿并计算保证金/滑点/差异手续费，以便精确还原期货杠杆交易成本。 | FR-01, FR-02, FR-03, FR-04 |
| US-02 | 期货模拟盘（F7） | 用户手动下单或锁仓操作 | 作为期货模拟盘交易者，我希望既能一键反手，也能显式执行开多/开空/平今/平昨和双向锁仓，并实时看到文华财经口径的静态权益、动态权益、可用资金、风险度、盯市盈亏与逐笔浮盈，以便做出风控决策。 | FR-01, FR-02, FR-05, FR-06 |
| US-03 | 回测与模拟盘日终流程（F6 / F7） | 每日收盘后执行日终结算 | 作为日终结算流程，我希望传入当日各持仓合约的结算价（缺失时显式降级为收盘价），执行逐日盯市无负债结算并结转今仓为昨仓，以便浮盈增加次日可用资金、浮亏及时扣减并保留历史开仓均价。 | FR-07 |
| US-04 | 期货风控与强平模块（F6 / F7） | 盘中行情波动或盘后盯市后风险度上升 | 作为风控调用方，我希望查询账户风险度、预警/强平/穿仓判定与资金缺口，并在触发强平时获得确定性的建议强平清单，以便按统一规则处理保证金不足。 | FR-06 |
| US-05 | 模拟盘台账恢复（F7） | 账户启动或校验时从 `fills.jsonl` 重放 | 作为模拟盘持久化层，我希望通过序列化快照或按序重放成交与日终结算事件，100% 确定性地恢复账户状态，以便保持 `fills.jsonl` 唯一事实源契约。 | FR-08 |

## 3. 总体业务流程

### BF-01：下单意图翻译、风控校验与成交记账流程

**参与者与起止**：调用方（F6 回测 / F7 模拟盘）发起交易意图或显式指令 → 账务内核校验规格与资金并记账 → 返回结构化成交通知或拒单结果。

```mermaid
flowchart TD
    A["调用方提交指令<br/>(净持仓意图 / 显式开平指令)"] --> B{"校验合约规格<br/>multiplier & margin_ratio > 0<br/>且滑点有 price_tick?"}
    B -->|否| R1["Fail-Closed 拒单<br/>(INVALID_SPEC)"]
    B -->|是| C{"是否为净持仓反手?"}
    C -->|是| D["拆分为两笔独立腿:<br/>1. 平对向仓腿(优先平昨)<br/>2. 开新仓腿"]
    C -->|否| E["生成单腿指令<br/>(开仓 / 优先平昨 / 显式平今或平昨)"]
    D --> F["执行平仓腿:<br/>计算滑点成交价、今/昨拆分与差异费率<br/>更新持仓、释放保证金、计入当日盯市已实现盈亏"]
    F --> G["对新开仓腿校验可用资金<br/>(含新开保证金与开仓手续费)"]
    G -->|充足| H["执行新开仓腿:<br/>增加 today_qty、重算加权均价<br/>扣减手续费并更新账户快照"]
    G -->|不足| R2["平仓腿保持生效<br/>新开仓腿拒单(INSUFFICIENT_MARGIN)"]
    E --> I{"平仓腿还是开仓腿?"}
    I -->|平仓腿| J{"可平手数充足?"}
    J -->|否| R3["拒单(INSUFFICIENT_POSITION)"]
    J -->|是| K["执行平仓并释放保证金"]
    I -->|开仓腿| G
```

**流程说明**：
- 核心合约规格缺失一律 Fail-Closed 拒单（BR-07）。
- 净持仓反手采用**拆腿独立校验**（BR-03）：先平旧仓释放保证金，再以更新后的可用资金校验新开仓腿；若仍不足，平仓生效、新开仓拒单，不回滚平仓腿。

### BF-02：盘后逐日盯市无负债结算与跨日结转流程

**参与者与起止**：调用方在交易日结束时传入当日各持仓合约的结算价与收盘价 → 账务内核完成逐日盯市划转与今昨仓结转 → 输出日终结算报告。

```mermaid
flowchart LR
    A["传入 trade_date 与各持仓合约<br/>settlement_price / close"] --> B{"settlement_price 有效(>0)?"}
    B -->|是| C["采用 settlement_price<br/>mark_basis = settlement"]
    B -->|否| D{"close 有效(>0)?"}
    D -->|是| E["降级采用 close<br/>mark_basis = close_fallback"]
    D -->|否| F["Fail-Closed 抛错/拒绝结算<br/>保持结算前状态不变"]
    C --> G["按有效结算价计算全部持仓<br/>当日盯市浮盈并汇总当日已实现盈亏与手续费"]
    E --> G
    G --> H["无负债划转至静态权益:<br/>settled_balance += 当日盯市总盈亏 - 当日总手续费"]
    H --> I["结转持仓:<br/>yd_qty += today_qty, today_qty = 0<br/>prev_settlement = 有效结算价<br/>保留 open_avg_price 不变"]
    I --> J["按有效结算价重算保证金与风险度<br/>清空当日累计项，输出 DailySettlementResult"]
```

**流程说明**：
- 任意持仓合约若结算价与收盘价均缺失或无效，整日结算 Fail-Closed 中止且不破坏当前内存状态（BR-08）。
- 结算后当日盯市盈亏归零、划转至静态权益；历史 `open_avg_price` 永久保留，次日仍可准确输出累计逐笔浮盈（BR-05、BR-06）。

## 4. 功能需求（What）

### 4.1 新增需求

| 需求编号 | 触发条件 | 输入 | 预期行为 | 输出/结果 | 关联需求编号 |
|---|---|---|---|---|---|
| FR-01 | 初始化期货账务状态或更新账户配置 | `initial_capital`、账户风控与口径配置（`lock_margin_mode`、`warning_ratio`、`force_close_ratio`、`fee_multiplier`、`default_per_lot_fee`、`default_by_amount_fee`） | 初始化纯内存期货账户状态：静态权益 `settled_balance = initial_capital`，空持仓字典 `positions[(symbol, side)]`，交易日状态 `current_trade_date = None` / `last_settled_date = None`，当日累计盈亏与手续费清零；校验初始资金 `> 0`、阈值合法性及默认费率 `>= 0`。 | 合法的初始账户状态对象；参数非法时抛出明确 `ValueError`。 | US-01, US-02 |
| FR-02 | 提交显式下单或净持仓策略意图 | 合约代码、方向/动作（显式 8 类动作或净持仓目标 `target_net_qty`）、手数（正整数）、基准价、合约规格 `FuturesInstrument`、滑点跳数 `slippage_ticks`、交易日 `trade_date`、全持仓实时盯市价表 `mark_prices`（及可选 `allow_stale_mark`） | 校验交易日连续性（BR-06）、规格（BR-07）与手数；净持仓模式下将反手或锁仓收敛拆解为平对向仓（优先平昨）+ 目标方向加/减仓腿（BR-03）；显式模式下支持双向锁仓以及指定 `close_today` / `close_yesterday`；按 BR-02 扣减今昨仓并更新 `today_qty`、`yd_qty`、`open_avg_price`、`today_open_avg`。 | 结构化执行结果（包含成交明细列表 `fills`、拒单原因码与明细、每笔成交的平今/平昨手数拆分、手续费明细、降级标记与更新后账户快照）。 | US-01, US-02 |
| FR-03 | 执行任意开平仓腿时计算成交价与手续费 | 基准价、动作方向（买/卖）、`slippage_ticks`、平今/平昨/开仓手数、`FuturesInstrument`、账户 `fee_multiplier`、`default_per_lot_fee` 与 `default_by_amount_fee` | 按方向施加 tick 滑点并按 `price_tick` 对齐成交价（BR-04）；根据 `fee_type`（`per_lot` 或 `by_amount`）分别计算开仓、平昨、平今手续费，遵循量纲隔离的费率降级链（`close_today_fee` → `close_fee` → 对应量纲默认费率 `default_per_lot_fee` / `default_by_amount_fee`）并记录 `fee_fallback` 标记。 | 精确的 `fill_price`、`commission`、费率细分（`open_fee_cost`、`close_yd_fee_cost`、`close_today_fee_cost`）及 `fee_fallback` 标志。 | US-01, US-02 |
| FR-04 | 实时或开仓前计算持仓占用保证金与账户可用资金 | 当前持仓集合、各合约 `FuturesInstrument`、全持仓实时市价表 `mark_prices`（及可选 `allow_stale_mark`）、账户 `lock_margin_mode` | 按文华财经与 CTP 业内通用口径计算单边保证金 `qty * price * multiplier * margin_ratio`；按 `lock_margin_mode` 聚合账户总占用保证金（默认 `max_side`：同合约多空取较大一边；可选 `both_sides`：双边全额累加）；开仓校验基于模拟成交后全账户可用资金 `post_trade_available_cash >= -1e-9`（BR-01, BR-03）。 | 账户总 `used_margin`、各合约保证金明细、`dynamic_equity`、`available_cash` 及可选 `stale_mark_symbols`。 | US-01, US-02 |
| FR-05 | 盘中任意时刻估值或查询账户与持仓视图 | 当前账户状态、各持仓合约 `FuturesInstrument`、全持仓实时市价表 `mark_prices`（及可选 `allow_stale_mark`） | 校验持仓合约市价覆盖（缺价按 BR-01 处理）；同步计算并输出两套盈亏口径（BR-05）：（1）**当日盯市盈亏**（昨仓按 `prev_settlement`、今仓按 `today_open_avg` + 当日平仓盯市已实现盈亏）；（2）**累计逐笔盈亏**（持仓逐笔浮盈 + 累计平仓逐笔已实现盈亏）。同时输出文华财经标准资金栏字段（静态权益、动态权益、可用资金、占用保证金、风险度）。 | 不可变的账户估值快照 `AccountSnapshot` 与每条 `(symbol, side)` 持仓估值明细 `PositionSnapshot`。 | US-02 |
| FR-06 | 盘中或盘后评估账户风险并生成可选强平计划 | 当前账户状态、合约规格映射、`mark_prices`、可选目标恢复风险度 `target_ratio`（默认等于 `force_close_ratio`）、可选 `slippage_ticks`（默认 `0`） | `assess_risk()` 计算 `risk_ratio`、是否触达预警线（`is_warning`）、是否触发强平（`is_force_close`）、是否穿仓（`is_bankrupt`）与资金缺口 `margin_deficit`；`plan_force_liquidation()` 在触发强平时按 BR-09 确定性规则（按合约可释放保证金从大到小，兼容 `max_side` 锁仓大边优先与等手成对平仓，单边内优先平昨再平今，计入平仓手续费与可选 `slippage_ticks`）模拟平仓直至预测风险度回落至目标线以下，**不直接修改账户持仓**。 | `RiskAssessment` 判定对象，以及可选的确定性强平建议指令列表 `list[ForceCloseInstruction]`。 | US-04 |
| FR-07 | 交易日收盘后执行盘后逐日盯市无负债结算 | `trade_date`、各持仓合约 `FuturesInstrument`、盘后价表（每合约含 `settlement_price` 与 `close`；空仓时可为空字典） | 校验 `trade_date > last_settled_date`（BR-06）与盘后价有效性（BR-08）：优先取 `settlement_price`，缺失时显式降级取 `close` 并标记 `mark_basis="close_fallback"`；无论是否空仓，均将当日总盯市盈亏扣减当日手续费后划转至 `settled_balance`；结转今仓到昨仓（`yd_qty += today_qty; today_qty = 0`），重置 `prev_settlement` 为有效结算价、清空 `today_open_avg`，**保留 `open_avg_price` 不变**；更新 `last_settled_date = trade_date`，重算盘后保证金与风险度并清空当日累加器。 | `DailySettlementResult`（含 `trade_date`、逐合约 `mark_basis` 映射、当日盯市盈亏、累计逐笔浮盈、当日手续费、结转前后静态/动态权益与风险度）。 | US-03 |
| FR-08 | 状态快照序列化/反序列化与事件确定性重放 | 账户状态对象，或初始配置 + 有序事件流（`FillEvent` / `SettlementEvent`） | 支持将账户状态无损转为纯 JSON 兼容 `dict` 并从 `dict` 精确还原；支持从初始账户按序应用历史成交事件与日终结算事件，得到与实时运行完全一致的持仓与资金状态。 | 序列化字典、还原后的账户状态对象及重放一致性保证。 | US-05 |

### 4.2 变更需求

无（本次为 F5 独立新增纯计算模块 `backend/app/futures/accounting.py`，不修改已有 A 股回测或模拟盘实现）。

## 5. 业务规则与约束（Rules）

| 规则 ID | 业务规则、状态流转、权限或数据约束 | 关联需求 |
|---|---|---|
| BR-01 | **保证金占用、锁仓口径与多合约缺价策略（文华财经 & CTP 业内通用）**：单边持仓保证金 `side_margin = total_qty * ref_price * multiplier * margin_ratio`，盘中实时估值 `ref_price` 为最新市价 `mark_price`，盘后结算后 `ref_price` 为当日有效结算价。同合约存在多空双向持仓（锁仓）时，默认采用中国期货交易所通行的**单边大边保证金**（`lock_margin_mode="max_side"`，即 `contract_margin = max(long_margin, short_margin)`）；同时支持账户显式配置为**双边全额收取**（`lock_margin_mode="both_sides"`，即 `contract_margin = long_margin + short_margin`）。平仓减少持仓手数后对应保证金自动重算释放，无路径依赖。<br/>- **多合约 `mark_prices` 覆盖规则**：估值、风控与下单校验要求 `mark_prices` 覆盖全部当前持仓合约（当前下单合约若未在 `mark_prices` 中，默认取本次下单 `raw_price`）；其他持仓合约缺失有效市价时默认 Fail-Closed 抛出异常，仅当调用方显式传 `allow_stale_mark=True` 时回退该合约上次盯市基准价（优先 `prev_settlement`，无昨仓时取 `today_open_avg`）并在快照中记录 `stale_mark_symbols`。 | FR-01, FR-04, FR-05 |
| BR-02 | **双向持仓与今昨仓拆分规则**：持仓以 `(symbol, side)` 为唯一键（`side ∈ {"long", "short"}`），每条持仓维护 `today_qty`（今仓手数）、`yd_qty`（昨仓手数）、`open_avg_price`（历史逐笔加权开仓均价）、`today_open_avg`（当日新开仓加权均价，无今仓时为 `None`）、`prev_settlement`（昨仓盯市基准价，无昨仓时为 `None`）。无论交易所是否为 SHFE/INE，内核对全部 6 大交易所统一维护今昨仓并按实际平仓构成计费。通用平仓（`close_long` / `close_short`）默认**优先平昨**（先扣 `yd_qty`，不足部分再扣 `today_qty`）；显式 `close_today_*` 仅扣 `today_qty`，显式 `close_yesterday_*` 仅扣 `yd_qty`，对应仓位不足时拒单（`INSUFFICIENT_POSITION`）。 | FR-02 |
| BR-03 | **净持仓意图翻译（含反手与锁仓收敛）与开仓拆腿校验**：<br/>- **净持仓目标 `target_net_qty`（正为净多、负为净空、0 为清仓）翻译规则**：无论当前为单边持仓还是已双向锁仓，统一先平清对向全部持仓（优先平昨），再按目标方向差额加仓或减仓（减仓亦优先平昨）；若无对向仓且同方向手数已等于目标值则无操作（no-op）。<br/>- **拆腿独立校验**：反手或先平后开拆解为独立平仓腿与开仓腿依次执行。平仓腿先执行并释放保证金、计入当日平仓盯市盈亏与手续费；随后对开仓腿做**成交后可用资金模拟校验**：`post_trade_available_cash >= -1e-9`（其中 `post_trade_available_cash = post_trade_dynamic_equity - post_trade_used_margin`，天然同时计入新增保证金、开仓手续费、滑点瞬时价差及 `lock_margin_mode` 净增保证金）。若校验不通过，**平仓腿保持生效，开仓腿拒单**（`INSUFFICIENT_MARGIN`）。 | FR-02, FR-04 |
| BR-04 | **滑点方向与差异手续费计算**：买入动作（`open_long`、`close_short`、`close_today_short`、`close_yesterday_short`）成交价 `fill_price = raw_price + slippage_ticks * price_tick`；卖出动作（`open_short`、`close_long`、`close_today_long`、`close_yesterday_long`）成交价 `fill_price = raw_price - slippage_ticks * price_tick`；当 `price_tick` 存在且 `> 0` 时对 `fill_price` 按 `price_tick` 精度对齐消除浮点尾数，且要求 `fill_price > 0`（否则拒单 `INVALID_PRICE`）。手续费按 `fee_type` 计算：`per_lot` 为 `qty * rate * fee_multiplier`；`by_amount` 为 `qty * fill_price * multiplier * rate * fee_multiplier`。同一笔平仓若同时消耗昨仓与今仓，分别按 `close_fee` 与 `close_today_fee` 计算后相加。 | FR-03 |
| BR-05 | **文华财经双口径盈亏与资金守恒不变量**：令 `dir = +1`（多头）或 `-1`（空头）。<br/>- **当日盯市持仓浮盈**：`mtm_unrealized = yd_qty * (mark_price - prev_settlement) * multiplier * dir + today_qty * (mark_price - today_open_avg) * multiplier * dir`。<br/>- **当日平仓盯市已实现盈亏**：平昨部分 `closed_yd * (fill_price - prev_settlement) * multiplier * dir` + 平今部分 `closed_today * (fill_price - today_open_avg) * multiplier * dir`。<br/>- **平仓逐笔已实现盈亏**：`realized_open_pnl = closed_qty * (fill_price - open_avg_price) * multiplier * dir`（按平仓前移动加权 `open_avg_price` 计算，并累加至 `cumulative_realized_open_pnl`）。<br/>- **累计逐笔浮盈（持仓盈亏）**：`open_unrealized = (yd_qty + today_qty) * (mark_price - open_avg_price) * multiplier * dir`；开仓时按总手数加权更新 `open_avg_price`，平仓不改变剩余持仓的 `open_avg_price`，清仓后删除该 `(symbol, side)` 记录。<br/>- **权益守恒恒等式（强不变量）**：任意时刻 `dynamic_equity == settled_balance + realized_mtm_pnl_today + total_mtm_unrealized_today - fees_today`；且无出入金时，`dynamic_equity - initial_capital == cumulative_realized_open_pnl + total_open_unrealized - cumulative_fees`（误差 `<= 1e-6`）。 | FR-05, FR-07 |
| BR-06 | **盘后逐日盯市无负债结算与交易日状态机约束**：<br/>- **交易日守卫**：账户维护 `last_settled_date: date | None` 与 `current_trade_date: date | None`。调用 `settle_day(trade_date, ...)` 要求 `last_settled_date is None or trade_date > last_settled_date`（否则 Fail-Closed 抛出 `ValueError`，防止重复结算或日期倒退）；下单要求 `last_settled_date is None or trade_date > last_settled_date`（否则拒单 `STALE_TRADE_DATE`）；若账户存在未结转今仓（任意持仓 `today_qty > 0`）或当日未结转已实现盈亏/手续费且下单 `trade_date > current_trade_date`，必须拒单 `UNSETTLED_PRIOR_DAY` 提示先执行上一交易日 `settle_day`，避免昨日今仓被误算为当日今仓。<br/>- **无负债结算与空仓结转**：无论收盘时是否持仓，均将 `realized_mtm_pnl_today + total_mtm_unrealized_today - fees_today` 划转计入 `settled_balance`；对所有持仓结转 `yd_qty = yd_qty + today_qty`、`today_qty = 0`、`prev_settlement = settle_px`、`today_open_avg = None`、**保留 `open_avg_price` 不变**；重置 `realized_mtm_pnl_today = 0.0`、`fees_today = 0.0`，更新 `last_settled_date = trade_date` 并按 `settle_px` 重算盘后保证金与风险度。浮盈划转后直接增加次日静态权益与可用资金，浮亏直接扣减。 | FR-02, FR-07 |
| BR-07 | **合约规格缺失 Fail-Closed 与量纲隔离费率降级**：`FuturesInstrument` 传入时，`multiplier` 为 `None` 或 `<= 0`、或 `margin_ratio` 为 `None` 或 `<= 0` 或 `> 1.0`（全额保证金上限 `1.0`）时一律拒单/报错（`INVALID_SPEC`），严禁填默认值或按品种硬编码。`slippage_ticks > 0` 且 `price_tick` 为 `None` 或 `<= 0` 时拒单（`INVALID_SPEC`）；`slippage_ticks == 0` 时允许 `price_tick` 为 `None`。费率降级链：`close_today_fee` 为 `None` 时回退 `close_fee`；`open_fee` 或 `close_fee` 仍为 `None` 时按 `fee_type` 严格匹配对应量纲的账户默认费率（`per_lot` 取 `default_per_lot_fee`，`by_amount` 取 `default_by_amount_fee`，均缺省 `0.0`），并在成交记录上打标 `fee_fallback = True`。 | FR-01, FR-02, FR-03 |
| BR-08 | **结算价缺失降级与防污染规则**：盘后逐日盯市时，单合约若 `settlement_price` 有效（非 `None` 且 `> 0`）记 `mark_basis = "settlement"`；若缺失或 `<= 0` 但 `close` 有效，则显式降级使用 `close` 并记 `mark_basis = "close_fallback"`；若 `settlement_price` 与 `close` 均缺失或 `<= 0`，整次 `settle_day` 抛出明确异常（Fail-Closed），**不得部分结算或修改已提交的账户状态**。 | FR-07 |
| BR-09 | **风险度、预警、强平与确定性强平计划规则**：`risk_ratio` 定义为：若无持仓（`used_margin == 0`）且 `dynamic_equity >= 0`，`risk_ratio = 0.0`；若 `dynamic_equity <= 0`（穿仓或归零）且 `used_margin > 0`（或 `dynamic_equity < 0`），`risk_ratio = inf` 且 `is_bankrupt = (dynamic_equity < 0)`、`is_force_close = True`；否则 `risk_ratio = used_margin / dynamic_equity`。当 `risk_ratio >= warning_ratio`（默认 `0.80`）时 `is_warning = True`；当 `risk_ratio >= force_close_ratio`（默认 `1.00`）时 `is_force_close = True`。资金缺口 `margin_deficit = max(0.0, used_margin / force_close_ratio - dynamic_equity)`。<br/>- **`plan_force_liquidation()` 确定性算法**：仅在 `is_force_close == True` 时产出计划；支持可选 `slippage_ticks`（默认 `0`），模拟平仓同时计入预计平仓手续费与滑点。按**合约当前占用保证金从大到小**排序（相同时按 `symbol` 升序）：（1）单边持仓或 `both_sides` 模式下，按单边占用保证金从大到小（同值按 `(symbol, side)` 升序）逐手模拟平仓（优先平昨再平今）；（2）`max_side` 锁仓模式下，若同合约多空手数不等，**必须先平大边**直至与小边手数持平（确保每手立即释放保证金）；若多空手数已相等，**成对生成平仓指令**（同合约同时平多 1 手 + 平空 1 手，均优先平昨）以实际释放保证金，严禁平单边小边导致保证金零释放反扣手续费。直至模拟风险度 `< target_ratio`（默认 `force_close_ratio`）或全部平完，输出待执行指令清单而不改动原账户状态。 | FR-06 |
| BR-10 | **A 股零回归与架构隔离约束**：本模块仅位于 `backend/app/futures/accounting.py`，依赖仅限标准库与 `backend/app/futures/specs.py` / `symbols.py`；严禁导入 `repository.py`、文件系统、网络库或修改 `backend/app/backtest/` 与 `backend/app/strategy/paper.py`。 | 全部 |

| 非功能 ID | 性能、可靠性、安全或可访问性要求 | 适用条件与验证口径 |
|---|---|---|
| NFR-01 | **纯函数/纯内存与零外部依赖**：模块内不得包含任何磁盘读写、网络 I/O、环境变量依赖或 `datetime.now()` 调用；所有交易日、价格、规格均显式入参。 | 静态代码审查 + 无网络/无数据目录的离线 `pytest` 运行通过。 |
| NFR-02 | **确定性与浮点稳定性**：相同输入序列（含事件重放与多合约强平计划）多次执行结果 100% 一致；避免浮点尾数误差（如 `0.30000000000000004`）导致的误拒单或资金漂移。 | 固定样本数值断言测试误差 `<= 1e-6`，重放测试逐字段完全一致。 |
| NFR-03 | **高频回测性能**：单次 `apply_order` / `snapshot` / `settle_day` 为纯 Python 轻量数值计算（O(持仓合约数)），不引入 DataFrame 构造开销，满足 F6 多年日频/分钟频回测吞吐。 | 单笔撮合/估值平均耗时 `< 0.1ms`（基准单测验证）。 |

## 6. 范围与边界（Scope）

- **包含**：
  - 纯计算模块 `backend/app/futures/accounting.py`（覆盖 FR-01 ~ FR-08、BR-01 ~ BR-10）。
  - 完备的单元测试集（固定样本精确数值断言、边界条件、异常拒单、强平计划与重放一致性）。
- **不包含**：
  - 不接入具体回测循环、涨跌停拒单撮合、主连换月移仓编排与前端回测页（归 `F6: futures-backtest`）。
  - 不接入模拟盘持久化（`fills.jsonl` / `positions.json` / `nav/`）、FastAPI 接口、自动跟单与前端模拟盘页（归 `F7: futures-paper-trading`）。
  - 不实现跨品种套利保证金优惠（如跨期/跨品种组合保证金）与出入金/利息/交割流程（后续按需扩展）。
  - 不修改现有 A 股股票回测与股票模拟盘代码。
- **依赖**：
  - F1 已交付的 `backend/app/futures/specs.py`（`FuturesInstrument`）与 `backend/app/futures/symbols.py`（合约代码规范化校验）。

## 7. 研发资源（按需）

| 资源 ID | 类型 | 实际链接/路径或本文位置 | 用途/关联需求 | 确认与核验状态 |
|---|---|---|---|---|
| RES-01 | 约束总纲 | [CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) | 架构红线与 F5 DoD | 已核验 |
| RES-02 | 合约规格源码 | [specs.py](../../../backend/app/futures/specs.py) | `FuturesInstrument` 字段契约（FR-02/03/04/07） | 已核验 |
| RES-03 | 策略信号契约 | [strategy_contract.py](../../../backend/app/futures/strategy_contract.py) | F4 四向信号与 `target_position` 参考（FR-02） | 已核验 |

### 业务枚举与关键数据结构契约

| 枚举/字段 | 值 | 显示名/含义 | 默认、排序、停用或空值规则 |
|---|---|---|---|
| `PositionSide` | `"long"` / `"short"` | 多头 / 空头 | 必填，持仓主键 `(symbol, side)` 组成部分 |
| `OrderAction` | `"open_long"`, `"open_short"`, `"close_long"`, `"close_short"`, `"close_today_long"`, `"close_yesterday_long"`, `"close_today_short"`, `"close_yesterday_short"` | 显式开平指令（8 类） | 通用 `close_*` 默认优先平昨；`close_today_*` / `close_yesterday_*` 严格校验对应仓位 |
| `LockMarginMode` | `"max_side"` / `"both_sides"` | 同合约单边大边保证金 / 双边全额保证金 | 默认 `"max_side"`（符合中国期货交易所与文华实盘通行规则） |
| `MarkBasis` | `"settlement"` / `"close_fallback"` | 结算价盯市 / 收盘价降级盯市 | 逐合约记录；结算价有效必为 `"settlement"` |
| `RejectReason` | `"INVALID_SPEC"`, `"INVALID_QTY"`, `"INVALID_PRICE"`, `"INSUFFICIENT_MARGIN"`, `"INSUFFICIENT_POSITION"`, `"STALE_TRADE_DATE"`, `"UNSETTLED_PRIOR_DAY"` | 拒单原因码 | 拒单时必填，附带可读中文说明 |

## 8. 验收标准（Acceptance Criteria）

### AC-01：多空双开与显式锁仓保证金双模式验证
**关联**：FR-01, FR-02, FR-04, BR-01
- **Given**：初始资金 `100,000`，合约 `RB2610.SHFE`（`multiplier=10, price_tick=1.0, margin_ratio=0.10, fee_type="per_lot", open_fee=3.0, close_fee=3.0, close_today_fee=6.0`），滑点 `0`。
- **When**：同日依次执行 `open_long` 2 手 @ `3500` 与 `open_short` 3 手 @ `3520`，随后以市价 `3520` 估值。
- **Then**：
  - 账户同时存在 `("RB2610.SHFE", "long")`（`today_qty=2, yd_qty=0, open_avg_price=3500`）与 `("RB2610.SHFE", "short")`（`today_qty=3, yd_qty=0, open_avg_price=3520`）两条独立持仓；
  - `lock_margin_mode="max_side"` 时，占用保证金 `= max(2*3520*10*0.10, 3*3520*10*0.10) = 10,560`；
  - `lock_margin_mode="both_sides"` 时，占用保证金 `= 7,040 + 10,560 = 17,600`；
  - 累计手续费 `= (2 + 3) * 3.0 = 15.0`，多头浮盈 `= (3520 - 3500) * 2 * 10 = +400.0`，空头浮盈 `= 0.0`，动态权益 `= 100,000 + 400 - 15 = 100,385.0`。
- **验证方式**：单元测试固定样本精确数值断言。

### AC-02：T+0 当日开平触发平今费率与 tick 滑点
**关联**：FR-02, FR-03, BR-02, BR-04
- **Given**：同 AC-01 合约规格，配置 `slippage_ticks=2`（即买 `+2`、卖 `-2`）。
- **When**：当日 `open_long` 2 手基准价 `3500`（成交价 `3502`），同日执行 `close_long` 2 手基准价 `3550`（成交价 `3548`）。
- **Then**：
  - 开仓手续费 `= 2 * 3.0 = 6.0`；平仓识别为平今 2 手，平今手续费 `= 2 * 6.0 = 12.0`；
  - 当日已实现盈亏 `= (3548 - 3502) * 2 * 10 = +920.0`；
  - 动态权益 `= 100,000 + 920 - 18 = 100,902.0`，持仓清空且 `used_margin = 0.0`。
- **验证方式**：单元测试精确数值断言。

### AC-03：隔夜平昨触发平昨费率与混合今昨仓优先平昨
**关联**：FR-02, FR-03, FR-07, BR-02
- **Given**：Day1 开多 2 手 @ `3500`，Day1 盘后结算价 `3540` 完成逐日盯市（`yd_qty=2, prev_settlement=3540, open_avg_price=3500`）。
- **When**：Day2 新开多 2 手 @ `3560`（此时 `yd_qty=2, today_qty=2, today_open_avg=3560, open_avg_price=(2*3500+2*3560)/4=3530`），随后同日执行通用 `close_long` 3 手 @ `3580`。
- **Then**：
  - 自动拆分为**平昨 2 手 + 平今 1 手**；
  - 平仓手续费 `= 2 * close_fee + 1 * close_today_fee = 2*3.0 + 1*6.0 = 12.0`；
  - 当日平仓盯市已实现盈亏 `= 2*(3580 - 3540)*10 + 1*(3580 - 3560)*10 = +1,000.0`；
  - 平仓逐笔已实现盈亏 `= 3*(3580 - 3530)*10 = +1,500.0`，剩余 1 手逐笔浮盈（@3580）`= +500.0`，累计手续费 `= 24.0`，双口径动态权益均严格等于 `101,976.0`（净变动 `+1,976.0`）；
  - 剩余持仓 `yd_qty=0, today_qty=1, today_open_avg=3560`，且 `open_avg_price` 保持 `3530.0` 不变。
- **验证方式**：单元测试精确数值断言。

### AC-04：净持仓反手优先平昨与拆腿独立校验
**关联**：FR-02, FR-04, BR-03
- **Given**：账户持有 `RB2610.SHFE` 多头 2 手（昨仓 1 手 + 今仓 1 手），可用资金较低。
- **When**：
  - 场景 A（资金充足）：提交净持仓目标 `target_net_qty = -2`；
  - 场景 B（平仓后资金仍不足开新空 10 手）：提交净持仓目标 `target_net_qty = -10`；
  - 场景 C（已双向锁仓：多 2 手 + 空 1 手）：提交净持仓目标 `target_net_qty = +3`。
- **Then**：
  - 场景 A：生成先平多 2 手（1 昨 + 1 今）与后开空 2 手两笔成交记录，最终仅持空头今仓 2 手；
  - 场景 B：平多 2 手成功执行并释放保证金，新开空 10 手返回拒单 `INSUFFICIENT_MARGIN`，最终账户空仓（平仓腿不回滚）；
  - 场景 C：先平清对向空头 1 手，再补开多头 1 手，最终净持多头 3 手、空头 0 手。
- **验证方式**：单元测试双场景断言。

### AC-05：盘后逐日盯市无负债结算与双口径权益守恒
**关联**：FR-05, FR-07, BR-05, BR-06
- **Given**：初始资金 `100,000`，Day1 开多 2 手 @ `3500`（`multiplier=10, margin_ratio=0.10, open_fee=3.0`）。
- **When**：
  - Day1 盘后以 `settlement_price=3600` 执行 `settle_day`（盈利场景）；
  - Day2 盘后以 `settlement_price=3450` 执行 `settle_day`（浮亏场景）。
- **Then**：
  - Day1 结算后：`settled_balance = 100,000 + (3600-3500)*2*10 - 6 = 101,994.0`（浮盈直接增加可用资金），`yd_qty=2, today_qty=0, prev_settlement=3600, open_avg_price=3500`，`used_margin = 2*3600*10*0.10 = 7,200.0`，`available_cash = 94,794.0`；当日盯市盈亏归零，累计逐笔浮盈仍为 `+2,000.0`；
  - Day2 结算后：当日盯市亏损 `(3450-3600)*2*10 = -3,000.0` 划转扣减，`settled_balance = 98,994.0`，累计逐笔浮盈为 `(3450-3500)*2*10 = -1,000.0`；
  - 任意盘中与盘后节点均满足权益守恒恒等式 `dynamic_equity - initial_capital == cumulative_realized_open_pnl + total_open_unrealized - cumulative_fees`（误差 `<= 1e-6`）。
- **验证方式**：单元测试跨多日精确数值断言。

### AC-06：结算价缺失降级与双重缺失 Fail-Closed
**关联**：FR-07, BR-08
- **Given**：账户持有 `RB2610.SHFE` 多头 1 手。
- **When**：
  - 场景 A：调用 `settle_day`，传入 `settlement_price=None, close=3550`；
  - 场景 B：调用 `settle_day`，传入 `settlement_price=None, close=None`（或 `<=0`）。
- **Then**：
  - 场景 A：按 `3550` 完成结算，结果中 `mark_basis["RB2610.SHFE"] == "close_fallback"`；
  - 场景 B：抛出明确异常，账户 `settled_balance`、`today_qty`、`yd_qty` 与结算前完全一致（无半成品状态污染）。
- **验证方式**：单元测试正常降级与异常回滚断言。

### AC-07：按成交额费率（`by_amount`）与费率乘数验证
**关联**：FR-03, BR-04
- **Given**：股指合约 `IF2606.CFFEX`（`multiplier=300, price_tick=0.2, margin_ratio=0.12, fee_type="by_amount", open_fee=0.000023, close_fee=0.000023, close_today_fee=0.00023`），账户 `fee_multiplier=1.1`。
- **When**：当日开多 1 手 @ `4000`，同日平多 1 手 @ `4010`。
- **Then**：
  - 开仓手续费 `= 1 * 4000 * 300 * 0.000023 * 1.1 = 30.36`；
  - 平今手续费 `= 1 * 4010 * 300 * 0.00023 * 1.1 = 304.359`。
- **验证方式**：单元测试精确数值断言。

### AC-08：保证金不足拒单、风险度预警、强平判定与确定性强平计划
**关联**：FR-04, FR-06, BR-09
- **Given**：初始资金 `50,000`，`warning_ratio=0.80, force_close_ratio=1.00`，同时持有两个合约多头仓位（合约 A 保证金占用更大，合约 B 较小）。
- **When**：
  - 场景 A：尝试开仓使所需新增保证金+手续费超过 `available_cash`；
  - 场景 B：行情下跌使 `risk_ratio = 0.85`（预警未强平）；
  - 场景 C：行情大幅下跌使 `risk_ratio = 1.15`（触发强平），调用 `assess_risk()` 与 `plan_force_liquidation()`；
  - 场景 D：极端暴跌使 `dynamic_equity < 0`（穿仓）。
- **Then**：
  - 场景 A：拒单 `INSUFFICIENT_MARGIN`，账户持仓与资金不变；
  - 场景 B：`is_warning=True, is_force_close=False, is_bankrupt=False`；
  - 场景 C：`is_force_close=True`，`margin_deficit > 0`；`plan_force_liquidation()` 优先针对保证金占用最大的合约 A 生成平仓指令（优先平昨），按该计划执行后风险度 `< 1.00`，且调用 `plan_force_liquidation()` 本身不改变原账户持仓；
  - 场景 D：`risk_ratio == inf, is_force_close=True, is_bankrupt=True`。
- **验证方式**：单元测试覆盖 4 个边界场景。

### AC-09：规格缺失 Fail-Closed 与费率显式降级打标
**关联**：FR-02, FR-03, BR-07
- **Given**：配置账户 `default_per_lot_fee=2.0, default_by_amount_fee=0.0001`；构造 5 组不完整 `FuturesInstrument`：（1）`multiplier=None`；（2）`margin_ratio=None`；（3）`price_tick=None` 且 `slippage_ticks=1`；（4）`fee_type="per_lot", open_fee=None, close_fee=5.0, close_today_fee=None`；（5）`fee_type="by_amount", open_fee=None, close_fee=None`。
- **When**：依次执行开仓/平今操作。
- **Then**：
  - （1）（2）（3）均返回拒单 `INVALID_SPEC` 且不改动账户状态；
  - （4）中开仓按 `default_per_lot_fee=2.0` 计费、平今按 `close_fee=5.0` 回退计费，均标记 `fee_fallback=True`；
  - （5）中开仓按 `default_by_amount_fee=0.0001`（严禁误用 `default_per_lot_fee=2.0`）计费并标记 `fee_fallback=True`。
- **验证方式**：单元测试负例断言。

### AC-10：显式平今/平昨仓位不足拒单
**关联**：FR-02, BR-02
- **Given**：某合约仅有昨仓 2 手、无今仓（`yd_qty=2, today_qty=0`）。
- **When**：提交 `close_today_long` 1 手，或提交 `close_yesterday_long` 3 手。
- **Then**：均返回拒单 `INSUFFICIENT_POSITION`，持仓与资金保持不变。
- **验证方式**：单元测试边界断言。

### AC-11：状态序列化还原与事件流确定性重放
**关联**：FR-08, NFR-02
- **Given**：一段包含开多、加仓、部分平今、日终结算、次日反手、显式锁仓的完整事件序列。
- **When**：（1）实时逐步执行得到状态 `S1` 并序列化/反序列化得到 `S2`；（2）从空白初始账户按事件流重放得到状态 `S3`。
- **Then**：`S1`、`S2`、`S3` 的静态权益、动态权益、各合约今昨仓手数、开仓均价、盯市基准价、累计手续费与风险度完全一致。
- **验证方式**：单元测试全字段一致性断言。

### AC-12：`max_side` 锁仓强平计划（大边优先与等手成对平仓）与多合约缺价策略
**关联**：FR-04, FR-05, FR-06, BR-01, BR-09
- **Given**：账户采用 `lock_margin_mode="max_side"`，触发强平（`risk_ratio >= 1.0`）：
  - 场景 A：同合约多 3 手 / 空 1 手；
  - 场景 B：同合约多 2 手 / 空 2 手（完全锁仓）；
  - 场景 C：同时持有合约 A 与合约 B，调用 `snapshot()` / `apply_order()` 时缺失合约 A 的 `mark_price`。
- **When**：分别调用 `plan_force_liquidation(slippage_ticks=1)` 与缺价估值。
- **Then**：
  - 场景 A：优先生成平多（大边）指令，每一步均实际降低 `used_margin` 与 `risk_ratio`；
  - 场景 B：成对生成平多 + 平空指令以释放保证金，不出现只平单边导致保证金不变反扣手续费；
  - 场景 C：默认 `allow_stale_mark=False` 时 Fail-Closed 抛错；`allow_stale_mark=True` 时回退上次基准价并在结果 `stale_mark_symbols` 中显式列出合约 A。
- **验证方式**：单元测试精确断言。

### AC-13：交易日状态机守卫与当日空仓日终结算边界
**关联**：FR-02, FR-07, BR-06
- **Given**：初始资金 `100,000`。
- **When**：
  - 场景 A（当日全平空仓结算）：Day1 开多 1 手并同日全平（实现盈利 `+500`、手续费 `9`），收盘空仓状态下调用 `settle_day(Day1, {})`；
  - 场景 B（重复结算）：再次调用 `settle_day(Day1, {})`；
  - 场景 C（跨日未结算）：Day2 新开多 1 手后未调用 `settle_day(Day2, ...)`，直接在 Day3 提交平仓单；
  - 场景 D（已结算日补单）：Day1 结算后提交 `trade_date=Day1` 的订单。
- **Then**：
  - 场景 A：`settled_balance` 正确更新为 `100,491.0`，`realized_mtm_pnl_today` 与 `fees_today` 清零，`last_settled_date == Day1`；
  - 场景 B：Fail-Closed 抛出 `ValueError`，资金不重复划转；
  - 场景 C：返回拒单 `UNSETTLED_PRIOR_DAY`，不把昨日今仓误按当日今仓处理；
  - 场景 D：返回拒单 `STALE_TRADE_DATE`。
- **验证方式**：单元测试边界与异常断言。

## 待确认事项

无（核心业务口径与首轮审查修订项已于 2026-12-06 全部对齐确认）。

## 变更记录（维护时）

| 日期 | 变更及依据 | 影响的编号/范围 |
|---|---|---|
| 2026-12-06 | 初版定稿：对齐文华财经与 CTP 业内通用保证金/锁仓/双口径盈亏定义、强平计划职责、反手拆腿规则及规格缺失 Fail-Closed 策略 | 全部章节 |
| 2026-12-06 | 按 PRD 审查意见补齐 8 项口径：`max_side` 锁仓强平大边优先/等手成对平仓、多合约 `mark_prices` 缺价 Fail-Closed 与成交后可用资金校验、交易日状态机与空仓日终结算、量纲隔离默认费率、逐笔已实现盈亏公式、锁仓下净持仓收敛规则、强平计划滑点参数 | FR-01~07, BR-01/03/05/06/07/09, AC-03/04/09/12/13 |
