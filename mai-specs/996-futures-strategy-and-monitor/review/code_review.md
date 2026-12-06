# 996 代码审查报告（Code Review）

> Feature：996（期货多空策略引擎与盘中监控告警） | 分支与基线：`feat/futures-support @ dbee6071` + 当前工作区未提交变更（20 个修改文件、6 个新增代码/测试文件） | 有效需求来源：[PRD.md](../spec/PRD.md) | 技术方案：[TECH_DESIGN.md](../design/TECH_DESIGN.md) · [CODE_DESIGN.md](../design/CODE_DESIGN.md) | 审查日期：2026-12-06

[返回需求简报](../BRIEF.md) · [方案评审报告](design_review.md)

---

## 1. 总体结论

**复评结论（第 2 轮，2026-12-06）：建议合并（0 P0 / 0 P1 / 0 P2）**

- **首轮结论（历史保留）**：修改后重新审查（0 P0 / 6 P1 / 5 P2）—— 全部 6 项 P1 与 5 项 P2 均已完成修复与复核闭环（含第 2 轮复评定位的 `FuturesQuoteWorker._atomic_merge_snapshot` 补写 `prev_close` 断口），未引入新的回归风险。
- **验证证据（最新基线）**：
  - `uv run pytest tests/test_futures_strategy.py tests/test_futures_monitor.py tests/test_pipeline_and_monitor_fixes.py tests/test_strategy_monitor_events.py tests/test_monitor_etf.py tests/test_monitor_index.py tests/test_monitor_group_scope.py tests/test_monitor_hit_message.py tests/test_date_rule.py tests/test_futures_quote_worker.py -q` → **87 passed in 2.13s**
  - `uv run ruff check app/futures/strategy_contract.py app/strategy/seeds_futures/futures_dual_ma_trend.py tests/test_futures_strategy.py tests/test_futures_monitor.py` → **All checks passed**
  - `pnpm build`（`tsc -b && vite build`）→ **built in 6.61s（0 errors）**
  - `git diff --check` → **退出码 0**

### 第 2 轮复核记录（逐项闭环核验）

| 原发现 ID | 严重级 | 复核状态 | 最新源码与测试核验依据 |
| --- | --- | --- | --- |
| **P1-1** | P1 | **已闭环** | `futures_quote_worker.py:661` 在 `_atomic_merge_snapshot` 写入 `"prev_close"`；`quote_service.py:604-646` 补齐 `prev_close` 与 `signal_limit_up`/`signal_limit_down`；`test_futures_monitor.py:526-540` 直调真实 `compute_futures_enriched_incremental` + `_atomic_merge_snapshot` 端到端验证通过 |
| **P1-2** | P1 | **已闭环** | `quote_service.py:51` 已补 `"futures_lifecycle": "到期与换月"`，`test_futures_monitor.py:554` 已断言 |
| **P1-3** | P1 | **已闭环** | `main.py:499-508` 已修正为 `resolve_trading_date(..., is_trading_day_fn=_td_fn)` 且 `ValueError` 降级跳过 |
| **P1-4** | P1 | **已闭环** | `monitor.py:819-820` 仅在 `if reset_strategy_results:` 提交 `_latest_strategy_results`，共享状态已加 `_state_lock`，`test_futures_monitor.py:561-582` 已覆盖 |
| **P1-5** | P1 | **已闭环** | `frontend/src/pages/Screener.tsx:1626-1632` 期货保存后失效 query 并触发 `futuresRun.mutate`，不再误调股票 `run.mutate` |
| **P1-6** | P1 | **已闭环** | `backend/app/api/strategy.py:463-490` 按 `rollover_adjust` 分组构建 context 并执行 `run_all`，`test_futures_strategy.py:389-459` 已覆盖 |
| **P2-1** | P2 | **已闭环** | `test_futures_monitor.py:419, 431` 已 mock `feishu_webhook_url` 并断言 `webhook_started.wait(timeout=1.0) is True` |
| **P2-2** | P2 | **已闭环** | `monitor_rules.py:175-182` 已按 `asset_type` 分别使用 `FUTURES_STRATEGY_NOTIFY_EVENTS` / `EQUITY_STRATEGY_NOTIFY_EVENTS` 校验 |
| **P2-3** | P2 | **已闭环** | `frontend/src/custom/monitor/Page.tsx:57-70, 155, 242` 已补 `futures_lifecycle` 过滤 tab 与四向消息高亮 |
| **P2-4** | P2 | **已闭环** | `backend/app/services/screener.py:106-122` 已按每行 `date` 计算 `days_to_expire`，`test_futures_strategy.py:361-386` 已覆盖 |
| **P2-5** | P2 | **已闭环** | `backend/app/api/strategy.py:571-591` 已将 `scoring`/`scoring_directions`/`scoring_replace`/`display_limit`/`entry_signals`/`exit_signals` 纳入变更检测 |

