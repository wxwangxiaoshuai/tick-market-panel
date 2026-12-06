# PRD：期货多空策略引擎与盘中监控告警

> 状态：draft | 负责人：汪小帅 | Profile：standard | 模板：`mai-specs/_templates/PRD.tmpl.md` | 有效需求来源：[BRIEF.md](../BRIEF.md) · [CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md)

[返回需求简报](../BRIEF.md)

---

## 1. 背景与目标（Why）

- **背景/痛点**：中国期货 L3 原生支持前三阶段（F1 [999-futures-foundation](../../999-futures-foundation/BRIEF.md)、F2 [998-futures-data-sources](../../998-futures-data-sources/BRIEF.md)、F3 [997-futures-quotes-and-charts](../../997-futures-quotes-and-charts/BRIEF.md)）已完成期货域模型、存储分区、三源协同、夜盘实时行情、期货 `enriched` 指标流水线与看盘视图，但尚缺少期货策略执行与盘中/夜盘监控告警闭环：
  1. 现有策略引擎（`backend/app/strategy/engine.py`）仅支持股票/ETF 单向多头语义（`entry_signals` / `exit_signals`），无法表达期货双向「开多 / 平多 / 开空 / 平空」或目标仓位（`+1 / -1 / 0`）信号；
  2. 现有基础过滤（`DEFAULT_BASIC_FILTER`）强绑定 A 股字段（股价、总市值、流通市值、换手率、剔除 ST、上市天数、A 股板块），直接用于期货会误杀合约或产生无意义筛选；
  3. 策略筛选页（`Screener.tsx`）切到「期货」后目前仅展示全市场行情列表（`FuturesQuotesPanel`），无法运行期货策略与查看多空信号结果；
  4. 监控规则引擎（`MonitorRuleEngine`）尚未接入期货夜盘/日盘实时快照，也缺少期货多空信号事件、基于昨结算价的涨跌停与持仓量异动监控、合约临近到期与主力换月提醒，且按自然日（`cn_today`）去重会导致夜盘跨零点重复告警。
- **目标**：以 L3 原生方式扩展策略引擎与监控规则引擎，支持向后兼容的期货多空信号契约、期货专属基础过滤与主连换月复权口径，并打通夜盘/日盘期货监控告警（多空策略信号、涨跌停/持仓量异动、临近到期与主力换月），复用现有去重、冷却与飞书/企微/系统通知链路，同时确保 A 股（`stock` / `etf` / `index`）存量策略与监控 100% 零回归。
- **成功指标**：
  - 期货多空策略执行、四向信号归一化、期货基础过滤与主连复权降级单测 100% 通过；
  - 期货夜盘跨零点按 `trading_date` 去重、冷却期与中文告警文案单测 100% 通过；
  - 现有 A 股/ETF/指数策略与监控规则回归测试 100% 通过，前端 `pnpm build` 零错误。

---

## 2. 用户与场景（Who / When）

| 用户故事 ID | 目标用户 | 触发场景 | 用户故事：作为…我希望…以便… | 关联需求 |
|---|---|---|---|---|
| US-01 | 期货交易者 | 盘中或盘后在「策略筛选」页寻找多空交易机会 | 作为期货交易者，我希望在筛选页切到「期货」后直接运行期货策略，在结果表中清晰区分「开多 / 开空 / 平多 / 平空」方向，并随时切回「行情列表」扫盘，以便高效发现双向机会 | FR-01, FR-04 |
| US-02 | 期货策略作者 | 配置或调优期货策略的过滤条件与复权口径 | 作为策略作者，我希望为期货策略设置交易所、合约类型（主力 `888` / 指数 `999` / 具体合约）、成交量（手）、持仓量（手）、距到期天数与主连换月复权方式（默认价差复权），且不被 A 股 ST/市值/板块项干扰，以便聚焦高流动性合约并消除换月跳空失真 | FR-02, FR-03, FR-09 |
| US-03 | 期货交易者 | 夜盘（21:00–02:30）或日盘（09:00–15:15）盯盘期间 | 作为期货交易者，我希望针对期货策略配置实时监控，在触发开多/平多/开空/平空信号时通过系统弹窗、飞书或企微收到可读的中文提醒，且跨零点夜盘不会因过 0 点重复轰炸，以便及时响应盘面变化 | FR-05, FR-08, FR-10 |
| US-04 | 期货交易者 | 关注特定合约或自选池的极端行情与资金动向 | 作为期货交易者，我希望配置期货涨跌停（按昨结算价）和持仓量大幅增减仓监控，及时获知封板/触板或资金异动，以便控制风险或捕捉趋势启动 | FR-06, FR-08, FR-10 |
| US-05 | 期货交易者 | 持仓或关注的具体交割合约临近到期、或主力合约换月 | 作为期货交易者，我希望通过监控规则设置临近到期提醒（默认提前 10 自然日）和主力换月提醒，覆盖指定合约、期货自选或全部主力合约，以便提前完成移仓换月、避免进入限仓/交割月风险 | FR-07, FR-08, FR-10 |
| US-06 | 股票与期货双栖用户 | 同时使用 A 股策略、ETF 策略与期货策略/监控 | 作为双栖用户，我希望原有 A 股/ETF 策略配置、筛选结果、监控规则和通知格式完全不受本次变更影响 | FR-11 |

---

## 3. 总体业务流程

### BF-01：期货多空策略执行与筛选流程

**参与者与起止**：前端用户在「策略筛选」页触发（或监控引擎后台周期触发）；从选择期货策略并加载期货日线 `enriched` 数据开始，至输出带多空方向与评分的策略结果结束。

