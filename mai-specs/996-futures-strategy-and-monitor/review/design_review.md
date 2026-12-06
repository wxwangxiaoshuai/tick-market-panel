# 996 技术方案评审报告（Design Review）

> Feature：996（期货多空策略引擎与盘中监控告警） | 评审对象：[TECH_DESIGN.md](../design/TECH_DESIGN.md) · [CODE_DESIGN.md](../design/CODE_DESIGN.md) | 需求依据：[PRD.md](../spec/PRD.md) | 代码基线：`feat/futures-support @ dbee6071` | 评审日期：2026-12-06

[返回需求简报](../BRIEF.md)

---

## 总体结论

**复评结论（第 2 轮，2026-12-06）：通过（0 P0 / 0 P1 / 0 P2，具备进入编码实现条件）**

- **首轮结论（历史保留）**：需要修改（1 P0 / 2 P1 / 1 P2）—— 均已在 [TECH_DESIGN.md](../design/TECH_DESIGN.md)、[CODE_DESIGN.md](../design/CODE_DESIGN.md) 与 [TECH_DESIGN.html](../design/TECH_DESIGN.html) 中逐项闭环，复核未引入新的架构或回归阻断。

### 第 2 轮复核记录（逐项闭环验证）

| 原发现 ID | 严重级 | 复核状态 | 核验依据（修订位置） |
| --- | --- | --- | --- |
| **P0-1** | P0 | **已闭环** | `TECH_DESIGN.md §2.3.1` 与 `CODE_DESIGN.md §1`（`_run_futures_strategy`）已明确 6 步精确执行顺序：在 `filter(date == as_of)` 前完成 `target_position` 跃迁派生，并在基础过滤前先提取 `exit_long`/`exit_short` 避免已持仓合约平仓信号被开仓流动性过滤误杀 |
| **P1-1** | P1 | **已闭环** | `TECH_DESIGN.md §2.1.3` 与 `CODE_DESIGN.md §3` 已修正真实路由 `POST /api/screener/run_preset` 并增加 `if req.timeframe == "1d" and req.asset_type == "stock":` 写盘守卫；前端期货筛选统一调用 `POST /api/strategies/run`，杜绝夜盘期货覆盖 A 股 `strategy_cache.json` |
| **P1-2** | P1 | **已闭环** | `TECH_DESIGN.md §2.3.3` 与 `CODE_DESIGN.md §3` 已全链路以 `effective_as_of = trading_date or cn_today()` 替换硬编码 `cn_today()`；新增 `_new_futures_strategy_signals` 直接以 `_strategy_signal_seen` 为当日去重判据（不吞首轮新信号，且兼容重启恢复）；`_body_with_quote` 对已含 `现价 ` 正文跳过二次追加 |
| **P2-1** | P2 | **已闭环** | `TECH_DESIGN.md §2.3.4` 已明确 `Screener.tsx` 期货「策略筛选」子视图直读全部 `asset_types` 含 `"futures"` 的策略列表（含预置种子策略），不依赖股票 `useStrategyPool` |

---

## 首轮关键发现（历史归档，均已闭环）

### [P0-1] `StrategyEngine.run` 中 `filter_history_fn` 与 `target_position` 跃迁 / 平仓信号收集存在执行时序冲突

- **证据**：
  - `backend/app/strategy/engine.py:1019-1026`：`exit_signal_hits` 在 `filter_history_fn` 执行**之前**从 `current` 帧收集；
  - `backend/app/strategy/engine.py:1093-1095`：`filter_history_fn(df, params)` 执行后立即 `df = df.filter(pl.col("date") == as_of)`；
  - `TECH_DESIGN.md §2.3.1` 与 `CODE_DESIGN.md §1` 仅说明了 `derive_four_way_from_target_position` 需在过滤 `as_of` 前调用，未明确 `StrategyEngine.run` 内部完整重构后的执行顺序与平仓信号作用域。
- **触发条件与影响**：
  1. 期货策略（含内置双均线种子策略）若在 `filter_history` 内输出 `target_position`，按现有顺序先 `filter(date == as_of)` 再归一化将丢失 `prev_target_position`，触发 fail-closed 导致**全部信号静默归零**（AC-01 失败）；
  2. 策略在 `filter_history` 后才计算 `signal_exit_long` / `signal_exit_short` 时，line 1026 提前收集会漏掉全部平仓信号；且若基础过滤在信号提取前过滤掉低成交量合约，已持仓合约的平仓信号也可能被开仓过滤条件误杀。
- **可执行修改动作**：
  - 在 `TECH_DESIGN.md §2.3.1` 与 `CODE_DESIGN.md §1` 补齐 `StrategyEngine.run` 针对 `asset_type == "futures"` 的精确阶段顺序：
    1. `filter_history_fn(history, params)` 返回多日帧；
    2. **在 `filter(date == as_of)` 之前**，若无显式四向列但含 `target_position`，先执行 `derive_four_way_from_target_position(df)`；
    3. 过滤 `date == as_of` 后立即在全量当日帧上执行 `normalize_futures_signals` 提取 `exit_long_hits` / `exit_short_hits`（避免平仓信号被开仓流动性过滤误杀）；
    4. 执行期货基础过滤 `build_futures_basic_filter_expr` 后提取 `entry_long_hits` / `entry_short_hits`，结果表行保留命中任一四向信号的合约。

---

### [P1-1] `/api/screener/run_preset` 路由名有误，且期货调用会覆盖污染 A 股全局 `strategy_cache.json`

