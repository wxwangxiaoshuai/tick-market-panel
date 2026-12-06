# F1：期货核心域模型、存储分区与能力路由 技术方案

> Feature：[999-futures-foundation](../BRIEF.md) | 有效需求来源：[CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md)（F1 阶段定义） | Profile：`standard` | 模板：`mai-specs/_templates/TECH_DESIGN.tmpl.md` | 代码基线：`main@51f09291` | 状态：评审通过（R1 已修订，见 [design_review.md](../review/design_review.md)）

## 需求依据与验收

本 Feature 为纯后端基座阶段（无独立 PRD），唯一有效需求来源为 [CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) 第 2 节（架构红线与金融口径契约）、第 3 节（目标模块与数据契约地图）与第 4 节（`F1` 定义），并遵守仓库根规范 [CONTRIBUTING.md](../../../CONTRIBUTING.md) 及 [docs/secondary-development.md](../../../docs/secondary-development.md)。

### 范围边界

- **In-Scope**：
  1. 新增 `backend/app/futures/` 领域包：`symbols.py`、`sessions.py`、`specs.py`、`rollover.py`（高内聚、零网络依赖）。
  2. 最小扩展 `backend/app/parquet.py` 与 `backend/app/repository.py`：支持期货日 K、期货 enriched 日 K、期货分钟 K（按 `trading_date` 分区）、合约规格维表、主力换月表的原子读写与 DuckDB 视图挂载。
  3. 最小扩展 `backend/app/data_providers/capabilities.py`、`backend/app/services/preferences.py`、`backend/app/api/settings.py`：新增 `futures_instruments`、`futures_daily`、`futures_minute`、`futures_realtime` 四个独立能力路由族（`tf_tier=None`，不与 TickFlow 套餐耦合）。
  4. **A 股零回归最小前端防崩溃保护**：在 `frontend/src/lib/api.ts`、`frontend/src/lib/provider-routing.ts`、`frontend/src/pages/settings/DataSources.tsx`、`frontend/src/components/Layout.tsx`、`frontend/src/custom/source-packages/extension.tsx` 中安全处理 `tf_tier: null`、`default: ""` 与 `market: "futures"`，避免新增期货能力后引起前端编译失败、运行时 `TypeError`、设置页露出 4 张不可用期货空卡或把未装期货插件的 A 股用户侧边栏健康徽章拉成警示状态。
- **Out-of-Scope**：
  - 不实现任何第三方数据源网络请求（TqSdk / AkShare 插件归 `F2`）。
  - 不实现离线导入器 `offline_import.py` 与 `/api/futures/*` HTTP API（归 `F2`）。
  - 不修改 `QuoteService`、`indicators/pipeline.py`、K 线/分时图表、策略引擎、监控、保证金账务、回测或模拟盘（归 `F3`–`F7`）。
  - 不构建前端设置页期货专属分组 UI（归 `F2`）。

### 规范化验收条件（AC）

| AC 编号 | 验收维度 | 可判定验收标准 |
| --- | --- | --- |
| `AC-1` | 标的代码归一与双向映射 | 覆盖 6 大交易所（`SHFE`/`DCE`/`CZCE`/`INE`/`GFEX`/`CFFEX`）：全部大写；郑商所 3 位年月（如 `MA609`、`SR005`）按参考年份准确补齐 4 位（`MA2609.CZCE`、`SR3005.CZCE` 等跨十年/边界场景）；正确识别具体交割合约、主力连续（`888`）、品种指数（`999`）；TqSdk（`SHFE.rb2610` / `KQ.m@SHFE.rb` / `KQ.i@SHFE.rb`）与 AkShare（`RB0` / `rb2610`）双向映射可逆且非法输入 fail-closed 抛 `ValueError`。 |
| `AC-2` | 夜盘时段与 `trading_date` 归属 | 覆盖 6 种标准时段模板（`DAY_COMMODITY`/`NIGHT_2300`/`NIGHT_0100`/`NIGHT_0230`/`CFFEX_EQUITY`/`CFFEX_BOND`）；`datetime` 严格校验/输出北京墙钟 naive `datetime`；`>= 18:00` 夜盘归属下一交易日（周五夜盘归属下周一、节前最后交易日无夜盘返回显式无夜盘或由日历判定）；`< 06:00` 凌晨（00:00–02:30）归属当日（交易日）或下一交易日（周六凌晨归属下周一）。 |
| `AC-3` | 合约规格维表与零品种硬编码 | `specs.py` 提供 `FuturesInstrument` 结构与交易所基础默认兜底规则，业务代码无任何 `if product == "RB"` 硬编码；用户覆盖字段（如 `margin_ratio`/`open_fee`/`close_today_fee`）按合约级 > 品种级 > 同步维表 > 交易所默认四级确定性合并，缺失数值不伪造为 0。 |
| `AC-4` | 换月检测与连续复权计算 | `rollover.py` 定义 `futures_rollover` 标准契约；支持基于日 K 成交量/持仓量规则检测主力切换日并产出 `roll_gap` / `roll_ratio`；价差法（`back_diff`）与比率法（`back_ratio`）向后复权计算满足换月日跳空消除且最新主力合约价格与原始价严格一致。 |
| `AC-5` | Parquet 存储分区与 DuckDB 视图 | `DataStore` 与 `KlineRepository` 支持 `futures_instruments.parquet`、`futures_rollover.parquet`（单文件原子写）与 `kline_futures_daily/`、`kline_futures_daily_enriched/`、`kline_futures_minute/`（按 `date=YYYY-MM-DD/part.parquet` 原子分区写，分钟线按 `trading_date` 分区）；对应 DuckDB 视图可查询；重复写入幂等去重；A 股 `kline_daily_all` / `kline_enriched_all` / `kline_minute_all` / `instruments_all` 视图不混入期货数据。 |
| `AC-6` | 能力路由独立性与 A 股零回归 | `CAPABILITY_REGISTRY` 新增 4 个 `market="futures"` 能力（`tf_tier=None`，`default=""`）；未安装期货插件时 `tf_available=False`、`usable=False`、`candidates=[]`；安装/mock 期货插件并配置后 `usable=True` 且不受 TickFlow 档位影响；`preferences` 非法期货源回退 `""`（不回退 `"tickflow"`）；现有 A 股 `repository`/`capabilities`/`settings` 测试全绿、`ruff check` 零新增告警、前端 `pnpm build` 通过且无 `tf_tier=null` 崩溃或侧边栏健康徽章误报。 |

