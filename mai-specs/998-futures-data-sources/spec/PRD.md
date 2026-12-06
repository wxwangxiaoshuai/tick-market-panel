# PRD：期货三源协同（离线导入 / TqSdk 免费版 / AkShare）

> 状态：草稿 | 负责人：汪小帅 | Profile：standard | 模板：`mai-specs/_templates/PRD.tmpl.md` | 有效需求来源：[BRIEF.md](../BRIEF.md)、[CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md)

[返回需求简报](../BRIEF.md)

## 1. 背景与目标（Why）

- **背景/痛点**：`F1`（[999-futures-foundation](../../999-futures-foundation/BRIEF.md)）已交付中国期货核心域模型（代码归一、夜盘交易日归属、合约规格、换月复权）、Parquet/DuckDB 期货存储分区及 4 个独立能力族（`futures_instruments`、`futures_daily`、`futures_minute`、`futures_realtime`）。但系统目前尚无任何真实可用的期货数据源、历史数据导入入口与前端期货能力配置界面，期货存储分区处于空置状态，无法支撑后续行情看盘（`F3`）、多空策略（`F4`）与回测/模拟盘（`F6`/`F7`）。
- **目标**：在不破坏现有 A 股任何数据流、配置与界面的前提下，交付中国期货「三源协同」数据接入能力：
  1. **离线历史导入器**：提供 CSV/Parquet 深历史日K、多周期分钟K（`1m/5m/15m/30m/60m`）、主连换月表的预检（`inspect`）、两阶段原子幂等写入（`apply`）、基于日K自动推导换月表、CLI 与前端导入入口；
  2. **通用插件表单 Schema 与天勤免费版（TqSdk）插件**：扩展 `plugin.yaml` 表单 Schema 协议以动态渲染多字段凭据配置，交付 TqSdk 插件（主合约维表、实时快照、多周期近期分钟K/日K、独立线程隔离 `TqApi`、快期账号「先探后存」与免费版深度边界显式提示）；
  3. **AkShare 期货插件**：提供免账号的免费日K、主连日K、结算价、持仓量与合约维表补齐（缺失规格字段回退 F1 `specs.py` 交易所默认规则）；
  4. **统一同步、基础查询与设置页分组路由**：`kline_sync` 支持 `asset_type="futures"` 同步，提供期货合约维表与换月表查询 API，设置页能力路由分组展示「A股 / 权益能力」与「中国期货能力」，严格禁止静默跨源回退。
- **成功指标**：
  - 本地离线 CSV/Parquet 重复导入 100% 幂等（无重复行），异常行 100% 在预检或写前拦截且不污染已有分区；
  - TqSdk 与 AkShare 插件在断网、缺依赖、无效凭据、超免费版深度、空数据场景下均软失败或显式报错，不影响应用启动与 A 股链路；
  - 既有 A 股 `stock / etf / index` 测试与设置页路由行为 100% 零回归。

## 2. 用户与场景（Who / When）

| 用户故事 ID | 目标用户 | 触发场景 | 用户故事：作为…我希望…以便… | 关联需求 |
|---|---|---|---|---|
| US-01 | 期货量化研究者 | 手头已有多年本地 CSV/Parquet 期货历史日K/分钟K | 作为研究者，我希望在导入前预检列映射、合约代码归一和夜盘交易日归属，再幂等写入本地分区，以便构建可靠且不重复的深历史研究底座。 | FR-01, FR-02, FR-03 |
| US-02 | 期货量化研究者 | 缺少外部主连换月文件，仅有本地期货日K | 作为研究者，我希望系统能基于本地已导入的期货日K成交量与持仓量自动推导主连换月表，以便后续复权信号与换月回测使用。 | FR-04 |
| US-03 | 期货交易者 | 拥有快期（天勤免费版）账号，需要合约规格、实时快照与近期分钟K | 作为交易者，我希望在设置页输入快期账号密码并先验证再保存，且明确获知免费版历史深度限制，以便安全可靠地接入天勤数据。 | FR-05, FR-08 |
| US-04 | 期货量化研究者 | 无付费数据源账号，需要免费补充期货日K、主连日K与结算价 | 作为研究者，我希望零配置启用 AkShare 期货源并把「期货日K」路由到 AkShare，以便免费获取日线、结算价和持仓量。 | FR-06, FR-07, FR-08 |
| US-05 | 既有 A 股用户 | 不使用期货功能，仅维护 A 股数据源与能力路由 | 作为 A 股用户，我希望期货能力与 A 股能力分组隔离、互不抢占，且现有 A 股路由与同步行为不受任何影响。 | FR-08, CAP-UI-01 |

## 3. 总体业务流程

### BF-01：期货数据源配置与能力路由

**参与者与起止**：用户从「设置 → 数据源」进入，配置天勤快期凭据或检测 AkShare 依赖，随后在「中国期货能力」分组中为 4 个期货能力独立指定提供方，完成后即可供同步服务读取。

```mermaid
flowchart LR
    A["进入 设置→数据源"] --> B["查看 中国期货能力(4) 与 期货数据源卡"]
    B --> C{"配置数据源"}
    C -->|TqSdk 免费版| D["输入快期账号/密码 → 保存并检测"]
    D --> E{"先探后存校验"}
    E -->|鉴权通过| F["写入 secrets.json 脱敏回显 → 状态:已就绪"]
    E -->|鉴权失败/超时| G["拒绝落盘 → 显示失败原因与重试提示"]
    C -->|AkShare 期货| H["检测 akshare Python 依赖"]
    H -->|已安装| I["状态:已就绪(免账号)"]
    H -->|未安装| J["状态:不可用 + 安装提示"]
    F --> K["在能力路由点选提供方"]
    I --> K
    K --> L["持久化独立期货路由偏好(不改A股路由)"]
```

