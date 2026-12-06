import type { MinuteKlineRow, PriceLimitInfo } from '@/lib/api'
import { roundPriceToTick } from '@/lib/format'

export type DailySummary = { date: string; open: number | null; high: number; low: number; close: number }

/** 仅汇总实际收到的分钟，不将缺失开盘价或成交额伪装为真实值。 */
export function summarizeMinutes(data: MinuteKlineRow[]): MinuteKlineRow | null {
  if (!data.length) return null
  return {
    datetime: data[0].datetime,
    open: data[0].open,
    high: Math.max(...data.map(row => row.high)),
    low: Math.min(...data.map(row => row.low)),
    close: data[data.length - 1].close,
    volume: data.reduce((total, row) => total + row.volume, 0),
    amount: data.every(row => row.amount != null && Number.isFinite(row.amount))
      ? data.reduce((total, row) => total + row.amount!, 0) : null,
  }
}

/** 从 datetime 串取 HH:MM。契约: 分钟K datetime 已在后端入口统一为北京墙钟, 前端不做时区换算。 */
export function formatMinuteTime(datetime: string): string {
  const match = datetime.match(/(\d{2}):(\d{2})/)
  if (!match) return datetime.slice(11, 16)
  return `${match[1]}:${match[2]}`
}

export type FuturesSessionProfile =
  | 'DAY_COMMODITY'
  | 'NIGHT_2300'
  | 'NIGHT_0100'
  | 'NIGHT_0230'
  | 'CFFEX_EQUITY'
  | 'CFFEX_BOND'

export interface FuturesSessionAxis {
  times: string[]
  /** 夜盘切入日盘的第一个槽位索引（如 '09:00'）；纯日盘品种为 null */
  daySplitIndex: number | null
}

const FUTURES_SYMBOL_RE = /^[A-Z]{1,2}(888|999|\d{3,4})\.(SHFE|DCE|CZCE|INE|GFEX|CFFEX)$/i

export function isFuturesSymbol(symbol?: string | null): boolean {
  if (!symbol) return false
  return FUTURES_SYMBOL_RE.test(symbol.trim())
}

export function isFuturesMainSymbol(symbol?: string | null): boolean {
  if (!symbol) return false
  return /^[A-Z]{1,2}888\.(SHFE|DCE|CZCE|INE|GFEX|CFFEX)$/i.test(symbol.trim())
}

function rangeMinutes(startH: number, startM: number, endH: number, endM: number): string[] {
  const out: string[] = []
  const start = startH * 60 + startM
  const end = endH * 60 + endM
  for (let m = start; m <= end; m++) {
    const h = Math.floor(m / 60) % 24
    const mm = m % 60
    out.push(`${String(h).padStart(2, '0')}:${String(mm).padStart(2, '0')}`)
  }
  return out
}

const COMMODITY_DAY_SLOTS = [
  ...rangeMinutes(9, 0, 10, 15),
  ...rangeMinutes(10, 30, 11, 30),
  ...rangeMinutes(13, 30, 15, 0),
]

export function generateFuturesSessionAxis(profile: FuturesSessionProfile | string): FuturesSessionAxis {
  switch (profile) {
    case 'DAY_COMMODITY':
      return { times: [...COMMODITY_DAY_SLOTS], daySplitIndex: null }
    case 'NIGHT_2300': {
      const night = rangeMinutes(21, 0, 23, 0)
      return { times: [...night, ...COMMODITY_DAY_SLOTS], daySplitIndex: night.length }
    }
    case 'NIGHT_0100': {
      const night = [...rangeMinutes(21, 0, 23, 59), ...rangeMinutes(0, 0, 1, 0)]
      return { times: [...night, ...COMMODITY_DAY_SLOTS], daySplitIndex: night.length }
    }
    case 'NIGHT_0230': {
      const night = [...rangeMinutes(21, 0, 23, 59), ...rangeMinutes(0, 0, 2, 30)]
      return { times: [...night, ...COMMODITY_DAY_SLOTS], daySplitIndex: night.length }
    }
    case 'CFFEX_EQUITY':
      return {
        times: [...rangeMinutes(9, 30, 11, 30), ...rangeMinutes(13, 0, 15, 0)],
        daySplitIndex: null,
      }
    case 'CFFEX_BOND':
      return {
        times: [...rangeMinutes(9, 30, 11, 30), ...rangeMinutes(13, 0, 15, 15)],
        daySplitIndex: null,
      }
    default:
      return { times: [...COMMODITY_DAY_SLOTS], daySplitIndex: null }
  }
}

