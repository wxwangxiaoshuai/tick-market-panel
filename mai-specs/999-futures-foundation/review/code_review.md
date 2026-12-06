# F1（999-futures-foundation）合并前代码复审报告

> Feature：[999-futures-foundation](../BRIEF.md) | 需求与设计基准：[TECH_DESIGN.md](../design/TECH_DESIGN.md)（`AC-1`–`AC-6`）、[CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) | 审查基线：分支 `feat/f1-futures-foundation` 工作区改动（HEAD `51f09291`） | 轮次：R2（最终通过）

## 1. 总体结论

- **R1 结论**：修改后重新审查（发现 4 项 P1 阻断、4 项 P2 建议）
- **R2 复审结论**：**建议合并（Ready to Merge）**
- **依据**：R1 提出的全部 4 项 P1 与 4 项 P2 均已在最新源码与新增回归测试中验证关闭，未引入新阻断风险；全量验证门禁实跑通过（后端 150 项 `pytest`、`ruff check`、前端 8 项 `vitest`、`pnpm build`、`git diff --check`）。

---

## 2. 范围与 AC 核对

- **代码审查范围**：`backend/app/futures/*`、`backend/app/{parquet,repository}.py`、`backend/app/data_providers/capabilities.py`、`backend/app/services/preferences.py`、`backend/app/api/settings.py`、`backend/tests/test_futures_*.py`、`backend/tests/test_capability_matrix.py`、`frontend/src/lib/{api,provider-routing,provider-routing.test}.ts`、`frontend/src/pages/settings/DataSources.tsx`、`frontend/src/components/Layout.tsx`、`frontend/src/custom/source-packages/extension.tsx`。
- **AC 覆盖状态**：

| AC | 状态 | 关键证据与缺口 |
| --- | --- | --- |
| `AC-1` 标的代码归一与双向映射 | 基本通过 | `symbols.py` 覆盖 6 大交易所、郑商所 3→4 跨十年与双向映射；小缺口见 P2-2（`from_tqsdk_symbol("SHFE.rb888")` 未拒）。 |
| `AC-2` 夜盘时段与 `trading_date` 归属 | 通过 | `sessions.py` 完整覆盖 6 类时段、北京墙钟、夜盘/凌晨归属与周中单日假日判定。 |
| `AC-3` 合约规格维表与零品种硬编码 | 通过 | `specs.py` 零品种硬编码、数值默认 `None`、四级合并确定性；小缺口见 P2-3（覆盖 key 大小写敏感）。 |
| `AC-4` 换月检测与连续复权计算 | 通过 | `rollover.py` 过滤 `888/999` 与非本品种、`confirm_days` 不回溯、`back_diff`/`back_ratio` 倒序累积。 |
| `AC-5` Parquet 存储分区与 DuckDB 视图 | 未完全通过 | 见 P1-3（`save_futures_minute` UTC 时区静默丢弃与 `trading_date`/`date` 为 `None` 写脏分区）与 P2-1（缓存赋值在写锁外）。 |
| `AC-6` 能力路由独立性与 A 股零回归 | 未完全通过 | 见 P1-1（`Onboarding.tsx` 露出 4 张期货不可用卡）、P1-2（`provider-routing.ts` / `DataSources.tsx` 跨市场覆盖路由）、P1-4（`delete_data_source` 清理死代码）、P2-4（`PluginDetail` 多出 4 行期货项）。 |

---

## 3. 关键发现

### P1（阻断合并）

1. **[P1-1] `Onboarding.tsx` 未过滤期货能力，破坏纯 A 股新用户零回归体验**
   - **位置**：`frontend/src/pages/Onboarding.tsx:708, 734-737, 799-838`
   - **触发条件**：新用户首次启动进入引导向导第 3 步「能力路由检测」。
   - **机制与影响**：`routes = matrix.data?.capabilities ?? []` 未过滤 `market !== 'futures'`，导致引导页多出 4 张琥珀色不可用期货卡片且汇总计数由 `7/7` 变为 `7/11`，违背 `AC-6` A 股零回归。
   - **最小修复**：在 `Onboarding.tsx` 第 708 行与第 734 行过滤 `cap.market !== 'futures'`。

2. **[P1-2] `buildProviderRouting` 与 `DataSources.tsx`「套用 / 恢复默认」跨市场清空另一市场路由**
   - **位置**：`frontend/src/lib/provider-routing.ts:28-44`、`frontend/src/pages/settings/DataSources.tsx:300-313, 658-671`
   - **触发条件**：套用 A 股源或点击「恢复默认」时清空已配置期货源；或套用期货插件时把 A 股路由重置回 `'tickflow'`。
   - **机制与影响**：违背总纲 §2.5「期货路由与 A 股路由完全并行、互不抢占」及设计评审 R1 P0-1 约定。
   - **最小修复**：`buildProviderRouting` 返回 `Partial<Record<ProviderField, string>>`，仅覆盖 `datasets` 涉及的 `market`（空集默认仅 `'equity'`）；`DataSources.tsx` `resetMut` 与 `switchProvider('tickflow')` 仅提交 `market !== 'futures'` 的默认值；补齐跨市场不覆盖单测。

