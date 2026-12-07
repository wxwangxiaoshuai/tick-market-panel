# 期货多空保证金回测引擎与前端适配（F6）代码审查报告

> Feature：`994-futures-backtest` | 有效需求来源：[PRD.md](../spec/PRD.md)（2026-12-06 修订版） | 设计依据：[TECH_DESIGN.md](../design/TECH_DESIGN.md)、[design_review.md](design_review.md) | 审查日期：2026-12-07（复评 Round 2） | 结论：**有条件合并（无代码/开发测试阻塞）**

[返回需求简报](../BRIEF.md) | [产品规格](../spec/PRD.md) | [技术方案](../design/TECH_DESIGN.md)

---

## 1. 总体结论

- **合并建议**：**有条件合并（Conditional merge — 所有 P1/P2 代码阻塞与开发测试缺口均已修复并实测复核通过）**
- **依据（Round 2 复评）**：
  - 首轮审查发现的全部 **4 项 P1 缺陷**（`P1-1` `_run_futures` 风控参数与负数 `stop_loss` 契约失配、`P1-2` 运行期 `FuturesMissingDataError` 残缺字典致前端崩溃、`P1-3` `run_minute()` 多标的盯市价/跨时段早成/跨日 `target_position` 漏平仓、`P1-4` `roll_close` 遇他标的顺延移仓提前换月）以及 **2 项 P2 建议**（`P2-1` 删除 `strategy.py` 不可达死代码、`P2-2` 修正 `/settings?tab=data-sources` 深链）均已在源码中完成最小精确修复，并逐项补齐回归测试复核通过。
  - 开发测试缺口全部补齐：新增 11 项后端回归与 API/Worker 跨进程端到端测试（合计 **27/27 passed**），含 `POST /api/backtest/strategy/run` 与 3 个 SSE 流式端点的 `mode="full"` HTTP 400 与真实子进程 `missing_data` 透传验证、`minute_fill=True` 夜盘 21:00 `roll_open` 与盘中分钟止损、`target_position` 跨日平仓、夜盘+日盘混合标的隔离、`T+1` 开盘强平封板顺延与跳空回落免强平。
  - 前端组件单测扩展至 **6/6 passed**（含残缺 `missing_data` 防崩溃渲染与 `/settings?tab=data-sources` 断言），`pnpm build`（6.78s）、后端 `ruff check`（0 告警）、A 股/ETF 回归集（48 passed, 6 skipped）与 `git diff --check` 均通过。
  - **唯一剩余条件**：前端回测页暗/亮色及窄屏（≤1024px）实机视觉与交互验收（AC-11 / NFR-04）尚未在真实浏览器运行核验，建议合并前或合入后在本地联调环境做一次实机走查。

---

## 2. 范围与证据

### 2.1 比较基线与变更范围

- **分支与 HEAD**：`feat/futures-support` @ `abdc996267205685c2d7adf1d3b2c7f37fd2a4d5`（`feat(futures): implement F5 futures margin accounting kernel`）
- **变更归属**：全部为当前工作区未暂存修改（19 文件，+1264 / -105 行）+ 未跟踪新增文件（7 个代码/测试文件 + `mai-specs/994-futures-backtest/` 规格目录）；staged 为空。
- **核心受审文件指纹（SHA-256 前 12 位）**：

