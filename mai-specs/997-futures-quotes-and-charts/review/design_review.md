# 技术方案评审报告 — 997: 期货夜盘实时行情、指标流水线与看盘视图

> Feature：997-futures-quotes-and-charts | 评审基线：`feat/futures-support` @ `74568078` | 被审方案：[TECH_DESIGN.md](../design/TECH_DESIGN.md) · [CODE_DESIGN.md](../design/CODE_DESIGN.md) | 需求依据：[PRD.md](../spec/PRD.md) | 评审日期：2026-12-06

[返回需求简报](../BRIEF.md) · [查看技术方案](../design/TECH_DESIGN.md)

---

## 1. 总体结论

**最新评审结论（二轮复评，2026-12-06）：通过**

首轮（2026-12-06）提出的 **3 项 P0 阻断缺陷、4 项 P1 重要缺陷、2 项 P2 建议** 均已在修订后的 [PRD.md](../spec/PRD.md)（v3）、[TECH_DESIGN.md](../design/TECH_DESIGN.md)、[CODE_DESIGN.md](../design/CODE_DESIGN.md) 与 [TECH_DESIGN.html](../design/TECH_DESIGN.html) 中全部闭环，核心不变量与真实源码契约对齐，未引入新的架构或逻辑缺陷，具备进入 T1–T8 编码实施的条件。

### 二轮复评逐项核验表

| 编号 | 级别 | 首轮问题摘要 | 复核证据位置 | 核验状态 |
| --- | --- | --- | --- | --- |
| **P0-1** | P0 | `sessions.py` 有界 `trading_days` 集合在夜盘查次日抛 `ValueError`、`resolve_active_trading_date` 吞异常错退昨日 | `TECH_DESIGN.md` 2.3.1 / T1；`CODE_DESIGN.md#1.1`（新增 `build_unbounded_trading_day_fn`，统一传 `is_trading_day_fn=`，显式判断白天非交易日才向前回退） | **已闭环** |
| **P0-2** | P0 | 前端分时三连阻断：弹窗分时 Tab 走 `StockMultiDayIntradayChart`、`StockIntradayChart` 空日期 `return null`、`minuteRefetchInterval` 夜盘首帧停表 | `TECH_DESIGN.md` 2.3.4 / T5 / T7（期货分时 Tab 直出单日 `StockIntradayChart(echarts, date=null)` 并隐藏多日切换器；放行 `date == null`；`minuteRefetchInterval` 跳过 A 股 `15:00/15:30` 停表规则） | **已闭环** |
| **P0-3** | P0 | `EChartsCandlestick` 单 Y 轴 `yAxisIdx = i + 1` 硬编码导致双轴 OI 副图轴错位 | `TECH_DESIGN.md` 2.3.4；`CODE_DESIGN.md#4.2`（`SubChartDef` 新增可选 `rightYAxisConfig`，副图循环改为 `yAxes.length` 动态分配，系列经 `yAxisSlot` 绑定并在推送前剥离） | **已闭环** |
| **P1-1** | P1 | `AC-02` 断言 `10:20` 全局挂起与中金所 `09:30–11:30` 连续交易规则冲突 | `PRD.md` `AC-02` 及变更记录；`TECH_DESIGN.md` 2.1.2 / T1；`CODE_DESIGN.md#1.1`（`10:20` 仅拉取 `IF888.CFFEX` 并过滤商品期货，`12:00` 与 `03:00` 全局挂起） | **已闭环** |
| **P1-2** | P1 | `/api/kline/daily`、`/daily/latest` 与 `useQuoteStream` 夜盘跨日截断 + `futures_quotes_updated` 受 A 股 `enabledRef` 门控 | `TECH_DESIGN.md` 2.1.3 / 2.3.4 / T5（后端按 `max(end, active_trading_date)` 与 `active_trading_date` 匹配；`futures_quotes_updated` 不受 `enabledRef.current` 门控，放行夜盘尾部合并，A 股 `quotes_updated` 排除 `isFuturesSymbol`） | **已闭环** |
| **P1-3** | P1 | `FUTURES_ENRICHED_STORAGE_SCHEMA` 无 MA/MACD/RSI/KDJ/BOLL 列与复权口径 | `TECH_DESIGN.md` 2.1.3（在 `apply_rollover_adjustment` 之后即时计算单合约技术指标，避免复权价与指标/未复权 `pre_settlement` 跨口径混算） | **已闭环** |
| **P1-4** | P1 | `PUT /api/settings/preferences/futures-realtime` 缺少管理权限守卫 | `TECH_DESIGN.md` 2.1.3 / T1（明确挂载 `dependencies=_MANAGE`） | **已闭环** |
| **P2-1** | P2 | `pricePrecisionFromTick` 接入 `EChartsIntraday` / `EChartsCandlestick` | `TECH_DESIGN.md` 2.3.4；`CODE_DESIGN.md#4.2`（新增可选 `priceTick` prop 优先按 tick 精度格式化） | **已闭环** |
| **P2-2** | P2 | 服务端 `resolve_trading_date(now_bj)` 为权威 `trading_date` | `TECH_DESIGN.md` 2.3.1；`CODE_DESIGN.md#2`（仅当供应商返回 `trading_date >= default_td` 才采信） | **已闭环** |

