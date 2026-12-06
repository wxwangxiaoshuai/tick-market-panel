# 素材索引 — 999

| 文件 | 类型 | 来源与原名 | 关键内容摘要 | 收集日期 | 派生自 |
|---|---|---|---|---|---|
| [CN_FUTURES_MASTER_PLAN.md](./CN_FUTURES_MASTER_PLAN.md) | md | 项目中国期货市场原生支持总纲（L3） | 定义了 F1-F7 路线图、架构红线、代码归一规则、夜盘 trading_date 归属、Parquet 存储契约与独立能力路由要求 | 2026-12-06 | — |

## 关键发现

- F1 属于 L3 原生一等公民基础设施，期货专属领域规则沉淀在 backend/app/futures/，核心热点文件只做最小显式分流接线
- 内部代码统一大写加交易所后缀（SHFE/DCE/CZCE/INE/GFEX/CFFEX），郑商所 3 位年月补齐为 4 位，888 为主力连续，999 为品种指数
- 期货分钟线 Parquet 分区键为期货交易日 trading_date（>=18:00 夜盘归属下一交易日，<06:00 凌晨归属当日或下一交易日），datetime 统一北京墙钟 naive datetime
- capabilities.py 新增 futures_instruments / futures_daily / futures_minute / futures_realtime 四个独立能力族，tf_tier=None，与 A 股路由完全并行且零回归

## 开放问题


