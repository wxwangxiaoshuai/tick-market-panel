import type { RolloverAdjustMethod } from '@/lib/api'

const FUTURES_EXCHANGES = [
  { key: 'SHFE', label: '上期所' },
  { key: 'DCE', label: '大商所' },
  { key: 'CZCE', label: '郑商所' },
  { key: 'INE', label: '能源中心' },
  { key: 'GFEX', label: '广期所' },
  { key: 'CFFEX', label: '中金所' },
] as const

const CONTRACT_TYPES = [
  { key: 'main', label: '主力连续 (888)' },
  { key: 'index', label: '品种指数 (999)' },
  { key: 'contract', label: '具体交割合约' },
] as const

const ROLLOVER_OPTIONS: Array<{ key: RolloverAdjustMethod; label: string; hint: string }> = [
  { key: 'back_diff', label: '价差复权', hint: '默认推荐，消除换月跳空' },
  { key: 'back_ratio', label: '比率复权', hint: '等比例回溯调整' },
  { key: 'raw', label: '不复权', hint: '保留原始价格' },
]

const ALL_EXCHANGE_KEYS = FUTURES_EXCHANGES.map(e => e.key)

const LABEL_CLS = 'w-[76px] shrink-0 text-[11px] text-secondary'
const INPUT_CLS =
  'h-7 rounded-md border border-border bg-base text-xs font-mono text-primary placeholder:text-muted/40 focus:outline-none focus:border-accent/60 transition-colors'

interface Props {
  basicFilter: Record<string, any>
  onChangeFilter: (key: string, value: any) => void
  rolloverAdjust: RolloverAdjustMethod
  onChangeRolloverAdjust: (method: RolloverAdjustMethod) => void
}

