# 设计评审报告：期货双向今昨仓与逐日盯市账务内核（F5）

> Feature：`995-futures-margin-accounting` | 评审对象：[TECH_DESIGN.md](../design/TECH_DESIGN.md) | 需求真源：[PRD.md](../spec/PRD.md)（2026-12-06 定稿） | 代码基线：`feat/futures-support @ 882d13a1` | 首轮评审：2026-12-06 | 第二轮复评：2026-12-06

[返回需求简报](../BRIEF.md)

## 1. 总体评审结论

- **当前结论（第二轮复评）**：**通过（建议进入编码实施）**
- **复评依据**：首轮提出的 **3 项 P0、5 项 P1、1 项 P2 已全部在 [TECH_DESIGN.md](../design/TECH_DESIGN.md) 正文、代码骨架及 T4 单测任务中逐项落实并复核通过**，未引入新的逻辑冲突、边界漏洞或 PRD 口径偏差。
- **架构与 MVP 合理性**：单模块纯计算内核 `backend/app/futures/accounting.py` 边界清晰、无过度设计、零磁盘/网络 I/O 与隐式时钟；双口径盈亏与权益守恒恒等式经数学核验严密成立；与既有 `specs.py` / `symbols.py` 契约一致。
- **首轮评审历史**：首轮结论为 `需要修改`（识别出 3 项 P0 阻断缺陷、5 项 P1 契约缺口与 1 项 P2 加固项），均已在第二轮完成复核关闭（见第 5 节）。

## 2. 审查范围与核验基线

- **已核验文档与源码**：
  - [PRD.md](../spec/PRD.md)（FR-01 ~ FR-08、BR-01 ~ BR-10、NFR-01 ~ NFR-03、AC-01 ~ AC-13）
  - [TECH_DESIGN.md](../design/TECH_DESIGN.md)（数据结构、公开 API、核心公式、供评审代码骨架与任务分解）
  - [specs.py](../../../backend/app/futures/specs.py)（`FuturesInstrument` 字段与 `FeeType` 定义）
  - [symbols.py](../../../backend/app/futures/symbols.py)（`normalize_futures_symbol` 与 `expand_czce_yymm` 时钟边界）
- **未覆盖范围**：本阶段为实现前设计评审，不涉及实际运行态性能压测（`< 0.1ms` 基准留待实现期 T4 单测实证）。

## 3. 分级发现清单

### P0（阻断：必须在实现前修正）

#### P0-1：`settle_day` 缺少跨日未结算上界守卫，允许静默跳过当日结算
- **证据**：[TECH_DESIGN.md §2.2.4](../design/TECH_DESIGN.md) 与代码骨架 `_settle_day_sketch` 仅校验 `trade_date <= last_settled_date` 与 `trade_date < current_trade_date`，未拦截 `trade_date > current_trade_date`。
- **触发条件**：Day1 结算后，Day2 开多 1 手（`current_trade_date=Day2, today_qty=1`）。调用方漏调 `settle_day(Day2)`，直接在 Day3 盘后调用 `settle_day(Day3, ...)`。
- **实际影响**：绕过 `apply_order` 的 `UNSETTLED_PRIOR_DAY` 守卫形成逻辑后门；Day2 的未结转今仓与当日盈亏被静默按 Day3 结算，且 `DailySettlementResult.trade_date` 错误归属为 Day3，破坏多日逐日盯市与风控审计链路。
- **可执行动作**：在 `settle_day` 阶段 0 增加守卫——当 `current_trade_date is not None and trade_date > current_trade_date`（且存在未结转今仓/盈亏/手续费，或直接严格要求 `trade_date == current_trade_date`）时抛出 `ValueError`。（注：当日无成交时 `current_trade_date is None`，仍可按任意 `trade_date > last_settled_date` 正常结算。）

