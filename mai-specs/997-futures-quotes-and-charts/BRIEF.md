# 997: 期货夜盘实时行情、指标流水线与看盘视图

| 项 | 值 |
|---|---|
| Phase | done |
| Profile | standard |
| 优先级 | P1 |
| 负责人 | 汪小帅 |
| 目标日期 | 待填 |
| 涉及子系统 | backend/app/services/quote_service.py,backend/app/indicators/pipeline.py,backend/app/api/futures.py,backend/app/api/kline.py,backend/app/api/intraday.py,backend/app/api/events.py,frontend/src/lib/intraday-chart.ts,frontend/src/lib/api.ts,frontend/src/lib/queryKeys.ts,frontend/src/components/EChartsIntraday.tsx,frontend/src/components/EChartsCandlestick.tsx,frontend/src/pages/Watchlist.tsx |

## 一句话描述

构建中国期货夜盘/日盘实时行情轮询与增量刷新、期货指标流水线（结算价涨跌停与增仓计算）及看盘视图（期货行情列表/自选、动态夜盘分时轴与乘数均价线、K线持仓量副图与合约信息栏）

## 背景

按 CN_FUTURES_MASTER_PLAN.md 启动中国期货原生支持第三阶段（F3），在 F1 域模型/存储分区/能力路由与 F2 三源协同数据接入基础上，打通期货夜盘与日盘实时行情链路、期货 enriched 指标流水线以及前端期货看盘交互，严格遵守昨结算价基准、按手计量乘数均价、按 trading_date 夜盘归属与 A 股零回归红线

## 关键决策

- 看盘与自选入口复用现有行情列表/自选页，通过「资产类型」切换至「期货」（与股票 / ETF 并列），不新增一级侧边栏入口。
- 期货实时轮询采用三层去重订阅池（`当前聚焦 > 期货自选 > 主力报价层 888`，默认上限 120）叠加夜盘会话状态机阶梯收缩（23:00 / 01:00 按 `session_profile` 过滤，休盘自动挂起）。
- 分时图默认按 `session_profile` 预铺完整交易日空轴骨架，夜盘与日盘交界绘制淡虚线分隔，均价线严格按 `amount / (volume * multiplier)` 计算，缺字段置 `null` 不绘线。
- K 线副图新增「持仓量（OI 折线 + 日增仓柱状图）」；`888` 主连工具栏支持「不复权（默认）/ 价差复权 / 比率复权」切换（无换月表时提示并回退不复权）；合约信息栏包含昨结算价、涨跌停板价、持仓量、日增仓、主力映射、乘数、保证金率与距到期天数。

## 阶段产物

- 产品规格：[spec/PRD.md](spec/PRD.md)（有效需求来源）
- 交互原型：[spec/prototype/index.html](spec/prototype/index.html)（静态高保真原型）
- 技术方案：[design/TECH_DESIGN.md](design/TECH_DESIGN.md)（已评审通过）
- 供评审代码设计：[design/CODE_DESIGN.md](design/CODE_DESIGN.md)
- 图解审阅版：[design/TECH_DESIGN.html](design/TECH_DESIGN.html)
- 方案评审：[review/design_review.md](review/design_review.md)（二轮复评通过：首轮 3 项 P0 / 4 项 P1 / 2 项 P2 均已闭环）
- 代码评审：[review/code_review.md](review/code_review.md)（二轮复评通过：代码侧 1 项 P0 / 2 项 P1 / 3 项 P2 均已闭环）

## 上下文索引

- [素材索引](context/_INDEX.md)