3. **[P1-3] `save_futures_minute` 对带时区 `datetime` 静默丢弃时区（UTC 当北京时间落盘），且未校验分区键 `None`**
   - **位置**：`backend/app/repository.py:3208-3215, 3272-3278, 3302-3308, 3332-3348`
   - **触发条件**：`save_futures_minute` 收到 `pl.Datetime("us", "UTC")`；或日 K/分钟 K 分区键列（`date` / `trading_date`）含 `None`。
   - **机制与影响**：Polars 对带时区 `Datetime` 直接 `.cast(pl.Datetime("us"))` 仅剥离时区不做换算，违反 `CONTRIBUTING.md` §3.3 与总纲 §2.4；分区键 `None` 会写出 `date=None/part.parquet` 脏目录。
   - **最小修复**：`save_futures_minute` 检测到 `datetime` 列带 `time_zone` 时先 `dt.convert_time_zone("Asia/Shanghai").dt.replace_time_zone(None)`；`save_futures_daily` / `save_futures_enriched` / `save_futures_minute` 校验分区键 `null_count() == 0`，否则 fail-closed 抛 `ValueError`。

4. **[P1-4] `delete_data_source` 新增的期货偏好重置逻辑为死代码**
   - **位置**：`backend/app/api/settings.py:883-895, 949-972`
   - **触发条件**：删除已绑定至 `futures_*_provider` 的自定义数据源。
   - **机制与影响**：`delete_data_source` 先执行 `load_all()` 移除数据源，再调用 `get_futures_*_provider()`（已被 `_validated_optional_provider` 自愈为 `""`），导致 `== name` 恒为 `False`，`preferences.json` 磁盘残留旧源名；`uninstall_plugin` 未对 `name` 做 `.strip().lower()`。
   - **最小修复**：先读 `raw = preferences.load()` 与 `target = name.strip().lower()` 比对后再写盘重置；`uninstall_plugin` 同步归一化 `name`。

### P2（非阻断建议，建议本次一并修复）

5. **[P2-1]** `backend/app/repository.py:3227-3230, 3253-3256`：将 `_futures_instruments_cache = aligned` / `_futures_rollover_cache = aligned` 移入 `with self._write_lock:` 内，消除并发写缓存覆盖竞态。
6. **[P2-2]** `backend/app/futures/symbols.py:190-195`：`from_tqsdk_symbol` 拒绝 `SHFE.rb888` / `CZCE.MA999`（TqSdk 连续合约只能走 `KQ.m@` / `KQ.i@`），保证双向映射严格可逆。
7. **[P2-3]** `backend/app/futures/specs.py:155-159`：`resolve_instrument_spec` 查找 `product_overrides` / `contract_overrides` 时对 key 做大小写归一。
8. **[P2-4]** `frontend/src/pages/settings/DataSources.tsx:1071`：`PluginDetail` 能力适配表过滤 `cap.market !== 'futures' || declared.has(cap.id)`，避免纯 A 股插件详情底部多出 4 行 `—`。

---

## 4. 待验证事项与补测要求

修复上述问题后，补齐以下测试并重新实跑全量门禁：
1. `test_futures_repository.py`：新增 `save_futures_minute` UTC 时区自动转北京墙钟测试、`trading_date`/`date` 为 `None` 拒写测试、冷启动挂载已有单文件视图及 `rebuild_views()` 测试。
2. `test_capability_matrix.py`：新增 `capability_gate("futures_daily")` 未配置/已配置断言、`delete_data_source` 真实清理 `preferences.json` 期货字段断言。
3. `frontend/src/lib/provider-routing.test.ts`：新增跨市场套用互不覆盖断言。
4. 复跑 `pytest`、`ruff check`、`vitest`、`pnpm build`、`git diff --check`。

## 5. F2 衔接备注（非 F1 范围）
- `DataSources.tsx:50-58`（`DATASET_LABEL`）与 `616-624`（`effProvider`）在 F2 开放期货分组 UI 时需同步补齐 4 个期货字段。

---

## 6. R2 逐项复核关闭记录

| 编号 | 级别 | 状态 | R2 核验依据（最新源码与回归测试） |
| --- | --- | --- | --- |
| **P1-1** | P1 | ✅ 已关闭 | `frontend/src/pages/Onboarding.tsx:709, 734` 已过滤 `market !== 'futures'`。 |
| **P1-2** | P1 | ✅ 已关闭 | `frontend/src/lib/provider-routing.ts` 拆分 `EQUITY_DEFAULT_ROUTING` / `FUTURES_DEFAULT_ROUTING`，`buildProviderRouting` 按目标市场返回部分更新；`DataSources.tsx:301, 305, 662` 仅重置权益默认；`provider-routing.test.ts` 已补齐跨市场隔离断言。 |
| **P1-3** | P1 | ✅ 已关闭 | `backend/app/repository.py:3276-3277, 3308-3309, 3340-3351` 增加非空分区键 fail-closed 与 UTC→`Asia/Shanghai` naive 换算；`test_futures_repository.py` 已补测 UTC 换算、null 拒写与冷启动单文件视图。 |
| **P1-4** | P1 | ✅ 已关闭 | `backend/app/api/settings.py:883-902, 962-981` 改为按原始落盘 `preferences.load()` 与归一化源名比对清理全部 11 项路由；`test_capability_matrix.py` 已补测 `delete_data_source` 与 `capability_gate`。 |
| **P2-1** | P2 | ✅ 已关闭 | `backend/app/repository.py:3227-3229, 3253-3255` 单文件缓存赋值移入 `_write_lock` 内。 |
| **P2-2** | P2 | ✅ 已关闭 | `backend/app/futures/symbols.py:193-196` 拒绝 `SHFE.rb888` / `CZCE.MA999` 伪交割合约并补测。 |
| **P2-3** | P2 | ✅ 已关闭 | `backend/app/futures/specs.py:156-167` 覆盖字典键大小写/郑商所 3 位归一并补测。 |
| **P2-4** | P2 | ✅ 已关闭 | `frontend/src/pages/settings/DataSources.tsx:1071` `PluginDetail` 过滤 `cap.market !== 'futures' || declared.has(cap.id)`。 |