**流程说明**：TqSdk 凭据通过扩展后的通用 `plugin.yaml` 表单 Schema 在现有「数据源」区动态渲染，遵循「先探后存」（FR-05、BR-05），未通过探测不写盘；每个期货能力独立路由（FR-08、BR-06），未配置时默认空值（`""`）并显示「未配置」，绝不静默回退到其他数据源。

### BF-02：期货离线历史数据预检、导入与换月表推导

**参与者与起止**：用户通过 Web 设置页或 CLI 提交本地 CSV/Parquet 文件；系统执行只读预检（`inspect`），确认列映射、代码归一与夜盘 `trading_date` 校验无阻塞错误后，执行原子幂等写入（`apply`），可选基于日K推导主连换月表。

```mermaid
flowchart LR
    A["选择文件 + 数据类型(日K/分钟K/换月表)"] --> B["执行预检 inspect(只读)"]
    B --> C["输出列映射、代码归一与夜盘交易日抽样"]
    C --> D{"存在阻断校验错误?"}
    D -->|是| E["展示行号与错误原因，禁用确认导入"]
    D -->|否| F["选择冲突策略(覆盖重复 / 仅补缺)"]
    F --> G["执行 apply 原子幂等写入 Parquet"]
    G --> H["刷新仓储缓存与 DuckDB 期货视图"]
    H --> I{"需要推导主连换月表?"}
    I -->|是| J["基于本地期货日K成交量/持仓量推导 futures_rollover"]
    I -->|否| K["导入完成，输出写入统计"]
    J --> K
```

**流程说明**：预检阶段不修改任何磁盘分区（FR-01）；明确带时区偏移（如 `Z`、`+08:00`）或 Unix 时间戳的数据按 TqSdk/vn.py 通用规则自动转北京墙钟并在预检高亮提示，而非法合约代码、无法解析/落在非交易日白盘的时间戳、缺失必填列、周期不匹配或非法数值则阻断写入（BR-01、BR-02、BR-03）；写入阶段执行两阶段原子落盘（先全量校验通过，再逐分区临时文件 + 原子替换）并刷新缓存（FR-02、BR-07）。

## 4. 功能需求（What）

### 4.1 新增需求

