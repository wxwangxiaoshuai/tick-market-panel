# 代码评审报告：期货三源协同（998）

> Feature：`998-futures-data-sources` | 有效需求来源：[spec/PRD.md](../spec/PRD.md)（AC-01 ~ AC-10） | 技术方案：[design/TECH_DESIGN.md](../design/TECH_DESIGN.md)（方案复评通过：[review/design_review.md](design_review.md)） | 首评：2026-12-06 13:05 | 复评：2026-12-06 13:30

[返回需求简报](../BRIEF.md) · [查看 PRD](../spec/PRD.md) · [查看技术方案](../design/TECH_DESIGN.md)

---

## 1. 总体结论

**复评结论（第 2 轮）：有条件合并（无 P0 / P1 / P2 阻断项）**

- **第 2 轮复核结果（2026-12-06 13:30）**：
  - 首轮全部 **2 项阻断发现（P1-1、P2-0）** 及 **2 项非阻断发现（P2-1、P2-2）** 均已在代码与回归测试中逐项验证修复，未引入新缺陷：
    - **[P1-1 已关闭]**：[provider.py](file:///d:/dev/tick-market-panel/backend/app/plugins/tqsdk/provider.py#L100-L118) 新增 `_derive_margin_ratio()` 将天勤 `Quote.margin`（每手人民币金额）按 `margin / (base_price * volume_multiple)` 换算为 `(0, 1]` 保证金率小数，缺价或越界时 fail-closed 返回 `None`；[test_plugin_tqsdk.py](file:///d:/dev/tick-market-panel/backend/tests/test_plugin_tqsdk.py#L206-L218) 已改用真实金额口径并覆盖边界退化。
    - **[P2-0 已关闭]**：[futures.py:180](file:///d:/dev/tick-market-panel/backend/app/api/futures.py#L180) 与 [offline_import.py:347,387,837](file:///d:/dev/tick-market-panel/backend/app/futures/offline_import.py#L347) 4 处 `UP038` 已全部修复，`uv run ruff check` 退出码 `0`（All checks passed）。
    - **[P2-1 已关闭]**：[kline_sync.py:1985-2055](file:///d:/dev/tick-market-panel/backend/app/services/kline_sync.py#L1985-L2055) 分钟同步按 `start_date` 前推 4 天覆盖跨周末夜盘并按 `trading_date` 过滤，新增回归测试 [test_futures_sync_and_api.py:171-225](file:///d:/dev/tick-market-panel/backend/tests/test_futures_sync_and_api.py#L171-L225) 通过。
    - **[P2-2 已关闭]**：[provider.py:121-123](file:///d:/dev/tick-market-panel/backend/app/plugins/tqsdk/provider.py#L121-L123) `_pick_open_interest` 使用 `is not None` 判断，单测验证 `close_oi=0.0` 正确保留。
- **合并成立条件**：
  1. 若本次交付要求完整闭环 AC-09 / NFR-04，请在提交前于运行态浏览器快速走查设置页「A股 / 权益能力」与「中国期货能力」双分组路由及 3 步离线导入向导的桌面/窄屏交互（当前已通过 `pnpm build` 静态编译验证，未做浏览器实测）；
  2. 提交 PR 时按 `CONTRIBUTING.md §10 / §14` 剔除无关工程元文件并附 DCO 签名（`git commit -s`）。

> 首轮评审结论（归档）：修改后重新审查（2 项阻断：P1-1 金融单位混用 + P2-0 4 处 Ruff `UP038`）。

---

## 2. 范围与证据

### 2.1 比较基线与变更指纹

- **分支与 HEAD**：`feat/futures-support` @ `c9ef761c105ba2c03a231882544cc141d79bf192`（`feat(futures): implement F1 futures foundation`）
- **变更形态**：本次评审覆盖当前工作区全部 unstaged 修改（15 个跟踪文件，`+1254 / -122`）及 Feature 998 新增 untracked 文件（含后端核心模块、两套内置期货插件、6 个测试文件与前端导入组件）；暂存区（`git diff --cached`）为空。
- **关键受审文件 SHA-256 指纹（前 12 位）**：
  - `10105D872889` `backend/app/repository.py`
  - `D9ABD85D0A77` `backend/app/futures/rollover.py`
  - `FD16357A3A7E` `backend/app/futures/offline_import.py`（第 2 轮已更新）
  - `B7F14BDA4A7D` `backend/app/data_providers/custom/loader.py`
  - `8224EF04D04D` `backend/app/services/preferences.py`
  - `8FF6E0EE0A54` `backend/app/services/kline_sync.py`（第 2 轮已更新）
  - `68A92E45B9D7` `backend/app/api/settings.py`
  - `EAC36FD5F927` `backend/app/api/futures.py`（第 2 轮已更新）
  - `B80363873287` `backend/app/plugins/tqsdk/provider.py`（第 2 轮已更新）
  - `58CBF3CF23BA` `backend/app/plugins/tqsdk/worker.py`
  - `1C853D9C0BE5` `backend/app/plugins/akshare_futures/provider.py`
  - `DBB7A59BD9E8` `frontend/src/lib/api.ts`
  - `E3544BA679A7` `frontend/src/pages/settings/DataSources.tsx`
  - `9BEE8F48EF38` `frontend/src/pages/settings/FuturesOfflineImportCard.tsx`
- **检查限制**：未接入真实天勤快期账号与真实 AkShare 外网环境（依 NFR-02 采用纯 Mock 验证）；未在浏览器中启动前后端做桌面/窄屏视觉与交互实测（仅静态核对代码与 `pnpm build`）。

### 2.2 验收标准（AC-01 ~ AC-10）覆盖对照

| AC | 核心要求 | 实现定位 | 证据状态 | 结论 |
| --- | --- | --- | --- | --- |
| AC-01 | 离线预检：代码归一、UTC→北京墙钟、多周期与夜盘 `trading_date` | `offline_import.py:337-437, 856-920` | `test_futures_offline_import.py` 已执行通过 | 满足 |
| AC-02 | 坏行与周期错配拦截不污染分区 | `offline_import.py:477-544, 923-988` | `test_futures_offline_import.py`（含 `30m/60m` 截断 bar 兼容）已执行通过 | 满足 |
| AC-03 | 幂等性、`overwrite`/`fill_missing`、多周期隔离、F1 迁移与 DuckDB | `repository.py:91-130, 3315-3624` | `test_futures_repository_multiperiod.py` + `test_futures_repository.py` 已执行通过 | 满足 |
| AC-04 | 离线导入 CLI 与 Web API 一致性 | `offline_import.py:1086-1179`、`api/futures.py:63-143` | `test_futures_offline_import.py` + `test_futures_sync_and_api.py` 已执行通过 | 满足 |
| AC-05 | 主连换月表导入与日K自动推导（含缺 OI 降级成交量） | `offline_import.py:991-1068`、`rollover.py:87-97` | `test_futures_offline_import.py` + `test_futures_rollover.py` 已执行通过 | 满足 |
| AC-06 | 通用插件 `credentials` Schema 与 TqSdk 线程隔离/先探后存 | `loader.py:125-211`、`api/settings.py:844-960`、`plugins/tqsdk/` | `test_plugin_credentials.py` + `test_plugin_tqsdk.py`（第 2 轮含金额转比例与 0 持仓测试）已执行通过 | **满足（P1-1 / P2-2 已关闭）** |
| AC-07 | AkShare 日K/主连/结算价/维表与软失败 | `plugins/akshare_futures/provider.py` | `test_plugin_akshare_futures.py` 已执行通过 | 满足 |
| AC-08 | 期货同步接线与禁止静默跨源回退 | `kline_sync.py:1884-2074`、`api/futures.py:159-175` | `test_futures_sync_and_api.py`（含夜盘交易日窗回归测试）已执行通过 | **满足（P2-1 已关闭）** |
| AC-09 | 设置页双分组路由隔离与 A 股零回归 | `DataSources.tsx:187-458, 626-792, 1272-1358`、`preferences.py:504-520` | `pnpm build` 通过 + `test_capability_matrix.py` 通过；**未做浏览器实测** | 部分验证（缺浏览器走查） |
| AC-10 | 全量回归与 Ruff / Build / Diff 门禁 | 全局受影响文件 | `pytest` 129/129、`ruff check` 0 错、`pnpm build` 0、`git diff --check` 0 | **满足（P2-0 已关闭）** |

### 2.3 已执行验证命令与结果（第 2 轮复验）

| 命令 | 工作目录 | 退出码 | 观察结果 |
| --- | --- | --- | --- |
| `uv run --with pytest pytest tests/test_futures*.py tests/test_plugin_credentials.py tests/test_plugin_tqsdk.py tests/test_plugin_akshare_futures.py tests/test_capability*.py tests/test_settings*.py -q` | `backend` | `0` | **129 passed** in 3.13s（14 个测试文件全绿，较首轮新增 2 项回归用例） |
| `uv run ruff check app/api/futures.py app/futures/offline_import.py app/futures/rollover.py app/plugins/tqsdk app/plugins/akshare_futures tests/test_futures_*.py tests/test_plugin_*.py` | `backend` | `0` | **All checks passed!**（0 errors） |
| `pnpm build`（首轮；前端代码本轮未改动） | `frontend` | `0` | `tsc -b && vite build` 通过（6.43s） |
| `git diff --check` | 仓库根 | `0` | 无空白符/冲突标记问题 |

---

## 3. 关键发现（首轮记录与第 2 轮关闭核验）

> 第 2 轮复评未发现新的 P0/P1/P2 缺陷；以下 4 项首轮发现已全部修复并验证关闭。

### [P1-1 已关闭] 原阻断：`TqSdkProvider._fetch_instruments` 将天勤 `Quote.margin`（每手保证金金额）直接写入 `margin_ratio`（保证金率）

- **文件与行号**：[provider.py](file:///d:/dev/tick-market-panel/backend/app/plugins/tqsdk/provider.py#L250-L261)（第 256 行）、[test_plugin_tqsdk.py](file:///d:/dev/tick-market-panel/backend/tests/test_plugin_tqsdk.py#L33-L46)（第 37 行）
- **变更归因**：本次新增（F2）
- **证据状态**：已确认缺陷（源码审阅 + 天勤 `Quote.margin` 语义核对 + 单测 Mock 核对）
- **触发条件**：接入真实天勤 `TqApi` 拉取期货合约维表时，`tqsdk.objs.Quote.margin` 表示**每手保证金占用金额（元）**（例如螺纹钢约 `3500.0` 元/手），而非保证金比例小数（如 `0.10`）。当前代码直接执行 `"margin_ratio": _safe_float(getattr(q, "margin", None))`。
- **问题机制与影响**：将人民币金额直接写入小数制比率字段 `margin_ratio`，违反 `CONTRIBUTING.md §3 / §12` 金融口径红线；后续 F5–F7 使用 `margin_ratio` 计算保证金占用时将产生数百至数千倍的严重错误。同时单测 `test_plugin_tqsdk.py:37` 将 `margin` Mock 为 `0.08`，掩盖了真实接口的单位差异。
- **是否阻断**：**阻断合并**。
- **最小修复**：
  - 在 `TqSdkProvider._fetch_instruments` 中禁止直接透传 `q.margin` 到 `margin_ratio`；
  - 若 `margin`、`volume_multiple` 与参考价（优先 `pre_settlement`，缺失退 `last_price`）均为正有限数，则计算 `ratio = margin / (base_price * volume_multiple)`，仅在 `0 < ratio <= 1` 时赋值 `margin_ratio`，否则保持 `None`（与 `specs.py` 缺失可空及用户覆盖契约一致）；
  - 更新 `test_plugin_tqsdk.py` 的 Mock 数据为真实金额口径（如 `margin=3500.0, pre_settlement=3500.0, volume_multiple=10.0`），断言 `margin_ratio == pytest.approx(0.1)`，并补充参考价缺失/为 0 时 `margin_ratio is None` 的负向用例。
- **复验方式**：`cd backend && uv run --with pytest pytest tests/test_plugin_tqsdk.py -q`。

### [P2-0 已关闭] 原阻断（AC-10 门禁）：新增 Python 文件存在 4 处 Ruff `UP038` 告警

- **文件与行号**：
  - [futures.py](file:///d:/dev/tick-market-panel/backend/app/api/futures.py#L180)（`isinstance(v, (date, datetime))`）
  - [offline_import.py](file:///d:/dev/tick-market-panel/backend/app/futures/offline_import.py#L347)、[L387](file:///d:/dev/tick-market-panel/backend/app/futures/offline_import.py#L387)、[L837](file:///d:/dev/tick-market-panel/backend/app/futures/offline_import.py#L837)
- **变更归因**：本次新增（F2）
- **证据状态**：已执行 `uv run ruff check` 复现（退出码 `1`，4 errors）
- **问题机制与影响**：不符合 `CONTRIBUTING.md §9`（新增文件与本次改动不得引入 Ruff 告警）与 `PRD AC-10` 门禁要求。
- **是否阻断**：**阻断合并**（修复成本极低，4 处改为联合类型即可清零）。
- **最小修复**：将 `(date, datetime)` 改为 `date | datetime`，将 `(int, float)` 改为 `int | float`。
- **复验方式**：重新运行上述 `uv run ruff check` 命令，确认退出码 `0`。

### [P2-1 已关闭] 非阻断：`sync_futures` 分钟同步按日历日期构造时间窗与夜盘 `trading_date` 存在边界错位

- **文件与行号**：[kline_sync.py](file:///d:/dev/tick-market-panel/backend/app/services/kline_sync.py#L2042-L2052)、[provider.py](file:///d:/dev/tick-market-panel/backend/app/plugins/tqsdk/provider.py#L357-L364)
- **变更归因**：本次新增（F2）
- **证据状态**：静态路径确认
- **触发条件**：调用 `POST /api/futures/sync` 同步 `sync_type="minute"` 并传入 `start_date="2026-10-12", end_date="2026-10-12"`（周一）。
- **问题机制与影响**：`sync_futures` 将 `start_date` 转为 `2026-10-12 00:00:00`，而 `TqSdkProvider._fetch_minute` 按墙钟时间 `dt_bj < start_dt` 过滤。这会丢弃归属周一 `trading_date=2026-10-12` 的周五夜盘（`2026-10-09 21:00–23:00`），同时包含周一晚 `21:00`（实际归属周二 `2026-10-13`）。
- **是否阻断**：非阻断（当前 `sync_futures` 在 F2 仅作为手动同步入口，且全量不传日期时不受影响；建议在 F2 修复顺带处理或在 F3 补齐）。
- **最小修复**：在 `sync_futures_minute` 传入 `start_date`/`end_date`（交易日语义）时，将 `start_dt` 前推 3~4 个自然日以覆盖跨周末夜盘，并在 `resolve_trading_date(dt_bj)` 后按 `start_date <= trading_date <= end_date` 过滤。

### [P2-2 已关闭] 非阻断：`TqSdkProvider` 提取 `close_oi` 使用 `or` 会在持仓量为 `0` 时误丢零值

- **文件与行号**：[provider.py](file:///d:/dev/tick-market-panel/backend/app/plugins/tqsdk/provider.py#L321)、[L383](file:///d:/dev/tick-market-panel/backend/app/plugins/tqsdk/provider.py#L383)
- **变更归因**：本次新增（F2）
- **证据状态**：静态确认
- **问题机制与影响**：`rec.get("close_oi") or rec.get("open_interest")` 在 `close_oi == 0`（合法零持仓）时因 `0` 为 falsy 回退到 `rec.get("open_interest")`（通常为 `None`），导致 `0.0` 被写成 `None`。
- **是否阻断**：非阻断。
- **最小修复**：改为 `rec["close_oi"] if rec.get("close_oi") is not None else rec.get("open_interest")`。

---

## 4. 待验证事项与业务测试缺口

1. **未执行验证（合并前/验收前建议补齐）**：
   - **前端浏览器交互与窄屏走查（AC-09 / NFR-04）**：本次仅通过 `pnpm build` 静态编译验证，尚未在运行态浏览器实测「设置 → 数据源」双分组路由切换（含「已配置但源不可用」态）、TqSdk 凭据表单交互、AkShare 可用性检测与离线导入 3 步向导在桌面/窄屏下的布局与交互。
   - **真实外部源冒烟（可选，非 CI 门禁）**：在安装 `tqsdk` / `akshare` 的环境中对 P1-1 修复后的合约维表 `margin_ratio`、AkShare 实盘列名兼容性执行一次手工冒烟。
3. **业务测试缺口回传**：
   - [review/design_review.md](design_review.md) §5 已登记 3 条关键业务验收用例（`30m/60m` 节尾截断 bar 导入、F1 旧 `1m` 与 F2 新 `1m/15m` 共存、已配置源失效后前端展示「能力不可用」）；其中前两条已有后端单测覆盖，第 3 条前端 UI 态与整体 3 步离线导入用户旅程尚缺端到端/UI 验收测试，建议由编排者决定是否安排 `my-create-test-plan` 或手工浏览器验收。

---

## 5. 其他建议（非阻断）

- [DataSources.tsx](file:///d:/dev/tick-market-panel/frontend/src/pages/settings/DataSources.tsx#L1325)：`<PluginCredentialsConfig key={plugin.name} plugin={plugin} />` 建议补充 `key={plugin.name}`，确保未来存在多个多字段凭据插件时切换插件不会残留上一插件的表单输入状态（符合 `CONTRIBUTING.md §7`）。
- [repository.py](file:///d:/dev/tick-market-panel/backend/app/repository.py#L122-L130)：若存在尚未迁移的 F1 旧 `date=*` 目录且同时写入了 `period=15m/date=*`，DuckDB 视图 `kline_futures_minute` 会切换为 `period=*/date=*/*.parquet` 从而不包含未迁移的旧 `1m` 分区（`KlineRepository.get_futures_minute(period="1m")` 读路径本身已兼容）。当前 F1 尚未在生产落盘，影响极小，备忘留档即可。
- 工作区治理提示：`git status` 显示 `.gitignore`、`AGENTS.md`、`.agents/`、`.my-ai-infra.json`、`mai-specs/_design/`、`mai-specs/_ui/` 等工程元文件与业务代码同在工作区，提交 PR 前请按 `CONTRIBUTING.md §10` 确认提交范围与 DCO 签名（`git commit -s`）。