| 文件 | 指纹 | 变更类型 |
| --- | --- | --- |
| `backend/app/backtest/futures_simulator.py` | `2d76e4a95dd3`（R1: `6f0ddfe458fc`） | 新增（修复 P1-1~P1-4） |
| `backend/app/backtest/strategy.py` | `c05c809a8ffc`（R1: `278fb957558e`） | 修改（修复 P1-1、P2-1） |
| `backend/app/backtest/engine.py` | `e6d8d2983fcc` | 修改 |
| `backend/app/backtest/worker.py` | `6800fa82d529` | 修改 |
| `backend/app/backtest/optimizer.py` | `a4e6b14f709f` | 修改 |
| `backend/app/backtest/robust_optimizer.py` | `88b50477b31e` | 修改 |
| `backend/app/backtest/walkforward.py` | `6e6a1291eb6f` | 修改 |
| `backend/app/backtest/candidates.py` | `32d5e9a299c1` | 修改 |
| `backend/app/api/backtest.py` | `9718c5f89775` | 修改 |
| `frontend/src/lib/api.ts` | `a5fac23ea573` | 修改 |
| `frontend/src/lib/backtestTask.ts` | `3d3dda689f03` | 修改 |
| `frontend/src/lib/robustTask.ts` | `6edc4d25ff6e` | 修改 |
| `frontend/src/lib/walkforwardTask.ts` | `6adec9c346a7` | 修改 |
| `frontend/src/pages/backtest/components/FuturesBacktestConfigSection.tsx` | `8e9c82d76062` | 新增 |
| `frontend/src/pages/backtest/components/FuturesMetricsAndDiagnostics.tsx` | `a265f6feeb00`（R1: `71f50716ffad`） | 新增（修复 P1-2、P2-2） |
| `frontend/src/pages/backtest/components/FuturesMetricsAndDiagnostics.test.tsx` | `68c9dba0ee9d` | 新增（更新并补测 P1-2、P2-2） |
| `backend/tests/test_futures_backtest.py` | `f99b8739c428` | 新增（补测 P1-1、P1-2、P1-4、AC-06） |
| `backend/tests/test_futures_backtest_minute.py` | `f813f6837b51` | 新增（补测 P1-3、AC-09 `minute_fill`） |
| `backend/tests/test_futures_backtest_api.py` | `20def496c1e8` | 新增（补测 API/Worker E2E 与 `job_key`） |
| `frontend/src/pages/backtest/StrategyBacktest.tsx` | `fa2399fca141` | 修改 |
| `frontend/src/pages/backtest/StrategyOptimizer.tsx` | `abe305583a2d` | 修改 |
| `frontend/src/pages/backtest/StrategyWalkForward.tsx` | `99ee5b74ea4e` | 修改 |
| `frontend/src/pages/backtest/charts/StrategyNavChart.tsx` | `4d36477e9786` | 修改 |

### 2.2 已执行验证记录（Round 2 复评）

| 检查项 | 命令（工作目录） | 退出码 | 结果与观察 |
| --- | --- | --- | --- |
| 期货回测全量单测 + API/Worker E2E | `uv run pytest tests/test_futures_backtest.py tests/test_futures_backtest_minute.py tests/test_futures_optimize_wfo.py tests/test_futures_backtest_api.py -v`（`backend`） | `0` | **27 passed** in 7.18s（较 R1 新增 11 项回归与跨进程 API/Worker 测试） |
| A 股/ETF 回测回归集 | `uv run pytest tests/test_backtest_etf.py tests/test_backtest_stream_date_guard.py tests/test_backtest_stream_force.py tests/test_backtest_job_admission.py tests/test_backtest_stats_json_safe.py -q`（`backend`） | `0` | **48 passed, 6 skipped** in 2.68s（R1 全量套件 643/644 通过，1 项为历史 `evidence.py` Windows 竞态） |
| 后端 Ruff 静态检查 | `uv run ruff check app/backtest/futures_simulator.py tests/test_futures_backtest.py tests/test_futures_backtest_minute.py tests/test_futures_optimize_wfo.py tests/test_futures_backtest_api.py`（`backend`） | `0` | **All checks passed!**（0 告警） |
| 前端组件单测 | `pnpm vitest run src/pages/backtest/components/FuturesMetricsAndDiagnostics.test.tsx`（`frontend`） | `0` | **6 passed** in 758ms（含残缺 `missing_data` 与 `/settings?tab=data-sources` 断言） |
| 前端生产构建 | `pnpm build`（`frontend`） | `0` | `tsc -b && vite build` 成功（6.78s） |
| Diff 格式检查 | `git diff --check`（仓库根） | `0` | 无行尾空白或冲突标记 |

### 2.3 验收标准（AC-01 ~ AC-12）覆盖矩阵