export function FuturesBasicFilterFields({
  basicFilter,
  onChangeFilter,
  rolloverAdjust,
  onChangeRolloverAdjust,
}: Props) {
  const selectedExchanges: string[] = Array.isArray(basicFilter.exchanges) && basicFilter.exchanges.length > 0
    ? basicFilter.exchanges
    : [...ALL_EXCHANGE_KEYS]

  const selectedContractTypes: string[] = Array.isArray(basicFilter.contract_types) && basicFilter.contract_types.length > 0
    ? basicFilter.contract_types
    : ['main']

  const toggleExchange = (ex: string) => {
    const active = selectedExchanges.includes(ex)
    const next = active ? selectedExchanges.filter(x => x !== ex) : [...selectedExchanges, ex]
    onChangeFilter('exchanges', next.length === 0 ? [...ALL_EXCHANGE_KEYS] : next)
  }

  const toggleContractType = (ct: string) => {
    const active = selectedContractTypes.includes(ct)
    const next = active ? selectedContractTypes.filter(x => x !== ct) : [...selectedContractTypes, ct]
    onChangeFilter('contract_types', next.length === 0 ? ['main'] : next)
  }

  const parseNum = (raw: string): number | null => {
    if (raw.trim() === '') return null
    const n = Number(raw)
    return Number.isFinite(n) ? n : null
  }

  return (
    <div className="space-y-2.5">
      {/* 交易所多选 */}
      <div className="flex items-start gap-2">
        <span className={`${LABEL_CLS} pt-1`}>交易所</span>
        <div className="flex flex-wrap gap-1">
          {FUTURES_EXCHANGES.map(ex => {
            const active = selectedExchanges.includes(ex.key)
            return (
              <button
                key={ex.key}
                type="button"
                onClick={() => toggleExchange(ex.key)}
                className={`px-2 py-1 rounded-md text-[11px] font-medium border transition-colors cursor-pointer ${
                  active
                    ? 'border-accent/50 bg-accent/10 text-accent'
                    : 'border-border bg-base text-muted hover:border-accent/30'
                }`}
              >
                {ex.label}
              </button>
            )
          })}
        </div>
      </div>

      {/* 合约类型 */}
      <div className="flex items-start gap-2">
        <span className={`${LABEL_CLS} pt-1`}>合约类型</span>
        <div className="flex flex-wrap gap-1">
          {CONTRACT_TYPES.map(ct => {
            const active = selectedContractTypes.includes(ct.key)
            return (
              <button
                key={ct.key}
                type="button"
                onClick={() => toggleContractType(ct.key)}
                className={`px-2 py-1 rounded-md text-[11px] font-medium border transition-colors cursor-pointer ${
                  active
                    ? 'border-accent/50 bg-accent/10 text-accent'
                    : 'border-border bg-base text-muted hover:border-accent/30'
                }`}
              >
                {ct.label}
              </button>
            )
          })}
        </div>
      </div>

      {/* 成交量 (手) */}
      <div className="flex items-center gap-2">
        <span className={LABEL_CLS}>成交量</span>
        <input
          type="number"
          min={0}
          step={1000}
          placeholder="不限"
          value={basicFilter.volume_min ?? ''}
          onChange={e => onChangeFilter('volume_min', parseNum(e.target.value))}
          className={`${INPUT_CLS} w-[76px] px-2 text-center`}
        />
        <span className="text-[11px] text-muted">~</span>
        <input
          type="number"
          min={0}
          step={1000}
          placeholder="不限"
          value={basicFilter.volume_max ?? ''}
          onChange={e => onChangeFilter('volume_max', parseNum(e.target.value))}
          className={`${INPUT_CLS} w-[76px] px-2 text-center`}
        />
        <span className="text-[11px] text-muted">手</span>
      </div>

      {/* 持仓量 (手) */}
      <div className="flex items-center gap-2">
        <span className={LABEL_CLS}>持仓量</span>
        <input
          type="number"
          min={0}
          step={1000}
          placeholder="不限"
          value={basicFilter.open_interest_min ?? ''}
          onChange={e => onChangeFilter('open_interest_min', parseNum(e.target.value))}
          className={`${INPUT_CLS} w-[76px] px-2 text-center`}
        />
        <span className="text-[11px] text-muted">~</span>
        <input
          type="number"
          min={0}
          step={1000}
          placeholder="不限"
          value={basicFilter.open_interest_max ?? ''}
          onChange={e => onChangeFilter('open_interest_max', parseNum(e.target.value))}
          className={`${INPUT_CLS} w-[76px] px-2 text-center`}
        />
        <span className="text-[11px] text-muted">手</span>
      </div>

      {/* 距到期最少天数 */}
      <div className="flex items-center gap-2">
        <span className={LABEL_CLS}>距到期</span>
        <span className="text-[11px] text-muted">≥</span>
        <input
          type="number"
          min={0}
          step={1}
          placeholder="不限"
          value={basicFilter.min_days_to_expire ?? ''}
          onChange={e => onChangeFilter('min_days_to_expire', parseNum(e.target.value))}
          className={`${INPUT_CLS} w-[76px] px-2 text-center`}
        />
        <span className="text-[10px] text-muted">天（仅对具体交割合约生效，888/999 放行）</span>
      </div>

      {/* 主连换月复权口径 */}
      <div className="flex items-start gap-2 pt-1 border-t border-border/40">
        <span className={`${LABEL_CLS} pt-1`}>主连复权</span>
        <div className="space-y-1">
          <div className="flex flex-wrap gap-1">
            {ROLLOVER_OPTIONS.map(opt => {
              const active = rolloverAdjust === opt.key
              return (
                <button
                  key={opt.key}
                  type="button"
                  onClick={() => onChangeRolloverAdjust(opt.key)}
                  title={opt.hint}
                  className={`px-2 py-1 rounded-md text-[11px] font-medium border transition-colors cursor-pointer ${
                    active
                      ? 'border-accent/50 bg-accent/10 text-accent'
                      : 'border-border bg-base text-muted hover:border-accent/30'
                  }`}
                >
                  {opt.label}
                </button>
              )
            })}
          </div>
          <div className="text-[10px] text-muted/70">
            针对 888 主力连续合约生成信号时的复权方式；缺少换月表时自动降级为不复权。
          </div>
        </div>
      </div>
    </div>
  )
}
