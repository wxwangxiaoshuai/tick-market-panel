# 996: 期货多空策略引擎与盘中监控告警

| 项 | 值 |
|---|---|
| Phase | done |
| Profile | standard |
| 优先级 | P1 |
| 负责人 | 汪小帅 |
| 目标日期 | 待填 |
| 涉及子系统 | backend/app/strategy/engine.py,backend/app/strategy/config.py,backend/app/strategy/monitor.py,backend/app/strategy/monitor_rules.py,backend/app/strategy/intraday_signals.py,backend/app/services/notify_adapter.py,backend/app/services/alert_store.py,backend/app/api/strategy.py,backend/app/api/monitor_rules.py,backend/app/api/alerts.py,frontend/src/lib/api.ts,frontend/src/lib/queryKeys.ts,frontend/src/pages/Screener.tsx |

## 一句话描述

扩展策略引擎支持向后兼容的期货多空信号契约与期货专属基础过滤，并打通期货盘中/夜盘多空信号监控、涨跌停与持仓量异动及合约临近到期/换月提醒（复用现有去重冷却与飞书/企微/系统通知链路）

## 背景

按 CN_FUTURES_MASTER_PLAN.md 启动中国期货原生支持第四阶段（F4），在 F1 域模型/存储分区/能力路由、F2 三源协同与 F3 期货夜盘实时行情/指标流水线/看盘视图基础上，构建期货多空策略执行与盘中/夜盘监控告警能力，严格遵守零品种硬编码、昨结算价涨跌停、按手计量与 A 股存量策略零回归红线

## 关键决策

- 策略筛选页（`Screener.tsx`）切到「期货」后提供「策略筛选 | 行情列表」二级切换，默认进入「策略筛选」（展示期货策略卡片与带开多/开空/平多/平空方向标签的结果表），切「行情列表」保留 F3 完整报价能力。
- 期货策略针对 `888` 主连合约默认采用「价差复权（`back_diff`）」生成信号，支持策略级切换（不复权 `raw` / 价差复权 `back_diff` / 比率复权 `back_ratio`）；缺失 `futures_rollover` 换月表时自动降级为不复权并在结果区显式提示。
- 合约临近到期（默认提前 10 自然日）与主力换月提醒统一纳入监控规则引擎（新增 `futures_lifecycle` 规则类型），作用域支持指定合约、期货自选与全部主力合约。
- 期货监控的每日去重与策略信号状态遵循业内通用口径，按期货交易日（`trading_date`）归属（跨零点夜盘 21:00–02:30 与次日日盘合并为同一交易日）；短周期 `cooldown_seconds` 按实际流逝秒数计算。

## 阶段产物

- 产品规格：[spec/PRD.md](spec/PRD.md)（有效需求来源）
- 交互原型：[spec/prototype/index.html](spec/prototype/index.html)（静态高保真原型）
- 技术方案：[design/TECH_DESIGN.md](design/TECH_DESIGN.md)（复评通过 · [HTML 审阅版](design/TECH_DESIGN.html) · [供评审代码附录](design/CODE_DESIGN.md)）
- 方案评审：[review/design_review.md](review/design_review.md)（第 2 轮复评：通过，首轮 1 P0 / 2 P1 / 1 P2 已全部闭环）
- 代码评审：[review/code_review.md](review/code_review.md)（第 2 轮复评：建议合并，首轮 6 P1 / 5 P2 已全部闭环）

## 上下文索引

- [素材索引](context/_INDEX.md)
