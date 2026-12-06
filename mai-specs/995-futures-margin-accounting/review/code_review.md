# 代码评审报告：期货双向今昨仓与逐日盯市账务内核（F5）

> Feature：`995-futures-margin-accounting` | 需求真源：[PRD.md](../spec/PRD.md) | 技术方案：[TECH_DESIGN.md](../design/TECH_DESIGN.md) | 设计评审：[design_review.md](design_review.md) | 首轮评审：2026-12-06 | 第二轮复评：2026-12-06

[返回需求简报](../BRIEF.md)

## 1. 总体结论

- **当前结论（第二轮复评）**：**建议合并**（no blockers found）
- **复评依据**：首轮评审提出的 **4 项 P1 与 2 项 P2 已全部在源码与单测中逐项彻底修复并复核关闭**，未引入新缺陷或回归风险；核心金融口径、状态机守卫、架构隔离性（NFR-01 / BR-10）及实跑验证（73 passed in 0.51s、`ruff check` 全绿、`git diff --check` 通过）均达标。
- **首轮评审历史**：首轮结论为 `修改后重新审查`（4 项 P1 + 2 项 P2），现已全部关闭（见第 5 节）。

## 2. 审查范围、基线与验证证据

- **Git 基线**：`feat/futures-support @ 882d13a1163bcc05f78dbd84b818fe1e2a393ed7`
- **审查文件与内容指纹（SHA-256）**：
  - 新增 [accounting.py](../../../backend/app/futures/accounting.py)（2041 行，SHA-256: `06CD2A7279B20CC63F8951185742CE05701AAB6B3CCFB6CE90F0B46481C000DD`）
  - 修改 [__init__.py](../../../backend/app/futures/__init__.py)（+44 行，SHA-256: `24D1645E8E739B3FFA595E0BA8928A54EAC0A6E97FD4658EF56B57B9B7EF75A8`）
  - 新增 [test_futures_accounting.py](../../../backend/tests/test_futures_accounting.py)（837 行，SHA-256: `D16725CA3F3151C5772188772D1A7B1E4B6C73AA45D2D2CBFDBA895D482E6F6D`）
- **既有实跑验证证据**：
  - `uv run pytest tests/test_futures_accounting.py tests/test_futures_specs.py tests/test_futures_symbols.py -q`：68 passed in 0.48s（含 AC-01 ~ AC-13 与 `< 0.1ms` 性能基准）
  - `uv run ruff check app/futures/accounting.py app/futures/__init__.py tests/test_futures_accounting.py`：All checks passed
  - `git diff --check`：exit code 0

## 3. 关键发现

### P0（阻断）

无。

### P1（重要 — 阻断合并，须修复并补测后复评）

