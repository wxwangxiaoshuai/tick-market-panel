# 999: 期货核心域模型、存储分区与能力路由

| 项 | 值 |
|---|---|
| Phase | done |
| Profile | standard |
| 优先级 | P0 |
| 负责人 | 汪小帅 |
| 目标日期 | 待填 |
| 涉及子系统 | backend/app/futures,backend/app/parquet.py,backend/app/repository.py,backend/app/data_providers/capabilities.py,backend/app/preferences.py,backend/app/api/settings.py |

## 一句话描述

构建中国期货 L3 原生支持的基础设施：期货领域模型（代码归一、夜盘时段、合约规格、换月复权）、Parquet/DuckDB 期货存储分区与 4 个独立能力路由族

## 背景

按 CN_FUTURES_MASTER_PLAN.md 启动中国期货原生支持第一阶段（F1），为后续三源数据接入（F2）、夜盘行情图表（F3）、多空策略监控（F4）及保证金账务/回测/模拟盘（F5-F7）奠定统一的数据契约与存储底座，确保 A 股零回归

## 关键决策

- **D1**：DuckDB 跨资产视图（`kline_daily_all` / `kline_enriched_all` / `kline_minute_all` / `instruments_all`）不混入期货，期货使用独立视图，防止 A 股全市场扫描误扫期货合约。
- **D2**：`CAPABILITY_REGISTRY` 新增 `market: "equity" | "futures"`；4 个期货能力 `tf_tier=None`、`default=""`，非法期货源回退 `""`（不回退 `"tickflow"`）；前端同步做 `tf_tier=null` 防崩溃与 `market !== 'futures'` 零回归保护。
- **D3**：`sessions.py` 交易日历采用可注入回调 + 工作日兜底，节前无夜盘按星期区分正常跨日间隔（周五 3 天、其余 1 天），覆盖周中单日法定休市。
- **D4**：郑商所 3 位年月在 `[ref_year - 3, ref_year + 6]` 十年窗口内唯一展开为 4 位。
- **D5**：期货单文件维表与换月表按总纲 3.2 落盘 `data/futures_instruments.parquet`、`data/futures_rollover.parquet`；F1 中 `kline_futures_daily_enriched` 暂不接 `EnrichedPublication` 世代号（延后至 F3）。

## 阶段产物

- 技术方案：[design/TECH_DESIGN.md](design/TECH_DESIGN.md)
- 方案评审：[review/design_review.md](review/design_review.md)（R1 修订后通过）
- 代码评审：[review/code_review.md](review/code_review.md)（R2 建议合并）

## 上下文索引

- [素材索引](context/_INDEX.md)