```mermaid
flowchart LR
    A["触发期货策略执行"] --> B["加载期货 enriched 与合约维表"]
    B --> C{"是否包含 888 主连合约"}
    C -->|否| E["执行期货基础过滤"]
    C -->|是| D{"读取策略复权口径 默认 back_diff"}
    D -->|raw| E
    D -->|back_diff 或 back_ratio| D1{"futures_rollover 换月表可用"}
    D1 -->|可用| D2["对主连序列计算换月复权价"]
    D1 -->|缺失| D3["降级为不复权 raw 并记录降级标记"]
    D2 --> E
    D3 --> E
    E --> F["执行策略过滤与多空信号求值"]
    F --> G["归一化为四向信号与 target_position"]
    G --> H["通用评分排序与输出多空结果表"]
```

**流程说明**：
- 期货策略优先读取策略配置中的主连复权口径（默认 `back_diff` 价差复权）；无换月表时不报错中断，自动降级为 `raw` 并在响应元数据中返回降级标记，前端显示温和提示（FR-03、BR-03）。
- 期货基础过滤仅执行期货有效维度（交易所、合约类型、成交量、持仓量、距到期天数），自动忽略 A 股专属过滤键（FR-02、BR-02）。
- 策略输出支持标准四向布尔列或 `target_position ∈ {+1, -1, 0}`，由引擎统一归一化后供筛选页展示与监控引擎消费（FR-01、BR-01）。

### BF-02：期货盘中/夜盘实时监控与多渠道告警流程

**参与者与起止**：后台 `FuturesQuoteWorker` 实时行情轮询回调与 `MonitorRuleEngine`；从期货实时快照刷新开始，至告警落盘、SSE 推送与异步 Webhook 投递结束。

```mermaid
flowchart LR
    A["期货实时行情快照更新"] --> B{"是否存在启用的期货监控规则"}
    B -->|无| Z["跳过评估 零开销返回"]
    B -->|有| C["按规则类型分发评估"]
    C --> C1["多空策略监控 复用期货策略引擎"]
    C --> C2["价格与持仓量异动 昨结涨跌停/增减仓"]
    C --> C3["到期与换月提醒 维表 expire_date / rollover"]
    C1 --> D["按 trading_date 去重与 cooldown_seconds 冷却"]
    C2 --> D
    C3 --> D
    D -->|命中去重或冷却| Z2["抑制重复告警"]
    D -->|通过| E["生成中文告警文案并写入 AlertStore"]
    E --> F["推送 SSE 至前端告警中心与弹窗"]
    E --> G["异步投递飞书/企微/Webhook/邮件"]
```

**流程说明**：
- 无启用期货监控规则时，行情轮询热路径直接短路跳过，不做无效计算（NFR-01）。
- 每日去重与策略信号状态严格按期货 `trading_date` 归属（夜盘 21:00–次日 02:30 与次日日盘合并为同一交易日），`cooldown_seconds` 按实际流逝秒数计算（FR-08、BR-06）。
- Webhook 投递全部异步执行，严禁阻塞期货行情轮询线程（NFR-01、BR-07）。

---

## 4. 功能需求（What）

### 4.1 新增需求