export function pricePrecisionFromTick(priceTick?: number | null): number {
  if (priceTick == null || !Number.isFinite(priceTick) || priceTick <= 0) return 2
  const text = priceTick.toFixed(6).replace(/0+$/, '')
  const dot = text.indexOf('.')
  return dot === -1 ? 0 : text.length - dot - 1
}

export function computeIntradayAverage(
  data: MinuteKlineRow[],
  assetType?: 'stock' | 'etf' | 'index' | 'futures',
  multiplier?: number | null,
): (number | null)[] {
  // 指数成交额 / 成交股数是成分股价格口径，不能作为指数点位均线。
  if (assetType === 'index') return data.map(() => null)
  if (assetType === 'futures') {
    if (multiplier == null || !Number.isFinite(multiplier) || multiplier <= 0) {
      return data.map(() => null)
    }
    // 严格遵守 BR-05 / AC-06：任意行缺失有效 amount 时整条均价线置 null 不绘线
    const allAmountValid = data.every(
      row => row.amount != null && Number.isFinite(row.amount) && row.amount >= 0,
    )
    if (!allAmountValid) return data.map(() => null)
    let cumVol = 0
    let cumAmt = 0
    return data.map(row => {
      cumVol += row.volume
      cumAmt += row.amount as number
      return cumVol > 0 ? cumAmt / (cumVol * multiplier) : null
    })
  }
  const result: (number | null)[] = []
  let amount = 0
  let volume = 0
  let hasAmount = true
  for (const row of data) {
    if (typeof row.amount === 'number' && Number.isFinite(row.amount)) {
      amount += row.amount
    } else {
      hasAmount = false
    }
    volume += row.volume * 100
    result.push(hasAmount && volume > 0 ? amount / volume : null)
  }
  return result
}

function generateFullDayTimes(): string[] {
  const times: string[] = []
  for (let hour = 9; hour <= 11; hour++) {
    const startMinute = hour === 9 ? 30 : 0
    const endMinute = hour === 11 ? 30 : 59
    for (let minute = startMinute; minute <= endMinute; minute++) {
      times.push(`${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`)
    }
  }
  for (let hour = 13; hour <= 15; hour++) {
    const endMinute = hour === 15 ? 0 : 59
    for (let minute = 0; minute <= endMinute; minute++) {
      times.push(`${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`)
    }
  }
  return times
}

export const FULL_DAY_TIMES = generateFullDayTimes()

function isValidPrice(v: number | null | undefined): v is number {
  return typeof v === 'number' && Number.isFinite(v) && v > 0
}

export function getLimitPrices(prevClose: number, priceLimit?: PriceLimitInfo, assetType?: string): {
  limitUp: number      // 涨停价 (四舍五入)
  limitDown: number    // 跌停价 (四舍五入)
  upPct: number        // 实际涨停幅度 (如 9.97)
  downPct: number      // 实际跌停幅度 (如 -9.97)
} {
  const pct = priceLimit && Number.isFinite(priceLimit.rate) ? priceLimit.rate : 0.10
  const rawUp = prevClose * (1 + pct)
  const rawDown = prevClose * (1 - pct)
  // 权威价格优先; 兜底按 ETF 0.001 元、股票 0.01 元的报价单位取整。
  const limitUp = isValidPrice(priceLimit?.limit_up)
    ? priceLimit.limit_up
    : roundPriceToTick(rawUp, assetType)
  const limitDown = isValidPrice(priceLimit?.limit_down)
    ? priceLimit.limit_down
    : roundPriceToTick(rawDown, assetType)
  const upPct = (limitUp - prevClose) / prevClose * 100
  const downPct = (limitDown - prevClose) / prevClose * 100
  return { limitUp, limitDown, upPct, downPct }
}
