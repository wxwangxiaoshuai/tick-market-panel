# 需求路线图

## 规划中

| 需求 | 标题 | 规格 | 优先级 | 说明 |
|---|---|---|---|---|

## 进行中

| 需求 | 标题 | 规格 | 优先级 | 说明 |
|---|---|---|---|---|

## 已完成

| 需求 | 标题 | 规格 | 优先级 | 说明 |
|---|---|---|---|---|
| 994 | [期货多空保证金回测引擎与前端适配](994-futures-backtest/BRIEF.md) | standard | P1 | 构建期货多空保证金回测撮合器（backend/app/backtest/futures_simulator.py）与 engine.py 路由接线，复用 F5 双向今昨仓与逐日盯市账务内核及现有绩效统计/优化框架，实现复权主连信号与真实合约 raw 价撮合严格隔离、T+0、涨跌停拒单与换月移仓（exit_reason=rollover），并完成回测报告期货指标扩展与前端回测页适配 |
| 995 | [期货双向今昨仓与逐日盯市账务内核](995-futures-margin-accounting/BRIEF.md) | standard | P0 | 构建期货双向今昨仓与逐日盯市纯计算账务内核（backend/app/futures/accounting.py），支持双向持仓与今昨仓拆分、净持仓优先平昨与显式锁仓/平今/平昨、保证金与强平风险判定、差异费率与 tick 滑点、以及盘后结算价逐日盯市与双口径盈亏输出 |
| 996 | [期货多空策略引擎与盘中监控告警](996-futures-strategy-and-monitor/BRIEF.md) | standard | P1 | 扩展策略引擎支持向后兼容的期货多空信号契约与期货专属基础过滤，并打通期货盘中/夜盘多空信号监控、涨跌停与持仓量异动及合约临近到期/换月提醒（复用现有去重冷却与飞书/企微/系统通知链路） |
| 997 | [期货夜盘实时行情、指标流水线与看盘视图](997-futures-quotes-and-charts/BRIEF.md) | standard | P1 | 构建中国期货夜盘/日盘实时行情轮询与增量刷新、期货指标流水线（结算价涨跌停与增仓计算）及看盘视图（期货行情列表/自选、动态夜盘分时轴与乘数均价线、K线持仓量副图与合约信息栏） |
| 998 | [期货三源协同（离线导入 / TqSdk 免费版 / AkShare）](998-futures-data-sources/BRIEF.md) | standard | P0 | 构建期货三源协同数据接入能力：CSV/Parquet 离线历史导入器（inspect/apply + CLI + 前端入口）、天勤免费版（TqSdk）与 AkShare 期货数据源插件、kline_sync 期货同步接线及设置页期货能力矩阵分组展示 |
| 999 | [期货核心域模型、存储分区与能力路由](999-futures-foundation/BRIEF.md) | standard | P0 | 构建中国期货 L3 原生支持的基础设施：期货领域模型（代码归一、夜盘时段、合约规格、换月复权）、Parquet/DuckDB 期货存储分区与 4 个独立能力路由族 |