#### P0-2：`plan_force_liquidation` 在 `allow_stale_mark=True` 时，循环内重算回退价会导致模拟市价跳变
- **证据**：[TECH_DESIGN.md §2.2.2](../design/TECH_DESIGN.md)（`allow_stale_mark=True` 优先取非空 `prev_settlement`，无昨仓时取 `today_open_avg`）+ `_plan_force_liquidation_sketch`（`while sim.positions:` 每轮迭代均重新调用 `sim.snapshot(..., allow_stale_mark=allow_stale_mark)`）。
- **触发条件**：合约 A 持多头昨仓 1 手（`prev_settlement=3500`）+ 今仓 1 手（`today_open_avg=3600`），调用 `plan_force_liquidation(..., allow_stale_mark=True)` 且 `mark_prices` 缺失合约 A。第 1 步优先平昨 1 手后 `yd_qty=0, prev_settlement=None`，第 2 步重算 `sim.snapshot()` 时合约 A 市价瞬间从 `3500` 跳变为 `3600`。
- **实际影响**：同一时刻强平模拟中市价非物理跳变，导致后续手数的 `estimated_price`、保证金、浮盈和 `projected_risk_ratio` 全部失真，可能误判已达标而提前终止强平。
- **可执行动作**：在 `plan_force_liquidation` 进入 `while` 循环前，先由首次 `snapshot()` 冻结全部持仓合约的有效盯市价 `resolved_marks = {p.symbol: p.mark_price for p in snap.positions}`，循环内统一传入 `mark_prices=resolved_marks, allow_stale_mark=False`。

#### P0-3：`plan_force_liquidation` 在 `slippage_ticks > 0` 时漏检 `spec.price_tick` 且未处理 `fill_price <= 0`
- **证据**：[TECH_DESIGN.md §2.2.3](../design/TECH_DESIGN.md) 强平入口仅校验 `effective_target` 与 `slippage_ticks >= 0`；而 `_align_fill_price` 遇到 `price_tick is None` 时会直接忽略滑点返回 `float(raw_price)`，且在 `aligned <= 0` 时返回 `None`。
- **触发条件**：
  1. 持仓合约 `spec.price_tick=None`，调用 `plan_force_liquidation(..., slippage_ticks=2)` → 静默退化为 0 滑点，违反 [PRD BR-07](../spec/PRD.md)。
  2. 极端低价行情下 `mark_price=1.0, price_tick=1.0, slippage_ticks=2`，模拟卖出平多时 `_align_fill_price` 返回 `None` → 引发未处理异常或崩溃。
- **实际影响**：违反核心规格 Fail-Closed 红线，或在极端暴跌行情下强平计算异常中断。
- **可执行动作**：在 `plan_force_liquidation` 入口校验 `slippage_ticks > 0` 时所有持仓合约 `spec.price_tick` 必须非 `None`、有限且 `> 0`（否则抛 `ValueError`）；模拟单手平仓若 `_align_fill_price` 返回 `None`（`fill_price <= 0`），显式抛出 `ValueError`。

---

### P1（重要：实现前需补齐契约）

#### P1-1：`apply_order` 平仓路径须在修改持仓前完成全持仓 `specs`/`mark_prices` 预校验
- **证据**：[TECH_DESIGN.md §2.2.2](../design/TECH_DESIGN.md) 开仓路径通过轻量副本 `trial` 校验不会污染原账户，但平仓路径未明确写前校验顺序。
- **触发条件**：持有合约 A 与合约 B，调用 `apply_order(symbol=B, action="close_long", mark_prices={B: 3500}, allow_stale_mark=False)`（缺失合约 A 市价，对应 AC-12 场景 C）。若先改持仓再调 `self.snapshot()`，抛 `ValueError` 时合约 B 持仓已被扣减。
- **可执行动作**：明确规定 `apply_order` 在修改任何持仓/资金字段**之前**，必须先完成所有当前持仓合约的 `eff_specs`（缺规格拒单 `INVALID_SPEC`）与 `eff_marks`（`allow_stale_mark=False` 缺价抛 `ValueError`）预校验。

#### P1-2：`max_side` 锁仓等手成对平仓的 `projected_risk_ratio` 语义与指令合并边界未定义
- **证据**：[TECH_DESIGN.md §2.2.3](../design/TECH_DESIGN.md) 与 `_plan_force_liquidation_sketch`。
- **触发条件**：`max_side` 下合约 A 持 `long 3, short 1`，先平大边 2 手（`mergeable=True`）后变为 `long 1, short 1` 进入成对平仓（`mergeable=False`）。若合并逻辑未要求“当前步与上一条均标记可合并”，会把成对平仓的第 1 腿错误并入大边指令；同时成对平仓第 1 条执行瞬间 `max_side` 保证金未降反扣手续费，其瞬时风险度可能略升。
- **可执行动作**：在 §2.2.3 明确：（1）仅当当前步 `mergeable=True` 且上一条指令也可合并且 `(symbol, side, action)` 相同时才合并；（2）每条 `ForceCloseInstruction.projected_risk_ratio` 记录该腿执行后的真实模拟风险度，成对平仓第 1 条为中间态、第 2 条为释放后态，调用方须成对执行。

