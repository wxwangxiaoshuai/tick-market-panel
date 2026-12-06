# 995: 期货双向今昨仓与逐日盯市账务内核

| 项 | 值 |
|---|---|
| Phase | done |
| Profile | standard |
| 优先级 | P0 |
| 负责人 | 汪小帅 |
| 目标日期 | 待填 |
| 涉及子系统 | backend/app/futures/accounting.py,backend/app/futures/specs.py |

## 一句话描述

构建期货双向今昨仓与逐日盯市纯计算账务内核（backend/app/futures/accounting.py），支持双向持仓与今昨仓拆分、净持仓优先平昨与显式锁仓/平今/平昨、保证金与强平风险判定、差异费率与 tick 滑点、以及盘后结算价逐日盯市与双口径盈亏输出

## 背景

按 CN_FUTURES_MASTER_PLAN.md 启动中国期货原生支持第五阶段（F5），为后续期货多空保证金回测引擎（F6）与期货模拟盘（F7）提供无磁盘 I/O、无网络依赖的统一双向今昨仓与逐日盯市账务计算内核，确保回测与模拟盘账务口径 100% 一致

## 关键决策

- **有效需求来源**：[产品规格 PRD](spec/PRD.md)（已于 2026-12-06 对齐文华财经/CTP 通用保证金与双口径盈亏规则、锁仓默认单边大边并支持双边全额配置、反手拆腿独立校验、强平判定+可选确定性强平计划、以及核心规格强拒与费率显式降级）。
- **结项与验收结论（2026-12-06）**：技术方案经两轮设计评审通过，代码实现（`backend/app/futures/accounting.py`、`__init__.py` 导出及 `backend/tests/test_futures_accounting.py`）经三轮独立代码评审无阻断项（建议合并），离线 `pytest`（73 passed）、`ruff check` 与 `git diff --check` 全绿。

## 上下文索引

- [产品规格 PRD](spec/PRD.md)
- [技术方案 TECH_DESIGN](design/TECH_DESIGN.md)（[HTML 审阅版](design/TECH_DESIGN.html)）
- [设计评审报告](review/design_review.md)
- [代码评审报告](review/code_review.md)
- [素材索引](context/_INDEX.md)