---

## 1. 方案概述

### 1.1 设计目标和设计原则

- **方案分级（`docs/secondary-development.md`）**：**L3 原生一等公民**。期货数据流直接接入 `DataStore`、`KlineRepository` 与 `CAPABILITY_REGISTRY`，不走 `app/custom/` 复制平行仓储。
- **高内聚独立域 + 核心最小接线**：所有中国期货领域规则（代码、夜盘、规格、换月）集中在新建包 `backend/app/futures/`，对核心热点文件（`parquet.py`、`repository.py`、`capabilities.py`、`preferences.py`、`api/settings.py`）仅做最小、显式分流接线。
- **零品种硬编码**：绝不在逻辑中硬编码个别品种的乘数、tick 或保证金；基础兜底仅按交易所/资产大类提供缺省模板，真实参数全部来自 `futures_instruments` 维表。
- **Fail-Closed 与 A 股零回归**：无法解析的期货代码、带时区的非北京时间戳、缺失的结算价/乘数一律显式报错或返回 `None`；存量 A 股目录、Parquet Schema、DuckDB 统一视图、偏好默认值与前端设置页 100% 兼容。

### 1.2 整体架构

```mermaid
flowchart TB
    subgraph Domain["backend/app/futures/ (新增纯领域内核)"]
        SYM["symbols.py\n代码解析 / 郑商所3→4 / 外部双向映射"]
        SES["sessions.py\n6类时段模板 / 夜盘 trading_date 归属"]
        SPC["specs.py\nFuturesInstrument / 维表合并 / 交易所兜底"]
        ROL["rollover.py\n换月日检测 / 价差与比率复权"]
    end

    subgraph Storage["核心存储最小扩展"]
        PQ["parquet.py\n新增5套 FUTURES_* Schema 与兼容扫描器"]
        REPO["repository.py\nDataStore 建目录+DuckDB视图\nKlineRepository 原子读写与缓存"]
    end

    subgraph Routing["能力路由最小扩展"]
        CAP["capabilities.py\n新增4个 market=futures 能力 (tf_tier=None)"]
        PREF["services/preferences.py\n新增4个期货 getter (空值回退 '')"]
        API["api/settings.py\nDataProvidersIn + matrix 注入"]
        FE["frontend 最小防崩溃保护\napi.ts / DataSources.tsx / Layout.tsx"]
    end

    SYM --> SPC
    SYM --> ROL
    SPC --> REPO
    ROL --> REPO
    PQ --> REPO
    PREF --> CAP
    PREF --> API
    CAP --> API
    API --> FE
```

### 1.3 关键决策与 Review 索引

