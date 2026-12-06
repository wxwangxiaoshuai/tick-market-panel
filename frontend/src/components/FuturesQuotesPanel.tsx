import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Plus,
  Search,
  Settings,
  Star,
  X,
} from 'lucide-react'
import { api, type FuturesQuoteRow } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { pricePrecisionFromTick } from '@/lib/intraday-chart'
import { EmptyState } from '@/components/EmptyState'
import { toast } from '@/components/Toast'
import type { NavItem } from '@/lib/listNav'

const EXCHANGES = [
  { key: 'ALL', label: '全部' },
  { key: 'SHFE', label: '上期所' },
  { key: 'DCE', label: '大商所' },
  { key: 'CZCE', label: '郑商所' },
  { key: 'INE', label: '上期能源' },
  { key: 'GFEX', label: '广期所' },
  { key: 'CFFEX', label: '中金所' },
] as const

type SortField =
  | 'symbol'
  | 'last_price'
  | 'change_pct'
  | 'change'
  | 'pre_settlement'
  | 'volume'
  | 'open_interest'
  | 'oi_change'

function fmtPrice(val: number | null | undefined, tick?: number | null): string {
  if (val == null || !Number.isFinite(val)) return '—'
  const prec = pricePrecisionFromTick(tick)
  return val.toFixed(prec)
}

function fmtSignedPrice(val: number | null | undefined, tick?: number | null): string {
  if (val == null || !Number.isFinite(val)) return '—'
  const prec = pricePrecisionFromTick(tick)
  const sign = val > 0 ? '+' : ''
  return `${sign}${val.toFixed(prec)}`
}

function fmtPct(ratio: number | null | undefined): string {
  if (ratio == null || !Number.isFinite(ratio)) return '—'
  const pct = ratio * 100
  const sign = pct > 0 ? '+' : ''
  return `${sign}${pct.toFixed(2)}%`
}

function fmtLots(val: number | null | undefined, signed = false): string {
  if (val == null || !Number.isFinite(val)) return '—'
  const abs = Math.abs(val)
  const prefix = signed ? (val > 0 ? '+' : val < 0 ? '-' : '') : val < 0 ? '-' : ''
  if (abs >= 10_000) return `${prefix}${(abs / 10_000).toFixed(2)}万`
  return `${prefix}${Math.round(abs).toLocaleString()}`
}

function fmtClock(tsMs: number | null | undefined): string {
  if (!tsMs || !Number.isFinite(tsMs)) return ''
  return new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Shanghai',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(new Date(tsMs))
}

function priceColorClass(val: number | null | undefined): string {
  if (val == null || !Number.isFinite(val) || val === 0) return 'text-secondary'
  return val > 0 ? 'text-up' : 'text-down'
}

interface FuturesQuotesPanelProps {
  mode: 'market' | 'watchlist'
  groupId?: string
  onSelectContract: (symbol: string, name: string, navList: NavItem[]) => void
}