| 需求编号 | 触发条件 | 输入 | 预期行为 | 输出/结果 | 关联需求编号 |
|---|---|---|---|---|---|
| FR-01 | 用户在 Web 端上传文件或通过 API/CLI 调用预检（`inspect`） | 上传文件（Web 上限 50MB，超大文件引导用 CLI）或受控本地路径（CSV / Parquet）、目标数据类型（`daily` / `minute` / `rollover`）、分钟周期 `period`（`minute` 时必填：`1m/5m/15m/30m/60m`，默认 `1m`）、可选格式预设与自定义列映射 | 读取表头与样本行，自动识别常见别名列（如 `instrument_id`/`ts_code`、`vol`、`oi`、`pre_settle`），区分必填列（缺则阻断）与可选列（`amount`/`open_interest`/`settlement_price`/`pre_settlement` 缺则补 `null` 并给告警）；调用 F1 `symbols.py` 执行代码归一（含郑商所 3→4 位补齐、`888/999`）；对分钟线按 TqSdk/vn.py 惯例自动将带时区偏移（`Z`/`+08:00`）或 Unix 纳秒/毫秒戳转为 naive 北京墙钟时间并在报告提示转换明细，调用 F1 `sessions.py` + 交易日历计算夜盘归属 `trading_date`，并校验 bar 间隔与所选 `period` 一致性；Web 上传场景暂存临时文件并签发带 TTL 的 `import_token` | 返回结构化预检报告（含 `import_token`、推荐列映射、抽样归一预览、汇总统计、告警/错误列表与 `can_apply` 标志）；不写入任何正式数据分区 | BR-01, BR-02, BR-03, NFR-03 |
| FR-02 | 预检通过（`can_apply = true`）后，用户执行确认导入（`apply`） | Web 传入 `import_token`（或 CLI/受控 API 传入本地路径）、数据类型、分钟 `period`、最终列映射、冲突策略（`overwrite` 覆盖重复行 / `fill_missing` 仅补缺） | **两阶段执行**：Pass 1 全量校验与标准化（代码归一、单位按手、分钟 `datetime` 统一为 naive 北京墙钟时间、按 `trading_date` 归属），任一坏行即整体中止；Pass 2 按主键（日K `(symbol, date)`、分钟K `(symbol, datetime)` 位于 `period={period}` 分区、换月表 `(main_symbol, trade_date)`）与已有数据合并去重（`futures_rollover` 必须先读旧表合并，避免覆盖其他品种记录）并统计新增/覆盖/跳过行数；按「写临时文件 → 原子替换」写入 `data/kline_futures_*` 或 `data/futures_rollover.parquet`，同步失效仓储缓存与 DuckDB 期货视图，完成后清理 `import_token` 临时文件 | 返回写入统计（总行数、新增、覆盖、跳过、更新的分区列表）；全量校验失败时不污染任何已有分区 | FR-01, BR-01, BR-02, BR-03, BR-07 |
| FR-03 | 用户通过 Web 界面或命令行批量导入离线期货数据 | Web：3 步向导（选择文件/类型/周期 → 预览与映射确认 → 导入结果）；CLI：命令行参数（文件/目录、类型、`--period`、映射预设、冲突策略、`--dry-run` 仅预检） | Web 与 CLI 共享同一后端 `offline_import` 核心逻辑与校验规则；Web 通过 `api/futures.py` 的 `inspect`（签发 `import_token`）/ `apply` 接口交互（受管理权限 `_MANAGE` 保护），提交期间禁用重复提交 | Web 展示进度与结果统计；CLI 输出结构化摘要并以标准退出码（0 成功，非 0 校验失败/执行异常）返回 | FR-01, FR-02, UI-02, NFR-03 |
| FR-04 | 用户导入外部换月表，或点击「从日K推导主连换月表」/ 调用对应 API/CLI | 外部 CSV/Parquet 换月表，或本地 `kline_futures_daily` 中的具体交割合约日K（可选指定品种范围、冲突策略与切换确认天数，默认 `N=2`） | 外部导入走 FR-01/FR-02；自动推导复用 F1 `rollover.py` `detect_rollover_events()`：默认以持仓量（`open_interest`）为主导、成交量平局破冰、连续 `confirm_days=2` 个交易日超越旧主力且禁止回切（若品种历史全列缺持仓量则降级 `metric="volume"` 并输出告警），计算 `roll_gap` / `roll_ratio` 并标记 `source="derived"`；与已有 `futures_rollover.parquet` 按 `(main_symbol, trade_date)` 合并后原子写回 | 返回推导的主连品种数、换月记录数、告警与跳过品种说明；不抹除其他品种已有换月记录 | FR-02, BR-04, BR-07 |
| FR-05 | 系统加载插件或用户在设置页配置/清除天勤免费版（TqSdk）凭据、路由期货能力至 `tqsdk` | `TQSDK_USER` / `TQSDK_PASSWORD`（通过扩展后的 `plugin.yaml` 通用表单 Schema 声明并写入 `secrets.json` 优先，`.env` 兜底） | 1) 扩展通用数据源插件协议：支持在 `plugin.yaml` 声明多字段凭据表单 Schema（字段名、环境变量映射、敏感掩码、占位文案），后端统一提供受 `_MANAGE` 保护的「先探后存」保存与清除接口，前端「数据源」区按 Schema 动态渲染配置表单；2) 提供 `backend/app/plugins/tqsdk/`（声明 `futures_instruments`、`futures_daily`、`futures_minute`、`futures_realtime`），独立专用线程隔离 `TqApi` 生命周期，支持多周期分钟K（`1m/5m/15m/30m/60m`）与日K拉取；在插件边界完成 `SHFE.rb2610`/`KQ.m@SHFE.rb` ↔ `RB2610.SHFE`/`RB888.SHFE` 双向映射与标准字段转换；触及免费版历史深度限制或未装 `tqsdk` 依赖时返回显式状态/错误提示 | 可用时进入对应期货能力的 `candidates`，不可用时进入 `pending` 并附明原因；支持脱敏回显当前账号与一键清除本地凭据 | BR-01, BR-05, BR-06, UI-01 |
| FR-06 | 系统加载插件或路由期货日K/合约维表至 `akshare_futures` | 无需账号；依赖后端 Python `akshare` 包 | 提供 `backend/app/plugins/akshare_futures/`（含 `plugin.yaml`，声明 `futures_daily`、`futures_instruments`）；提供免费交割合约日K、主连日K、结算价（`settlement_price`、`pre_settlement`）、持仓量（`open_interest`）及交易所合约基础维表补齐（上游缺失保证金率/手续费/夜盘模板等规格字段时，回退 F1 `specs.py` 交易所默认规则补齐而非报错）；在插件边界完成 `RB0`/`rb2610` → 内部代码归一与比率小数制转换；缺少 `akshare` 依赖或上游接口异常时软失败/显式报错 | 依赖就绪时进入 `futures_daily` / `futures_instruments` 的 `candidates`；不声明 `futures_minute` / `futures_realtime` | BR-01, BR-06, UI-01 |
| FR-07 | 系统或用户通过同步服务/API 触发期货维表、期货日K或期货多周期分钟K同步 | `asset_type="futures"`、同步类型（`instruments` / `daily` / `minute`）、可选 `symbols`（缺省时日K/分钟K按本地已同步的 `futures_instruments` 合约范围同步，若维表为空则显式返回引导错误）、日期范围与分钟周期 `period`（默认 `1m`，支持 `1m/5m/15m/30m/60m`） | 在 `kline_sync.py` 接入 `asset_type="futures"` 同步分支并在 `api/futures.py` 暴露受 `_MANAGE` 保护的手动同步入口：按 `capabilities.py` 路由查询对应生效 Provider（`futures_instruments` / `futures_daily` / `futures_minute`），执行标准化校验后通过扩展后的 F1 `repository.py`（支持多周期分钟分区）原子写入并刷新缓存；若对应能力未配置或不可用，记录带生效源名称的日志并返回明确不可用错误，绝不回退到 A 股源或其他期货源 | 返回同步统计（成功/失败标的数、写入行数）或明确不可用错误；A 股同步分支行为完全不变 | FR-05, FR-06, BR-06, BR-07 |
| FR-08 | 用户在「设置 → 数据源」查看并切换期货能力路由 | 点击某期货能力卡下的候选提供方标签，或点击「清空期货路由」 | 在设置页能力路由区展示「中国期货能力（4）」独立分组，渲染后端矩阵返回的 4 个 `market="futures"` 能力卡（合约维表、期货日K、期货分钟K、期货实时行情），补齐前端期货能力图标与短标签映射；区分「未配置」与「已配置但源不可用」两类不可用文案；对 `futures_realtime` 提示实时轮询将于后续看盘阶段启用；支持乐观切换与失败回滚；「清空期货路由」仅重置 4 个期货偏好字段为 `""`，不触碰 A 股路由 | 期货能力路由独立持久化生效，A 股 7 项能力路由与「恢复默认」互不干扰 | CAP-UI-01, BR-06, UI-01 |
| FR-09 | 用户或下游模块通过 API 查询本地期货合约维表与主连换月表 | `GET /api/futures/instruments`（可选按 `exchange` / `product_id` / `contract_type` 过滤）、`GET /api/futures/rollover`（可选按 `main_symbol` 过滤） | 通过 `KlineRepository` 只读查询 `futures_instruments` 与 `futures_rollover`（经 F1 `specs.py` 合并默认规则与用户覆盖），返回标准化 JSON 列表与汇总元信息；本地尚无数据时返回空列表与明确状态提示，不报错 | 支撑 F2 导入/同步结果核验以及后续 F3–F7 消费 | FR-04, FR-07, BR-07 |