#### P1-3：`allow_stale_mark=True` 在同合约锁仓且均无昨仓时回退 `today_open_avg` 顺序不确定
- **证据**：[TECH_DESIGN.md §2.2.2](../design/TECH_DESIGN.md) 仅写“无昨仓时取非空 `today_open_avg`”，未固定多空顺序。
- **触发条件**：同日先 `open_short` @ `3520`、再 `open_long` @ `3500`（均无昨仓）。按 `positions` 插入顺序回退 `3520`，经 `to_dict()` / `from_dict()` 按 `(symbol, side)` 升序重建后回退 `3500`，违反 AC-11 与 NFR-02 确定性。
- **可执行动作**：固定查找顺序为先 `(sym, "long")` 后 `(sym, "short")`：先取两边非空 `prev_settlement`，均无昨仓时固定优先取 `long.today_open_avg`，否则取 `short.today_open_avg`。

#### P1-4：`OrderExecutionResult.snapshot` 拒单语义与 `apply_net_target` 边界（`target_net_qty=0` 双持顺序、no-op 行为）未明确
- **证据**：[TECH_DESIGN.md §2.1.1 & §2.1.2](../design/TECH_DESIGN.md)。
- **实际影响**：实现时易对纯拒单是否计算快照（`INVALID_SPEC` 时无法计算）、反手部分成功是否返回腿 1 后快照、锁仓清零顺序以及 no-op 是否推进 `current_trade_date` 产生歧义。
- **可执行动作**：明确 3 条契约：（1）无成交拒单 `snapshot=None`，有成交（含反手部分成功）及 no-op 返回最新 `AccountSnapshot`；（2）`target_net_qty == 0` 双持时固定先平 `"long"` 再平 `"short"`；（3）no-op 不更新 `current_trade_date`。

#### P1-5：`apply_fill_event` 异常契约与返回 `FillRecord` 缺失字段填充规则不完整
- **证据**：[TECH_DESIGN.md §2.1.1 & §2.2.5](../design/TECH_DESIGN.md)。
- **实际影响**：`apply_fill_event` 返回 `FillRecord`（无法返回拒单对象），但未明确交易日守卫违规、仓位不足、非法 `spec`/`fill_price`/`commission < 0` 或开仓事件误带非零 `closed_*_qty` 时的异常类型，也未定义 `FillEvent` 缺失的 `raw_price` / `slippage_ticks` / 费用细分字段如何填充。
- **可执行动作**：明确 `apply_fill_event` 对全部上述校验失败统一抛出 `ValueError`；返回的 `FillRecord` 中固定 `raw_price = event.fill_price`、`slippage_ticks = 0`，单腿将 `event.commission` 归入对应费用细分字段、混合平仓时按 `spec` 费率比例拆分（费率均为 0 或无拆分依据时均记 `0.0` 且总手续费仍以 `event.commission` 为准）。

---

### P2（建议：低成本加固）

#### P2-1：外部字典键规范化契约与 `from_dict` 反序列化完整性校验
- **证据**：[TECH_DESIGN.md §2.2.1, §2.2.2, §2.2.5](../design/TECH_DESIGN.md)。
- **可执行动作**：
  1. 声明 `specs` / `mark_prices` / `prices` 映射 key 规范为大写标准合约代码（并在内部查找前对非空 key 做 `.strip().upper()` 兼容大小写，避免 `apply_order` 规范化了 `symbol` 却在外部小写 key 上 miss）。
  2. `from_dict` 明确校验 `schema_version == 1`、无重复 `(symbol, side)` 键、若 `current_trade_date` 与 `last_settled_date` 均非空则 `current_trade_date > last_settled_date`、以及所有数值字段有限（拦截 `NaN`/`Inf`）。

## 4. 减法与测试缺口核查

