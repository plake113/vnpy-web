import type { Configuration, Editor, RunRequest } from '@/types/workflow'
import { emptyConfig } from './configuration'
import { localId } from './researchStorage'
import { decimal } from './financial'

const key = 'newone.submitted.v1'
const account = ['initial_capital', 'risk_free_rate_annual'] as const
const costs = ['fee_per_unit', 'slippage'] as const
type Prices = Pick<Configuration, typeof costs[number]>
type Memory = Pick<Configuration, typeof account[number]> & { instruments: Record<string, Prices> }

function read(): Memory | undefined {
  const raw = localStorage.getItem(key)
  if (!raw) return
  const data: Memory = JSON.parse(raw)
  const valid = (v: unknown) => typeof v === 'string' && decimal.test(v)
  if (!data || !account.every(k => valid(data[k])) || !data.instruments
    || typeof data.instruments !== 'object' || Array.isArray(data.instruments)
    || Object.values(data.instruments).some(pair => !pair || !costs.every(k => valid(pair[k])))) {
    throw new Error('提交记忆损坏')
  }
  return data
}

// 与草稿、待确认意图分开，仅在服务端确认受理或重放后写入。
export function rememberSubmission(request: RunRequest) {
  const { initial_capital, risk_free_rate_annual, instrument_key, fee_per_unit, slippage } = request
  const instruments = read()?.instruments ?? {}
  instruments[instrument_key] = { fee_per_unit, slippage }
  localStorage.setItem(key, JSON.stringify({ initial_capital, risk_free_rate_annual, instruments }))
}

function applyMemory(editor: Editor, fields: Partial<Configuration>, includeAccount: boolean) {
  let memory: Memory | undefined
  try { memory = read() } catch { return editor }
  if (!memory) return editor
  const { config } = editor
  const origins = editor.origins ??= {}
  if (includeAccount) for (const k of account) {
    if (k in fields) continue
    config[k] = memory[k]
    origins[k] = '上次已提交'
  }
  const prices = Object.hasOwn(memory.instruments, config.instrument_key) && memory.instruments[config.instrument_key]
  if (prices) for (const k of costs) {
    if (k in fields) continue
    config[k] = prices[k]
    origins[k] = config.instrument_key + ' 上次已提交'
  }
  return editor
}

export function freshEditor(origin: string, values: Partial<Configuration> = {}, note?: string): Editor {
  const config = { ...emptyConfig, ...values }
  const editor = { origin, config, name: '', id: localId(), note }
  // 旧结果缺失的字段也有意义，不能拿新账户或费用填空。
  return config.source_task_id || config.source_run_id ? editor : applyMemory(editor, values, true)
}

export function updateFields(editor: Editor, fields: Partial<Configuration>): Editor {
  const origins = { ...editor.origins }
  const config = { ...editor.config, ...fields }
  const next = { ...editor, config, origins }
  for (const k of Object.keys(fields) as (keyof Configuration)[]) origins[k] = '手动填写'
  if (editor.config.instrument_key === config.instrument_key) return next
  for (const k of [...costs, 'min_trade_unit', 'price_tick', 'automatic_tick'] as const) {
    delete origins[k]
  }
  Object.assign(config, { min_trade_unit: '', price_tick: '', automatic_tick: true, fee_per_unit: '', slippage: '' }, fields)
  return applyMemory(next, fields, false)
}
