import type { FuturesBacktestParams } from '@/lib/api'

export interface FuturesBacktestFormState extends Required<Omit<FuturesBacktestParams, 'rollover_adjust'>> {
  rollover_adjust: 'back_diff' | 'back_ratio' | 'raw'
}

export const DEFAULT_FUTURES_FORM_STATE: FuturesBacktestFormState = {
  rollover_adjust: 'back_diff',
  roll_timing: 'roll_open',
  position_sizing_mode: 'margin_pct',
  fixed_lots: 1,
  margin_pct_per_trade: 0.2,
  notional_pct_per_trade: 0.5,
  max_margin_ratio: 0.8,
  slippage_ticks: 1,
  fee_multiplier: 1.0,
  lock_margin_mode: 'max_side',
  warning_ratio: 0.8,
  force_close_ratio: 1.0,
  force_close_policy: 'auto_reduce',
  expiry_close_days_before: 0,
}

interface Props {
  value: FuturesBacktestFormState
  onChange: (next: FuturesBacktestFormState) => void
  entryFill?: string
  onEntryFillChange?: (v: 'open_t+1' | 'close_t') => void
  minuteFill?: boolean
  onMinuteFillChange?: (v: boolean) => void
  compact?: boolean
}

export function FuturesBacktestConfigSection({
  value,
  onChange,
  entryFill = 'open_t+1',
  onEntryFillChange,
  minuteFill = false,
  onMinuteFillChange,
  compact = false,
}: Props) {
  const patch = <K extends keyof FuturesBacktestFormState>(
    key: K,
    val: FuturesBacktestFormState[K],
  ) => onChange({ ...value, [key]: val })

  return (
    <div
      className="rounded-lg border border-border/70 bg-muted/20 p-3 space-y-3"
      data-testid="futures-backtest-config"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs font-semibold text-foreground">
          期货多空保证金引擎配置
        </span>
        <span className="rounded bg-primary/10 px-1.5 py-0.5 text-[10px] font-medium text-primary">
          T+0 · 双向保证金
        </span>
      </div>

      {/* 复权与成交/换月时点 */}
      <div className={`grid gap-2.5 ${compact ? 'grid-cols-2' : 'grid-cols-1 sm:grid-cols-2'}`}>
        <label className="flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">主连信号复权方式</span>
          <select
            aria-label="主连信号复权方式"
            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
            value={value.rollover_adjust}
            onChange={(e) =>
              patch('rollover_adjust', e.target.value as FuturesBacktestFormState['rollover_adjust'])
            }
          >
            <option value="back_diff">价差后复权 (back_diff)</option>
            <option value="back_ratio">比率后复权 (back_ratio)</option>
            <option value="raw">不复权 (raw)</option>
          </select>
        </label>

        <label className="flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">换月移仓时点</span>
          <select
            aria-label="换月移仓时点"
            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
            value={value.roll_timing}
            onChange={(e) =>
              patch('roll_timing', e.target.value as FuturesBacktestFormState['roll_timing'])
            }
          >
            <option value="roll_open">换月日开盘价 (默认)</option>
            <option value="roll_close">换月日收盘价</option>
          </select>
        </label>

        {onEntryFillChange && (
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">日线信号成交时点</span>
            <select
              aria-label="日线信号成交时点"
              className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
              value={entryFill === 'close_t' ? 'close_t' : 'open_t+1'}
              onChange={(e) => onEntryFillChange(e.target.value as 'open_t+1' | 'close_t')}
            >
              <option value="open_t+1">次日开盘价 (无未来函数)</option>
              <option value="close_t">当日收盘价</option>
            </select>
          </label>
        )}

        <label className="flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">仓位分配模式</span>
          <select
            aria-label="仓位分配模式"
            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
            value={value.position_sizing_mode}
            onChange={(e) =>
              patch(
                'position_sizing_mode',
                e.target.value as FuturesBacktestFormState['position_sizing_mode'],
              )
            }
          >
            <option value="margin_pct">保证金占比 (默认)</option>
            <option value="fixed_lots">固定手数</option>
            <option value="notional_pct">名义价值占比</option>
          </select>
        </label>
      </div>

      {entryFill === 'close_t' && (
        <div
          className="rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5 text-[11px] text-amber-700 dark:text-amber-300"
          role="note"
        >
          当日收盘价成交假设信号生成与收盘成交同步，实盘可能存在滑点偏差；建议使用「次日开盘价」。
        </div>
      )}

      {/* 仓位参数与滑点/费率 */}
      <div className="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
        {value.position_sizing_mode === 'fixed_lots' && (
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">固定手数 (手)</span>
            <input
              type="number"
              min={1}
              step={1}
              aria-label="固定手数"
              className="mono h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
              value={value.fixed_lots}
              onChange={(e) => patch('fixed_lots', Math.max(1, Number(e.target.value) || 1))}
            />
          </label>
        )}
        {value.position_sizing_mode === 'margin_pct' && (
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">单标的保证金占比 (%)</span>
            <input
              type="number"
              min={1}
              max={100}
              step={5}
              aria-label="单标的保证金占比"
              className="mono h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
              value={Math.round(value.margin_pct_per_trade * 100)}
              onChange={(e) =>
                patch(
                  'margin_pct_per_trade',
                  Math.min(1, Math.max(0.01, (Number(e.target.value) || 20) / 100)),
                )
              }
            />
          </label>
        )}
        {value.position_sizing_mode === 'notional_pct' && (
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">单标的名义占比 (%)</span>
            <input
              type="number"
              min={5}
              max={500}
              step={10}
              aria-label="单标的名义占比"
              className="mono h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
              value={Math.round(value.notional_pct_per_trade * 100)}
              onChange={(e) =>
                patch(
                  'notional_pct_per_trade',
                  Math.max(0.05, (Number(e.target.value) || 50) / 100),
                )
              }
            />
          </label>
        )}

        <label className="flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">最大保证金占用 (%)</span>
          <input
            type="number"
            min={10}
            max={100}
            step={5}
            aria-label="最大保证金占用"
            className="mono h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
            value={Math.round(value.max_margin_ratio * 100)}
            onChange={(e) =>
              patch(
                'max_margin_ratio',
                Math.min(1, Math.max(0.1, (Number(e.target.value) || 80) / 100)),
              )
            }
          />
        </label>

        <label className="flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">滑点跳数 (ticks)</span>
          <input
            type="number"
            min={0}
            step={1}
            aria-label="滑点跳数"
            className="mono h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
            value={value.slippage_ticks}
            onChange={(e) => patch('slippage_ticks', Math.max(0, Number(e.target.value) || 0))}
          />
        </label>

        {!compact && (
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">手续费倍数</span>
            <input
              type="number"
              min={0}
              step={0.1}
              aria-label="手续费倍数"
              className="mono h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
              value={value.fee_multiplier}
              onChange={(e) =>
                patch('fee_multiplier', Math.max(0, Number(e.target.value) || 0))
              }
            />
          </label>
        )}
      </div>

      {/* 保证金模式与强平风控 */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
        <label className="flex flex-col gap-1 text-xs">
          <span className="text-muted-foreground">强平风控策略</span>
          <select
            aria-label="强平风控策略"
            className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
            value={value.force_close_policy}
            onChange={(e) =>
              patch(
                'force_close_policy',
                e.target.value as FuturesBacktestFormState['force_close_policy'],
              )
            }
          >
            <option value="auto_reduce">自动减仓继续 (默认)</option>
            <option value="stop_on_liquidation">爆仓全平终止</option>
          </select>
        </label>

        {!compact && (
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">锁仓保证金模式</span>
            <select
              aria-label="锁仓保证金模式"
              className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
              value={value.lock_margin_mode}
              onChange={(e) =>
                patch(
                  'lock_margin_mode',
                  e.target.value as FuturesBacktestFormState['lock_margin_mode'],
                )
              }
            >
              <option value="max_side">单边大边 (CTP默认)</option>
              <option value="both_sides">双边全额</option>
            </select>
          </label>
        )}
      </div>

      {!compact && (
        <div className="grid grid-cols-3 gap-2.5">
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">预警风险度 (%)</span>
            <input
              type="number"
              min={10}
              max={200}
              step={5}
              aria-label="预警风险度"
              className="mono h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
              value={Math.round(value.warning_ratio * 100)}
              onChange={(e) =>
                patch('warning_ratio', Math.max(0.1, (Number(e.target.value) || 80) / 100))
              }
            />
          </label>
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">强平风险度 (%)</span>
            <input
              type="number"
              min={10}
              max={200}
              step={5}
              aria-label="强平风险度"
              className="mono h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
              value={Math.round(value.force_close_ratio * 100)}
              onChange={(e) =>
                patch(
                  'force_close_ratio',
                  Math.max(value.warning_ratio, (Number(e.target.value) || 100) / 100),
                )
              }
            />
          </label>
          <label className="flex flex-col gap-1 text-xs">
            <span className="text-muted-foreground">到期提前平仓(日)</span>
            <input
              type="number"
              min={0}
              step={1}
              aria-label="到期提前平仓交易日数"
              className="mono h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
              value={value.expiry_close_days_before}
              onChange={(e) =>
                patch('expiry_close_days_before', Math.max(0, Number(e.target.value) || 0))
              }
            />
          </label>
        </div>
      )}

      {onMinuteFillChange && (
        <label className="flex items-center gap-2 text-xs text-foreground cursor-pointer select-none pt-1">
          <input
            type="checkbox"
            checked={minuteFill}
            onChange={(e) => onMinuteFillChange(e.target.checked)}
            className="h-3.5 w-3.5 rounded border-input accent-primary"
          />
          <span>开启期货分钟级精确撮合 (需本地覆盖完整夜盘+日盘分钟分区)</span>
        </label>
      )}
    </div>
  )
}
