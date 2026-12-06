import { describe, expect, it } from 'vitest'
import {
  computeIntradayAverage,
  generateFuturesSessionAxis,
  isFuturesMainSymbol,
  isFuturesSymbol,
  pricePrecisionFromTick,
} from './intraday-chart'
import { minuteRefetchInterval } from './kline'
import type { MinuteKlineRow } from './api'

describe('Futures dynamic intraday session axis (AC-06)', () => {
  it('generates NIGHT_2300 axis with night + day commodity slots and daySplitIndex', () => {
    const axis = generateFuturesSessionAxis('NIGHT_2300')
    expect(axis.times[0]).toBe('21:00')
    expect(axis.daySplitIndex).toBe(121) // 21:00..23:00 inclusive = 121 mins
    expect(axis.times[axis.daySplitIndex! - 1]).toBe('23:00')
    expect(axis.times[axis.daySplitIndex!]).toBe('09:00')
    expect(axis.times).toContain('10:15')
    expect(axis.times).not.toContain('10:20')
    expect(axis.times).toContain('10:30')
    expect(axis.times).toContain('11:30')
    expect(axis.times).not.toContain('12:00')
    expect(axis.times).toContain('13:30')
    expect(axis.times.at(-1)).toBe('15:00')
  })

  it('generates NIGHT_0100 and NIGHT_0230 across midnight without duplicate slots', () => {
    const axis0100 = generateFuturesSessionAxis('NIGHT_0100')
    expect(axis0100.times[0]).toBe('21:00')
    expect(axis0100.times[axis0100.daySplitIndex! - 1]).toBe('01:00')
    expect(axis0100.times[axis0100.daySplitIndex!]).toBe('09:00')
    expect(new Set(axis0100.times).size).toBe(axis0100.times.length)

    const axis0230 = generateFuturesSessionAxis('NIGHT_0230')
    expect(axis0230.times[0]).toBe('21:00')
    expect(axis0230.times[axis0230.daySplitIndex! - 1]).toBe('02:30')
    expect(axis0230.times[axis0230.daySplitIndex!]).toBe('09:00')
    expect(new Set(axis0230.times).size).toBe(axis0230.times.length)
  })

  it('generates pure day axes for DAY_COMMODITY, CFFEX_EQUITY, CFFEX_BOND with null daySplitIndex', () => {
    const dayComm = generateFuturesSessionAxis('DAY_COMMODITY')
    expect(dayComm.daySplitIndex).toBeNull()
    expect(dayComm.times[0]).toBe('09:00')
    expect(dayComm.times.at(-1)).toBe('15:00')

    const eq = generateFuturesSessionAxis('CFFEX_EQUITY')
    expect(eq.daySplitIndex).toBeNull()
    expect(eq.times[0]).toBe('09:30')
    expect(eq.times).toContain('10:20')
    expect(eq.times).toContain('13:00')
    expect(eq.times.at(-1)).toBe('15:00')

    const bond = generateFuturesSessionAxis('CFFEX_BOND')
    expect(bond.daySplitIndex).toBeNull()
    expect(bond.times.at(-1)).toBe('15:15')
  })
})

describe('Futures multiplier average price line (BR-05 / AC-06)', () => {
  it('computes cum_amount / (cum_volume * multiplier) without A-share 100 factor', () => {
    // Multiplier = 10 (e.g. RB): bar 1 vol=100 @ 3500 -> amount=3,500,000; bar 2 vol=200 @ 3530 -> amount=7,060,000
    const bars: MinuteKlineRow[] = [
      { datetime: '2026-04-10 21:01:00', open: 3500, high: 3505, low: 3498, close: 3500, volume: 100, amount: 3_500_000 },
      { datetime: '2026-04-10 21:02:00', open: 3500, high: 3535, low: 3500, close: 3530, volume: 200, amount: 7_060_000 },
    ]
    const avg = computeIntradayAverage(bars, 'futures', 10)
    expect(avg[0]).toBeCloseTo(3500, 6)
    // (3_500_000 + 7_060_000) / ((100 + 200) * 10) = 10_560_000 / 3000 = 3520
    expect(avg[1]).toBeCloseTo(3520, 6)

    // Multiplier = 1000 (e.g. AU / SC)
    const barsAu: MinuteKlineRow[] = [
      { datetime: '2026-04-10 21:01:00', open: 550, high: 552, low: 549, close: 550, volume: 50, amount: 27_500_000 },
    ]
    expect(computeIntradayAverage(barsAu, 'futures', 1000)[0]).toBeCloseTo(550, 6)

    // Multiplier = 300 (e.g. IF)
    const barsIf: MinuteKlineRow[] = [
      { datetime: '2026-04-10 09:31:00', open: 4000, high: 4010, low: 3995, close: 4000, volume: 20, amount: 24_000_000 },
    ]
    expect(computeIntradayAverage(barsIf, 'futures', 300)[0]).toBeCloseTo(4000, 6)
  })

  it('returns all nulls when any row misses amount or multiplier is invalid', () => {
    const barsWithNullAmount: MinuteKlineRow[] = [
      { datetime: '2026-04-10 21:01:00', open: 3500, high: 3505, low: 3498, close: 3500, volume: 100, amount: 3_500_000 },
      { datetime: '2026-04-10 21:02:00', open: 3500, high: 3535, low: 3500, close: 3530, volume: 200, amount: null },
    ]
    expect(computeIntradayAverage(barsWithNullAmount, 'futures', 10)).toEqual([null, null])
    expect(computeIntradayAverage(barsWithNullAmount.slice(0, 1), 'futures', null)).toEqual([null])
    expect(computeIntradayAverage(barsWithNullAmount.slice(0, 1), 'futures', 0)).toEqual([null])
  })

  it('preserves A-share stock average calculation (volume * 100) unchanged', () => {
    const stockBars: MinuteKlineRow[] = [
      { datetime: '2026-04-10 09:31:00', open: 10, high: 10.2, low: 9.9, close: 10, volume: 100, amount: 100_000 },
    ]
    expect(computeIntradayAverage(stockBars, 'stock')[0]).toBeCloseTo(10, 6)
  })
})

describe('Futures helpers & minuteRefetchInterval (P0-2 / P2-1)', () => {
  it('computes precision from price_tick and recognizes futures symbols', () => {
    expect(pricePrecisionFromTick(1)).toBe(0)
    expect(pricePrecisionFromTick(0.5)).toBe(1)
    expect(pricePrecisionFromTick(0.02)).toBe(2)
    expect(pricePrecisionFromTick(0.005)).toBe(3)
    expect(isFuturesSymbol('RB888.SHFE')).toBe(true)
    expect(isFuturesSymbol('000001.SZ')).toBe(false)
    expect(isFuturesMainSymbol('RB888.SHFE')).toBe(true)
    expect(isFuturesMainSymbol('RB2610.SHFE')).toBe(false)
  })

  it('does not stop futures night-session minute polling at 21:05', () => {
    const fn = minuteRefetchInterval(3000)
    const activeNightQuery = {
      state: {
        data: {
          asset_type: 'futures',
          source: 'local',
          date: '2026-04-13',
          active_trading_date: '2026-04-13',
          rows: [{ datetime: '2026-04-10 21:05:00' }],
        },
      },
    }
    expect(fn(activeNightQuery)).toBe(3000)

    const historicalQuery = {
      state: {
        data: {
          asset_type: 'futures',
          source: 'local',
          date: '2026-04-09',
          active_trading_date: '2026-04-13',
          rows: [{ datetime: '2026-04-09 15:00:00' }],
        },
      },
    }
    expect(fn(historicalQuery)).toBe(false)
  })
})
