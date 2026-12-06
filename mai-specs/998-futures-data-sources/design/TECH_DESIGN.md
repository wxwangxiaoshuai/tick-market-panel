# 期货三源协同（离线导入 / TqSdk 免费版 / AkShare）技术方案

> Feature：998-futures-data-sources | 有效需求来源：[spec/PRD.md](../spec/PRD.md)（AC-01 ~ AC-10） | Profile：standard | 模板：`mai-specs/_templates/TECH_DESIGN.tmpl.md` | 代码基线：`feat/futures-support` @ `c9ef761c` | 状态：待评审

[返回需求简报](../BRIEF.md) · [查看代码设计附录](CODE_DESIGN.md)

## 需求依据与验收

本方案以 [spec/PRD.md](../spec/PRD.md) 为唯一需求维护源，并严格遵循 [CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) 与根目录 [CONTRIBUTING.md](../../../CONTRIBUTING.md) 的架构红线与金融口径契约。

- **需求范围**：覆盖 PRD 全部功能需求（`FR-01` ~ `FR-09`）、变更需求（`CAP-UI-01`）、交互规范（`UI-01`、`UI-02`）、业务规则（`BR-01` ~ `BR-08`）与非功能要求（`NFR-01` ~ `NFR-04`）。
- **验收标准**：全部对应 `AC-01` ~ `AC-10`（详见 [spec/PRD.md §9](../spec/PRD.md#9-验收标准acceptance-criteria)）。
- **明确不做**：盘中/夜盘持续轮询调度、`QuoteService` 期货状态机、SSE 推送、期货 `enriched` 指标流水线与 K 线/分时图表改造（归 `F3`）；多空策略与监控（归 `F4`）；保证金账务/回测/模拟盘（归 `F5`–`F7`）。

---

## 1. 方案概述

### 1.1 设计目标和设计原则

在 `F1`（[999-futures-foundation](../../999-futures-foundation/BRIEF.md)）已交付的期货核心域模块（`symbols.py`、`sessions.py`、`specs.py`、`rollover.py`）、Parquet/DuckDB 期货分区与 4 项独立能力族基础上，以最小必要复杂度打通中国期货「离线历史导入 + TqSdk 免费版 + AkShare」三源协同数据闭环：

1. **复用优先、最小接线**：直接复用 F1 代码归一/夜盘归属/合约规格/换月检测模块、既有 `secrets_store`、`custom` 插件加载器与 `KlineRepository` 原子写机制，不另起平行存储或插件系统。
2. **边界归一、内部纯粹**：TqSdk（`SHFE.rb2610`/`KQ.m@SHFE.rb`）、AkShare（`RB0`/`rb2610`）与离线 CSV/Parquet 的外部代码、时区与单位转换严格收口在插件与离线导入器边界，严禁渗透到仓储与上层服务。
3. **独立路由、禁止静默跨源**：4 项期货能力（`futures_instruments`、`futures_daily`、`futures_minute`、`futures_realtime`）均通过 `capabilities.py` 独立路由；选定源失败、未配置、缺权限或超免费版深度时 fail-closed 明确报错，绝不静默切换其他源。
4. **两阶段原子写入、A 股零回归**：离线导入先全量校验再逐分区原子替换并同步刷新缓存与 DuckDB 视图；既有 A 股 `stock/etf/index` 同步链路、单 Key 插件（`fuyao`/`tdxquant`）与设置页权益能力路由保持 100% 兼容。

### 1.2 整体架构

```mermaid
flowchart TB
    subgraph UI["前端设置页 (DataSources.tsx)"]
        Routing["能力路由双分组<br/>权益(7) / 中国期货(4)"]
        PluginForm["通用插件网格与<br/>Schema 动态凭据表单"]
        ImportUI["期货离线导入 3 步向导<br/>+ 一键推导换月表"]
    end

    subgraph API["FastAPI 路由层 (薄层 + _MANAGE 鉴权)"]
        SettingsAPI["api/settings.py<br/>/plugin-credentials, /plugins/{name}/check"]
        FuturesAPI["api/futures.py<br/>/import/inspect, /import/apply,<br/>/rollover/derive, /sync, /instruments, /rollover"]
    end

    subgraph Core["领域与服务层"]
        Importer["futures/offline_import.py<br/>(Web + CLI 共用内核)"]
        F1["F1 期货域模块<br/>symbols / sessions / specs / rollover"]
        Sync["services/kline_sync.py<br/>sync_futures_* 分支"]
        Loader["data_providers/custom/loader.py<br/>credentials schema + close_all"]
    end

    subgraph Plugins["内置数据源插件 (按需软失败)"]
        Tq["plugins/tqsdk/<br/>TqApi 独立线程隔离"]
        Ak["plugins/akshare_futures/<br/>免账号日K/维表"]
    end

    subgraph Storage["存储与配置层"]
        Repo["repository.py (KlineRepository)<br/>多周期分钟分区 + 原子合并 + DuckDB"]
        Secrets["secrets_store.py<br/>data/user_data/secrets.json (0600)"]
    end

    Routing --> SettingsAPI
    PluginForm --> SettingsAPI
    ImportUI --> FuturesAPI
    SettingsAPI --> Loader
    SettingsAPI --> Secrets
    FuturesAPI --> Importer
    FuturesAPI --> Sync
    FuturesAPI --> Repo
    Importer --> F1
    Importer --> Repo
    Sync --> Loader
    Sync --> Repo
    Loader --> Tq
    Loader --> Ak
    Tq --> F1
    Ak --> F1
```

### 1.3 关键决策与 Review 索引

| 决策 | 推荐及理由 | 代价与备选 | 待判断事项/确认状态 | 详情 |
| ---- | ---------- | ---------- | ------------------- | ---- |
| 期货分钟多周期分区与 F1 兼容 | 写入采用 `data/kline_futures_minute/period={period}/date=YYYY-MM-DD/part.parquet`（默认 `period="1m"`）；`1m` 写入前若同日存在 F1 旧文件 `date=YYYY-MM-DD/part.parquet` 则先合并再清理旧文件；读取 `1m` 优先读 `period=1m/`，缺失回退旧路径；DuckDB `kline_futures_minute` 视图启用 `hive_partitioning=true` 暴露 `period` 列，杜绝跨周期混扫。 | 读路径对 `1m` 多一次路径存在性检查（微秒级）；备选“强制全量迁移脚本”增加破坏旧环境风险。 | 已确认（PRD 审查决议 + 评审 P1-1 修订） | [§2.1.1](#211-数据结构设计) · [CODE_DESIGN §1](CODE_DESIGN.md#1-多周期期货分钟分区与原子合并repositorypy) |
| 通用插件 `credentials` Schema 扩展 | 在 `plugin.yaml` 新增可选 `credentials` 字段数组声明多字段凭据，后端新增 `POST/DELETE /api/settings/plugin-credentials`（带 `_MANAGE` 权限），与既有单 Key `api_key_env` + `/plugin-key` 并存。 | 前端维护一个轻量 Schema 表单组件；备选“为 TqSdk 硬编码专属路由与组件”违反插件化原则且后续插件无法复用。 | 已确认（PRD 审查决议） | [§2.3.3](#233-通用插件凭据-schema-与生命周期管理) · [CODE_DESIGN §3](CODE_DESIGN.md#3-通用插件凭据-schema-扩展loaderpy--apisettingspy) |
| TqApi 专用后台线程隔离 | 每个 `TqSdkProvider` 实例持有一个单一 daemon 工作线程（`TqWorkerThread`）独占 `TqApi` 及其内部 asyncio 事件循环，外部通过带超时的请求队列提交任务；`main.py` lifespan shutdown 新增 `custom_sources.close_all()` 统一回收。 | 单线程串行处理 TqApi 请求（符合免费版单连接限制）；备选“在 FastAPI 异步循环直接跑 TqApi”会导致事件循环嵌套冲突或阻塞。 | 待 Review 确认超时阈值（探测 15s / 取数 30s） | [§2.3.4](#234-天勤免费版插件tqsdk) · [CODE_DESIGN §4](CODE_DESIGN.md#4-天勤免费版插件tqsdk) |
| 离线导入两阶段执行 + 临时 Token 暂存 | Web 上传文件（≤50MB）在 `inspect` 时写入 `data/tmp/futures_imports/{token}.{ext}` 并签发 30 分钟 TTL 的 `import_token`；`apply` 时 Pass 1 全量校验，任一坏行即中止（且**保留**暂存文件便于用户调映射重试），Pass 2 逐分区原子替换并在成功后清理暂存文件。 | 需清理过期暂存文件（每次 `inspect`/`apply` 顺带清扫）；备选“apply 重新上传文件”浪费带宽且无法保证预览与写入一致。 | 已确认（评审 P2-2 修订） | [§2.3.2](#232-离线历史数据导入器offline_importpy) · [CODE_DESIGN §2](CODE_DESIGN.md#2-离线历史数据导入器offline_importpy) |
| 离线导入交易日历来源与历史降级 | 优先复用本地已有交易日历（`data_integrity._trading_calendar()` 或本地日K已有交易日集合），历史年份超出日历范围时按 `sessions.py` 默认工作日推算并在预检报告输出显式告警（BR-02）。 | 极早历史法定节假日无本地日历时仅能按工作日近似并提示用户；备选“强依赖外网拉取全量历史日历”违反 NFR-02 离线可用要求。 | 无阻塞 | [§2.3.2](#232-离线历史数据导入器offline_importpy) |
| 期货同步独立入口与禁跨源回退 | 在 `kline_sync.py` 新增 `sync_futures_instruments` / `sync_futures_daily` / `sync_futures_minute`（及统一分派 `sync_futures`），直接按 `capabilities.py` 解析期货 Provider，不进入 A 股 `iter_daily_frames` 的 TickFlow 回退链。 | 新增 3 个同步函数，但与 A 股链路物理隔离，彻底杜绝意外回退 TickFlow 或破坏 A 股回归。 | 无阻塞 | [§2.3.6](#236-期货同步接线kline_syncpy与专属-apiapifuturespy) · [CODE_DESIGN §6](CODE_DESIGN.md#6-期货同步接线与专属-apikline_syncpy--apifuturespy) |

---

## 2. 详细设计方案

### 2.1 核心结构设计

#### 2.1.1 数据结构设计

1. **Parquet 存储分区与 Schema（复用 F1 `parquet.py`，仅扩展分钟分区目录结构）**

| 存储路径 | 分区形态 | 主键（幂等去重） | Schema 变更 |
| --- | --- | --- | --- |
| `data/kline_futures_daily/date=YYYY-MM-DD/part.parquet` | 按交易日分区 | `(symbol, date)` | 不变（复用 `FUTURES_DAILY_STORAGE_SCHEMA`） |
| `data/kline_futures_minute/period={period}/date=YYYY-MM-DD/part.parquet` | **变更**：按 `period` (`1m/5m/15m/30m/60m`) + `trading_date` 分区；`1m` 读兼容旧 `date=YYYY-MM-DD/part.parquet` | `(symbol, datetime)`（位于对应 `period` 分区下） | 列 Schema 不变（复用 `FUTURES_MINUTE_STORAGE_SCHEMA`） |
| `data/futures_instruments.parquet` | 单文件原子写 | `symbol` | 不变（复用 `FUTURES_INSTRUMENTS_SCHEMA`） |
| `data/futures_rollover.parquet` | 单文件原子写（**F2 写入改为先读旧表按主键合并**） | `(main_symbol, trade_date)` | 不变（复用 `FUTURES_ROLLOVER_SCHEMA`） |

2. **离线导入临时暂存结构（`data/tmp/futures_imports/`，不提交 Git）**
   - `{import_token}.csv` 或 `{import_token}.parquet`：上传原始文件（`import_token` 为 32 位 hex UUID，严格正则 `^[a-f0-9]{32}$` 防路径穿越）。
   - `{import_token}.meta.json`：`{ "filename": str, "ext": ".csv"|".parquet", "size_bytes": int, "created_at": float, "expires_at": float }`。

3. **通用插件凭据 Schema（`plugin.yaml` 可选扩展字段）**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `key` | `str` | 是 | 写入 `secrets.json` 的键名（如 `tqsdk_user`、`tqsdk_password`） |
| `env` | `str` | 是 | `.env` / 环境变量回退名（如 `TQSDK_USER`、`TQSDK_PASSWORD`） |
| `label` | `str` | 是 | 前端表单显示标签（如 `快期账号`、`快期密码`） |
| `type` | `"text" \| "password"` | 否 | 默认 `"text"`；`"password"` 前端渲染密文输入框 |
| `required` | `bool` | 否 | 默认 `true` |
| `secret` | `bool` | 否 | 默认与 `type == "password"` 一致；为 `true` 时后端严格脱敏且永不写入日志/错误消息 |
| `placeholder` | `str` | 否 | 输入框占位文案 |

#### 2.1.2 数据流设计

1. **离线导入主链路与失败拦截（`inspect` → `apply`）**

```mermaid
sequenceDiagram
    actor User as 用户 (Web / CLI)
    participant API as api/futures.py / CLI
    participant Imp as offline_import.py
    participant F1 as F1 (symbols/sessions)
    participant Repo as KlineRepository

    User->>API: inspect(file/path, dataset_type, period, preset, column_map)
    API->>Imp: 校验大小(≤50MB)/扩展名 → 暂存并签发 import_token
    Imp->>Imp: 读取表头与样本行 → 推导列映射 + 检查必填/可选列
    Imp->>F1: 样本代码归一 + 时区转北京墙钟 + trading_date 归属
    Imp->>Imp: 校验数值/OHLC/周期一致性
    Imp-->>User: InspectReport(can_apply, import_token, column_map, preview, warnings, errors)

    alt can_apply == true
        User->>API: apply(import_token/path, dataset_type, period, column_map, conflict_policy)
        API->>Imp: Pass 1: 全量读取、归一、时区/夜盘/周期/数值校验
        alt 存在任一坏行
            Imp-->>User: 400/非0退出码 (中止，不触碰任何分区)
        else 全量通过
            Imp->>Repo: Pass 2: 按分区/主键合并(overwrite/fill_missing) + 临时文件原子替换
            Repo->>Repo: 失效内存缓存 + 刷新 DuckDB 视图
            Imp->>Imp: 清理 import_token 暂存文件
            Imp-->>User: ApplyResult(written, inserted, overwritten, skipped, partitions)
        end
    end
```

2. **期货在线同步与禁止跨源回退路径**
   - `POST /api/futures/sync` → `kline_sync.sync_futures_*` → `capabilities.capability_gate(cap_id)` + `preferences.get_futures_*_provider()`：
     - 路由为空 `""` → 记录日志 `期货日K ← 未配置`，直接返回 `400` / 失败结果，**不调用任何 Provider**。
     - 选定源不可用或请求失败（如 AkShare 断网、TqSdk 超免费版深度） → 记录带生效源名称的错误日志，直接抛出 `ProviderRequestError`（HTTP `502`），**绝不回退到另一期货源或 TickFlow**。

#### 2.1.3 接口设计

##### A. 通用插件凭据与检测接口（`backend/app/api/settings.py`，全部挂载 `dependencies=_MANAGE`）

| 端点 | 方法 | 请求体 / 参数 | 响应 | 权限与失败行为 |
| --- | --- | --- | --- | --- |
| `/api/settings/plugin-credentials` | `POST` | `{"plugin": "tqsdk", "values": {"tqsdk_user": "...", "tqsdk_password": "..."}}` | `{"ok": true, "plugin_available": true, "plugin": {...}, "probe_message": ...}` | `_MANAGE`；缺必填项返回 `ok=false`；实探失败不落盘 `secrets.json`，响应与日志严格脱敏 |
| `/api/settings/plugin-credentials/{name}` | `DELETE` | 路径参数 `name` | `{"ok": true, "plugin_available": bool, "plugin": {...}}` | `_MANAGE`；仅清 `secrets.json` 中该插件声明的键，不影响 `.env` |
| `/api/settings/plugins/{name}/check` | `POST` | 路径参数 `name` | `{"ok": true, "plugin_available": bool, "plugin": {...}}` | `_MANAGE`；触发 `refresh_plugin(name)` 重新检测依赖与可用性（供 AkShare「检测可用性」） |

> 兼容性：既有 `POST /api/settings/plugin-key` 与 `DELETE /api/settings/plugin-key/{name}` 保持原样，不破坏 `fuyao` / `tdxquant`。

##### B. 期货专属接口（新增 `backend/app/api/futures.py`，挂载于 `main.py`）

| 端点 | 方法 | 权限 | 输入 | 输出 | 错误码 |
| --- | --- | --- | --- | --- | --- |
| `/api/futures/import/inspect` | `POST` | `_MANAGE` | `multipart/form-data`：`file`（可选，≤50MB）或 `local_path`（可选）、`dataset_type` (`daily\|minute\|rollover`)、`period` (`1m\|5m\|15m\|30m\|60m`, 默认 `1m`)、`preset` (`auto\|tqsdk\|standard`)、`column_map`（可选 JSON 字符串） | `InspectReport`：`{import_token, filename, dataset_type, period, total_rows, symbols, date_range, detected_columns, column_map, missing_required, missing_optional, tz_converted_count, preview_rows, warnings, errors, can_apply}` | `400` 扩展名/参数非法；`413` 超过 50MB |
| `/api/futures/import/apply` | `POST` | `_MANAGE` | JSON：`{import_token?, local_path?, dataset_type, period?, column_map, conflict_policy: "overwrite"\|"fill_missing"}` | `ApplyResult`：`{dataset_type, period, total_rows, written, inserted, overwritten, skipped, partitions, warnings}` | `400` token 失效或 Pass 1 校验拦截（含 `errors` 列表） |
| `/api/futures/rollover/derive` | `POST` | `_MANAGE` | JSON：`{products?: string[], confirm_days?: int (默认2, ≥1), conflict_policy?: "overwrite"\|"fill_missing"}` | `{products_processed, events_written, inserted, overwritten, skipped, warnings, skipped_products}` | `400` 参数非法或本地无日K |
| `/api/futures/sync` | `POST` | `_MANAGE` | JSON：`{sync_type: "instruments"\|"daily"\|"minute", symbols?: string[], start_date?: "YYYY-MM-DD", end_date?: "YYYY-MM-DD", period?: "1m"\|"5m"\|"15m"\|"30m"\|"60m", include_expired?: bool (默认 false)}` | `{sync_type, provider, period?, symbols_requested, symbols_succeeded, rows_written, inserted, overwritten, skipped, warnings}` | `400` 能力未配置/维表为空；`502` 选定源拉取失败 |
| `/api/futures/instruments` | `GET` | 公开只读 | Query：`exchange?`, `product_id?`, `contract_type?` | `{items: FuturesInstrument[], total: int, empty_hint: string \| null}` | `200`（无数据时返回空列表与提示） |
| `/api/futures/rollover` | `GET` | 公开只读 | Query：`main_symbol?` | `{items: RolloverEvent[], total: int, empty_hint: string \| null}` | `200`（无数据时返回空列表与提示） |

##### C. 离线导入 CLI 入口

模块入口：`uv run python -m app.futures.offline_import`

```bash
uv run python -m app.futures.offline_import \
  --type minute --period 5m --preset tqsdk \
  --conflict overwrite [--dry-run] <file_or_dir>
```

- 与 Web API 共享同一 `inspect_file()` / `apply_import()` 内核；`--dry-run` 仅执行 `inspect` 并输出 JSON/文本摘要。
- 退出码：`0` 成功；`2` 参数错误；`1` 校验拦截或执行失败。

---

### 2.2 配置变更

| 配置项 | 当前用途与来源 | 默认值/缺失行为 | 生效时机 |
| --- | --- | --- | --- |
| `tqsdk_user` / `TQSDK_USER` | TqSdk 快期账号，写入 `data/user_data/secrets.json`（优先）或 `.env` | 空字符串 → TqSdk 插件标记 `available=False`（进入 `pending`） | 保存探测后调用 `refresh_plugin("tqsdk")` 即时生效 |
| `tqsdk_password` / `TQSDK_PASSWORD` | TqSdk 快期密码，写入 `data/user_data/secrets.json`（优先）或 `.env` | 空字符串 → TqSdk 插件标记 `available=False` | 同上 |
| `futures_instruments_provider` / `futures_daily_provider` / `futures_minute_provider` / `futures_realtime_provider` | 已在 F1 `preferences.py` 声明，F2 前端设置页开放切换与清空 | `""`（未配置，绝不自动指向 TickFlow） | 切换路由后即时生效 |

> 注：不新增全局环境变量或 `config.py` 配置项；临时上传上限（50MB）与 TTL（1800s）使用模块常量，避免过度配置化。

---

### 2.3 分模块详细设计

#### 2.3.1 仓储多周期分区与原子合并（`backend/app/repository.py`）

- 新增常量 `FUTURES_MINUTE_PERIODS: tuple[str, ...] = ("1m", "5m", "15m", "30m", "60m")`。
- 新增内部数据类 `FuturesWriteStats(total_rows, written, inserted, overwritten, skipped, partitions)`。
- 新增 `upsert_futures_daily(df, *, conflict_policy="overwrite") -> FuturesWriteStats`、`upsert_futures_minute(df, *, period="1m", conflict_policy="overwrite") -> FuturesWriteStats`、`upsert_futures_rollover(df, *, conflict_policy="overwrite") -> FuturesWriteStats`：
  - 日K按 `date` 分区，主键 `(symbol, date)`；分钟K按 `period={period}/date={trading_date}/part.parquet` 分区，主键 `(symbol, datetime)`；换月表先读取已有 `futures_rollover.parquet`（如存在）按主键 `(main_symbol, trade_date)` 合并。
  - **`1m` 旧路径无缝合并迁移（防双份与旧行丢失）**：`upsert_futures_minute(period="1m")` 写入 `period=1m/date=YYYY-MM-DD/part.parquet` 前，若该文件尚不存在但 F1 旧路径 `date=YYYY-MM-DD/part.parquet` 存在，则先读取旧文件作为 `existing` 参与合并，原子写入新路径成功后再清理旧文件（及空旧目录），确保不丢失非重叠行且磁盘无双份并存。
  - `overwrite`：旧表去除与新表主键冲突的行，再 `pl.concat([old_kept, new_df])`；统计 `overwritten = 冲突键数`、`inserted = 新表唯一键数 - overwritten`、`skipped = 0`。
  - `fill_missing`：新表去除已存在于旧表主键的行，再 `pl.concat([old_df, new_only])`；统计 `inserted = new_only.height`、`skipped = 新表唯一键数 - inserted`、`overwritten = 0`。
  - 每次写入均通过 `_atomic_write_parquet`（临时文件 + `os.replace`）落盘，完成后同步刷新对应内存缓存与 DuckDB 视图。
- **DuckDB `kline_futures_minute` 视图防跨周期混扫**：当 `kline_futures_minute/period=*` 目录存在时，`refresh_view("kline_futures_minute", ...)` 与启动注册均使用 `read_parquet(..., union_by_name=true, hive_partitioning=true)` 暴露 `period` 分区列，避免 `1m` 与 `15m` 混在无周期标识的同一视图中；若仅存在 F1 旧目录则沿用旧 glob。
- 保留 F1 既有方法 `save_futures_daily` / `save_futures_minute(df, *, period="1m")` / `save_futures_rollover` 签名向后兼容（内部复用上述逻辑）。
- `get_futures_minute(trading_date, symbols=None, period="1m")` 与 `get_futures_minute_range(start_date, end_date, symbols=None, period="1m")`：
  - `period` 不在 `FUTURES_MINUTE_PERIODS` 时抛出 `ValueError`。
  - `period == "1m"` 优先读 `period=1m/date=YYYY-MM-DD/part.parquet`，仅对缺失日期回退读 F1 旧路径 `date=YYYY-MM-DD/part.parquet`；非 `1m` 周期严格只读 `period={period}/`。

#### 2.3.2 离线历史数据导入器（`backend/app/futures/offline_import.py`）

- **文件读取**：支持 `.csv`（UTF-8 / UTF-8-SIG / GBK 容错，优先 UTF-8）与 `.parquet`（`pl.read_parquet`）。
- **列映射推导（`infer_column_map`）**：
  - 按 `preset`（`auto` / `tqsdk` / `standard`）匹配别名表；用户显式传入的 `column_map` 覆盖自动推导结果。
  - 区分必填列（缺任一列 → `can_apply = False`）与可选列（缺失时补 `null` 并写入 `warnings`）。
- **代码归一（BR-01）**：
  - 优先识别 `KQ.m@` / `KQ.i@` 或 `{EXCHANGE}.{code}` 前缀并调用 `symbols.from_tqsdk_symbol(raw, ref_year=row_year)`；
  - 否则调用 `symbols.normalize_futures_symbol(raw, exchange=row_exchange, ref_year=row_year)`（`row_year` 取该行日期年份，保证历史 3 位郑商所合约跨十年准确展开）；
  - 失败行记录 `{row_no, field: "symbol", value, reason}` 阻断。
- **时间、时区与夜盘交易日归属（BR-02）**：
  - 解析时间戳：支持 Unix ns/us/ms/s 数值、带时区偏移字符串（`Z`/`+08:00`）、Polars aware `Datetime`、以及 naive `YYYY-MM-DD HH:MM:SS`。
  - 凡经时区/Unix 转换转为 `Asia/Shanghai` naive 墙钟的记录，累加 `tz_converted_count` 并在 `warnings` 明确提示。
  - 调用 `sessions.resolve_trading_date(dt, is_trading_day_fn=cal_fn)`：白盘落在非交易日（如周六 10:00）触发 `ValueError` → 阻断错误；历史年份超出本地日历范围时降级工作日推算并输出告警。
- **周期一致性校验（BR-03 / AC-02，兼容中国期货节尾截断 bar）**：
  - 对每个合约同一 `trading_date` 内的同节相邻 bar 时间差（仅看 `0 < delta_min <= 60`）统计分布，采用**众数（dominant interval）+ 比例阈值**判定，避免中国商品期货 `10:15` 休市前 `30m/60m` 天然的 `15m/30m/45m` 截断 bar 或非活跃合约偶发跳分钟触发误报：
    - **更粗数据误选细周期**（如 `15m` 数据导入 `1m`）：当样本数 `>= 3`、众数属于标准周期 `{5, 15, 30, 60}` 且严格大于 `expected_min`、且样本中完全不存在 `expected_min` 间隔时，判为阻断错误；
    - **更细数据误选粗周期**（如 `1m` 数据导入 `15m`）：当超过 `20%` 的相邻间隔 `< expected_min` 且众数 `< expected_min` 时，判为阻断错误；
    - 其余稀疏跳分钟仅记录非阻断 `warnings`。
- **金融数值与 OHLC 红线（BR-03）**：
  - `open / high / low / close` 必须有限且 `> 0`，`high >= max(open, close)`，`low <= min(open, close)`，`high >= low`；
  - `volume >= 0`（有限数）；`open_interest` 非空时 `>= 0`。
- **两阶段执行与 `import_token` 生命周期**：
  - `inspect` 默认抽样前 2000 行做快速预检（小文件全量检查），返回前 20 行归一预览 + 前 50 条错误样本；
  - `apply` 必走 **Pass 1 全量校验**（即使文件 >2000 行也全量检查），任一错误即抛出 `OfflineImportValidationError` 且零写入，并**保留** `import_token` 暂存文件以便用户在 Step 2 调整列映射后重试；仅在 Pass 2 成功写入后立即清理 `import_token`（超时 30m 自动清扫）。
- **自动推导换月表（`derive_rollover_from_daily`）**：
  - 从 `repo.get_futures_daily()` 读取所有交割合约，按 `(product_id, exchange)` 分组（可选按 `products` 过滤）。
  - 若某品种 `open_interest` 全为空或全为 `<= 0`，降级 `metric="volume"` 并记录告警；否则 `metric="open_interest"`。
  - 调用 F1 `rollover.detect_rollover_events(..., confirm_days=confirm_days, source="derived")`，合并所有品种事件后经 `repo.upsert_futures_rollover(..., conflict_policy=conflict_policy)` 原子写回。

#### 2.3.3 通用插件凭据 Schema 与生命周期管理（`loader.py` + `api/settings.py` + `main.py`）

- `backend/app/data_providers/custom/loader.py`：
  - `_manifest_status()` 解析 `manifest.get("credentials")`：为每个字段读取 `secrets_store.load().get(key)` 与 `os.environ.get(env)`，输出 `credentials_schema: list[dict]`（含 `key, env, label, type, required, secret, placeholder, configured, masked, source`），绝不输出明文。
  - 新增 `probe_plugin_credentials(name: str, values: dict[str, str]) -> tuple[bool | None, str]`：导入插件入口模块的 `probe_credentials(values)`，执行探测并用所有 `secret=True` 的输入值做字符串替换脱敏后再返回消息。
  - 新增 `close_all() -> None`：遍历 `_PROVIDERS` 调用 `provider.close()`，供 `backend/app/main.py` lifespan shutdown 阶段调用，确保 `TqApi` 后台线程优雅退出（NFR-01）。
- `backend/app/services/preferences.py`：
  - 修正 `_validated_optional_provider()` 白名单：允许 `custom_sources.names() | {p["name"] for p in custom_sources.list_plugins()}`（即已声明但当前暂不可用的插件名继续保留在路由偏好中，仅对完全未知/已删除的源回退 `""`）。`build_capability_matrix` 与 `capability_gate` 仍按 `effective in candidates` 判定 `usable=False`，从而准确区分设置页的「未配置（`current=""`）」与「能力不可用（`current!="" && !usable`）」两态。
- `backend/app/api/settings.py`：
  - 新增 `POST /api/settings/plugin-credentials`（先探后存：探测通过才写 `secrets.json` 并 `refresh_plugin`，若刷新失败则回滚 `secrets.json`）、`DELETE /api/settings/plugin-credentials/{name}` 与 `POST /api/settings/plugins/{name}/check`，全部带 `dependencies=_MANAGE`。

#### 2.3.4 天勤免费版插件（`backend/app/plugins/tqsdk/`）

- `plugin.yaml`：声明 `name: tqsdk`、`runtime: python`、`datasets: [futures_instruments, futures_daily, futures_minute, futures_realtime]`、`credentials: [tqsdk_user, tqsdk_password]` 及免费版 8000 根 K 线 `usage_notes`。
- `worker.py`（`TqWorkerThread`）：
  - 独立 `daemon=True` 后台线程持有 `TqApi(auth=TqAuth(user, password))`，所有 SDK 调用（`get_kline_serial`、`get_quote`、`query_quotes`）均通过 `submit(fn, timeout=...)` 投递至该线程串行执行。
  - 断连或单次调用超时触发重建/报错，绝不阻塞 FastAPI 事件循环；`close()` 发送退出信号并 `join(timeout=5.0)`。
- `provider.py`：
  - `availability()`：检查 `tqsdk` 包是否可导入且 `tqsdk_user` / `tqsdk_password` 非空；任一缺失返回 `(False, 明确中文原因)`。
  - `probe_credentials(values)`：在独立短生命周期线程中构造 `TqApi(auth=TqAuth(...))` 并 `wait_update(deadline=...)` 验证鉴权，立即 `api.close()` 回收；捕获异常并脱敏密码返回 `(False, reason)`。
  - 免费版深度边界与断连恢复：常量 `FREE_TIER_MAX_BARS = 8000`。请求 `[start, end]` 与 `period` 换算所需根数超过 `8000` 时直接抛出带免费版提示文案（`COPY-05`）的 `ProviderRequestError`，绝不静默截断伪装完整历史；运行期 `TqApi` 遇断连异常时关闭坏 worker 并在本次请求 fail-closed 报错，下一次请求懒重建 worker（不做无限重试）。
  - 代码与单位转换：入参经 `symbols.to_tqsdk_symbol`，出参经 `symbols.from_tqsdk_symbol`；时间戳（纳秒 UTC epoch）转为 naive 北京墙钟 `datetime` 与 `trading_date`；`volume` / `open_interest` 保持手数；`change_pct` 按 `(last_price - pre_settlement) / pre_settlement` 计算小数制（`pre_settlement <= 0` 时返回 `None`）。

#### 2.3.5 AkShare 期货插件（`backend/app/plugins/akshare_futures/`）

- `plugin.yaml`：声明 `name: akshare_futures`、`runtime: python`、`datasets: [futures_daily, futures_instruments]`，无 `credentials` / `api_key_env`。
- `provider.py`：
  - `availability()`：仅检查 `importlib.util.find_spec("akshare") is not None`，缺失返回 `(False, "未检测到 akshare 依赖，请先安装 akshare")`。
  - `get_futures_daily(symbols, start_date, end_date)`：
    - 遍历 `symbols`：调用 `symbols.to_akshare_symbol(sym)`（`999` 指数直接抛出 `ProviderRequestError` fail-closed）；主连（`888`）调 `ak.futures_main_sina`，交割合约调 `ak.futures_zh_daily_sina`。
    - 映射 `date`, `open`, `high`, `low`, `close`, `volume`（手）, `open_interest` (`hold`), `settlement_price` (`settle`)；**先按 `date` 升序对全量上游表计算 `pre_settlement = settlement_price.shift(1)`，再按 `[start_date, end_date]` 过滤**，避免区间首日误丢 `pre_settlement`。
    - 上游异常或全部返回空数据时抛出 `ProviderRequestError`，严禁静默切源。
  - `get_futures_instruments(symbols=None)`：
    - 调用 AkShare 交易所品种/合约列表接口，按 `from_akshare_symbol` 归一代码；缺失的 `session_profile`、`fee_type` 等结构字段通过 F1 `specs.resolve_instrument_spec()` 补齐，数值字段缺失保持 `None`（绝不硬编码品种参数）。

#### 2.3.6 期货同步接线（`kline_sync.py`）与专属 API（`api/futures.py`）

- `backend/app/services/kline_sync.py`：
  - 新增内部辅助 `_resolve_futures_provider(cap_id: str) -> tuple[str, Any]`：
    - 校验 `capability_gate(cap_id)`，若 `usable=False` 记录 `logger.warning("期货同步跳过: %s", gate_label)` 并抛出 `DailySourceUnavailableError(f"{gate_label}，请在「设置 → 数据源」配置可用提供方")`；
    - 通过 `custom.get_provider(provider_name)` 获取已激活插件实例并返回 `(provider_name, provider)`。**绝不触碰 TickFlow 或任何备选源**。
  - 新增 `sync_futures_instruments(repo, symbols=None)`、`sync_futures_daily(repo, symbols=None, start_date=None, end_date=None, include_expired=False)`、`sync_futures_minute(repo, symbols=None, start_dt=None, end_dt=None, period="1m", include_expired=False)`：
    - 当 `symbols` 为空且同步日K/分钟K时，从 `repo.get_futures_instruments()` 获取合约列表（默认 `include_expired=False` 过滤 `expire_date is None or expire_date >= today`，避免拉取大量已退市合约触发免费源限频）；维表为空则直接抛出 `ValueError("本地尚无期货合约维表，请先同步期货合约维表或指定合约列表")`。
    - 拉取结果经 `repo.save_futures_instruments` / `repo.upsert_futures_daily` / `repo.upsert_futures_minute` 原子落盘并刷新缓存/视图。
- `backend/app/api/futures.py`：
  - 薄路由层，挂载 `prefix="/api/futures", tags=["futures"]`，写操作（`import/inspect`、`import/apply`、`rollover/derive`、`sync`）均加 `dependencies=_MANAGE`，读操作（`instruments`、`rollover`）只读 `request.app.state.repo` 并经 `specs.resolve_instrument_spec` 合并默认规则输出。
  - 在 `backend/app/main.py` 注册 `app.include_router(futures.router)`。

#### 2.3.7 前端设置页双分组、动态凭据表单与离线导入向导

- `frontend/src/pages/settings/DataSources.tsx`：
  - 补齐 `CAP_ICON` 与 `DATASET_LABEL` 的 4 项期货图标与短标签。
  - `CapabilityRoutingSection` 按 `cap.market` 拆为「`A股 / 权益能力（{equityCaps.length}）`」与「`中国期货能力（{futuresCaps.length}）`」两组，各自拥有独立的「恢复默认」（`EQUITY_DEFAULT_ROUTING`）与「清空期货路由」（`FUTURES_DEFAULT_ROUTING`）按钮。
  - `CapabilityCard` 在 `!cap.usable` 时区分 `cap.current === ''` 显示「未配置」与 `cap.current !== ''` 显示「能力不可用」；对 `cap.id === 'futures_realtime'` 显示提示「盘中/夜盘实时轮询将于后续看盘阶段启用」。
  - `PluginDetail` 与卡片网格：
    - 允许无 `api_key_env` 但不可用的内置插件（如 `akshare_futures`）点击打开详情，展示依赖安装提示与「检测可用性」按钮；
    - 新增 `PluginCredentialsConfig` 组件：当 `plugin.credentials_schema?.length > 0` 时按 Schema 动态渲染多字段表单（`text` / `password` 显隐切换、脱敏已保存值与来源标注、「保存并检测」/「验证中…」/「清除凭据」），兼容既有单 Key `PluginKeyConfig`。
  - 在 `DataSources` 页面下方渲染 `<FuturesOfflineImportCard />`。
- `frontend/src/pages/settings/FuturesOfflineImportCard.tsx`（新增）：
  - 头部含「从日K推导主连换月表」快捷按钮；
  - 主体为 3 步 Stepper（选择文件与类型/周期/预设 → 预览与映射确认/冲突策略 → 导入结果），遵循 `UI-02` 与 `COPY-10` ~ `COPY-12` 文案规范，提交期间禁用按钮防重复提交。

---

### 2.4 供评审的代码设计（for review check）

本次涉及多周期分区兼容、两阶段离线导入校验、通用插件多字段凭据 Schema、TqApi 独立线程隔离与禁止静默跨源同步等核心高风险逻辑，完整代码骨架、签名、状态机与关键分支详见代码附录：

- **[CODE_DESIGN.md](CODE_DESIGN.md)**
  - [§1 多周期期货分钟分区与原子合并（`repository.py`）](CODE_DESIGN.md#1-多周期期货分钟分区与原子合并repositorypy) — Review 重点：`1m` 旧分区读回退、`fill_missing` vs `overwrite` 去重统计、原子写与 DuckDB 刷新。
  - [§2 离线历史数据导入器（`offline_import.py`）](CODE_DESIGN.md#2-离线历史数据导入器offline_importpy) — Review 重点：时区转北京墙钟、周期错配判定算法、Pass 1 全量拦截与临时 token 路径安全。
  - [§3 通用插件凭据 Schema 扩展（`loader.py` + `api/settings.py`）](CODE_DESIGN.md#3-通用插件凭据-schema-扩展loaderpy--apisettingspy) — Review 重点：先探后存回滚、密码脱敏防泄漏、与 `api_key_env` 零回归兼容。
  - [§4 天勤免费版插件（`plugins/tqsdk/`）](CODE_DESIGN.md#4-天勤免费版插件tqsdk) — Review 重点：`TqWorkerThread` 事件循环隔离、超时与 shutdown 回收、8000 根免费版边界。
  - [§5 AkShare 期货插件（`plugins/akshare_futures/`）](CODE_DESIGN.md#5-akshare-期货插件akshare_futures) — Review 重点：`888`/交割合约路由、`999` fail-closed、`specs.py` 默认兜底。
  - [§6 期货同步接线与专属 API（`kline_sync.py` + `api/futures.py`）](CODE_DESIGN.md#6-期货同步接线与专属-apikline_syncpy--apifuturespy) — Review 重点：禁跨源回退门禁、上传大小/扩展名校验与 `_MANAGE` 保护。

---

## 3. 风险评估

| 风险与触发条件 | 影响 | 缓解措施 | 验证方式 |
| --- | --- | --- | --- |
| `TqApi` 内部事件循环挂死或退出未释放，导致 FastAPI 进程无法退出或请求堆积 | 后端挂死、需强杀进程 | `TqWorkerThread` 设为 `daemon=True`，所有请求强制超时（15s/30s），`main.py` lifespan shutdown 调用 `custom_sources.close_all()` 显式关闭并 `join(5s)` | 单测 Mock 阻塞/超时/shutdown 路径，断言线程回收（AC-06） |
| 离线大文件或坏行在写盘中途报错导致分区部分覆盖 | 历史行情损坏、重复行或脏分区 | 两阶段执行：Pass 1 全量校验通过才进入 Pass 2；每分区写临时文件 + `os.replace` 原子替换；Web 上传限制 50MB | 坏行/周期错配单测对比写入前后分区字节哈希不变（AC-02） |
| 历史 CSV 含 3 位郑商所代码（如 `MA609`）跨越 2016/2026 十年边界 | 展开成错误年份合约（如 `MA2609` vs `MA1609`） | 调用 `normalize_futures_symbol(..., ref_year=row_date.year)`，以该行自身交易日期年份作为锚点而非当前系统年份 | 单测覆盖 2016 年与 2026 年 `MA609` 同批导入（AC-01） |
| 密码或敏感凭据意外出现在探测失败报错、日志或 API 响应中 | 凭据泄漏 | `probe_plugin_credentials` 对所有 `secret=True` 值执行字符串脱敏替换；响应仅返回 `secrets_store.mask()` 结果 | 单测注入含密码异常，断言 HTTP 响应与日志均不含明文（AC-06） |
| AkShare 上游接口列名/格式变动或网络超时 | 期货日K同步失败 | 边界显式校验必需列，异常统一转为 `ProviderRequestError` 明确报错，绝不静默切源或写入空/错值 | Mock 缺列/空表/网络异常契约测试（AC-07、AC-08） |
| 前端设置页能力路由重构误改 A 股默认重置或单 Key 插件 | A 股用户路由丢失或 fuyao/tdxquant 无法配 Key | 拆分权益/期货两组独立重置；`PluginCredentialsConfig` 与 `PluginKeyConfig` 按字段分支共存，不修改单 Key 路径 | 前端 `pnpm build` + 权益/期货互不干扰验证（AC-09） |

---

## 4. 兼容性考量

| 端与版本/协议组合 | 是否兼容及依据 | breaking change / 旧端行为 | 是否需配套发版与上线顺序 |
| --- | --- | --- | --- |
| 既有 A 股 `stock / etf / index` 数据与同步 | 100% 兼容：不改 A 股分区路径、Schema、`iter_daily_frames` 及 `EQUITY_DEFAULT_ROUTING` | 无 | 无需 |
| F1 既有 `data/kline_futures_minute/date=YYYY-MM-DD/part.parquet` | 100% 兼容：`get_futures_minute(period="1m")` 优先读 `period=1m/`，缺失自动回退旧路径 | 无；新写入统一落 `period={period}/` | 无需数据迁移 |
| 既有内置/外部单 Key 插件（`fuyao`、`tdxquant`） | 100% 兼容：保留 `api_key_env`、`api_key_masked` 与 `/api/settings/plugin-key` 原路径与语义 | 无 | 无需 |
| 既有 `secrets.json` / `preferences.json` | 100% 兼容：新增 `tqsdk_user` / `tqsdk_password` 键仅在保存时合并写入，期货 4 项路由偏好默认 `""` | 无 | 无需 |

---

## 5. 任务分解

| 任务 | 关联模块/决策 | 变更文件（新增/修改/删除） | 前置依赖 | 交付物与验收条件 |
| --- | --- | --- | --- | --- |
| T1：仓储多周期期货分钟分区与原子合并统计 | §2.3.1 | 修改：`backend/app/repository.py`；新增/扩展：`backend/tests/test_futures_repository_multiperiod.py` | F1 已就绪 | 支持 `1m/5m/15m/30m/60m` 隔离存储、`1m` 读兼容旧分区、`overwrite`/`fill_missing` 幂等合并与 DuckDB 视图刷新（AC-03） |
| T2：离线历史数据导入器核心 + 换月推导 + CLI | §2.3.2 | 新增：`backend/app/futures/offline_import.py`、`backend/tests/test_futures_offline_import.py` | T1 | 完成 `inspect`/`apply`/暂存 token/周期校验/两阶段原子写/日K推导换月表/CLI 入口，覆盖 AC-01 ~ AC-05 |
| T3：通用插件 `credentials` Schema、可选路由白名单与生命周期关闭 | §2.3.3 | 修改：`backend/app/data_providers/custom/loader.py`、`backend/app/data_providers/custom/__init__.py`、`backend/app/services/preferences.py`、`backend/app/api/settings.py`、`backend/app/main.py`；新增：`backend/tests/test_plugin_credentials.py` | 无 | 支持 `plugin.yaml` 多字段 `credentials` 声明、先探后存、脱敏回显、清除、`/plugins/{name}/check`、不可用插件保留路由值（支持「能力不可用」态）与 shutdown `close_all()`，`fuyao`/`tdxquant` 零回归（AC-06, AC-09） |
| T4：天勤免费版插件（TqSdk） | §2.3.4 | 新增：`backend/app/plugins/tqsdk/{plugin.yaml,requirements.txt,__init__.py,worker.py,provider.py}`、`backend/tests/test_plugin_tqsdk.py` | T3 | 独立线程隔离 `TqApi`、快期凭据探测、合约维表/实时快照/日K/多周期分钟K 映射与免费版深度边界提示，纯 Mock 全绿（AC-06） |
| T5：AkShare 期货插件 | §2.3.5 | 新增：`backend/app/plugins/akshare_futures/{plugin.yaml,requirements.txt,__init__.py,provider.py}`、`backend/tests/test_plugin_akshare_futures.py` | T3 | 交割/主连日K、结算价/持仓量、合约维表与 `specs.py` 兜底、软失败隔离，纯 Mock 全绿（AC-07） |
| T6：期货同步接线与 `api/futures.py` 路由 | §2.3.6 | 修改：`backend/app/services/kline_sync.py`、`backend/app/main.py`；新增：`backend/app/api/futures.py`、`backend/tests/test_futures_sync_and_api.py` | T1, T2, T4, T5 | `sync_futures_*` 严格禁跨源回退；`api/futures.py` 6 个端点与权限/大小/错误码测试通过（AC-04, AC-08） |
| T7：前端设置页双分组、动态凭据表单与离线导入 UI | §2.3.7 | 修改：`frontend/src/lib/api.ts`、`frontend/src/lib/queryKeys.ts`、`frontend/src/pages/settings/DataSources.tsx`；新增：`frontend/src/pages/settings/FuturesOfflineImportCard.tsx` | T3, T6 | 能力路由权益/期货双分组隔离、多字段凭据表单、AkShare 可用性检测、3 步离线导入与推导换月表；`pnpm build` 通过且桌面/窄屏走查无错位（AC-09） |
| T8：全量回归与代码门禁验证 | BR-08 | 无新增业务代码 | T1 ~ T7 | 受影响后端 `pytest`（含 A 股回归）、`uv run ruff check`、前端 `pnpm build`、`git diff --check` 全绿（AC-10） |