| AC | 核心内容 | 实现定位 | 证据状态 | 缺口/问题 |
| --- | --- | --- | --- | --- |
| AC-01 | 信号/撮合分离与未来数据扰动不变性 | `futures_simulator.py:665-819, 2226-2443` | ✅ 已执行通过（`test_ac01`） | — |
| AC-02 | 换月双边成本与同日信号三分支合并 | `futures_simulator.py:1354-1710` | ✅ 已执行通过（`test_ac02` + `test_p1_4`） | 已闭合（P1-4 已修复并回归验证） |
| AC-03 | 具体交割合约不换月与到期强平 | `futures_simulator.py:2035-2112` | ✅ 已执行通过（`test_ac03`） | — |
| AC-04 | 涨跌停拒单、T+0 平今费率与多空止损止盈 | `futures_simulator.py:1902-2033`；`strategy.py:3360-3416` | ✅ 已执行通过（`test_ac04` + `test_p1_1`） | 已闭合（P1-1 已修复并通过 `StrategyBacktestService.run()` 验证负数 `stop_loss` 与 `overrides`） |
| AC-05 | 三种仓位模式与保证金不足拒单 | `futures_simulator.py:877-912` | ✅ 已执行通过（`test_ac05` 3 参数化） | — |
| AC-06 | 强平双模式与 T+1 开盘防未来函数执行 | `futures_simulator.py:1185-1350, 2350-2375` | ✅ 已执行通过（`test_ac06` 双模式 + 封板顺延 + 跳空免强平） | 已闭合 |
| AC-07 | 结算价逐日盯市与缺失降级标注 | `futures_simulator.py:2114-2162` | ✅ 已执行通过（`test_ac06_and_ac07`） | — |
| AC-08 | 非法标的与缺数 fail-closed 诊断报告 | `futures_simulator.py:90-130, 581-620`；`worker.py`；`api/backtest.py` | ✅ 已执行通过（`test_ac08` + `test_p1_2` + `test_futures_backtest_api.py`） | 已闭合（P1-2 已修复，API/Worker 跨进程 4 端点实测通过） |
| AC-09 | 分钟级回测（夜盘+日盘、夜盘换月、T+0） | `futures_simulator.py:2515-3100` | ✅ 已执行通过（5 项分钟测试全通） | 已闭合（P1-3 已修复，`minute_fill=True`、夜盘 `roll_open`、`target_position` 跨日与夜/日盘混跑均已验证） |
| AC-10 | 优化与 WFO、缓存指纹与 `mode="full"` 拒跑 | `optimizer.py`、`robust_optimizer.py`、`walkforward.py`、`api/backtest.py` | ✅ 已执行通过（`test_ac10` + `test_futures_backtest_api.py`） | 已闭合（含 4 端点 `mode="full"` HTTP 400 与 `job_key` 变更验证） |
| AC-11 | 前端回测页（策略+验证）适配与状态闭环 | `FuturesBacktestConfigSection.tsx`、`FuturesMetricsAndDiagnostics.tsx`、`StrategyBacktest.tsx` 等 | ⚠️ **单测/构建通过，待实机核验** | P1-2 防崩溃与 P2-2 深链已修并单测通过；余实机暗/亮色与窄屏核验 |
| AC-12 | A 股/ETF 全链路零回归 | 全量回测/候选套件 | ✅ 已执行通过（643 passed；1 项为历史 `evidence.py` Windows 竞态） | — |

---

## 3. 关键发现（按优先级排序）

### P1（阻断 / 重要 — Round 2 复评全部已关闭）

