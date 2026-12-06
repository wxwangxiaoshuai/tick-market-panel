# 素材索引 — 998

| 文件 | 类型 | 来源与原名 | 关键内容摘要 | 收集日期 | 派生自 |
|---|---|---|---|---|---|
| [CN_FUTURES_MASTER_PLAN.md](./CN_FUTURES_MASTER_PLAN.md) | md | 项目中国期货市场原生支持总纲（L3） | 定义了 F1-F7 路线图、架构红线、F2 三源协同范围（离线导入 / TqSdk 免费版 / AkShare）、数据边界映射与禁止静默跨源回退契约 | 2026-12-06 | — |

## 关键发现

- 前置依赖 F1（999-futures-foundation）已完成：backend/app/futures/{symbols,sessions,specs,rollover}.py、期货 Parquet/DuckDB 分区与 4 个独立能力族（futures_instruments / futures_daily / futures_minute / futures_realtime）已就绪
- F2 三源职责清晰：离线导入器负责深历史日K/分钟K/换月表幂等落盘；TqSdk 免费版负责主合约维表、实时快照、近期分钟K/日K（独立线程隔离 TqApi、先探后存、软失败）；AkShare 负责免费日K/主连日K/结算价/持仓量与维表补齐
- 外部标的代码映射（TqSdk SHFE.rb2610 / KQ.m@SHFE.rb、AkShare RB0 / rb2610、离线 CSV/Parquet）只能在数据源插件或离线导入器边界完成，内部统一大写+交易所后缀与郑商所 4 位年月
- 严禁 Provider 内部静默跨源回退；选定源失败、缺权限或超免费版历史深度时必须显式报错或降级提示
- F2 不包含盘中持续轮询与 K 线/分时图表改造（归 F3），也不包含策略/回测/模拟盘改造

## 开放问题

- 离线导入器（CSV/Parquet）需要首批支持哪些常见第三方导出格式预设（如通达信、文华、TqSdk/AkShare 导出）以及自定义列映射交互形态？
- 主连换月表在缺失外部换月文件时，基于日K成交量/持仓量自动推导主力切换的默认判定规则（如连续 N 日双指标同时超越、防回切）如何约定？
- 天勤免费版（TqSdk）快期账号凭据的本地安全存储形态与设置页探测交互（先探后存、脱敏回显、清空凭据）的预期体验是什么？