### 4.2 变更需求

| 需求编号 | 触发条件 | 输入 | 预期行为 | 输出/结果 | 关联需求编号 |
|---|---|---|---|---|---|
| CAP-UI-01 | 用户打开「设置 → 数据源」查看能力路由矩阵 | `/api/settings/capability-matrix` 返回的完整能力列表（含 `market: "equity" | "futures"`） | 原行为（F1 临时防护）：前端过滤 `c.market !== 'futures'`，仅展示 7 项权益能力。→ 本次行为：按 `market` 拆分为「A股 / 权益能力（7）」与「中国期货能力（4）」两个独立分组展示，各自保留独立重置动作；能力卡继续保持能力层中立（不显示 TickFlow 套餐词） | 用户可在同一设置页直观管理两类市场路由，且纯 A 股用户原有操作与默认重置范围不变 | FR-08, UI-01 |

## 5. UI 视觉与交互

### UI-01：设置 → 数据源（能力路由双分组与期货数据源配置）

**设计依据与原型**：
- 交互原型：[prototype/index.html](prototype/index.html)（支持切换「默认态 / 首次未配置 / 预检报错拦截 / TqSdk 探测失败 / 导入成功态 / 亮暗主题」）
- 宿主参考：`mai-specs/_ui/PROTOTYPE_BASELINE.md`、`frontend/src/index.css`、`frontend/src/pages/Settings.tsx`、`frontend/src/pages/settings/DataSources.tsx`

| 页面区域/控件 | 新增/变更 | 对照原型/设计的功能与交互说明 | 关联需求 |
|---|---|---|---|
| 能力路由 · A股 / 权益能力分组 | 变更 | 保持原有 7 项能力卡与「恢复默认」按钮，仅增加分组标题「A股 / 权益能力（7）」与期货分组区分 | CAP-UI-01 |
| 能力路由 · 中国期货能力分组 | 新增 | 渲染 4 项 `market="futures"` 能力卡（补齐图标与短标签）；区分「未配置」与「能力不可用」文案；支持点击可用候选标签即时切换（乐观更新 + 失败回滚），未就绪源置灰并在 tooltip 说明原因；`futures_realtime` 提示实时轮询将于后续阶段启用；提供「清空期货路由」按钮 | FR-08, CAP-UI-01 |
| 数据源 · 通用插件网格与 Schema 动态表单 | 变更 | 复用现有「数据源」卡片网格（避免 `tqsdk` / `akshare_futures` 在同页重复出现两套卡片），可在网格内按市场标识或分组呈现；选中插件后在详情区依据 `plugin.yaml` 声明的表单 Schema 动态渲染配置项（兼容原有单 Key 插件 `fuyao`/`tdxquant` 与多字段插件 `tqsdk`） | FR-05, FR-06 |
| 插件详情 · 天勤量化（TqSdk 免费版） | 新增 | 由 `plugin.yaml` 表单 Schema 驱动渲染快期账号与密码输入框、脱敏已保存账号与来源（`secrets.json`/`.env`）、「保存并检测」（先探后存，提交期间禁用防重复）与「清除凭据」按钮，并展示免费版 8000 根 K 线深度边界提示 | FR-05 |
| 插件详情 · AkShare 期货 | 新增 | 展示免账号说明、Python `akshare` 依赖状态、声明能力标签、能力边界说明与「检测可用性」按钮；缺失依赖时展示安装提示 | FR-06 |

**状态与反馈**：
- **首次未配置态**：4 个期货能力卡显示「未配置」，TqSdk 标签置灰提示「未配置快期账号」，TqSdk 表单隐藏「清除凭据」按钮；
- **已配置但源不可用态**：能力卡显示「能力不可用」并高亮警示色，引导检查对应数据源配置或切换候选源；
- **探测中（加载态）**：「保存并检测」按钮置灰并显示「验证中…」，禁止重复提交；
- **探测失败态**：红色错误条写明失败原因（如鉴权被拒、连接超时、未安装 `tqsdk`）并明确提示「凭据未保存」，原有效配置不被覆盖；
- **清除凭据**：若 `.env` 仍有同名环境变量生效，提示「已清除界面配置的凭据（.env 中的同名变量仍然生效）」。

### UI-02：设置 → 数据源（期货离线历史数据导入）

**设计依据与原型**：
- 交互原型：[prototype/index.html](prototype/index.html)（下方「期货离线历史数据导入」卡片）
- 宿主参考：`frontend/src/pages/settings/ImportCenter.tsx`（沿用 3 步 Stepper 交互范式）

| 页面区域/控件 | 新增/变更 | 对照原型/设计的功能与交互说明 | 关联需求 |
|---|---|---|---|
| 卡片头部与「从日K推导主连换月表」按钮 | 新增 | 独立快捷入口，基于本地 `kline_futures_daily` 推导并写入 `futures_rollover.parquet` | FR-04 |
| Step 1：选择文件与类型 | 新增 | 选择数据类型（日K / 分钟K / 主连换月表）、分钟周期（`minute` 时显示：`1m / 5m / 15m / 30m / 60m`）、格式预设（自动识别 / 天勤导出 / 标准内部格式），拖拽或点击选择 CSV/Parquet 文件（单文件 ≤50MB，超限提示使用 CLI）后自动触发 `inspect` | FR-01, FR-03 |
| Step 2：预览与映射确认 | 新增 | 展示文件摘要（文件名、总行数、合约列表、交易日分区范围）、可调整列映射、代码归一与夜盘 `trading_date` 抽样表、冲突策略单选（覆盖重复行 / 仅补缺）、「重新选择文件」与「确认导入」按钮 | FR-01, FR-02, FR-03 |
| Step 3：导入结果 | 新增 | 展示本次写入/覆盖/跳过统计、更新的分区路径与范围，以及「继续导入」按钮（点击重置状态回 Step 1） | FR-02, FR-03 |