- **可以删除或延后的设计**：无。方案严格控制在单文件 `accounting.py` 内，无冗余抽象或提前建设。
- **保持现状的部分**：双口径盈亏公式、量纲隔离默认费率、标量 `Decimal` 滑点对齐、两阶段原子结算、只读沙箱强平计划、`replay_events` 跳过保证金复检。
- **业务测试缺口**：无新增独立测试计划需求；但建议在 `TECH_DESIGN.md` 任务 T4 中补充覆盖本次发现的 5 个边界单测（`settle_day` 跨日漏结算抛错、`allow_stale_mark=True` 强平市价冻结、`plan_force_liquidation` 滑点缺 `price_tick` 抛错、平仓缺他合约市价零污染、`apply_net_target(0)` 锁仓先多后空顺序）。

## 5. 第二轮复评记录（2026-12-06）

### 5.1 首轮发现逐项复核

| 编号 | 复核结论 | 最新行号证据（[TECH_DESIGN.md](../design/TECH_DESIGN.md)） |
|---|---|---|
| **P0-1**（`settle_day` 跨日未结算上界守卫） | **已验证解决** | 正文 L130、L325；代码骨架 L532-L533（`current_trade_date is not None and trade_date != current_trade_date` 抛 `ValueError`）；T4 L594 已纳入单测 |
| **P0-2**（`plan_force_liquidation` 冻结 `resolved_marks`） | **已验证解决** | 正文 L311；代码骨架 L485-L494（首次 `init_snap` 冻结 `resolved_marks`，循环内传 `allow_stale_mark=False`）；T4 L594 已纳入单测 |
| **P0-3**（`plan_force_liquidation` 滑点 `price_tick` 与 `fill_price <= 0`） | **已验证解决** | 正文 L310、L313；代码骨架 L478-L482、L515；T4 L594 已纳入单测 |
| **P1-1**（`apply_order` 平仓写前预校验原子性） | **已验证解决** | 正文 L131、L269-L272 明确开平仓均写前预校验全持仓 `eff_specs`/`eff_marks`；T4 L594 已纳入单测 |
| **P1-2**（`max_side` 成对平仓 `projected_risk_ratio` 与合并边界） | **已验证解决** | 正文 L318；代码骨架 L492、L505-L517 明确 `mergeable and last_mergeable` 合并条件与成对中间态/释放态语义 |
| **P1-3**（`allow_stale_mark=True` 锁仓无昨仓确定性回退顺序） | **已验证解决** | 正文 L131、L273 固定先 `(sym, "long")` 后 `(sym, "short")`；T4 L594 已纳入单测 |
| **P1-4**（`OrderExecutionResult.snapshot` 与 `apply_net_target` 边界） | **已验证解决** | 正文 L98、L132 明确无成交拒单 `snapshot=None`、有成交/反手部分成功/no-op 返回最新 `AccountSnapshot`、`target_net_qty==0` 先多后空、no-op 不改 `current_trade_date`；T4 L594 已纳入单测 |
| **P1-5**（`apply_fill_event` 异常契约与 `FillRecord` 缺失字段填充） | **已验证解决** | 正文 L343 完整定义 5 类 `ValueError` 失败路径及 `raw_price`/`slippage_ticks`/费用细分填充规则 |
| **P2-1**（外部键规范化与 `from_dict` 完整性校验） | **已验证解决** | 正文 L268、L342 及 T4 L594 已完整覆盖 |

### 5.2 新增边界复查与实现期编码提醒

- **状态机与空仓边界**：`settle_day` 结算后置 `current_trade_date = None`，无成交日/跨周末正常结转；当日全平空仓时 `current_trade_date == Day1`，结算后正常划转清零；仅跨日漏结算抛 `ValueError`，闭环无冲突。
- **强平空仓/穿仓边界**：`resolved_marks` 中多余键不影响 `sim.snapshot` 遍历当前持仓；空仓穿仓（`used_margin == 0, dynamic_equity < 0`）安全返回 `[]`。
- **实现期轻量编码提醒（不阻断通过）**：
  1. `settle_day` 与 `replay_events` 入口按正文 L268 统一对 `specs` / `prices` 使用 `_upper_keys(...)`；
  2. `plan_force_liquidation` 入口校验中将 `_upper_keys(specs)` 提到 `for` 循环外，保持 `< 0.1ms` 性能目标。

### 5.3 结论与下一步

第二轮复评结论为 **通过**，无剩余阻断项，可按 [TECH_DESIGN.md](../design/TECH_DESIGN.md) 任务 T1 → T4 启动编码实现。
