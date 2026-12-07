import { useSyncExternalStore } from 'react'
import type { FuturesBacktestParams, FuturesMissingDataReport } from './api'
import { fetchRunningTask, reportTaskFinished, reportTaskRunning } from './taskRegistry'

/** Walk-forward 任务管理 (SSE + job_key 回吐 + 重连)。与 robustTask 同构。 */

export interface WFProgress {
  type: string
  done: number
  total: number
  fold: number
}

export interface WFFold {
  index: number
  train_start: string
  train_end: string
  test_start: string
  test_end: string
  best_params: Record<string, any> | null
  is_score: number | null
  oos_objective: number | null
  oos_degraded: boolean | null
  oos_stats: Record<string, any>
}

export interface WFSummary {
  n_folds: number
  compounded_oos_return: number
  avg_is_objective: number | null
  avg_oos_objective: number | null
  degradation: number | null
  consistency: number
  oos_equity_curve: { fold: number; date: string; value: number }[]
}

export interface WalkForwardResult {
  objective: string
  direction: string
  n_folds: number
  n_skipped: number
  n_planned_folds: number
  folds: WFFold[]
  skipped: { index: number; test_start: string; test_end: string; reason: string }[]
  summary: WFSummary
  elapsed_ms: number
}

export interface WalkForwardTask {
  id: number
  isPending: boolean
  result: WalkForwardResult | null
  progress: WFProgress | null
  error: string | null
  missingData?: FuturesMissingDataReport | null
}

export interface StartWalkForwardParams extends FuturesBacktestParams {
  strategy_id: string
  param_grid: Record<string, any>
  objective: string
  train_days: number
  test_days: number
  step_days: number
  params?: Record<string, any> | null       // 未扫描参数固定为用户当前值
  overrides?: Record<string, any> | null     // 策略当前的 basic_filter/信号/风控覆盖
  symbols?: string[] | null
  start?: string | null
  end?: string | null
  mode?: 'position' | 'full'
  asset_type?: 'stock' | 'etf' | 'futures'
  minute_fill?: boolean
}

let current: WalkForwardTask | null = null
const listeners = new Set<() => void>()
let taskSeq = 0
let eventSource: EventSource | null = null
let currentJobKey: string | null = null
let cancelRequested = false
let reconnectAttempts = 0
const MAX_RECONNECT = 5

const RECONNECT_KEY = 'walkforward_reconnect'
const JOB_KEY_KEY = 'walkforward_job_key'

// 跨设备接回: 启动上报注册表, 终态关闭; 重连/SSE/cancel 逻辑零改动。
const TASK_KIND = 'walkforward' as const

/** 终态: 关闭注册表项并清本地重连/取消键。 */
function finishTaskRegistry() {
  const qs = localStorage.getItem(RECONNECT_KEY)
  if (qs) reportTaskFinished(TASK_KIND, { qs })
  localStorage.removeItem(RECONNECT_KEY)
  localStorage.removeItem(JOB_KEY_KEY)
}

function emit() {
  listeners.forEach(fn => fn())
}

function subscribe(fn: () => void) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

function buildQuery(params: Record<string, string | number | boolean | undefined | null>): string {
  const sp = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v != null && v !== '') sp.set(k, String(v))
  }
  return sp.toString()
}

async function connectSSE(url: string): Promise<void> {
  const id = current?.id ?? ++taskSeq

  if (eventSource) {
    eventSource.close()
    eventSource = null
  }

  // HTTP 4xx pre-flight probe (e.g. mode='full' rejected for futures)
  try {
    const probe = await fetch(url, { headers: { Accept: 'text/event-stream' } })
    if (!probe.ok) {
      let message = `walk-forward 请求失败 (${probe.status})`
      let missingData: FuturesMissingDataReport | null = null
      try {
        const body = await probe.json()
        if (typeof body?.detail === 'string') {
          message = body.detail
        } else if (body?.detail && typeof body.detail === 'object') {
          message = body.detail.message ?? message
          missingData = body.detail.missing_data ?? null
        }
      } catch { /* ignore */ }
      await probe.body?.cancel().catch(() => {})
      if (current?.id === id) {
        current = { ...current, isPending: false, error: message, missingData }
        emit()
        finishTaskRegistry()
      }
      return
    }
    await probe.body?.cancel().catch(() => {})
  } catch { /* fallback to EventSource */ }

  const es = new EventSource(url)
  eventSource = es

  es.addEventListener('job', (e: MessageEvent) => {
    reconnectAttempts = 0
    try {
      const key = JSON.parse(e.data)?.key
      if (key) {
        currentJobKey = key
        localStorage.setItem(JOB_KEY_KEY, key)
        // 竞态: stop 在拿到 key 前被点过 -> 补发 cancel 真正停后端任务, 再收尾关闭。
        if (cancelRequested) {
          postCancel(key)
          es.close()
          eventSource = null
          currentJobKey = null
          finishTaskRegistry()
        }
      }
    } catch { /* ignore */ }
  })

  es.addEventListener('progress', (e: MessageEvent) => {
    if (current?.id !== id) return
    reconnectAttempts = 0
    try {
      const prog = JSON.parse(e.data) as WFProgress
      current = { ...current, progress: prog }
      emit()
    } catch { /* ignore */ }
  })

  es.addEventListener('done', (e: MessageEvent) => {
    if (current?.id !== id) return
    try {
      const result = JSON.parse(e.data) as WalkForwardResult
      current = { ...current, isPending: false, result, error: null }
      emit()
    } catch {
      current = { ...current, isPending: false, error: '结果解析失败' }
      emit()
    }
    es.close()
    eventSource = null
    currentJobKey = null
    finishTaskRegistry()
  })

  es.addEventListener('error', (e: MessageEvent) => {
    if (current?.id !== id) return
    if (e.data) {
      try {
        const parsed = JSON.parse(e.data)
        const msg = parsed?.message ?? 'walk-forward 出错'
        const missingData = (parsed?.missing_data ?? null) as FuturesMissingDataReport | null
        current = { ...current, isPending: false, error: msg, missingData }
        emit()
      } catch {
        current = { ...current, isPending: false, error: 'walk-forward 出错', missingData: null }
        emit()
      }
      es.close()
      eventSource = null
      currentJobKey = null
      finishTaskRegistry()
      return
    }
    // 无 data: 连接异常断开。EventSource 自动重连, 设上限避免网络长断时无限 pending。
    if (current?.id === id) {
      reconnectAttempts += 1
      if (reconnectAttempts > MAX_RECONNECT) {
        es.close()
        eventSource = null
        // 清 localStorage: 否则刷新页面 tryReconnect 会重连到这个已放弃的任务。
        finishTaskRegistry()
        current = { ...current, isPending: false, error: '连接中断, 重连多次失败' }
        emit()
      }
    }
  })
}