- **证据**：
  - `TECH_DESIGN.md §2.1.3` 写为 `POST /api/screener/preset`，但真实路由为 `backend/app/api/screener.py:516` `@router.post("/run_preset")`；
  - `backend/app/api/screener.py:561-574` 在 `req.timeframe == "1d"` 时无条件调用 `_update_cache_strategy` 写入单文件 `strategy_cache.json`；
  - `backend/app/services/strategy_cache.py:180-183` 按顶层 `as_of` 判定：一旦 `old_as_of != as_of`，直接丢弃旧 `results`！
- **触发条件与影响**：
  - 夜盘时段（例如周一 22:30）期货权威交易日为周二，而 A 股最新交易日为周一。用户此时在筛选页运行一次期货策略若命中 `/run_preset`，会把 `strategy_cache.json` 的 `as_of` 改写为周二，**直接清空全部 A 股策略的盘后缓存**，违背 FR-11 / BR-08（A 股零回归）。
- **可执行修改动作**：
  1. 修正方案中接口路径为 `POST /api/screener/run_preset`（或明确前端期货策略统一走 `POST /api/strategies/run`，完全绕开股票盘后缓存）；
  2. 同步在 `backend/app/api/screener.py:561` 补强资产类型守卫 `if req.timeframe == "1d" and req.asset_type == "stock":`，从根源杜绝非股票资产写入 `strategy_cache.json`。

---

### [P1-2] `MonitorRuleEngine` 存在夜盘 `cn_today()` 硬编码、首轮信号基线吞事件及 Webhook 现价重复拼接

- **证据**：
  - `backend/app/strategy/monitor.py:685, 700, 1256, 1305` 硬编码 `cn_today()`；
  - `backend/app/strategy/monitor.py:1483-1486`：`_new_strategy_signals` 在 `previous is None`（首轮评估）时直接 `return set()`；
  - `backend/app/strategy/monitor.py:632, 1139-1143`：冷却计时使用 wall-clock `time.time()`；
  - `backend/app/services/quote_service.py:64-73`：`_body_with_quote` 用 `format_alert_quote`（保留 1 位小数，如 `+1.8%`）判断 `body.endswith(quote_tail)`，而 PRD `COPY-04`/`COPY-05` 要求保留 2 位小数（`+1.82%`）且末尾可能带持仓/降级附注。
- **触发条件与影响**：
  1. 夜盘 22:30 时 `cn_today()`（自然日周一）与快照 `date`（交易日周二）不一致，导致 `_match_strategy` 中 `as_of` 错位、历史去重失效，期货策略监控在夜盘返回空结果（AC-05 失败）；
  2. `_new_strategy_signals` 首轮静默返回空集，若新规则启用或新交易日首轮评估即命中开空信号，会被静默吞掉；
  3. 推送到飞书/企微/系统通知时，`_body_with_quote` 判定 `endswith` 为 False，会在已有 `COPY-04`/`COPY-05` 正文末尾**再拼一遍「· 现价 xxx · +x.x%」**，造成文案重复且小数位不一致。
- **可执行修改动作**：
  1. 在 `MonitorRuleEngine.evaluate` 与 `_match_strategy` 引入 `effective_as_of = trading_date or cn_today()`，期货路径全程使用 `trading_date`；
  2. 明确期货策略信号状态机：当日（`trading_date`）尚未在 `_strategy_signal_seen` 中出现过的实时命中信号应允许触发（重启恢复已将重启前发过的键预填进 `_strategy_signal_seen`，天然避免重启后重复触发），并在单测中覆盖 AC-05 与 AC-08；
  3. 冷却时钟统一改为单调时钟（或支持 `mono_now` 注入，跨 00:00 不受系统时钟回拨影响）；
  4. `_body_with_quote` 对已包含 `现价 ` 的事件正文直接返回原正文，避免重复追加。

---

### [P2-1] 前端 `Screener.tsx` 期货策略卡片来源未明确是否绕过 `useStrategyPool`

- **证据**：
  - `frontend/src/pages/Screener.tsx:280` 当前对 `assetType === 'futures'` 返回 `[]`，而股票/ETF 卡片受 `useStrategyPool`（用户手动加池）控制。
- **影响**：
  - 若期货子视图复用 `useStrategyPool`，新用户切到「期货」→「策略筛选」时虽已预置 `futures_dual_ma_trend`，但因未手动加池仍会看到空态，影响开箱体验（FR-01 / AC-04）。
- **可执行修改动作**：
  - 在 `TECH_DESIGN.md §2.3.4` 明确：期货「策略筛选」子视图直接展示全部 `asset_types` 包含 `"futures"` 的策略列表（含预置种子策略），不依赖股票策略池。

---

## MVP 减法与保留清单

- **必须补齐（本次修订）**：P0-1 执行时序、P1-1 缓存隔离守卫、P1-2 夜盘 `trading_date` 透传 / 首轮触发语义 / `_body_with_quote` 防重。
- **保持现状（无需额外建设）**：
  - 复用 `AlertStore`（`alerts.jsonl`）恢复重启去重状态，不新增数据库表或独立状态文件；
  - 复用 `/api/instruments/search?asset_types=futures`，不新增期货搜索接口；
  - 复用既有 `_WEBHOOK_EXECUTOR` / `_SYSNOTIFY_EXECUTOR`；
  - 不为存量股票策略配置文件执行强制迁移。
- **业务测试缺口评估**：现有 PRD `AC-01` ~ `AC-12` 已完整覆盖正常路径、边界与异常隔离，任务 `T7` 已规划对应后端单测与前端构建，暂无需额外新建独立测试计划。

---

## 复核结论

首轮发现的 **P0-1、P1-1、P1-2、P2-1** 已全部在技术方案、代码附录与 HTML 审阅版中核验闭环，无遗留阻断，亦未引入新增过度设计或跨资产回归风险。**建议结论：通过**，可进入 `my-implement-code` 按 `T1`–`T7` 顺序实施。
