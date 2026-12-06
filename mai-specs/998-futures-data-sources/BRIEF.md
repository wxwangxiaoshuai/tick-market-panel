# 998: 期货三源协同（离线导入 / TqSdk 免费版 / AkShare）

| 项 | 值 |
|---|---|
| Phase | done |
| Profile | standard |
| 优先级 | P0 |
| 负责人 | 汪小帅 |
| 目标日期 | 待填 |
| 涉及子系统 | backend/app/futures/offline_import.py,backend/app/api/futures.py,backend/app/plugins/tqsdk,backend/app/plugins/akshare_futures,backend/app/services/kline_sync.py,frontend/src/pages/Settings.tsx,frontend/src/pages/settings |

## 一句话描述

构建期货三源协同数据接入能力：CSV/Parquet 离线历史导入器（inspect/apply + CLI + 前端入口）、天勤免费版（TqSdk）与 AkShare 期货数据源插件、kline_sync 期货同步接线及设置页期货能力矩阵分组展示

## 背景

按 CN_FUTURES_MASTER_PLAN.md 启动中国期货原生支持第二阶段（F2），在 F1 域模型、存储分区与独立能力路由底座之上，打通离线历史底座、TqSdk 免费版与 AkShare 三源协同接入，明确各源职责与免费版边界，禁止静默跨源回退，确保 A 股零回归

## 关键决策

- 期货分钟K采用原生多周期分区存储（`period={1m|5m|15m|30m|60m}/date=YYYY-MM-DD/part.parquet`，默认 `1m` 向后兼容读取 F1 旧路径）。
- 通用数据源插件 `plugin.yaml` 扩展可选 `credentials` 多字段表单 Schema 与先探后存接口，与既有单 Key 插件（`fuyao`/`tdxquant`）并存零回归。
- 天勤 `TqApi` 运行在独立 daemon 线程（`TqWorkerThread`）并在应用关闭时通过 `custom_sources.close_all()` 统一回收。
- 离线导入采用两阶段原子写入（Pass 1 全量校验阻断坏行，Pass 2 逐分区临时文件替换）并支持基于日K自动推导主连换月表（`confirm_days=2`，缺失持仓量降级成交量并告警）。

## 阶段产物

- 产品规格：[spec/PRD.md](spec/PRD.md)（有效需求来源）
- 交互原型：[spec/prototype/index.html](spec/prototype/index.html)（静态高保真原型）
- 技术方案：[design/TECH_DESIGN.md](design/TECH_DESIGN.md)（含代码设计附录 [design/CODE_DESIGN.md](design/CODE_DESIGN.md) 与审阅版 [design/TECH_DESIGN.html](design/TECH_DESIGN.html)）
- 方案评审：[review/design_review.md](review/design_review.md)（复评通过）
- 代码评审：[review/code_review.md](review/code_review.md)（第 2 轮复评通过，129 项 pytest / ruff / pnpm build 全绿）
- 体验评审：[review/ux_review.md](review/ux_review.md)（1440×900 + 390×844 浏览器实测通过，全部 P1/P2 清零）

## 上下文索引

- [素材索引](context/_INDEX.md)
