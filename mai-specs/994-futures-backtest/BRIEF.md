# 994: 期货多空保证金回测引擎与前端适配

| 项 | 值 |
|---|---|
| Phase | done |
| Profile | standard |
| 优先级 | P1 |
| 负责人 | 汪小帅 |
| 目标日期 | 待填 |
| 涉及子系统 | backend/app/backtest/futures_simulator.py,backend/app/backtest/engine.py,backend/app/backtest/stats_v2.py,backend/app/backtest/optimizer.py,backend/app/backtest/walkforward.py,backend/app/api/backtest.py,frontend/src/lib/api.ts,frontend/src/lib/queryKeys.ts,frontend/src/pages/Backtest.tsx,frontend/src/pages/backtest/StrategyBacktest.tsx |

## 一句话描述

构建期货多空保证金回测撮合器（backend/app/backtest/futures_simulator.py）与 engine.py 路由接线，复用 F5 双向今昨仓与逐日盯市账务内核及现有绩效统计/优化框架，实现复权主连信号与真实合约 raw 价撮合严格隔离、T+0、涨跌停拒单与换月移仓（exit_reason=rollover），并完成回测报告期货指标扩展与前端回测页适配

## 背景

按 CN_FUTURES_MASTER_PLAN.md 启动中国期货原生支持第六阶段（F6），在 F4（期货多空策略引擎）与 F5（期货双向今昨仓与逐日盯市账务内核）均已交付的基础上，补齐中国期货多空保证金回测能力与前端回测视图，严格遵守信号与撮合分离（防未来函数与移仓价差污染）、独立撮合器隔离与 A 股 LegacySimulator 零回归红线

## 关键决策

- **有效需求来源**：[产品规格 PRD](spec/PRD.md)（已于 2026-12-06 对齐全市场 6 大交易所主连与具体交割合约支持、文华财经/业内常见仓位与撮合换月范式、强平策略可配默认复用 F5 减仓、缺失数据严格 fail-closed 并输出结构化诊断报告，以及日线 + 分钟级回测 + 参数优化 + WFO + 前端适配一并打通）。
- **独立撮合器与账务复用**：新增 `backend/app/backtest/futures_simulator.py` 通过 `engine.py` 按 `asset_type="futures"` 路由，全程复用 F5 `backend/app/futures/accounting.py`，严禁改动 A 股 `LegacySimulator`。
- **缺失数据 fail-closed**：缺少合约规格、`futures_rollover` 换月表、底层真实交割合约 raw 日K或目标窗口 `trading_date` 分钟分区时一律拒跑并返回结构化缺失合约与日期区间报告，不静默降级。

## 上下文索引

- [产品规格 PRD](spec/PRD.md)
- [交互原型](spec/prototype/index.html)
- [技术方案](design/TECH_DESIGN.md)
- [技术方案审阅版 HTML](design/TECH_DESIGN.html)
- [供评审的代码设计附录](design/CODE_DESIGN.md)
- [素材索引](context/_INDEX.md)