---

### 首轮评审历史记录（2026-12-06，结论：需要修改 → 已全部闭环）

**总体评价与已核验项**：
- 方案整体架构边界清晰，符合 MVP 原则：拆分独立 `FuturesQuoteWorker` 隔离 2373 行的 `quote_service.py`、复用 `QuoteDemand` 租约与 `/api/intraday/stream` 单 SSE 连接、通过独立事件 `futures_quotes_updated` 防止误刷 A 股缓存、期货看盘走 `renderer="echarts"` 保护 A 股 Lightweight 链路均合理且无过度设计。
- 已对照源码核验两项潜在顾虑**不存在缺陷**：
  1. `backend/app/repository.py:3444` 的 `save_futures_enriched` 底层走 `_write_daily_partition` → `_optimistic_upsert_partition`（`L3066-3071`），本身已是按 `(symbol, date)` 的 merge-upsert，不会覆盖同日分区内其他已有合约；
  2. `frontend/src/lib/useQuoteStream.ts:108, 156` 始终建立 `/api/intraday/stream` 连接，不会因关闭 A 股实时开关而断连。
- 但逐链路核对真实源码后，发现 **3 项实现即会触发的 P0 阻断问题**（夜盘交易日历越界崩溃、前端分时夜盘撕裂/空屏/首帧停表、`EChartsCandlestick` 单 Y 轴索引硬编码冲突）及 **4 项 P1 重要问题**（含 `PRD.md` 中 `AC-02` 的 `10:20` 中金所时段口径冲突），必须修订方案并复核后再进入编码实施。

---

## 2. 分级评审发现

### P0（阻断：必须修正并复评后再进入实施）

#### [P0-1] `sessions.py` 有界 `trading_days` 校验会在每个夜盘抛 `ValueError`，导致轮询崩溃与分时错日

- **证据**：
  - `backend/app/futures/sessions.py:103-118`：`_build_trading_day_checker` 传入 `trading_days` 集合时，查询 `d < min_day or d > max_day` 直接抛出 `ValueError`（fail-closed）。
  - `backend/app/futures/sessions.py:161-162, 193`：`resolve_trading_date`（`t >= 18:00`）与 `has_night_session_on` 均调用 `next_trading_day(d)` 查询 `d + 1` 及之后日期。
  - `TECH_DESIGN.md:167`、`CODE_DESIGN.md:47, 53, 74, 98, 220-221, 268` 计划直接将 `repo.get_trading_dates()` 集合作为 `trading_days=` 传入。
- **触发条件与影响**：`repo.get_trading_dates()` 来自历史已落盘日 K，最大日期最多等于今天（如周五）。在**任意交易日夜盘**调用 `next_trading_day(周五)` 访问周六 `> max_day` 即抛 `ValueError`：
  1. `FuturesQuoteWorker._poll_once` 在 `active_profiles_at` 处未捕获该异常，导致夜盘轮询失败；
  2. `CODE_DESIGN.md:97-105` 的 `resolve_active_trading_date` 用 `except ValueError:` 吞掉异常并向前回退，将周五 21:30 夜盘**错误回退至周五日盘**，直接违背 `BR-01` / `AC-04`。
- **可执行修正**：
  1. 复用/抽离无界判定器 `is_trading_day_fn`（参考 `offline_import._build_calendar_checker`：已知日历范围内查表，超过 `max_day` 时回退 `d.weekday() < 5`），向 `sessions.py` 全部函数统一传 `is_trading_day_fn=` 而非有界 `trading_days=`；
  2. `resolve_active_trading_date` 移除宽泛 `except ValueError`，显式判断 `06:00 <= t < 18:00 and not checker(d)` 才向前回退最近交易日。

#### [P0-2] 前端分时链路存在三处阻断：分时 Tab 走多日自然日切分、`StockIntradayChart` 空日期返回 `null`、夜盘轮询首帧停表

