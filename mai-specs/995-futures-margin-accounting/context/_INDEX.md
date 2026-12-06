# 素材索引 — 995

| 文件 | 类型 | 来源与原名 | 关键内容摘要 | 收集日期 | 派生自 |
|---|---|---|---|---|---|
| [CN_FUTURES_MASTER_PLAN.md](./CN_FUTURES_MASTER_PLAN.md) | md | 项目中国期货市场原生支持总纲（L3） | 定义了 F1-F7 路线图、架构红线、双向今昨仓与逐日盯市账务口径契约及 F5 范围与 DoD | 2026-12-06 | — |

## 关键发现

- F5 为纯后端纯计算内核 backend/app/futures/accounting.py（无磁盘 I/O、无网络依赖），由后续 F6（期货回测）与 F7（期货模拟盘）共同复用，保证两套场景账务口径 100% 一致
- 持仓主键为 (symbol, side)（long / short），拆分 today_qty（今仓）与 yd_qty（昨仓）；默认净持仓语义支持反手先平后开、优先平昨以节省平今高手续费，同时底层与手动下单支持锁仓及显式 close_today / close_yesterday
- 所有合约乘数、price_tick、margin_ratio、fee_type、open_fee、close_fee、close_today_fee 均从 F1 的 futures_instruments 规格模型（backend/app/futures/specs.py）传入，严禁硬编码品种参数
- 盘后按 settlement_price 执行逐日盯市无负债结算（浮盈增可用、浮亏扣可用，次日重置盯市基准价并保留 open_avg_price）；结算价缺失时显式降级为 close 并打标 mark_basis="close_fallback"；同步输出盯市盈亏（当日盈亏）与逐笔浮盈（持仓盈亏）
- F5 严格限定在账务内核本身，不接具体回测循环（归 F6），不接模拟盘持久化与 API（归 F7）

## 开放问题

- 多合约同时持仓且账户触发强平（风险度超阈值）时，F5 内核是仅输出强平触发判定与风险度指标，还是需要提供指定平仓优先级（如按浮亏最大/保证金占用最大）的强平建议清单？留待技术设计阶段明确
- 保证金占用按成交价、结算价还是实时最新价计算（日内与盘后切换口径），以及平仓释放保证金按持仓均价还是盯市基准价扣减，留待技术设计阶段统一公式