| 需求编号 | 触发条件 | 输入 | 预期行为 | 输出/结果 | 关联需求编号 |
|---|---|---|---|---|---|
| FR-01 | 加载或执行 `asset_types` 包含 `"futures"` 的策略 | 期货 `enriched` 数据帧、策略模块（可声明四向信号列/常量或 `target_position`）及用户覆盖配置 | 扩展策略引擎支持向后兼容的多空信号契约：识别 `signal_entry_long`、`signal_exit_long`、`signal_entry_short`、`signal_exit_short` 及可选 `target_position ∈ {+1, -1, 0}`；若策略仅声明 `target_position` 按前后 bar 状态跃迁派生对应方向（BR-01），若仅声明存量 `entry_signals`/`exit_signals` 自动映射为 `entry_long`/`exit_long`；校验同 bar 多空开仓互斥冲突（BR-01）；随包预置至少 1 个通用内置期货多空种子策略（零品种硬编码）以便开箱体验与端到端验收 | `StrategyResult` 返回每条命中合约的 `signal_direction`（`entry_long` / `exit_long` / `entry_short` / `exit_short`）、`target_position` 及四向信号命中明细，供前端与监控消费 | BR-01, FR-04, FR-05 |
| FR-02 | 执行期货策略进入基础过滤阶段 | 期货 `enriched` 数据（关联 `futures_instruments` 维表的 `exchange`、`contract_type`、`expire_date` 等）及 `basic_filter` | 新增期货专属默认基础过滤 `DEFAULT_FUTURES_BASIC_FILTER` 及过滤逻辑：支持按 `exchanges`（6 大交易所多选）、`contract_types`（`main` 主力连续 `888` / `index` 指数 `999` / `contract` 具体交割合约，与 F1 `symbols.py` 对齐）、`volume_min` / `volume_max`（手）、`open_interest_min` / `open_interest_max`（手）、`min_days_to_expire`（距到期最少自然日，仅对 `contract_type == "contract"` 生效）过滤；完全隔离并忽略 A 股过滤项（`exclude_st`、`boards`、`market_cap_*`、`turnover_*`、`exclude_new_days`） | 仅保留满足期货流动性与合约条件的标的；`888/999` 连续合约不受 `min_days_to_expire` 误杀 | BR-02, FR-09 |
| FR-03 | 执行包含 `888` 主连合约的期货策略 | 策略级配置 `rollover_adjust`（默认 `"back_diff"`，可选 `"raw"` / `"back_diff"` / `"back_ratio"`，与 F1/F3 复权契约一致）与本地 `futures_rollover` 换月表 | 对 `888` 主连合约历史序列按所选复权口径调用 F1 `apply_rollover_adjustment` 生成信号计算用价格列；若本地缺少该主连合约的换月记录，自动降级为不复权（`"raw"`）并在结果元数据记录 `rollover_adjust_applied`、`rollover_adjust_degraded: true` 与降级合约清单 | 信号计算消除换月跳空污染；缺换月表时 fail-safe 降级且结果携带显式降级提示 | BR-03, FR-04, FR-09 |
| FR-04 | 用户在「策略筛选」页切换资产类型为「期货」 | 资产类型 `futures`、子视图切换（`strategy` / `quotes`）、所选期货策略与日期 | 在「期货」切页下提供「策略筛选 \| 行情列表」二级切换（默认进入「策略筛选」）：「策略筛选」展示支持 `futures` 的策略卡片、日期选择、策略运行与多空结果表（含方向标签、合约代码、名称、交易所、最新价、昨结涨跌幅、成交量（手）、持仓量（手）、日增仓、距到期天数、评分，支持按方向筛选）；切到「行情列表」保持 F3 `FuturesQuotesPanel` 完整能力 | 用户可在同一「期货」入口无缝切换策略筛选与行情扫盘；若触发主连复权降级则在结果区展示温和提示条 | UI-01, FR-01, FR-03 |
| FR-05 | 期货实时行情快照更新且存在启用的期货 `strategy` 监控规则 | 期货实时 `enriched` 快照、期货历史窗口加载器、启用的期货 `strategy` 规则 | 扩展 `MonitorRuleEngine` 支持 `asset_type="futures"`：评估期货策略多空信号，支持细化 `notify_events`（`entry_long` 开多、`exit_long` 平多、`entry_short` 开空、`exit_short` 平空、兼容 `pool_entry` / `pool_exit`）；在夜盘（21:00–02:30）与日盘均正常触发评估 | 触发期货多空策略告警，推送至系统告警中心与规则勾选的外部通知渠道 | BR-01, BR-06, FR-08, FR-10 |
| FR-06 | 期货实时行情快照更新且存在启用的期货 `signal` / `price` 监控规则 | 期货实时 `enriched` 快照（含 `pre_settlement`、`limit_up_price`、`limit_down_price`、`open_interest`、`oi_change`） | 扩展期货监控可用字段与快捷条件：支持基于昨结算价 `pre_settlement` 的涨停/跌停/涨跌幅监控（`change_pct` 小数制），以及持仓量异动监控（`open_interest`、`oi_change` 日增减仓手数、`oi_change_pct` 持仓量变化比例）；当 `pre_settlement` 缺失降级为 `prev_close` 时在告警附注明确标注 | 实时捕获期货涨跌停与持仓量大幅增减仓异动，产出带中文指标名与数值的告警 | BR-04, BR-06, FR-08 |
| FR-07 | 期货实时行情刷新或交易日首次评估时，存在启用的期货到期/换月提醒规则 | `futures_instruments` 维表（`expire_date`、`underlying_symbol`）、`futures_rollover` 换月表、规则配置（作用域、提前天数） | 新增期货合约生命周期提醒规则类型 `futures_lifecycle`（统一纳入 `MonitorRuleEngine` 与规则持久化）：支持勾选「临近到期提醒」（默认 `expire_lead_days = 10` 自然日，可配置 1–60 天）与「主力换月提醒」（检测 `futures_rollover` 当日换月记录，或 `888` 对应 `underlying_symbol` 变更）；作用域支持 `symbols`（指定合约）、`watchlist_group`（期货自选，`group_id` 为空时默认匹配全部 `asset_type == "futures"` 自选合约，非空时匹配该分组内期货自选）与 `all_main`（全部主力合约） | 提前预警合约临近到期与主力合约切换，避免进入交割/限仓期或遗漏移仓 | BR-05, BR-06, FR-08, FR-10 |
| FR-08 | 任意期货监控规则命中待发出告警 | 命中事件、`trading_date`、`cooldown_seconds`、渠道配置（系统/飞书/企微/自定义 Webhook/邮件） | 1. 每日去重与策略信号状态按期货 `trading_date` 归属（跨零点夜盘 21:00–02:30 与次日日盘共享同一 `trading_date` 窗口），`cooldown_seconds` 按实际流逝秒数计时；2. 服务启动初始化时从 `AlertStore` 加载当前 `trading_date` 已发出的期货告警记录恢复当日去重状态，防止重启后同交易日重复轰炸；3. 告警文案统一使用中文（合约代码 + 名称 + 中文事件名 + 现价/昨结涨跌幅/持仓量等关键数值），严禁泄露内部字段名或英文枚举；4. 复用 `AlertStore` 持久化、SSE 广播及异步通知适配器 | 跨零点与进程重启后均无同交易日重复轰炸；多渠道收到清晰中文告警 | BR-06, BR-07, NFR-01 |

### 4.2 变更需求

| 需求编号 | 触发条件 | 输入 | 预期行为 | 输出/结果 | 关联需求编号 |
|---|---|---|---|---|---|
| FR-09 | 用户在策略设置弹窗（`StrategySettingsDialog.tsx`）编辑策略 | 策略详情（含 `asset_types`）与覆盖配置 | 原行为：所有策略统一展示 A 股基础过滤（股价、市值、换手率、剔除 ST、A 股板块）和单向买入/卖出信号配置 → 本次行为：当策略为期货策略（`asset_types` 包含 `"futures"` 且不含 `"stock"`/`"etf"`）时，基础过滤区切换为期货专属过滤（交易所、合约类型、成交量手数、持仓量手数、距到期天数）与主连复权口径选择（默认价差复权），买卖信号区扩展为四向信号（开多/平多/开空/平空）；A 股/ETF 策略界面保持不变 | 期货策略配置项语义准确、无 A 股无关字段干扰，保存后持久化至 `strategy_overrides/{id}.json` 并触发缓存失效 | FR-02, FR-03, UI-01 |
| FR-10 | 用户在监控中心（`custom/monitor/Page.tsx`）新建/编辑规则或查看告警历史 | 规则草稿与告警事件列表 | 原行为：`RuleEditor.tsx` 仅支持 `stock` / `etf` / `index` 资产类型，告警列表仅高亮「新入选/进入/移出」 → 本次行为：规则编辑器新增 `期货` 资产类型选项，选中后展示期货适配的规则类型（多空策略监控、信号/持仓异动、价格/涨跌停、到期与换月提醒）及对应作用域/参数表单；告警列表新增期货标识、多空方向色彩高亮（开多/平空偏红、开空/平多偏绿）与到期/换月徽标 | 用户可通过统一监控中心一站式配置与查看期货全量告警，不另起平行监控页 | FR-05, FR-06, FR-07, UI-02 |
| FR-11 | 运行或编辑任意存量 A 股/ETF/指数策略或监控规则 | 历史策略文件、`strategy_overrides/*.json`、`monitor_rules/*.json` | 原行为：按股票/ETF/指数既有规则执行与渲染 → 本次行为：100% 保持既有行为、数据结构与默认配置，缺失新字段（如 `rollover_adjust`、四向信号、`expire_lead_days`）时按默认值无感兼容，不强制迁移历史文件 | 存量 A 股/ETF/指数策略、监控、筛选页与回归测试零回归 | BR-08 |

