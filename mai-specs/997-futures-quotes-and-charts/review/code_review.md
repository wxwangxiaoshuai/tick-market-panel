# 代码评审报告 — 997: 期货夜盘实时行情、指标流水线与看盘视图

> Feature：997-futures-quotes-and-charts | 评审日期：2026-12-06 | 比较基线：`feat/futures-support` @ `74568078` + 当前工作区（29 个已修改文件 + 9 个新增源码/测试文件） | 需求依据：[spec/PRD.md](../spec/PRD.md) · [design/TECH_DESIGN.md](../design/TECH_DESIGN.md)

[返回需求简报](../BRIEF.md) · [查看技术方案](../design/TECH_DESIGN.md)

---

## 1. 总体结论

**最新评审结论（二轮复评，2026-12-06）：有条件合并（代码侧零阻断）**

首轮提出的 **1 项 P0 阻断缺陷、2 项 P1 阻断缺陷、3 项 P2 建议** 均已在源码与回归单测中逐项闭环并复验通过，未发现新的架构、金融口径、缓存或 A 股回归阻塞项。唯一保留的合并/验收前置条件为真实运行环境下的浏览器视觉与交互核验（`AC-05`、`AC-07`、`AC-08` 在 1440px / 390px 下的页面实测）。

### 二轮复评逐项核验表

| 编号 | 级别 | 首轮问题摘要 | 复核源码与测试证据 | 核验状态 |
| --- | --- | --- | --- | --- |
| **P0-1** | P0 | `_default_resolve_provider` 错误从 `capabilities` 导入并传错参数，导致生产环境永久 `unavailable` | `backend/app/services/futures_quote_worker.py:132-146` 改为 `custom_sources.provider_has_dataset(provider_name, "futures_realtime")` + `custom_sources.get_provider(provider_name)`（仅捕获 `(ValueError, KeyError)`）；`test_futures_quote_worker.py::test_default_resolve_provider_uses_custom_registry` 实测通过 | **已闭环** |
| **P1-1** | P1 | `_get_futures_minute` 返回 `limit_pct/limit_up_price/limit_down_price`，导致前端分时涨跌停线静默回退 A 股 ±10% | `backend/app/api/kline.py:2491-2497` 修正为 `rate/limit_up/limit_down/no_limit/source` 对齐 `getLimitPrices` 契约；`test_futures_quotes_api.py` 增补精确键与数值断言通过 | **已闭环** |
| **P1-2** | P1 | 期货「分时」Tab 卸载 `StockPanel` 导致 `useQuoteSubscription` 租约与 SSE 分时刷新丢失 | `frontend/src/components/StockIntradayChart.tsx` 对期货实时场景（`isFutures && !date`）挂载 `useQuoteSubscription(symbol, isFutures && !date)`，`useQuoteSubscription.test.tsx` / `quote-focus.test.ts` 与 `pnpm build` 通过 | **已闭环** |
| **P2-1** | P2 | `GET /api/futures/quotes` 热路径读取全历史 `kline_futures_daily_enriched` | `backend/app/api/futures.py` 优先限定 `start_date=active_td - timedelta(days=30)`（空窗时回退全表以兼容离线老样本） | **已闭环** |
| **P2-2** | P2 | SSE `futures_quotes_updated` 缺字符串 `revision` 字段导致前端去重失效 | `backend/app/api/intraday.py` 同时下发 `"revision": f"{qs._stream_id}:{rev}"` 与 `"rev"` | **已闭环** |
| **P2-3** | P2 | 期货日 K 即时计算 MA60/BOLL20 无预热前缀 | `backend/app/api/kline.py` `_get_futures_daily` 向前扩展 90 自然日计算指标后再裁回 `[start, effective_end]` | **已闭环** |

---

## 2. 范围与证据（二轮复验实跑记录）

- **比较对象**：`HEAD = 74568078`（`feat/futures-support`），审查范围为全部工作区修改（29 files）与 9 个新增源码/测试文件。
- **已执行命令与结果**：
  - `uv run pytest tests/test_futures*.py tests/test_quote_demand*.py tests/test_watchlist*.py tests/test_kline*.py tests/test_quote_service*.py tests/test_preferences*.py -q` → **390 passed, 1 xfailed** (9.50s)
  - `uv run ruff check`（全部新增与期货文件）→ **All checks passed!**
  - `pnpm build` (`tsc -b && vite build`) → **built in 6.63s，0 错误**
  - `pnpm vitest run src/lib/futures-intraday.test.ts src/lib/useQuoteSubscription.test.tsx src/lib/quote-focus.test.ts` → **3 files, 12 passed**
  - `git diff --check` → **退出码 0**

---

## 3. 待验证事项（非代码阻断，交付前确认）

| 事项 | 归类 | 验证动作与完成条件 | 当前状态 |
|---|---|---|---|
| 真实浏览器 UI 与响应式验收（`AC-05` / `AC-07` / `AC-08`） | 业务验收缺口 | 在运行环境中验证 1440px 与 390px 下期货列表、夜盘/日盘分界虚线与乘数均价线、OI 双轴副图、`888` 复权切换/无换月回退提示及距到期 ≤ 15 天高亮 | 未执行 |
| 业务测试计划（`test/TEST_PLAN.md`） | 流程缺口 | 当前 Feature 尚无 `TEST_PLAN.md`，可按需安排 `my-create-test-plan` 补齐端到端业务验收用例 | 未建立 |

---

## 4. 首轮评审历史记录（2026-12-06，结论：修改后重新审查 → 已全部闭环）

首轮审查发现的 P0-1（`_default_resolve_provider` 导入错误路径与参数）、P1-1（`_get_futures_minute` `price_limit` 键名错位）、P1-2（期货分时 Tab 卸载导致焦点租约丢失）及 3 项 P2 建议均已在二轮复评中验证修复并闭环，原始证据与修复链路见上方核验表。