**状态与反馈**：
- **预检中 / 导入中**：主按钮禁用并展示处理中状态，阻止切换数据类型或重复点击；
- **预检拦截（报错态）**：展示错误汇总与具体异常行标识，禁用「确认导入」按钮，引导修正源文件或列映射后重新预检；
- **导入失败（异常态）**：展示明确失败原因并说明已有分区未被破坏，允许返回 Step 2 重试或重新选文件。

## 6. 业务规则与约束（Rules）

| 规则 ID | 业务规则、状态流转、权限或数据约束 | 关联需求 |
|---|---|---|
| BR-01 | **数据边界代码归一与零品种硬编码**：外部代码（TqSdk `SHFE.rb2610`/`KQ.m@SHFE.rb`、AkShare `RB0`/`rb2610`、离线 CSV/Parquet）只能在插件或离线导入器边界转换，落盘与输出统一为大写+交易所后缀（具体合约 4 位年月如 `MA2609.CZCE`，主连 `RB888.SHFE`，指数 `RB999.SHFE`）；严禁在业务代码中硬编码品种参数。 | FR-01, FR-02, FR-05, FR-06 |
| BR-02 | **夜盘交易日归属、墙钟时间与多周期隔离**：期货分钟线 `datetime` 落盘与输出统一为 naive 北京墙钟时间，严禁存储或输出 UTC；入口遇到明确带时区偏移（`Z`/`+08:00`）或 Unix 时间戳时，按 TqSdk/vn.py 惯例自动转为 `Asia/Shanghai` 并在预检报告提示，无法解析或落在非交易日白盘的时间戳必须阻断。分区按周期与交易日隔离：`data/kline_futures_minute/period={1m\|5m\|15m\|30m\|60m}/date=YYYY-MM-DD/part.parquet`（默认 `1m` 向后兼容）；`trading_date` 通过 F1 `sessions.py` + 本地市场交易日历计算（`>=18:00` 归下一交易日，`<06:00` 归当日或下一交易日，节前无夜盘；历史年份超出本地日历范围时输出告警并降级按工作日推算）。 | FR-01, FR-02, FR-05, FR-07 |
| BR-03 | **金融单位、必填/可选列与坏行拦截红线**：`volume` 与 `open_interest` 统一按「手」计量；`change_pct` 在数据源入口统一为小数制（如 `0.025` 表示 `2.5%`），严禁启发式乘除 100。离线导入区分必填列（日K：`symbol, date, open, high, low, close, volume`；分钟K：`symbol, datetime, open, high, low, close, volume`；换月表：`main_symbol, trade_date, from_symbol, to_symbol`）与可选列（`amount, open_interest, settlement_price, pre_settlement` 缺失时补 `null` 并出告警）。坏行（未知交易所/合约代码、缺失必填列、负成交量、OHLC 明显倒挂、非法时间或周期与所选 `period` 明显不符）必须拦截报错，严禁静默丢弃或写入脏数据。 | FR-01, FR-02, FR-05, FR-06 |
| BR-04 | **主连换月推导规则与溯源**：自动推导主连换月表复用 F1 `rollover.py` `detect_rollover_events()`，默认以持仓量（`open_interest`）为主导、成交量平局破冰、连续 `confirm_days=2` 个交易日超越旧主力且禁止向旧合约回切（防未来函数，换月日取确认当日）；仅当目标品种历史全列缺失持仓量时降级按 `metric="volume"` 推导并输出告警；写入 `futures_rollover.parquet` 时 `source` 明确区分 `"import"` 与 `"derived"`，且必须与已有换月表按 `(main_symbol, trade_date)` 合并后再原子写回。 | FR-04 |
| BR-05 | **凭据安全、Schema 驱动与先探后存**：通用插件表单 Schema 声明的敏感凭据（如 TqSdk 快期账号/密码）仅在实探通过后写入本地 `secrets.json`（优先于 `.env`）；所有凭据写入/清除与离线导入写接口受宿主管理权限 `_MANAGE` 保护；API 响应与日志严禁回传明文密码，前端仅展示脱敏值；插件加载或探测失败不得阻塞应用启动。 | FR-05 |
| BR-06 | **独立路由与禁止静默跨源回退**：4 个期货能力 `tf_tier=None`、`default=""`，彼此独立路由且与 A 股路由隔离；选定源失败、缺权限或超免费版历史深度时必须明确报错或降级提示，严禁在 Provider 或 `kline_sync` 内部静默切到另一个数据源。 | FR-05, FR-06, FR-07, FR-08 |
| BR-07 | **两阶段原子写入与缓存一致性**：离线导入与在线同步写入必须采用两阶段原子策略（先全量校验通过，再逐分区「临时文件 + 原子替换」），落盘后同步刷新相关仓储内存缓存与 DuckDB 期货视图，确保写入后立即可查无脏读、失败不留半写入脏分区。 | FR-02, FR-04, FR-07 |
| BR-08 | **A 股零回归**：现有 `stock / etf / index` 数据目录、Parquet Schema、能力偏好、同步链路、插件与测试必须保持 100% 兼容。 | FR-07, FR-08, CAP-UI-01 |

