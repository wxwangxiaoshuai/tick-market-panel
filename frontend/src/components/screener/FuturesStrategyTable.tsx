import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle } from 'lucide-react'
import type { FuturesSignalDirection, ScreenerResult } from '@/lib/api'

const DIRECTION_META: Record<
  FuturesSignalDirection,
  { label: string; cls: string }
> = {
  entry_long: {
    label: '开多',
    cls: 'border-danger/35 bg-danger/10 text-danger',
  },
  exit_short: {
    label: '平空',
    cls: 'border-danger/25 bg-danger/5 text-danger/90',
  },
  entry_short: {
    label: '开空',
    cls: 'border-bear/35 bg-bear/10 text-bear',
  },
  exit_long: {
    label: '平多',
    cls: 'border-bear/25 bg-bear/5 text-bear/90',
  },
}

const DIRECTION_FILTERS: Array<{ key: 'all' | FuturesSignalDirection; label: string }> = [
  { key: 'all', label: '全部' },
  { key: 'entry_long', label: '开多' },
  { key: 'entry_short', label: '开空' },
  { key: 'exit_long', label: '平多' },
  { key: 'exit_short', label: '平空' },
]

function fmtPrice(v: unknown): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  return v.toFixed(v >= 1000 ? 1 : 2)
}

function fmtPct(v: unknown): { text: string; cls: string } {
  if (typeof v !== 'number' || !Number.isFinite(v)) {
    return { text: '—', cls: 'text-muted' }
  }
  const pct = v * 100
  const sign = pct > 0 ? '+' : ''
  const cls = pct > 0 ? 'text-danger' : pct < 0 ? 'text-bear' : 'text-secondary'
  return { text: `${sign}${pct.toFixed(2)}%`, cls }
}

function fmtInt(v: unknown, signed = false): string {
  if (typeof v !== 'number' || !Number.isFinite(v)) return '—'
  const rounded = Math.round(v)
  const prefix = signed && rounded > 0 ? '+' : ''
  return `${prefix}${rounded.toLocaleString()}`
}

interface Props {
  result: ScreenerResult | null
  strategyName?: string
  loading?: boolean
  error?: string | null
  onRetry?: () => void
  onSelectContract?: (symbol: string, name?: string, navList?: Array<{ symbol: string; name?: string }>) => void
}

