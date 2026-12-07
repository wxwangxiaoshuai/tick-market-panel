# 期货多空保证金回测引擎与前端适配（F6）技术方案

> Feature：`994-futures-backtest` | 有效需求来源：[产品规格 PRD](../spec/PRD.md)（2026-12-06 修订版） | Profile：`standard` | 模板：`mai-specs/_templates/TECH_DESIGN.tmpl.md` | 代码基线：`feat/futures-support` (`abdc9962`) | 状态：已按评审修订（待复评）

[返回需求简报](../BRIEF.md) | [供评审的代码设计附录](CODE_DESIGN.md)

## 需求依据与验收

本方案严格对齐 [spec/PRD.md](../spec/PRD.md) 的全部功能需求（FR-01~FR-14）、业务规则（BR-01~BR-10）、非功能要求（NFR-01~NFR-04）、UI 规格（UI-01~UI-02）与 12 项验收标准（AC-01~AC-12），不改写已确认业务口径。

- **必做闭环**：
  - 独立期货多空保证金撮合器 `backend/app/backtest/futures_simulator.py`，通过 `engine.py` / `strategy.py` 按 `asset_type == "futures"` 路由，完整复用 F5 `backend/app/futures/accounting.py` 账务内核（FR-01, BR-01, BR-05）；
  - 全市场 6 大交易所 `888` 主连（复权信号 + 真实交割合约 raw 价撮合 + 换月移仓与同日信号合并）与具体交割合约（不换月 + 到期强平），拦截 `999` 指数（FR-02~FR-05, BR-02~BR-04）；
  - 三种仓位模式（`margin_pct` / `fixed_lots` / `notional_pct`）、盘后逐日盯市与次交易日开盘防未来函数强平（`auto_reduce` / `stop_on_liquidation`）、结算价缺失显式降级标注（FR-06~FR-08, BR-06）；
  - 严格 fail-closed 预检与结构化 `missing_data` 诊断报告（FR-09, BR-08）；
  - 期货分钟级策略（`minute_filter`）与分钟精确撮合（`minute_fill=true`），按 `trading_date` 100% 覆盖预检，严守北京墙钟夜盘时间不误加 8 小时（FR-10, BR-07）；
  - 稳健参数优化（`robust_optimizer` / `optimizer`）与滚动样本外检验（`walkforward`）期货全链路打通，统一 `mode="position"` 并隔离缓存键（FR-11, BR-09）；
  - 期货扩展报告指标 `futures_metrics`、候选方案 `ResearchCandidate` 参数保存/还原，以及前端「回测 → 策略 / 验证」全量适配（FR-12, FR-13, UI-01, UI-02）；
  - A 股 / ETF 回测、优化、WFO、候选方案与前端交互 100% 零回归（FR-14, NFR-03）。
- **明确不做**：期货模拟盘持久化与定时盯市（F7）、实盘 CTP 接口、期货因子挖掘（`FactorBacktest` / `MiningWorkbench`）、改动 A 股 `LegacySimulator` 撮合口径。

---

## 1. 方案概述

### 1.1 设计目标和设计原则

1. **物理隔离，零侵入 A 股**：期货回测全部收敛于新增模块 `backend/app/backtest/futures_simulator.py` 与受控路由入口，不向 Tivelo `LegacySimulator` 写入任何期货分支。
2. **单一账务真源**：双向持仓、今/昨仓拆分、净持仓反手拆腿（优先平昨）、差异费率（按手/按成交额）、`Decimal` 对齐 tick 滑点、单边大边/双边全额保证金、强平计划 `plan_force_liquidation` 与逐日盯市 `settle_day` 100% 复用 F5 `FuturesAccount`，杜绝在回测层重写第二套公式。
3. **防未来函数铁律**：
   - `888` 主连复权序列仅用于信号层；撮合、止损止盈、涨跌停、保证金与盯市全部使用真实交割合约 raw 价格；
   - 日线信号默认 `open_t+1`；盘后 `settle_day` 触发强平登记至次交易日开盘执行（避免结算后同日回写触发 F5 `STALE_TRADE_DATE`）；
   - 分钟回测的日线条件窗口严格截止 `T-1`，夜盘 `00:00–02:30` 保持北京墙钟 naive 时间。
4. **Fail-Closed 优于静默降级**：缺少规格、换月表、底层合约 raw 日K或目标窗口分钟分区时一律拒跑并返回结构化 `missing_data`，杜绝用主连价替代真实合约撮合。
5. **前端最小增量拆分**：避免继续膨胀 3500+ 行的 `StrategyBacktest.tsx`，将期货参数区、指标与缺失数据诊断面板拆为 2 个独立子组件，复用现有 `StrategyNavChart` 与 SSE `backtestTask` 通道。

### 1.2 整体架构

```mermaid
flowchart TB
    subgraph FE["前端 (React + TanStack Query)"]
        SB["StrategyBacktest.tsx\n+ FuturesBacktestConfigSection\n+ FuturesMetricsAndDiagnostics"]
        OPT_UI["StrategyOptimizer.tsx /\nStrategyWalkForward.tsx"]
        NAV["StrategyNavChart.tsx\n(可选风险度/保证金副轴)"]
        BT_TASK["backtestTask.ts\n(SSE + missing_data 解析)"]
    end

    subgraph API["API & Worker 层"]
        API_BT["backend/app/api/backtest.py\n(/strategy/stream, /optimize-robust/stream, /walkforward/stream)"]
        WORKER["backend/app/backtest/worker.py\n(spawn 子进程编解码 + 透传 missing_data)"]
        CAND["backend/app/backtest/candidates.py\n(策略候选白名单扩展)"]
    end

    subgraph CORE["回测编排与撮合层"]
        SVC["StrategyBacktestService._run()\n按 asset_type=='futures' 路由"]
        OPT_SVC["StrategyOptimizer /\nRobustOptimizeService /\nWalkForwardService"]
        ENGINE["BacktestEngine.simulate_futures()"]
        FSIM["【新增】futures_simulator.py\n1. Preflight 预检 & 换月排程\n2. 复权信号层 (复用 strategy_contract)\n3. 日线/分钟撮合循环\n4. futures_metrics 汇总"]
    end

    subgraph REUSE["复用基座 (F1 / F4 / F5)"]
        ACC["F5: futures/accounting.py\nFuturesAccount / settle_day / plan_force_liquidation"]
        ROLL["F1: futures/rollover.py\napply_rollover_adjustment"]
        SPEC["F1: futures/specs.py & symbols.py\nresolve_instrument_spec / parse_futures_symbol"]
        SCON["F4: futures/strategy_contract.py\nnormalize_futures_signals / basic_filter"]
        REPO["repository.py (KlineRepository)\nkline_futures_daily / minute / instruments / rollover"]
    end

    SB & OPT_UI --> BT_TASK --> API_BT --> WORKER
    SB --> NAV
    WORKER --> SVC & OPT_SVC
    OPT_SVC --> SVC
    SVC --> ENGINE --> FSIM
    FSIM --> ACC & ROLL & SPEC & SCON & REPO
    API_BT --> CAND
```

