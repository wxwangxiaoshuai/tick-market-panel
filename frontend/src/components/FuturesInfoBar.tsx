import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { pricePrecisionFromTick } from '@/lib/intraday-chart'

function fmtPrice(val: number | null | undefined, tick?: number | null): string {
  if (val == null || !Number.isFinite(val)) return '—'
  return val.toFixed(pricePrecisionFromTick(tick))
}

function fmtLots(val: number | null | undefined, signed = false): string {
  if (val == null || !Number.isFinite(val)) return '—'
  const abs = Math.abs(val)
  const prefix = signed ? (val > 0 ? '+' : val < 0 ? '-' : '') : val < 0 ? '-' : ''
  if (abs >= 10_000) return `${prefix}${(abs / 10_000).toFixed(2)}万`
  return `${prefix}${Math.round(abs).toLocaleString()}`
}

export function FuturesInfoBar({ symbol }: { symbol: string }) {
  const { data } = useQuery({
    queryKey: QK.futuresContract(symbol),
    queryFn: () => api.futuresContract(symbol),
    enabled: !!symbol,
    placeholderData: prev => (prev?.symbol === symbol ? prev : undefined),
  })

  if (!data) {
    return (
      <div className="mb-2 px-3 py-2 rounded-lg border border-border/70 bg-surface/70 text-xs text-muted">
        加载合约信息…
      </div>
    )
  }

  const tick = data.price_tick
  const isUp = (data.change ?? 0) > 0
  const isDown = (data.change ?? 0) < 0
  const clr = isUp ? 'text-up' : isDown ? 'text-down' : 'text-secondary'
  const pctStr =
    data.change_pct != null && Number.isFinite(data.change_pct)
      ? `${data.change_pct > 0 ? '+' : ''}${(data.change_pct * 100).toFixed(2)}%`
      : '—'
  const chgStr =
    data.change != null && Number.isFinite(data.change)
      ? `${data.change > 0 ? '+' : ''}${fmtPrice(data.change, tick)}`
      : '—'

  const oiClr =
    data.oi_change != null && data.oi_change !== 0
      ? data.oi_change > 0
        ? 'text-up'
        : 'text-down'
      : 'text-secondary'

  const expireNear = data.days_to_expire != null && data.days_to_expire <= 15
  const expireLabel =
    data.contract_type === 'contract'
      ? data.days_to_expire != null
        ? `距到期 ${data.days_to_expire} 天`
        : data.expire_date ?? '—'
      : '连续'

  return (
    <div className="mb-2.5 rounded-lg border border-border/70 bg-surface/80 px-3 py-2">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        {/* 主价与昨结涨跌幅 */}
        <div className="flex items-baseline gap-2.5 shrink-0">
          <span className={`font-mono text-lg font-bold tabular-nums ${clr}`}>
            {fmtPrice(data.last_price, tick)}
          </span>
          <span className={`font-mono text-xs font-medium tabular-nums ${clr}`}>
            {chgStr} ({pctStr})
          </span>
          <span className="px-1.5 py-0.5 rounded bg-elevated text-[10px] font-mono text-muted">
            {data.exchange}
          </span>
          {data.active_trading_date && (
            <span className="text-[10px] font-mono text-muted">
              交易日 {data.active_trading_date}
            </span>
          )}
        </div>

        {/* 8 项核心规格与风控字段 (自适应换行，兼容 1440px 与 390px) */}
        <div className="grid grid-cols-2 sm:grid-cols-4 lg:flex lg:flex-wrap items-center gap-x-4 gap-y-1 text-[11px]">
          <div className="flex items-center gap-1">
            <span className="text-muted">昨结</span>
            <span className="font-mono tabular-nums text-primary">
              {fmtPrice(data.pre_settlement, tick)}
            </span>
            {data.pre_settlement_degraded && (
              <span className="px-1 rounded bg-amber-500/15 text-amber-500 text-[10px]">
                昨收降级
              </span>
            )}
          </div>

          <div className="flex items-center gap-1">
            <span className="text-muted">涨/跌停</span>
            <span className="font-mono tabular-nums text-up">{fmtPrice(data.limit_up_price, tick)}</span>
            <span className="text-muted">/</span>
            <span className="font-mono tabular-nums text-down">{fmtPrice(data.limit_down_price, tick)}</span>
          </div>

          <div className="flex items-center gap-1">
            <span className="text-muted">持仓</span>
            <span className="font-mono tabular-nums text-primary">{fmtLots(data.open_interest)}手</span>
          </div>

          <div className="flex items-center gap-1">
            <span className="text-muted">日增仓</span>
            <span className={`font-mono tabular-nums ${oiClr}`}>{fmtLots(data.oi_change, true)}手</span>
          </div>

          {data.contract_type === 'main' && (
            <div className="flex items-center gap-1">
              <span className="text-muted">主力映射</span>
              <span className="font-mono text-accent">{data.underlying_symbol ?? '—'}</span>
            </div>
          )}

          <div className="flex items-center gap-1">
            <span className="text-muted">乘数</span>
            <span className="font-mono tabular-nums text-secondary">
              {data.multiplier != null ? `${data.multiplier}/手` : '—'}
            </span>
          </div>

          <div className="flex items-center gap-1">
            <span className="text-muted">保证金</span>
            <span className="font-mono tabular-nums text-secondary">
              {data.margin_ratio != null ? `${(data.margin_ratio * 100).toFixed(1)}%` : '—'}
            </span>
          </div>

          <div className="flex items-center gap-1">
            <span className="text-muted">到期</span>
            <span
              className={`font-mono tabular-nums ${
                expireNear
                  ? 'px-1.5 py-0.2 rounded bg-amber-500/20 text-amber-500 font-semibold'
                  : 'text-secondary'
              }`}
            >
              {expireLabel}
            </span>
          </div>
        </div>
      </div>
    </div>
  )
}
