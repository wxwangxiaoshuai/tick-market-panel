# 期货双向今昨仓与逐日盯市账务内核（F5）技术方案

> Feature：`995-futures-margin-accounting` | 有效需求来源：[PRD.md](../spec/PRD.md)（2026-12-06 定稿，含 8 项审查修订） | Profile：`standard` | 模板：`mai-specs/_templates/TECH_DESIGN.tmpl.md` | 代码基线：`feat/futures-support @ 882d13a1` | 状态：待复评（已按 [design_review.md](../review/design_review.md) 修订）

[返回需求简报](../BRIEF.md)

## 需求依据与验收

本方案以 [PRD.md](../spec/PRD.md) 为唯一需求与验收真源，同时严格遵循 [CN_FUTURES_MASTER_PLAN.md](../context/CN_FUTURES_MASTER_PLAN.md) 与根目录 [CONTRIBUTING.md](../../../CONTRIBUTING.md)：

- **功能范围**：FR-01（初始化与配置校验）、FR-02（显式 8 类开平与净持仓目标翻译）、FR-03（tick 滑点与量纲隔离差异手续费）、FR-04（单边/双边保证金与成交后可用资金校验）、FR-05（双口径盈亏与实时估值快照）、FR-06（风险度评估与只读确定性强平计划）、FR-07（盘后逐日盯市无负债结算与降级）、FR-08（JSON 序列化与事件确定性重放）。
- **业务规则与约束**：BR-01 ~ BR-10、NFR-01 ~ NFR-03。
- **验收标准**：完整覆盖 AC-01 ~ AC-13，全部以离线固定样本精确数值断言（误差 `<= 1e-6`）与异常/边界单测验证。
- **不做范围**：不接入回测循环、涨跌停拒单与换月移仓（归 F6）、不接入模拟盘持久化与 HTTP API（归 F7）、不实现跨品种套利保证金优惠或出入金/交割流程、不修改 A 股 `backtest/` 与 `strategy/paper.py`。

## 1. 方案概述

### 1.1 设计目标和设计原则

- **唯一账务真源（Single Source of Truth）**：构建纯计算、纯内存模块 `backend/app/futures/accounting.py`，作为 F6 回测引擎与 F7 模拟盘共用的账务内核，杜绝两套保证金/盯市口径漂移。
- **零外部副作用（NFR-01）**：仅依赖 Python 标准库、`app.futures.specs.FuturesInstrument` 与 `app.futures.symbols.normalize_futures_symbol`；无磁盘 I/O、无网络请求、无隐式系统时钟（`datetime.now()`）、无 DataFrame 构造开销（满足 NFR-03 单次调用 `< 0.1ms`）。
- **金融口径强不变量（BR-05, BR-06）**：任意盘中与盘后节点严格满足文华财经/CTP 双口径权益守恒恒等式；通过交易日状态机守卫杜绝跨日未结算污染与重复结算；所有失败路径均为 Fail-Closed，绝不静默伪造乘数、保证金率、结算价或部分污染内存状态。
- **最小改动范围**：新增 `backend/app/futures/accounting.py` 与 `backend/tests/test_futures_accounting.py`，并在 `backend/app/futures/__init__.py` 补充公开符号导出；不修改任何存量 A 股代码。

### 1.2 整体架构

```mermaid
flowchart LR
    subgraph Callers["上游调用方（后续 Feature）"]
        F6["F6: futures_simulator.py<br/>多空保证金回测"]
        F7["F7: paper_futures.py<br/>期货模拟盘与 fills.jsonl 重放"]
    end

    subgraph Accounting["F5: backend/app/futures/accounting.py（纯内存无副作用）"]
        Config["FuturesAccountConfig<br/>资金/风控/量纲隔离默认费率"]
        Account["FuturesAccount<br/>持仓(symbol, side) / 交易日状态机 / 静态权益"]
        OrderExec["下单执行<br/>apply_order / apply_net_target"]
        ValRisk["估值与风控<br/>snapshot / assess_risk / plan_force_liquidation"]
        Settle["盘后结算<br/>settle_day（两阶段原子提交，支持空仓结转）"]
        Replay["持久化与重放<br/>to_dict / from_dict / replay_events"]
    end

    subgraph Existing["F1 既有复用模块"]
        Specs["specs.py<br/>FuturesInstrument"]
        Symbols["symbols.py<br/>normalize_futures_symbol"]
    end

    F6 --> OrderExec & ValRisk & Settle
    F7 --> OrderExec & ValRisk & Settle & Replay
    Config --> Account
    Account --> OrderExec & ValRisk & Settle & Replay
    OrderExec & ValRisk & Settle --> Specs
    OrderExec & Replay --> Symbols
```

### 1.3 关键决策与 Review 索引