| 非功能 ID | 性能、可靠性、安全或可访问性要求 | 适用条件与验证口径 |
|---|---|---|
| NFR-01 | **线程隔离与防阻塞**：`TqApi` 必须运行在专用后台线程并支持超时与优雅关闭，严禁阻塞 FastAPI 事件循环或阻止进程退出。 | 单测验证 `TqApi` 超时/断连/shutdown 释放，不挂死主线程 |
| NFR-02 | **无外网可测性**：TqSdk、AkShare 插件契约测试与离线导入测试不得依赖真实网络或真实快期账号，全部通过 Mock/固定样本覆盖。 | 离线环境下执行 `uv run pytest` 全绿 |
| NFR-03 | **文件、上传与路径安全**：Web 上传限单文件 ≤50MB 并通过带 TTL 的 `import_token` 暂存（用后/过期自动清理）；HTTP API 接收本地路径时须受 `_MANAGE` 保护、校验扩展名（`.csv`/`.parquet`）且报错不泄漏宿主机敏感目录信息；写入严格限制在目标 `data/kline_futures_*` / `data/futures_rollover.parquet` 范围内，拒绝路径穿越与动态 SQL 拼接。 | 路径安全、权限保护、超限上传与异常输入单测覆盖 |
| NFR-04 | **响应式与无障碍**：设置页期货能力分组、数据源卡与导入表单在常见桌面端与窄屏下无重叠或截断，关键控件具备明确 `aria-label` 与键盘焦点。 | 前端 `pnpm build` 通过 + 桌面/窄屏走查 |

## 7. 范围与边界（Scope）

- **包含**：
  - 离线历史数据导入核心模块 `backend/app/futures/offline_import.py`、专属 API `backend/app/api/futures.py`（`inspect` / `apply` / 推导换月表 / 手动同步 / 期货维表与换月查询）、CLI 入口及设置页前端导入入口（FR-01 ~ FR-04, FR-07, FR-09）；
  - 通用数据源插件 `plugin.yaml` 表单 Schema 扩展（支持多字段凭据动态渲染与先探后存）及天勤免费版插件 `backend/app/plugins/tqsdk/`（专用线程隔离、快期凭据先探后存、多周期分钟K/日K/实时快照/合约维表）（FR-05）；
  - AkShare 期货插件 `backend/app/plugins/akshare_futures/`（含 `plugin.yaml`、日K/主连日K/结算价/持仓量/维表补齐与 `specs.py` 兜底）（FR-06）；
  - 扩展 `backend/app/repository.py` 期货分钟分区支持原生多周期 `period`（`1m/5m/15m/30m/60m`，默认 `1m` 向后兼容）及 `backend/app/services/kline_sync.py` 接入 `asset_type="futures"` 同步分支（FR-07）；
  - 前端 `frontend/src/pages/settings/DataSources.tsx` 能力路由双分组、通用插件 Schema 动态配置表单与离线导入 UI（FR-08、CAP-UI-01）。
- **不包含（严格边界）**：
  - 盘中/夜盘持续轮询调度、`QuoteService` 期货状态机与 SSE 实时推送（归 `F3: futures-quotes-and-charts`）；
  - 期货 `enriched` 指标流水线计算、K 线/分时图表改造与行情列表页（归 `F3`）；
  - 期货多空策略引擎、盘中监控告警、保证金账务、回测与模拟盘（归 `F4`–`F7`）；
  - 付费版天勤专业版特性或任何实盘交易下单接口。
- **依赖**：
  - 前置已完成：`F1`（[999-futures-foundation](../../999-futures-foundation/BRIEF.md)）提供的 `backend/app/futures/{symbols,sessions,specs,rollover}.py`、期货 Parquet/DuckDB 分区与 4 个期货能力注册表项；
  - 可选运行依赖：用户环境按需安装 `tqsdk`（接入天勤时）或 `akshare`（接入 AkShare 时），未安装时对应插件软降级不可用。

## 8. 研发资源

| 资源 ID | 类型 | 实际链接/路径或本文位置 | 用途/关联需求 | 确认与核验状态 |
|---|---|---|---|---|
| RES-01 | 静态交互原型 | [prototype/index.html](prototype/index.html) | UI-01、UI-02 布局与多态交互参考 | 已生成，待人工走查确认 |
| RES-02 | 项目原型基线 | [PROTOTYPE_BASELINE.md](../../_ui/PROTOTYPE_BASELINE.md) | 宿主颜色 token、设置页骨架与文案守则 | 已核验宿主源码沉淀 |
| RES-03 | 总纲约束基线 | [CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) | L3 架构红线、存储 Schema 与 F2 DoD | 已确认 |

### 最终文案

| 文案 ID | 位置/触发状态 | 最终文字 | 变量与格式规则 |
|---|---|---|---|
| COPY-01 | 能力路由 · 权益分组标题 | `A股 / 权益能力（{count}）` | `{count}` 为权益能力数量（当前 7） |
| COPY-02 | 能力路由 · 期货分组标题 | `中国期货能力（{count}）` | `{count}` 为期货能力数量（当前 4） |
| COPY-03 | 能力路由 · 期货重置按钮 | `清空期货路由` | 点击后将 4 项期货路由置为 `""` |
| COPY-04 | 期货能力卡 · 不可用态 | `未配置`（`current=""`）/ `能力不可用`（已选源不可用） | `usable=false` 时按是否已配置区分展示 |
| COPY-05 | TqSdk 卡片 · 免费版深度约束 | `免费版仅提供近期历史深度（单合约最多约 8000 根 K 线，可按需选择 15m/60m 获取更长跨度）；更深历史请使用「离线历史数据导入」或将期货日K路由至 AkShare。` | 常驻警示条 |
| COPY-06 | TqSdk 卡片 · 探测失败态 | `探测失败：{reason}。凭据未保存，请核对快期账号后重试。` | `{reason}` 为具体失败原因（如鉴权被拒、连接超时） |
| COPY-07 | TqSdk 卡片 · 主/次按钮 | `保存并检测` / `验证中…` / `清除凭据` | 动词+对象 |
| COPY-08 | AkShare 卡片 · 缺依赖态 | `未检测到 akshare 依赖。请在后端环境安装 akshare 后刷新状态。` | `akshare` 未安装时展示 |
| COPY-09 | AkShare 卡片 · 能力边界说明 | `不提供盘中实时快照与高频分钟K；选定 AkShare 拉取日K失败时直接报错，不自动切换至其他源。` | 常驻说明条 |
| COPY-10 | 离线导入 · 预检阻断报错 | `预检拦截：发现 {error_count} 行异常数据（{sample_errors}）。请修正源文件或调整映射后重新预检，当前无法写入。` | `{sample_errors}` 展示前若干条行号与原因 |
| COPY-11 | 离线导入 · 冲突策略标签 | `覆盖重复行（幂等更新）` / `仅补缺（保留已有数据）` | 单选按钮 |
| COPY-12 | 离线导入 · 成功结果摘要 | `导入完成：写入 {written} 行（新增 {inserted} 行，覆盖 {overwritten} 行，跳过 {skipped} 行），已原子更新 {partitions} 个交易日分区。` | 数值使用等宽数字 `.mono` |

