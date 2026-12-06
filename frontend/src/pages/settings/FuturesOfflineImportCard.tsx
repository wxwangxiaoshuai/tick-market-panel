import { useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  FileSpreadsheet,
  GitBranch,
  Loader2,
  RotateCcw,
  Upload,
} from 'lucide-react'
import {
  api,
  type FuturesApplyResult,
  type FuturesInspectReport,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { toast } from '@/components/Toast'

type DatasetType = 'daily' | 'minute' | 'rollover'
type PeriodType = '1m' | '5m' | '15m' | '30m' | '60m'
type PresetType = 'auto' | 'tqsdk' | 'standard'
type ConflictPolicy = 'overwrite' | 'fill_missing'

const MAX_UPLOAD_BYTES = 50 * 1024 * 1024

const DATASET_OPTIONS: { value: DatasetType; label: string }[] = [
  { value: 'daily', label: '期货日K' },
  { value: 'minute', label: '期货分钟K' },
  { value: 'rollover', label: '主连换月表' },
]

const PERIOD_OPTIONS: { value: PeriodType; label: string }[] = [
  { value: '1m', label: '1分钟' },
  { value: '5m', label: '5分钟' },
  { value: '15m', label: '15分钟' },
  { value: '30m', label: '30分钟' },
  { value: '60m', label: '60分钟' },
]

const PRESET_OPTIONS: { value: PresetType; label: string }[] = [
  { value: 'auto', label: '自动识别表头' },
  { value: 'tqsdk', label: '天勤（TqSdk）导出' },
  { value: 'standard', label: '标准内部格式' },
]

const EXPECTED_FIELDS: Record<DatasetType, { key: string; required: boolean }[]> = {
  daily: [
    { key: 'symbol', required: true },
    { key: 'date', required: true },
    { key: 'open', required: true },
    { key: 'high', required: true },
    { key: 'low', required: true },
    { key: 'close', required: true },
    { key: 'volume', required: true },
    { key: 'amount', required: false },
    { key: 'open_interest', required: false },
    { key: 'settlement_price', required: false },
    { key: 'pre_settlement', required: false },
  ],
  minute: [
    { key: 'symbol', required: true },
    { key: 'datetime', required: true },
    { key: 'open', required: true },
    { key: 'high', required: true },
    { key: 'low', required: true },
    { key: 'close', required: true },
    { key: 'volume', required: true },
    { key: 'amount', required: false },
    { key: 'open_interest', required: false },
  ],
  rollover: [
    { key: 'main_symbol', required: true },
    { key: 'trade_date', required: true },
    { key: 'from_symbol', required: true },
    { key: 'to_symbol', required: true },
    { key: 'roll_gap', required: false },
    { key: 'roll_ratio', required: false },
    { key: 'source', required: false },
  ],
}

export function FuturesOfflineImportCard() {
  const qc = useQueryClient()
  const fileInputRef = useRef<HTMLInputElement | null>(null)

  const [step, setStep] = useState<1 | 2 | 3>(1)
  const [datasetType, setDatasetType] = useState<DatasetType>('daily')
  const [period, setPeriod] = useState<PeriodType>('1m')
  const [preset, setPreset] = useState<PresetType>('auto')
  const [conflictPolicy, setConflictPolicy] = useState<ConflictPolicy>('overwrite')
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [report, setReport] = useState<FuturesInspectReport | null>(null)
  const [columnMap, setColumnMap] = useState<Record<string, string>>({})
  const [applyResult, setApplyResult] = useState<FuturesApplyResult | null>(null)
  const [localError, setLocalError] = useState<string | null>(null)

  const inspectMut = useMutation({
    mutationFn: async (args: { file: File; customMap?: Record<string, string> }) => {
      const fd = new FormData()
      fd.append('file', args.file)
      fd.append('dataset_type', datasetType)
      fd.append('period', period)
      fd.append('preset', preset)
      if (args.customMap && Object.keys(args.customMap).length > 0) {
        fd.append('column_map', JSON.stringify(args.customMap))
      }
      return api.inspectFuturesImport(fd)
    },
    onSuccess: (data) => {
      setLocalError(null)
      setReport(data)
      setColumnMap(data.column_map || {})
      setStep(2)
    },
    onError: (e: Error) => {
      setLocalError(`预检失败：${e.message}`)
    },
  })

  const applyMut = useMutation({
    mutationFn: () => {
      if (!report?.import_token) {
        throw new Error('缺少导入会话 token，请重新选择文件预检')
      }
      return api.applyFuturesImport({
        import_token: report.import_token,
        dataset_type: report.dataset_type,
        period: report.period ?? period,
        preset,
        column_map: columnMap,
        conflict_policy: conflictPolicy,
      })
    },
    onSuccess: (data) => {
      setLocalError(null)
      setApplyResult(data)
      setStep(3)
      qc.invalidateQueries({ queryKey: QK.futuresRollover })
      qc.invalidateQueries({ queryKey: QK.futuresInstruments })
      toast('期货离线数据导入完成', 'success')
    },
    onError: (e: Error) => {
      setLocalError(`导入失败（原有分区未被修改）：${e.message}`)
    },
  })

  const deriveMut = useMutation({
    mutationFn: () => api.deriveFuturesRollover({ confirm_days: 2, conflict_policy: 'overwrite' }),
    onSuccess: (res) => {
      qc.invalidateQueries({ queryKey: QK.futuresRollover })
      toast(
        `已从日K推导主连换月表：处理 ${res.products_processed} 个品种，写入 ${res.events_written} 条记录`,
        'success',
      )
    },
    onError: (e: Error) => {
      toast(`推导主连换月表失败: ${e.message}`, 'error')
    },
  })

  const busy = inspectMut.isPending || applyMut.isPending

  const handleFileChosen = (file: File | null) => {
    if (!file) return
    setLocalError(null)
    const lower = file.name.toLowerCase()
    if (!lower.endsWith('.csv') && !lower.endsWith('.parquet')) {
      setLocalError('仅支持 .csv 或 .parquet 文件。')
      return
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      setLocalError('文件超过 50MB 限制，请使用命令行工具 uv run python -m app.futures.offline_import 导入大文件。')
      return
    }
    setSelectedFile(file)
    inspectMut.mutate({ file })
  }

  const resetWizard = () => {
    setStep(1)
    setSelectedFile(null)
    setReport(null)
    setColumnMap({})
    setApplyResult(null)
    setLocalError(null)
    if (fileInputRef.current) fileInputRef.current.value = ''
  }

  const sampleErrorsText = report?.errors
    .slice(0, 3)
    .map(e => (e.row_no > 0 ? `第 ${e.row_no} 行(${e.field}): ${e.reason}` : `${e.field}: ${e.reason}`))
    .join('；')

  return (
    <section className="rounded-card border border-border bg-surface p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 min-w-0">
          <FileSpreadsheet className="h-4 w-4 text-secondary shrink-0" />
          <h2 className="text-sm font-medium text-foreground whitespace-nowrap">期货离线历史数据导入</h2>
          <span className="text-[10px] text-muted/60 whitespace-nowrap">CSV / Parquet · 两阶段原子写入</span>
        </div>
        <button
          type="button"
          onClick={() => deriveMut.mutate()}
          disabled={deriveMut.isPending || busy}
          className="inline-flex h-8 items-center gap-1.5 rounded-btn border border-border/70 bg-surface px-3 text-xs font-medium text-secondary transition-colors hover:border-border hover:bg-elevated hover:text-foreground disabled:opacity-50 shrink-0"
        >
          {deriveMut.isPending ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <GitBranch className="h-3.5 w-3.5" />
          )}
          从日K推导主连换月表
        </button>
      </div>

      {/* 3-step Stepper indicator */}
      <div className="mb-4 flex flex-wrap items-center gap-2 text-[11px]">
        {[
          { num: 1, label: '1. 选择文件与类型' },
          { num: 2, label: '2. 预览与映射确认' },
          { num: 3, label: '3. 导入结果' },
        ].map(item => (
          <span
            key={item.num}
            className={`whitespace-nowrap rounded-md px-2.5 py-1 font-medium ${
              step === item.num
                ? 'bg-accent/15 text-accent'
                : step > item.num
                  ? 'bg-elevated/60 text-foreground'
                  : 'bg-elevated/30 text-muted/60'
            }`}
          >
            {item.label}
          </span>
        ))}
      </div>

      {localError && (
        <div className="mb-4 flex items-start gap-2 rounded-lg border border-danger/25 bg-danger/5 px-3 py-2.5 text-xs text-danger" role="alert">
          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span className="break-words">{localError}</span>
        </div>
      )}

      {/* Step 1: Select file, dataset type, period, preset */}
      {step === 1 && (
        <div className="space-y-4">
          <div className={`grid grid-cols-1 gap-3 ${datasetType === 'minute' ? 'sm:grid-cols-3' : 'sm:grid-cols-2'}`}>
            <div>
              <label className="mb-1 block text-[11px] text-secondary">数据类型</label>
              <select
                aria-label="期货离线导入数据类型"
                value={datasetType}
                disabled={busy}
                onChange={(e) => setDatasetType(e.target.value as DatasetType)}
                className="w-full rounded-input border border-border bg-base px-2.5 py-1.5 text-xs text-foreground focus:border-accent focus:outline-none"
              >
                {DATASET_OPTIONS.map(opt => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </div>
            {datasetType === 'minute' && (
              <div>
                <label className="mb-1 block text-[11px] text-secondary">分钟周期</label>
                <select
                  aria-label="期货分钟周期"
                  value={period}
                  disabled={busy}
                  onChange={(e) => setPeriod(e.target.value as PeriodType)}
                  className="w-full rounded-input border border-border bg-base px-2.5 py-1.5 text-xs text-foreground focus:border-accent focus:outline-none"
                >
                  {PERIOD_OPTIONS.map(opt => (
                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                  ))}
                </select>
              </div>
            )}
            <div>
              <label className="mb-1 block text-[11px] text-secondary">格式预设</label>
              <select
                aria-label="期货离线导入格式预设"
                value={preset}
                disabled={busy}
                onChange={(e) => setPreset(e.target.value as PresetType)}
                className="w-full rounded-input border border-border bg-base px-2.5 py-1.5 text-xs text-foreground focus:border-accent focus:outline-none"
              >
                {PRESET_OPTIONS.map(opt => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
            </div>
          </div>

          <div
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault()
              if (!busy) handleFileChosen(e.dataTransfer.files?.[0] ?? null)
            }}
            className="flex flex-col items-center justify-center rounded-lg border border-dashed border-border/70 bg-elevated/20 px-4 py-7 text-center transition-colors hover:border-accent/50"
          >
            <input
              ref={fileInputRef}
              type="file"
              accept=".csv,.parquet"
              aria-label="选择期货 CSV 或 Parquet 文件"
              className="hidden"
              disabled={busy}
              onChange={(e) => handleFileChosen(e.target.files?.[0] ?? null)}
            />
            {inspectMut.isPending ? (
              <div className="flex items-center gap-2 text-xs text-accent">
                <Loader2 className="h-4 w-4 animate-spin" />
                正在预检文件并校验代码归一与夜盘交易日…
              </div>
            ) : (
              <>
                <Upload className="mb-2 h-5 w-5 text-muted" />
                <p className="text-xs text-foreground">拖拽 CSV / Parquet 文件到此处，或点击选择文件</p>
                <p className="mt-1 text-[10px] text-muted">
                  Web 单文件上限 50MB；更大文件请使用命令行 <span className="font-mono">uv run python -m app.futures.offline_import</span>
                </p>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => fileInputRef.current?.click()}
                  className="mt-3 rounded-btn bg-accent px-3.5 py-1.5 text-xs font-medium text-white hover:bg-accent/90 disabled:opacity-50"
                >
                  选择文件并预检
                </button>
              </>
            )}
          </div>
        </div>
      )}

      {/* Step 2: Preview, mapping confirmation, conflict policy */}
      {step === 2 && report && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 rounded-lg border border-border/50 bg-elevated/20 p-3 text-xs">
            <div>
              <div className="text-[10px] text-muted">文件名</div>
              <div className="mt-0.5 truncate font-medium text-foreground" title={report.filename}>{report.filename}</div>
            </div>
            <div>
              <div className="text-[10px] text-muted">总行数</div>
              <div className="mt-0.5 font-mono font-medium text-foreground">{report.total_rows}</div>
            </div>
            <div>
              <div className="text-[10px] text-muted">合约数</div>
              <div className="mt-0.5 font-mono font-medium text-foreground">{report.symbols.length}</div>
            </div>
            <div>
              <div className="text-[10px] text-muted">交易日范围</div>
              <div className="mt-0.5 flex flex-wrap items-center gap-x-1 font-mono text-[11px] text-foreground">
                {report.date_range ? (
                  <>
                    <span className="whitespace-nowrap">{report.date_range[0]}</span>
                    <span className="text-muted">~</span>
                    <span className="whitespace-nowrap">{report.date_range[1]}</span>
                  </>
                ) : (
                  '—'
                )}
              </div>
            </div>
          </div>

          {report.warnings.length > 0 && (
            <div className="space-y-1 rounded-lg border border-warning/30 bg-warning/[0.06] px-3 py-2.5 text-[11px] text-warning">
              {report.warnings.map((w, i) => (
                <div key={i} className="flex items-start gap-1.5">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span>{w}</span>
                </div>
              ))}
            </div>
          )}

          {!report.can_apply && (
            <div className="rounded-lg border border-danger/30 bg-danger/5 px-3 py-2.5 text-xs text-danger" role="alert">
              <div className="flex items-start gap-1.5 font-medium">
                <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>
                  预检拦截：发现 {report.errors.length} 行异常数据（{sampleErrorsText || '请检查列映射与数据格式'}）。请修正源文件或调整映射后重新预检，当前无法写入。
                </span>
              </div>
            </div>
          )}

          {/* Column mapping */}
          <div>
            <div className="mb-2 flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-foreground">列映射确认</span>
              {selectedFile && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => inspectMut.mutate({ file: selectedFile, customMap: columnMap })}
                  className="text-[11px] text-accent hover:underline disabled:opacity-50"
                >
                  应用映射并重新预检
                </button>
              )}
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
              {EXPECTED_FIELDS[report.dataset_type].map(f => (
                <div key={f.key} className="min-w-0">
                  <label className="mb-0.5 block text-[10px] text-secondary">
                    <span className="font-mono">{f.key}</span>
                    {f.required && <span className="ml-0.5 text-danger">*</span>}
                  </label>
                  <select
                    aria-label={`映射列 ${f.key}`}
                    value={columnMap[f.key] ?? ''}
                    disabled={busy}
                    onChange={(e) => setColumnMap(prev => ({ ...prev, [f.key]: e.target.value }))}
                    className="w-full rounded-input border border-border bg-base px-2 py-1 text-[11px] font-mono text-foreground focus:border-accent focus:outline-none"
                  >
                    <option value="">（未映射）</option>
                    {report.detected_columns.map(col => (
                      <option key={col} value={col}>{col}</option>
                    ))}
                  </select>
                </div>
              ))}
            </div>
          </div>

          {/* Normalized sample preview */}
          {report.preview_rows.length > 0 && (
            <div className="overflow-x-auto rounded-lg border border-border/50">
              <table className="w-full text-left text-[11px]">
                <thead className="bg-elevated/40 text-muted">
                  <tr>
                    {Object.keys(report.preview_rows[0]).slice(0, 7).map(k => (
                      <th key={k} className="px-2.5 py-1.5 font-mono font-medium">{k}</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/40 font-mono">
                  {report.preview_rows.slice(0, 5).map((row, idx) => (
                    <tr key={idx}>
                      {Object.keys(report.preview_rows[0]).slice(0, 7).map(k => (
                        <td key={k} className="px-2.5 py-1 text-foreground whitespace-nowrap">
                          {row[k] == null ? '—' : String(row[k])}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {/* Conflict policy */}
          <div className="flex flex-wrap items-center gap-4 text-xs">
            <span className="text-secondary">冲突策略：</span>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="radio"
                name="futures-conflict-policy"
                value="overwrite"
                checked={conflictPolicy === 'overwrite'}
                onChange={() => setConflictPolicy('overwrite')}
                disabled={busy}
              />
              <span>覆盖重复行（幂等更新）</span>
            </label>
            <label className="inline-flex items-center gap-1.5 cursor-pointer">
              <input
                type="radio"
                name="futures-conflict-policy"
                value="fill_missing"
                checked={conflictPolicy === 'fill_missing'}
                onChange={() => setConflictPolicy('fill_missing')}
                disabled={busy}
              />
              <span>仅补缺（保留已有数据）</span>
            </label>
          </div>

          <div className="flex items-center justify-end gap-2 pt-2 border-t border-border/50">
            <button
              type="button"
              disabled={busy}
              onClick={resetWizard}
              className="rounded-btn border border-border bg-elevated px-3 py-1.5 text-xs text-secondary hover:text-foreground disabled:opacity-50"
            >
              重新选择文件
            </button>
            <button
              type="button"
              disabled={!report.can_apply || busy}
              onClick={() => applyMut.mutate()}
              className="inline-flex items-center gap-1.5 rounded-btn bg-accent px-4 py-1.5 text-xs font-medium text-white hover:bg-accent/90 disabled:opacity-40"
            >
              {applyMut.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              {applyMut.isPending ? '正在原子写入…' : '确认导入'}
            </button>
          </div>
        </div>
      )}

      {/* Step 3: Result summary */}
      {step === 3 && applyResult && (
        <div className="space-y-3 rounded-lg border border-bear/30 bg-bear/[0.05] p-4">
          <div className="flex items-start gap-2 text-xs text-foreground">
            <CheckCircle2 className="mt-0.5 h-4 w-4 text-bear shrink-0" />
            <p className="leading-relaxed">
              导入完成：写入 <span className="font-mono font-semibold">{applyResult.written}</span> 行
              （新增 <span className="font-mono font-semibold">{applyResult.inserted}</span> 行，
              覆盖 <span className="font-mono font-semibold">{applyResult.overwritten}</span> 行，
              跳过 <span className="font-mono font-semibold">{applyResult.skipped}</span> 行），
              已原子更新 <span className="font-mono font-semibold">{applyResult.partitions.length}</span> 个交易日分区。
            </p>
          </div>
          {applyResult.partitions.length > 0 && (
            <div className="text-[11px] text-secondary font-mono break-all">
              分区：{applyResult.partitions.slice(0, 8).join(', ')}
              {applyResult.partitions.length > 8 ? ` 等共 ${applyResult.partitions.length} 个` : ''}
            </div>
          )}
          <div className="flex justify-end">
            <button
              type="button"
              onClick={resetWizard}
              className="inline-flex items-center gap-1.5 rounded-btn bg-elevated px-3 py-1.5 text-xs text-foreground hover:bg-elevated/80"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              继续导入
            </button>
          </div>
        </div>
      )}
    </section>
  )
}
