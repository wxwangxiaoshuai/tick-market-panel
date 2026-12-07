# 期货多空保证金回测引擎与前端适配（F6）技术方案评审报告

> Feature：`994-futures-backtest` | 评审对象：[TECH_DESIGN.md](../design/TECH_DESIGN.md)、[CODE_DESIGN.md](../design/CODE_DESIGN.md) | 需求依据：[PRD.md](../spec/PRD.md)（2026-12-06 修订版） | 首评日期：2026-12-06 | 复评日期：2026-12-06 | 最新结论：**通过**

[返回需求简报](../BRIEF.md) | [技术方案](../design/TECH_DESIGN.md) | [代码设计附录](../design/CODE_DESIGN.md)

---

## 0. 复评结论（第 2 轮 — 2026-12-06）

- **复评结论**：**通过**（首轮 2 项 P0 阻断、4 项 P1 重要缺口与 2 项 P2 建议已全部在 [TECH_DESIGN.md](../design/TECH_DESIGN.md) 与 [CODE_DESIGN.md](../design/CODE_DESIGN.md) 中逐项闭环，未引入新的架构风险或对 A 股路径的侵入）。
- **逐项复核记录**：

| 原问题编号 | 严重度 | 复核结果 | 修订落地位置与验证依据 |
| --- | --- | --- | --- |
| P0-1 | P0 | ✅ 已解决 | `TECH_DESIGN.md` §2.3.1(3)(6)、`CODE_DESIGN.md` `_build_mark_prices` / `_settle_and_record_day` / `run_daily`：已对齐 F5 `settle_day(trade_date=t, specs=..., prices=dict[str, SettlementPriceInput])` 签名并直接消费 `mark_basis` 与 `risk`；补齐多标的持仓 `mark_prices` 构造；`T+1` 开盘先复核风险度再记强平事件，`stop_on_liquidation` 全平后调用 `settle_day` 落账再终止。 |
| P0-2 | P0 | ✅ 已解决 | `TECH_DESIGN.md` D-04 & §2.3.1(1)(2)、`CODE_DESIGN.md` `PreparedFuturesData` / `generate_futures_signals` / `run_minute`：`PreparedFuturesData` 改为仅缓存未复权 `raw_signal_panel` + 原始 `rollover_df`，各子窗/WFO 折按 `trade_date <= window_end` 截断后现场复权；新增 `open_contract` 解决 `roll_close` 换月日开盘合约归属；分钟循环加载 `active_contracts_on_t \| held_position_symbols` 并集并明确顺延日缺行情 fail-closed。 |
| P1-1 | P1 | ✅ 已解决 | `TECH_DESIGN.md` D-03 & §2.1.3 & §2.3.2 & §2.3.5 & T5、`CODE_DESIGN.md` §3 & §5：`BacktestWorkerError` 与 `_BacktestJob`/`_finish_job` 新增 `missing_data` 且捕获 `FuturesMissingDataError` 不拼 traceback；同步入口 `POST /api/backtest/strategy/run`（`StrategyBacktestRequest`）同步补齐期货字段与 HTTP 400 结构化返回；前端 T5 纳入 `robustTask.ts` 与 `walkforwardTask.ts`。 |
| P1-2 | P1 | ✅ 已解决 | `TECH_DESIGN.md` §2.3.1(2)、`CODE_DESIGN.md` `generate_futures_signals`：明确支持 `polars_expr`/`python_history_legacy`/`composite`/`minute_filter`（`matrix_native` 显式报错），完整复用 F4 衍生指标、基础过滤与 `effective_scoring`，并锁定 `target_position` 脱节后的事件驱动语义。 |
| P1-3 | P1 | ✅ 已解决 | `TECH_DESIGN.md` §2.3.3、`CODE_DESIGN.md` §1.2(6) & `run_minute`：分钟覆盖预检改为外层按 `trading_date` 单日一次轻量扫描（2500 次 IO 降至 250 次）；补充 `run_minute()` 骨架，显式锁定 `trade_date=t`（`trading_date`）与 `minute_filter` 主连 `symbol` 对齐规则。 |
| P1-4 | P1 | ✅ 已解决 | `TECH_DESIGN.md` §2.1.3 & §2.3.4、`CODE_DESIGN.md` §3 & Review 重点 3：`_make_job_key` / `_make_opt_job_key` / `_make_wf_job_key` 在期货态纳入 `_futures_metadata_fingerprint(data_dir)`（维表、换月表 `(mtime_ns, size)` 及 `preferences` 覆盖摘要）。 |
| P2-1 | P2 | ✅ 已解决 | `CODE_DESIGN.md` `_merge_date_ranges`：改按 `trading_dates` 下标连续性合并，消除非连续工作日误合并。 |
| P2-2 | P2 | ✅ 已解决 | `TECH_DESIGN.md` §2.3.2 & §2.3.4、`CODE_DESIGN.md` Review 重点 3：`_run_futures` 显式拦截 `entry_fill == "open_t"`，`optimizer_trial` 保留轻量 `futures_metrics` 并明确 K 段聚合规则。 |
| P2-3 | P2 | ⏳ 延后/按需 | 业务测试计划 `test/TEST_PLAN.md` 缺口不阻塞进入实施，由编排者按需在实施前后安排 `my-create-test-plan`。 |