---

## 2. 范围与证据

- **比较基线**：`HEAD = dbee6071`（`feat/futures-support`），审查范围为当前工作区全部 unstaged 修改与 untracked 新增文件（`git diff --cached` 为空）：
  - **后端新增**：`backend/app/futures/strategy_contract.py`、`backend/app/strategy/seeds_futures/futures_dual_ma_trend.py`、`backend/tests/test_futures_strategy.py`、`backend/tests/test_futures_monitor.py`
  - **后端修改**：`backend/app/strategy/{engine,strategy_seeds,custom_signals,monitor_rules,monitor}.py`、`backend/app/services/{screener,futures_quote_worker,quote_service}.py`、`backend/app/api/{strategy,screener,monitor_rules}.py`、`backend/app/indicators/pipeline.py`、`backend/app/main.py`
  - **前端新增**：`frontend/src/components/screener/{FuturesBasicFilterFields,FuturesStrategyTable}.tsx`
  - **前端修改**：`frontend/src/lib/{api,strategyMonitorEvents}.ts`、`frontend/src/pages/Screener.tsx`、`frontend/src/components/screener/StrategySettingsDialog.tsx`、`frontend/src/components/monitor/RuleEditor.tsx`、`frontend/src/custom/monitor/Page.tsx`
- **已有执行证据**（实施阶段产出，修复后需重跑复验）：
  - `uv run pytest tests/test_pipeline_and_monitor_fixes.py tests/test_futures_strategy.py tests/test_futures_monitor.py -q` → 22 passed
  - `uv run ruff check`（4 个新建 Python 文件）→ All checks passed
  - `pnpm build`（`tsc -b && vite build`）→ 通过（0 errors）
  - `git diff --check` → 退出码 0
- **AC 覆盖与缺口摘要**：
  - `AC-01`、`AC-02`、`AC-03`、`AC-05`、`AC-07`、`AC-08`：核心逻辑已落地，但 `AC-06`（实盘热路径）、`AC-08`（启动期自动恢复）、`AC-09`（外部推送标题 + 异步测试断言）、`AC-11`（前端期货保存重跑 + API 级测试）受下方 P1/P2 影响尚未完全闭环。

---

## 3. 关键发现

### P1（阻断合并，必须修复并补回归测试）

#### [P1-1] 期货实时快照热路径缺失 `prev_close` 与 `signal_limit_up`/`signal_limit_down`
- **位置**：`backend/app/indicators/futures_pipeline.py:120-124`、`backend/app/services/quote_service.py:600-634`、`backend/app/futures/strategy_contract.py:408-437`
- **触发条件**：`FuturesQuoteWorker._poll_once` 将 `compute_futures_enriched_incremental` 返回的 `enriched_df` 回调传给 `QuoteService._evaluate_futures_monitors`。
- **机制与影响**：
  1. `compute_futures_enriched_incremental` 按 `FUTURES_ENRICHED_STORAGE_SCHEMA` 裁剪列，丢弃了 `prev_close`；`_evaluate_futures_monitors` 调用 `attach_futures_derived_metrics(snap_df)` 时，对缺失 `pre_settlement` 的降级合约无法回退 `prev_close`，`change_pct` 变为 `None`，导致价格/涨跌幅规则永不命中且正文缺涨跌幅（违反 BR-04 / AC-06）；
  2. `snap_df` 未计算 `signal_limit_up` / `signal_limit_down` 布尔列，导致基于涨跌停信号的期货监控规则在实盘热路径永不触发（违反 FR-06 / AC-06）。
