# 期货多空策略引擎与盘中监控告警 技术方案

> Feature：996 | 有效需求来源：[spec/PRD.md](../spec/PRD.md)（2026-12-06 修订版）· [CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) | Profile：standard | 模板：`mai-specs/_templates/TECH_DESIGN.tmpl.md` | 代码基线：`feat/futures-support @ dbee6071` | 状态：待复评（已按 [design_review.md](../review/design_review.md) 闭环 P0-1 / P1-1 / P1-2 / P2-1）

[返回需求简报](../BRIEF.md) · [供评审代码附录](CODE_DESIGN.md)

---

## 需求依据与验收

本方案唯一有效产品需求与验收来源为 [PRD（spec/PRD.md）](../spec/PRD.md)，对应总纲第四阶段（`F4: futures-strategy-and-monitor`）：

- **功能需求范围**：`FR-01` ~ `FR-11`（四向多空信号契约与种子策略、期货专属基础过滤、主连 `888` 换月复权与降级、策略筛选页「期货」双子视图、盘中/夜盘多空策略监控、昨结涨跌停与持仓量异动、合约临近到期与主力换月提醒、`trading_date` 去重与重启恢复、策略设置与监控中心 UI 适配、A 股/ETF/指数零回归）。
- **硬性业务与非功能约束**：`BR-01` ~ `BR-08`、`NFR-01` ~ `NFR-04` 及总纲 §2 架构红线（L3 原生融合、零品种硬编码、昨结算价基准、按手计量、信号与撮合分离、夜盘 `trading_date` 归属、轮询热路径零阻塞）。
- **验收映射**：覆盖 `AC-01` ~ `AC-12`，详见第 5 节任务分解与验收条件。
- **不做范围**：双向今昨仓/保证金/逐日盯市账务内核（F5）、期货保证金回测撮合（F6）、期货模拟盘与自动跟单（F7）、实盘/CTP 下单。

---

## 1. 方案概述

### 1.1 设计目标和设计原则

- **最小必要复杂度（MVP）**：以「高内聚期货领域模块 + 核心热点最小接线」落地全部业务闭环，不另起平行策略引擎、监控引擎或告警通道。
- **最大化复用现有能力**：
  - 复用 F1 `backend/app/futures/{symbols,sessions,rollover}.py` 的代码解析、夜盘 `trading_date` 归属与 `apply_rollover_adjustment` 复权计算；
  - 复用 F3 `backend/app/indicators/futures_pipeline.py` 与 `FuturesQuoteWorker` 实时增量快照；
  - 复用既有 `MonitorRuleEngine`、`AlertStore`（`alerts.jsonl` + SSE 广播）、`QuoteService` 异步线程池（`_WEBHOOK_EXECUTOR` / `_SYSNOTIFY_EXECUTOR`）及 `/api/instruments/search?asset_types=futures`（已原生支持 `futures` 维表搜索）；
  - 复用前端 `StrategyCard`、`FuturesQuotesPanel`、`StockPreviewDialog`、`SignalPicker`、`RuleEditor` 与 `custom/monitor/Page.tsx`。
- **强隔离与零回归**：A 股/ETF/指数策略执行路径、默认基础过滤、历史 `strategy_overrides/*.json` / `monitor_rules/*.json` 解析行为保持 100% 不变。

### 1.2 整体架构

```mermaid
flowchart TB
    subgraph Domain["高内聚期货域（新增）"]
        FSC["backend/app/futures/strategy_contract.py\n四向信号归一化 / target_position 跃迁\n期货基础过滤 / 主连批量换月复权"]
        FSEED["backend/app/strategy/seeds_futures/\nfutures_dual_ma_trend.py\n通用双均线多空种子策略"]
    end

    subgraph StrategyChain["策略执行与筛选链路（最小接线）"]
        SS["ScreenerService\n期货 enriched 历史加载\n主连复权 + 维表关联 + 缓存键含 rollover_adjust"]
        SE["StrategyEngine\n默认过滤分流 / 四向信号收集\nStrategyResult 扩展字段"]
        SAPI["api/strategy.py & api/screener.py\n配置保存清缓存 / 降级元数据透传"]
    end

    subgraph MonitorChain["夜盘/日盘监控告警链路（最小接线）"]
        FQW["FuturesQuoteWorker\non_snapshot 回调（enriched_df, trading_date, degraded_syms）"]
        QS["QuoteService._evaluate_futures_monitors\n零规则短路 / 异步投递 Webhook & 系统通知"]
        MRE["MonitorRuleEngine\n期货策略四向事件 / 持仓异动 / futures_lifecycle\ntrading_date 去重 + AlertStore 重启恢复"]
        AS["AlertStore (alerts.jsonl + SSE)"]
    end

    subgraph UI["前端视图（最小增量）"]
        SCR["Screener.tsx + FuturesStrategyTable.tsx\n期货二级切换: 策略筛选 | 行情列表"]
        SSD["StrategySettingsDialog.tsx\n期货过滤项 + 主连复权 + 四向信号"]
        MON["RuleEditor.tsx + custom/monitor/Page.tsx\n期货资产选项 / futures_lifecycle / 红绿多空告警"]
    end

    SS --> FSC
    SE --> FSC
    FSEED -.-> SE
    SS --> SE --> SAPI --> SCR
    SAPI --> SSD

    FQW --> QS --> MRE --> AS
    MRE --> SE
    QS --> AS
    AS -.SSE.-> MON
```

### 1.3 关键决策与 Review 索引