---

## 1. 首轮评审结论与依据（历史记录保留）

- **评审结论**：**需要修改**（存在 **2 项 P0 阻断问题** 与 **4 项 P1 重要缺口**，需在修订方案并复评后再进入实施）。
- **核心肯定（保持现状）**：
  - 独立撮合器 `backend/app/backtest/futures_simulator.py` 物理隔离 A 股 `LegacySimulator`（D-01），复用 F5 `FuturesAccount` 账务内核，完全符合 BR-01 / BR-05 与零回归红线；
  - `StrategyBacktestConfig` 采用扁平可选字段扩展（D-02）、用轻量 `PreparedFuturesData` 替代强行适配 Tivelo `MarketDataMatrix`（D-04）、前端拆出 `FuturesBacktestConfigSection` 与 `FuturesMetricsAndDiagnostics`（D-06）均为合理的 MVP 减法决策，复杂度控制得当。
- **阻断依据**：对照真实源码（`accounting.py`、`rollover.py`、`repository.py`、`worker.py`、`api/backtest.py`、`strategy/engine.py`、`robustTask.ts`、`walkforwardTask.ts`）核验后，发现 F5 账务调用契约与多标的盯市价传参失配、主连后复权存在未来函数泄漏与 `roll_close`/顺延移仓语义冲突、`missing_data` 跨进程透传链路在 Worker/API/前端优化与 WFO 任务存储存在断点，以及信号层与分钟回放的关键执行规则缺失。
- **本次审查重点与未覆盖范围**：
  - **重点**：F5 账务内核对接、换月/复权防未来函数、多标的与分钟级边界、Worker/API/前端错误透传、优化/WFO 缓存隔离；
  - **未覆盖**：静态原型 [spec/prototype/index.html](../spec/prototype/index.html) 的逐像素视觉细节（留待 UI/UX 审查与实现验收阶段核验）。

---

## 2. 关键发现（按优先级排序）

### P0（阻断 — 必须修正后复评）