- **证据**：
  1. `frontend/src/components/StockPreviewDialogContent.tsx:587-612`：`view === 'intraday'` 当前渲染 `<StockMultiDayIntradayChart renderer="lightweight" ... />`，后端 `/api/kline/minute-range`（`backend/app/api/kline.py:1151-1153`）按 `datetime.dt.date()` 自然日分组，会把夜盘 `21:00–23:59` 与次日凌晨 `00:00–02:30` 撕裂到两个日期；
  2. `frontend/src/components/StockPanel.tsx:187-189` 与 `frontend/src/components/StockIntradayChart.tsx:55, 93`：`StockPanel` 默认把日 K 末行日期传给分时图（夜盘刚开盘无次日日 K 时会误传周五）；而 `StockIntradayChart` 硬编码 `enabled: !!symbol && !!date` 与 `if (!symbol || !date) return null`，按 `TECH_DESIGN.md:206` 传 `date={null}` 会直接空屏且不发请求；
  3. `frontend/src/lib/kline.ts:124-135`：`minuteRefetchInterval` 判断 `(d.rows ?? []).some(r => rowMinute(r) >= '15:00') && cnNowHHMM() >= '15:30'` 即 `return false`。夜盘 `21:05` 两条件同时为 `true`，首帧到达即永久停表。
- **可执行修正**：
  1. `StockPreviewDialogContent.tsx` 在 `isFutures && view === 'intraday'` 时隐藏多日周期选择器，直接渲染单日 `<StockIntradayChart renderer="echarts" assetType="futures" date={null} ... />`；
  2. `StockIntradayChart.tsx` 在 `assetType === 'futures'` 时放行 `date == null`（`enabled: !!symbol`、不提前 `return null`，以接口返回的 `trading_date` 展示），`StockPanel.tsx` 在未手动点选历史 K 线时对期货传 `date={null}`；
  3. `frontend/src/lib/kline.ts` 的 `minuteRefetchInterval` 对 `d.asset_type === 'futures'` 跳过 A 股 `15:00/15:30` 停表规则（仅在查看历史日期 `date < active_trading_date` 时停表）。

#### [P0-3] `EChartsCandlestick` 副图硬编码单 Y 轴（`yAxisIdx = i + 1`），与双轴 OI 副图设计冲突

- **证据**：
  - `frontend/src/components/EChartsCandlestick.tsx:17-28`：`SubChartDef` 仅有单轴 `yAxisConfig` 与 `buildSeries(data, context)`，不存在 `CODE_DESIGN.md:567` 中的四参 `build(...)` 签名；
  - `frontend/src/components/EChartsCandlestick.tsx:669-713`：循环内硬编码 `const yAxisIdx = i + 1` 并强制覆盖每条副图系列的 `yAxisIndex: yAxisIdx`。
- **触发条件与影响**：若 `oi` 副图需要左轴持仓量折线 + 右轴日增仓柱，原循环会强行把两条系列压在同一轴上（数量级差 10–100 倍），且同时开启「持仓量 + 成交量/MACD」时后续副图 `yAxisIdx` 全部错位。
- **可执行修正**：改造 `EChartsCandlestick.tsx:669-713` 改用 `const leftYAxisIdx = yAxes.length` 动态分配；`SubChartDef` 增加可选 `rightYAxisConfig?: Record<string, any>`，存在时追加右轴并记录 `rightYAxisIdx`，系列通过可选标记 `yAxisSlot?: 'left' | 'right'` 绑定轴索引（渲染前剥离该字段），现有 `vol/macd/rsi/kdj` 零改动。

---

### P1（重要：须在方案与 PRD 中修正后进入实施）

#### [P1-1] `PRD.md` `AC-02`（`10:20` 全局挂起）与 `sessions.py` 中金所真实交易时段冲突

- **证据**：`backend/app/futures/sessions.py:67-74` 定义 `CFFEX_EQUITY` / `CFFEX_BOND` 上午连续交易 `09:30–11:30`（无 `10:15–10:30` 节间休盘）；`PRD.md:237-239`（`AC-02`）Given 包含 `IF888.CFFEX` 却断言 `10:20` 挂起不拉取。
- **影响**：真实金融规则与验收标准冲突，导致实现与测试无法同时满足。
- **可执行修正**：需负责人确认并修订 `PRD.md` `AC-02`：`10:20` 时仅拉取 `IF888.CFFEX`（过滤掉商品期货 `RB/CU/AU`），全市场挂起（`closed`）改以 `12:00`（全市场午休）与 `03:00` 验证。

#### [P1-2] `/api/kline/daily`、`_latest_live_candle` 与 `useQuoteStream` 在夜盘存在跨日截断与 SSE 开关耦合

