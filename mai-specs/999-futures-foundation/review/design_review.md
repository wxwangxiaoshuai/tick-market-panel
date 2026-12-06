# F1 技术方案评审报告（999-futures-foundation）

> 评审对象：[TECH_DESIGN.md](../design/TECH_DESIGN.md) | 需求基准：[CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) | 代码基线：`main@51f09291` | 评审轮次：R1 → 已按结论修订

## 一、总体结论

- **R1 结论**：**需要修改**（发现 2 项 P0 阻断、3 项 P1 重要、2 项 P2 建议，以及 2 处 MVP 减法机会）
- **修订复核结论**：**通过**（全部 P0/P1/P2 与减法项均已逐条合入 [TECH_DESIGN.md](../design/TECH_DESIGN.md)，无遗留阻断项，可进入实施）

---

## 二、发现清单与处置记录

### P0（阻断）

1. **[P0-1] 前端能力矩阵消费方存在多处漏网，将导致编译失败、运行时崩溃或纯 A 股设置页露出 4 张不可用期货卡**
   - **证据**：
     - `frontend/src/lib/api.ts:2300-2335`：真实类型名为 `ProviderField` / `Preferences` / `CapabilityRoute`（不存在 `DataProvidersConfig`）。
     - `frontend/src/lib/provider-routing.ts:4-12, 33-37`：`DEFAULT_ROUTING: Record<ProviderField, string>` 必须补齐 4 个期货字段默认 `''`，且 `buildProviderRouting` 不可在套用纯 A 股源时清空期货路由。
     - `frontend/src/pages/settings/DataSources.tsx:123-131, 312-368, 551-560, 775-776, 1212`：`TickFlowDetail` 与 `CapabilityChips` 需过滤 `cap.tf_tier != null`（否则 `tierBaseName(null)` 抛 `TypeError`）；`CapabilityRoutingSection` 在 F1 需过滤 `cap.market !== 'futures'`（留待 F2 建期货分组 UI）；`displayOfName` 需对 `''` 返回 `'未配置'`。
     - `frontend/src/custom/source-packages/extension.tsx:151`：`cap.default === ''` 时需回退 `'未配置'`。
   - **处置状态**：✅ 已合入 `TECH_DESIGN.md`（2.3.6、T4）。

2. **[P0-2] `repository.py` 的 `_optimistic_upsert_partition` 与 `EnrichedPublication` 现状不兼容期货分钟线与 `asset_type="futures"`**
   - **证据**：
     - `backend/app/repository.py:2934-2937`：`_optimistic_upsert_partition` 硬编码 `subset=["symbol", "date"]` 与 `.sort(["symbol", "date"])`，期货分钟线主键为 `["symbol", "datetime"]`。
     - `backend/app/enriched_generation.py:208, 454` 与 `tivelo_data.legacy.repository_state.assert_usable` 仅面向 `stock/etf`，F1 尚无期货世代号消费者。
   - **处置状态**：✅ 已合入 `TECH_DESIGN.md`（`_optimistic_upsert_partition` 新增 `key_cols: Sequence[str] = ("symbol", "date")`；`save_futures_enriched` 在 F1 做减法采用 `publication=None` 原子分区写，世代号集成延后至 F3）。

### P1（重要）

3. **[P1-1] `has_night_session_on` 法定节假日判据漏判周中单日休市**
   - **证据**：原方案 `delta > timedelta(days=3)` 无法识别周三单日休市（周二→周四间隔仅 2 天）。
   - **处置状态**：✅ 已改为 `expected_gap = 3 if calendar_date.weekday() == 4 else 1`，`(next_td - calendar_date).days > expected_gap` 即判定无夜盘。

4. **[P1-2] 标的代码映射与换月复权边界契约缺口**
   - **证据**：`to_akshare_symbol` 未定义 `999` 指数及郑商所位数；`detect_rollover_events` 未过滤非本品种或 `888/999` 行且未明确 `confirm_days` 不回溯未来；`apply_rollover_adjustment` 未写明多段换月倒序累积公式。
   - **处置状态**：✅ 已在 `TECH_DESIGN.md` 2.3.1 与 2.3.4 补全精确规则与防未来函数不变量。

5. **[P1-3] `repository.py` 期货分钟线读路径、DuckDB 单文件视图与 `api/settings.py` 漏改点**
   - **证据**：
     - `repository.py:1911, 1938` 现有 `get_minute` 按 `datetime.dt.date() == trade_date` 过滤会丢弃期货夜盘；`_maybe_adjust_minute` 会误走股票复权。
     - `parquet.py:65` `parquet_glob` 固定拼 `/**/*.parquet`，不能用于单文件 `data/futures_instruments.parquet` 与 `data/futures_rollover.parquet`。
     - `api/settings.py:645-664` `get_preferences()` 需同步返回 4 个期货 provider 字段。
   - **处置状态**：✅ 已在 `TECH_DESIGN.md` 2.3.5 与 2.3.6 补齐 `get_futures_minute` / `get_futures_minute_range`、单文件视图直挂路径、`get_preferences()` 返回字段。

### P2（建议）

6. **[P2-1]** `scan_futures_*_parquet` 统一带 `cast_options=pl.ScanCastOptions(integer_cast="allow-float")`；单文件原子写失败时 `try/except` 清理 `.tmp`。✅ 已采纳。
7. **[P2-2]** `api/settings.py:871-878, 938-947` 卸载/删除数据源时顺手将失效期货偏好重置为 `""`。✅ 已采纳。
   - 后续衔接备注（归 F2）：`backend/app/data_providers/custom/packages.py:32, 211` 外部插件包数据集白名单需在 F2 扩展。

---

## 三、减法检查结论

- ✅ 延后 `kline_futures_daily_enriched` 的 `EnrichedPublication` 世代号集成至 F3（F1 零消费者，改为 `publication=None` 原子分区写）。
- ✅ 简化 `sessions.py` 交易日历默认实现：提供可注入 `trading_days` / `is_trading_day_fn` + 默认工作日兜底，不耦合外部 `tivelo_market_cn` 内部预设函数。
