// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  FuturesAlertBanners,
  FuturesMetricsBar,
  FuturesMissingDataPanel,
} from './FuturesMetricsAndDiagnostics'
import {
  DEFAULT_FUTURES_FORM_STATE,
  FuturesBacktestConfigSection,
} from './FuturesBacktestConfigSection'
import type { FuturesMetrics, FuturesMissingDataReport } from '@/lib/api'

const BASE_METRICS: FuturesMetrics = {
  max_risk_ratio: 0.85,
  avg_margin_ratio: 0.42,
  forced_liquidation_count: 1,
  liquidated: false,
  liquidation_date: null,
  long_pnl: 12500,
  long_trades: 6,
  long_win_rate: 0.6667,
  short_pnl: -3200,
  short_trades: 4,
  short_win_rate: 0.25,
  rollover_count: 2,
  rollover_cost: 480.5,
  close_today_fee: 150,
  close_today_fee_ratio: 0.3,
  total_commission: 500,
  total_slippage: 200,
  close_fallback_days: 2,
  limit_reject_count: 1,
  margin_reject_count: 0,
}

let root: Root | null = null
let container: HTMLDivElement | null = null

function mount(node: React.ReactNode) {
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
  act(() => {
    root!.render(node)
  })
  return container
}

afterEach(() => {
  if (root) {
    act(() => root!.unmount())
    root = null
  }
  if (container) {
    container.remove()
    container = null
  }
})

describe('FuturesMetricsAndDiagnostics', () => {
  it('renders settlement fallback and auto-reduce banners', () => {
    const el = mount(<FuturesAlertBanners metrics={BASE_METRICS} />)
    expect(el.textContent).toContain('个交易日缺失合约结算价')
    expect(el.textContent).toContain('次风险度强平（自动减仓继续）')
  })

  it('renders liquidation termination banner when liquidated', () => {
    const el = mount(
      <FuturesAlertBanners
        metrics={{ ...BASE_METRICS, liquidated: true, liquidation_date: '2026-06-03', max_risk_ratio: 1.12 }}
      />,
    )
    expect(el.textContent).toContain('2026-06-03')
    expect(el.textContent).toContain('全平终止回测')
  })

  it('renders futures metrics KPIs with long/short split and rollover cost', () => {
    const el = mount(<FuturesMetricsBar metrics={BASE_METRICS} />)
    expect(el.textContent).toContain('85.0%')
    expect(el.textContent).toContain('2 次')
    expect(el.textContent).toContain('30.0%')
    expect(el.textContent).toContain('1 / 0')
  })

  it('renders structured missing data report and triggers recovery navigation', () => {
    const onNavigate = vi.fn()
    const report: FuturesMissingDataReport = {
      invalid_symbols: [
        {
          symbol: 'RB999.SHFE',
          reason: '999_index',
          message: 'RB999.SHFE 为品种加权指数，不可直接交易；请改用 888 主连或具体交割合约。',
        },
      ],
      missing_specs: [{ symbol: 'RB2610.SHFE', missing_fields: ['multiplier'] }],
      missing_rollover: [{ main_symbol: 'RB888.SHFE', reason: 'no_rollover_records' }],
      missing_daily_bars: [
        {
          symbol: 'RB2605.SHFE',
          missing_count: 3,
          missing_dates: ['2026-03-02', '2026-03-03', '2026-03-04'],
          date_ranges: ['2026-03-02 ~ 2026-03-04'],
        },
      ],
      missing_minute_bars: [],
      suggestions: ['前往离线导入', '检查数据源设置'],
    }
    const el = mount(<FuturesMissingDataPanel report={report} onNavigate={onNavigate} />)
    expect(el.textContent).toContain('回测中止：缺少必要的期货历史数据')
    expect(el.textContent).toContain('RB999.SHFE 为品种加权指数')
    expect(el.textContent).toContain('RB2605.SHFE 缺失 3 个交易日')

    const buttons = Array.from(el.querySelectorAll('button'))
    const importBtn = buttons.find(b => b.textContent?.includes('前往离线导入'))
    const dsBtn = buttons.find(b => b.textContent?.includes('检查数据源设置'))
    expect(importBtn).toBeDefined()
    expect(dsBtn).toBeDefined()
    act(() => {
      importBtn!.click()
      dsBtn!.click()
    })
    expect(onNavigate).toHaveBeenCalledWith('/settings?tab=import')
    expect(onNavigate).toHaveBeenCalledWith('/settings?tab=data-sources')
  })

  it('renders safely when runtime missing_data report omits optional arrays', () => {
    const partial = {
      missing_daily_bars: [
        {
          symbol: 'RB2610.SHFE',
          missing_count: 1,
          missing_dates: ['2026-04-15'],
          date_ranges: ['2026-04-15'],
        },
      ],
    } as unknown as FuturesMissingDataReport
    const el = mount(<FuturesMissingDataPanel report={partial} />)
    expect(el.textContent).toContain('回测中止：缺少必要的期货历史数据')
    expect(el.textContent).toContain('RB2610.SHFE 缺失 1 个交易日')
  })

  it('shows close_t warning note in FuturesBacktestConfigSection', () => {
    const el = mount(
      <FuturesBacktestConfigSection
        value={DEFAULT_FUTURES_FORM_STATE}
        onChange={vi.fn()}
        entryFill="close_t"
        onEntryFillChange={vi.fn()}
      />,
    )
    expect(el.textContent).toContain('当日收盘价成交假设信号生成与收盘成交同步')
  })
})
