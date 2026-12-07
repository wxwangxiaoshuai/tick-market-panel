import { AlertTriangle, ShieldAlert, XOctagon } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import type { FuturesMetrics, FuturesMissingDataReport } from '@/lib/api'

function fmtPct(v: number | null | undefined, digits = 1): string {
  if (v == null || !Number.isFinite(v)) return '--'
  return `${(v * 100).toFixed(digits)}%`
}

function fmtMoney(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '--'
  const sign = v > 0 ? '+' : ''
  return `${sign}${v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

export function FuturesAlertBanners({ metrics }: { metrics: FuturesMetrics }) {
  const showFallback = metrics.close_fallback_days > 0
  const showLiquidated = metrics.liquidated
  const showAutoReduce = !metrics.liquidated && metrics.forced_liquidation_count > 0

  if (!showFallback && !showLiquidated && !showAutoReduce) return null

  return (
    <div className="space-y-2" data-testid="futures-alert-banners">
      {showFallback && (
        <div
          className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200"
          role="status"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-500" />
          <span>
            本次回测有 <strong className="mono">{metrics.close_fallback_days}</strong>{' '}
            个交易日缺失合约结算价，已按当日收盘价降级执行逐日盯市。
          </span>
        </div>
      )}
      {showLiquidated && (
        <div
          className="flex items-start gap-2 rounded-lg border border-red-500/50 bg-red-500/10 px-3 py-2 text-xs text-red-800 dark:text-red-200"
          role="alert"
        >
          <XOctagon className="mt-0.5 h-4 w-4 shrink-0 text-red-500" />
          <span>
            账户于 <strong className="mono">{metrics.liquidation_date ?? '--'}</strong>{' '}
            触发强平线并已全平终止回测（最高风险度{' '}
            <strong className="mono">{(metrics.max_risk_ratio * 100).toFixed(1)}%</strong>）。
          </span>
        </div>
      )}
      {showAutoReduce && (
        <div
          className="flex items-start gap-2 rounded-lg border border-orange-500/40 bg-orange-500/10 px-3 py-2 text-xs text-orange-800 dark:text-orange-200"
          role="alert"
        >
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-orange-500" />
          <span>
            回测期间触发 <strong className="mono">{metrics.forced_liquidation_count}</strong>{' '}
            次风险度强平（自动减仓继续），请核查杠杆与保证金设置。
          </span>
        </div>
      )}
    </div>
  )
}

export function FuturesMetricsBar({ metrics }: { metrics: FuturesMetrics }) {
  const riskColor =
    metrics.max_risk_ratio >= 1.0
      ? 'text-red-600 dark:text-red-400'
      : metrics.max_risk_ratio >= 0.8
        ? 'text-amber-600 dark:text-amber-400'
        : 'text-foreground'

  return (
    <div
      className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2 rounded-lg border border-border/70 bg-card/60 p-3"
      data-testid="futures-metrics-bar"
    >
      <div className="space-y-0.5">
        <div className="text-[11px] text-muted-foreground">最高风险度</div>
        <div className={`mono text-sm font-semibold ${riskColor}`}>
          {fmtPct(metrics.max_risk_ratio)}
        </div>
        <div className="mono text-[10px] text-muted-foreground">
          均占 {fmtPct(metrics.avg_margin_ratio)}
        </div>
      </div>

      <div className="space-y-0.5">
        <div className="text-[11px] text-muted-foreground">多头盈亏 / 胜率</div>
        <div
          className={`mono text-sm font-semibold ${
            metrics.long_pnl >= 0 ? 'text-red-500' : 'text-emerald-500'
          }`}
        >
          {fmtMoney(metrics.long_pnl)}
        </div>
        <div className="mono text-[10px] text-muted-foreground">
          {metrics.long_trades} 笔 · {fmtPct(metrics.long_win_rate)}
        </div>
      </div>

      <div className="space-y-0.5">
        <div className="text-[11px] text-muted-foreground">空头盈亏 / 胜率</div>
        <div
          className={`mono text-sm font-semibold ${
            metrics.short_pnl >= 0 ? 'text-red-500' : 'text-emerald-500'
          }`}
        >
          {fmtMoney(metrics.short_pnl)}
        </div>
        <div className="mono text-[10px] text-muted-foreground">
          {metrics.short_trades} 笔 · {fmtPct(metrics.short_win_rate)}
        </div>
      </div>

      <div className="space-y-0.5">
        <div className="text-[11px] text-muted-foreground">移仓次数与成本</div>
        <div className="mono text-sm font-semibold text-foreground">
          {metrics.rollover_count} 次
        </div>
        <div className="mono text-[10px] text-muted-foreground">
          损耗 ¥{metrics.rollover_cost.toFixed(2)}
        </div>
      </div>

      <div className="space-y-0.5">
        <div className="text-[11px] text-muted-foreground">平今手续费占比</div>
        <div className="mono text-sm font-semibold text-foreground">
          {fmtPct(metrics.close_today_fee_ratio)}
        </div>
        <div className="mono text-[10px] text-muted-foreground">
          总费 ¥{metrics.total_commission.toFixed(2)}
        </div>
      </div>

      <div className="space-y-0.5">
        <div className="text-[11px] text-muted-foreground">拒单 (封板 / 保证金)</div>
        <div className="mono text-sm font-semibold text-foreground">
          {metrics.limit_reject_count} / {metrics.margin_reject_count}
        </div>
        <div className="mono text-[10px] text-muted-foreground">
          强平 {metrics.forced_liquidation_count} 次
        </div>
      </div>
    </div>
  )
}

export function FuturesMissingDataPanel({
  report,
  onNavigate,
}: {
  report: FuturesMissingDataReport
  onNavigate?: (path: string) => void
}) {
  let navigate: ((path: string) => void) | null = onNavigate ?? null
  try {
    const routerNav = useNavigate()
    if (!navigate) navigate = (p: string) => routerNav(p)
  } catch {
    // Allow rendering in isolated unit tests without Router context
  }

  const invalidSymbols = report.invalid_symbols ?? []
  const missingSpecs = report.missing_specs ?? []
  const missingRollover = report.missing_rollover ?? []
  const missingDailyBars = report.missing_daily_bars ?? []
  const missingMinuteBars = report.missing_minute_bars ?? []

  return (
    <div
      className="rounded-lg border border-red-500/40 bg-red-500/5 p-4 space-y-3"
      role="alert"
      data-testid="futures-missing-data-panel"
    >
      <div className="space-y-1">
        <div className="flex items-center gap-2 text-sm font-semibold text-red-600 dark:text-red-400">
          <XOctagon className="h-4 w-4 shrink-0" />
          <span>回测中止：缺少必要的期货历史数据</span>
        </div>
        <p className="text-xs text-muted-foreground">
          为防止复权价差或跳空失真，期货回测不降级使用主连价格撮合。请补齐以下数据后重试：
        </p>
      </div>

      {invalidSymbols.length > 0 && (
        <div className="space-y-1">
          <div className="text-xs font-medium text-foreground">不可交易标的</div>
          <ul className="space-y-1 text-xs text-red-700 dark:text-red-300">
            {invalidSymbols.map((item) => (
              <li key={item.symbol} className="rounded bg-red-500/10 px-2.5 py-1.5">
                {item.message}
              </li>
            ))}
          </ul>
        </div>
      )}

      {missingSpecs.length > 0 && (
        <div className="space-y-1">
          <div className="text-xs font-medium text-foreground">缺失合约规格</div>
          <ul className="space-y-1 text-xs text-muted-foreground">
            {missingSpecs.map((item) => (
              <li key={item.symbol} className="mono">
                {item.symbol} 缺少核心字段：{(item.missing_fields ?? []).join(', ')}
              </li>
            ))}
          </ul>
        </div>
      )}

      {missingRollover.length > 0 && (
        <div className="space-y-1">
          <div className="text-xs font-medium text-foreground">缺失换月映射表</div>
          <ul className="space-y-1 text-xs text-muted-foreground">
            {missingRollover.map((item) => (
              <li key={item.main_symbol} className="mono">
                {item.main_symbol} 缺少 futures_rollover 主力换月记录
              </li>
            ))}
          </ul>
        </div>
      )}

      {missingDailyBars.length > 0 && (
        <div className="space-y-1">
          <div className="text-xs font-medium text-foreground">缺失底层合约原始日K</div>
          <ul className="space-y-1 text-xs text-muted-foreground">
            {missingDailyBars.map((item) => (
              <li key={item.symbol} className="mono">
                {item.symbol} 缺失 {item.missing_count} 个交易日（{(item.date_ranges ?? []).join(', ')}）
              </li>
            ))}
          </ul>
        </div>
      )}

      {missingMinuteBars.length > 0 && (
        <div className="space-y-1">
          <div className="text-xs font-medium text-foreground">缺失期货分钟K分区</div>
          <ul className="space-y-1 text-xs text-muted-foreground">
            {missingMinuteBars.map((item) => (
              <li key={item.symbol} className="mono">
                {item.symbol} 缺失 {item.missing_count} 个交易日（{(item.date_ranges ?? []).join(', ')}）
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 pt-1">
        <button
          type="button"
          onClick={() => navigate?.('/settings?tab=import')}
          className="rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90"
        >
          前往离线导入
        </button>
        <button
          type="button"
          onClick={() => navigate?.('/settings?tab=data-sources')}
          className="rounded-md border border-border bg-background px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted"
        >
          检查数据源设置
        </button>
      </div>
    </div>
  )
}