#### [P0-1] F5 `FuturesAccount` 对接契约失配与多标的 `mark_prices` / 强平状态机边界缺失
- **证据**：
  - `TECH_DESIGN.md:231` 写作 `account.settle_day(trade_date=t, settlement_prices=..., specs=...)` 并在外层手写 `settlement_price` 降级判断，随后再调用 `account.assess_risk(...)`；但真实 F5 实现 [`accounting.py:1656-1754`](../../../backend/app/futures/accounting.py#L1656-L1754) 的签名是 `settle_day(*, trade_date, specs=None, prices: Mapping[str, SettlementPriceInput] | None = None) -> DailySettlementResult`，参数名为 `prices` 且由 F5 内部完成 `settlement_price -> close` 降级并返回 `mark_basis` 与 `risk`。
  - [`accounting.py:992-997`](../../../backend/app/futures/accounting.py#L992-L997) 在 `apply_order` 变更前强制调用 `_resolve_held_specs_and_marks(..., allow_stale_mark=False)`，要求 `mark_prices` **覆盖账户当前全部持仓合约**，缺失任一持仓合约盯市价会直接 `raise ValueError`。`CODE_DESIGN.md` §1.3 未说明多标的持仓下各阶段（开盘/盘中止损/收盘/分钟）传给 `apply_order` 的 `mark_prices` 与 `specs` 如何构造。
  - `CODE_DESIGN.md:409-426` 在 `pending_force_close` 分支中无条件执行 `day_events.append("forced_liquidation")`，未处理 `T+1` 开盘跳空有利导致风险度已回落（[`accounting.py:1505`](../../../backend/app/futures/accounting.py#L1505) `plan_force_liquidation` 返回 `[]`）的情形；同时 `stop_on_liquidation` 全平后直接 `break`，未对 `T` 日调用 `settle_day` 落账 `realized_mtm_pnl_today` 与 `fees_today`。
- **触发条件与影响**：
  - 直接按方案实现会导致 `settle_day` 报 `TypeError`；多标的期货回测在任意盘中/开收盘下单时因未传齐其他持仓合约 `mark_prices` 直接崩溃；强平事件计数与爆仓日结算快照失真。
- **可执行修正**：
  1. 明确 `_settle_and_record_day` 直接构造 `prices={sym: SettlementPriceInput(settlement_price=..., close=...)}` 调用 `account.settle_day(trade_date=t, specs=prepared.specs, prices=prices)`，直接消费返回的 `DailySettlementResult.mark_basis`（统计 `close_fallback_days`）与 `.risk`，不在外围重写第二套降级逻辑；
  2. 明确统一辅助方法 `_build_mark_prices(account, prepared, t, price_field, override_price=...)`：每次 `apply_order` 均传入当前所有持仓合约的同阶段 raw 价（日线用当日 `open`/`close`，盘中止损时对目标合约用止损价、其他持仓合约用当日 `open` 或已知参考价，分钟级用当前分钟最新价且允许对暂未开盘合约显式 `allow_stale_mark=True`）；
  3. 明确 `T+1` 开盘强平前先以 `T+1` 开盘价评估 `assess_risk`：若已回落至安全线则清除 `pending_force_close` 且不记强平事件（或明确 `stop_on_liquidation` 是否也在 `T+1` 开盘复核风险度）；`stop_on_liquidation` 全平后执行一次 `settle_day(trade_date=t, ...)` 再记录终态快照并 `break`。

#### [P0-2] `888` 主连后复权存在未来函数泄漏，且换月排程在 `roll_close` 与封板顺延场景存在语义/数据冲突
- **证据**：
  - 真实 [`rollover.py:247-273`](../../../backend/app/futures/rollover.py#L247-L273) 的 `apply_rollover_adjustment` 会累加 `rollover_df` 中**所有 `trade_date > row.date`** 的 `roll_gap` / `roll_ratio`。`CODE_DESIGN.md:161, 269-271` 直接传入全量 `repo.get_futures_rollover()`，未按 `trade_date <= config.end` 截断；且 `CODE_DESIGN.md:652` 在优化/WFO 中让所有子窗口共享全区间 `[cfg.start, cfg.end]` 预复权的 `signal_panel`。
  - `CODE_DESIGN.md:185-192` 在换月日 `d` 直接将 `active_contract[(sym, d)]` 设为 `ev.to_symbol`。若用户配置 `roll_timing="roll_close"` 且 `entry_fill="open_t+1"`，则 `d` 日开盘信号会下到新合约 `to_symbol`，而旧持仓直到收盘才从 `from_symbol` 移仓至 `to_symbol`，导致同日开盘新仓与收盘移仓合约割裂。
  - `CODE_DESIGN.md:189` 仅将换月日 `d` 当天加入 `required_contract_dates[ev.from_symbol]`。若换月日旧腿跌停封板触发 `pending_rollovers` 顺延至 `d+1`（FR-04），`d+1` 日若旧合约缺少日K或分钟K（且分钟循环 `TECH_DESIGN.md:255` 仅加载 `active_contracts_on_t`），次日撮合与 `settle_day` 会直接找不到旧合约行情而报错。
- **触发条件与影响**：
  - 数据库存在 `> config.end` 的换月记录，或运行 WFO 多折检验时，未来换月价差/比率会反向修改历史复权价格水平，直接破坏 **AC-01 未来数据扰动不变性** 与 WFO 样本外隔离；
  - `roll_close` + `open_t+1` 或换月日封板顺延场景会出现错误合约下单或运行期崩溃。
- **可执行修正**：
  1. 信号层复权前严格过滤 `rollover_df.filter(pl.col("trade_date") <= window_end)`；`PreparedFuturesData` 仅缓存未复权的原始信号面板 + 原始 `rollover_df`，在各 WFO 折 / 优化子窗口按 `<= sub_end` 截断 `rollover_df` 后执行复权与信号计算（数据在内存中，单次耗时毫秒级）；
  2. 明确换月日 `d` 在 `roll_timing == "roll_close"` 时的开盘活跃合约归属（开盘仍按 `from_symbol` 交易、收盘统一随旧仓移至 `to_symbol`；或仅在 `roll_open` 后切至 `to_symbol`）；
  3. 分钟循环加载 `repo.get_futures_minute(trading_date=t, symbols=...)` 时，必须取 `active_contracts_on_t | held_position_symbols` 的并集；明确 `pending_rollovers` 顺延日若旧合约无行情（如退市/缺失）的 fail-closed 或降级边界。

---

### P1（重要 — 需补充或修正设计）

#### [P1-1] `missing_data` 跨进程透传链路在 Worker、API 与前端优化/WFO 任务存储存在 3 处断点
- **证据**：
  - `worker.py`: [`worker.py:26-31, 377-384, 522-529`](../../../backend/app/backtest/worker.py#L26-L31) 的 `BacktestWorkerError` 仅携带 `message` 与 `code`，且普通异常会拼接完整 `traceback`；
  - `api/backtest.py`: [`api/backtest.py:620-630, 875-876, 889-890, 1266-1267, 1276-1277`](../../../backend/app/api/backtest.py#L1266-L1277) 中 `_BacktestJob` 与 `_finish_job` 没有 `missing_data` 字段，优化与 WFO 的 `job.error` 分支只发 `{"message": job.error}`；同时仓库存在同步入口 [`api/backtest.py:420-485`](../../../backend/app/api/backtest.py#L420-L485)，其请求模型未列在变更清单中，且未处理 `result["missing_data"] -> HTTP 400`；
  - 前端：`TECH_DESIGN.md` §2.3.5 与 T5 仅修改 `backtestTask.ts`，遗漏了稳健优化与 WFO 实际使用的 [`frontend/src/lib/robustTask.ts`](../../../frontend/src/lib/robustTask.ts#L79-L100) 和 [`frontend/src/lib/walkforwardTask.ts`](../../../frontend/src/lib/walkforwardTask.ts#L48-L69)（均无 `missingData` 字段、无期货参数透传、无 HTTP 400 probe）。
- **影响**：优化与 WFO 触发 fail-closed 缺数时，前端无法收到结构化 `missing_data`（AC-08 / AC-11 不闭环），反而展示带 Python traceback 的纯文本报错；传 `mode="full"` 返回 HTTP 400 时 `EventSource` 会误判为连接断开并重试。
- **可执行修正**：
  1. 在 `BacktestWorkerError` 增加 `missing_data: dict | None = None`，`worker.py` 捕获 `FuturesMissingDataError` 时设置 `code="FUTURES_MISSING_DATA"` 且不拼 traceback；
  2. `_BacktestJob` / `_finish_job` 增加 `missing_data: dict | None = None`，SSE `job.error` 与 `job.result` 两条分支统一透出 `missing_data`；同步接口 `/strategy`（`api/backtest.py:420`）同步补充期货参数并在 `missing_data` 非空时返回 HTTP 400；
  3. 将 `robustTask.ts` 与 `walkforwardTask.ts` 纳入 T5，补齐期货参数透传、`missingData` 状态及 HTTP 400 pre-flight probe。

#### [P1-2] 信号层与 F4 策略引擎（多后端、基础过滤、评分与 `target_position` 脱节语义）对接缺口
- **证据**：
  - `CODE_DESIGN.md:269-271` 仅以 `_load_and_adjust_signal_panel(...)` 一行带过，未给出如何执行 F4 策略的 `filter_fn` / `filter_history_fn` / `composite` / `matrix_native`、如何复用 `build_futures_basic_filter_expr` / `attach_futures_derived_metrics` / 指标管线与 `scoring` 排序（[`strategy/engine.py:1272-1496`](../../../backend/app/strategy/engine.py#L1272-L1496)）。
  - 对 `target_position` 策略（经 `derive_four_way_from_target_position` 转为四向信号），未定义因涨跌停/保证金不足/强平导致实盘持仓与 `target_position` 脱节后，后续交易日是否保持空仓（纯事件驱动）还是按目标仓位补单。
- **影响**：实现时极易重写第二套简化过滤/指标逻辑，违反 `CONTRIBUTING.md` §5.3（历史策略结果与回测交易记录必须使用同一候选集与排序方向），或在多标的 `max_positions` 受限时排序漂移。
- **可执行修正**：在 `CODE_DESIGN.md` 补充信号层执行契约：明确支持的 `execution_backend` 集合（不支持的后端如 `matrix_native` 如何降级或明确报错）、复用的指标与 `build_futures_basic_filter_expr` / `effective_scoring` 调用链，以及 `target_position` 转换为四向事件信号后的脱节行为（保持事件驱动，不隐式补单）。

#### [P1-3] 分钟级回测（`run_minute`）存在预检性能隐患与 2 处核心契约未定义
- **证据**：
  - `CODE_DESIGN.md:241-254` 的分钟预检按 `for contract in ...: for td in ...: repo.get_futures_minute(trading_date=td, symbols=[contract])` 嵌套循环，10 品种 × 250 交易日会打开扫描 Parquet **2500 次**，而 [`repository.py:3536-3634`](../../../backend/app/repository.py#L3536-L3634) 的分区是按 `date=YYYY-MM-DD/part.parquet` 存放全市场合约的；
  - `TECH_DESIGN.md:255-258` 与 `CODE_DESIGN.md` 未给出 `run_minute()` 骨架，遗漏两个极易踩坑的不变量：
    1. **夜盘 `trade_date` 传递**：跨零点夜盘（如 21:00 属于前一日自然日）调用 `account.apply_order(..., trade_date=...)` 必须严格传 **`trading_date`**（`t`），若误传 `bar.datetime.date()` 会立即触发 F5 `STALE_TRADE_DATE`；
    2. **主连 `minute_filter` 的 `symbol` 对齐**：策略 `filter_minute_history_fn(history, params, daily=...)` 的 `daily` 窗口中 `symbol` 为 `888` 主连，而 `kline_futures_minute` 中真实合约 `symbol` 为交割合约（如 `RB2605.SHFE`），两者未约定如何对齐。
- **影响**：分钟预检明显拖慢启动（违反 NFR-02）；夜盘下单可能触发状态机拒单；主连分钟策略可能因 `symbol` 不匹配产生零信号。
- **可执行修正**：
  1. 分钟覆盖预检改为外层按 `trading_date` 遍历，单日一次轻量扫描（仅读 `symbol` 列去重）校验当日所有必需合约，IO 次数降低一个数量级；
  2. 在 `CODE_DESIGN.md` 补齐 `run_minute()` 核心循环骨架，显式写死 `trade_date=t`（`trading_date`）、分钟内 `roll_open`/`roll_close` 锚点、以及 `minute_filter` 主连与真实合约的 `symbol` 对齐规则。

#### [P1-4] API 任务缓存键 `_make_job_key` / `_make_opt_job_key` / `_make_wf_job_key` 未纳入规格与换月表版本指纹
- **证据**：
  - `TECH_DESIGN.md:268` 与 `CODE_DESIGN.md:653` 仅在 worker 内的 `PreparedFuturesData.cache_fingerprint` 纳入了 `futures_instruments.parquet` 和 `futures_rollover.parquet` 的 `(mtime_ns, size)`；
  - 但 [`api/backtest.py:578-595, 653-680`](../../../backend/app/api/backtest.py#L578-L595) 的 `_running_jobs` 在 `_JOB_TTL` 内直接按 `job_key` 返回已完成任务，根本不启动 worker。`CODE_DESIGN.md:607-608` 仅把请求参数拼入 `job_key`，未包含数据/规格版本指纹。
- **影响**：用户在设置页修改合约保证金率/手续费覆盖或重新导入 `futures_rollover.parquet` 后，在 `_JOB_TTL` 内以相同参数重跑回测/优化/WFO，会直接读到旧缓存结果，违反 **BR-09 / R-05 / AC-10**。
- **可执行修正**：在 `api/backtest.py` 增加轻量函数 `_futures_metadata_fingerprint(data_dir)`（含 `futures_instruments.parquet`、`futures_rollover.parquet` 的 `(mtime_ns, size)` 及 preferences 期货覆盖配置哈希），在 `asset_type == "futures"` 时拼入 `_make_job_key`、`_make_opt_job_key` 和 `_make_wf_job_key`。

---

### P2（建议 — 收益明确的小幅修正）

#### [P2-1] `_merge_date_ranges` 按自然日差 `<= 3` 合并会误报连续缺失
- **证据**：`CODE_DESIGN.md:112` 使用 `if (cur - prev).days <= 3: prev = cur`。若某合约仅周二与周五缺失（周三、周四数据完整），`(周五 - 周二).days == 3` 会被错误合并为 `周二 ~ 周五`。
- **可执行修正**：传入 `trading_dates` 索引映射，按交易日下标 `idx_cur == idx_prev + 1` 合并连续区间，精确无误且不增加复杂度。

#### [P2-2] `optimizer_trial` 结果裁剪与 `entry_fill="open_t"` 边界明确
- **证据**：[`optimizer.py:262`](../../../backend/app/backtest/optimizer.py#L262) 与 [`robust_optimizer.py:257`](../../../backend/app/backtest/robust_optimizer.py#L257) 使用 `BacktestResultPolicy.optimizer_trial(cfg.objective)`；[`strategy.py:652-685`](../../../backend/app/backtest/strategy.py#L652-L685) 的 `matching` 支持 `"open_t"`。
- **可执行修正**：
  1. 明确 `_run_futures` 在 `optimizer_trial` 策略下可省略 `trades`/`equity_curve` 列表，但始终保留轻量的 `futures_metrics` 字典，并明确稳健优化 K 段聚合规则（`max_risk_ratio` 取 `max`、`rollover_cost`/`forced_liquidation_count` 取 `sum`、`liquidated` 取 `any`）；
  2. 在 `_run_futures` 显式拦截 `entry_fill == "open_t"`（期货日线仅支持 `open_t+1` / `close_t`）。

#### [P2-3] 业务测试计划缺口提示
- **现状**：`TECH_DESIGN.md:342` 已如实说明当前未生成 `test/TEST_PLAN.md`。本次涉及多空保证金撮合、夜盘跨零点分钟回放、跨进程 SSE `missing_data` 诊断面板以及优化/WFO 期货模式，建议在设计修订复评通过后，由编排者按需调用 `my-create-test-plan` 补齐 AC-01~AC-12 的端到端与 UI 业务验收用例。

---

## 3. 范围收敛建议（必改 / 可删减 / 保持现状）

| 分类 | 具体事项 | 依据 |
| --- | --- | --- |
| **本次必须补齐** | 修正 P0-1（F5 `settle_day` 签名、多标的 `mark_prices`、强平复核与爆仓结算）、P0-2（`rollover_df <= window_end` 截断、`roll_close` 开盘合约归属、顺延移仓持仓行情加载）、P1-1（Worker/`_BacktestJob`/同步入口/`robustTask.ts`/`walkforwardTask.ts` 透传）、P1-2（F4 信号层对接契约）、P1-3（分钟预检按日聚合 + `run_minute` 骨架与 `trade_date` 约束）、P1-4（`job_key` 纳入期货维表/换月表指纹） | 均有真实代码证据，直接影响正确性、防未来函数或 AC 闭环 |
| **可以删除或延后** | 无明显过度设计；`TECH_DESIGN.md` 已通过单模块 `futures_simulator.py`、扁平配置字段和 `PreparedFuturesData` 完成了合理的 MVP 瘦身 | 无需额外删减功能范围 |
| **保持现状** | D-01~D-06 的总体架构选型、A 股 `LegacySimulator` 物理隔离、前端双子组件拆分与 `StrategyNavChart` 增量扩展 | 架构清晰，改动范围可控 |

---

## 4. 待验证事项（实施前/实施中核实）

1. **同步入口 `/api/backtest/strategy` 调用方核对**：确认前端或 MCP/Open API 是否有调用 `POST /api/backtest/strategy` 跑期货回测，若有则确保同步返回 HTTP 400 + `missing_data` 结构一致。
2. **F4 现有期货策略清单核对**：在补充 P1-2 信号层设计时，核对仓库现有期货策略使用的 `execution_backend` 与 `target_position` / 四向信号形态，确保零遗漏。