export function FuturesStrategyTable({
  result,
  strategyName,
  loading = false,
  error = null,
  onRetry,
  onSelectContract,
}: Props) {
  const [dirFilter, setDirFilter] = useState<'all' | FuturesSignalDirection>('all')

  const rows = useMemo(() => result?.rows ?? [], [result])

  const counts = useMemo(() => {
    const map: Record<string, number> = {
      all: rows.length,
      entry_long: 0,
      entry_short: 0,
      exit_long: 0,
      exit_short: 0,
    }
    for (const r of rows) {
      const dirs: string[] = Array.isArray(r.signal_directions) && r.signal_directions.length > 0
        ? r.signal_directions
        : r.signal_direction
          ? [r.signal_direction]
          : []
      for (const d of dirs) {
        if (d in map) map[d] += 1
      }
    }
    return map
  }, [rows])

  const filteredRows = useMemo(() => {
    if (dirFilter === 'all') return rows
    return rows.filter(r => {
      if (Array.isArray(r.signal_directions) && r.signal_directions.length > 0) {
        return r.signal_directions.includes(dirFilter)
      }
      return r.signal_direction === dirFilter
    })
  }, [rows, dirFilter])

  const navList = useMemo(
    () => filteredRows.map(r => ({ symbol: String(r.symbol), name: r.name ? String(r.name) : undefined })),
    [filteredRows],
  )

  const degradedCount = result?.rollover_adjust_degraded_symbols?.length ?? 0

  if (loading) {
    return (
      <div className="rounded-panel border border-border bg-surface px-4 py-8 text-center text-sm text-muted">
        正在计算期货多空策略…
      </div>
    )
  }

  if (error) {
    return (
      <div className="rounded-panel border border-danger/35 bg-surface px-4 py-6 text-center space-y-2">
        <div className="text-sm text-danger">{error}</div>
        {onRetry && (
          <button
            type="button"
            onClick={onRetry}
            className="inline-flex items-center px-3 py-1 rounded-btn border border-border text-xs text-accent hover:bg-elevated cursor-pointer"
          >
            重试
          </button>
        )}
      </div>
    )
  }

  if (!result) {
    return (
      <div className="rounded-panel border border-dashed border-border bg-surface/40 px-4 py-10 text-center text-sm text-muted">
        点击上方期货策略卡片开始筛选多空信号
      </div>
    )
  }

  return (
    <div className="space-y-2.5">
      {/* 主连复权降级提示条 (COPY-03) */}
      {result.rollover_adjust_degraded && degradedCount > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-btn border border-warning/40 bg-warning/10 px-3 py-2 text-xs text-warning">
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            <span>
              {degradedCount} 个主连合约缺少换月记录，已自动按不复权计算信号。
            </span>
          </div>
          <Link
            to="/data"
            className="underline underline-offset-2 font-medium hover:opacity-80"
          >
            查看数据管理
          </Link>
        </div>
      )}

      {/* 顶栏：策略名 + 日期 + 方向筛选胶囊 */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs text-secondary">
          {strategyName && <span className="font-medium text-primary">{strategyName}</span>}
          <span className="font-mono text-muted">{result.as_of}</span>
          <span className="text-muted">共 {filteredRows.length} 个合约</span>
          {result.rollover_adjust_applied && (
            <span className="rounded border border-border px-1.5 py-0.5 text-[10px] text-muted">
              主连口径：
              {result.rollover_adjust_applied === 'back_diff'
                ? '价差复权'
                : result.rollover_adjust_applied === 'back_ratio'
                  ? '比率复权'
                  : '不复权'}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1">
          {DIRECTION_FILTERS.map(f => {
            const active = dirFilter === f.key
            return (
              <button
                key={f.key}
                type="button"
                onClick={() => setDirFilter(f.key)}
                className={`px-2.5 py-1 rounded-full text-xs border transition-colors cursor-pointer ${
                  active
                    ? 'border-accent/50 bg-accent/10 text-accent font-medium'
                    : 'border-border bg-surface text-muted hover:text-secondary'
                }`}
              >
                {f.label}
                <span className="ml-1 font-mono text-[11px] opacity-80">{counts[f.key] ?? 0}</span>
              </button>
            )
          })}
        </div>
      </div>

      {/* 结果表 */}
      {filteredRows.length === 0 ? (
        <div className="rounded-panel border border-dashed border-border bg-surface/40 px-4 py-10 text-center text-sm text-muted">
          当前条件无命中合约，可调整基础过滤或切换日期重试。
        </div>
      ) : (
        <div className="overflow-x-auto rounded-panel border border-border bg-surface">
          <table className="w-full min-w-[880px] text-xs">
            <thead>
              <tr className="border-b border-border text-[11px] text-muted bg-elevated/40">
                <th className="px-3 py-2 text-left font-medium">方向</th>
                <th className="px-3 py-2 text-left font-medium">合约代码</th>
                <th className="px-3 py-2 text-left font-medium">合约名称</th>
                <th className="px-3 py-2 text-left font-medium">交易所</th>
                <th className="px-3 py-2 text-right font-medium">最新价</th>
                <th className="px-3 py-2 text-right font-medium">昨结涨跌幅</th>
                <th className="px-3 py-2 text-right font-medium">成交量(手)</th>
                <th className="px-3 py-2 text-right font-medium">持仓量(手)</th>
                <th className="px-3 py-2 text-right font-medium">日增仓(手)</th>
                <th className="px-3 py-2 text-right font-medium">距到期</th>
                <th className="px-3 py-2 text-right font-medium">评分</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/50">
              {filteredRows.map(row => {
                const dirs: FuturesSignalDirection[] = (
                  Array.isArray(row.signal_directions) && row.signal_directions.length > 0
                    ? row.signal_directions
                    : row.signal_direction
                      ? [row.signal_direction]
                      : []
                ).filter((d: string): d is FuturesSignalDirection => d in DIRECTION_META)
                const pct = fmtPct(row.change_pct)
                const oiChg = typeof row.oi_change === 'number' && Number.isFinite(row.oi_change) ? row.oi_change : null
                const oiChgCls = oiChg == null ? 'text-muted' : oiChg > 0 ? 'text-danger' : oiChg < 0 ? 'text-bear' : 'text-secondary'
                const price = row.raw_close ?? row.close
                const sym = String(row.symbol ?? '')
                const exchange = row.exchange || (sym.includes('.') ? sym.split('.').pop() : '—')
                return (
                  <tr
                    key={sym}
                    onClick={() => onSelectContract?.(sym, row.name ? String(row.name) : undefined, navList)}
                    className="hover:bg-elevated/60 transition-colors cursor-pointer"
                  >
                    <td className="px-3 py-2">
                      <div className="flex flex-wrap gap-1">
                        {dirs.length > 0 ? (
                          dirs.map(d => (
                            <span
                              key={d}
                              className={`inline-flex items-center px-1.5 py-0.5 rounded border text-[11px] font-medium ${DIRECTION_META[d].cls}`}
                            >
                              {DIRECTION_META[d].label}
                            </span>
                          ))
                        ) : (
                          <span className="text-muted">—</span>
                        )}
                      </div>
                    </td>
                    <td className="px-3 py-2 font-mono font-medium text-primary">{sym}</td>
                    <td className="px-3 py-2 text-secondary">{row.name || '—'}</td>
                    <td className="px-3 py-2 font-mono text-muted">{exchange}</td>
                    <td className="px-3 py-2 text-right font-mono text-primary">{fmtPrice(price)}</td>
                    <td className={`px-3 py-2 text-right font-mono ${pct.cls}`}>{pct.text}</td>
                    <td className="px-3 py-2 text-right font-mono text-secondary">{fmtInt(row.volume)}</td>
                    <td className="px-3 py-2 text-right font-mono text-secondary">{fmtInt(row.open_interest)}</td>
                    <td className={`px-3 py-2 text-right font-mono ${oiChgCls}`}>{fmtInt(row.oi_change, true)}</td>
                    <td className="px-3 py-2 text-right font-mono text-muted">
                      {typeof row.days_to_expire === 'number' ? `${row.days_to_expire} 天` : '—'}
                    </td>
                    <td className="px-3 py-2 text-right font-mono font-medium text-primary">
                      {typeof row.score === 'number' && Number.isFinite(row.score) ? row.score.toFixed(1) : '—'}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