### 1.3 关键决策与 Review 索引

| 决策 | 推荐及理由 | 代价与备选 | 确认状态 | 详情 |
| --- | --- | --- | --- | --- |
| D-01 期货撮合器落点与复用方式 | 新增单一模块 `backend/app/backtest/futures_simulator.py`，在 `StrategyBacktestService._run()` 路由，同时在 `BacktestEngine` 暴露 `simulate_futures()` 包装入口；组合绩效统计直接复用 `LegacySimulator._calc_portfolio_stats_from_values`（纯净值曲线函数）。 | 备选：拆分为 5~6 个子文件。MVP 阶段单模块（约 700~900 行，内部按 Preflight / Signal / DailySim / MinuteSim / Metrics 分段）内聚度更高、跨文件协调成本低；后续若演进出期货因子/组合撮合再按职责拆分。 | 已确定 | §2.3.1, [CODE_DESIGN.md](CODE_DESIGN.md#1-期货撮合器与预检模块-futures_simulatorpy) |
| D-02 期货配置字段承载方式 | 在 `StrategyBacktestConfig` 直接追加具默认值的可选期货字段（如 `rollover_adjust`, `roll_timing`, `position_sizing_mode`, `slippage_ticks` 等），而非嵌套新 dataclass。 | 理由：`optimizer.py` 的 `_validate_backtest_kwargs`、`_OPT_BT_FIELDS`、`worker.py` 序列化、`candidates.py` 白名单和前端 query string 均按扁平字段工作；扁平可选字段与现有基础设施 100% 同构，新增维护点最少，且 A 股请求不传时零影响。 | 已确定 | §2.1.1, [CODE_DESIGN.md](CODE_DESIGN.md#2-配置模型与路由接线-strategypy--enginepy) |
| D-03 `missing_data` 跨进程与 SSE 透传 | 定义 `FuturesMissingDataError(ValueError)` 携带结构化 `missing_data: dict`；`worker.py` 在 `BacktestWorkerError` 中增加 `missing_data` 字段且捕获 `FuturesMissingDataError` 时设 `code="FUTURES_MISSING_DATA"` 不拼 traceback；`api/backtest.py` 在 `_BacktestJob` / `_finish_job` 中新增 `missing_data` 字段，SSE `event: error` 在 `job.error`（优化/WFO）与 `job.result`（单次回测）两条分支统一透出 `{"message": ..., "missing_data": ...}`，同步 `POST /api/backtest/strategy/run` 返回 HTTP 400；前端 `backtestTask.ts` / `robustTask.ts` / `walkforwardTask.ts` 同步解析 HTTP 400 detail 与 SSE `missing_data`。 | 备选：只在 HTTP 入口预检。仅在 HTTP 入口预检会遗漏优化/WFO worker 内预检及服务层直接调用；全链路统一 structured error 保证同步 400 与三类 SSE 任务语义一致。 | 已确定 | §2.1.3, [CODE_DESIGN.md](CODE_DESIGN.md#3-api--worker-透传与缓存键隔离) |
| D-04 优化/WFO 期货共享数据缓存 | 新增轻量不可变对象 `PreparedFuturesData`（含已预检通过的 specs、rollover 排程、原始 `rollover_df`、**未复权**的原始信号面板 `raw_signal_panel`、raw 日K索引字典及版本指纹 `cache_fingerprint`），在 `StrategyOptimizer` / `RobustOptimizeService` / `WalkForwardService` 的全区间上准备一次并透传给每个 trial；各子窗口/WFO 折在内存中按 `trade_date <= sub_end` 截断 `rollover_df` 后现场复权与计算信号，彻底杜绝未来换月价差向历史折泄漏。 | 备选：预复权整段 `signal_panel` 或接入 Tivelo `MarketDataMatrix`。预复权整段会把未来换月 `roll_gap` 叠加到历史折，违反防未来函数原则；Tivelo 矩阵面向股票单向浮点编码且无真实合约换月映射与结算价。`PreparedFuturesData` 仅 ~90 行即可满足 NFR-02 与 AC-01/BR-09。 | 已确定 | §2.3.4, [CODE_DESIGN.md](CODE_DESIGN.md#4-优化与-wfo-共享准备与缓存隔离) |
| D-05 分钟级期货回测与 `minute_replay.py` 边界 | `FuturesSimulator.run_minute()` 直接复用 `repo.get_futures_minute(trading_date=t, ...)` 与 `StrategyEngine` 策略函数（`filter_minute_history_fn`），不复用 A 股 `MinuteSignalReplayer._trigger_hhmm` 的 `0..7h -> UTC+8` 折算，独立处理北京墙钟夜盘时间与换月首尾分钟。 | 理由：A 股 `MinuteSignalReplayer` 硬编码了前复权价系、涨停板分位和单向入场 `MinuteReplayHit`，改造风险高；期货分钟循环与日线循环共享同一套订单执行、风控与 `settle_day` 逻辑，放在 `futures_simulator.py` 内更简洁且零回归。 | 已确定 | §2.3.3, [CODE_DESIGN.md](CODE_DESIGN.md#1-期货撮合器与预检模块-futures_simulatorpy) |
| D-06 前端期货组件拆分 | 新增 `FuturesBacktestConfigSection.tsx` 与 `FuturesMetricsAndDiagnostics.tsx` 两个独立子组件；`StrategyBacktest.tsx` 仅负责资产态切换、表单状态与子组件组合。 | 理由：`StrategyBacktest.tsx` 已有 3597 行，直接内联会显著提高维护与审查成本；拆出两个高内聚组件同时可在 `StrategyOptimizer.tsx` / `StrategyWalkForward.tsx` 复用诊断面板与精简配置。 | 已确定 | §2.3.5 |

---

## 2. 详细设计方案

### 2.1 核心结构设计

#### 2.1.1 数据结构设计

1. **`StrategyBacktestConfig` 扩展字段**（`backend/app/backtest/strategy.py`，全部带向后兼容默认值，A 股/ETF 不传时零变化）：

| 字段 | 类型 | 默认值 | 含义与约束 |
| --- | --- | --- | --- |
| `rollover_adjust` | `Literal["back_diff", "back_ratio", "raw"] \| None` | `None` | 信号层主连复权方式；`None` 时取策略 `s.rollover_adjust`（默认 `"back_diff"`） |
| `roll_timing` | `Literal["roll_open", "roll_close"]` | `"roll_open"` | 主连换月移仓执行时点（分钟级取 `trading_date` 首根/末根有效分钟） |
| `position_sizing_mode` | `Literal["margin_pct", "fixed_lots", "notional_pct"]` | `"margin_pct"` | 期货开仓手数计算范式（FR-06） |
| `fixed_lots` | `int` | `1` | `fixed_lots` 模式的固定手数（`>= 1`） |
| `margin_pct_per_trade` | `float` | `0.20` | `margin_pct` 模式单标的保证金占比（`(0, 1]`） |
| `notional_pct_per_trade` | `float` | `0.50` | `notional_pct` 模式单标的名义价值占比（`> 0`） |
| `max_margin_ratio` | `float` | `0.80` | 账户全局最大保证金占用比例上限（`(0, 1]`） |
| `slippage_ticks` | `int` | `1` | 方向性滑点跳数（按 `price_tick` + `Decimal` 对齐，`>= 0`） |
| `fee_multiplier` | `float` | `1.0` | 合约维表手续费率倍数（`>= 0`） |
| `lock_margin_mode` | `Literal["max_side", "both_sides"]` | `"max_side"` | 锁仓保证金模式（透传 F5 `FuturesAccountConfig`） |
| `warning_ratio` | `float` | `0.80` | 预警与 `auto_reduce` 减仓目标风险度（`> 0`） |
| `force_close_ratio` | `float` | `1.00` | 强平触发风险度（`>= warning_ratio`） |
| `force_close_policy` | `Literal["auto_reduce", "stop_on_liquidation"]` | `"auto_reduce"` | 触发强平后自动减仓继续或爆仓全平终止（FR-07） |
| `expiry_close_days_before` | `int` | `0` | 具体交割合约提前强平交易日数（`>= 0`，`0` 表示到期日收盘前） |

2. **`StrategyBacktestResult` 扩展字段**（`backend/app/backtest/strategy.py`，全部可选，默认 `None`）：
   - `futures_metrics: dict | None = None`：包含 PRD FR-12 要求的全部期货扩展指标：
     - 风险与资金：`max_risk_ratio`, `avg_margin_ratio`, `forced_liquidation_count`, `liquidated`, `liquidation_date`
     - 多空分项：`long_pnl`, `long_trades`, `long_win_rate`, `short_pnl`, `short_trades`, `short_win_rate`
     - 移仓与费用：`rollover_count`, `rollover_cost`, `close_today_fee`, `close_today_fee_ratio`, `total_commission`, `total_slippage`
     - 数据质量与拒单：`close_fallback_days`, `limit_reject_count`, `margin_reject_count`
   - `missing_data: dict | None = None`：结构化 fail-closed 诊断报告（见下表）。
   - `equity_curve` 每点在期货态追加：`margin_used`, `available_cash`, `risk_ratio`, `daily_mtm_pnl`, `cumulative_open_pnl`, `mark_basis`, `events`（当日发生的 `rollover` / `forced_liquidation` 标记）。
   - `trades` 每条成交记录在期货态包含：`side`（`long`/`short`）、`contract_symbol`（真实交割合约）、`signal_symbol`（主连代码或 `None`）、`lots`、`offset_flag`（`open`/`close_yesterday`/`close_today`/`close_mixed`）、`exit_reason`（9 种规范枚举）、`commission`、`slippage`、`realized_pnl`、`entry_date`、`exit_date`、`entry_price`、`exit_price`、`pnl_pct`、`duration`（保持对既有表格与统计字段的向后兼容）。

3. **结构化缺失数据报告 `FuturesMissingDataReport`**：
```json
{
  "invalid_symbols": [{"symbol": "RB999.SHFE", "reason": "999_index", "message": "RB999.SHFE 为品种加权指数，不可直接交易；请改用 888 主连或具体交割合约。"}],
  "missing_specs": [{"symbol": "RB2610.SHFE", "missing_fields": ["multiplier", "margin_ratio"]}],
  "missing_rollover": [{"main_symbol": "RB888.SHFE", "reason": "no_rollover_records"}],
  "missing_daily_bars": [{"symbol": "RB2605.SHFE", "missing_count": 3, "missing_dates": ["2026-03-02", "2026-03-03", "2026-03-04"], "date_ranges": ["2026-03-02 ~ 2026-03-04"]}],
  "missing_minute_bars": [{"symbol": "RB2605.SHFE", "missing_count": 2, "missing_trading_dates": ["2026-03-02", "2026-03-03"], "date_ranges": ["2026-03-02 ~ 2026-03-03"]}],
  "suggestions": ["前往离线导入", "检查数据源设置"]
}
```

#### 2.1.2 数据流设计

```mermaid
sequenceDiagram
    participant U as 用户/前端
    participant API as api/backtest.py
    participant W as worker.py (spawn)
    participant SVC as StrategyBacktestService
    participant FS as FuturesSimulator
    participant ACC as F5 FuturesAccount
    participant REPO as KlineRepository

    U->>API: GET /api/backtest/strategy/stream (asset_type=futures, ...)
    API->>W: run_worker_task("backtest", cfg)
    W->>SVC: run_with_evidence(cfg)
    SVC->>FS: preflight_futures_backtest(repo, cfg, strategy)
    FS->>REPO: get_futures_instruments() / get_futures_rollover() / get_futures_daily() [/ get_futures_minute()]
    alt 标的非法或数据缺失
        FS-->>SVC: raise FuturesMissingDataError(report)
        SVC-->>W: StrategyBacktestResult(error=..., missing_data=report)
        W-->>API: result (with error & missing_data)
        API-->>U: SSE event: error {message, missing_data}
    else 预检通过
        FS->>FS: 信号层: apply_futures_rollover_batch + 指标 + normalize_futures_signals
        loop 每个交易日 t (或分钟回放)
            FS->>ACC: 处理 T-1 待执行强平 (plan_force_liquidation / 全平)
            FS->>ACC: 换月与同日信号合并决策 + apply_order (真实合约 raw 价 + 涨跌停校验)
            FS->>ACC: 止损/止盈/到期强平 + apply_order
            FS->>ACC: 盘后 settle_day(settlement_price 或 close_fallback) + assess_risk()
            Note over FS,ACC: 若触发强平线 -> 登记 pending_force_close 至 T+1 开盘
        end
        FS-->>SVC: SimResult + futures_metrics
        SVC-->>W: StrategyBacktestResult
        W-->>API: result
        API-->>U: SSE event: done {result}
    end
```

#### 2.1.3 接口设计

1. **HTTP / SSE 接口变更**（`backend/app/api/backtest.py`，全部新增查询参数具默认值，旧调用方零改动）：
   - `POST /api/backtest/strategy/run`（`StrategyBacktestRequest`）、`GET /api/backtest/strategy/stream` & `POST /api/backtest/strategy/cancel`：
     - 新增可选参数：`rollover_adjust`, `roll_timing`, `position_sizing_mode`, `fixed_lots`, `margin_pct_per_trade`, `notional_pct_per_trade`, `max_margin_ratio`, `slippage_ticks`, `fee_multiplier`, `lock_margin_mode`, `warning_ratio`, `force_close_ratio`, `force_close_policy`, `expiry_close_days_before`。
     - `_make_job_key(...)`、`_make_opt_job_key(...)`、`_make_wf_job_key(...)` 在 `asset_type == "futures"` 时，除序列化全部期货参数外，还纳入轻量 `_futures_metadata_fingerprint(data_dir)`（`futures_instruments.parquet` / `futures_rollover.parquet` 的 `(mtime_ns, size)` 及 `preferences` 期货规格覆盖摘要），确保 `_JOB_TTL` 内修改合约规格或换月表后立即失效旧任务缓存（BR-09）；A 股 `job_key` 计算字符串完全不变。
     - `_BacktestJob` 与 `_finish_job` 新增 `missing_data: dict | None = None`；SSE `event: error` 在 `job.error`（优化/WFO）与 `job.result`（单次回测）分支统一透出 `{"message": str, "missing_data"?: FuturesMissingDataReport}`；同步 `POST /api/backtest/strategy/run` 在 `result.get("missing_data")` 非空时返回 HTTP 400 `{"message": ..., "missing_data": ...}`。
     - `strategy_stream` 中 `minute_fill` 的 A 股 Pro+ `Cap.KLINE_MINUTE_BATCH` / `earliest_minute_date()` 预检及 `_guard_minute_strategy_backtest` 仅在 `asset_type != "futures"` 时执行；期货分钟回测由 `preflight_futures_backtest` 按本地 `kline_futures_minute` 分区精确校验。
   - `GET /api/backtest/optimize-robust/stream` & `GET /api/backtest/walkforward/stream`：
     - 新增可选参数：`asset_type: str = "stock"` 及上述期货回测配置参数（统一经 `_opt_backtest_kwargs` 透传进 `backtest_kwargs` 并参与 `job_key` 计算）。
     - 若 `asset_type == "futures"` 且 `mode == "full"`，在接口层直接返回 HTTP 400（`"期货回测仅支持保证金持仓模式 (mode='position')"`）。
2. **内部服务契约**：
   - `BacktestEngine.simulate_futures(prepared: PreparedFuturesData, signals_df: pl.DataFrame, config: StrategyBacktestConfig, ...) -> FuturesSimOutput`
   - `preflight_futures_backtest(repo: KlineRepository, config: StrategyBacktestConfig, strategy: StrategyDef, *, product_overrides=None, contract_overrides=None) -> PreparedFuturesData`
   - `validate_minute_backtest_coverage(strategy, repo, start, asset_type)`：解除 `asset_type != "stock"` 限制，允许 `asset_type == "futures"`（交由期货 preflight 执行逐 `trading_date` 精确校验）。
3. **候选方案白名单**（`backend/app/backtest/candidates.py` & `frontend/src/pages/backtest/researchCandidates.ts`）：
   - `_CONFIG_FIELDS["strategy"]` 与 `STRATEGY_CONFIG_FIELDS` 追加上述 14 个期货配置键；
   - `_METRIC_FIELDS["strategy"]` 追加 `max_risk_ratio`, `rollover_count`, `rollover_cost`, `close_today_fee_ratio`, `forced_liquidation_count`, `liquidated`。

---

### 2.2 配置变更

无新增全局配置文件或环境变量。合约级/品种级用户覆盖沿用现有 `futures_instruments` 维表与 `preferences` 覆盖层（通过 `app.futures.specs.resolve_instrument_spec` 4 级优先级解析）；回测级参数全部为请求级入参并带 PRD 第 8 节规定的默认值。

---

### 2.3 分模块详细设计

#### 2.3.1 期货撮合器与预检模块（`backend/app/backtest/futures_simulator.py`）

- **职责与边界**：承接 `asset_type == "futures"` 的全部数据预检、换月排程、信号生成隔离、日线撮合、分钟撮合与期货报告汇总。不直接调用任何外部行情 SDK，仅通过 `KlineRepository` 读取本地标准化 Parquet/DuckDB 数据（BR-10）。
- **核心算法细节**：
  1. **换月排程构造（`build_active_contract_schedule`）**：
     - 对每个 `888` 主连，读取 `futures_rollover` 按 `trade_date` 升序排列。
     - 区间 `[start, end]` 内任一交易日 `d` 的活跃主力合约判定：
       - 若存在 `trade_date <= d` 的最近一条换月记录 `e`，则当日切换后活跃合约为 `e.to_symbol`；若 `e.trade_date == d`，当日同时产生换月事件 `(from_symbol=e.from_symbol, to_symbol=e.to_symbol)`；
       - **换月日开盘/收盘合约归属**：当 `roll_timing == "roll_close"` 时，换月日 `d` 开盘阶段（`open_t+1`）仍按 `from_symbol` 执行，收盘统一随旧仓按三分支合并决策移至 `to_symbol`；当 `roll_timing == "roll_open"` 时，开盘即切至 `to_symbol`；
       - 若 `d` 早于第一条换月记录 `e0.trade_date`，则当日活跃合约为 `e0.from_symbol`；
       - 若 `futures_rollover` 中该主连完全无记录，立即记入 `missing_rollover` 并 fail-closed；
       - 缺失日期区间合并 `_merge_date_ranges` 基于 `trading_dates` 下标连续性合并（`idx_cur == idx_prev + 1`），避免按自然日差误合并非连续工作日。
  2. **信号层执行与 F4 策略引擎对齐（`_generate_futures_signals`）**：
     - 严格防未来函数：复权前先按 `rollover_df.filter(pl.col("trade_date") <= window_end)` 截断未来换月记录，再调用 `apply_futures_rollover_batch`；
     - 支持 `polars_expr`、`python_history_legacy`、`minute_filter`、`composite` 四类后端（若遇 `matrix_native` 期货策略则显式报错提示不支持）；
     - 完整复用 F4 链路：`attach_futures_derived_metrics` → 指标计算（`StrategyDependencyResolver` + `compute_all`）→ `build_futures_basic_filter_expr` → 策略 `filter_fn`/`filter_history_fn` → `normalize_futures_signals` → `effective_scoring` 排序，确保与策略筛选候选集 100% 一致；
     - `target_position` 策略经 `derive_four_way_from_target_position` 转为四向信号后严格按**事件驱动语义**撮合（因涨跌停/保证金不足/强平导致持仓脱节后，后续无新状态跳变时不隐式补单）。
  3. **多标的 `mark_prices` 构造与涨跌停判定（`_build_mark_prices` / `_is_limit_blocked`）**：
     - 鉴于 F5 `FuturesAccount.apply_order` 强校验全部当前持仓合约的 `mark_prices`，每次下单统一通过 `_build_mark_prices(account, prepared, trade_date, price_field, override_prices=...)` 传入账户所有持仓合约的同阶段 raw 价（日线用当日 `open`/`close`，盘中止损时目标合约用止损价、其他持仓合约用当日 `open`；分钟级用当前分钟最新价且对暂未开盘持仓合约允许 `allow_stale_mark=True`）；
     - 涨跌停判定优先使用 bar 上的 `limit_up_price` / `limit_down_price`；若缺失则基于 `pre_settlement` 与 `spec.limit_ratio` 按 `price_tick` 向下/向上取整计算（`limit_up = floor_to_tick(pre_settlement * (1 + limit_ratio))`，`limit_down = ceil_to_tick(pre_settlement * (1 - limit_ratio))`）。
     - 若 `pre_settlement` 或 `limit_ratio` 缺失则不做误杀（无涨跌停约束日），与现行规则一致。
     - 买单（`open_long` / `close_short*`）：`raw_price >= limit_up - 1e-9` 或一字涨停（`open == high == low == close >= limit_up - 1e-9`）→ 拒单并 `limit_reject_count += 1`。
     - 卖单（`open_short` / `close_long*`）：`raw_price <= limit_down + 1e-9` 或一字跌停（`open == high == low == close <= limit_down + 1e-9`）→ 拒单并 `limit_reject_count += 1`。
  4. **换月日与同日信号合并（FR-04）**：
     - 针对持仓 `(from_symbol, side)` 在换月日 `t`：
       - 若同日存在同方向平仓信号（`exit_long` 对 `long`，`exit_short` 对 `short`）且无反手信号 → 仅平 `from_symbol`（`exit_reason="signal"`），不开 `to_symbol`；
       - 若同日存在反手开仓信号（`entry_short` 对 `long`，`entry_long` 对 `short`）→ 平 `from_symbol`（`exit_reason="reverse"`），直接在 `to_symbol` 按当前仓位模式开立反手仓位；
       - 否则 → 平 `from_symbol`（`exit_reason="rollover"`），再在 `to_symbol` 开立同方向等手数仓位（若保证金不足则按可用资金下调手数，不足 1 手则拒开并记 `margin_reject_count`）；若任一腿涨跌停封板，旧腿封板时整笔移仓顺延至下一交易日（登记 `pending_rollovers`），新腿封板时记录未完成移仓并在下一交易日补开；顺延日若旧合约无行情（如退市/缺失），fail-closed 报错提示补齐该合约顺延日行情。
  5. **多空标的价格止损/止盈/移动止盈（FR-05）**：
     - 全部基于**真实交割合约原始价格变动百分比**，与杠杆倍数解耦：
       - 多头：`stop_price = entry_price * (1 - stop_loss)`，`tp_price = entry_price * (1 + take_profit)`；激活移动止盈条件 `peak_high >= entry_price * (1 + activate)`，回撤止盈价 `peak_high * (1 - drawdown)`；
       - 空头：`stop_price = entry_price * (1 + stop_loss)`，`tp_price = entry_price * (1 - take_profit)`；激活移动止盈条件 `trough_low <= entry_price * (1 - activate)`，反弹止盈价 `trough_low * (1 + drawdown)`；
     - 同根日K同时触及止损与止盈时，保守按**止损优先**成交；若开盘跳空越过止损价，按 `raw_open` 成交。
  6. **盘后逐日盯市与次日开盘强平（FR-07, FR-08）**：
     - 每日撮合完毕后，构造 `prices={sym: SettlementPriceInput(settlement_price=bar["settlement_price"], close=bar["close"])}` 调用 F5 `res = account.settle_day(trade_date=t, specs=prepared.specs, prices=prices)`，直接消费 `res.mark_basis`（任一持仓合约为 `"close_fallback"` 则 `close_fallback_days += 1`）与 `res.risk`，不在回测层重写第二套降级逻辑；
     - 若 `res.risk.is_force_close` 或 `res.risk.is_bankrupt`：置 `pending_force_close = True`（绝不在 `t` 日回写订单）。
     - 次交易日 `t+1` 开盘最先以 `t+1` 开盘价执行 `account.assess_risk(...)` 复核：
       - 若跳空有利使风险度已回落至 `force_close_ratio` 以下且未穿仓 → 清除 `pending_force_close`，不产生强平事件与计数；
       - 否则：`auto_reduce` 调用 `account.plan_force_liquidation(target_ratio=config.warning_ratio, mark_prices=open_prices, specs=specs, slippage_ticks=config.slippage_ticks)` 逐条执行（封板则顺延），仅实际成交强平腿时记录 `forced_liquidation` 事件与计数；`stop_on_liquidation` 在 `t+1` 开盘全平，调用 `account.settle_day(trade_date=t+1, ...)` 完成终态落账后标记 `liquidated=True, liquidation_date=t+1` 并终止循环；
     - 若 `t` 为回测最后一日且触发强平/爆仓，记录 `liquidated` / 结清状态。
  7. **结果确定性（NFR-01）**：
     - 所有集合遍历（标的、持仓、信号排序）均采用确定性排序键（`(score_desc, symbol_asc)` 或 `sorted(...)`），严禁依赖 `set` 迭代顺序或 `datetime.now()`。

#### 2.3.2 回测编排与路由接线（`backend/app/backtest/strategy.py`, `engine.py`, `worker.py`）

- `StrategyBacktestService._run()` 在策略加载与 `StrategyEngine.validate_context` 之后，检测 `if config.asset_type == "futures": return self._run_futures(config, s, ...)`。
- `_run_futures()` 校验：
  - `config.mode == "full"` → 返回明确错误（`"期货回测仅支持保证金持仓模式 (mode='position')"`）；
  - `config.entry_fill == "open_t"` → 返回明确错误（`"期货日线回测仅支持 open_t+1 或 close_t 成交口径"`）；
  - `config.snapshot is not None` 或 `config.price_basis == "dynamic"` → 明确报错提示不支持；
  - 若外部（优化器/WFO）已传入 `prepared_futures: PreparedFuturesData`，直接复用并按 `[config.start, config.end]` 切片 `trading_dates` 且按 `trade_date <= config.end` 截断 `rollover_df` 后生成信号，否则现场执行 `preflight_futures_backtest(...)`；
  - 当 `result_policy` 为 `BacktestResultPolicy.optimizer_trial` 时，可省略 `trades`/`equity_curve` 列表以节省序列化开销，但始终保留轻量的 `futures_metrics` 字典供优化/WFO 聚合；
  - 捕获 `FuturesMissingDataError` → 返回 `StrategyBacktestResult(run_id=..., config=..., error=str(exc), missing_data=exc.missing_data)`；
  - 调用 `self.engine.simulate_futures(...)` 产出 `StrategyBacktestResult`，补齐 `strategy_info` 与 `elapsed_ms`。
- `worker.py`：`BacktestWorkerError` 增加 `missing_data: dict | None = None`；`_worker_entry` 捕获 `FuturesMissingDataError` 时向 `event_queue` 写入 `{"type": "error", "code": "FUTURES_MISSING_DATA", "message": str(exc), "missing_data": exc.missing_data}`（不拼 Python traceback）；`run_worker_task` 收到该 `code` 时抛出携带 `missing_data` 的 `BacktestWorkerError`，由 `api/backtest.py` 写入 `_BacktestJob.missing_data` 并经 SSE `event: error` 推送。

#### 2.3.3 分钟级期货回测适配（`futures_simulator.py` + `strategy.py` + `api/backtest.py`）

- 解除 `validate_minute_backtest_coverage`（`strategy.py:99`）和 `_guard_minute_strategy_backtest`（`api/backtest.py`）对 `asset_type == "futures"` 的拦阻。
- **高效覆盖预检**：外层按 `trading_date` 遍历，单日仅执行一次轻量 `scan_futures_minute_parquet(...).select("symbol").unique()` 校验当日全部必需合约（10 品种×250 天由 2500 次 IO 降至 250 次）。
- `FuturesSimulator.run_minute()` 按 `trading_date` 逐日推进：
  - 日线窗口：`signal_panel.filter(pl.col("date") < t)`，确保零未来函数；
  - 分钟分区：读取 `repo.get_futures_minute(trading_date=t, symbols=sorted(active_contracts_on_t | held_position_symbols), period=period)`（必须包含顺延未移仓的旧持仓合约），按 `datetime` 升序排列（夜盘 21:00–23:59 → 凌晨 00:00–02:30 → 日盘 09:00–15:15 均为单调递增的 naive 北京墙钟 `datetime`，绝不套用 +8h 折算）；
  - **`trade_date` 不变量**：所有 `account.apply_order(...)` 统一传入 **`trade_date=t`**（即 `trading_date`，绝不传 `bar.datetime.date()`），避免跨零点夜盘 21:00 触发 F5 `STALE_TRADE_DATE`；夜盘开仓 + 同 `trading_date` 日盘平仓共用 `trade_date=t`，自动按今仓计收 `close_today_fee`；
  - **主连 `minute_filter` `symbol` 对齐**：对 `888` 主连标的，在调用 `filter_minute_history_fn(history, params, daily=...)` 前将当日活跃真实合约分钟K的 `symbol` 映射为对应 `signal_symbol`（`888` 主连）以与 `daily` 窗口对齐，撮合下单时再经 `active_contract[(signal_symbol, t)]` 路由至真实交割合约 raw 价；
  - `roll_open` 在 `t` 首根有效分钟K开盘价移仓（有夜盘即 21:00，无夜盘即 09:00）；`roll_close` 在 `t` 末根有效分钟K收盘价移仓；
  - 盘中 `minute_filter` 策略每根分钟K评估信号，下一根分钟K开盘价成交；`minute_fill=true` 模式在日线信号驱动开平的基础上，逐分钟检查止损/止盈与盘中风险度（`assess_risk` 触达 `force_close_ratio` 时在下一根分钟K开盘价执行强平；若已是当日最后一根分钟K，则延至次交易日首根分钟开盘）；
  - 日终调用 F5 `account.settle_day(trade_date=t, specs=prepared.specs, prices=settlement_inputs)` 执行逐日盯市。

#### 2.3.4 稳健优化与滚动样本外检验（`optimizer.py`, `robust_optimizer.py`, `walkforward.py`, `api/backtest.py`）

- **参数透传与缓存键隔离**：`_OPT_BT_FIELDS` 与 `_opt_backtest_kwargs` 纳入 `asset_type` 及全部期货配置字段；`_make_opt_job_key` / `_make_wf_job_key` 经 `bt_sig` 自动包含期货维度与 `_futures_metadata_fingerprint(data_dir)`（BR-09）。
- **一次预检 + 共享准备（防子窗泄漏）**：
  - 在 `StrategyOptimizer.optimize()`、`RobustOptimizeService.robust_optimize()`、`WalkForwardService.run()` 开头，当 `backtest_kwargs.get("asset_type") == "futures"` 时：
    1. 校验 `mode != "full"`（否则抛 `ValueError`）；
    2. 对全区间 `[cfg.start, cfg.end]` 调用一次 `preflight_futures_backtest(...)` 生成不可变 `PreparedFuturesData`（含未复权 `raw_signal_panel` 与原始 `rollover_df`；缺数立即抛 `FuturesMissingDataError` 终止任务并经 `worker.py` 返回结构化 `missing_data`）；
    3. 缓存指纹 `cache_fingerprint` 包含 `(asset_type, rollover_adjust, instruments_mtime_hash, rollover_mtime_hash, prefs_override_hash, futures_cfg_hash)`；
    4. 各参数组合 / 各段 / 各折调用 `service.run(..., prepared_futures=prepared_futures)`，按子窗口 `[sub_start, sub_end]` 切片 `trading_dates` 并按 `trade_date <= sub_end` 截断 `rollover_df` 现场复权，零重复扫盘且零未来函数泄漏。
- **结果行风控列与聚合规则**：`RobustOptimizeService` 对 K 段各段 `res.futures_metrics` 按确定性口径聚合（`max_risk_ratio` 取各段 `max`，`rollover_cost` / `forced_liquidation_count` 取 `sum`，`close_today_fee_ratio` 按 `sum(close_today_fee)/sum(total_commission)` 加权计算，`liquidated` 取 `any`）；`WalkForwardService` 在每折 `oos_stats` 中附加该折 OOS 的期货风控指标。

#### 2.3.5 前端回测页全量适配（`frontend/src/`）

- **`lib/api.ts` & `lib/backtestTask.ts` & `lib/robustTask.ts` & `lib/walkforwardTask.ts` & `lib/queryKeys.ts`**：
  - 新增 `FuturesMissingDataReport`、`FuturesMetrics`、`FuturesBacktestParams` 接口；扩展 `StrategyBacktestTrade` 与 `StrategyBacktestResult`。
  - `BacktestTask`、`RobustTask`、`WalkForwardTask` 统一增加 `missingData: FuturesMissingDataReport | null`；三者均补齐 HTTP 400 pre-flight probe（兼容 `detail` 为字符串或 `{message, missing_data}` 对象）与 SSE `error` 事件中的 `missing_data` 解析。
  - `startBacktest` / `startRobustOptimize` / `startWalkForward` 透传全部期货参数（仅在 `asset_type === 'futures'` 时拼入 query string，A 股 URL 与 job_key 零变化）。
- **`pages/backtest/components/FuturesBacktestConfigSection.tsx`（新增）**：
  - 承载 PRD UI-01 期货专属配置分组（复权方式、仓位模式与数值、成交/换月时点、滑点跳数/费率倍数、分钟回测开关、锁仓保证金模式、强平策略与预警/强平阈值）；
  - 选择 `close_t` 时展示 `COPY-07` 风险提示；自动隐藏 A 股印花税、`slippage_bps` 与 `mode="full"`。
- **`pages/backtest/components/FuturesMetricsAndDiagnostics.tsx`（新增）**：
  - `FuturesAlertBanners`：按需展示 `COPY-04`（结算价降级黄条）、`COPY-05`（强平自动减仓橙/红条）、`COPY-06`（爆仓终止红条）；
  - `FuturesMetricsBar`：紧凑展示最高风险度（`>= 80%` 警告色、`>= 100%` 危险色）、多头盈亏/胜率、空头盈亏/胜率、移仓次数与成本、平今费占比、涨跌停/保证金拒单次数（全 `.mono` 等宽字体）；
  - `FuturesMissingDataPanel`：展示 `COPY-01` / `COPY-02`，分块渲染 `invalid_symbols`（`COPY-09`）、`missing_specs`、`missing_rollover`、`missing_daily_bars` / `missing_minute_bars`（`COPY-03`），底部提供「前往离线导入」与「检查数据源设置」快捷按钮（`COPY-08`）。
- **`pages/backtest/charts/StrategyNavChart.tsx`（增量扩展）**：
  - 当 `result.futures_metrics != null` 且曲线点包含 `risk_ratio` 时，图例新增「风险度 (%)」开关，以独立左轴虚线/面积叠加展示，并在换月日与强平日标注事件点；A 股回测视图零变化。
- **`pages/backtest/StrategyBacktest.tsx`、`StrategyOptimizer.tsx`、`StrategyWalkForward.tsx`、`researchCandidates.ts`**：
  - `StrategyBacktest.tsx`：支持市场筛选 / 自动识别选中策略的 `asset_types` 进入期货配置态，切换资产时重置不兼容局部参数；交易明细表在期货态渲染方向徽标（红多/绿空）、真实合约+主连副标、开平/换月/强平/到期标签与手数/手续费/滑点；候选方案「保存」与「载入复测」完整还原 `asset_type="futures"` 与全部期货参数。
  - `StrategyOptimizer.tsx` & `StrategyWalkForward.tsx`：选中期货策略时展示精简期货参数折叠区、隐藏 `mode="full"`、透传期货参数至后端 SSE，并在结果表追加「最高风险度」「移仓成本」「强平次数」列及 `FuturesMissingDataPanel` 错误展示。

---

### 2.4 供评审的代码设计（for review check）

因本次涉及核心撮合器、换月/信号合并状态机、日终盯市与次日强平、分钟回放、优化器共享准备及 API/Worker 透传等跨模块高风险逻辑，完整代码骨架、签名、核心分支与待审问题已按规范拆出至同目录附录：

- **[供评审的代码设计附录（CODE_DESIGN.md）](CODE_DESIGN.md)**
  - §1 `backend/app/backtest/futures_simulator.py`：数据结构、Preflight 预检、换月排程、日线撮合主循环（强平 → 换月合并 → 止损止盈 → 到期 → `settle_day`）与分钟回放骨架；
  - §2 `backend/app/backtest/strategy.py` & `engine.py`：`StrategyBacktestConfig` / `StrategyBacktestResult` 扩展与路由接线；
  - §3 `backend/app/api/backtest.py` & `worker.py` & `candidates.py`：参数透传、`job_key` 隔离、`missing_data` 错误通道与白名单扩展；
  - §4 `backend/app/backtest/optimizer.py` & `robust_optimizer.py` & `walkforward.py`：`PreparedFuturesData` 共享准备与缓存指纹；
  - §5 `frontend/src/lib/api.ts` & `backtestTask.ts`：TypeScript 契约与 `missing_data` 解析。

---

## 3. 风险评估

| 风险与触发条件 | 影响 | 缓解措施 | 验证方式 |
| --- | --- | --- | --- |
| R-01 盘后强平在当日 `settle_day` 后直接下单 | 触发 F5 `FuturesAccount` 的 `STALE_TRADE_DATE` 拒单，或引入当日已知结算价反推当日成交的未来函数 | `T` 日盘后仅设置 `pending_force_close=True`，严格在 `T+1` 开盘执行强平（分钟级在下一分钟开盘执行）；`T+1` 封板则顺延 | 单元测试 AC-06（含封板顺延与末日边界） |
| R-02 `888` 主连复权价泄漏到撮合/止损/盯市 | 移仓价差导致虚高/虚低成交价与错误保证金占用 | 信号层与撮合层物理分表：信号层产出 `(signal_symbol, date, four_way_signals)`，撮合层按 `active_contract_schedule` 从 `raw_daily_by_contract` 读取未复权 OHLC/结算价 | 单元测试 AC-01（构造大价差样本断言成交价 == 真实合约 raw 价 + 滑点） |
| R-03 夜盘 `00:00–02:30` 分钟时间被误加 8 小时 | 凌晨夜盘被错排到日盘 08:00–10:30，破坏时间因果顺序 | `FuturesSimulator.run_minute()` 直接使用 `kline_futures_minute` 的北京墙钟 naive `datetime`，不调用 A 股 `_trigger_hhmm` 启发式折算 | 集成测试 AC-09（跨零点夜盘 21:00→02:30→09:00 排序与平今费率断言） |
| R-04 换月日同日出现平仓/反手信号导致多余移仓磨损 | 产生“平旧开新 + 同日平今”双重高额平今手续费与滑点 | 换月日先读取当日信号执行三分支合并决策（仅平旧 / 平旧开反手新 / 平旧开同向新） | 单元测试 AC-02 三分支精确数值断言 |
| R-05 优化/WFO 跨模式或规格变更串缓存 | 修改合约规格、换月表或强平配置后读到旧缓存结果 | `job_key` 与 `PreparedFuturesData.cache_fingerprint` 纳入 `asset_type`、期货参数及 `futures_instruments`/`futures_rollover` 文件 mtime+size 摘要 | 集成测试 AC-10（改参数/改规格断言结果更新不串缓存） |
| R-06 新增字段破坏 A 股/ETF 历史候选或 API 兼容 | 旧候选方案加载报错、A 股回测 `job_key` 或结果变化 | 全部新增字段提供向后兼容默认值；A 股路径不改 `job_key` 拼串、不进 `futures_simulator` | 全量现有回测/优化/WFO/候选 pytest + `pnpm build`（AC-12） |

---

## 4. 兼容性考量

| 端与版本/协议组合 | 是否兼容及依据 | breaking change / 旧端行为 | 是否需配套发版与上线顺序 |
| --- | --- | --- | --- |
| 既有 A 股 / ETF 回测、优化、WFO 请求 | 100% 兼容。所有新增参数均为可选且默认保持原行为；`asset_type != "futures"` 时走原 `LegacySimulator` 与原 `job_key`。 | 无 breaking change | 无需特殊顺序 |
| 既有历史 `ResearchCandidate` JSON 文件 | 100% 兼容。仅扩展白名单，旧候选缺期货字段时前端与后端按默认值回填。 | 无 breaking change | 无需数据迁移 |
| 既有 `futures_instruments` / `futures_rollover` / `kline_futures_*` Parquet | 100% 兼容。直接复用 F1 已落盘 schema，不修改 Parquet 结构。 | 若历史本地数据缺换月表或底层合约 raw K线，新引擎按 BR-08 fail-closed 提示补数，不静默运行。 | 无需 Parquet 迁移 |
| 前后端同步更新 | 前端期货配置与诊断面板依赖后端新增参数与 `missing_data`/`futures_metrics` 字段。 | 旧前端若连新后端仍可正常跑 A 股；期货功能需前后端同批发布。 | 同仓前后端同批发布 |

---

## 5. 任务分解

| 任务 | 关联模块/决策 | 变更文件（新增/修改） | 前置依赖 | 交付物与验收条件 |
| --- | --- | --- | --- | --- |
| T1 期货预检、换月排程与日线撮合内核 | D-01, FR-01~FR-09, FR-12 | 新增 `backend/app/backtest/futures_simulator.py` | F1/F4/F5 已就绪 | 完成 `preflight_futures_backtest`、`FuturesMissingDataError`、`PreparedFuturesData`、日线撮合主循环与 `futures_metrics` 汇总；通过 AC-01~AC-08 单元测试 |
| T2 期货分钟级回放与精确撮合 | D-05, FR-10, BR-07 | 修改 `backend/app/backtest/futures_simulator.py`、`backend/app/backtest/strategy.py` | T1 | 完成 `run_minute()`（`minute_filter` + `minute_fill`、夜盘北京墙钟、夜盘换月、`trading_date` 覆盖强检）；通过 AC-09 集成测试 |
| T3 回测服务、引擎、Worker、候选与 API 接线 | D-02, D-03, FR-01, FR-09, FR-14 | 修改 `backend/app/backtest/strategy.py`、`backend/app/backtest/engine.py`、`backend/app/backtest/worker.py`、`backend/app/backtest/candidates.py`、`backend/app/api/backtest.py` | T1, T2 | 完成 `StrategyBacktestConfig`/`Result` 扩展、路由接线、SSE `missing_data` 透传、候选白名单扩展；通过 API 正反例与 A 股零回归测试 |
| T4 期货稳健优化与 WFO 适配 | D-04, FR-11, BR-09 | 修改 `backend/app/backtest/optimizer.py`、`backend/app/backtest/robust_optimizer.py`、`backend/app/backtest/walkforward.py`、`backend/app/api/backtest.py` | T3 | 完成共享 `PreparedFuturesData` 预检/缓存隔离、`mode="full"` 拒跑、结果行风控指标；通过 AC-10 集成测试 |
| T5 前端契约、任务管理与独立期货组件 | D-06, FR-13, UI-01 | 修改 `frontend/src/lib/api.ts`、`frontend/src/lib/backtestTask.ts`、`frontend/src/lib/robustTask.ts`、`frontend/src/lib/walkforwardTask.ts`、`frontend/src/lib/queryKeys.ts`、`frontend/src/pages/backtest/researchCandidates.ts`；新增 `frontend/src/pages/backtest/components/FuturesBacktestConfigSection.tsx`、`FuturesMetricsAndDiagnostics.tsx` | T3 | 完成 TS 类型、三类 SSE 任务的 HTTP 400 / `missing_data` 解析、期货参数分组、指标栏与缺失数据诊断面板 |
| T6 前端回测主视图、净值图与验证页集成 | FR-13, UI-01, UI-02, NFR-04 | 修改 `frontend/src/pages/backtest/StrategyBacktest.tsx`、`frontend/src/pages/backtest/charts/StrategyNavChart.tsx`、`frontend/src/pages/backtest/StrategyOptimizer.tsx`、`frontend/src/pages/backtest/StrategyWalkForward.tsx` | T4, T5 | 完成策略/验证页期货态切换、风险度副轴、多空/换月交易明细、候选方案还原；`pnpm build` 零错误并通过前端单测与浏览器暗/亮色及窄屏核验（AC-11） |
| T7 全量回归与验收测试补齐 | NFR-01~NFR-03, AC-01~AC-12 | 新增 `backend/tests/test_futures_backtest.py`、`backend/tests/test_futures_backtest_minute.py`、`backend/tests/test_futures_optimize_wfo.py`、`frontend/src/pages/backtest/components/FuturesMetricsAndDiagnostics.test.tsx` | T1~T6 | 运行 `uv run pytest`、`uv run ruff check`、`pnpm build`、`git diff --check` 全绿；确认确定性与性能基准达标 |

> **测试计划缺口说明**：当前 Feature 尚未生成独立业务测试计划（`test/TEST_PLAN.md`）。本次新增了期货多空保证金撮合、跨进程 SSE `missing_data` 诊断通道、夜盘分钟回放及优化/WFO 期货模式，建议在方案评审确认后按需补充业务验收测试计划（覆盖 AC-01~AC-12 的端到端与 UI 交互场景）。