---

## 5. UI 视觉与交互

### UI-01：策略筛选页（期货双子视图）与期货策略设置弹窗

**设计依据与原型**：[静态高保真原型](prototype/index.html)（顶部模式切换「策略筛选页」与「策略设置弹窗」）；遵循项目基线 [PROTOTYPE_BASELINE.md](../../../_ui/PROTOTYPE_BASELINE.md) 与 [base.css](../../../_ui/base.css)（`html.dark` 暗色基座、红涨 `--bull`、绿跌 `--bear`、等宽数字 `.mono`），复用 [Screener.tsx](../../../../frontend/src/pages/Screener.tsx) 与 [StrategySettingsDialog.tsx](../../../../frontend/src/components/screener/StrategySettingsDialog.tsx) 布局结构。

| 页面区域/控件 | 新增/变更 | 对照原型/设计的功能与交互说明 | 关联需求 |
|---|---|---|---|
| 顶部工具栏 — 资产切换与二级子视图 | 变更 | 保持右上角 `股票 \| ETF \| 期货` 切页；当选中「期货」时，在工具栏显示二级分段切换 **`策略筛选 \| 行情列表`**（默认选中「策略筛选」） | FR-04 |
| 期货策略卡片区 | 新增 | 复用现有 `StrategyCard` 网格，仅列出 `asset_types` 含 `futures` 的策略；卡片支持运行、编辑设置、一键创建监控规则 | FR-04, FR-09 |
| 复权降级提示条 | 新增 | 当主连合约因缺少 `futures_rollover` 换月表降级为不复权时，在结果表上方展示温和警示条，说明降级合约数并引导前往离线导入/数据源补齐 | FR-03, FR-04 |
| 多空策略结果表 | 新增 | 顶栏提供方向筛选胶囊（`全部 / 开多 / 开空 / 平多 / 平空`）；表格列包含：方向徽标、合约代码（等宽）、合约名称、交易所、最新价、昨结涨跌幅、成交量（手）、持仓量（手）、日增仓（手）、距到期天数、策略评分；点击行复用现有合约看盘预览弹窗 | FR-01, FR-04 |
| 期货策略设置弹窗 | 变更 | 打开期货策略设置时，隐藏 A 股专属项（ST、板块、市值、换手率），展示：交易所多选、合约类型（主力连续 `888` / 指数 `999` / 具体合约）、成交量/持仓量（手）区间、距到期最少天数、主连复权口径（默认「价差复权」）、四向信号配置（开多/平多/开空/平空） | FR-02, FR-03, FR-09 |

**状态与反馈**：
- **默认态**：展示期货策略卡片与选中策略的多空结果表。
- **空数据态**：无期货策略或筛选命中 0 条时，展示明确空态提示（区分「尚未同步期货数据」与「当前条件无命中合约」），并提供操作引导。
- **复权降级态**：结果正常展示，顶部出现黄色警示条提示「部分主连合约缺少换月记录，已按不复权计算信号」。
- **错误态**：策略执行失败时保留上次结果或展示错误提示与重试按钮，不白屏。

### UI-02：监控中心 — 期货规则编辑器与告警列表

**设计依据与原型**：[静态高保真原型](prototype/index.html)（切换至「监控中心与规则编辑器」）；复用 [custom/monitor/Page.tsx](../../../../frontend/src/custom/monitor/Page.tsx) 与 [RuleEditor.tsx](../../../../frontend/src/components/monitor/RuleEditor.tsx) 既有结构与视觉规范。

| 页面区域/控件 | 新增/变更 | 对照原型/设计的功能与交互说明 | 关联需求 |
|---|---|---|---|
| 规则编辑器 — 资产类型切换 | 变更 | 资产类型分段器新增「期货」（与股票 / ETF / 指数并列）；切换至「期货」时自动重置不兼容字段，避免残留股票规则草稿 | FR-10 |
| 规则编辑器 — 期货规则类型 | 新增 | 选中「期货」后，可选类型收敛为：`多空策略监控`、`信号/持仓异动`、`价格/涨跌停`、`到期与换月提醒`（隐藏 A 股专属的连板梯队/板块/异动边缘） | FR-05, FR-06, FR-07, FR-10 |
| 规则编辑器 — 多空策略事件勾选 | 新增 | 期货 `strategy` 规则中，通知事件支持勾选：`开多信号`、`平多信号`、`开空信号`、`平空信号`（默认全选开多与开空） | FR-05, FR-10 |
| 规则编辑器 — 到期与换月表单 | 新增 | `futures_lifecycle` 规则支持勾选「临近到期提醒」（提前天数数字输入，默认 `10` 天，范围 `1–60`）与「主力换月提醒」；作用域支持「指定合约」「期货自选」「全部主力合约」 | FR-07, FR-10 |
| 告警历史列表 — 期货事件卡片 | 变更 | 展示 `期货` 资产徽标、规则类型徽标（含「到期/换月」）、中文消息高亮（开多/平空用 `--bull` 红，开空/平多用 `--bear` 绿）、合约代码/名称与触发时间（标注交易日归属）；点击合约可打开看盘详情 | FR-08, FR-10 |

