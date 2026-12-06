import type { StrategyNotifyEvent } from './api'

export interface StrategyEventMeta {
  label: string
  action: string
  className: string
}

const META: Record<string, StrategyEventMeta> = {
  buy_signal: {
    label: '买入',
    action: '买入信号',
    className: 'text-danger',
  },
  sell_signal: {
    label: '卖出',
    action: '卖出信号',
    className: 'text-bear',
  },
  pool_entry: {
    label: '进入',
    action: '进入策略结果',
    className: 'text-danger',
  },
  pool_exit: {
    label: '移出',
    action: '移出策略结果',
    className: 'text-bear',
  },
  new_entry: {
    label: '进入',
    action: '进入策略结果',
    className: 'text-danger',
  },
  dropped: {
    label: '移出',
    action: '移出策略结果',
    className: 'text-bear',
  },
  entry_long: {
    label: '开多',
    action: '开多信号',
    className: 'text-danger',
  },
  exit_long: {
    label: '平多',
    action: '平多信号',
    className: 'text-bear',
  },
  entry_short: {
    label: '开空',
    action: '开空信号',
    className: 'text-bear',
  },
  exit_short: {
    label: '平空',
    action: '平空信号',
    className: 'text-danger',
  },
}

/** 新建策略监控的默认通知事件: 策略结果(进入/移出), 与后端省略字段时的回填一致 */
export const DEFAULT_STRATEGY_NOTIFY_EVENTS: StrategyNotifyEvent[] = [
  'pool_entry',
  'pool_exit',
]

export const LEGACY_STRATEGY_NOTIFY_EVENTS: StrategyNotifyEvent[] = [
  'pool_entry',
  'pool_exit',
]

export const STRATEGY_NOTIFY_EVENT_OPTIONS: {
  key: StrategyNotifyEvent
  label: string
  group: 'signal' | 'pool'
}[] = [
  { key: 'buy_signal', label: '买入信号', group: 'signal' },
  { key: 'sell_signal', label: '卖出信号', group: 'signal' },
  { key: 'pool_entry', label: '进入策略结果', group: 'pool' },
  { key: 'pool_exit', label: '移出策略结果', group: 'pool' },
]

export const DEFAULT_FUTURES_STRATEGY_NOTIFY_EVENTS: StrategyNotifyEvent[] = [
  'entry_long',
  'entry_short',
]

export const FUTURES_STRATEGY_NOTIFY_EVENT_OPTIONS: {
  key: StrategyNotifyEvent
  label: string
  group: 'long' | 'short'
}[] = [
  { key: 'entry_long', label: '开多信号', group: 'long' },
  { key: 'exit_long', label: '平多信号', group: 'long' },
  { key: 'entry_short', label: '开空信号', group: 'short' },
  { key: 'exit_short', label: '平空信号', group: 'short' },
]

export function strategyEventMeta(type: string): StrategyEventMeta {
  return META[type] ?? {
    label: '事件',
    action: '策略事件',
    className: 'text-secondary',
  }
}

export function strategyName(message: string): string {
  return message.match(/策略「([^」]+)」/)?.[1] ?? ''
}