### 业务枚举与预置数据

| 枚举/字段 | 值 | 显示名/含义 | 默认、排序、停用或空值规则 |
|---|---|---|---|
| `dataset_type`（离线导入类型） | `daily` / `minute` / `rollover` | `期货日K` / `期货分钟K` / `主连换月表` | 必填，无默认空值 |
| `period`（期货分钟周期） | `1m` / `5m` / `15m` / `30m` / `60m` | `1分钟` / `5分钟` / `15分钟` / `30分钟` / `60分钟` | 默认 `1m`，`minute` 同步与导入均显式隔离存储 |
| `conflict_policy`（冲突策略） | `overwrite` / `fill_missing` | `覆盖重复行（幂等更新）` / `仅补缺（保留已有数据）` | 默认 `overwrite` |
| `preset`（格式预设） | `auto` / `tqsdk` / `standard` | `自动识别表头` / `天勤（TqSdk）导出` / `标准内部格式` | 默认 `auto` |
| `futures_rollover.source` | `import` / `derived` | `外部导入` / `日K自动推导` | 写入时必须显式赋值 |

## 9. 验收标准（Acceptance Criteria）

### AC-01：离线导入预检 — 代码归一、时区转换、多周期与夜盘交易日校验
**关联**：FR-01, BR-01, BR-02

- **Given**：一份包含 `SHFE.rb2610`（周五 `2026-10-09 21:05:00` 夜盘）与 `CZCE.MA609`（`2026-10-12T01:05:00Z` 带 UTC 偏移时间戳，对应北京 `09:05:00` 日盘）的期货 `5m` 分钟K CSV/Parquet 文件。
- **When**：指定 `period="5m"` 调用离线导入预检 `inspect`。
- **Then**：`can_apply = true`，抽样结果将代码分别归一为 `RB2610.SHFE` 与 `MA2609.CZCE`，UTC 时间自动转为 naive 北京时间 `2026-10-12 09:05:00` 并在预检报告提示时区转换告警，周五夜盘归属 `trading_date = 2026-10-12`，签发有效 `import_token`，且正式数据目录无任何写入。
- **验证方式**：后端 `pytest` 断言预检返回结构、时区转换提示与正式分区无改动。

### AC-02：离线导入预检 — 坏行与周期错配拦截不污染分区
**关联**：FR-01, FR-02, BR-03

- **Given**：待导入文件包含未知交易所代码（如 `XX2610`）、无法解析或落在非交易日白盘的时间戳、负成交量、或将 `15m` 数据误选为 `period="1m"`，且本地目标分区已有历史数据。
- **When**：执行 `inspect` 或强制调用 `apply`。
- **Then**：`inspect` 返回 `can_apply = false` 及明确行号/错误原因；`apply` 在 Pass 1 全量校验阶段即中止并返回错误，原有 Parquet 分区内容字节级不变。
- **验证方式**：后端 `pytest` 正反例与分区快照对比测试。

### AC-03：离线导入幂等性、冲突策略与多周期隔离
**关联**：FR-02, BR-02, BR-07

- **Given**：已成功导入某批期货日K、`1m`/`15m` 分钟K 与某品种换月表数据。
- **When**：使用同一文件或部分重叠的新文件，分别以 `overwrite` 与 `fill_missing` 策略再次执行 `apply`；以及向换月表导入另一品种记录。
- **Then**：重复导入不会产生主键重复行；`overwrite` 更新重叠行且保留非重叠行；`fill_missing` 仅写入缺失键且保留已有数值；`1m` 与 `15m` 分钟分区相互隔离互不覆盖；换月表导入新品种不会抹除已有品种记录；写入后立即通过 `KlineRepository` 与 DuckDB 期货视图查得最新结果。
- **验证方式**：后端 `pytest` 重复导入、多周期隔离与缓存/DuckDB 一致性断言。

### AC-04：离线导入 CLI 与 Web 一致性
**关联**：FR-03

- **Given**：同一份合法样本文件与同一份含错样本文件。
- **When**：分别通过 CLI（含 `--dry-run`）与 `api/futures.py` 的 `inspect`/`apply` 执行。
- **Then**：二者对合法样本写入完全一致的归一化数据，对非法样本均拦截失败并返回非零退出码 / 4xx 错误。
- **验证方式**：后端 `pytest`（CLI runner + FastAPI TestClient）。

### AC-05：主连换月表导入与基于日K自动推导
**关联**：FR-04, BR-04