**状态与反馈**：
- **无期货行情源态**：若未配置或未开启期货实时行情，规则仍可保存，但在编辑器顶部展示温和提示「当前未开启期货实时行情，规则将在开启后生效」并附跳转设置链接。
- **表单校验错误态**：未选任何通知事件、提前天数超出 `1–60`、或指定合约为空时，就地标红提示具体原因，禁用提交。

---

## 6. 业务规则与约束（Rules）

| 规则 ID | 业务规则、状态流转、权限或数据约束 | 关联需求 |
|---|---|---|
| BR-01 | **多空信号契约与跃迁归一化规则**：引擎优先识别四向布尔列 `signal_entry_long` / `signal_exit_long` / `signal_entry_short` / `signal_exit_short`；若策略仅输出 `target_position ∈ {+1, -1, 0}` 且未显式给出四向布尔列，必须按前后相邻 bar 的**目标仓位跃迁**派生信号：`prev <= 0 → +1` 触发 `entry_long`（其中 `-1 → +1` 反手同时产出 `exit_short` + `entry_long`）；`prev >= 0 → -1` 触发 `entry_short`（其中 `+1 → -1` 反手同时产出 `exit_long` + `entry_short`）；`prev == +1 → 0` 触发 `exit_long`；`prev == -1 → 0` 触发 `exit_short`；`0 → 0` 或无前一期 `target_position` 时为无信号（fail-closed，严禁虚构平仓信号）。若仅声明存量 `entry_signals`/`exit_signals`，等价映射为 `entry_long`/`exit_long`。同一合约同一 bar 若同时命中 `entry_long` 与 `entry_short`（方向互斥冲突），按 fail-closed 规则判定为冲突不发出开仓方向并记录告警日志。 | FR-01, FR-05 |
| BR-02 | **期货基础过滤与零品种硬编码**：期货过滤字段均来源于 `futures_instruments` 维表与 `enriched` 标准列，严禁在代码中按品种硬编码参数；`min_days_to_expire` 仅针对 `contract_type == "contract"`（具体交割合约，与 F1 `symbols.py` 枚举一致）生效，对 `888` 主连（`main`）与 `999` 指数（`index`）合约放行不误杀；`volume` 与 `open_interest` 单位统一为「手」。 | FR-02, FR-09 |
| BR-03 | **主连换月复权降级规则**：期货策略对 `888` 主连默认采用 `rollover_adjust = "back_diff"`（价差复权），允许策略配置切换为 `"raw"` 或 `"back_ratio"`（与 F1 `rollover.py`、F3 `api/kline.py` 保持唯一枚举口径）；复权仅用于**信号计算**（符合总纲信号与撮合分离红线）；当 `futures_rollover` 缺少目标合约换月数据时，禁止抛未捕获异常或伪造复权因子，必须显式降级为 `"raw"` 并在返回结果中标注降级状态。 | FR-03, FR-04 |
| BR-04 | **昨结算价与持仓量口径**：期货涨跌停判断与 `change_pct`（小数制，如 `0.03` 表示 `3%`）以昨结算价 `pre_settlement` 为基准；仅当数据源缺失 `pre_settlement` 时允许降级使用 `prev_close` 且必须在告警附注标注「昨结缺失，按昨收参考」。持仓量变化比例 `oi_change_pct = oi_change / prev_open_interest`（小数制），当 `prev_open_interest <= 0` 或缺失时返回 `null`（不触发该条件，不伪造为 0）。 | FR-06 |
| BR-05 | **合约到期与换月提醒规则**：临近到期判定统一以期货交易日 `current_trading_date` 为基准，条件为 `0 <= (expire_date - current_trading_date).days <= expire_lead_days`（自然日差，`expire_date` 取自 `futures_instruments` 维表；缺失 `expire_date` 的合约跳过不误报）。主力换月提醒基于 `futures_rollover` 表中 `trade_date == current_trading_date` 的换月记录（展示旧主力 → 新主力代码）；每个 `(rule_id, symbol, event_type)` 在同一 `trading_date` 内仅提醒一次。`futures_lifecycle` 直接读取本地维表与换月表，不受 F3 实时行情 120 订阅池上限限制。 | FR-07 |
| BR-06 | **期货交易日去重、重启恢复与实时订阅边界**：期货规则的每日状态重置、策略信号状态缓存与到期/换月每日去重统一以权威期货 `trading_date`（由 F1 `sessions.resolve_trading_date` 计算）为键，跨零点夜盘（21:00–02:30）与次日日盘共享同一 `trading_date`；短周期 `cooldown_seconds` 按单调时钟实际流逝秒数计算，不因 00:00 清零；进程重启时从 `AlertStore` 恢复当前 `trading_date` 的已发告警去重键。实时策略监控与涨跌停/持仓量异动监控仅评估已进入 `FuturesQuoteWorker` 实时快照的合约（遵守 F3 默认 120 订阅池上限，不突破数据源免费版限制）。 | FR-05, FR-08 |
| BR-07 | **通知文案与失败隔离**：告警标题与正文必须使用用户可理解的中文（如「开多信号」「跌停预警」「临近到期」「主力换月」），不得出现 `entry_short`、`futures_lifecycle` 等内部枚举或字段名；单条规则评估异常或某渠道 Webhook 失败不得影响其他规则或行情轮询线程。 | FR-08 |
| BR-08 | **向后兼容与 A 股零回归**：历史策略文件、`strategy_overrides/*.json`、`monitor_rules/*.json` 缺失本次新增字段时自动回退默认值；现有 `stock` / `etf` / `index` 策略执行、监控规则与 UI 交互保持 100% 兼容。 | FR-11 |

