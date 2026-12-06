# 技术方案评审报告：期货三源协同（998）

> Feature：998-futures-data-sources | 评审对象：[design/TECH_DESIGN.md](../design/TECH_DESIGN.md)、[design/CODE_DESIGN.md](../design/CODE_DESIGN.md)、[design/TECH_DESIGN.html](../design/TECH_DESIGN.html) | 需求基线：[spec/PRD.md](../spec/PRD.md)（AC-01 ~ AC-10） | 代码基线：`feat/futures-support` @ `c9ef761c` | 首评：2026-12-06 12:33 | 复评：2026-12-06 12:41

[返回需求简报](../BRIEF.md) · [查看主技术方案](../design/TECH_DESIGN.md)

## 1. 总体结论

**复评结论：通过（无 P0/P1 阻断，可进入编码实现）**

**复评核验结果（第 2 轮，2026-12-06 12:41）**：
- 第 1 轮提出的 **1 项 P0、3 项 P1、2 项 P2** 已全部在 [TECH_DESIGN.md](../design/TECH_DESIGN.md)、[CODE_DESIGN.md](../design/CODE_DESIGN.md) 及 [TECH_DESIGN.html](../design/TECH_DESIGN.html) 中落实并逐项复核通过，未引入新阻断项：
  - **[P0-1 已解决]**：`_check_minute_period_consistency` 已改为 `Counter(deltas)` 众数 + 20% 比例阈值判定，兼容中国期货 `10:15` 休市前 `30m/60m` 节尾截断 bar，且稀疏缺 bar 降级为非阻断 `warnings`。
  - **[P1-1 已解决]**：`upsert_futures_minute(period="1m")` 写入新路径前先读取并合并同日 F1 旧文件、原子替换后清理旧文件；`get_futures_minute_range` 按日期去重优先 `period=1m/`；DuckDB `kline_futures_minute` 视图在存在 `period=*` 目录时启用 `hive_partitioning=true` 暴露 `period` 列，杜绝跨周期混扫。
  - **[P1-2 已解决]**：`backend/app/services/preferences.py` `_validated_optional_provider` 放宽白名单至 `custom_sources.names() | {p["name"] for p in custom_sources.list_plugins()}` 并纳入 Task T3，完整打通设置页「未配置」与「能力不可用」两态。
  - **[P1-3 已解决]**：`CODE_DESIGN.md §4` 已补齐 `TqSdkProvider` 类骨架（含 `self.config = SimpleNamespace(datasets=...)`、4 个数据集方法、`_estimate_bars` 超 8000 根显式报错与断连回收后懒重建策略）。
  - **[P2-1 / P2-2 已解决]**：已明确 AkShare 先全量 `shift(1)` 计算 `pre_settlement` 再日期切片、`apply` Pass 1 失败保留 `import_token` 便于重试、以及 `sync_futures_*` 默认 `include_expired=False` 过滤到期合约。

---

## 2. 首轮评审历史记录与复核依据（归档保留）

### [P0-1] 离线导入周期一致性校验 `min_delta != expected_min` 会误拦截合法的中国期货 `30m` / `60m` 及非活跃 `1m` 数据