#### ~~[P1-1]~~ `_run_futures` 止损/止盈/最大持仓天数契约失配，且负数 `stop_loss` 被静默忽略 — ✅ 已修复并验证（Round 2）
- **复核依据**：[strategy.py:3360-3416](file:///d:/dev/tick-market-panel/backend/app/backtest/strategy.py#L3360-L3416) 已改为复用 `_override_value` + `_normalize_pct` 统一解析顶层 `StrategyDef` / `overrides` 与 `risk` 回退；[futures_simulator.py:1941-2000](file:///d:/dev/tick-market-panel/backend/app/backtest/futures_simulator.py#L1941-L2000) 已对 `stop_loss` 取 `abs(float(stop_loss))`；新增 `test_p1_1_service_run_respects_negative_stop_loss_and_overrides` 经 `StrategyBacktestService.run()` 实测通过。

#### ~~[P1-2]~~ 运行期 `FuturesMissingDataError` 返回残缺字典，导致前端 `FuturesMissingDataPanel` 崩溃 — ✅ 已修复并验证（Round 2）
- **复核依据**：[futures_simulator.py:90-128](file:///d:/dev/tick-market-panel/backend/app/backtest/futures_simulator.py#L90-L128) 提取 `_make_missing_data_report()` 并在 `FuturesMissingDataError.__init__` 兜底规范化全部 6 键；[FuturesMetricsAndDiagnostics.tsx:165-256](file:///d:/dev/tick-market-panel/frontend/src/pages/backtest/components/FuturesMetricsAndDiagnostics.tsx#L165-L256) 对全部数组字段加 `?? []` 保护；新增 `test_p1_2_runtime_missing_data_error_has_all_six_keys` 与前端残缺字典渲染单测均实测通过。

#### ~~[P1-3]~~ `run_minute()` 多标的盯市价回退日线、跨时段夜盘提前成交及 `target_position` 跨日漏平仓 — ✅ 已修复并验证（Round 2）
- **复核依据**：[futures_simulator.py:940-975](file:///d:/dev/tick-market-panel/backend/app/backtest/futures_simulator.py#L940-L975) `_build_mark_prices` 新增 `fallback_marks`（分钟模式优先 `latest_marks`，未开盘合约仅退回 `pre_settlement` 绝不读取当日未来 `open`/`close`）；所有分钟辅助函数在 `bars_override is not None` 时严格只读 `bars_override`；[futures_simulator.py:2591-3060](file:///d:/dev/tick-market-panel/backend/app/backtest/futures_simulator.py#L2591-L3060) 维护 `last_target_pos_by_sym` 跨日传递、过滤 `mapped_mdf` 仅留当日活跃合约，并按 `first_dt_by_sym` / `last_dt_by_sym` 逐合约触发开/收盘与换月；新增 3 项分钟测试全部通过。

#### ~~[P1-4]~~ `roll_timing == "roll_close"` 遇到他标的顺延移仓时误在开盘提前换月 — ✅ 已修复并验证（Round 2）
- **复核依据**：[futures_simulator.py:1388-1475](file:///d:/dev/tick-market-panel/backend/app/backtest/futures_simulator.py#L1388-L1475) `_process_rollovers_with_signal_merge` 新增 `include_scheduled` 与 `only_symbols` 参数，`run_daily` 与 `run_minute` 开盘阶段传入 `include_scheduled=(config.roll_timing == "roll_open")`；新增 `test_p1_4_roll_close_with_other_symbol_pending_rollover_does_not_roll_early` 实测通过。

---

## 4. 待验证事项（合并前置 / 测试缺口）

| 序号 | 缺口类型 | 具体事项 | 验证动作与完成条件 | 当前状态 |
| --- | --- | --- | --- | --- |
| 1 | 开发测试缺口 | API + Worker 跨进程 `missing_data` 与 `mode="full"` HTTP 400 端到端链路 | `test_futures_backtest_api.py` 已用 FastAPI `TestClient` + 真实 worker 子进程验证 4 个端点的 HTTP 400、SSE `event: error` 完整 6 键 `missing_data` 无 traceback 及 `job_key` 变更。 | ✅ 已完成并实测通过 |
| 2 | 开发测试缺口 | `minute_fill=True` 完整闭环与夜盘 21:00 `roll_open` 换月 | `test_ac09_minute_fill_daily_signal_intraday_stop_and_night_roll_open` 已覆盖日线信号 + 夜盘 21:00 换月 + 盘中分钟止损。 | ✅ 已完成并实测通过 |
| 3 | 开发测试缺口 | `T+1` 开盘强平遇涨跌停封板顺延与跳空回落免强平 | `test_ac06_t1_open_limit_block_defers_force_close` 与 `test_ac06_t1_favorable_gap_cancels_force_close` 已覆盖。 | ✅ 已完成并实测通过 |
| 4 | 业务/UI 验收缺口 | 前端回测页暗/亮色及窄屏（≤1024px）实机核验（AC-11 / NFR-04） | 启动前后端在浏览器实测期货策略切换、告警横幅、风险度副轴、交易明细与缺失数据诊断面板，切回 A 股验证状态还原。 | ⏳ 待实机核验（非代码阻塞） |

---

## 5. 其他建议（P2 非阻断）

1. ~~**[P2-1] 删除 `strategy.py:1603-1613` 重复不可达死代码**~~ — ✅ **已修复**（Round 2 复核确认已删除）。
2. ~~**[P2-2] 修正数据源设置页深链 tab 参数名**~~ — ✅ **已修复**（[FuturesMetricsAndDiagnostics.tsx:262](file:///d:/dev/tick-market-panel/frontend/src/pages/backtest/components/FuturesMetricsAndDiagnostics.tsx#L262) 已改为 `/settings?tab=data-sources` 并同步单测通过）。
3. **[P2-3] 优化/WFO 页支持多资产策略切换期货模式**：[StrategyOptimizer.tsx:291-292](file:///d:/dev/tick-market-panel/frontend/src/pages/backtest/StrategyOptimizer.tsx#L291-L292) 与 `StrategyWalkForward.tsx` 以 `includes('futures') && !includes('stock')` 判定 `isFutures`，会使同时支持股票与期货的策略无法在验证页运行期货优化/WFO；后续可为同时含 `stock` 和 `futures` 的策略提供资产类型切换器（非阻塞，保留后续演进）。