| 非功能 ID | 性能、可靠性、安全或可访问性要求 | 适用条件与验证口径 |
|---|---|---|
| NFR-01 | **实时热路径零阻塞**：无启用的期货监控规则时，轮询热路径跳过评估（耗时 < 1ms）；启用期货监控时，单轮评估不执行全历史磁盘扫描，Webhook 投递全部异步化，不阻塞 `FuturesQuoteWorker` 轮询线程。 | 单元测试 + 并发/超时隔离测试验证回调不阻塞 |
| NFR-02 | **缓存与并发一致性**：修改期货策略覆盖配置或监控规则后，策略结果缓存、监控引擎内存规则快照与前端 TanStack Query 缓存必须同步失效/原子替换，不出现陈旧结果或并发迭代异常。 | 修改配置/规则后立即评估与并发读写单测验证 |
| NFR-03 | **无外部网络依赖的可测性**：所有后端策略执行、监控评估、去重冷却与通知格式化测试必须基于本地确定性夹具运行，不依赖真实交易所连接、真实天勤账号或真实 Webhook 端点。 | `uv run pytest` 离线全绿 |
| NFR-04 | **暗色/亮色与窄屏可用性**：新增期货策略结果表、策略设置表单与监控规则编辑器在暗色/亮色主题及 1280px/窄屏宽度下无文字重叠、无按钮遮挡、表格可横向滚动。 | 前端 `pnpm build` + 原型与页面实测核验 |

---

## 7. 范围与边界（Scope）

- **包含**：
  - 期货多空信号契约扩展与归一化（`FR-01`）；
  - 期货专属基础过滤与 A 股过滤隔离（`FR-02`、`FR-09`）；
  - 主连 `888` 信号换月复权配置与缺失降级（`FR-03`）；
  - 策略筛选页「期货」双子视图（策略筛选 | 行情列表）与多空结果表（`FR-04`）；
  - 期货盘中/夜盘多空策略监控、涨跌停/持仓量异动监控、合约临近到期与主力换月提醒（`FR-05`、`FR-06`、`FR-07`、`FR-10`）；
  - 期货 `trading_date` 交易日去重、中文告警文案与现有通知渠道复用（`FR-08`）；
  - A 股/ETF/指数零回归保障（`FR-11`）。
- **不包含**：
  - 期货双向今昨仓、保证金、手续费与逐日盯市账务计算内核（归 `F5: futures-margin-accounting`）；
  - 期货多空保证金回测引擎与换月移仓撮合（归 `F6: futures-backtest`）；
  - 期货模拟盘账户、手动下单与策略自动跟单 `paper_watch`（归 `F7: futures-paper-trading`）；
  - 实盘期货/CTP 交易接口或自动委托下单。
- **依赖**：
  - 已完成的 `F1`（[999-futures-foundation](../../999-futures-foundation/BRIEF.md)：`symbols.py`、`sessions.py`、`specs.py`、`rollover.py` 与期货 Parquet 分区）；
  - 已完成的 `F2`（[998-futures-data-sources](../../998-futures-data-sources/BRIEF.md)：期货维表、日K/分钟K/换月表数据接入）；
  - 已完成的 `F3`（[997-futures-quotes-and-charts](../../997-futures-quotes-and-charts/BRIEF.md)：`FuturesQuoteWorker` 实时快照、期货 `enriched` 指标流水线与 `FuturesQuotesPanel`）。

---

## 8. 研发资源

| 资源 ID | 类型 | 实际链接/路径或本文位置 | 用途/关联需求 | 确认与核验状态 |
|---|---|---|---|---|
| RES-01 | 静态高保真原型 | [prototype/index.html](prototype/index.html) | 展示期货策略筛选视图、策略设置弹窗、监控规则编辑器与告警卡片（含默认/降级/空态/校验态切换） | 已生成，待人工审阅 |
| RES-02 | 总纲约束基线 | [CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) | 架构红线、零品种硬编码、金融口径与 F4 DoD | 已核验 |
| RES-03 | 原型基线样式 | [PROTOTYPE_BASELINE.md](../../../_ui/PROTOTYPE_BASELINE.md) · [base.css](../../../_ui/base.css) | 复用项目暗色/亮色设计 Token 与排版规范 | 已核验 |

### 最终文案

| 文案 ID | 位置/触发状态 | 最终文字 | 变量与格式规则 |
|---|---|---|---|
| COPY-01 | 筛选页「期货」二级子视图切换 | `策略筛选` / `行情列表` | 固定标签，默认选中「策略筛选」 |
| COPY-02 | 筛选页期货多空方向徽标 | `开多` / `开空` / `平多` / `平空` | `开多`/`平空` 用红涨色，`开空`/`平多` 用绿跌色 |
| COPY-03 | 主连复权降级提示条 | `{count} 个主连合约缺少换月记录，已自动按不复权计算信号。` | `{count}` 为整数；附「查看数据管理」跳转操作 |
| COPY-04 | 期货策略告警正文模板 | `策略「{strategy_name}」触发{direction_label}信号 · 现价 {price} · {change_pct}` | `{direction_label}` 为「开多/平多/开空/平空」；`{change_pct}` 保留 2 位小数并带正负号 |
| COPY-05 | 涨跌停/持仓量异动告警正文模板 | `{event_label} · 现价 {price} · 涨跌幅 {change_pct} · 持仓 {oi}手（增仓 {oi_change}手）` | 缺失 `pre_settlement` 降级时末尾追加 `（昨结缺失，按昨收参考）` |
| COPY-06 | 临近到期提醒正文模板 | `合约临近到期（剩余 {days} 天，到期日 {expire_date}），请留意移仓或平仓风险` | `{days}` 为非负整数，`{expire_date}` 为 `YYYY-MM-DD` |
| COPY-07 | 主力换月提醒正文模板 | `主力合约已由 {from_symbol} 切换至 {to_symbol}（交易日 {trade_date}）` | 代码统一内部大写格式（如 `RB2605.SHFE`） |
| COPY-08 | 期货实时行情未开启提示 | `当前未开启期货实时行情，规则将在开启后生效` | 附「去开启」跳转至设置 → 监控与实时行情 |

