import type { CapabilityRoute, ProviderField } from '@/lib/api'

/** 权益能力默认生效源。 */
export const EQUITY_DEFAULT_ROUTING: Partial<Record<ProviderField, string>> = {
  daily_data_provider: 'tickflow',
  adj_factor_provider: 'tickflow',
  minute_data_provider: 'tickflow',
  full_minute_data_provider: 'tickflow',
  depth5_data_provider: 'tickflow',
  realtime_data_provider: 'tickflow',
  financial_data_provider: 'tickflow',
}

/** 期货能力默认生效源 (未配置空串, 不耦合 TickFlow)。 */
export const FUTURES_DEFAULT_ROUTING: Partial<Record<ProviderField, string>> = {
  futures_instruments_provider: '',
  futures_daily_provider: '',
  futures_minute_provider: '',
  futures_realtime_provider: '',
}

/** 全部可路由偏好字段的默认生效源。 */
export const DEFAULT_ROUTING: Record<ProviderField, string> = {
  ...(EQUITY_DEFAULT_ROUTING as Record<ProviderField, string>),
  ...(FUTURES_DEFAULT_ROUTING as Record<ProviderField, string>),
}

function marketOfCap(cap: Pick<CapabilityRoute, 'id'> & Partial<Pick<CapabilityRoute, 'market'>>): 'equity' | 'futures' {
  if (cap.market === 'futures' || cap.market === 'equity') return cap.market
  return cap.id.startsWith('futures_') ? 'futures' : 'equity'
}

/**
 * 计算「一键套用」的目标路由: 仅覆盖该源所涉市场 (equity / futures) 内的能力 ——
 * 声明了数据集的由该源接管，同市场未声明的回落默认源，另一市场的路由保持不动
 * (并行路由、互不抢占)。
 *
 * 矩阵未加载时 fail-closed 抛错, 而不是把全部路由重置成默认源。
 */
export function buildProviderRouting(
  provider: string,
  datasets: readonly string[],
  capabilities: readonly (Pick<CapabilityRoute, 'id' | 'field'> & Partial<Pick<CapabilityRoute, 'default' | 'market'>>)[],
): Partial<Record<ProviderField, string>> {
  if (!capabilities.length) {
    throw new Error('能力矩阵未加载, 无法套用数据源, 请稍后重试')
  }
  const supported = new Set(datasets)
  const targetMarkets = new Set<'equity' | 'futures'>()
  for (const cap of capabilities) {
    if (cap.field && supported.has(cap.id)) {
      targetMarkets.add(marketOfCap(cap))
    }
  }
  if (targetMarkets.size === 0) {
    targetMarkets.add('equity')
  }

  const routing: Partial<Record<ProviderField, string>> = {}
  for (const cap of capabilities) {
    if (!cap.field) continue // 不可路由能力 (仅 TickFlow 提供) 没有偏好字段
    if (!targetMarkets.has(marketOfCap(cap))) continue // 跨市场隔离: 不触碰另一市场路由
    const fallback = cap.default ?? DEFAULT_ROUTING[cap.field]
    routing[cap.field] = supported.has(cap.id) ? provider : fallback
  }
  return routing
}