| 决策 | 推荐及理由 | 代价与备选 | 待判断事项/确认状态 | 详情 |
| --- | --- | --- | --- | --- |
| **D1：DuckDB `*_all` 跨资产视图不并入期货** | `kline_daily_all` / `kline_enriched_all` / `kline_minute_all` / `instruments_all` 保持仅含 `stock/etf/index`，期货通过独立视图 `kline_futures_*` / `futures_instruments` / `futures_rollover` 访问。避免存量全市场选股、看板或 DuckDB 统计 SQL 意外扫出期货合约造成口径污染。 | 后续若出现跨股票+期货组合查询需显式 `UNION`，但当前 F1–F7 均按 `asset_type` 分流，无跨市场混合扫描需求。 | 已确认（符合 A 股零回归红线） | [2.3.5](#235-repositorypy-存储分区与-duckdb-视图) |
| **D2：期货能力默认源 `default=""` 与 `market` 字段** | `CAPABILITY_REGISTRY` 新增 `market: "equity" \| "futures"`（缺省兼容 `"equity"`）；4 个期货能力 `tf_tier=None`、`default=""`、`preferences` 非法源回退 `""`。TickFlow 不支持中国期货，回退 `"tickflow"` 会导致语义错误。 | 需同步在 `capabilities.py` 处理 `tf_tier is None` 并在前端做最小空值/市场过滤，避免崩溃与侧边栏误报。备选：单独建 `/api/settings/futures-capability-matrix`——否决，违背「能力矩阵单一权威来源」契约。 | 已确认（经源码调研发现真实崩溃点） | [2.3.6](#236-能力路由与最小前端防护) |
| **D3：交易日历采用可注入回调 + 工作日兜底** | `sessions.py` 的 `resolve_trading_date(dt, *, trading_days=None, is_trading_day_fn=None)` 支持注入交易日集合/回调；未注入时退化为「周一至周五工作日兜底」，不耦合外部日历包也不硬编码逐年节假日表。 | 离线未注入日历时无法感知法定调休假日，调用方（F2/F3）传入本地日K日期或日历集合即可精确判定。备选：在代码内硬编码 2020–2030 节假日列表——维护成本高且每年需发版更新。 | 已确认（MVP 最小维护成本） | [2.3.2](#232-sessionspy-夜盘时段与-trading_date-归属) |
| **D4：郑商所 3 位年月补齐规则** | 郑商所 3 位代码（如 `MA609`、`CF005`）按参考年份 `ref_year`（默认当前北京年份）映射至距 `ref_year` 最近的合法十年窗口 `[-3, +6]`（例如 2026 年下 `609`→`2609`，`005`→`3005`，`509`→`2509`），同时允许调用方传入历史数据的 `ref_year`（如 2019 年历史 CSV 中 `905`→`1905`）。 | 导入深历史郑商所 3 位代码数据时，F2 离线导入器必须从该行 `trade_date.year` 传入 `ref_year`。备选：固定加 `202`——跨 2030 或导入 201x 历史数据必错。 | 已确认 | [2.3.1](#231-symbolspy-代码解析与外部双向映射) |
| **D5：期货单文件维表/换月表放 `data/` 根路径** | 严格遵循总纲 3.2 节锚点：`data/futures_instruments.parquet` 与 `data/futures_rollover.parquet` 为单文件原子写（使用 `replace_with_retry`），不套一层冗余子目录。DuckDB 视图以单文件路径挂载。 | 与股票 `instruments/instruments.parquet` 目录层级略有不同，但路径已由总纲锁定且代码封装在 `KlineRepository` 内，上层无感知。 | 已确认（对齐总纲 3.2） | [2.3.5](#235-repositorypy-存储分区与-duckdb-视图) |

---

## 2. 详细设计方案

### 2.1 核心结构设计

#### 2.1.1 数据结构设计（Parquet Schema 契约）

所有新增 Schema 集中在 `backend/app/parquet.py`，沿用 `scan_parquet_compat(..., missing_columns="insert", extra_columns="ignore")` 容忍后续增量加列。

1. **`FUTURES_INSTRUMENTS_SCHEMA`**（`data/futures_instruments.parquet`，单文件原子写）：
   - 主键：`symbol`（`Utf8`，统一内部代码如 `RB2610.SHFE`、`RB888.SHFE`）
   - 核心列：`name` (`Utf8`)、`exchange` (`Utf8`)、`product_id` (`Utf8`)、`contract_type` (`Utf8`: `"contract" | "main" | "index"`)、`multiplier` (`Float64`)、`price_tick` (`Float64`)、`margin_ratio` (`Float64`)、`limit_ratio` (`Float64`)、`session_profile` (`Utf8`)、`fee_type` (`Utf8`: `"per_lot" | "by_amount"`)、`open_fee` (`Float64`)、`close_fee` (`Float64`)、`close_today_fee` (`Float64`)、`listing_date` (`Date`)、`expire_date` (`Date`)、`underlying_symbol` (`Utf8`)、`updated_at` (`Int64`, 毫秒时间戳)
2. **`FUTURES_ROLLOVER_SCHEMA`**（`data/futures_rollover.parquet`，单文件原子写）：
   - 主键：`(main_symbol, trade_date)`
   - 列：`main_symbol` (`Utf8`)、`trade_date` (`Date`)、`from_symbol` (`Utf8`)、`to_symbol` (`Utf8`)、`roll_gap` (`Float64`, `to_close - from_close`)、`roll_ratio` (`Float64`, `to_close / from_close`)、`source` (`Utf8`)
3. **`FUTURES_DAILY_STORAGE_SCHEMA`**（`data/kline_futures_daily/date=YYYY-MM-DD/part.parquet`）：
   - 在 `DAILY_STORAGE_SCHEMA` 基础上扩展：`open_interest` (`Float64`)、`settlement_price` (`Float64`)、`pre_settlement` (`Float64`)
4. **`FUTURES_ENRICHED_STORAGE_SCHEMA`**（`data/kline_futures_daily_enriched/date=YYYY-MM-DD/part.parquet`）：
   - 标准 OHLCV + `amount` + `quote_ts` + `raw_close` / `raw_high` / `raw_low` + 期货专属列：`open_interest` (`Float64`)、`settlement_price` (`Float64`)、`pre_settlement` (`Float64`)、`oi_change` (`Float64`)、`limit_up_price` (`Float64`)、`limit_down_price` (`Float64`)
5. **`FUTURES_MINUTE_STORAGE_SCHEMA`**（`data/kline_futures_minute/date=YYYY-MM-DD/part.parquet`，分区键为 `trading_date`）：
   - 列：`symbol` (`Utf8`)、`datetime` (`Datetime("us")`, 北京墙钟 naive)、`trading_date` (`Date`)、`open` (`Float64`)、`high` (`Float64`)、`low` (`Float64`)、`close` (`Float64`)、`volume` (`Float64`)、`amount` (`Float64`)、`open_interest` (`Float64`)

#### 2.1.2 数据流设计

F1 仅打通「领域归一化 → 仓储原子持久化 → DuckDB/Polars 读取」与「偏好读取 → 能力矩阵构建 → API 输出」两条基座链路：

- **写入与缓存一致性链路**：
  - 单文件（`futures_instruments` / `futures_rollover`）：`_write_lock` 内执行 `_atomic_write_parquet(df, path)`（`.tmp` + `replace_with_retry`）→ 清除对应内存缓存（`_futures_instruments_cache` / `_futures_rollover_cache`）→ 在 `_ddl_lock` 内调用 `refresh_view(...)` 刷新 DuckDB 视图。
  - 按日分区（`kline_futures_daily` / `kline_futures_daily_enriched` / `kline_futures_minute`）：按 `date`（分钟线按 `trading_date`）拆分区 → 扩展 `_optimistic_upsert_partition(..., key_cols=("symbol", "date"))` 乐观锁合并去重（日 K 按 `["symbol", "date"]`、分钟线按 `["symbol", "datetime"]`，`keep="last"`）；`kline_futures_daily_enriched` 在 F1 先传 `publication=None` 走原子分区写，待 F3 接入期货指标流水线时再按需对接世代号机制。
- **失败路径（Fail-Closed）**：
  - 写入 `.tmp` 失败时清理临时文件，不破坏原 Parquet；
  - 未知交易所/非法期货代码、带 tzinfo 的非北京时间或无法归属的异常时间戳直接抛 `ValueError`；
  - 能力路由中配置了已卸载/非法期货插件名时，`preferences` 打 warning 并自愈回退 `""`，`usable=False`，绝不静默切向 `"tickflow"`。

#### 2.1.3 接口设计

1. **能力路由 API（现有端点增量字段，完全向后兼容）**：
   - `GET /api/settings/capability-matrix`：响应 `capabilities` 数组追加 4 项（`id` 为 `futures_instruments` / `futures_daily` / `futures_minute` / `futures_realtime`），每项携带 `"market": "futures"`、`"tf_tier": null`、`"tf_available": false`、`"default": ""`。原有 7 项补充 `"market": "equity"`，其余字段语义不变。
   - `GET /api/settings/preferences`：同步返回 4 个期货 `*_provider` 当前生效值。
   - `PUT /api/settings/preferences/data-providers`：`DataProvidersIn` 新增 4 个可选字段：
     - `futures_instruments_provider: str | None = None`
     - `futures_daily_provider: str | None = None`
     - `futures_minute_provider: str | None = None`
     - `futures_realtime_provider: str | None = None`
     响应字典同步返回这 4 个字段的当前生效值。删除/卸载数据源时，若上述 4 个字段指向被删数据源，同步重置为 `""`。
2. **内部 Python 模块公开 API**：见 2.3 与 2.4 节代码设计。

### 2.2 配置变更

所有新增偏好均存于现有 `preferences.json`，通过 `backend/app/services/preferences.py` 读写，不新增配置文件或环境变量。

| 配置项（`preferences.json` 键） | 当前用途与来源 | 默认值/缺失行为 | 生效时机 |
| --- | --- | --- | --- |
| `futures_instruments_provider` | 期货合约维表数据源路由 | `""`（未配置；非法/已卸载源回退 `""`） | 保存后立即生效 |
| `futures_daily_provider` | 期货日 K 数据源路由 | `""`（同上） | 保存后立即生效 |
| `futures_minute_provider` | 期货分钟 K 数据源路由 | `""`（同上） | 保存后立即生效 |
| `futures_realtime_provider` | 期货实时行情数据源路由 | `""`（同上） | 保存后立即生效 |

---

### 2.3 分模块详细设计

#### 2.3.1 `symbols.py`：代码解析与外部双向映射

- **位置**：`backend/app/futures/symbols.py`（新增）
- **核心常量**：
  - `FUTURES_EXCHANGES = frozenset({"SHFE", "DCE", "CZCE", "INE", "GFEX", "CFFEX"})`
  - `MAIN_SUFFIX = "888"`、`INDEX_SUFFIX = "999"`
  - `CZCE_EXCHANGE = "CZCE"`
- **核心能力**：
  - `ParsedFuturesSymbol`（`frozen=True` dataclass）：`symbol`、`product_id`、`contract_code`（`YYMM` / `888` / `999`）、`exchange`、`contract_type`（`"contract" | "main" | "index"`）。
  - `normalize_futures_symbol(raw: str, *, exchange: str | None = None, ref_year: int | None = None) -> str`：
    - 接受内部格式（`rb2610.shfe`、`MA609.CZCE`、`IF888.CFFEX`）、带外部前缀或纯合约代码（需提供 `exchange`）；
    - 统一大写，校验 `exchange in FUTURES_EXCHANGES`；
    - 郑商所 3 位数字合约（如 `MA609`）调用 `expand_czce_yymm(yymm3, ref_year)` 补齐为 4 位（`MA2609.CZCE`）；非郑商所出现 3 位非 `888/999` 合约代码直接抛 `ValueError`（防止误把非法代码当合法合约）。
  - `parse_futures_symbol(symbol: str, *, ref_year: int | None = None) -> ParsedFuturesSymbol`。
  - 外部数据源双向映射：
    - `from_tqsdk_symbol(tq_symbol: str, *, ref_year: int | None = None) -> str` / `to_tqsdk_symbol(symbol: str) -> str`：
      - `SHFE.rb2610` ↔ `RB2610.SHFE`（上期所/大商所/能源中心/广期所产品代码在 TqSdk 为小写，郑商所/中金所为大写；郑商所 4 位→TqSdk 3 位如 `MA2609.CZCE` → `CZCE.MA609`）；
      - `KQ.m@SHFE.rb` ↔ `RB888.SHFE`、`KQ.i@SHFE.rb` ↔ `RB999.SHFE`。
    - `from_akshare_symbol(ak_symbol: str, *, exchange: str, ref_year: int | None = None) -> str` / `to_akshare_symbol(symbol: str) -> str`：
      - `RB0` / `V0`（主力连续，末位 `0`）↔ `RB888.SHFE` / `V888.DCE`；
      - 具体合约 `rb2610` + `exchange="SHFE"` ↔ `RB2610.SHFE`（`to_akshare_symbol` 输出大写去后缀如 `RB2610` / `MA2609`，符合新浪/AkShare `futures_zh_daily_sina` 4 位合约格式；郑商所 3 位输入由 `from_akshare_symbol` 自动补齐为 4 位）；
      - 品种加权指数（`contract_type == "index"`，如 `RB999.SHFE`）在 `to_akshare_symbol` 中 fail-closed 抛 `ValueError`（AkShare 无通用指数代码）。

#### 2.3.2 `sessions.py`：夜盘时段与 `trading_date` 归属

- **位置**：`backend/app/futures/sessions.py`（新增）
- **6 类标准时段模板**（`SessionProfile` 枚举 + 不可变时段元组 `SESSION_TEMPLATES`）：
  - `DAY_COMMODITY`：日盘 `09:00-10:15`, `10:30-11:30`, `13:30-15:00`（无夜盘）
  - `NIGHT_2300`：夜盘 `21:00-23:00` + 日盘（同上）
  - `NIGHT_0100`：夜盘 `21:00-01:00`（跨零点拆为 `21:00-24:00` 与 `00:00-01:00`）+ 日盘
  - `NIGHT_0230`：夜盘 `21:00-02:30`（跨零点拆为 `21:00-24:00` 与 `00:00-02:30`）+ 日盘
  - `CFFEX_EQUITY`：股指期货 `09:30-11:30`, `13:00-15:00`（无夜盘）
  - `CFFEX_BOND`：国债期货 `09:30-11:30`, `13:00-15:15`（无夜盘）
- **北京墙钟时间校验**：
  - `ensure_beijing_naive(dt: datetime) -> datetime`：若 `dt.tzinfo is not None`，显式转换至 `ZoneInfo("Asia/Shanghai")` 后剥离 `tzinfo`；禁止隐式把 UTC 当墙钟。
- **`resolve_trading_date(dt: datetime, *, trading_days: Sequence[date] | set[date] | None = None, is_trading_day_fn: Callable[[date], bool] | None = None) -> date`**：
  - `>= 18:00`（夜盘前半段）：归属 `next_trading_day(d)`（严格大于 `d` 的下一个交易日；如周五 21:05 → 下周一；若 `d` 后有长假，按日历跳过节假日）。
  - `< 06:00`（凌晨夜盘 00:00–02:30）：若当日 `d` 为交易日则归属 `d`；否则归属 `next_trading_day(d)`（如周六 01:30 → 下周一）。
  - `06:00 <= t < 18:00`（日盘时段）：若当日 `d` 为交易日则归属 `d`；否则抛 `ValueError`（非交易日日盘时间不静默归属到错误日期）。
- **`has_night_session_on(calendar_date: date, profile: str, *, is_trading_day_fn: ...) -> bool`**：
  - 若 `profile` 无夜盘（`DAY_COMMODITY`/`CFFEX_*`）→ `False`；
  - 若 `calendar_date` 本身不是交易日 → `False`；
  - **节前最后交易日无夜盘规则**：按星期确定正常跨日间隔 `expected_gap = 3 if calendar_date.weekday() == 4 else 1`；若 `(next_trading_day(calendar_date) - calendar_date).days > expected_gap`（同时精确覆盖周中单日法定休市如周三元旦/端午，以及长假前最后一个交易日），则当日无夜盘，返回 `False`。

#### 2.3.3 `specs.py`：合约规格维表与四级覆盖合并

- **位置**：`backend/app/futures/specs.py`（新增）
- **零品种硬编码约束**：
  - `EXCHANGE_DEFAULTS: dict[str, dict[str, Any]]` 仅按 6 大交易所提供通用安全兜底（如 `session_profile` 默认 `DAY_COMMODITY`、`CFFEX` 默认 `CFFEX_EQUITY`、`fee_type` 默认 `"per_lot"`），**严禁写入任何具体品种（如 RB/AU/IF）的乘数、tick、保证金率或费率**。
  - `multiplier`、`price_tick`、`margin_ratio`、`limit_ratio` 在无同步维表且无用户覆盖时保持 `None`（由消费方 fail-closed 处理，绝不伪造为 0 或 100）。
- **四级覆盖合并**：`resolve_instrument_spec(symbol: str, *, synced: FuturesInstrument | None, product_overrides: dict | None, contract_overrides: dict | None) -> FuturesInstrument`
  - 优先级（高 → 低）：合约级覆盖（`RB2610.SHFE`）> 品种级覆盖（`RB.SHFE`）> 动态同步维表（`futures_instruments.parquet`）> 交易所通用默认。
  - 仅覆盖非 `None` 字段，保证缺失值不误覆盖有效值。

#### 2.3.4 `rollover.py`：换月日检测与复权计算

- **位置**：`backend/app/futures/rollover.py`（新增）
- **换月日检测**：`detect_rollover_events(daily_df: pl.DataFrame, *, main_symbol: str, metric: Literal["volume", "open_interest"] = "open_interest", confirm_days: int = 1, source: str = "derived") -> pl.DataFrame`
  - 输入为日 K（须含 `symbol, date, close, volume, open_interest`）；入口通过 `parse_futures_symbol` 过滤，**仅保留与 `main_symbol` 同品种且 `contract_type == "contract"` 的具体交割合约**（自动剔除 `888`/`999` 连续合约与其他品种行）；
  - 按日期升序筛选最大 `metric` 合约（平手时优先成交量更大、其次合约代码更靠后），要求新主力连续领先 `confirm_days` 天且合约到期月不倒退；`confirm_days > 1` 时切换日 `trade_date` 落在确认完成当日（绝不回溯到首次领先日，防止未来函数）；
  - 在切换日 `t` 计算：`roll_gap = to_close[t-1] - from_close[t-1]`（无前日重叠时取当日 `to_close[t] - from_close[t]`），`roll_ratio = to_close / from_close`（`from_close <= 0` 或 `to_close <= 0` 时 fail-closed 抛 `ValueError`）；
  - 输出符合 `FUTURES_ROLLOVER_SCHEMA` 的 `pl.DataFrame`。
- **向后复权计算**：`apply_rollover_adjustment(main_df: pl.DataFrame, rollover_df: pl.DataFrame, *, method: Literal["back_diff", "back_ratio"] = "back_diff") -> pl.DataFrame`
  - 保留 `raw_close / raw_high / raw_low` 原始价格列；
  - 将换月事件按 `trade_date` 降序遍历（最新到最早），对每次换月日 `t_k` 之前（`date < t_k`）的所有历史 OHLC 累积应用 `roll_gap`（`back_diff`：`price + sum(gaps for t > date)`，注：深历史连续贴水品种允许出现负价属价差法正常数学特性）或累乘 `roll_ratio`（`back_ratio`：`price * prod(ratios for t > date)`）；
  - 保证最新一段主力合约价格与原始价完全一致（无未来函数污染最新价，且满足信号生成平滑要求）。

#### 2.3.5 `repository.py` 存储分区与 DuckDB 视图

- **位置**：`backend/app/parquet.py`、`backend/app/repository.py`（最小修改）
- **`parquet.py`**：新增 5 套 `FUTURES_*_SCHEMA` 及 `scan_futures_daily_parquet`、`scan_futures_enriched_parquet`、`scan_futures_minute_parquet`、`scan_futures_instruments_parquet`、`scan_futures_rollover_parquet`（均带 `cast_options=pl.ScanCastOptions(integer_cast="allow-float")`）。
- **`repository.py` 改动清单**：
  1. `daily_dirname` / `enriched_dirname` 新增 `"futures": "kline_futures_daily"` / `"futures": "kline_futures_daily_enriched"`。
  2. `DataStore.__init__` 预建目录新增 `"kline_futures_daily"`、`"kline_futures_daily_enriched"`、`"kline_futures_minute"`。
  3. `DataStore._register_views` 新增挂载：
     - 目录视图（走 `parquet_glob`）：`kline_futures_daily`、`kline_futures_daily_enriched`、`kline_futures_minute`；
     - 单文件视图（直接传 `path.as_posix()`，**不走 `parquet_glob`**，文件不存在时跳过）：`futures_instruments`（`self.data_dir / "futures_instruments.parquet"`）、`futures_rollover`（`self.data_dir / "futures_rollover.parquet"`）。
     - **保持 `_register_unified_views` 不变**（见决策 D1）。
  4. `_atomic_write_parquet` 增强异常路径 `unlink(missing_ok=True)` 清理 `.tmp`；`_optimistic_upsert_partition` 新增可选参数 `key_cols: Sequence[str] = ("symbol", "date")`（默认保持不变，存量调用方零影响）。
  5. `KlineRepository` 新增缓存属性与读写方法：
     - `_futures_instruments_cache: pl.DataFrame | None`、`_futures_rollover_cache: pl.DataFrame | None`（纳入 `clear_cache()` 清理范围）；
     - `save_futures_instruments(df)` / `get_futures_instruments()`（原子写 `data/futures_instruments.parquet` + `refresh_view`）；
     - `save_futures_rollover(df)` / `get_futures_rollover(main_symbol=None)`（原子写 `data/futures_rollover.parquet` + `refresh_view`）；
     - `save_futures_daily(df)` / `get_futures_daily(symbols=None, start_date=None, end_date=None)`；
     - `save_futures_enriched(df)` / `get_futures_enriched(symbols=None, start_date=None, end_date=None)`（F1 走 `publication=None` 原子分区写）；
     - `_minute_dir_for("futures")` 返回 `self.store.data_dir / "kline_futures_minute"`；`_maybe_adjust_minute` 对 `asset_type == "futures"` 早退返回；新增 `save_futures_minute(df)`（按 `trading_date` 分区为 `date=YYYY-MM-DD/part.parquet`，乐观锁去重键 `("symbol", "datetime")`）与 `get_futures_minute(symbols, trading_date)` / `get_futures_minute_range(symbols, start_date, end_date)`（直接按 `trading_date` 过滤单分区，确保跨日夜盘 bar 完整不丢）。
  6. `rebuild_views()` 同步包含上述 5 张期货视图。

#### 2.3.6 能力路由与最小前端防护

- **`backend/app/data_providers/capabilities.py`**：
  - 原有 7 项补充 `"market": "equity"`；
  - 新增 4 项（`"market": "futures"`、`"default": ""`、`"tf_tier": None`）：
    - `futures_instruments`（`futures_instruments_provider`，label: `"期货合约维表"`，desc: `"合约乘数、保证金与交易时段"`）
    - `futures_daily`（`futures_daily_provider`，label: `"期货日K"`，desc: `"期货历史日线、结算价与持仓量"`）
    - `futures_minute`（`futures_minute_provider`，label: `"期货分钟K"`，desc: `"期货夜盘与日盘分钟线"`）
    - `futures_realtime`（`futures_realtime_provider`，label: `"期货实时行情"`，desc: `"盘中与夜盘实时快照"`）
  - `build_capability_matrix` 与 `resolve_capability_sources`：
    - `tf_available = False if cap["tf_tier"] is None else (tier_rank >= _TIER_RANK[cap["tf_tier"]])`；
    - `_display_of(sources, name)` 当 `name == ""` 时返回 `"未配置"`；
    - 输出项新增 `"market": cap.get("market", "equity")`。
  - `_current_routing()` 补充 4 个期货 getter。
  - `capability_gate()`：当 `source == ""` 且 `not usable` 时返回 `f"{row['label']} ← 未配置"`。
- **`backend/app/services/preferences.py`**：
  - 新增 `_validated_optional_provider(raw: str, pref_key: str) -> str`：空串 `""` 直接合法返回 `""`；非空时校验在 `custom_sources.names()`（不含 `"tickflow"`，因为 TickFlow 不提供中国期货），不在白名单则打 warning 回退 `""`。
  - 新增 4 个 getter：`get_futures_instruments_provider()`、`get_futures_daily_provider()`、`get_futures_minute_provider()`、`get_futures_realtime_provider()`。
- **`backend/app/api/settings.py`**：
  - `DataProvidersIn`、`get_preferences()`、`get_capability_matrix()`、`update_data_providers()` 及数据源删除/卸载清理逻辑补全 4 个期货字段。
- **前端最小零回归防护**（仅防编译失败、运行时崩溃与 A 股界面回归，不涉及 F2 UI）：
  - `frontend/src/lib/api.ts`：`CapabilityRoute.tf_tier` 改为 `string | null`，新增 `market?: 'equity' | 'futures'`；`ProviderField` 与 `Preferences` 补充 4 个期货字段。
  - `frontend/src/lib/provider-routing.ts`：`DEFAULT_ROUTING` 补齐 4 个期货字段为 `''`；`buildProviderRouting` 优先读取 `cap.default` 且仅重置同市场或已声明能力，不破坏已有期货路由。
  - `frontend/src/pages/settings/DataSources.tsx`：`TickFlowDetail` 与 `CapabilityChips` 过滤 `cap.tf_tier != null`（并做空值守卫防 `tierBaseName(null)` 崩溃）；`CapabilityRoutingSection` 在 F1 过滤 `cap.market !== 'futures'`（避免纯 A 股设置页出现 4 张空卡，留待 F2 做期货分组 UI）；`displayOfName` 对 `''` 返回 `'未配置'`。
  - `frontend/src/custom/source-packages/extension.tsx`：卸载弹窗中 `cap.default === ''` 回退展示 `'未配置'`。
  - `frontend/src/components/Layout.tsx`：`DataSourceHealthBadge` 统计健康分母时过滤 `cap.market !== 'futures'`，确保纯 A 股用户在未接入期货源时侧边栏状态与改动前 100% 一致。

---

### 2.4 供评审的代码设计（for review check）

> 以下片段为设计示意，用于评审接口契约、关键边界与状态不变量，尚未写入生产源码或执行测试。

#### 2.4.1 `backend/app/futures/symbols.py`（核心解析与郑商所补齐）

```python
# 设计示意：backend/app/futures/symbols.py
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

FUTURES_EXCHANGES = frozenset({"SHFE", "DCE", "CZCE", "INE", "GFEX", "CFFEX"})
_UPPER_TQ_EXCHANGES = frozenset({"CZCE", "CFFEX"})
_BEIJING_TZ = ZoneInfo("Asia/Shanghai")

_INTERNAL_RE = re.compile(r"^([A-Z]{1,3})(\d{3,4})\.(SHFE|DCE|CZCE|INE|GFEX|CFFEX)$")
_CONTRACT_RE = re.compile(r"^([A-Z]{1,3})(\d{3,4})$")


@dataclass(frozen=True)
class ParsedFuturesSymbol:
    symbol: str                                         # e.g. "RB2610.SHFE"
    product_id: str                                     # e.g. "RB"
    contract_code: str                                  # "2610" | "888" | "999"
    exchange: str                                       # e.g. "SHFE"
    contract_type: Literal["contract", "main", "index"]


def expand_czce_yymm(yymm3: str, ref_year: int | None = None) -> str:
    """将郑商所 3 位年月（如 '609'）基于 ref_year 展开为 4 位 YYMM（如 '2609'）。

    不变量：候选年份落在 [ref_year - 3, ref_year + 6] 的唯一十年窗口内，
    兼顾历史回溯（最多前推 3 年）与远月合约（最多后推 6 年）。
    """
    if len(yymm3) != 3 or not yymm3.isdigit():
        raise ValueError(f"非法郑商所3位年月: {yymm3!r}")
    month = int(yymm3[1:])
    if not (1 <= month <= 12):
        raise ValueError(f"非法合约月份: {yymm3!r}")
    base_year = ref_year if ref_year is not None else datetime.now(_BEIJING_TZ).year
    decade = (base_year // 10) * 10
    y_digit = int(yymm3[0])
    # 在相邻三个十年候选中选唯一落入 [base_year - 3, base_year + 6] 的年份
    for d in (decade - 10, decade, decade + 10):
        candidate = d + y_digit
        if base_year - 3 <= candidate <= base_year + 6:
            return f"{candidate % 100:02d}{month:02d}"
    raise ValueError(f"无法在参考年 {base_year} 窗口内展开郑商所年月: {yymm3!r}")


def normalize_futures_symbol(
    raw: str,
    *,
    exchange: str | None = None,
    ref_year: int | None = None,
) -> str:
    text = (raw or "").strip().upper()
    if not text:
        raise ValueError("期货合约代码不能为空")
    if "." in text:
        m = _INTERNAL_RE.match(text)
        if not m:
            raise ValueError(f"非法期货合约代码: {raw!r}")
        product, code, ex = m.groups()
    else:
        if not exchange:
            raise ValueError(f"缺少交易所后缀且未传入 exchange: {raw!r}")
        ex = exchange.strip().upper()
        if ex not in FUTURES_EXCHANGES:
            raise ValueError(f"不支持的期货交易所: {exchange!r}")
        m = _CONTRACT_RE.match(text)
        if not m:
            raise ValueError(f"非法期货合约代码: {raw!r}")
        product, code = m.groups()

    if code in ("888", "999"):
        return f"{product}{code}.{ex}"
    if len(code) == 3:
        if ex != "CZCE":
            raise ValueError(f"非郑商所合约不允许3位年月: {raw!r}")
        code = expand_czce_yymm(code, ref_year=ref_year)
    else:
        month = int(code[2:])
        if not (1 <= month <= 12):
            raise ValueError(f"非法合约月份: {raw!r}")
    return f"{product}{code}.{ex}"
```

**Review 关注点**：
- `expand_czce_yymm` 窗口 `[-3, +6]` 覆盖 10 个连续年份（长度恰好为 10），对任意 `0..9` 末位数字**数学上唯一命中**，不存在歧义或无解。
- 省略了 `from_tqsdk_symbol` / `to_tqsdk_symbol` / `from_akshare_symbol` / `to_akshare_symbol` 的正则分支样板，但规则已在 2.3.1 明确定义。

#### 2.4.2 `backend/app/futures/sessions.py`（夜盘 `trading_date` 归属核心逻辑）

```python
# 设计示意：backend/app/futures/sessions.py
from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

_BEIJING_TZ = ZoneInfo("Asia/Shanghai")
NIGHT_START_CUTOFF = time(18, 0)
EARLY_MORNING_CUTOFF = time(6, 0)


def ensure_beijing_naive(dt: datetime) -> datetime:
    """强制输出北京墙钟 naive datetime；若带 tzinfo 则先转换至 Asia/Shanghai 再剥离。"""
    if dt.tzinfo is not None:
        return dt.astimezone(_BEIJING_TZ).replace(tzinfo=None)
    return dt


def next_trading_day(
    d: date,
    *,
    is_trading_day_fn: Callable[[date], bool],
    max_lookahead_days: int = 30,
) -> date:
    cur = d + timedelta(days=1)
    for _ in range(max_lookahead_days):
        if is_trading_day_fn(cur):
            return cur
        cur += timedelta(days=1)
    raise ValueError(f"在 {d} 后 {max_lookahead_days} 天内未找到下一交易日")


def resolve_trading_date(
    dt: datetime,
    *,
    trading_days: Sequence[date] | set[date] | None = None,
    is_trading_day_fn: Callable[[date], bool] | None = None,
) -> date:
    """将北京墙钟时间戳归属到期货交易日 trading_date。

    规则：
    - t >= 18:00：归属 next_trading_day(d)（周五夜盘 → 下周一）
    - t < 06:00：当日为交易日则归属 d，否则归属 next_trading_day(d)（周六凌晨 → 下周一）
    - 06:00 <= t < 18:00：当日为交易日则归属 d，否则抛 ValueError（fail-closed）
    """
    bj = ensure_beijing_naive(dt)
    checker = _build_trading_day_checker(trading_days, is_trading_day_fn)
    d, t = bj.date(), bj.time()
    if t >= NIGHT_START_CUTOFF:
        return next_trading_day(d, is_trading_day_fn=checker)
    if t < EARLY_MORNING_CUTOFF:
        return d if checker(d) else next_trading_day(d, is_trading_day_fn=checker)
    if not checker(d):
        raise ValueError(f"非交易日日盘时间无法归属交易日: {bj.isoformat()}")
    return d
```

**Review 关注点**：
- `trading_days` 传入时应检查边界：若 `d` 超出传入 `trading_days` 的 `[min, max]` 范围，需 fail-closed 报错而非误判为非交易日死循环/跳空。实现时在 `_build_trading_day_checker` 中做显式范围校验。

#### 2.4.3 `backend/app/data_providers/capabilities.py` 与 `preferences.py`（核心分流 diff 示意）

```python
# 设计示意：backend/app/data_providers/capabilities.py 关键分支
# 现有: tf_available = tier_rank >= _TIER_RANK[cap["tf_tier"]]
# 变更为:
tf_tier = cap["tf_tier"]
tf_available = False if tf_tier is None else (tier_rank >= _TIER_RANK[tf_tier])

# 设计示意：backend/app/services/preferences.py 新增可选源校验
def _validated_optional_provider(raw: str, pref_key: str) -> str:
    """期货等非 TickFlow 能力源校验：空串 '' 合法；非空须为已注册插件/自定义源，否则回退 ''。"""
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return ""
    try:
        from app.data_providers import custom as custom_sources
        allowed = custom_sources.names()
    except Exception:  # noqa: BLE001
        allowed = set()
    if cleaned in allowed:
        return cleaned
    logger.warning("偏好 %s 指向不可用或不支持的源 %r，回退为空配置", pref_key, cleaned)
    return ""
```

---

## 3. 风险评估

| 风险与触发条件 | 影响 | 缓解措施 | 验证方式 |
| --- | --- | --- | --- |
| **R1：前端消费 `tf_tier=null` 运行时崩溃** — 打开「设置 → 数据源 → TickFlow 详情」时 `tierBaseName(null)` 抛 `TypeError` | 设置页白屏，破坏现有 A 股用户体验 | 在 `DataSources.tsx` 过滤 `cap.tf_tier != null` 并更新 `api.ts` 类型 | `pnpm build` + 检查 `DataSources.tsx` 所有 `tf_tier` 消费点 |
| **R2：侧边栏健康徽章误报** — 普通 A 股用户未配置期货源，4 个 `usable=False` 期货能力拉低 `usableCount/total` | 侧边栏常驻琥珀色警示（如 `7/11`） | `Layout.tsx` `DataSourceHealthBadge` 排除未接入的 `market === 'futures'` 能力 | 核对 `Layout.tsx` 过滤逻辑 + `pnpm build` |
| **R3：存量能力矩阵测试断言数量固定为 7** — `test_capability_matrix.py` 断言 `len(capabilities) == 7` 及所有 `default == "tickflow"` | 改动后原测试直接失败 | 同步更新 `test_capability_matrix.py`，按 `market == "equity"` 与 `market == "futures"` 分别严格断言，确保 A 股 7 项行为零变化 | `uv run pytest tests/test_capability_matrix.py -q` |
| **R4：DuckDB 单文件视图在文件不存在时报错** — 首次启动 `data/futures_instruments.parquet` 尚未生成 | 若未捕获异常可能阻塞 `DataStore` 初始化 | 复用 `_register_views` 既有的 `try/except` 降级机制（空表跳过，首次 `save_futures_*` 时 `refresh_view` 注册） | 单测验证空 `data_dir` 启动 + 写入后立即可查 |
| **R5：Windows 并发读句柄占用导致原子写失败** | `Path.replace` 抛 `PermissionError` | 单文件与分区写统一复用 `repository.py` 现有 `_atomic_write_parquet`（内含 `replace_with_retry`） | `test_atomic_parquet_writes.py` + 期货重复写入测试 |

---

## 4. 兼容性考量

| 端与版本/协议组合 | 是否兼容及依据 | breaking change / 旧端行为 | 是否需配套发版与上线顺序 |
| --- | --- | --- | --- |
| 存量 `preferences.json`（不含期货键） | 100% 兼容：4 个新 getter 缺键返回 `""` | 无 | 无需迁移 |
| 存量 `data/` 目录（无 `kline_futures_*` / `futures_*.parquet`） | 100% 兼容：`DataStore.__init__` 自动 `mkdir`，空目录视图跳过 | 无 | 无需迁移 |
| 存量 A 股/ETF/指数读写、DuckDB `*_all` 视图 | 100% 兼容：物理目录与 `*_all` 视图完全不动 | 无 | 无需迁移 |
| `GET /api/settings/capability-matrix` 与前端 | 需同步更新前端最小防崩溃逻辑（`tf_tier: null` 与 `market` 字段） | 若只升后端不升前端，旧前端 `TickFlowDetail` 会因 `tf_tier=null` 报错 | 前后端同分支一并交付 |

---

## 5. 任务分解

| 任务 | 关联模块/决策 | 变更文件（新增/修改/删除） | 前置依赖 | 交付物与验收条件 |
| --- | --- | --- | --- | --- |
| **T1：期货代码与夜盘时段模块** | `symbols.py`, `sessions.py`, D3, D4 | 新增 `backend/app/futures/__init__.py`, `backend/app/futures/symbols.py`, `backend/app/futures/sessions.py`；新增 `backend/tests/test_futures_symbols.py`, `backend/tests/test_futures_sessions.py` | 无 | 通过 `AC-1`、`AC-2` 全部边界单测（6 大交易所、郑商所 3→4 跨十年、888/999、TqSdk/AkShare 双向映射、周五/凌晨/节前夜盘归属） |
| **T2：合约规格与换月复权模块** | `specs.py`, `rollover.py` | 新增 `backend/app/futures/specs.py`, `backend/app/futures/rollover.py`；新增 `backend/tests/test_futures_specs.py`, `backend/tests/test_futures_rollover.py` | T1 | 通过 `AC-3`、`AC-4` 数值断言单测（零品种硬编码、四级覆盖合并、换月检测、价差/比率复权精确数值断言） |
| **T3：Parquet Schema 与仓储扩展** | `parquet.py`, `repository.py`, D1, D5 | 修改 `backend/app/parquet.py`, `backend/app/repository.py`；新增 `backend/tests/test_futures_repository.py` | T1, T2 | 通过 `AC-5` 单测（空目录启动、5 类表原子读写与幂等去重、分钟线 `trading_date` 分区、DuckDB 视图、A 股 `*_all` 不混入期货）+ 存量 `repository`/`parquet` 测试全绿 |
| **T4：能力路由扩展与前端零回归防护** | `capabilities.py`, `preferences.py`, `api/settings.py`, 前端最小防护, D2 | 修改 `backend/app/data_providers/capabilities.py`, `backend/app/services/preferences.py`, `backend/app/api/settings.py`, `backend/tests/test_capability_matrix.py`；修改 `frontend/src/lib/api.ts`, `frontend/src/lib/provider-routing.ts`, `frontend/src/pages/settings/DataSources.tsx`, `frontend/src/components/Layout.tsx`, `frontend/src/custom/source-packages/extension.tsx` | 无 | 通过 `AC-6` 单测 + 存量 `capabilities`/`preferences`/`settings` 测试全绿 + `pnpm build` 通过 |
| **T5：全量门禁验证** | Gate Checklist | 无新增文件 | T1–T4 | 实跑受影响与新增 `pytest`、`ruff check`、`pnpm build`、`git diff --check` 全绿 |