- **证据**：
  1. `backend/app/api/kline.py:501, 556, 641`：`/daily` 默认 `end = cn_today()`，`_latest_live_candle` 校验 `enriched_date != cn_today()` 即返回 `None`，周五 21:30 夜盘的下周一交易日行会被截断丢弃；
  2. `frontend/src/lib/useQuoteStream.ts:172-219` & `Layout.tsx:540, 562`：`enabledRef.current` 仅绑定 A 股开关；`L211` 判断 `latestDate > end`（下周一 > 周五 `cnToday()`）会跳过尾部原位更新；A 股 `quotes_updated` 遍历 `focusSymbols()` 未排除期货代码。
- **可执行修正**：
  1. `kline.py` 期货分支：未传 `end_date` 或 `end >= cn_today()` 时自动扩展查询右界至 `max(end, active_trading_date)`；`_latest_live_candle` 对期货校验 `enriched_date == active_trading_date`；
  2. `useQuoteStream.ts`：`futures_quotes_updated` 不受 A 股 `enabledRef.current` 门控；期货焦点尾部合并放行 `end >= cnToday()` 时的夜盘次日行；A 股 `quotes_updated` 过滤 `!isFuturesSymbol(sym)`。

#### [P1-3] `FUTURES_ENRICHED_STORAGE_SCHEMA` 不含 MA/MACD/RSI/KDJ/BOLL，需明确期货日 K 指标计算时机

- **证据**：`backend/app/parquet.py:81-100` 无技术指标列；`frontend/src/components/StockDailyKChart.tsx:150, 208-225` 默认 `showMA=true` 并提供 `MACD/RSI/KDJ/BOLL` 副图按钮。
- **影响**：若 `/api/kline/daily` 直接返回存储列，期货主图无均线、切技术副图为空；若复权前计算均线，切 `back_diff/back_ratio` 后均线失真。
- **可执行修正**：在 `/api/kline/daily` 期货分支于 `apply_rollover_adjustment` **之后**，对单合约（120–500 行，耗时 < 2ms）即时计算 `MA5/10/20/60` 与 `MACD/RSI/KDJ/BOLL`，不改存储 Schema 且保证复权口径一致；同时避免对复权后历史行拿复权 `close` 与未复权 `pre_settlement` 做跨口径计算。

#### [P1-4] `PUT /api/settings/preferences/futures-realtime` 缺少管理权限守卫声明

- **证据**：`backend/app/api/settings.py:33` 与 `backend/app/api/futures.py:28` 写配置端点统一挂载 `dependencies=_MANAGE`（`Depends(require_management)`），`TECH_DESIGN.md:133` 未标注。
- **可执行修正**：在 `TECH_DESIGN.md` 接口契约与实施任务 T1 中明确挂载 `dependencies=_MANAGE`。

---

### P2（建议：收益明确的小幅改进）

1. **[P2-1] 期货价格精度接入 `EChartsIntraday` 与 `EChartsCandlestick`**：当前两组件（`EChartsIntraday.tsx:44`、`EChartsCandlestick.tsx:778`）仅调用 `pricePrecision(assetType)`（返回 `2 | 3`），会导致螺纹钢（`tick=1`）多小数位、国债期货（`tick=0.005`）截断精度。建议新增可选 `priceTick` prop，优先使用 `pricePrecisionFromTick(priceTick)`。
2. **[P2-2] 夜盘 `trading_date` 以服务端 `resolve_trading_date(now_bj)` 为权威**：`CODE_DESIGN.md:199` 优先采信 `record.get("trading_date")` 存在第三方源夜盘误填自然日污染周五日 K 的风险，建议实时轮询热路径统一以服务端 `resolve_trading_date(now_bj, is_trading_day_fn=...)` 为准（或仅当 `record["trading_date"] >= default_td` 时采信）。

---

## 3. 范围裁剪与测试缺口

- **本次必须补齐**：上述 `P0-1 ~ P0-3`、`P1-1 ~ P1-4`（其中 `P1-1` 涉及修正 `PRD.md` `AC-02` 验收口径，需负责人确认）。
- **保持现状（无过度设计）**：`FuturesQuoteWorker` 独立模块、复用 `QuoteDemand` 租约与单 SSE 连接、`watchlist.parquet` 增量加 `asset_type`、期货走 `renderer="echarts"`、`save_futures_enriched` 复用现有 merge-upsert。
- **业务测试缺口**：当前 Feature 尚未建立 `tests/TEST_PLAN.md`。本次存在夜盘跨日写盘与前端分时首帧刷新、关闭 A 股开关仅开期货 SSE 刷新、主连复权与 OI 双轴副图切换等关键端到端链路，建议在方案修订复评通过后由编排者安排 `my-create-test-plan` 补齐端到端与 UI 验收用例。