### 业务枚举与预置数据

| 枚举/字段 | 值 | 显示名/含义 | 默认、排序、停用或空值规则 |
|---|---|---|---|
| `signal_direction` | `entry_long` / `exit_long` / `entry_short` / `exit_short` | 开多 / 平多 / 开空 / 平空 | 策略输出标准方向枚举；A 股存量策略 `entry`→`entry_long`、`exit`→`exit_long` |
| `target_position` | `1` / `-1` / `0` | 多头 / 空头 / 空仓 | 可选目标仓位列，整数或空值 |
| `rollover_adjust` | `back_diff` / `back_ratio` / `raw` | 价差复权 / 比率复权 / 不复权 | 期货策略默认 `back_diff`（与 F1/F3 一致）；缺失换月表自动降级 `raw` |
| `contract_types` | `main` / `index` / `contract` | 主力连续(`888`) / 品种指数(`999`) / 具体交割合约 | 期货基础过滤默认 `["main"]`（与 F1 `symbols.py` 一致） |
| `exchanges` | `SHFE` / `DCE` / `CZCE` / `INE` / `GFEX` / `CFFEX` | 上期所 / 大商所 / 郑商所 / 能源中心 / 广期所 / 中金所 | 默认全部 6 所 |
| 监控规则 `type`（新增） | `futures_lifecycle` | 到期与换月提醒 | 仅当 `asset_type == "futures"` 时可用 |
| `futures_lifecycle` 作用域 `scope` | `symbols` / `watchlist_group` / `all_main` | 指定合约 / 期货自选 / 全部主力合约 | 默认 `watchlist_group`（`group_id` 为空匹配全部期货自选） |
| `expire_lead_days` | `1` – `60` | 临近到期提前提醒天数（自然日） | 默认 `10` |

---

## 9. 验收标准（Acceptance Criteria）

### AC-01：多空信号契约、跃迁派生与内置种子策略
**关联**：FR-01, BR-01
- **Given**：存在支持 `asset_types=["futures"]` 的内置种子策略与测试策略，分别使用四向布尔列（`signal_entry_long/exit_long/entry_short/exit_short`）或 `target_position ∈ {+1, -1, 0}` 序列。
- **When**：策略引擎对确定性期货 `enriched` 数据样本执行策略（包含 `0→+1`、`+1→0`、`-1→0`、`-1→+1` 反手、`0→0` 无变化以及同 bar `entry_long & entry_short` 冲突样本）。
- **Then**：四向列与 `target_position` 跃迁均产出准确的 `signal_direction`（`0→0` 与缺失前值时不虚构平仓，`-1→+1` 正确识别反手）；同 bar 多空开仓冲突不输出开仓信号并记录告警日志；至少 1 个预置期货多空种子策略可被加载执行。
- **验证方式**：后端 `pytest` 单元测试（覆盖四向列、跃迁派生、存量双列映射、互斥冲突 fail-closed 与预置策略加载）。

### AC-02：期货基础过滤与 A 股过滤隔离
**关联**：FR-02, BR-02
- **Given**：样本包含 6 大交易所的主力连续（`888`）、指数（`999`）与具体交割合约（含临近到期 3 天与远月 60 天合约，以及不同成交量/持仓量）。
- **When**：配置 `exchanges`、`contract_types`、`volume_min`、`open_interest_min`、`min_days_to_expire=10` 并执行期货策略。
- **Then**：精确过滤出符合条件的合约；`min_days_to_expire` 仅过滤具体交割合约而不误杀 `888`/`999`；配置中即便残留 `exclude_st`、`boards`、`market_cap_min` 等 A 股字段也不会报错或误过滤。
- **验证方式**：后端 `pytest` 边界数值与隔离测试。

### AC-03：主连 `888` 换月复权与缺失降级
**关联**：FR-03, BR-03
- **Given**：本地有 `RB888.SHFE`（含换月记录）与 `CU888.SHFE`（无换月记录）的历史日K。
- **When**：分别以默认 `rollover_adjust="back_diff"`、显式 `"back_ratio"` 与 `"raw"` 执行期货策略。
- **Then**：`RB888.SHFE` 按指定复权口径计算指标与信号（三者结果在换月跳空处符合预期差异）；`CU888.SHFE` 自动降级为 `"raw"` 不报错，结果元数据明确标记 `rollover_adjust_degraded=True` 且包含 `CU888.SHFE`。
- **验证方式**：后端 `pytest` 固定样本数值断言测试。

### AC-04：策略筛选页期货双子视图与设置弹窗
**关联**：FR-04, FR-09, UI-01
- **Given**：用户打开「策略筛选」页并切换右上角资产类型为「期货」。
- **When**：进入默认「策略筛选」子视图运行期货策略，点击策略设置按钮，再切到「行情列表」子视图。
- **Then**：默认展示期货策略卡片与多空结果表（含方向标签、方向筛选胶囊、交易所/成交量/持仓量/距到期天数列与复权降级提示）；设置弹窗仅展示期货过滤项、主连复权口径与四向信号；切到「行情列表」正常展示 F3 全市场期货行情，无闪烁或状态泄漏。
- **验证方式**：前端 `pnpm build` + 组件单测 + 页面交互核验。

### AC-05：期货多空策略实时监控（含夜盘）
**关联**：FR-05, FR-08, BR-06
- **Given**：已创建并启用一条 `asset_type="futures"` 的 `strategy` 监控规则，勾选「开多信号」与「开空信号」。
- **When**：夜盘 22:30 期货实时快照刷新并命中 `RB888.SHFE` 开空信号。
- **Then**：`MonitorRuleEngine` 触发中文告警（包含策略名、「开空」、合约代码/名称、现价与昨结涨跌幅），写入 `AlertStore`、推送 SSE 并异步触发已勾选的外部通知渠道。
- **验证方式**：后端 `pytest` 集成测试（Mock 实时快照与通知适配器）。