- **Given**：本地 `kline_futures_daily` 中存在某品种相邻两个交割合约连续多个交易日的成交量与持仓量数据，且新合约持仓量连续 `confirm_days=2` 日超越旧主力（另备一组全列缺失持仓量的历史样本）。
- **When**：触发「从日K推导主连换月表」。
- **Then**：在 `data/futures_rollover.parquet` 合并写入准确换月记录（含 `from_symbol`、`to_symbol`、`roll_gap`、`roll_ratio`、`source="derived"`），不覆盖其他品种已有记录；单日偶发反超不触发抖动切换；缺失持仓量样本自动降级按成交量推导并输出告警。
- **验证方式**：后端 `pytest` 固定样本数值断言。

### AC-06：通用插件表单 Schema 与 TqSdk 免费版插件 — 先探后存、线程隔离与边界提示
**关联**：FR-05, BR-05, NFR-01, NFR-02

- **Given**：`tqsdk` 的 `plugin.yaml` 通过通用表单 Schema 声明 `TQSDK_USER` / `TQSDK_PASSWORD`，且 Mock 后的 `TqApi` 分别模拟鉴权成功、鉴权失败、超时断连、超免费版深度、多周期（`1m`/`15m`）拉取、空数据及未安装 `tqsdk` 依赖。
- **When**：通过通用插件凭据接口执行保存探测与清除、拉取合约维表/实时快照/日K/多周期分钟K 及应用关闭。
- **Then**：鉴权失败/超时时不写入 `secrets.json` 并返回明确错误；鉴权成功时写入 `secrets.json` 且脱敏回显（明文密码不落日志与响应）；外部代码双向映射与单位按手准确；`TqApi` 在独立线程运行且关闭时正常回收无泄漏；未装依赖或网络失败时软失败不影响应用启动；原有单 Key 插件（`fuyao`/`tdxquant`）行为零回归。
- **验证方式**：后端 `pytest`（纯 Mock，无真实网络与账号）。

### AC-07：AkShare 期货插件 — 日K/主连/结算价与软失败隔离
**关联**：FR-06, BR-01, BR-03, NFR-02

- **Given**：Mock 后的 `akshare` 接口返回交割合约日K、主连日K、结算价与持仓量样本，以及空数据/异常/缺依赖场景。
- **When**：通过 AkShare 插件拉取 `futures_daily` 与 `futures_instruments`。
- **Then**：输出严格符合内部代码（如 `RB888.SHFE`、`MA2609.CZCE`）、`settlement_price` / `pre_settlement` / `open_interest` 字段与小数制口径；空数据或上游失败时显式返回错误，不抛未捕获异常阻塞启动。
- **验证方式**：后端 `pytest`（纯 Mock，无真实网络）。

### AC-08：期货同步接线与禁止静默跨源回退
**关联**：FR-07, BR-06, BR-07

- **Given**：`futures_daily` 路由至 `akshare_futures`（或路由为空 `""`），另一期货源 `tqsdk` 处于可用状态。
- **When**：调用 `kline_sync` 同步期货日K，且模拟选定源拉取失败或路由为空。
- **Then**：同步服务返回明确失败/能力不可用状态并记录带生效源名称的日志，**绝不**静默调用 `tqsdk` 或 `tickflow` 兜底。
- **验证方式**：后端 `pytest` 调用计数断言（确认未触发非选定 Provider）。

### AC-09：设置页能力路由双分组与 A 股零回归
**关联**：FR-08, CAP-UI-01, BR-08, NFR-04

- **Given**：后端返回 7 项 `equity` 能力与 4 项 `futures` 能力。
- **When**：用户打开「设置 → 数据源」，切换期货能力路由或点击「清空期货路由」，以及点击 A 股组的「恢复默认」。
- **Then**：两分组互不干扰，A 股「恢复默认」不清空期货路由，期货「清空期货路由」不修改 A 股路由；能力卡无 TickFlow 套餐词；桌面与窄屏无错位。
- **验证方式**：前端 `pnpm build` + 对应设置页组件/交互测试 + 人工走查。

### AC-10：全量回归与代码质量门禁
**关联**：BR-08, NFR-02

- **Given**：F2 全部代码实现完成。
- **When**：执行受影响的后端 `pytest`（含既有 A 股 `repository` / `capabilities` / `settings` / `kline_sync` 测试）、`uv run ruff check`、前端 `pnpm build` 及 `git diff --check`。
- **Then**：全部通过，零新增 Ruff 告警，无未提交敏感凭据或 `data/` 样例文件。
- **验证方式**：实际命令执行输出记录。

## 待确认事项

| 问题/假设 | 来源 | 影响的编号/范围 | 是否阻塞 | 决策人/状态 |
|---|---|---|---|---|
| 离线导入首批格式预设默认支持「自动识别表头 / 天勤导出 / 标准内部格式」，暂不内置通达信/文华专有二进制格式解析（用户导出为 CSV 后可通过列映射导入）。 | `context/_INDEX.md` | FR-01, FR-03 | 否（可按默认推进） | 待需求负责人确认 |
| 离线历史数据导入前端入口默认放在「设置 → 数据源」页面下方独立卡片（与期货能力路由、数据源插件配置同页闭环），无需在侧栏新增顶级菜单。 | UI-02 设计取舍 | FR-03, UI-02 | 否（可按默认推进） | 待需求负责人确认 |
| 自动推导主连换月表规则：复用 F1 `rollover.py`，默认以持仓量（`open_interest`）为主导、成交量平局破冰、连续 `confirm_days=2` 日超越且禁止回切；全列缺失持仓量时降级按成交量并告警。 | PRD 审查决议 | FR-04, BR-04, AC-05 | 否 | 已确认（2026-12-06） |
| 期货分钟K采用原生多周期分区存储（`1m / 5m / 15m / 30m / 60m`，`period={period}/date=YYYY-MM-DD/part.parquet`，默认 `1m` 向后兼容）；数据源插件配置扩展通用 `plugin.yaml` 表单 Schema 动态渲染。 | PRD 审查决议 | FR-01, FR-02, FR-05, FR-07, UI-01 | 否 | 已确认（2026-12-06） |