export function FuturesQuotesPanel({
  mode,
  groupId,
  onSelectContract,
}: FuturesQuotesPanelProps) {
  const qc = useQueryClient()
  const [exchange, setExchange] = useState<string>('ALL')
  const [scope, setScope] = useState<'main' | 'all'>('main')
  const [keyword, setKeyword] = useState('')
  const [sortField, setSortField] = useState<SortField>('volume')
  const [sortAsc, setSortAsc] = useState(false)
  const [addQuery, setAddQuery] = useState('')
  const [addDropdownOpen, setAddDropdownOpen] = useState(false)

  const statusQuery = useQuery({
    queryKey: QK.futuresRealtimeStatus,
    queryFn: () => api.futuresRealtimeStatus(),
    placeholderData: prev => prev,
    refetchInterval: 15_000,
  })

  const quotesParams = useMemo(
    () => ({
      exchange,
      scope: mode === 'watchlist' ? ('all' as const) : scope,
      q: keyword.trim() || undefined,
      watchlist_only: mode === 'watchlist',
      group_id: mode === 'watchlist' ? groupId : undefined,
    }),
    [exchange, scope, keyword, mode, groupId],
  )

  const quotesQuery = useQuery({
    queryKey: QK.futuresQuotes({
      exchange: quotesParams.exchange,
      scope: quotesParams.scope,
      q: quotesParams.q,
      watchlistOnly: quotesParams.watchlist_only,
      groupId: quotesParams.group_id,
    }),
    queryFn: () => api.futuresQuotes(quotesParams),
    placeholderData: prev => prev,
  })

  const searchFuturesQuery = useQuery({
    queryKey: QK.instrumentSearch(addQuery.trim(), 'futures'),
    queryFn: () => api.instrumentSearch(addQuery.trim(), 15, 'futures'),
    enabled: mode === 'watchlist' && addQuery.trim().length > 0,
  })

  const updatePrefs = useMutation({
    mutationFn: (payload: { enabled?: boolean; subscribe_main_contracts?: boolean }) =>
      api.updateFuturesRealtimePrefs(payload),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: QK.futuresRealtimeStatus })
      qc.invalidateQueries({ queryKey: QK.preferences })
      if (res.status?.session_state === 'unavailable') {
        toast('未配置期货实时行情源，请前往数据源设置开启', 'error')
      }
    },
    onError: (err: Error) => {
      toast(err.message || '更新期货实时设置失败', 'error')
    },
  })

  const toggleWatchlist = useMutation({
    mutationFn: async ({ symbol, inWatchlist }: { symbol: string; inWatchlist: boolean }) => {
      if (inWatchlist) {
        await api.watchlistRemove(symbol)
      } else {
        await api.watchlistAdd(symbol, '', groupId && groupId !== 'all' && groupId !== 'ungrouped' ? groupId : undefined)
      }
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['futures-quotes'] })
      qc.invalidateQueries({ queryKey: QK.watchlist })
      qc.invalidateQueries({ queryKey: QK.futuresRealtimeStatus })
    },
    onError: (err: Error) => {
      toast(err.message || '更新期货自选失败', 'error')
    },
  })

  const sortedRows = useMemo(() => {
    const raw = quotesQuery.data?.rows ?? []
    const copy = [...raw]
    copy.sort((a, b) => {
      if (sortField === 'symbol') {
        const cmp = a.symbol.localeCompare(b.symbol)
        return sortAsc ? cmp : -cmp
      }
      const av = a[sortField]
      const bv = b[sortField]
      if (av == null && bv == null) return 0
      if (av == null) return 1
      if (bv == null) return -1
      const diff = Number(av) - Number(bv)
      return sortAsc ? diff : -diff
    })
    return copy
  }, [quotesQuery.data?.rows, sortField, sortAsc])

  const navList = useMemo<NavItem[]>(
    () => sortedRows.map(r => ({ symbol: r.symbol, name: r.name })),
    [sortedRows],
  )

  const handleSort = (field: SortField) => {
    if (sortField === field) {
      setSortAsc(v => !v)
    } else {
      setSortField(field)
      setSortAsc(field === 'symbol')
    }
  }

  const st = statusQuery.data
  const state = st?.session_state ?? 'disabled'
  const isLive = state === 'night_trading' || state === 'day_trading'
  const isUnavailable = state === 'unavailable' || (!st?.provider_usable && !st?.provider_name)

  const renderSortIcon = (field: SortField) => {
    if (sortField !== field) return <ArrowUpDown className="h-3 w-3 opacity-35" />
    return sortAsc ? <ArrowUp className="h-3 w-3 text-accent" /> : <ArrowDown className="h-3 w-3 text-accent" />
  }

  return (
    <div className="space-y-3">
      {/* 期货实时状态条与独立开关 (UI-01 / CP-01 ~ CP-07) */}
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 rounded-btn border border-border bg-surface/80 text-xs">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <span className="inline-flex items-center gap-1.5 font-medium">
            <span
              className={`h-2 w-2 rounded-full ${
                isLive
                  ? 'bg-emerald-500 animate-pulse'
                  : state === 'degraded' || state === 'unavailable'
                    ? 'bg-amber-500'
                    : 'bg-muted/50'
              }`}
            />
            {isLive && (
              <span className="text-primary">
                {st?.active_session_label}
                {st?.last_update ? ` · 更新于 ${fmtClock(st.last_update)}` : ''}
              </span>
            )}
            {state === 'closed' && (
              <span className="text-secondary">
                休盘中 · 下次开盘 {st?.next_open ?? '09:00'}
              </span>
            )}
            {state === 'disabled' && <span className="text-muted">期货实时行情已关闭</span>}
            {state === 'unavailable' && (
              <span className="text-amber-500">未配置期货实时行情源，请前往数据源设置开启</span>
            )}
            {state === 'degraded' && (
              <span
                className="inline-flex items-center gap-1 text-amber-500"
                title={st?.degraded_reason ?? undefined}
              >
                <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                期货实时行情拉取异常，当前展示最近一次有效快照
              </span>
            )}
          </span>

          {st && st.enabled && (
            <span
              className={`inline-flex items-center px-1.5 py-0.5 rounded bg-elevated font-mono text-[11px] tabular-nums ${
                st.truncated ? 'text-amber-500 border border-amber-500/30' : 'text-muted'
              }`}
              title={
                st.truncated
                  ? `已订阅 ${st.subscribed_count}/${st.limit} 个合约（超出上限已优先保留当前查看与自选）`
                  : `订阅池 ${st.subscribed_count}/${st.limit}`
              }
            >
              {st.truncated
                ? `已订阅 ${st.subscribed_count}/${st.limit} 个合约（超出上限已优先保留当前查看与自选）`
                : `订阅 ${st.subscribed_count}/${st.limit}`}
            </span>
          )}

          {quotesQuery.data?.trading_date && (
            <span className="text-[11px] text-muted font-mono">
              交易日 {quotesQuery.data.trading_date}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          {(state === 'unavailable' || isUnavailable) && (
            <Link
              to="/settings?tab=data"
              className="inline-flex items-center gap-1 h-6 px-2 rounded-btn border border-amber-500/30 bg-amber-500/10 text-amber-500 hover:bg-amber-500/20 text-[11px] font-medium transition-colors"
            >
              <Settings className="h-3 w-3" />
              前往数据源设置
            </Link>
          )}
          <label className="inline-flex items-center gap-1.5 text-[11px] text-secondary cursor-pointer select-none">
            <input
              type="checkbox"
              className="accent-accent rounded cursor-pointer"
              checked={st?.subscribe_main_contracts ?? true}
              disabled={updatePrefs.isPending}
              onChange={e => updatePrefs.mutate({ subscribe_main_contracts: e.target.checked })}
            />
            主力报价层(888)
          </label>
          <button
            type="button"
            disabled={updatePrefs.isPending}
            onClick={() => updatePrefs.mutate({ enabled: !(st?.enabled ?? false) })}
            className={`inline-flex items-center gap-1.5 h-6 px-2.5 rounded-btn border text-[11px] font-medium transition-colors cursor-pointer disabled:opacity-50 ${
              st?.enabled
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-500 hover:bg-emerald-500/25'
                : 'border-border bg-elevated text-secondary hover:text-primary'
            }`}
          >
            {st?.enabled ? '关闭期货实时' : '开启期货实时'}
          </button>
        </div>
      </div>

      {/* 交易所与合约范围筛选栏 */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1">
          {EXCHANGES.map(ex => (
            <button
              key={ex.key}
              type="button"
              onClick={() => setExchange(ex.key)}
              className={`h-7 px-2.5 rounded-btn text-xs font-medium transition-colors cursor-pointer ${
                exchange === ex.key
                  ? 'bg-accent/15 text-accent border border-accent/30'
                  : 'bg-surface border border-border text-muted hover:text-secondary hover:bg-elevated'
              }`}
            >
              {ex.label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {mode === 'market' && (
            <div className="flex items-center h-7 rounded-btn border border-border overflow-hidden">
              {(['main', 'all'] as const).map(s => (
                <button
                  key={s}
                  type="button"
                  onClick={() => setScope(s)}
                  className={`h-full px-2.5 text-xs font-medium transition-colors cursor-pointer ${
                    scope === s
                      ? 'bg-accent/10 text-accent'
                      : 'text-muted hover:text-secondary hover:bg-elevated'
                  }`}
                >
                  {s === 'main' ? '主力合约' : '全部合约'}
                </button>
              ))}
            </div>
          )}

          {/* 过滤搜索框 */}
          <div className="relative">
            <Search className="h-3.5 w-3.5 text-muted absolute left-2 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              type="text"
              value={keyword}
              onChange={e => setKeyword(e.target.value)}
              placeholder="筛选代码/品种/名称…"
              className="h-7 pl-7 pr-6 w-44 rounded-btn border border-border bg-surface text-xs text-primary placeholder:text-muted focus:outline-none focus:border-accent"
            />
            {keyword && (
              <button
                type="button"
                onClick={() => setKeyword('')}
                className="absolute right-1.5 top-1/2 -translate-y-1/2 text-muted hover:text-primary"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          {/* 自选模式：快捷搜索添加期货合约 */}
          {mode === 'watchlist' && (
            <div className="relative">
              <div className="relative">
                <Plus className="h-3.5 w-3.5 text-accent absolute left-2 top-1/2 -translate-y-1/2 pointer-events-none" />
                <input
                  type="text"
                  value={addQuery}
                  onFocus={() => setAddDropdownOpen(true)}
                  onBlur={() => setTimeout(() => setAddDropdownOpen(false), 180)}
                  onChange={e => { setAddQuery(e.target.value); setAddDropdownOpen(true) }}
                  placeholder="添加期货合约 (如 RB888)…"
                  className="h-7 pl-7 pr-2 w-48 rounded-btn border border-accent/40 bg-surface text-xs text-primary placeholder:text-muted focus:outline-none focus:border-accent"
                />
              </div>
              {addDropdownOpen && addQuery.trim().length > 0 && (
                <div className="absolute right-0 mt-1 w-64 max-h-60 overflow-y-auto rounded-btn border border-border bg-surface shadow-lg z-30">
                  {(searchFuturesQuery.data?.results ?? []).length === 0 ? (
                    <div className="px-3 py-2 text-xs text-muted">
                      {searchFuturesQuery.isFetching ? '搜索中…' : '未匹配到期货合约'}
                    </div>
                  ) : (
                    (searchFuturesQuery.data?.results ?? []).map(item => (
                      <button
                        key={item.symbol}
                        type="button"
                        onMouseDown={e => e.preventDefault()}
                        onClick={() => {
                          toggleWatchlist.mutate({ symbol: item.symbol, inWatchlist: false })
                          setAddQuery('')
                          setAddDropdownOpen(false)
                        }}
                        className="w-full flex items-center justify-between px-3 py-1.5 text-left text-xs hover:bg-elevated cursor-pointer"
                      >
                        <span className="font-mono font-medium text-primary">{item.symbol}</span>
                        <span className="text-muted truncate ml-2">{item.name}</span>
                      </button>
                    ))
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* 期货报价数据表（文华风格：昨结基准、手数成交/持仓、红增绿减） */}
      {quotesQuery.isLoading && sortedRows.length === 0 ? (
        <div className="py-12 text-center text-xs text-muted">加载期货行情中…</div>
      ) : sortedRows.length === 0 ? (
        <div className="flex flex-col items-center">
          <EmptyState
            title={mode === 'watchlist' ? '暂无期货自选合约' : '暂无本地期货行情数据'}
            hint={
              mode === 'watchlist'
                ? '可使用右上角「添加期货合约」搜索加入，或在「策略 → 期货」报价表中点星标加入自选。'
                : '请先在「设置 → 数据源」配置期货合约维表/行情源并同步，或通过离线导入上传历史数据。'
            }
          />
          {mode === 'market' && (
            <Link
              to="/settings?tab=data"
              className="-mt-10 mb-8 inline-flex items-center gap-1.5 h-8 px-3 rounded-btn bg-accent text-white text-xs font-medium hover:bg-accent/90"
            >
              <Settings className="h-3.5 w-3.5" />
              前往数据源设置
            </Link>
          )}
        </div>
      ) : (
        <div className="rounded-btn border border-border bg-surface overflow-x-auto">
          <table className="w-full text-xs border-collapse">
            <thead>
              <tr className="border-b border-border bg-elevated/50 text-muted">
                <th className="py-2 px-3 text-left font-medium sticky left-0 bg-elevated/90 z-10">
                  <button type="button" onClick={() => handleSort('symbol')} className="inline-flex items-center gap-1 cursor-pointer hover:text-primary">
                    合约 / 名称 {renderSortIcon('symbol')}
                  </button>
                </th>
                <th className="py-2 px-2.5 text-right font-medium">
                  <button type="button" onClick={() => handleSort('last_price')} className="inline-flex items-center gap-1 cursor-pointer hover:text-primary">
                    最新价 {renderSortIcon('last_price')}
                  </button>
                </th>
                <th className="py-2 px-2.5 text-right font-medium">
                  <button type="button" onClick={() => handleSort('change_pct')} className="inline-flex items-center gap-1 cursor-pointer hover:text-primary">
                    涨跌幅(昨结) {renderSortIcon('change_pct')}
                  </button>
                </th>
                <th className="py-2 px-2.5 text-right font-medium">
                  <button type="button" onClick={() => handleSort('change')} className="inline-flex items-center gap-1 cursor-pointer hover:text-primary">
                    涨跌额 {renderSortIcon('change')}
                  </button>
                </th>
                <th className="py-2 px-2.5 text-right font-medium">
                  <button type="button" onClick={() => handleSort('pre_settlement')} className="inline-flex items-center gap-1 cursor-pointer hover:text-primary">
                    昨结算价 {renderSortIcon('pre_settlement')}
                  </button>
                </th>
                <th className="py-2 px-2.5 text-right font-medium">
                  <button type="button" onClick={() => handleSort('volume')} className="inline-flex items-center gap-1 cursor-pointer hover:text-primary">
                    成交量(手) {renderSortIcon('volume')}
                  </button>
                </th>
                <th className="py-2 px-2.5 text-right font-medium">
                  <button type="button" onClick={() => handleSort('open_interest')} className="inline-flex items-center gap-1 cursor-pointer hover:text-primary">
                    持仓量(手) {renderSortIcon('open_interest')}
                  </button>
                </th>
                <th className="py-2 px-2.5 text-right font-medium">
                  <button type="button" onClick={() => handleSort('oi_change')} className="inline-flex items-center gap-1 cursor-pointer hover:text-primary">
                    日增仓(手) {renderSortIcon('oi_change')}
                  </button>
                </th>
                <th className="py-2 px-2.5 text-left font-medium">主力映射</th>
                <th className="py-2 px-2 text-center font-medium w-10">自选</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/60">
              {sortedRows.map((row: FuturesQuoteRow) => (
                <tr
                  key={row.symbol}
                  onClick={() => onSelectContract(row.symbol, row.name, navList)}
                  className="hover:bg-elevated/60 transition-colors cursor-pointer"
                >
                  <td className="py-2 px-3 sticky left-0 bg-surface/95">
                    <div className="flex items-center gap-2">
                      <span className="font-mono font-semibold text-primary">{row.symbol}</span>
                      <span className="text-secondary truncate max-w-[120px]">{row.name}</span>
                      {row.days_to_expire != null && row.days_to_expire <= 15 && (
                        <span className="px-1 py-0.2 rounded bg-amber-500/15 text-amber-500 text-[10px] font-medium whitespace-nowrap">
                          剩{row.days_to_expire}天
                        </span>
                      )}
                    </div>
                  </td>
                  <td className={`py-2 px-2.5 text-right font-mono tabular-nums font-semibold ${priceColorClass(row.change)}`}>
                    {fmtPrice(row.last_price, row.price_tick)}
                  </td>
                  <td className={`py-2 px-2.5 text-right font-mono tabular-nums font-medium ${priceColorClass(row.change_pct)}`}>
                    {fmtPct(row.change_pct)}
                  </td>
                  <td className={`py-2 px-2.5 text-right font-mono tabular-nums ${priceColorClass(row.change)}`}>
                    {fmtSignedPrice(row.change, row.price_tick)}
                  </td>
                  <td className="py-2 px-2.5 text-right font-mono tabular-nums text-secondary">
                    <span>{fmtPrice(row.pre_settlement, row.price_tick)}</span>
                    {row.pre_settlement_degraded && (
                      <span className="ml-1 px-1 rounded bg-amber-500/15 text-amber-500 text-[10px]">
                        昨收降级
                      </span>
                    )}
                  </td>
                  <td className="py-2 px-2.5 text-right font-mono tabular-nums text-secondary">
                    {fmtLots(row.volume)}
                  </td>
                  <td className="py-2 px-2.5 text-right font-mono tabular-nums text-secondary">
                    {fmtLots(row.open_interest)}
                  </td>
                  <td className={`py-2 px-2.5 text-right font-mono tabular-nums ${priceColorClass(row.oi_change)}`}>
                    {fmtLots(row.oi_change, true)}
                  </td>
                  <td className="py-2 px-2.5 text-left font-mono text-muted">
                    {row.underlying_symbol ?? '—'}
                  </td>
                  <td className="py-2 px-2 text-center" onClick={e => e.stopPropagation()}>
                    <button
                      type="button"
                      disabled={toggleWatchlist.isPending}
                      onClick={() => toggleWatchlist.mutate({ symbol: row.symbol, inWatchlist: row.in_watchlist })}
                      className={`inline-flex items-center justify-center p-1 rounded hover:bg-elevated cursor-pointer ${
                        row.in_watchlist ? 'text-amber-400' : 'text-muted hover:text-secondary'
                      }`}
                      title={row.in_watchlist ? '移出自选' : '加入自选'}
                    >
                      <Star className={`h-3.5 w-3.5 ${row.in_watchlist ? 'fill-current' : ''}`} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