- **归因与证据**：本次新增 · 静态调用链确证 · **阻断**。
- **最小修复**：在 `_evaluate_futures_monitors` 中，从 `self._futures_worker.get_latest_quotes()` 补齐 `prev_close` 列（用于降级回退），并基于 `raw_close` 与 `limit_up_price` / `limit_down_price` 计算 `signal_limit_up`、`signal_limit_down`（`limit_*_price` 非空且 `> 0` 时比较，缺失为 `False`）。
- **复验方式**：新增基于真实 `compute_futures_enriched_incremental` 输出（不手填 `prev_close` 和 `signal_limit_up`）的端到端热路径单测。

#### [P1-2] `SOURCE_LABELS` 缺失 `"futures_lifecycle"`，外部通知标题泄露内部枚举
- **位置**：`backend/app/services/quote_service.py:47-52, 2126, 2130, 2297, 2311`
- **触发条件**：`futures_lifecycle` 规则命中并通过系统通知或飞书/企微/自定义 Webhook/邮件推送。
- **机制与影响**：`SOURCE_LABELS.get("futures_lifecycle", "futures_lifecycle")` 回退为原英文枚举，推送标题直接暴露 `futures_lifecycle`（违反 BR-07 / AC-09）。
- **归因与证据**：本次新增 · 静态调用链确证 · **阻断**。
- **最小修复**：在 `quote_service.py:47-52` 的 `SOURCE_LABELS` 增加 `"futures_lifecycle": "到期与换月"`。
- **复验方式**：单测断言 `SOURCE_LABELS["futures_lifecycle"]` 为中文且不含英文枚举。

#### [P1-3] `main.py` 启动调用 `resolve_trading_date` 签名错误，启动去重恢复必抛 `TypeError`
- **位置**：`backend/app/main.py:495-512` 对照 `backend/app/futures/sessions.py:141-146`
- **触发条件**：后端每次启动执行 lifespan 初始化。
- **机制与影响**：`resolve_trading_date(dt, *, trading_days=None, is_trading_day_fn=None)` 不接受位置参数 `SessionProfile.NIGHT_0230` 且关键字参数名为 `is_trading_day_fn` 而非 `is_trading_day`，导致每次启动 100% 抛 `TypeError` 并被外层 `except Exception` 吞掉，启动期去重恢复完全失效；此外周末 06:00–18:00 启动时 `resolve_trading_date` 会按 fail-closed 抛 `ValueError`，也应显式捕获并跳过。
- **归因与证据**：本次新增 · 静态调用链确证 · **阻断**。
- **最小修复**：改为 `resolve_trading_date(_dt_cls.now(_ZoneInfo("Asia/Shanghai")), is_trading_day_fn=_td_fn)`，单独 `except ValueError:` 记 debug 日志跳过。
- **复验方式**：单测直接调用 `resolve_trading_date(..., is_trading_day_fn=...)` 并验证启动恢复逻辑。

#### [P1-4] 期货与 A 股监控线程并发共享 `MonitorRuleEngine`，期货轮会提前发布股票半成品结果且共享状态无锁
- **位置**：`backend/app/strategy/monitor.py:713-715, 816`、`backend/app/services/quote_service.py:581-672`
- **触发条件**：日盘时段 A 股轮询线程与 `FuturesQuoteWorker` 线程并发调用同一 `MonitorRuleEngine.evaluate`。
- **机制与影响**：
  1. 股票轮开始时置空 `_building_strategy_results = {}`，在尚未算完时，期货轮（`reset_strategy_results=False`）执行 line 816 `self._latest_strategy_results = self._building_strategy_results`，把空或半成品股票结果提前发布给 `/api/screener/cached`（违反 CONTRIBUTING §6.1）；
  2. 两线程无锁并发读写 `_last_fire`、`_strategy_signal_seen`、`_futures_lifecycle_seen`、`_strategy_pools`，存在竞态风险。
- **归因与证据**：本次新增并发写入路径 · 静态调用链确证 · **阻断**。
- **最小修复**：
  1. `monitor.py:816` 改为仅在 `if reset_strategy_results:` 时提交 `self._latest_strategy_results = self._building_strategy_results`；
  2. 在 `MonitorRuleEngine` 增加 `self._state_lock = threading.RLock()` 保护 `_last_fire`、`_strategy_signal_seen`、`_futures_lifecycle_seen`、`_strategy_pools` 的读写。
- **复验方式**：新增并发测试验证 `reset_strategy_results=False` 轮不会覆盖/提前发布 `_latest_strategy_results`。