### AC-06：期货涨跌停与持仓量异动监控
**关联**：FR-06, BR-04
- **Given**：已启用期货涨跌停监控规则与持仓量增仓监控规则（如 `oi_change >= 10000` 或 `oi_change_pct >= 0.05`）。
- **When**：实时快照中某合约价格触及基于 `pre_settlement` 的涨停板，另一合约日增仓 15,000 手；同时测试一条 `pre_settlement` 缺失的样本。
- **Then**：准确触发涨停与增仓中文告警；`pre_settlement` 缺失样本降级按昨收评估并在正文明确标注「昨结缺失，按昨收参考」；`prev_open_interest` 为 0 或缺失时 `oi_change_pct` 返回 `null` 不误报。
- **验证方式**：后端 `pytest` 数值与边界断言测试。

### AC-07：合约临近到期与主力换月提醒
**关联**：FR-07, BR-05
- **Given**：维表中 `RB2605.SHFE` 距到期还有 7 自然日、`RB2610.SHFE` 还有 120 自然日；`futures_rollover` 当日存在 `RB888.SHFE` 从 `RB2605.SHFE` 切换至 `RB2610.SHFE` 的记录；已启用 `futures_lifecycle` 规则（提前 10 天 + 主力换月）。
- **When**：期货监控执行评估。
- **Then**：仅对 `RB2605.SHFE` 发出临近到期提醒，不对 `RB2610.SHFE` 误报；对 `RB888.SHFE` 发出主力换月提醒（含旧主力与新主力代码）；同一 `trading_date` 内重复评估不重复发送。
- **验证方式**：后端 `pytest` 单元测试。

### AC-08：夜盘跨零点 `trading_date` 去重、重启恢复与冷却期
**关联**：FR-08, BR-06
- **Given**：同一期货规则在周一 23:55（归属周二交易日 `trading_date`）对 `AU888.SHFE` 触发了一次日线开多信号告警并已写入 `AlertStore`。
- **When**：周二 00:05（同一 `trading_date`）评估、模拟服务重启重建 `MonitorRuleEngine` 后于周二 10:00（同一 `trading_date`）再次评估；随后周二 21:05（进入周三交易日 `trading_date`）再次评估。
- **Then**：00:05 与重启后的 10:00 均被同一 `trading_date` 去重抑制，不重复告警；21:05 进入新交易日后状态重置，可重新触发；短周期 `cooldown_seconds` 按实际流逝秒数独立生效，不因 00:00 清零。
- **验证方式**：后端 `pytest` 跨零点、跨交易日及重启恢复时间注入测试。

### AC-09：通知文案中文化与轮询热路径隔离
**关联**：FR-08, BR-07, NFR-01
- **Given**：期货监控规则触发各类告警，且模拟 Webhook 投递耗时 3 秒或抛出网络异常。
- **When**：`FuturesQuoteWorker` 回调 `MonitorRuleEngine.evaluate`。
- **Then**：所有告警文案均为可读中文且不含 `entry_short`、`futures_lifecycle` 等内部枚举；Webhook 慢响应或失败不阻塞行情回调返回（回调在异步派发后立即返回），也不影响其他规则评估；当无启用期货规则时热路径直接跳过。
- **验证方式**：后端 `pytest` 异常隔离与非阻塞时序测试。

### AC-10：监控规则编辑器与告警中心交互
**关联**：FR-10, UI-02
- **Given**：用户进入监控中心点击「新建规则」。
- **When**：切换资产类型为「期货」，依次配置多空策略监控、持仓量异动与到期/换月提醒并保存，查看告警列表。
- **Then**：编辑器仅呈现期货合法规则类型与参数，表单校验拦截非法输入（如 `expire_lead_days=0` 或空合约列表）；保存后规则持久化并立即生效，告警列表正确展示期货徽标与红绿多空高亮。
- **验证方式**：前端 `pnpm build` + 组件/规则校验测试 + 页面实测。

### AC-11：配置/规则变更后的缓存一致性
**关联**：NFR-02
- **Given**：已运行过期货策略并存在启用中的期货监控规则。
- **When**：修改期货策略的 `basic_filter` 或 `rollover_adjust` 并保存，或修改/停用监控规则。
- **Then**：策略结果缓存立即失效、重新执行反映最新配置；监控引擎内存规则快照原子更新，停用的规则下一轮不再触发。
- **验证方式**：后端 `pytest` 缓存失效与规则热更新测试。

### AC-12：A 股/ETF/指数存量零回归
**关联**：FR-11, BR-08
- **Given**：现有仓库全部 `stock` / `etf` / `index` 策略文件、覆盖配置与监控规则测试套件。
- **When**：运行现有策略引擎、监控引擎与前端构建测试。
- **Then**：存量 A 股/ETF/指数策略与监控测试 100% 通过，前端 `pnpm build` 通过，无新增 Ruff 告警。
- **验证方式**：`uv run pytest` 现有策略与监控测试集 + `uv run ruff check` + `pnpm build`。

---

## 待确认事项

无（所有关键业务与交互决策均已确认并写入上述规格）。

---

## 变更记录

| 日期 | 变更及依据 | 影响的编号/范围 |
|---|---|---|
| 2026-12-06 | 初版 PRD 创建，基于 `CN_FUTURES_MASTER_PLAN.md`（F4）与已确认的 4 项产品决策 | 全文 |
| 2026-12-06 | 按 PRD 审查意见闭环 8 项修订：统一 `contract_types` 为 `contract`、统一 `rollover_adjust` 为 `back_diff/back_ratio/raw`、明确 `target_position` 跃迁派生、补齐重启去重恢复与 AC-08、明确内置期货多空种子策略、对齐期货自选 `watchlist_group`、统一到期日基准为 `trading_date` 并明示 120 实时订阅边界 | FR-01~03, FR-07~08, BR-01~03, BR-05~06, 第8节, AC-01, AC-03, AC-08 |