| 决策 | 推荐及理由 | 代价与备选 | 待判断事项/确认状态 | 详情 |
| ---- | ---------- | ---------- | ------------------- | ---- |
| **D1：期货策略域逻辑独立成模块** | 新增 `backend/app/futures/strategy_contract.py` 承接四向信号归一化、`target_position` 跃迁、期货基础过滤与主连批量换月复权，`engine.py`/`screener.py` 仅做薄接线 | 代价：新增 1 个领域模块；备选是在 `engine.py` 内直接塞入大量 `if asset_type == "futures":` 分支，但会污染 2000 行的核心热点并违背总纲 §2.1 | 已确定（符合总纲红线） | [2.3.1](#231-期货策略契约与多空引擎) · [CODE_DESIGN §1](CODE_DESIGN.md#1-期货策略契约与多空归一化) |
| **D2：主连复权前置到指标计算之前** | 在 `ScreenerService` 读取期货历史日K后、调用 `compute_indicators` / `compute_signals` **之前**，对 `888` 主连按 `rollover_adjust`（默认 `back_diff`）执行换月复权；并将 `rollover_adjust` 纳入 `_history_cache` 缓存键 | 代价：同一 `(date, lookback)` 在不同复权口径下各缓存一份（期货合约数仅数百，内存开销极低）；备选是策略内自行复权，但会导致 MA/MACD/BOLL 等指标仍基于跳空原价，违背 BR-03 | 已确定 | [2.3.2](#232-主连换月复权与-screenerservice-适配) · [CODE_DESIGN §2](CODE_DESIGN.md#2-主连批量换月复权与降级) |
| **D3：期货监控接入 `FuturesQuoteWorker` 回调** | `FuturesQuoteWorker` 新增 `on_snapshot(enriched_df, trading_date, degraded_syms)` 回调，由 `QuoteService._evaluate_futures_monitors` 统一调度 `MonitorRuleEngine`、`AlertStore` 及既有异步 `_WEBHOOK_EXECUTOR`/`_SYSNOTIFY_EXECUTOR` | 代价：需确保评估异常与耗时隔离在 `_poll_once` 的非持锁段；备选是另起独立定时线程轮询快照，但会增加线程与状态同步复杂度且无法与最新快照精准对齐 | 已确定（复用既有异步线程池） | [2.3.3](#233-期货盘中夜盘监控与生命周期提醒) · [CODE_DESIGN §3](CODE_DESIGN.md#3-期货监控规则引擎与重启恢复) |
| **D4：重启去重恢复直读 `AlertStore`** | 进程启动（及首次评估）时由 `MonitorRuleEngine.restore_futures_dedup_state(data_dir, trading_date)` 扫描 `alerts.jsonl` 最近 2 天记录，恢复当前 `trading_date` 的已发期货去重键，不新增 SQLite/JSON 状态文件 | 代价：每次期货 `AlertEvent` 需多存 2 个轻量字段（`asset_type`、`trading_date`）；备选是单独落盘 `futures_dedup.json`，但多一份状态文件会增加并发写入与不一致风险 | 已确定（MVP 零新文件） | [2.1.1](#211-数据结构设计) · [CODE_DESIGN §3](CODE_DESIGN.md#3-期货监控规则引擎与重启恢复) |
| **D5：预置期货种子策略独立目录与幂等标记** | 新增 `backend/app/strategy/seeds_futures/futures_dual_ma_trend.py`，由 `seed_futures_builtins(data_dir)` 搭配 `.futures_seeded_v1` 一次性种入 `data/strategies/custom/`，与股票去内置化 `.seeded_v1` 完全解耦 | 代价：启动时多一次标记文件检查（< 0.1ms）；备选是混入现有 `seeds/` 目录，但新装环境 `.seeded_v1` 会跳过股票种子导致期货种子无法开箱体验 | 已确定 | [2.3.1](#231-期货策略契约与多空引擎) |

---

## 2. 详细设计方案

### 2.1 核心结构设计

#### 2.1.1 数据结构设计

1. **策略定义与执行结果扩展（`backend/app/strategy/engine.py`，全部带默认值向后兼容）**：
   - `DEFAULT_FUTURES_BASIC_FILTER`：
     ```python
     DEFAULT_FUTURES_BASIC_FILTER: dict = {
         "exchanges": ["SHFE", "DCE", "CZCE", "INE", "GFEX", "CFFEX"],
         "contract_types": ["main"],
         "volume_min": None,
         "volume_max": None,
         "open_interest_min": None,
         "open_interest_max": None,
         "min_days_to_expire": None,
     }
     ```
   - `StrategyDef` 新增可选字段：
     - `entry_long_signals: list[str] = field(default_factory=list)`
     - `exit_long_signals: list[str] = field(default_factory=list)`
     - `entry_short_signals: list[str] = field(default_factory=list)`
     - `exit_short_signals: list[str] = field(default_factory=list)`
     - `rollover_adjust: str = "back_diff"`（仅对 `futures` 策略有意义，枚举 `back_diff` / `back_ratio` / `raw`）
   - `StrategyDataContext` 新增可选字段：
     - `rollover_adjust_applied: str | None = None`
     - `rollover_adjust_degraded_symbols: tuple[str, ...] = ()`
   - `StrategyResult` 新增可选字段：
     - `entry_long_hits: list[dict] = field(default_factory=list)`
     - `exit_long_hits: list[dict] = field(default_factory=list)`
     - `entry_short_hits: list[dict] = field(default_factory=list)`
     - `exit_short_hits: list[dict] = field(default_factory=list)`
     - `rollover_adjust_applied: str | None = None`
     - `rollover_adjust_degraded: bool = False`
     - `rollover_adjust_degraded_symbols: list[str] = field(default_factory=list)`
   - 期货策略结果行（`StrategyResult.rows[i]`）附加标准列：
     `signal_direction`（`entry_long` / `exit_long` / `entry_short` / `exit_short` / `None`）、`signal_directions`（`list[str]`，反手时如 `["exit_short", "entry_long"]`）、`target_position`（`1` / `-1` / `0` / `None`）、`exchange`、`contract_type`、`open_interest`、`oi_change`、`days_to_expire`（具体交割合约为非负/整数自然日差，`888/999` 为 `None`）。

2. **策略覆盖配置（`data/user_data/strategy_overrides/{id}.json`）**：
   - 复用现有 JSON 结构，按需新增可选键：`rollover_adjust`、`entry_long_signals`、`exit_long_signals`、`entry_short_signals`、`exit_short_signals`；`basic_filter` 存期货键。缺失时完全回退策略默认值（BR-08）。

3. **监控规则模型（`backend/app/strategy/monitor_rules.py` + `backend/app/api/monitor_rules.py`）**：
   - `RULE_TYPES` 新增 `"futures_lifecycle"`；
   - `SCOPES` 新增 `"all_main"`（仅 `asset_type == "futures"` 可用）；
   - `STRATEGY_NOTIFY_EVENTS` 新增 `"entry_long"`, `"exit_long"`, `"entry_short"`, `"exit_short"`；
   - `RuleModel` 新增可选字段（均带默认值，存量 JSON 零迁移）：
     - `notify_expire: bool = True`（`futures_lifecycle` 专属）
     - `notify_rollover: bool = True`（`futures_lifecycle` 专属）
     - `expire_lead_days: int = 10`（`futures_lifecycle` 专属，范围 `1–60`）
   - `ALLOWED_FIELDS`（`backend/app/strategy/custom_signals.py`）新增期货字段：
     `"open_interest"`, `"oi_change"`, `"oi_change_pct"`, `"pre_settlement"`, `"settlement_price"`。

4. **告警事件（`AlertEvent` in `alerts.jsonl` & SSE）**：
   - 期货告警附加可选字段：
     - `asset_type: "futures"`
     - `trading_date: "YYYY-MM-DD"`（权威期货交易日，用于前端展示与重启恢复去重）
     - `pre_settlement_degraded?: bool`（仅当 `pre_settlement` 缺失降级按 `prev_close` 评估时为 `True`）

#### 2.1.2 数据流设计

**链路 A：期货策略执行与主连复权降级**
```mermaid
sequenceDiagram
    participant UI as Screener.tsx
    participant API as api/strategy.py
    participant SS as ScreenerService
    participant FSC as futures/strategy_contract.py
    participant SE as StrategyEngine

    UI->>API: POST /api/strategies/run {asset_type:"futures", strategy_id, as_of}
    API->>SS: build_strategy_context(engine, as_of, [sid], overrides_map)
    SS->>SS: 读取 kline_futures_daily_enriched 历史窗口 + futures_rollover + futures_instruments
    SS->>FSC: apply_futures_rollover_batch(df_hist, rollover_df, method=rollover_adjust)
    FSC-->>SS: (adjusted_df, applied_method, degraded_888_symbols)
    SS->>SS: compute_indicators + compute_signals + attach oi_change_pct + join instruments(days_to_expire)
    SS-->>API: StrategyDataContext(current, history, rollover_adjust_applied, degraded_symbols)
    API->>SE: engine.run(sid, context, overrides)
    SE->>FSC: build_futures_basic_filter_expr(df, bf, as_of)
    SE->>SE: 执行策略 filter / filter_history
    SE->>FSC: normalize_futures_signals(df, strategy_id, legacy_entry/exit)
    SE->>SE: 通用评分排序 + 填充 4 向 hits & 降级元数据
    SE-->>API: StrategyResult
    API-->>UI: JSON 响应（含 rows, signal_direction, rollover_adjust_degraded）
```

**链路 B：夜盘/日盘期货实时监控与重启去重恢复**
```mermaid
sequenceDiagram
    participant FQW as FuturesQuoteWorker
    participant QS as QuoteService
    participant MRE as MonitorRuleEngine
    participant AS as AlertStore
    participant EXEC as _WEBHOOK_EXECUTOR / _SYSNOTIFY_EXECUTOR

    FQW->>FQW: 拉取快照 -> compute_futures_enriched_incremental -> 原子合并 _latest_quotes
    FQW->>QS: on_snapshot(enriched_df, trading_date, degraded_syms)
    QS->>MRE: has_asset_rules("futures")?
    alt 无启用期货规则
        MRE-->>QS: False（< 1ms 短路返回）
    else 存在启用期货规则
        QS->>QS: 补充 oi_change_pct / _pre_settlement_degraded / 维表 name,exchange,contract_type
        QS->>MRE: evaluate(df, asset_type="futures", trading_date=td)
        QS->>MRE: evaluate_futures_lifecycle(trading_date=td)
        MRE->>MRE: 按 trading_date 去重 + monotonic cooldown_seconds 冷却
        MRE-->>QS: events[]
        QS->>AS: append_many(data_dir, events)（落盘 + SSE 广播）
        QS->>QS: _broadcast_alerts(events)
        QS->>EXEC: submit 异步投递飞书/企微/自定义Webhook/邮件/系统通知
    end
```

#### 2.1.3 接口设计

| 端点 / 内部接口 | 变更类型 | 输入 / 输出契约 | 约束与错误处理 |
| --- | --- | --- | --- |
| `POST /api/strategies/run` & `POST /api/screener/run_preset` | 扩展响应 + 缓存隔离 | 期货筛选页统一调用 `POST /api/strategies/run`（绕开股票盘后缓存）；`POST /api/screener/run_preset` 同步增补 `if req.timeframe == "1d" and req.asset_type == "stock":` 守卫，严禁期货/ETF 写入股票专用的 `strategy_cache.json`。两者响应新增 `rollover_adjust_applied`、`rollover_adjust_degraded`、`rollover_adjust_degraded_symbols`、`entry_long_hits`、`exit_long_hits`、`entry_short_hits`、`exit_short_hits`；`rows[]` 新增 `signal_direction`、`signal_directions`、`target_position`、`exchange`、`contract_type`、`open_interest`、`oi_change`、`days_to_expire` | A 股/ETF 响应向后兼容；杜绝夜盘期货 `as_of` 覆盖清空 A 股 `strategy_cache.json`；缺期货数据时返回 400「无可用数据日期」 |
| `GET /api/strategies` & `GET /api/strategies/{id}` | 扩展响应 | `_strategy_detail` 新增 `rollover_adjust`、`entry_long_signals`、`exit_long_signals`、`entry_short_signals`、`exit_short_signals` | 存量股票策略返回默认值，前端无感知 |
| `POST /api/strategies/config` & `PATCH /api/strategies/config` | 校验 + 失效 | 新增 `rollover_adjust` 枚举校验（`back_diff`/`back_ratio`/`raw`，非法返 400）；**任意**影响计算结果的字段变更（`basic_filter`、`params`、`rollover_adjust`、`overlay_filter`、四向信号）均触发 `_invalidate_strategy_runtime(request)` 与 `ScreenerService.clear_history_cache("futures")` | 满足 AC-11，保证保存后立即生效 |
| `GET /api/monitor-rules/options` | 扩展响应 | `types` 新增 `{"key": "futures_lifecycle", "label": "到期与换月提醒"}`；`scopes` 新增 `{"key": "all_main", "label": "全部主力合约"}`；`threshold_fields` 包含新增期货字段中文标签；新增 `futures_notify_events`（4 项多空事件元数据） | 向后兼容旧前端 |
| `POST /api/monitor-rules` & `PUT /api/monitor-rules/{id}` | 扩展校验 | `RuleModel` 接收 `asset_type="futures"`、`type="futures_lifecycle"`、`scope="all_main"`、`notify_expire`、`notify_rollover`、`expire_lead_days`；`validate()` 执行期货专属校验（不合法返 400 中文原因） | 保存后调用 `_sync_engine(request)` 原子替换引擎规则快照（AC-11） |
| `GET /api/instruments/search?asset_types=futures` | 直接复用 | 现有端点已支持 `repo.get_instruments_asset("futures")` 并按 `symbol`/`name`/`product_id` 模糊匹配 | 无需修改后端 |

### 2.2 配置变更

无新增全局系统配置项（不修改 `preferences.py` 或能力路由矩阵）。以下均为策略级/规则级用户数据字段（均向后兼容）：

| 配置项 | 当前用途与来源 | 默认值/缺失行为 | 生效时机 |
| ------ | -------------- | --------------- | -------- |
| `strategy_overrides/{id}.json` 中的 `rollover_adjust` | 期货策略主连 `888` 信号复权口径 | 缺失时默认 `"back_diff"`（价差复权）；缺换月表自动降级 `"raw"` | 保存后清缓存立即生效 |
| `strategy_overrides/{id}.json` 中的 `entry_long_signals` / `exit_long_signals` / `entry_short_signals` / `exit_short_signals` | 期货策略四向信号覆盖 | 缺失时回退策略文件声明；股票策略不使用 | 保存后立即生效 |
| `monitor_rules/{id}.json` 中的 `notify_expire` / `notify_rollover` / `expire_lead_days` | `futures_lifecycle` 规则到期与换月提醒参数 | `notify_expire=True`, `notify_rollover=True`, `expire_lead_days=10` | `_sync_engine` 原子刷新立即生效 |

### 2.3 分模块详细设计

#### 2.3.1 期货策略契约与多空引擎

- **涉及文件**：
  - 新增：`backend/app/futures/strategy_contract.py`
  - 新增：`backend/app/strategy/seeds_futures/futures_dual_ma_trend.py`
  - 修改：`backend/app/strategy/engine.py`、`backend/app/strategy/strategy_seeds.py`、`backend/app/main.py`
- **四向信号与 `target_position` 归一化（BR-01）**：
  1. 优先级 1：策略输出包含任意四向布尔列（`signal_entry_long` / `signal_exit_long` / `signal_entry_short` / `signal_exit_short`），直接读取。
  2. 优先级 2：策略未输出四向布尔列，但输出 `target_position ∈ {1, -1, 0}`：
     - 若输入是历史帧（`filter_history` 场景，含 `date` 列），在过滤 `as_of` **之前**按 `symbol` 排序计算 `prev_target_position = pl.col("target_position").shift(1).over("symbol")`；
     - 若为单日帧且缺少 `prev_target_position`，则 `prev` 视为 `null`（fail-closed，不产出任何信号，严禁虚构平仓）；
     - 严格按 BR-01 跃迁矩阵派生四向布尔列：
       - `prev is None` → 全 `False`
       - `prev <= 0 and cur == 1` → `entry_long=True`（若 `prev == -1` 同时 `exit_short=True`）
       - `prev >= 0 and cur == -1` → `entry_short=True`（若 `prev == 1` 同时 `exit_long=True`）
       - `prev == 1 and cur == 0` → `exit_long=True`
       - `prev == -1 and cur == 0` → `exit_short=True`
       - `prev == cur`（含 `0 → 0`）→ 全 `False`
  3. 优先级 3：存量双列策略（仅声明 `ENTRY_SIGNALS` / `EXIT_SIGNALS` 或普通 `filter_fn`）：映射为 `entry_long` / `exit_long`，保持 100% 兼容。
  4. **同 bar 多空开仓互斥冲突（fail-closed）**：若同一行 `signal_entry_long & signal_entry_short` 同时为 `True`，将两者均置为 `False`、`signal_direction` 置为 `None`，并记录 `WARNING` 日志（含 `strategy_id` 与冲突 `symbol` 列表）。
  5. **行级主方向标签**：反手时 `signal_directions` 保留完整列表（如 `["exit_short", "entry_long"]`），`signal_direction` 优先取开仓方向（`entry_long` / `entry_short`），其次取平仓方向（`exit_long` / `exit_short`），供筛选表主徽标与方向筛选胶囊使用。
- **`StrategyEngine.run` 期货路径精确执行顺序（闭环 P0-1）**：
  - 当 `context.asset_type == "futures"` 时，不走股票「过滤前从原始 `current` 收集 `exit_signal_hits`」旧序，而是严格按以下 6 步执行：
    1. **策略求值（保留多日窗口）**：若策略声明 `filter_history_fn`，在完整 `history` 帧上调用 `df = s.filter_history_fn(history, params)`；
    2. **跃迁派生前置（过滤 `as_of` 之前）**：若 `df` 不含显式四向布尔列但含 `target_position`，必须在 `df.filter(pl.col("date") == as_of)` **之前**执行 `derive_four_way_from_target_position(df)`，保证 `.shift(1).over("symbol")` 拿到前一交易日的 `prev_target_position`；
    3. **切片至目标交易日**：`df = df.filter(pl.col("date") == as_of)`（若为 `polars_expr` 单日策略则直接取 `current`）；
    4. **全量当日帧四向归一化 + 收集平仓信号**：在执行基础过滤**之前**调用 `normalize_futures_signals(df, strategy_id=strategy_id)`，立即收集 `exit_long_hits` 与 `exit_short_hits`（避免已持仓合约的平仓信号被开仓流动性阈值误杀），并按互斥规则清零同 bar 多空开仓冲突；
    5. **期货基础过滤 + Pool 过滤**：执行 `build_futures_basic_filter_expr(df, bf, as_of=as_of)` 与 `pool` 过滤（若为 `polars_expr` 则再执行 `s.filter_fn(df, params)` 并补跑一次四向归一化）；
    6. **收集开仓信号、保留四向命中行与评分排序**：从过滤后帧收集 `entry_long_hits` / `entry_short_hits`；结果表行保留命中任一四向信号（`signal_direction.is_not_null()`）或经 `filter_fn` 命中的合约，执行通用评分排序并填充 `StrategyResult` 扩展字段与 `rollover_adjust_degraded` 元数据。
- **期货专属基础过滤（BR-02）**：
  - `StrategyEngine._load_file`：当 `meta["asset_types"] == ["futures"]` 时，默认 `basic_filter` 从 `DEFAULT_FUTURES_BASIC_FILTER` 复制，不再混入 A 股 `DEFAULT_BASIC_FILTER`。
  - `StrategyEngine._apply_basic_filter(df, bf, *, asset_type="stock", as_of=None)`：当 `asset_type == "futures"` 时，调用 `build_futures_basic_filter_expr(df, bf, as_of=as_of)`：
    - `exchanges`：匹配 `exchange` 列（若缺失则从 `symbol` 后缀 `.EXCHANGE` 提取）；
    - `contract_types`：匹配 `contract_type` 列（若缺失则按 `888`→`main`、`999`→`index`、其余→`contract` 推导）；
    - `volume_min` / `volume_max`（手）、`open_interest_min` / `open_interest_max`（手）；
    - `min_days_to_expire`：仅对 `contract_type == "contract"` 生效，`(pl.col("contract_type") != "contract") | (pl.col("days_to_expire").is_not_null() & (pl.col("days_to_expire") >= min_days))`，确保 `888/999` 永不被误杀；
    - 彻底忽略任何残留的 A 股键（`exclude_st`、`boards`、`market_cap_*`、`turnover_*`、`exclude_new_days`、`price_*`）。
- **内置期货多空种子策略（FR-01）**：
  - `backend/app/strategy/seeds_futures/futures_dual_ma_trend.py`：`id="futures_dual_ma_trend"`，名称「期货双均线多空趋势」，`asset_types=["futures"]`，`timeframes=["1d"]`，`EXECUTION_BACKEND="python_history_legacy"`，参数 `fast_period=5`、`slow_period=20`，基于复权后的 `close` 向量化计算双均线金叉/死叉输出四向布尔列与 `target_position`，零品种硬编码。
  - `strategy_seeds.seed_futures_builtins(data_dir)` 在 `main.py` 启动时调用，使用 `.futures_seeded_v1` 幂等标记写入 `data/strategies/custom/`（通过 AST 安全校验、已存在不覆盖、删除后不复活）。

#### 2.3.2 主连换月复权与 `ScreenerService` 适配

- **涉及文件**：
  - 修改：`backend/app/services/screener.py`、`backend/app/api/strategy.py`、`backend/app/api/screener.py`
- **主连批量换月复权（FR-03, BR-03）**：
  - `apply_futures_rollover_batch(df_hist, rollover_df, method="back_diff")`：
    - 当 `method == "raw"` 时直接透传（补齐 `raw_close/raw_high/raw_low`），`degraded_symbols = ()`；
    - 当 `method in ("back_diff", "back_ratio")` 时，分离出 `888` 主连合约与非主连合约：
      - 非主连合约（`contract` / `999`）原样保留；
      - 对每个 `888` 主连合约检查 `rollover_df` 是否存在该 `main_symbol` 的换月记录：
        - 有记录：调用 F1 `apply_rollover_adjustment(sub_df, rollover_df, method=method)` 调整 `open/high/low/close` 并保留 `raw_close/raw_high/raw_low`；
        - 无记录：自动降级为不复权（保留原价），将该合约加入 `degraded_symbols` 并记 `INFO/WARNING` 日志；
    - 返回 `(adjusted_df, method, tuple(sorted(degraded_symbols)))`。
- **`ScreenerService` 期货数据装配**：
  - 读取 `kline_futures_daily_enriched` 时，`read_cols` 针对 `asset_type == "futures"` 保留期货列：`symbol, date, open, high, low, close, volume, amount, raw_close, raw_high, raw_low, open_interest, settlement_price, pre_settlement, oi_change, limit_up_price, limit_down_price`。
  - 在 `_load_enriched_history` 与 `_compute_enriched_full` 中：
    1. 加载历史窗口（含 warmup）；
    2. 对 `asset_type == "futures"` 先执行 `apply_futures_rollover_batch`；
    3. 调用 `compute_indicators` + `compute_signals`（注意：期货 `change_pct` 必须以 `pre_settlement` 为基准，缺失时降级 `prev_close`，避免 `compute_indicators` 覆盖为昨收涨跌幅！实现时保留或重算基于 `pre_settlement` 的 `change_pct` 与 `oi_change_pct`）；
    4. 关联 `futures_instruments`（`name, exchange, product_id, contract_type, expire_date, underlying_symbol, multiplier, limit_ratio`），并按 `(expire_date - as_of).days` 计算 `days_to_expire`（仅 `contract_type == "contract"` 有效）；
    5. `_history_cache` 缓存键升级为 `(asset_type, target_date, lookback_days, rollover_adjust)`，同时缓存 `degraded_symbols`。
  - 缓存失效一致性（AC-11）：`api/strategy.py` 中 `save_config` / `patch_config` / `reset_config` 当 `basic_filter`、`params`、`rollover_adjust`、`overlay_filter` 或四向信号任一变更时，调用 `_invalidate_strategy_runtime(request)` 并清除 `ScreenerService.clear_history_cache("futures")`。

#### 2.3.3 期货盘中/夜盘监控与生命周期提醒

- **涉及文件**：
  - 修改：`backend/app/strategy/custom_signals.py`、`backend/app/strategy/monitor_rules.py`、`backend/app/strategy/monitor.py`、`backend/app/services/futures_quote_worker.py`、`backend/app/services/quote_service.py`、`backend/app/api/monitor_rules.py`、`backend/app/main.py`
- **热路径接线与短路隔离（NFR-01）**：
  - `FuturesQuoteWorker.__init__` 新增可选参数 `on_snapshot: Callable[[pl.DataFrame, date, set[str]], None] | None = None`。
  - `_poll_once` 在完成 `_atomic_merge_snapshot` 和 `_persist_live_frames` 并调用 `_on_updated()` 后，在无锁状态下调用 `self._on_snapshot(enriched_df, authoritative_td, degraded_syms)`（外层 `try/except` 兜底）。
  - `QuoteService._evaluate_futures_monitors(enriched_df, trading_date, degraded_syms)`：
    - 第一行检查 `if engine is None or not engine.has_asset_rules("futures"): return`，无启用期货规则时零开销返回（< 1ms）。
    - 构造完整实时快照（补充 `oi_change_pct`、`_pre_settlement_degraded`、`change_pct`（按昨结算价，缺昨结降级昨收）、`name/exchange/contract_type`）。
    - 依次评估实时规则 `engine.evaluate(df, asset_type="futures", reset_strategy_results=False, trading_date=trading_date)` 与生命周期规则 `engine.evaluate_futures_lifecycle(trading_date=trading_date)`。
    - 产出的事件统一走 `alert_store.append_many` → `self._broadcast_alerts` → `self._maybe_send_system_notifications`（`_SYSNOTIFY_EXECUTOR` 异步）→ `self._maybe_send_webhook`（`_WEBHOOK_EXECUTOR` 异步）。
- **期货多空策略监控（FR-05，闭环 P1-2）**：
  - `MonitorRuleEngine` 新增 `set_history_loader_futures(loader)` 与 `set_futures_instruments_loader` / `set_futures_rollover_loader`（在 `main.py` 启动时注入）。
  - `MonitorRuleEngine.evaluate` 新增可选参数 `trading_date: date | None = None` 与 `mono_now: float | None = None`；在 `evaluate` 与 `_match_strategy` 全链路中以 `effective_as_of = trading_date or cn_today()` 替代硬编码 `cn_today()`，彻底消除夜盘 22:30 自然日与期货交易日错位问题。
  - `_match_strategy` 针对 `asset_type == "futures"`：
    - 使用 `effective_as_of` 作为 `StrategyDataContext.as_of` 与历史去重日期（`hist_df.filter(pl.col("date") != effective_as_of)`）；
    - 消费 `StrategyResult` 的四向命中列表 `entry_long_hits` / `exit_long_hits` / `entry_short_hits` / `exit_short_hits`（并兼容 `pool_entry` / `pool_exit`）；
    - **期货首轮信号触发与去重契约**：期货策略四向信号不套用股票 `_new_strategy_signals` 的「`previous is None` 首轮全吞」逻辑，而是直接以 `_strategy_signal_seen[(rule_id, strategy_id, "futures", ev_type, symbol)] == td_iso` 作为当日权威去重判据——当日未触发过的新信号首轮即可立即触发（满足 AC-05），已触发或进程重启后由 `restore_futures_dedup_state` 恢复的记录则在同一 `trading_date` 内自动抑制（满足 AC-08），跨新 `trading_date` 自动重置。
    - 按 `COPY-04` 生成中文告警文案，绝不出现 `entry_short` 等内部枚举；同时在 `quote_service._body_with_quote` 中对已包含 `现价 ` 的正文跳过二次追加，防止 Webhook/系统通知末尾重复出现现价与 1 位小数涨跌幅。
- **期货涨跌停与持仓量异动监控（FR-06, BR-04）**：
  - `oi_change_pct` 计算公式：`prev_oi = open_interest - oi_change`，仅当 `prev_oi is not None and prev_oi > 0` 时计算 `oi_change / prev_oi`（小数制），否则为 `null`（绝不伪造为 `0`）。
  - `change_pct` 按 `pre_settlement` 计算；仅当 `pre_settlement` 缺失/<=0 时降级 `prev_close` 并在 `_pre_settlement_degraded=True` 行触发告警时，正文末尾追加 `（昨结缺失，按昨收参考）`（`COPY-05`）。
  - `signal` / `price` 规则在 `MonitorRuleEngine._default_message` 中对 `asset_type == "futures"` 使用 `COPY-05` 格式输出中文事件名、现价、涨跌幅、持仓量与日增仓（手）。
- **合约临近到期与主力换月提醒（FR-07, BR-05）**：
  - `MonitorRuleEngine.evaluate_futures_lifecycle(trading_date: date, now: float | None = None)`：
    - 使用 `(trading_date.isoformat(), self._rules_version)` 缓存键，同一交易日内规则未变时只扫描一次；
    - 直接从 `futures_instruments` 与 `futures_rollover` 维表读取，不受 120 实时订阅池上限限制；
    - 作用域解析：
      - `symbols`：规则指定 `symbols` 列表；
      - `watchlist_group`：`group_id` 为空时匹配全部期货自选（`is_futures_symbol`），非空时匹配该分组内期货自选；
      - `all_main`：匹配维表中全部 `contract_type == "main"` 合约；
    - 临近到期判定（`notify_expire=True`）：对作用域内存在有效 `expire_date` 的合约，若 `0 <= (expire_date - trading_date).days <= expire_lead_days`，以 `(rule_id, symbol, "futures_expire")` + `trading_date` 去重，按 `COPY-06` 生成中文告警；
    - 主力换月判定（`notify_rollover=True`）：查询 `futures_rollover` 中 `trade_date == trading_date` 且 `main_symbol` 落入作用域（或 `from_symbol`/`to_symbol` 匹配指定合约）的换月记录，以 `(rule_id, main_symbol, "futures_rollover")` + `trading_date` 去重，按 `COPY-07` 生成中文告警。
- **夜盘跨零点 `trading_date` 去重与重启恢复（FR-08, BR-06, AC-08）**：
  - 策略信号去重键：`self._strategy_signal_seen[(rule_id, strategy_id, "futures", event_type, symbol)] = trading_date.isoformat()`；
  - 生命周期去重键：`self._futures_lifecycle_seen[(rule_id, symbol, event_type)] = trading_date.isoformat()`；
  - 短周期冷却 `cooldown_seconds`：使用 `time.monotonic()`（支持测试注入 `mono_now`）计算流逝秒数，跨 00:00 不清零；
  - 重启恢复：`restore_futures_dedup_state(data_dir, current_trading_date)` 读取 `alert_store.list_recent(data_dir, days=2)`，将 `asset_type == "futures"` 且 `trading_date == current_trading_date.isoformat()` 的记录回填至 `_strategy_signal_seen` 与 `_futures_lifecycle_seen`。在 `main.py` 启动加载规则后调用，并在 `MonitorRuleEngine` 首次遇到新 `trading_date` 时支持按需恢复。

#### 2.3.4 前端策略筛选、设置弹窗与监控中心适配

- **涉及文件**：
  - 修改：`frontend/src/lib/api.ts`、`frontend/src/lib/strategyMonitorEvents.ts`
  - 新增：`frontend/src/components/screener/FuturesStrategyTable.tsx`、`frontend/src/components/screener/FuturesBasicFilterFields.tsx`
  - 修改：`frontend/src/pages/Screener.tsx`、`frontend/src/components/screener/StrategySettingsDialog.tsx`、`frontend/src/components/monitor/RuleEditor.tsx`、`frontend/src/custom/monitor/Page.tsx`
- **关键交互与状态管理**：
  1. `Screener.tsx`（UI-01, AC-04，闭环 P2-1）：
     - `assetType === 'futures'` 时展示二级切换 `策略筛选 | 行情列表`（`futuresSubView`，默认 `'strategy'`）。
     - 切换资产类型或策略时清理旧 `result` / `activeStrategy`，防止股票与期货结果串台。
     - `'strategy'` 视图下：直接展示全部 `asset_types` 包含 `'futures'` 的策略列表（通过 `QK.screenerStrategies('futures')` 获取，**不依赖**股票 `useStrategyPool`，确保预置双均线种子策略开箱即见且不污染股票策略池）；运行策略统一调用 `api.runStrategy`（`POST /api/strategies/run`，不触碰股票 `strategy_cache.json`）；展示复权降级提示条（`COPY-03`，附「查看数据管理」链接）与 `FuturesStrategyTable`（方向筛选胶囊、红涨绿跌方向徽标、点击行打开 `StockPreviewDialog`）。
     - `'quotes'` 视图下：完整保留 `FuturesQuotesPanel`。
  2. `StrategySettingsDialog.tsx`（FR-09, UI-01）：
     - 判断 `isFuturesStrategy`；期货策略基础过滤区渲染 `FuturesBasicFilterFields`（6 所多选、合约类型 `main/index/contract`、成交量/持仓量手数区间、距到期最少天数、主连复权口径 `back_diff/back_ratio/raw`），信号区渲染四向信号配置（开多/平多/开空/平空）；保存后失效 `QK.screenerStrategies('futures')`。
  3. `RuleEditor.tsx` & `custom/monitor/Page.tsx`（FR-10, UI-02, AC-10）：
     - 资产类型分段器新增「期货」；切换至「期货」时重置不兼容字段；
     - 期货规则类型收敛为 `strategy` / `signal` / `price` / `futures_lifecycle`；
     - 未开启期货实时行情时在编辑器顶部展示 `COPY-08` 温和提示条；
     - 表单校验拦截非法 `expire_lead_days`（不在 `1–60`）、未选任何到期/换月勾选项、未选多空事件、或 `scope=symbols` 为空；
     - `custom/monitor/Page.tsx` 告警列表新增 `期货` / `到期/换月` 徽标、红绿多空高亮（`entry_long`/`exit_short` 用 `text-danger`/`--bull`，`entry_short`/`exit_long` 用 `text-bear`/`--bear`）与 `trading_date` 标注。

### 2.4 供评审的代码设计（for review check）

本次变更涉及核心策略信号契约、主连复权降级、期货监控状态机与重启恢复等高风险逻辑，关键类型、不变量与代表性代码骨架完整收口于同目录代码附录：[供评审代码设计（CODE_DESIGN.md）](CODE_DESIGN.md)。

| 评审模块 | 核心审查重点 | 对应源码路径（现有 / 拟新增） | 附录定位 |
| --- | --- | --- | --- |
| 期货策略契约与多空归一化 | `target_position` 跃迁边界（`prev=None` fail-closed、`-1→+1` 反手）、同 bar 多空冲突互斥、`min_days_to_expire` 放行 `888/999` | 新增 `backend/app/futures/strategy_contract.py`；修改 `backend/app/strategy/engine.py` | [CODE_DESIGN §1](CODE_DESIGN.md#1-期货策略契约与多空归一化) |
| 主连换月复权与缓存隔离 | 复权前置到指标计算前、缺换月表 fail-safe 降级为 `raw`、缓存键包含 `rollover_adjust`、保留昨结 `change_pct` | 新增 `backend/app/futures/strategy_contract.py`；修改 `backend/app/services/screener.py` | [CODE_DESIGN §2](CODE_DESIGN.md#2-主连批量换月复权与降级) |
| 期货监控评估与重启恢复 | 无规则 <1ms 短路、`trading_date` 去重、`monotonic` 冷却、`AlertStore` 重启恢复、`futures_lifecycle` 维表直读、中文文案模板 | 修改 `backend/app/strategy/monitor.py`、`monitor_rules.py`、`futures_quote_worker.py`、`quote_service.py` | [CODE_DESIGN §3](CODE_DESIGN.md#3-期货监控规则引擎与重启恢复) |
| 前端类型契约与双子视图状态 | `StrategyDetail`/`ScreenerResult`/`MonitorRule` 扩展、切换资产零串台、规则编辑器表单校验 | 修改 `frontend/src/lib/api.ts`、`Screener.tsx`、`RuleEditor.tsx` | [CODE_DESIGN §4](CODE_DESIGN.md#4-前端核心类型与状态流转示意) |

---

## 3. 风险评估

| 风险与触发条件 | 影响 | 缓解措施 | 验证方式 |
| -------------- | ---- | -------- | -------- |
| **指标重算覆盖期货昨结涨跌幅**：`ScreenerService` 调用股票通用的 `compute_indicators` 时可能按 `prev_close` 重算 `change_pct` | 期货筛选结果与策略条件中的 `change_pct` 偏离昨结算价口径，违反 BR-04 | 在 `ScreenerService` 期货路径调用 `compute_indicators` 后，显式按 `pre_settlement`（缺失降级 `prev_close`）覆写 `change_pct` 并计算 `oi_change_pct` | 后端单测断言 `pre_settlement != prev_close` 样本的 `change_pct` 精确值（AC-03/AC-06） |
| **夜盘跨零点与重启重复轰炸**：进程在 23:55 告警后重启，内存 `_strategy_signal_seen` 清空，次日 10:00 同一 `trading_date` 重复发告警 | 交易者收到重复告警轰炸，违反 BR-06/AC-08 | `AlertEvent` 持久化 `asset_type` 与 `trading_date`；启动时由 `restore_futures_dedup_state` 从 `alerts.jsonl` 恢复当日已发去重键 | 跨零点（23:55→00:05）+ 重建引擎实例（10:00）+ 新交易日（21:05）时间注入单测（AC-08） |
| **期货行情轮询热路径被监控/Webhook 阻塞**：慢策略或 3s Webhook 超时拖慢 `FuturesQuoteWorker` | 夜盘/日盘行情刷新卡顿，违反 NFR-01 | 无启用期货规则直接短路；评估在无锁区执行且异常隔离；Webhook/系统通知全部提交至既有 `_WEBHOOK_EXECUTOR` / `_SYSNOTIFY_EXECUTOR` 异步执行 | 模拟 3s 慢 Webhook 与抛出异常的回调时序单测，断言回调立即返回（AC-09） |
| **A 股存量策略/监控回归**：修改 `StrategyEngine`、`monitor_rules` 或 `StrategySettingsDialog` 误伤股票/ETF 逻辑 | 既有股票筛选、策略覆盖或监控规则失效，违反 FR-11/BR-08 | 期货过滤与信号逻辑按 `asset_type == "futures"` 显式分流；所有新增字段均带默认值；执行全量存量策略/监控 pytest 回归与 `pnpm build` | 存量 `tests/strategy/`、`tests/monitor*` 全绿 + `ruff check` + `pnpm build`（AC-12） |
| **缓存键未含 `rollover_adjust` 导致切口径读旧缓存**：用户在设置弹窗把 `back_diff` 改为 `raw` 后立刻重跑 | 仍返回 `back_diff` 的缓存结果，违反 AC-03/AC-11 | `_history_cache` 键纳入 `rollover_adjust`；`save_config`/`patch_config` 变更 `basic_filter`/`rollover_adjust` 时清空期货历史缓存与策略运行时缓存 | 修改配置后立即重跑的缓存一致性单测（AC-11） |

---

## 4. 兼容性考量

| 端与版本/协议组合 | 是否兼容及依据 | breaking change / 旧端行为 | 是否需配套发版与上线顺序 |
| ----------------- | -------------- | -------------------------- | ------------------------ |
| 历史 `strategy_overrides/*.json` | **完全兼容**；新字段（`rollover_adjust`、四向信号）均可选，缺失按默认值回退 | 无 breaking change；旧股票/ETF 覆盖文件无需迁移 | 无需迁移脚本，直接生效 |
| 历史 `monitor_rules/*.json` | **完全兼容**；`asset_type` 缺失默认 `"stock"`，`notify_expire`/`notify_rollover`/`expire_lead_days` 均可选 | 无 breaking change；旧规则正常加载执行 | 无需迁移脚本 |
| 历史 `alerts.jsonl` | **完全兼容**；旧记录无 `asset_type`/`trading_date` 字段，`restore_futures_dedup_state` 仅筛选 `asset_type == "futures"`，前端对缺失字段走默认股票样式 | 无 breaking change | 无需迁移 |
| 存量 A 股/ETF/指数策略文件（`.py`） | **完全兼容**；仅声明 `ENTRY_SIGNALS`/`EXIT_SIGNALS` 或 `filter`/`filter_history` 的策略继续走既有路径 | 无 breaking change | 后端与前端同分支发布即可 |

---

## 5. 任务分解

| 任务 | 关联模块/决策 | 变更文件（新增/修改/删除） | 前置依赖 | 交付物与验收条件 |
| ---- | ------------- | -------------------------- | -------- | ---------------- |
| **T1：期货策略契约与多空引擎** | D1, D5, FR-01, FR-02, FR-03 | 新增：`backend/app/futures/strategy_contract.py`、`backend/app/strategy/seeds_futures/futures_dual_ma_trend.py`；修改：`backend/app/strategy/engine.py`、`backend/app/strategy/strategy_seeds.py`、`backend/app/main.py` | 无 | 四向信号归一化、`target_position` 跃迁、互斥冲突 fail-closed、期货基础过滤、预置双均线多空种子策略加载；单测覆盖 `AC-01`、`AC-02` |
| **T2：主连换月复权与 `ScreenerService`/API 适配** | D2, FR-03, NFR-02 | 修改：`backend/app/services/screener.py`、`backend/app/api/strategy.py`、`backend/app/api/screener.py` | T1 | 主连 `back_diff/back_ratio/raw` 复权与缺表降级元数据、昨结 `change_pct` 与 `oi_change_pct`、配置保存清缓存；单测覆盖 `AC-03`、`AC-11` |
| **T3：期货监控规则模型、字段白名单与生命周期提醒** | D3, D4, FR-05, FR-06, FR-07, FR-08 | 修改：`backend/app/strategy/custom_signals.py`、`backend/app/indicators/pipeline.py`、`backend/app/strategy/monitor_rules.py`、`backend/app/strategy/monitor.py`、`backend/app/api/monitor_rules.py` | T1, T2 | `futures_lifecycle` 规则校验/评估、四向策略监控事件、昨结涨跌停与 `oi_change_pct` 异动、`trading_date` 去重与 `AlertStore` 重启恢复、中文文案 `COPY-04~07`；单测覆盖 `AC-05`、`AC-06`、`AC-07`、`AC-08` |
| **T4：`FuturesQuoteWorker` 与 `QuoteService` 监控接线** | D3, NFR-01 | 修改：`backend/app/services/futures_quote_worker.py`、`backend/app/services/quote_service.py`、`backend/app/main.py` | T3 | `on_snapshot` 回调接线、无期货规则 <1ms 短路、异常与异步 Webhook/系统通知隔离、启动注入期货历史加载器与重启去重恢复；单测覆盖 `AC-09` |
| **T5：前端策略筛选期货双子视图与策略设置弹窗** | UI-01, FR-04, FR-09 | 新增：`frontend/src/components/screener/FuturesStrategyTable.tsx`、`frontend/src/components/screener/FuturesBasicFilterFields.tsx`；修改：`frontend/src/lib/api.ts`、`frontend/src/pages/Screener.tsx`、`frontend/src/components/screener/StrategySettingsDialog.tsx` | T2 | 「期货」二级切换（策略筛选 \| 行情列表）、多空结果表与方向筛选、复权降级提示条、期货策略设置表单；`pnpm build` 通过，覆盖 `AC-04` |
| **T6：前端监控规则编辑器与告警中心期货适配** | UI-02, FR-10 | 修改：`frontend/src/lib/api.ts`、`frontend/src/lib/strategyMonitorEvents.ts`、`frontend/src/components/monitor/RuleEditor.tsx`、`frontend/src/custom/monitor/Page.tsx` | T3, T5 | 规则编辑器「期货」资产类型、4 类期货规则与 `futures_lifecycle` 表单校验、未开启实时行情提示、告警列表期货与红绿多空高亮；`pnpm build` 通过，覆盖 `AC-10` |
| **T7：端到端回归与质量门禁** | FR-11, BR-08, NFR-03, NFR-04 | 新增测试：`backend/tests/test_futures_strategy.py`、`backend/tests/test_futures_monitor.py` | T1–T6 | 新增期货策略/监控单测全绿、存量股票/ETF/指数策略与监控回归测试全绿、`uv run ruff check` 零新增告警、`pnpm build` 通过、`git diff --check` 无异常，覆盖 `AC-12` |