| 决策 | 推荐及理由 | 代价与备选 | 待判断事项/确认状态 | 详情 |
| ---- | ---------- | ---------- | ------------------- | ---- |
| D1：净持仓入口形态与锁仓收敛 | 提供显式 `apply_order`（8 类 `OrderAction`）+ 独立 `apply_net_target(symbol, target_net_qty, ...)`；无论单边还是已双向锁仓，统一先平清对向仓（优先平昨），再按目标方向加/减仓 | 备选：把净持仓塞进 `OrderAction` 枚举。独立方法语义更清晰，反手拆腿与锁仓收敛一步到位，F6 直接传带符号目标手数即可 | 已定稿 | [2.1.3 接口设计](#213-接口设计) |
| D2：多持仓缺价策略与成交后可用资金模拟校验 | 所有估值/下单入口默认要求 `mark_prices` 覆盖全部持仓（当前下单合约缺省取 `raw_price`），其他持仓缺价默认 Fail-Closed 抛 `ValueError`，仅 `allow_stale_mark=True` 时回退基准价并记录 `stale_mark_symbols`；开仓前用模拟成交后 `post_trade_available_cash >= -1e-9` 校验 | 备选：仅算局部增量保证金。成交后模拟校验天然同时计入新增保证金、开仓手续费、滑点瞬时价差与 `lock_margin_mode` 净变化，杜绝边界漏算 | 已定稿 | [2.2.2 双向今昨仓记账与保证金校验](#222-双向今昨仓记账与保证金校验) |
| D3：量纲隔离默认费率与 `Decimal` 滑点对齐 | `FuturesAccountConfig` 拆分 `default_per_lot_fee` 与 `default_by_amount_fee`，按 `spec.fee_type` 严格匹配；仅在 `fill_price` 滑点与 `price_tick` 对齐处使用 `Decimal`，其余账务使用 `float` + `_EPS = 1e-9` | 备选：单一 `default_fee_rate` 或全链路 `Decimal`。单一默认费率会在 `per_lot` 与 `by_amount` 间量纲错配；全链路 `Decimal` 在高频回测中吞吐下降 5–10 倍 | 已定稿 | [2.2.1 规格校验与滑点费率计算](#221-规格校验与滑点费率计算) |
| D4：交易日状态机守卫与 `settle_day` 两阶段原子提交 | 维护 `current_trade_date` 与 `last_settled_date`：已结算日下单拒 `STALE_TRADE_DATE`，跨日存在未结转今仓/当日盈亏时下单拒 `UNSETTLED_PRIOR_DAY`；`settle_day` 禁止重复结算/日期倒退，支持空仓结转，持仓校验采用两阶段原子提交 | 备选：不校验交易日由上层保证。无守卫时上层漏调 `settle_day` 会把昨日今仓误按当日今仓收高额平今费，状态机守卫可在内核层即时暴露 bug | 已定稿 | [2.2.4 盘后逐日盯市无负债结算](#224-盘后逐日盯市无负债结算settle_day) |
| D5：`max_side` 锁仓强平大边优先与等手成对平仓 | `plan_force_liquidation` 在轻量内存副本上按合约当前占用保证金从大到小推进：`max_side` 下不等手先平大边，等手时成对生成平多 1 手 + 平空 1 手，同时计入平仓手续费与可选 `slippage_ticks`，绝不修改原账户 | 备选：按单边保证金独立逐条平仓。`max_side` 锁仓下平小边保证金零释放反扣手续费，会导致风控失效或死循环 | 已定稿 | [2.2.3 双口径估值风险度与确定性强平计划](#223-双口径估值风险度与确定性强平计划) |
| D6：重放事件绕过保证金复检 | `replay_events` 通过 `apply_fill_event` 直接按历史已成交的 `fill_price` 与 `commission` 记账，保留仓位与今昨仓拆扣核验，不复检保证金 | 备选：重放时重走 `apply_order`。若历史合约保证金率后续调整，重检会导致合法历史成交恢复失败，破坏 `fills.jsonl` 唯一事实源 | 已定稿 | [2.2.5 序列化与事件确定性重放](#225-序列化与事件确定性重放) |

## 2. 详细设计方案

### 2.1 核心结构设计

#### 2.1.1 数据结构设计

全部使用标准库 `dataclasses`，输出快照、配置与事件均设为 `frozen=True` 防止调用方意外篡改：

**1. 枚举类型别名（`Literal`）**

- `PositionSide = Literal["long", "short"]`
- `OrderAction = Literal["open_long", "open_short", "close_long", "close_short", "close_today_long", "close_yesterday_long", "close_today_short", "close_yesterday_short"]`
- `LockMarginMode = Literal["max_side", "both_sides"]`
- `MarkBasis = Literal["settlement", "close_fallback"]`
- `RejectReason = Literal["INVALID_SPEC", "INVALID_QTY", "INVALID_PRICE", "INSUFFICIENT_MARGIN", "INSUFFICIENT_POSITION", "STALE_TRADE_DATE", "UNSETTLED_PRIOR_DAY"]`
- `PositionKey = tuple[str, PositionSide]`

**2. 账户配置与状态实体**

| 类型 | 关键字段 | 约束 / 不变量 |
| ---- | -------- | ------------- |
| `FuturesAccountConfig`（frozen） | `initial_capital: float`、`lock_margin_mode: LockMarginMode = "max_side"`、`warning_ratio: float = 0.80`、`force_close_ratio: float = 1.00`、`fee_multiplier: float = 1.0`、`default_per_lot_fee: float = 0.0`、`default_by_amount_fee: float = 0.0` | `initial_capital > 0`、`0 < warning_ratio <= force_close_ratio`、`fee_multiplier >= 0`、`default_per_lot_fee >= 0`、`default_by_amount_fee >= 0`（均有限）；`lock_margin_mode in ("max_side", "both_sides")`；非法抛 `ValueError` |
| `FuturesPosition`（mutable，内部持有） | `symbol: str`、`side: PositionSide`、`today_qty: int`、`yd_qty: int`、`open_avg_price: float`、`today_open_avg: float \| None`、`prev_settlement: float \| None` | 仅存有效持仓（`total_qty = today_qty + yd_qty > 0`）；`today_qty == 0 ⇔ today_open_avg is None`；`yd_qty == 0 ⇔ prev_settlement is None`；平仓不修改 `open_avg_price` |
| `FuturesAccount`（mutable，主状态机） | `config`、`settled_balance: float`、`realized_mtm_pnl_today: float`、`fees_today: float`、`cumulative_realized_open_pnl: float`、`cumulative_fees: float`、`positions: dict[PositionKey, FuturesPosition]`、`current_trade_date: date \| None`、`last_settled_date: date \| None` | 任意时刻满足双口径权益守恒恒等式（BR-05）；`settled_balance` 仅在初始化与 `settle_day` 变更；`last_settled_date` 单调递增 |

**3. 成交、估值、风控、结算与重放结构（均为 `frozen=True`）**

| 类型 | 关键字段 | 用途 |
| ---- | -------- | ---- |
| `OrderRejection` | `symbol, action, requested_qty, reason, message` | 结构化拒单结果（含中文原因说明） |
| `FillRecord` | `trade_date, symbol, action, side, qty, raw_price, fill_price, slippage_ticks, closed_yd_qty, closed_today_qty, commission, open_fee_cost, close_yd_fee_cost, close_today_fee_cost, fee_fallback, realized_mtm_pnl, realized_open_pnl` | 单腿成交明细（支撑 F6 交易明细与 F7 `fills.jsonl`） |
| `OrderExecutionResult` | `accepted: bool, fills: tuple[FillRecord, ...], rejection: OrderRejection \| None, snapshot: AccountSnapshot \| None, stale_mark_symbols: tuple[str, ...] = ()` | 下单统一返回；无成交拒单时 `snapshot=None`，有成交（含反手部分成功：平仓成、开仓拒，`accepted=False`）及 no-op 时返回最新 `AccountSnapshot` |
| `PositionSnapshot` | `symbol, side, today_qty, yd_qty, total_qty, open_avg_price, today_open_avg, prev_settlement, mark_price, used_margin_single_side, mtm_unrealized_pnl, open_unrealized_pnl` | 单条持仓实时估值视图 |
| `RiskAssessment` | `risk_ratio, is_warning, is_force_close, is_bankrupt, margin_deficit, used_margin, dynamic_equity, available_cash` | 账户风险度与预警/强平/穿仓判定 |
| `AccountSnapshot` | `settled_balance, dynamic_equity, used_margin, available_cash, realized_mtm_pnl_today, mtm_unrealized_pnl_today, total_mtm_pnl_today, open_unrealized_pnl, cumulative_realized_open_pnl, fees_today, cumulative_fees, risk, contract_margins, positions, stale_mark_symbols` | 文华财经标准资金栏与持仓全量只读快照 |
| `ForceCloseInstruction` | `symbol, side, action, qty, closed_yd_qty, closed_today_qty, estimated_price, estimated_commission, projected_risk_ratio` | 只读确定性强平建议指令 |
| `SettlementPriceInput` | `settlement_price: float \| None = None, close: float \| None = None` | 单合约日终结算输入价格 |
| `DailySettlementResult` | `trade_date, mark_basis, effective_prices, prev_settled_balance, settled_balance, realized_mtm_pnl_today, mtm_unrealized_pnl_today, total_mtm_pnl_today, open_unrealized_pnl, fees_today, used_margin, available_cash, risk` | 盘后逐日盯市无负债结算报告 |
| `FillEvent` / `SettlementEvent` | `FillEvent(trade_date, symbol, action, qty, fill_price, commission, closed_yd_qty=0, closed_today_qty=0, fee_fallback=False)` / `SettlementEvent(trade_date, prices)` | FR-08 确定性事件重放载体，提供 `FillEvent.from_fill_record(fill)` |

#### 2.1.2 数据流设计

核心状态流转覆盖下单拆腿与盘后结算两条主链路及其失败隔离边界：

```mermaid
flowchart TD
    A["apply_net_target(symbol, target_net_qty)"] --> G0{"交易日守卫 &<br/>规格/价格校验"}
    G0 -->|"已结算日或日期倒退"| R0["拒单 STALE_TRADE_DATE"]
    G0 -->|"跨日存在未结转状态"| R1["拒单 UNSETTLED_PRIOR_DAY"]
    G0 -->|"规格/价格非法"| R2["拒单 INVALID_SPEC / INVALID_PRICE"]
    G0 -->|"通过"| B{"当前持仓与目标方向"}
    B -->|"有对向仓位（含双向锁仓）"| C["腿1: apply_order(close_opposite, 优先平昨)"]
    C --> D{"腿1成功?"}
    D -->|"失败"| E["返回 accepted=False, fills=(), rejection"]
    D -->|"成功(释放保证金)"| F{"同向需加仓/减仓?"}
    B -->|"无对向仓"| F
    F -->|"需开仓"| G["腿2: apply_order(open_target)<br/>模拟成交后可用资金校验 >= -1e-9"]
    G -->|"充足"| I["记账并返回 accepted=True, fills=(腿1?, 腿2)"]
    G -->|"不足"| J["不回滚腿1!<br/>返回 accepted=False, fills=(腿1?,), rejection=INSUFFICIENT_MARGIN"]
    F -->|"需减仓"| K["执行 close_target(优先平昨)<br/>返回 accepted=True"]
    F -->|"已等于目标"| L["no-op / 仅返回腿1结果"]
```

- **盘后结算失败路径**：`settle_day` 先校验交易日顺序（禁止 `trade_date <= last_settled_date`、`trade_date < current_trade_date`，以及 `current_trade_date is not None and trade_date > current_trade_date` 跨日漏结算），再在修改任何字段前完成全部持仓的 `spec` 与 `SettlementPriceInput` 校验；任一合约 `settlement_price` 与 `close` 均缺失或 `<= 0` 时直接抛出 `ValueError`，账户内存状态 100% 保持结算前原样；空仓时允许 `prices={}` 并照常划转当日已实现盈亏与手续费。
- **多合约缺价路径**：`apply_order` 在修改任何持仓/资金字段**之前**（无论开仓还是平仓）均须先完成全部现存持仓合约的 `eff_specs` 与 `eff_marks` 预校验；其他持仓合约在 `mark_prices` 中缺失有效市价时，默认 `allow_stale_mark=False` 直接抛出 `ValueError`（Fail-Closed，零脏状态）；仅 `allow_stale_mark=True` 时按固定顺序（先 `(sym, "long")` 后 `(sym, "short")`）回退基准价并在 `stale_mark_symbols` 中显式列出。
- **反手部分成功与 `apply_net_target` 边界语义**：腿 1（平仓）已生效释放保证金，腿 2（新开仓）因 `INSUFFICIENT_MARGIN` 拒单时，腿 1 不回滚，结果中 `fills` 包含腿 1 成交、`rejection` 为腿 2 拒单、`accepted=False`、`snapshot` 为腿 1 成交后最新快照；无成交拒单时 `snapshot=None`；`target_net_qty == 0` 且该合约多空双持时固定先平 `"long"` 再平 `"short"`；命中 no-op 时返回 `accepted=True, fills=(), rejection=None` 及当前最新 `snapshot`，且**不修改 `current_trade_date`**。

#### 2.1.3 接口设计

`FuturesAccount` 及模块级公开 API 签名：

```python
class FuturesAccount:
    def __init__(self, config: FuturesAccountConfig) -> None: ...

    # 显式 8 类开平指令（支持双向锁仓、显式平今/平昨、通用优先平昨）
    def apply_order(
        self,
        *,
        symbol: str,
        action: OrderAction,
        qty: int,
        raw_price: float,
        spec: FuturesInstrument,
        trade_date: date,
        slippage_ticks: int = 0,
        specs: Mapping[str, FuturesInstrument] | None = None,
        mark_prices: Mapping[str, float] | None = None,
        allow_stale_mark: bool = False,
    ) -> OrderExecutionResult: ...

    # 净持仓意图翻译（>0 目标净多，<0 目标净空，0 全部平仓；反手与锁仓收敛自动拆腿）
    def apply_net_target(
        self,
        *,
        symbol: str,
        target_net_qty: int,
        raw_price: float,
        spec: FuturesInstrument,
        trade_date: date,
        slippage_ticks: int = 0,
        specs: Mapping[str, FuturesInstrument] | None = None,
        mark_prices: Mapping[str, float] | None = None,
        allow_stale_mark: bool = False,
    ) -> OrderExecutionResult: ...

    # 盘中实时双口径估值快照（纯读，无副作用）
    def snapshot(
        self,
        *,
        specs: Mapping[str, FuturesInstrument],
        mark_prices: Mapping[str, float],
        allow_stale_mark: bool = False,
    ) -> AccountSnapshot: ...

    # 风险度、预警、强平与穿仓评估（纯读，无副作用）
    def assess_risk(
        self,
        *,
        specs: Mapping[str, FuturesInstrument],
        mark_prices: Mapping[str, float],
        allow_stale_mark: bool = False,
    ) -> RiskAssessment: ...

    # 确定性只读强平计划（纯读，兼容 max_side 大边优先与等手成对平仓）
    def plan_force_liquidation(
        self,
        *,
        specs: Mapping[str, FuturesInstrument],
        mark_prices: Mapping[str, float],
        target_ratio: float | None = None,
        slippage_ticks: int = 0,
        allow_stale_mark: bool = False,
    ) -> list[ForceCloseInstruction]: ...

    # 盘后逐日盯市无负债结算（两阶段原子提交，支持空仓结转，双重缺价/重复结算抛 ValueError）
    def settle_day(
        self,
        *,
        trade_date: date,
        specs: Mapping[str, FuturesInstrument] | None = None,
        prices: Mapping[str, SettlementPriceInput] | None = None,
    ) -> DailySettlementResult: ...

    # 历史成交事件重放记账（跳过保证金复检，保留仓位与今昨仓拆扣校验）
    def apply_fill_event(
        self,
        event: FillEvent,
        spec: FuturesInstrument,
    ) -> FillRecord: ...

    # JSON 兼容无损序列化与反序列化
    def to_dict(self) -> dict[str, Any]: ...
    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> FuturesAccount: ...

# 模块级重放入口
def replay_events(
    config: FuturesAccountConfig,
    events: Sequence[FillEvent | SettlementEvent],
    specs: Mapping[str, FuturesInstrument],
) -> FuturesAccount: ...
```

### 2.2 分模块详细设计（`backend/app/futures/accounting.py`）

#### 2.2.1 规格校验与滑点/费率计算

1. **合约代码规范化（零隐式时钟）**：
   - 使用 `normalize_futures_symbol(symbol, ref_year=trade_date.year)`（即使遇到 3 位郑商所代码也以显式 `trade_date.year` 展开，绝不触发 `datetime.now()`）。非法代码拒单 `INVALID_SPEC`。
2. **交易日守卫（BR-06）**：
   - 若 `last_settled_date is not None and trade_date <= last_settled_date` → 拒单 `STALE_TRADE_DATE`；
   - 若 `current_trade_date is not None and trade_date < current_trade_date` → 拒单 `STALE_TRADE_DATE`；
   - 若 `current_trade_date is not None and trade_date > current_trade_date`，且满足未结转条件（任意持仓 `today_qty > 0`、或 `abs(realized_mtm_pnl_today) > _EPS`、或 `abs(fees_today) > _EPS`）→ 拒单 `UNSETTLED_PRIOR_DAY`。
3. **数量与核心规格 Fail-Closed（BR-07）**：
   - `qty` 须为非 `bool` 正整数（`isinstance(qty, int) and not isinstance(qty, bool) and qty > 0`），否则拒单 `INVALID_QTY`；
   - `spec.multiplier` 非 `None`、有限且 `> 0`；
   - `spec.margin_ratio` 非 `None`、有限且 `0 < margin_ratio <= 1.0`；
   - `spec.fee_type in ("per_lot", "by_amount")`；
   - `slippage_ticks` 须为非 `bool` 非负整数；当 `slippage_ticks > 0` 且 `spec.price_tick` 为 `None`、非有限或 `<= 0` 时拒单 `INVALID_SPEC`；`slippage_ticks == 0` 时允许 `price_tick` 为 `None`。
4. **滑点方向与 `price_tick` 对齐（BR-04）**：
   - 买入动作 `_BUY_ACTIONS = {"open_long", "close_short", "close_today_short", "close_yesterday_short"}`（`sign = +1`）；
   - 卖出动作 `_SELL_ACTIONS = {"open_short", "close_long", "close_today_long", "close_yesterday_long"}`（`sign = -1`）；
   - 先校验 `raw_price` 有限且 `> 0`，否则拒单 `INVALID_PRICE`；
   - 若 `spec.price_tick` 存在且 `> 0`，使用 `Decimal` 计算 `shifted = Decimal(str(raw_price)) + sign * slippage_ticks * Decimal(str(price_tick))`，并按 `price_tick` 四舍五入（`ROUND_HALF_UP`）对齐后再转 `float`；否则 `fill_price = float(raw_price)`；
   - 最终校验 `fill_price > 0` 且有限，否则拒单 `INVALID_PRICE`。
5. **量纲隔离费率降级链与细分计费（BR-04, BR-07）**：
   - 确定对应量纲默认费率：`default_rate = config.default_per_lot_fee if spec.fee_type == "per_lot" else config.default_by_amount_fee`；
   - 开仓：`spec.open_fee` 有效 → 用之（`fallback=False`）；否则回退 `default_rate`（`fallback=True`）；
   - 平昨：`spec.close_fee` 有效 → 用之（`fallback=False`）；否则回退 `default_rate`（`fallback=True`）；
   - 平今：`spec.close_today_fee` 有效 → 用之（`fallback=False`）；否则若 `spec.close_fee` 有效 → 回退 `spec.close_fee`（`fallback=True`）；否则回退 `default_rate`（`fallback=True`）；
   - 若任一有效费率 `< 0` 或非有限，拒单 `INVALID_SPEC`；
   - 单腿费用：`per_lot` 为 `qty * rate * fee_multiplier`；`by_amount` 为 `qty * fill_price * multiplier * rate * fee_multiplier`；混合平仓分别计算 `close_yd_fee_cost` 与 `close_today_fee_cost` 后相加得 `commission`。

#### 2.2.2 双向今昨仓记账与保证金校验

1. **今昨仓拆扣规则（BR-02）**：
   - `close_long` / `close_short`（通用平仓）：要求 `pos.total_qty >= qty`（否则 `INSUFFICIENT_POSITION`），优先平昨：`closed_yd = min(pos.yd_qty, qty)`，`closed_today = qty - closed_yd`；
   - `close_today_long` / `close_today_short`：要求 `pos.today_qty >= qty`（否则 `INSUFFICIENT_POSITION`），`closed_yd = 0, closed_today = qty`；
   - `close_yesterday_long` / `close_yesterday_short`：要求 `pos.yd_qty >= qty`（否则 `INSUFFICIENT_POSITION`），`closed_yd = qty, closed_today = 0`。
2. **多合约 `mark_prices` 解析与写前预校验（BR-01, AC-12）**：
   - 外部映射键兼容：`specs` / `mark_prices` / `prices` 约定使用规范化大写合约代码，内部查找前统一对非空字符串键做 `.strip().upper()` 规范化，避免大小写差异导致意外 miss；
   - **写前预校验顺序（无论开仓还是平仓）**：在修改任何持仓/资金字段之前，先合并有效规格表 `eff_specs = {**_upper_keys(specs), canonical_symbol: spec}`（对既有持仓缺有效规格时在 `apply_order` 中拒单 `INVALID_SPEC`，在 `snapshot`/`assess_risk` 中抛 `ValueError`）与有效市价表 `eff_marks = _upper_keys(mark_prices)`（`apply_order` 中若 `canonical_symbol` 未提供则默认填入 `raw_price`）；
   - 对所有当前持仓合约 `sym`：
     - 若 `eff_marks.get(sym)` 有限且 `> 0` → 采用之；
     - 否则若 `allow_stale_mark=False` → **Fail-Closed 抛出 `ValueError(f"合约 {sym} 缺失有效盯市价")`**（此时尚未修改账户任何状态，保证平仓与开仓路径均零脏状态）；
     - 若 `allow_stale_mark=True` → 按确定性固定顺序（先 `(sym, "long")` 后 `(sym, "short")`）回退该合约上次盯市基准价：先检查两边非空 `prev_settlement`，若均无昨仓则固定优先取 `long.today_open_avg`，否则取 `short.today_open_avg`；并将 `sym` 加入 `stale_mark_symbols`（去重升序）。
3. **开仓前成交后可用资金模拟校验（BR-01, BR-03）**：
   - 在轻量副本 `trial = self._clone()` 上应用该开仓腿（含 `fill_price` 与 `commission`），以 `eff_specs`、`eff_marks`、`allow_stale_mark` 计算 `trial_snap = trial.snapshot(...)`；
   - 校验 `trial_snap.available_cash >= -_EPS`（`_EPS = 1e-9`）：
     - 天然同时计入：① `lock_margin_mode`（`max_side` / `both_sides`）下的净增保证金；② 开仓手续费；③ 滑点瞬时价差（`raw_price` 与 `fill_price` 差值）产生的瞬时浮亏；④ 其他持仓的实时浮盈亏与保证金；
     - 若不满足 → 拒单 `INSUFFICIENT_MARGIN`，原账户状态完全不变。
4. **持仓均价与双口径已实现盈亏更新（BR-05）**：
   - **开仓**：
     - 若原无持仓：创建 `FuturesPosition(today_qty=qty, yd_qty=0, open_avg_price=fill_price, today_open_avg=fill_price, prev_settlement=None)`；
     - 若已有同向持仓：`open_avg_price = (old_total * old_open_avg + qty * fill_price) / (old_total + qty)`；`today_open_avg = ((old_today * old_today_avg if old_today > 0 else 0.0) + qty * fill_price) / (old_today + qty)`；`today_qty += qty`；
     - `fees_today += commission`、`cumulative_fees += commission`、`current_trade_date = trade_date`。
   - **平仓**：
     - 令 `d = +1`（long）或 `-1`（short）；
     - `realized_mtm = closed_yd * (fill_price - prev_settlement) * mult * d + closed_today * (fill_price - today_open_avg) * mult * d`；
     - `realized_open = qty * (fill_price - open_avg_price) * mult * d`；
     - 更新 `yd_qty -= closed_yd`、`today_qty -= closed_today`；若 `yd_qty == 0` 置 `prev_settlement = None`；若 `today_qty == 0` 置 `today_open_avg = None`；`open_avg_price` 保持不变；若 `total_qty == 0` 从 `positions` 删除该键；
     - 累加 `realized_mtm_pnl_today += realized_mtm`、`cumulative_realized_open_pnl += realized_open`、`fees_today += commission`、`cumulative_fees += commission`、`current_trade_date = trade_date`。

#### 2.2.3 双口径估值、风险度与确定性强平计划

1. **实时估值（`snapshot`）**：
   - 按 2.2.2 规则解析全部持仓合约的 `eff_specs` 与 `eff_marks`（记录 `stale_mark_symbols`）；
   - 对每条持仓（按 `(symbol, side)` 升序）：
     - `mtm_unrealized = yd_qty * (mark_price - prev_settlement) * mult * d + today_qty * (mark_price - today_open_avg) * mult * d`；
     - `open_unrealized = total_qty * (mark_price - open_avg_price) * mult * d`；
     - `used_margin_single_side = total_qty * mark_price * mult * margin_ratio`；
   - 按合约聚合 `contract_margins[sym]`：`max_side` 取 `max(long_m, short_m)`，`both_sides` 取 `long_m + short_m`；汇总 `used_margin = sum(contract_margins.values())`；
   - `dynamic_equity = settled_balance + realized_mtm_pnl_today + total_mtm_unrealized_today - fees_today`；
   - `available_cash = dynamic_equity - used_margin`。
2. **风险度判定（`assess_risk`，BR-09）**：
   - 若 `dynamic_equity < 0`：`risk_ratio = math.inf`、`is_bankrupt = True`、`is_force_close = True`、`is_warning = True`；
   - 若 `dynamic_equity == 0`：当 `used_margin > 0` 时 `risk_ratio = math.inf, is_force_close = True, is_warning = True, is_bankrupt = False`；当 `used_margin == 0` 时 `risk_ratio = 0.0`（全部 `False`）；
   - 若 `dynamic_equity > 0`：`risk_ratio = used_margin / dynamic_equity`（无持仓时为 `0.0`），`is_warning = risk_ratio >= warning_ratio - _EPS`，`is_force_close = risk_ratio >= force_close_ratio - _EPS`，`is_bankrupt = False`；
   - `margin_deficit = max(0.0, used_margin / force_close_ratio - dynamic_equity)`。
3. **确定性只读强平计划（`plan_force_liquidation`，BR-09, AC-08, AC-12）**：
   - **入口前置校验**：
     - 校验 `effective_target = target_ratio if target_ratio is not None else config.force_close_ratio`（有限且 `> 0`）与 `slippage_ticks >= 0`（非 `bool` 整数），非法抛 `ValueError`；
     - 当 `slippage_ticks > 0` 时，校验全部当前持仓合约的 `spec.price_tick` 均非 `None`、有限且 `> 0`，否则 Fail-Closed 抛 `ValueError`（遵守 BR-07，严禁静默退化为 0 滑点）；
   - **首次估值与市价冻结**：先调用 `init_snap = self.snapshot(specs=specs, mark_prices=mark_prices, allow_stale_mark=allow_stale_mark)`；若 `not init_snap.risk.is_force_close` 直接返回 `[]`；否则**冻结当前全部持仓合约的有效盯市价** `resolved_marks = {p.symbol: p.mark_price for p in init_snap.positions}`，后续循环统一传 `mark_prices=resolved_marks, allow_stale_mark=False`（防止 `allow_stale_mark=True` 时平完昨仓导致模拟市价从 `prev_settlement` 跳变为 `today_open_avg`）；
   - 创建原账户轻量副本 `sim = self._clone()`，迭代直至 `sim` 无持仓或 `not sim_risk.is_bankrupt and sim_risk.risk_ratio < effective_target - _EPS`：
     - **单边 / `both_sides` 模式**：从 `sim` 所有持仓中按 `(-used_margin_single_side, symbol, side)` 选最大单边，模拟平 1 手（通用优先平昨，带 `slippage_ticks` 与手续费；若 `_align_fill_price` 返回 `None` 即 `fill_price <= 0` 则显式抛 `ValueError`）；
     - **`max_side` 模式**：从 `sim` 所有持仓合约中按 `(-contract_margins[sym], sym)` 选占用保证金最大合约 `sym`：
       - 若 `long_qty > short_qty`：模拟平多 1 手（大边优先，`mergeable=True`）；
       - 若 `short_qty > long_qty`：模拟平空 1 手（大边优先，`mergeable=True`）；
       - 若 `long_qty == short_qty > 0`：**成对模拟**平多 1 手 + 平空 1 手（均优先平昨，带 `slippage_ticks` 与手续费，`mergeable=False`），确保每对实际释放保证金；
     - **指令合并与 `projected_risk_ratio` 语义**：仅当当前步 `mergeable=True` **且**上一条指令同样来自 `mergeable=True` 且 `(symbol, side, action)` 相同时，才合并为一条 `ForceCloseInstruction`（累计 `qty, closed_yd_qty, closed_today_qty, estimated_commission`，更新 `projected_risk_ratio` 为最新值），杜绝将成对平仓第 1 腿错误并入前序大边指令；每条指令的 `projected_risk_ratio` 记录该腿执行后的真实模拟风险度（成对平仓第 1 条为中间态，保证金尚未释放而扣减费用，风险度可能略升；第 2 条为释放后的真实风险度，调用方须成对执行）。

#### 2.2.4 盘后逐日盯市无负债结算（`settle_day`）

交易日守卫 + 两阶段原子执行（BR-06, BR-08, AC-06, AC-13）：
- **阶段 0（交易日顺序与跨日漏结算守卫）**：
  - 若 `last_settled_date is not None and trade_date <= last_settled_date` → 抛 `ValueError`（防重复结算或日期倒退）；
  - 若 `current_trade_date is not None and trade_date != current_trade_date` → 抛 `ValueError`（既拦截日期倒退 `trade_date < current_trade_date`，也拦截跨日漏结算 `trade_date > current_trade_date`，杜绝 Day2 未结转今仓/盈亏被静默按 Day3 结算；当日无成交时 `current_trade_date is None`，仍可按任意 `trade_date > last_settled_date` 正常结算）。
- **阶段 1（只读校验与价格解析）**：
  - 若 `positions` 为空：无需价格输入，`effective_prices = {}`, `mark_basis = {}`；
  - 若 `positions` 非空：按排序后的持仓合约集合逐一检查 `specs[sym]` 合法性（`multiplier > 0`、`0 < margin_ratio <= 1.0`）与 `prices[sym]`：
    - `settlement_price` 非 `None`、有限且 `> 0` → `effective_prices[sym] = settlement_price`，`mark_basis[sym] = "settlement"`；
    - 否则 `close` 非 `None`、有限且 `> 0` → `effective_prices[sym] = close`，`mark_basis[sym] = "close_fallback"`；
    - 否则抛出 `ValueError(f"合约 {sym} 缺失有效结算价与收盘价，拒绝执行日终结算")`（此时尚未修改任何账户字段）。
- **阶段 2（内存原子提交）**：
  - 以 `effective_prices` 计算 `mtm_unrealized_today` 与 `open_unrealized_pnl`（空仓均为 `0.0`）；
  - `prev_settled = self.settled_balance`；
  - `self.settled_balance = prev_settled + self.realized_mtm_pnl_today + mtm_unrealized_today - self.fees_today`；
  - 对每条持仓结转：`pos.yd_qty += pos.today_qty; pos.today_qty = 0; pos.prev_settlement = effective_prices[pos.symbol]; pos.today_open_avg = None`（**严禁修改 `pos.open_avg_price`**）；
  - 记录当期 `realized_mtm_pnl_today`、`fees_today` 后将其清零，更新 `last_settled_date = trade_date` 且 `current_trade_date = None`；
  - 按 `effective_prices` 重算盘后 `used_margin`、`available_cash` 与 `risk`，返回 `DailySettlementResult`。

#### 2.2.5 序列化与事件确定性重放

- `to_dict()` / `from_dict()`：包含 `schema_version: 1`、`config`（含 `default_per_lot_fee` 与 `default_by_amount_fee`）、`settled_balance`、`realized_mtm_pnl_today`、`fees_today`、`cumulative_realized_open_pnl`、`cumulative_fees`、`current_trade_date`（ISO 字符串或 `None`）、`last_settled_date`（ISO 字符串或 `None`）、`positions`（按 `(symbol, side)` 升序的字典列表）。反序列化 `from_dict()` 严格校验：`schema_version == 1`、配置合法性、无重复 `(symbol, side)` 键、所有资金/均价字段为有限数值（拦截 `NaN`/`Inf`）、持仓今昨仓不变量，以及当 `current_trade_date` 与 `last_settled_date` 均非空时必须满足 `current_trade_date > last_settled_date`。
- `apply_fill_event(event, spec)`：按 `event.fill_price` 与 `event.commission` 直接执行开平仓记账（复用相同的交易日推进、今昨仓拆扣、均价加权与双口径已实现盈亏逻辑，不复检保证金与滑点）；以下任一校验失败均统一 Fail-Closed 抛出 `ValueError`：① 交易日守卫违规（`STALE_TRADE_DATE` / `UNSETTLED_PRIOR_DAY`）；② 规格非法（`multiplier` / `margin_ratio` 无效或合约代码非法）；③ `qty <= 0`、`fill_price <= 0` 或非有限、`commission < 0` 或非有限；④ 开仓事件误带非零 `closed_yd_qty` 或 `closed_today_qty`；⑤ 平仓仓位不足，或事件携带了非零 `closed_yd_qty`/`closed_today_qty` 且与当前持仓拆扣结果不一致。返回的 `FillRecord` 缺失字段按确定性规则填充：`raw_price = event.fill_price`、`slippage_ticks = 0`；单腿（纯开/纯平昨/纯平今）将 `event.commission` 归入对应费用细分字段，混合平仓按 `spec` 有效平昨/平今费率加权比例拆分（若两项费率均为 0 或无拆分依据则细分记 `0.0`，总手续费仍以 `event.commission` 为准）。
- `replay_events(config, events, specs)`：从空白 `FuturesAccount(config)` 起按序应用 `FillEvent` 与 `SettlementEvent`，返回最终账户状态。

### 2.3 供评审的代码设计（for review check）

> 以下为拟新增模块 `backend/app/futures/accounting.py` 的核心函数骨架与决定金融正确性的关键分支（**设计示意，尚未写入生产源码与运行测试**）。评审重点：① 量纲隔离费率降级链与 `Decimal` 滑点对齐；② 交易日状态机守卫与成交后可用资金模拟校验；③ `max_side` 锁仓大边优先与等手成对强平算法；④ `settle_day` 两阶段原子提交与空仓结转；⑤ 双口径盈亏守恒不变量。

```python
# 拟新增文件：backend/app/futures/accounting.py（设计示意，非已实现代码）
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal

from app.futures.specs import FuturesInstrument
from app.futures.symbols import normalize_futures_symbol

_EPS = 1e-9
_BUY_ACTIONS = frozenset({"open_long", "close_short", "close_today_short", "close_yesterday_short"})
_OPEN_ACTIONS = frozenset({"open_long", "open_short"})


def _align_fill_price(
    raw_price: float,
    *,
    action: OrderAction,
    slippage_ticks: int,
    price_tick: float | None,
) -> float | None:
    """Apply directional tick slippage and align to price_tick; returns None if invalid."""
    if not math.isfinite(raw_price) or raw_price <= 0:
        return None
    if price_tick is None:
        return float(raw_price)  # slippage_ticks == 0 已在前置规格校验保证
    sign = 1 if action in _BUY_ACTIONS else -1
    raw_d = Decimal(str(raw_price))
    tick_d = Decimal(str(price_tick))
    shifted = raw_d + (Decimal(sign * slippage_ticks) * tick_d)
    ticks = (shifted / tick_d).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    aligned = float(ticks * tick_d)
    if not math.isfinite(aligned) or aligned <= 0:
        return None
    return aligned


def _calc_commission(
    *,
    spec: FuturesInstrument,
    fill_price: float,
    open_qty: int,
    closed_yd_qty: int,
    closed_today_qty: int,
    fee_multiplier: float,
    default_per_lot_fee: float,
    default_by_amount_fee: float,
) -> tuple[float, float, float, float, bool] | None:
    """BR-04 & BR-07: unit-isolated fee fallback chain (per_lot vs by_amount)."""
    default_rate = default_per_lot_fee if spec.fee_type == "per_lot" else default_by_amount_fee
    fallback = False

    def _rate(leg: Literal["open", "close_yd", "close_today"]) -> float | None:
        nonlocal fallback
        if leg == "open":
            if spec.open_fee is not None:
                return spec.open_fee
            fallback = True
            return default_rate
        if leg == "close_yd":
            if spec.close_fee is not None:
                return spec.close_fee
            fallback = True
            return default_rate
        if spec.close_today_fee is not None:
            return spec.close_today_fee
        fallback = True
        if spec.close_fee is not None:
            return spec.close_fee
        return default_rate

    def _leg_cost(qty: int, rate: float) -> float:
        if qty == 0:
            return 0.0
        if spec.fee_type == "per_lot":
            return qty * rate * fee_multiplier
        return qty * fill_price * float(spec.multiplier) * rate * fee_multiplier

    open_cost = yd_cost = today_cost = 0.0
    for leg_name, leg_qty in (("open", open_qty), ("close_yd", closed_yd_qty), ("close_today", closed_today_qty)):
        if leg_qty <= 0:
            continue
        r = _rate(leg_name)
        if r is None or not math.isfinite(r) or r < 0:
            return None
        cost = _leg_cost(leg_qty, r)
        if leg_name == "open":
            open_cost = cost
        elif leg_name == "close_yd":
            yd_cost = cost
        else:
            today_cost = cost
    return (open_cost + yd_cost + today_cost, open_cost, yd_cost, today_cost, fallback)


def _check_order_trade_date(account: FuturesAccount, trade_date: date) -> RejectReason | None:
    """BR-06: trade-date monotonicity & unsettled-prior-day guard."""
    if account.last_settled_date is not None and trade_date <= account.last_settled_date:
        return "STALE_TRADE_DATE"
    if account.current_trade_date is not None:
        if trade_date < account.current_trade_date:
            return "STALE_TRADE_DATE"
        if trade_date > account.current_trade_date:
            has_unsettled = (
                any(pos.today_qty > 0 for pos in account.positions.values())
                or abs(account.realized_mtm_pnl_today) > _EPS
                or abs(account.fees_today) > _EPS
            )
            if has_unsettled:
                return "UNSETTLED_PRIOR_DAY"
    return None


def _plan_force_liquidation_sketch(
    account: FuturesAccount,
    *,
    specs: Mapping[str, FuturesInstrument],
    mark_prices: Mapping[str, float],
    effective_target: float,
    slippage_ticks: int,
    allow_stale_mark: bool,
) -> list[ForceCloseInstruction]:
    """BR-09: deterministic read-only liquidation plan (frozen marks, price_tick check, large-side/paired)."""
    if slippage_ticks > 0:
        for sym in sorted({k[0] for k in account.positions}):
            spec = _upper_keys(specs).get(sym)
            if spec is None or spec.price_tick is None or not math.isfinite(spec.price_tick) or spec.price_tick <= 0:
                raise ValueError(f"合约 {sym} 缺失有效 price_tick，无法执行带滑点强平模拟")

    sim = account._clone()
    init_snap = sim.snapshot(specs=specs, mark_prices=mark_prices, allow_stale_mark=allow_stale_mark)
    if not init_snap.risk.is_force_close:
        return []
    # 冻结全部持仓合约有效市价，避免循环内平完昨仓后回退价跳变
    resolved_marks = {p.symbol: p.mark_price for p in init_snap.positions}

    instructions: list[ForceCloseInstruction] = []
    last_mergeable = False
    while sim.positions:
        snap = sim.snapshot(specs=specs, mark_prices=resolved_marks, allow_stale_mark=False)
        if not snap.risk.is_bankrupt and snap.risk.risk_ratio < effective_target - _EPS:
            break

        if sim.config.lock_margin_mode == "max_side":
            sym = min(snap.contract_margins.keys(), key=lambda s: (-snap.contract_margins[s], s))
            long_pos = sim.positions.get((sym, "long"))
            short_pos = sim.positions.get((sym, "short"))
            long_qty = long_pos.total_qty if long_pos else 0
            short_qty = short_pos.total_qty if short_pos else 0
            if long_qty > short_qty:
                step_legs, mergeable = [(sym, "long", "close_long")], True
            elif short_qty > long_qty:
                step_legs, mergeable = [(sym, "short", "close_short")], True
            else:
                step_legs, mergeable = [(sym, "long", "close_long"), (sym, "short", "close_short")], False
        else:
            top_pos = min(snap.positions, key=lambda p: (-p.used_margin_single_side, p.symbol, p.side))
            action: OrderAction = "close_long" if top_pos.side == "long" else "close_short"
            step_legs, mergeable = [(top_pos.symbol, top_pos.side, action)], True

        # 对 step_legs 逐腿调用 _align_fill_price（返回 None 时抛 ValueError）、在 sim 上平 1 手，
        # 仅当 mergeable and last_mergeable 且 (symbol, side, action) 相同时合并，否则追加并更新 last_mergeable = mergeable
        _ = (step_legs, mergeable, last_mergeable)
        break
    return instructions


def _settle_day_sketch(
    account: FuturesAccount,
    *,
    trade_date: date,
    specs: Mapping[str, FuturesInstrument] | None,
    prices: Mapping[str, SettlementPriceInput] | None,
) -> DailySettlementResult:
    """BR-06 & BR-08: strict trade-date guard + two-phase atomic commit (supports flat-account settlement)."""
    if account.last_settled_date is not None and trade_date <= account.last_settled_date:
        raise ValueError(f"交易日 {trade_date} 不晚于上次已结算日 {account.last_settled_date}")
    if account.current_trade_date is not None and trade_date != account.current_trade_date:
        raise ValueError(f"结算交易日 {trade_date} 与当前未结转交易日 {account.current_trade_date} 不一致")

    specs_map = specs or {}
    prices_map = prices or {}
    effective_prices: dict[str, float] = {}
    mark_basis: dict[str, MarkBasis] = {}

    # Phase 1: Validate ALL held symbols before ANY mutation
    for sym in sorted({k[0] for k in account.positions}):
        spec = specs_map.get(sym)
        if spec is None or spec.multiplier is None or spec.multiplier <= 0 or spec.margin_ratio is None or not (0 < spec.margin_ratio <= 1.0):
            raise ValueError(f"合约 {sym} 规格缺失或非法，拒绝执行日终结算")
        px_in = prices_map.get(sym)
        if px_in is not None and px_in.settlement_price is not None and math.isfinite(px_in.settlement_price) and px_in.settlement_price > 0:
            effective_prices[sym] = float(px_in.settlement_price)
            mark_basis[sym] = "settlement"
        elif px_in is not None and px_in.close is not None and math.isfinite(px_in.close) and px_in.close > 0:
            effective_prices[sym] = float(px_in.close)
            mark_basis[sym] = "close_fallback"
        else:
            raise ValueError(f"合约 {sym} 结算价与收盘价均缺失或无效，拒绝执行日终结算")

    # Phase 2: Atomic in-memory commit (even when positions is empty)
    mtm_unrealized_today = sum(
        _position_mtm_unrealized(pos, effective_prices[pos.symbol], float(specs_map[pos.symbol].multiplier))
        for pos in account.positions.values()
    )
    prev_settled = account.settled_balance
    account.settled_balance = prev_settled + account.realized_mtm_pnl_today + mtm_unrealized_today - account.fees_today
    for pos in account.positions.values():
        pos.yd_qty += pos.today_qty
        pos.today_qty = 0
        pos.prev_settlement = effective_prices[pos.symbol]
        pos.today_open_avg = None
        # pos.open_avg_price 永久保留不变
    account.realized_mtm_pnl_today = 0.0
    account.fees_today = 0.0
    account.last_settled_date = trade_date
    account.current_trade_date = None
    # 按 effective_prices 重算盘后保证金、可用资金、累计逐笔浮盈与风险度并返回 DailySettlementResult
```

**省略边界说明**：上述代码片段省略了字段完整的 `dataclass` 声明、`to_dict` / `from_dict` 序列化映射样板以及 `_plan_force_liquidation_sketch` 中具体的单手模拟平仓与指令合并赋值语句，其字段约束、状态转换与边界语义已在 2.1.1、2.2.2 与 2.2.3 节完整定义。

## 3. 风险评估

| 风险与触发条件 | 影响 | 缓解措施 | 验证方式 |
| -------------- | ---- | -------- | -------- |
| 浮点尾数误差（如 `price_tick=0.2` 滑点或刚好满仓保证金边界） | 导致误拒单（`INSUFFICIENT_MARGIN`）或长期重放资金漂移 | `fill_price` 使用 `Decimal` 对齐 `price_tick`；保证金与风险度边界比较统一引入 `_EPS = 1e-9` | AC-07、AC-08 满仓临界单测 + AC-11 多步重放误差 `<= 1e-6` |
| `max_side` 锁仓强平时误平小边或只平单边 | 保证金零释放却反扣手续费，导致风控失效甚至死循环 | 强平计划按合约占用保证金排序，不等手先平大边、等手成对平仓（平多 1 + 平空 1），并计入滑点与手续费 | AC-12 场景 A（大边优先）与场景 B（完全锁仓成对平仓）单测 |
| 多合约持仓缺价或跨日漏调 `settle_day` | 高估可用资金超额开仓，或昨日今仓被误按平今高费率扣费 | 多合约缺价默认 Fail-Closed 抛 `ValueError`（仅 `allow_stale_mark=True` 回退并打标）；交易日守卫对跨日未结算拒单 `UNSETTLED_PRIOR_DAY` | AC-12 场景 C（缺价与回退）+ AC-13 场景 B/C/D（交易日守卫）单测 |
| 穿仓（`dynamic_equity < 0`）或空仓零权益时风险度除零 | 触发 `ZeroDivisionError` 或 `plan_force_liquidation` 死循环 | 显式分支处理 `dynamic_equity <= 0` 返回 `math.inf`；强平模拟在全部平仓后强制终止 | AC-08 场景 D（穿仓）与空仓边界单测 |
| 3 位郑商所合约代码触发 `normalize_futures_symbol` 默认系统时钟 | 违反 NFR-01 确定性要求 | 调用 `normalize_futures_symbol(symbol, ref_year=trade_date.year)` 显式传入交易日年份 | 静态检查无 `datetime.now` + 郑商所 3 位代码单测 |

## 4. 任务分解

| 任务 | 关联模块/决策 | 变更文件（新增/修改/删除） | 前置依赖 | 交付物与验收条件 |
| ---- | ------------- | -------------------------- | -------- | ---------------- |
| T1：实现账务数据模型、量纲隔离费率与滑点校验 | 2.1.1, 2.2.1, D3 | 新增 `backend/app/futures/accounting.py` | 无 | 完成配置（含 `default_per_lot_fee` / `default_by_amount_fee`）、持仓、成交、快照（含 `stale_mark_symbols`）、风险、结算、重放事件 `dataclass` 及规格/滑点/费率/交易日守卫纯函数 |
| T2：实现下单拆腿、双口径估值、锁仓强平与逐日盯市 | 2.2.2–2.2.4, D1, D2, D4, D5 | 修改 `backend/app/futures/accounting.py` | T1 | 完成 `FuturesAccount` 的 `apply_order`、`apply_net_target`（含锁仓收敛与成交后可用资金模拟校验）、`snapshot`、`assess_risk`、`plan_force_liquidation`（含 `max_side` 大边优先与成对平仓）、`settle_day`（含空仓结转与两阶段原子提交） |
| T3：实现序列化、事件重放与包导出 | 2.2.5, D6 | 修改 `backend/app/futures/accounting.py`、`backend/app/futures/__init__.py` | T2 | 完成 `to_dict`、`from_dict`、`apply_fill_event`、`replay_events` 及 `__init__.py` 公开导出 |
| T4：编写全量数值断言与边界单测并验证 | AC-01 ~ AC-13, NFR-01 ~ NFR-03, design_review P0/P1/P2 | 新增 `backend/tests/test_futures_accounting.py` | T3 | 完整覆盖 AC-01 ~ AC-13、双口径权益守恒恒等式、穿仓强平终止、评审补充边界（`settle_day` 跨日漏结算抛错、`allow_stale_mark=True` 强平市价冻结与锁仓固定先多后空回退、强平滑点缺 `price_tick`/`fill_price<=0` 抛错、平仓缺他合约市价零污染、`apply_net_target(0)` 锁仓先多后空与 no-op、`from_dict` 完整性校验）及性能基准（`< 0.1ms`）；`uv run pytest tests/test_futures_accounting.py -q`、`uv run ruff check` 与 `git diff --check` 全绿 |