- **证据**：[CODE_DESIGN.md §2](../design/CODE_DESIGN.md#2-离线历史数据导入器offline_importpy) `_check_minute_period_consistency()`（`if min_delta != expected_min:`）；[TECH_DESIGN.md §2.3.2](../design/TECH_DESIGN.md#232-离线历史数据导入器offline_importpy)。
- **触发条件**：
  1. 中国商品期货日盘时段为 `09:00–10:15`（75 分钟）、`10:30–11:30`（60 分钟）、`13:30–15:00`（90 分钟）。按交易所/天勤标准切分，`60m` K 线在 `09:00 → 10:00 → 10:15`（或 `10:00 → 10:30`）天然存在 `15m` / `30m` / `45m` 截断 bar，`30m` K 线在 `10:00 → 10:15` 天然存在 `15m` 截断 bar；
  2. 非活跃远月合约的 `1m` 数据因部分分钟无成交，相邻 bar 间隔可能为 `2m` / `3m`。
- **实际影响**：使用 `min_delta != expected_min` 会把合法的 `30m` / `60m` 期货分钟线 100% 误判为周期错配并阻断 `inspect` / `apply`，直接破坏 `FR-01` / `FR-02` / `BR-03` 的多周期导入能力。
- **可执行修正**：
  - 将周期判定改为**众数（dominant interval）+ 比例阈值**，并排除已知节尾截断 bar：
    1. **更粗周期数据误选细周期**（如 `15m` 数据误选 `period="1m"`，覆盖 `AC-02`）：当有效同节相邻间隔样本数 `>= 3`、众数属于另一标准周期（`{5, 15, 30, 60}`）且严格大于 `expected_min` 且不存在等于 `expected_min` 的间隔时，阻断报错；
    2. **更细周期数据误选粗周期**（如 `1m` 数据误选 `period="15m"`）：当超过 20% 的同节相邻间隔 `< expected_min` 且众数 `< expected_min` 时，阻断报错（避免单根节尾 15m/30m 截断 bar 触发误报）；
    3. 非活跃合约偶发跳分钟（众数不等于另一标准周期或样本极少）仅记录 `warnings`，不阻断写入。

---

### [P1-1] 多周期目录 `period=1m/` 与 F1 旧路径 `date=` 并存时存在旧数据遗漏与 DuckDB 视图跨周期混读

- **证据**：
  - 真实源码 `backend/app/repository.py:68-74`：`_parquet_view_sql` 使用 `read_parquet('{literal}', union_by_name=true)`，**未开启 `hive_partitioning=true`**；
  - 真实源码 `backend/app/repository.py:237, 3362`：DuckDB 视图 `kline_futures_minute` 扫描 `kline_futures_minute/**/*.parquet`；
  - [CODE_DESIGN.md §1](../design/CODE_DESIGN.md#1-多周期期货分钟分区与原子合并repositorypy) `_futures_minute_partition_file` 与 `upsert_futures_minute`：`for_write=True` 时只检查 `modern.exists()`，未读取同日可能存在的 F1 旧文件 `date=YYYY-MM-DD/part.parquet`。
- **触发条件**：
  1. 某交易日已有 F1 写入的 `kline_futures_minute/date=2026-10-12/part.parquet`，F2 再以 `period="1m"` 写入同日部分合约时，会新建 `period=1m/date=2026-10-12/part.parquet` 而忽略旧文件中的其他合约，且磁盘留下双份文件；
  2. 一旦同时导入 `1m` 和 `15m` 数据，DuckDB 视图 `kline_futures_minute` 会将 `period=1m` 与 `period=15m` 的行混在同一张无 `period` 列的视图中，下游查询直接错乱。
- **实际影响**：违反 `AC-03`（多周期隔离、保留非重叠行、DuckDB 一致性）与 `BR-07`。
- **可执行修正**：
  1. `upsert_futures_minute(period="1m")` 写入 `modern` 前，若 `modern` 不存在但 `legacy`（`date=YYYY-MM-DD/part.parquet`）存在，先读取 `legacy` 作为 `existing` 参与合并，原子写入 `modern` 成功后再清理 `legacy` 文件（确保零丢失、无双份）；
  2. `get_futures_minute_range(period=...)` 明确按 `period={p}/date=*` 扫描（`period="1m"` 时对未出现在 `period=1m/` 中的日期再补扫旧 `date=*`）；
  3. DuckDB 视图 `kline_futures_minute` 明确方案：对 `kline_futures_minute` 视图仅绑定 `period=1m`（或对 `kline_futures_minute` 视图 SQL 显式启用 `hive_partitioning=true` 暴露 `period` 列，并按需提供 `kline_futures_minute_{period}` 或在方案中约定查询须带 `period` 条件），禁止无区分混扫。

---

### [P1-2] `preferences._validated_optional_provider` 会将「已配置但当前不可用」的期货源静默重置为 `""`，破坏设置页双态提示

- **证据**：
  - 真实源码 `backend/app/services/preferences.py:504-519`：`_validated_optional_provider` 仅允许 `cleaned in custom_sources.names()`（即当前 `available=True` 的源），否则直接返回 `""`；
  - 需求契约 [spec/PRD.md](../spec/PRD.md) `FR-08`、`UI-01`、`COPY-04`：明确要求设置页区分「未配置」（`current == ""`）与「能力不可用」（`current != ""` 且 `usable == False`）；
  - [TECH_DESIGN.md §2.3.7](../design/TECH_DESIGN.md#237-前端设置页双分组动态凭据表单与离线导入向导) 假设前端可区分两态，但未发现 `preferences.py` 会把不可用插件抹成 `""`。
- **触发条件**：用户将 `futures_minute_provider` 设为 `tqsdk`，之后清除凭据或卸载 `tqsdk` 包。重启或刷新后，`tqsdk` 处于 `pending`（不在 `custom_sources.names()`），`get_futures_minute_provider()` 返回 `""`。
- **实际影响**：`/api/settings/capability-matrix` 返回 `current=""`，前端永远无法展示「能力不可用」警示态，`capability_gate` 日志也会误报「未配置」而非「当前源不可用」。
- **可执行修正**：
  - 将修改 `backend/app/services/preferences.py` 纳入本次任务范围（T3 或 T6）：`_validated_optional_provider` 的合法集合放宽为 `custom_sources.names() | {p["name"] for p in custom_sources.list_plugins()}`（允许已声明但暂不可用的插件名保留在偏好中），仅对完全未知/已删除的非法源回退 `""`。由于 `build_capability_matrix` 与 `capability_gate` 均以 `effective in candidates` 判定 `usable`，该改动在保持 `usable=False` 的同时完整保留 `current` 值，打通「未配置 vs 能力不可用」两态。

---

### [P1-3] `CODE_DESIGN.md` §4 缺少 `TqSdkProvider` 类骨架、`self.config` 契约与免费版 8000 根超限/断连处理细节

- **证据**：[CODE_DESIGN.md §4](../design/CODE_DESIGN.md#4-天勤免费版插件tqsdk) 仅展示了 `TqWorkerThread`、`availability()` 和 `probe_credentials()`，未展示 `TqSdkProvider` 类本身；真实源码 `backend/app/data_providers/custom/loader.py:415` `provider_has_dataset()` 强依赖 `provider.config.datasets`。
- **触发条件**：实现者若遗漏 `self.config = SimpleNamespace(datasets=...)` 或未统一免费版 8000 根 K 线超限的判定口径（前置估算报错 vs 拉取后截断报错/告警）及 `TqApi` 运行期断连后的重建逻辑，将在集成时暴露契约不一致或断连后永久不可用。
- **实际影响**：影响 `AC-06` 与 `AC-08` 的实现质量与可审查性。
- **可执行修正**：在 `CODE_DESIGN.md` §4 补齐 `TqSdkProvider` 骨架，明确：
  1. `self.config = SimpleNamespace(datasets={...})` 声明全部 4 个期货数据集；
  2. 4 个接口方法签名（`get_futures_instruments` / `get_futures_daily` / `get_futures_minute` / `get_futures_realtime`）及 `close()`；
  3. 免费版深度边界：根据请求 `[start, end]` 与 `period` 估算所需根数，超过 `FREE_TIER_MAX_BARS`（8000）时直接抛出带免费版提示文案的 `ProviderRequestError`（或显式返回截断警告，二选一在方案中定死，推荐直接显式报错/提示对齐 `BR-06`）；
  4. 断连恢复：`TqWorkerThread.call` 遇非超时连接异常时关闭旧 worker 并允许下一次请求懒重建（本次请求直接 fail-closed 报错，不做隐式无限重试）。

---

### [P2-1] AkShare 日K `pre_settlement` 推导顺序需显式约定「先全量 shift 再按日期切片」

- **证据**：[TECH_DESIGN.md §2.3.5](../design/TECH_DESIGN.md#235-akshare-期货插件akshare_futures)、[CODE_DESIGN.md §5](../design/CODE_DESIGN.md#5-akshare-期货插件akshare_futures)。
- **影响**：若在 `_normalize_ak_daily_df` 中先按 `[start_date, end_date]` 过滤再计算 `settlement_price.shift(1)`，区间首日的 `pre_settlement` 会丢失为 `None`，导致后续 `F3` 涨跌停/涨跌幅计算异常。
- **建议**：在设计中明确「先按 `date` 升序对全量上游表计算 `pre_settlement = settlement_price.shift(1)`，再按 `[start_date, end_date]` 过滤」。

### [P2-2] `import_token` 失败保留与默认同步合约过滤边界

- **证据**：[TECH_DESIGN.md §2.1.2](../design/TECH_DESIGN.md#212-数据流设计)、[§2.3.6](../design/TECH_DESIGN.md#236-期货同步接线kline_syncpy与专属-apifuturespy)。
- **建议**：
  1. 明确 `apply` 在 Pass 1 校验失败返回 `400` 时**保留** `import_token` 暂存文件（直到 `apply` 成功或 30m TTL 过期），方便用户在 Web Step 2 调整列映射后重试，无需重新上传；
  2. `sync_futures_daily` / `sync_futures_minute` 在 `symbols=None` 读本地维表时，默认过滤未到期合约（`expire_date is None or expire_date >= today`）并允许 `include_expired: bool = False` 覆写，防止同步几百个历史退市合约触发免费源限频或超时。

---

## 3. 减法检查与过度设计核对

- **无需删减的核心组件**：`offline_import.py` 两阶段原子写、通用 `plugin.yaml` `credentials` Schema、`TqWorkerThread` 线程隔离、`kline_sync` 独立期货同步分支均直接对应 PRD 硬约束（`BR-01` ~ `BR-08`、`NFR-01` ~ `NFR-03`），删除任一项都会破坏当前验收。
- **已保持克制的部分**：未引入独立任务队列/Redis 管理 `import_token`、未新建配置中心、未提前实现 `F3` 实时轮询与指标流水线，符合 MVP 原则。

---

## 4. 必须补齐 vs 可延后事项清单

| 分类 | 事项 | 优先级 | 对应位置 |
| --- | --- | --- | --- |
| **本次必须补齐（阻断实施）** | 修正 `_check_minute_period_consistency` 为众数+比例判定，兼容中国期货 `30m`/`60m` 节尾截断 bar 与非活跃合约 | P0 | `TECH_DESIGN.md §2.3.2`、`CODE_DESIGN.md §2` |
| **本次必须补齐** | 明确 `period=1m/` 写入时合并并清理 F1 旧 `date=` 分区，以及 DuckDB `kline_futures_minute` 视图防跨周期混扫方案 | P1 | `TECH_DESIGN.md §2.3.1`、`CODE_DESIGN.md §1` |
| **本次必须补齐** | 纳入 `preferences.py` `_validated_optional_provider` 白名单修正，保留已声明但暂不可用插件的路由值以支持「能力不可用」态 | P1 | `TECH_DESIGN.md §2.3.6 / §5`、`CODE_DESIGN.md §3` |
| **本次必须补齐** | 补齐 `CODE_DESIGN.md §4` 的 `TqSdkProvider` 类骨架、`self.config`、8000 根超限规则与断连懒重建策略 | P1 | `CODE_DESIGN.md §4` |
| **建议一并明确** | AkShare 先全量 `shift(1)` 再日期过滤、`apply` 失败保留 `import_token`、`sync` 默认跳过已到期合约 | P2 | `TECH_DESIGN.md §2.3.2 / §2.3.5 / §2.3.6` |
| **保持延后（不入本次）** | 盘中/夜盘持续轮询、`QuoteService` 状态机、期货 `enriched` 指标与图表改造 | — | 归 `F3`，触发条件为 F2 交付验收通过 |

---

## 5. 业务测试缺口回传

- 本次新增多周期分钟分区兼容（含 F1 旧分区迁移合并）、离线导入 3 步向导与多字段插件先探后存流程；上述 P0/P1 修正合入设计后，建议在进入实现或验收阶段按总纲调用 `my-create-test-plan` 补齐「`30m`/`60m` 节尾截断 bar 导入」、「F1 旧 `1m` 分区与 F2 新 `1m`/`15m` 分区共存」与「已配置期货源失效后前端展示『能力不可用』」三条关键业务验收用例。
