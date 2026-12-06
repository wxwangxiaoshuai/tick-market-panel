import { describe, expect, it } from 'vitest'
import type { CapabilityRoute, ProviderField } from '@/lib/api'
import { DEFAULT_ROUTING, buildProviderRouting } from '@/lib/provider-routing'

/** 与后端能力注册表同形的路由能力 (id = 数据集名, field = 偏好字段)。 */
const CAPS: Pick<CapabilityRoute, 'id' | 'field'>[] = [
  { id: 'daily', field: 'daily_data_provider' },
  { id: 'adj_factor', field: 'adj_factor_provider' },
  { id: 'realtime', field: 'realtime_data_provider' },
  { id: 'minute', field: 'minute_data_provider' },
  { id: 'depth5', field: 'depth5_data_provider' },
  { id: 'financial', field: 'financial_data_provider' },
  { id: 'full_minute', field: 'full_minute_data_provider' },
  { id: 'futures_instruments', field: 'futures_instruments_provider' },
  { id: 'futures_daily', field: 'futures_daily_provider' },
  { id: 'futures_minute', field: 'futures_minute_provider' },
  { id: 'futures_realtime', field: 'futures_realtime_provider' },
]

const EQUITY_FIELDS: ProviderField[] = [
  'daily_data_provider',
  'adj_factor_provider',
  'realtime_data_provider',
  'minute_data_provider',
  'depth5_data_provider',
  'financial_data_provider',
  'full_minute_data_provider',
]

const FUTURES_FIELDS: ProviderField[] = [
  'futures_instruments_provider',
  'futures_daily_provider',
  'futures_minute_provider',
  'futures_realtime_provider',
]

const ALL_FIELDS: ProviderField[] = [...EQUITY_FIELDS, ...FUTURES_FIELDS]

const DEMO = 'demo_source'

describe('buildProviderRouting', () => {
  it('接管声明过的全部能力, 包括 depth5 与 full_minute', () => {
    const routing = buildProviderRouting(
      DEMO,
      ['realtime', 'depth5', 'daily', 'minute', 'full_minute'],
      CAPS,
    )
    expect(routing.daily_data_provider).toBe(DEMO)
    expect(routing.realtime_data_provider).toBe(DEMO)
    expect(routing.minute_data_provider).toBe(DEMO)
    expect(routing.depth5_data_provider).toBe(DEMO)
    expect(routing.full_minute_data_provider).toBe(DEMO)
  })

  it('未声明的能力回落默认源, 不残留上一个数据源', () => {
    const routing = buildProviderRouting(
      DEMO,
      ['realtime', 'depth5', 'daily', 'minute', 'full_minute'],
      CAPS,
    )
    expect(routing.adj_factor_provider).toBe('tickflow')
    expect(routing.financial_data_provider).toBe('tickflow')
  })

  it('每个可路由权益字段都被覆盖且不触碰期货路由', () => {
    const routing = buildProviderRouting(DEMO, [], CAPS)
    for (const field of EQUITY_FIELDS) {
      expect(routing[field], `missing field ${field}`).toBeDefined()
    }
    for (const field of FUTURES_FIELDS) {
      expect(routing[field], `unexpected cross-market field ${field}`).toBeUndefined()
    }
  })

  it('切换权益源时旧权益源能力全部被覆盖且不清空期货路由', () => {
    // 声明 6 项 (无 financial) 的权益源
    const routing = buildProviderRouting(
      DEMO,
      ['realtime', 'depth5', 'daily', 'adj_factor', 'minute', 'full_minute'],
      CAPS,
    )
    expect(routing.adj_factor_provider).toBe(DEMO)
    expect(routing.financial_data_provider).toBe('tickflow')
    expect(Object.keys(routing).sort()).toEqual([...EQUITY_FIELDS].sort())
  })

  it('能力矩阵未加载时 fail-closed 抛错', () => {
    expect(() => buildProviderRouting(DEMO, ['daily'], [])).toThrow(/能力矩阵未加载/)
  })

  it('不可路由能力 (field=null) 被跳过', () => {
    const routing = buildProviderRouting(DEMO, ['daily'], [
      { id: 'daily', field: 'daily_data_provider' },
      { id: 'tickflow_only', field: null },
    ])
    expect(routing.daily_data_provider).toBe(DEMO)
    expect(Object.keys(routing)).toEqual(['daily_data_provider'])
  })

  it('默认路由覆盖全部字段: 权益为 tickflow, 期货为空串', () => {
    expect(Object.keys(DEFAULT_ROUTING).sort()).toEqual([...ALL_FIELDS].sort())
    for (const field of EQUITY_FIELDS) {
      expect(DEFAULT_ROUTING[field]).toBe('tickflow')
    }
    for (const field of FUTURES_FIELDS) {
      expect(DEFAULT_ROUTING[field]).toBe('')
    }
  })

  it('套用期货插件时仅接管期货能力, 绝不覆盖 A 股权益路由', () => {
    const routing = buildProviderRouting(
      'tqsdk',
      ['futures_instruments', 'futures_minute', 'futures_realtime'],
      CAPS,
    )
    expect(routing.futures_instruments_provider).toBe('tqsdk')
    expect(routing.futures_minute_provider).toBe('tqsdk')
    expect(routing.futures_realtime_provider).toBe('tqsdk')
    expect(routing.futures_daily_provider).toBe('')
    expect(Object.keys(routing).sort()).toEqual([...FUTURES_FIELDS].sort())
  })
})