#### [P1-1] 交易日守卫与重放入口未拦截 `datetime` 子类（`issubclass(datetime, date) == True` 陷阱）
- **位置**：[accounting.py#L514-L516](../../../backend/app/futures/accounting.py#L514-L516)（`_check_order_trade_date`）、[accounting.py#L1613-L1614](../../../backend/app/futures/accounting.py#L1613-L1614)（`settle_day`）、[accounting.py#L2001-L2003](../../../backend/app/futures/accounting.py#L2001-L2003)（`replay_events`）
- **触发条件**：上游 F6（bar 时间戳）或 F7 传入 `datetime(2026, 5, 6, 9, 30)` 代替 `date(2026, 5, 6)`，或 `replay_events` 传入非 `date` 的 `trade_date`。
- **问题机制与影响**：`isinstance(datetime(...), date)` 为 `True` 会放行并污染 `current_trade_date`；同日后续订单若传更晚 `datetime` 会误触发 `UNSETTLED_PRIOR_DAY`，若传 `date` 或调用 `settle_day(date)` 直接抛出 `TypeError: can't compare datetime.datetime to datetime.date`；且 `to_dict()` 写出 ISO datetime 字符串会导致 `from_dict()` 崩溃。归因：本次新增；证据：已静态核实；是否阻断：是。
- **最小修复**：新增 `_is_strict_date(value: Any) -> bool: return isinstance(value, date) and not isinstance(value, datetime)`（仅作类型排除，不调用 `datetime.now()`），在 `_check_order_trade_date`、`settle_day` 与 `replay_events` 统一拦截。

#### [P1-2] `from_dict` 反序列化存在 `bool` 绕过版本、`KeyError`/`TypeError` 逃逸及畸形未结转状态漏检
- **位置**：[accounting.py#L1880-L1883](../../../backend/app/futures/accounting.py#L1880-L1883)、[L1888-L1896](../../../backend/app/futures/accounting.py#L1888-L1896)、[L1914-L1921](../../../backend/app/futures/accounting.py#L1914-L1921)、[L1936-L1988](../../../backend/app/futures/accounting.py#L1936-L1988)
- **触发条件**：
  1. `schema_version=True`（Python 中 `True == 1` 绕过版本检查）；
  2. `config={}` 缺失 `initial_capital`（抛 `KeyError` 而非 `ValueError`）；
  3. `current_trade_date=20260506`（非字符串，抛 `TypeError` 而非 `ValueError`）；
  4. 含 `today_qty > 0` 或非零当日盈亏/手续费但 `current_trade_date=None`（反序列化成功后跨日下单绕过 `UNSETTLED_PRIOR_DAY` 守卫）。
- **影响**：破坏 `from_dict` 的 Fail-Closed 反序列化契约（设计评审 P2-1）与交易日状态机不变量（BR-06）。归因：本次新增；证据：已静态核实；是否阻断：是。
- **最小修复**：`schema_version` 改用 `_is_strict_int(ver) and ver == _SCHEMA_VERSION`；`raw_cfg.get("initial_capital")` 交 `FuturesAccountConfig` 统一抛 `ValueError`；`date.fromisoformat` 前先校验 `isinstance(..., str)`；加载持仓后若 `current_trade_date is None` 但存在未结转今仓/当日盈亏/手续费，抛 `ValueError`。

#### [P1-3] `apply_net_target` 在 no-op 路径下既有持仓规格缺失时抛 `ValueError` 而非返回 `INVALID_SPEC` 拒单
- **位置**：[accounting.py#L1259-L1271](../../../backend/app/futures/accounting.py#L1259-L1271)（`target_net_qty == 0` 无该合约持仓）、[accounting.py#L1392-L1405](../../../backend/app/futures/accounting.py#L1392-L1405)（`same_qty == desired_qty`）
- **触发条件**：账户持有合约 A，调用 `apply_net_target(symbol=B, target_net_qty=0, ..., specs={})`（缺失合约 A 规格）。
- **影响**：`apply_order`（L978-991）返回 `OrderExecutionResult(accepted=False, reason="INVALID_SPEC")`，而 `apply_net_target` no-op 路径直接调 `self.snapshot()` 抛 `ValueError`，导致同一接口返回契约分裂。归因：本次新增；证据：已静态核实；是否阻断：是。
- **最小修复**：no-op 路径统一调用 `self._resolve_held_specs_and_marks(..., raise_on_invalid_spec=False)`，错误字符串返回 `self._reject(..., reason="INVALID_SPEC", ...)`，否则用 `_build_snapshot_from_resolved(...)` 构造快照。

#### [P1-4] 关键路径与设计评审边界存在 0 测试覆盖
- **位置**：[test_futures_accounting.py](../../../backend/tests/test_futures_accounting.py)
- **缺失覆盖**：
  1. `apply_fill_event`（L1705-1831）全部 5 类 `ValueError` 负向路径及混合平仓按费率比例拆分 `close_yd_fee_cost`/`close_today_fee_cost`；
  2. `plan_force_liquidation` 从 `max_side` 大边（`mergeable=True`）过渡到等手成对平仓（`mergeable=False`）的不跨阶段合并验证（设计评审 P1-2）；
  3. `plan_force_liquidation` 的 `both_sides` 强平分支（L1503-1512）；
  4. `apply_net_target` 同向减仓（L1369-1391）与非零目标 no-op（L1392-1405）；
  5. `apply_order` 与 `from_dict` 负向边界（`INVALID_QTY`、`INVALID_PRICE` 滑点打穿 0、`margin_ratio > 1.0`、重复持仓键、负手续费、今昨仓与均价不变量、以及上述 P1-1 ~ P1-3 回归用例）。
- **影响**：上述高风险状态机与反序列化分支缺少自动化回归保护。归因：本次新增；证据：已逐函数对照核实；是否阻断：是。
- **最小修复**：在 [test_futures_accounting.py](../../../backend/tests/test_futures_accounting.py) 补齐上述 5 组精确断言与负向用例。

---

### P2（建议 — 非阻断，低成本顺手加固）

#### [P2-1] `symbol` 为非 `str` 时未按契约返回 `INVALID_SPEC` / `ValueError`
- **位置**：[accounting.py#L914](../../../backend/app/futures/accounting.py#L914)、[L1193](../../../backend/app/futures/accounting.py#L1193)、[L1724](../../../backend/app/futures/accounting.py#L1724)、[L2001](../../../backend/app/futures/accounting.py#L2001)
- **最小修复**：调用 `normalize_futures_symbol` 前先校验 `isinstance(symbol, str)`，否则下单入口返回 `INVALID_SPEC`、重放入口抛 `ValueError`。

#### [P2-2] `apply_fill_event` 对 `closed_yd_qty` / `closed_today_qty` 补充严格非负整数校验
- **位置**：[accounting.py#L1736](../../../backend/app/futures/accounting.py#L1736)、[L1773](../../../backend/app/futures/accounting.py#L1773)
- **最小修复**：入口校验 `_is_strict_int(...) and ... >= 0`，防止 `bool` 或 `float` 绕过相等判断。

## 4. 待验证事项

无剩余合并前阻断待验证项（第二轮修复后全部验证已执行通过，见第 5 节）。

## 5. 第二轮复评记录（2026-12-06）

### 5.1 最新文件指纹与实跑验证证据

- **最新文件指纹（SHA-256）**：
  - [accounting.py](../../../backend/app/futures/accounting.py)：`150F37C547A74C95B4C2CDC7B7B73E6F5F6084DCDD9CC2FD645D47F8CA83FFFD`
  - [__init__.py](../../../backend/app/futures/__init__.py)：`24D1645E8E739B3FFA595E0BA8928A54EAC0A6E97FD4658EF56B57B9B7EF75A8`
  - [test_futures_accounting.py](../../../backend/tests/test_futures_accounting.py)：`9E2D9297975296ECCA1EEC08CAD23E589918C02D93ACB8FB84882CAAC91EE1BB`
- **实跑验证命令与结果**：
  - `cd backend && uv run pytest tests/test_futures_accounting.py tests/test_futures_specs.py tests/test_futures_symbols.py -q` → **73 passed in 0.51s**（exit code 0）
  - `cd backend && uv run ruff check app/futures/accounting.py app/futures/__init__.py tests/test_futures_accounting.py` → **All checks passed!**（exit code 0）
  - `git diff --check` → **exit code 0**

### 5.2 首轮发现逐项复核

| 编号 | 复核结论 | 最新行号证据 |
|---|---|---|
| **P1-1**（`datetime` 子类陷阱与重放日期校验） | **已验证关闭** | `_is_strict_date`：[accounting.py#L95-L97](../../../backend/app/futures/accounting.py#L95-L97)，应用于 `_check_order_trade_date`（L519-L521）、`settle_day`（L1664-L1665）、`replay_events`（L2071-L2074）；单测：[test_futures_accounting.py#L843-L876](../../../backend/tests/test_futures_accounting.py#L843-L876) |
| **P1-2**（`from_dict` 反序列化完整性校验） | **已验证关闭** | `schema_version` 严格整数校验（L1938-L1940）、`raw_cfg.get("initial_capital")`（L1946）、日期类型校验（L1973-L1976）、未结转状态禁止 `current_trade_date=None`（L2049-L2056）；单测：[test_futures_accounting.py#L907-L966](../../../backend/tests/test_futures_accounting.py#L907-L966) |
| **P1-3**（`apply_net_target` no-op 规格缺失返回 `INVALID_SPEC`） | **已验证关闭** | `target_net_qty == 0` no-op（L1282-L1308）与非零 no-op（L1429-L1456）均改用 `_resolve_held_specs_and_marks(..., raise_on_invalid_spec=False)`；单测：[test_futures_accounting.py#L969-L1000](../../../backend/tests/test_futures_accounting.py#L969-L1000) |
| **P1-4**（核心路径与设计评审边界测试盲区） | **已验证关闭** | 补齐 5 组精确断言与负向用例：[test_futures_accounting.py#L1003-L1129](../../../backend/tests/test_futures_accounting.py#L1003-L1129) |
| **P2-1**（非 `str` `symbol` 防护） | **已验证关闭** | `apply_order`（L918-L925）、`apply_net_target`（L1206-L1213）、`apply_fill_event`（L1780-L1781）、`replay_events`（L2075-L2076）；单测：[test_futures_accounting.py#L878-L904](../../../backend/tests/test_futures_accounting.py#L878-L904) |
| **P2-2**（`apply_fill_event` `closed_*_qty` 严格非负整数校验） | **已验证关闭** | [accounting.py#L1771-L1774](../../../backend/app/futures/accounting.py#L1771-L1774)；单测：[test_futures_accounting.py#L1019-L1022](../../../backend/tests/test_futures_accounting.py#L1019-L1022) |

### 5.3 结论

无新增阻断问题（no blockers found），**建议合并**；F5 代码评审流程结束。

## 6. 第三轮全新独立盲审记录（2026-12-06）

- **审查方式**：全新独立 `code-review` 视角（无前两轮上下文）逐行对照 [PRD.md](../spec/PRD.md)（FR-01 ~ FR-08、BR-01 ~ BR-10、NFR-01 ~ NFR-03、AC-01 ~ AC-13）与 [TECH_DESIGN.md](../design/TECH_DESIGN.md) 盲审。
- **结论**：**无阻断问题（no blockers found），建议合并**。
- **非阻断 P2/P3 备忘（可后续顺手加固，不阻断合并）**：
  - **[P2]** `settle_day`（[accounting.py#L1690-L1708](../../../backend/app/futures/accounting.py#L1690-L1708)）：若调用方违反类型注解传入非 `SettlementPriceInput` 值会抛 `AttributeError` 而非 `ValueError`（发生在 Phase 1，零脏状态）。
  - **[P2]** `_align_fill_price`（[accounting.py#L153-L157](../../../backend/app/futures/accounting.py#L153-L157)）：极端超大输入（如 `raw_price=1e30`）超过 `Decimal` 默认 28 位精度时 `.quantize` 会抛 `InvalidOperation` 而非返回 `None`。
  - **[P3]** [test_futures_accounting.py](../../../backend/tests/test_futures_accounting.py) 可按需补一条 `FuturesAccountConfig.__post_init__` 负向参数化单测。