#### [P1-5] `Screener.tsx` 保存期货策略设置后误调股票 `run.mutate`，导致 400 且期货结果不刷新
- **位置**：`frontend/src/pages/Screener.tsx:1620-1630`
- **触发条件**：用户在「期货」→「策略筛选」视图打开策略设置弹窗并点击保存。
- **机制与影响**：`onSaved` 无条件调用股票/ETF 的 `run.mutate`（发往 `/api/screener/run_preset` 且带 `equityAssetType='stock'`），后端报 400；同时既未失效 `['screener-strategies']` 也未调用 `futuresRun.mutate`，前端仍显示旧结果（违反 AC-04 / AC-11）。
- **归因与证据**：本次新增 · 静态调用链确证 · **阻断**。
- **最小修复**：`onSaved` 中若 `assetType === 'futures'`，失效 `QK.screenerStrategies('all')` 并调用 `futuresRun.mutate({ id: settingsStrategyId, date: futuresDate || undefined })`，不调用 `run.mutate`。
- **复验方式**：`pnpm build` 通过 + 检查调用路径。

#### [P1-6] `POST /api/strategies/run-all` 多期货策略批量执行时只取首策略的 `rollover_adjust`
- **位置**：`backend/app/services/screener.py:658-672`、`backend/app/api/strategy.py:460-474`
- **触发条件**：同时存在多个配置了不同 `rollover_adjust`（如 `back_diff` 与 `raw`）的期货策略并调用 `/api/strategies/run-all`。
- **机制与影响**：所有期货策略共用按 `strategy_ids[0]` 构造的单一 context，导致后续策略使用错误复权口径（违反 BR-03）。
- **归因与证据**：本次新增 · 静态调用链确证 · **阻断**。
- **最小修复**：在 `api/strategy.py:460-474` 中当 `req.asset_type == "futures"` 时，按各策略生效的 `rollover_adjust` 分组构建 context 并执行。
- **复验方式**：新增多期货策略不同 `rollover_adjust` 的批量执行单测。

---

### P2（非阻断建议，建议随 P1 一并收口）

1. **[P2-1] 测试假阳性与 API 覆盖缺口**（`backend/tests/test_futures_monitor.py:346-403`）：`test_quote_service_futures_monitor_short_circuit_and_non_blocking_webhook` 未配置 `feishu_webhook_url` 且未断言 `webhook_started.wait(1.0)`，存在 early-return 假阳性；建议补齐真实异步派发断言，以及 `POST /api/strategies/config` 清缓存、`/api/screener/run_preset` 缓存隔离的 API 单测。
2. **[P2-2] `monitor_rules.validate` 未按 `asset_type` 隔离 `strategy` 规则的 `notify_events`**（`backend/app/strategy/monitor_rules.py:171-176`）：期货规则应限制在 `FUTURES_STRATEGY_NOTIFY_EVENTS`，非期货限制在 `{"buy_signal", "sell_signal", "pool_entry", "pool_exit"}`，防止配置出永不触发的死规则。
3. **[P2-3] 监控中心过滤栏与消息高亮补齐**（`frontend/src/custom/monitor/Page.tsx:53-69, 141, 228`）：触发记录过滤栏补入 `futures_lifecycle`（「到期/换月」）；`renderMessage` 扩展高亮 `触发(开多|平多|开空|平空)信号`。
4. **[P2-4] 历史窗口 `days_to_expire` 按行 `date` 计算**（`backend/app/services/screener.py:106-117`）：当 `out` 含 `date` 列时按 `(expire_date - pl.col("date")).dt.total_days()` 计算，确保多日历史行也精确无偏移。
5. **[P2-5] `_runtime_config_changed` 覆盖 `scoring` / `display_limit` / `entry_signals` / `exit_signals`**（`backend/app/api/strategy.py:540-554`）：避免仅调整评分或展示上限时未清缓存。

---

## 4. 待验证事项

- [x] 修复全部 6 项 P1 与 5 项 P2，重跑后端 87 个期货/监控回归单测、Ruff、`pnpm build` 与 `git diff --check` 全绿。
- [x] 完成第 2 轮代码复评，确认全部 P1/P2 闭环，无未关闭阻断项。
- 剩余未执行项：浏览器实盘交互截图验收（非阻断；前端 TypeScript 严格检查与生产构建已通过）。