/** 调后端 cancel (按回吐的 job_key)。 */
function postCancel(jobKey: string): void {
  fetch('/api/backtest/walkforward/cancel', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ job_key: jobKey }),
  }).catch(() => {})
}

export function startWalkForward(params: StartWalkForwardParams): void {
  if (eventSource) {
    eventSource.close()
    eventSource = null
  }

  cancelRequested = false
  currentJobKey = null
  reconnectAttempts = 0
  const id = ++taskSeq
  current = { id, isPending: true, result: null, progress: null, error: null, missingData: null }
  emit()

  const futuresQuery = params.asset_type === 'futures'
    ? {
        asset_type: params.asset_type,
        minute_fill: params.minute_fill ? 1 : undefined,
        rollover_adjust: params.rollover_adjust ?? undefined,
        roll_timing: params.roll_timing,
        position_sizing_mode: params.position_sizing_mode,
        fixed_lots: params.fixed_lots,
        margin_pct_per_trade: params.margin_pct_per_trade,
        notional_pct_per_trade: params.notional_pct_per_trade,
        max_margin_ratio: params.max_margin_ratio,
        slippage_ticks: params.slippage_ticks,
        fee_multiplier: params.fee_multiplier,
        lock_margin_mode: params.lock_margin_mode,
        warning_ratio: params.warning_ratio,
        force_close_ratio: params.force_close_ratio,
        force_close_policy: params.force_close_policy,
        expiry_close_days_before: params.expiry_close_days_before,
      }
    : params.asset_type && params.asset_type !== 'stock'
      ? { asset_type: params.asset_type }
      : {}

  const qs = buildQuery({
    strategy_id: params.strategy_id,
    param_grid: JSON.stringify(params.param_grid),
    objective: params.objective,
    train_days: params.train_days,
    test_days: params.test_days,
    step_days: params.step_days,
    params: params.params ? JSON.stringify(params.params) : undefined,
    overrides: params.overrides ? JSON.stringify(params.overrides) : undefined,
    symbols: params.symbols?.join(','),
    start: params.start ?? undefined,
    end: params.end ?? undefined,
    mode: params.mode,
    ...futuresQuery,
  })

  localStorage.setItem(RECONNECT_KEY, qs)
  reportTaskRunning(TASK_KIND, { qs }, params.strategy_id)
  connectSSE(`/api/backtest/walkforward/stream?${qs}`)
}

export function stopWalkForward(): void {
  // 竞态: job_key 未到手时保持 SSE 打开, 等 job 事件补发 cancel (关 SSE 不停后端 daemon 线程)。
  cancelRequested = true
  const jobKey = currentJobKey ?? localStorage.getItem(JOB_KEY_KEY)
  if (jobKey) {
    postCancel(jobKey)
    if (eventSource) { eventSource.close(); eventSource = null }
    currentJobKey = null
    finishTaskRegistry()
  } else if (eventSource) {
    const es = eventSource
    // job_key 始终没到手(job 事件未达): 5 秒后放弃并清 localStorage, 避免刷新重连到未取消任务。
    // (若期间 job 到达, job handler 已 postCancel+清storage 并置 eventSource=null, 下面条件不成立跳过)
    setTimeout(() => {
      if (es === eventSource) {
        es.close(); eventSource = null
        finishTaskRegistry()
      }
    }, 5000)
  }
  if (current?.isPending) {
    current = { ...current, isPending: false, error: '已取消' }
    emit()
  }
}

export function clearWalkForward(): void {
  current = null
  emit()
}

/** 换设备接回: 本地无键时从服务端注册表找 running 任务, 回填本地键并走原有重连。 */
async function adoptFromServer() {
  if (current && !current.error && !current.result) return // 本机已有活动任务
  const task = await fetchRunningTask(TASK_KIND)
  const qs = typeof task?.payload?.qs === 'string' ? task.payload.qs : ''
  if (!qs || localStorage.getItem(RECONNECT_KEY)) return
  localStorage.setItem(RECONNECT_KEY, qs)
  tryReconnectWalkForward()
}

export function tryReconnectWalkForward(): boolean {
  const qs = localStorage.getItem(RECONNECT_KEY)
  if (!qs) {
    void adoptFromServer()
    return false
  }
  const id = ++taskSeq
  current = { id, isPending: true, result: null, progress: null, error: null, missingData: null }
  emit()
  connectSSE(`/api/backtest/walkforward/stream?${qs}`)
  return true
}

export function useWalkForwardTask(): WalkForwardTask | null {
  return useSyncExternalStore(subscribe, () => current, () => null)
}
