import type { Report, TaskDetail } from '@/types/backtest'
import type { Configuration, RunRequest, Strategy } from '@/types/workflow'
import type { ApiError } from '@/utils/errors'

export const emptyConfig: Configuration = {
  strategy_id: '', strategy_version: '', strategy_parameters: {}, instrument_key: '',
  start_date: '', end_date: '', lookback_bars: '', initial_capital: '', risk_free_rate_annual: '',
  min_trade_unit: '', fee_per_unit: '', slippage: '', price_tick: '', automatic_tick: true,
}

export const strategyKey = (s: Pick<Strategy, 'strategy_id' | 'strategy_version'>) =>
  JSON.stringify([s.strategy_id, s.strategy_version])

export function selectVersion(strategy?: Strategy): Partial<Configuration> {
  return {
    strategy_id: strategy?.strategy_id ?? '', strategy_version: strategy?.strategy_version ?? '',
    strategy_parameters: {}, lookback_bars: '',
  }
}

function strings(parameters: Record<string, string | number> | null) {
  return Object.fromEntries(Object.entries(parameters ?? {}).map(([name, value]) => [name, String(value)]))
}

export function fromTask(task: TaskDetail): Configuration {
  const { source_run_id, source_task_id, ...r } = task.request
  return {
    ...r, strategy_parameters: strings(r.strategy_parameters), lookback_bars: String(r.lookback_bars),
    min_trade_unit: String(r.min_trade_unit), price_tick: r.price_tick ?? '',
    automatic_tick: r.price_tick == null, source_task_id: task.task_id,
  }
}

export function fromReport(report: Report): Configuration {
  const spec = report.instrument_spec
  return {
    strategy_id: report.strategy.id, strategy_version: report.strategy.version,
    strategy_parameters: strings(report.strategy.parameters), instrument_key: report.instrument_key,
    start_date: report.requested_date_range.start_date, end_date: report.requested_date_range.end_date,
    initial_capital: report.initial_capital, risk_free_rate_annual: report.risk_free_rate_annual ?? '',
    lookback_bars: String(report.lookback_bars ?? ''), min_trade_unit: String(spec?.min_trade_unit ?? ''),
    // 报告只记录实际规格。复跑显式保留原值，缺项交由用户补齐。
    price_tick: spec?.price_tick ?? '', automatic_tick: false,
    fee_per_unit: spec?.fee_per_unit ?? '', slippage: spec?.slippage ?? '', source_run_id: report.run_id,
  }
}

export type Issues = Record<string, string>
const integer = /^[+-]?\d+$/
const decimal = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3})?$/

// 只比较声明边界，不用浮点数改写十进制输入。
function compare(a: string, b: string) {
  const parts = (v: string) => {
    const [main, exp] = v.toLowerCase().split('e')
    return { digits: BigInt(main.replace('.', '')), scale: (main.split('.')[1]?.length ?? 0) - Number(exp ?? 0) }
  }
  const x = parts(a)
  const y = parts(b)
  const scale = Math.max(x.scale, y.scale)
  return x.digits * 10n ** BigInt(scale - x.scale) - y.digits * 10n ** BigInt(scale - y.scale)
}

export function parameterIssues(strategy: Strategy, values: Record<string, string>) {
  const issues: Issues = {}
  const specs = strategy.parameters
  for (const name of Object.keys(values)) {
    if (!specs.some(p => p.name === name)) issues.strategy_parameters = '包含未声明参数，请重新选择版本。'
  }
  for (const p of specs) {
    const value = values[p.name] ?? ''
    const key = 'strategy_parameters.' + p.name
    if (!value) {
      if (p.required) issues[key] = '请填写该参数'
      continue
    }
    if (p.value_type === 'integer' && (!integer.test(value) || !Number.isSafeInteger(Number(value)))) {
      issues[key] = '请输入安全范围内的整数'
    } else if (!decimal.test(value) || value.length > 256) issues[key] = '请输入有效十进制数'
    else if (p.minimum != null && compare(value, String(p.minimum)) < 0) issues[key] = '最小值为 ' + p.minimum
    else if (p.maximum != null && compare(value, String(p.maximum)) > 0) issues[key] = '最大值为 ' + p.maximum
  }
  for (const rule of strategy.constraints) {
    if (rule.code !== 'fast_lt_slow' || rule.parameters.some(p => issues['strategy_parameters.' + p])) continue
    if (Number(values.fast_period) >= Number(values.slow_period)) {
      for (const name of rule.parameters) issues['strategy_parameters.' + name] = '快线周期必须小于慢线周期'
    }
  }
  return issues
}

export function configIssues(form: Configuration, strategy?: Strategy) {
  const errors: Issues = strategy ? parameterIssues(strategy, form.strategy_parameters)
    : { strategy_id: form.strategy_id ? '该版本未登记，请明确重选' : '请选择策略和版本' }
  if (!/^[^\s.]+\.[A-Z0-9]{4}$/.test(form.instrument_key)) errors.instrument_key = '请填写标的代码和四位 MIC'
  for (const name of ['start_date', 'end_date'] as const) {
    const date = form[name]
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(Date.parse(date))
      || new Date(date).toISOString().slice(0, 10) !== date) errors[name] = '请选择有效日期'
  }
  if (form.end_date && form.start_date > form.end_date) errors.end_date = '结束日期不能早于开始日期'
  for (const name of ['min_trade_unit', 'lookback_bars'] as const) {
    if (!/^\d+$/.test(form[name]) || !Number.isSafeInteger(Number(form[name])) || Number(form[name]) <= 0)
      errors[name] = '请输入正整数'
  }
  for (const name of ['initial_capital', 'price_tick', 'risk_free_rate_annual', 'slippage', 'fee_per_unit'] as const) {
    if (name === 'price_tick' && form.automatic_tick) continue
    const value = form[name]
    const positive = name === 'initial_capital' || name === 'price_tick'
    if (value.length > 256 || !decimal.test(value) || compare(value, '0') < (positive ? 1n : 0n))
      errors[name] = positive ? '请输入正数' : '请输入非负数，允许 0'
  }
  if (form.source_task_id && form.source_run_id) errors.source = '只能保留一个直接来源'
  return errors
}

export function buildRequest(f: Configuration, strategy: Strategy): RunRequest {
  if (strategyKey(f) !== strategyKey(strategy) || Object.keys(configIssues(f, strategy)).length)
    throw new Error('请先修正配置')
  const parameters: RunRequest['strategy_parameters'] = {}
  for (const p of strategy.parameters) {
    const value = f.strategy_parameters[p.name]
    if (value) parameters[p.name] = p.value_type === 'integer' ? Number(value) : value
  }
  return {
    strategy_id: f.strategy_id, strategy_version: f.strategy_version, strategy_parameters: parameters,
    instrument_key: f.instrument_key, start_date: f.start_date, end_date: f.end_date,
    lookback_bars: Number(f.lookback_bars), initial_capital: f.initial_capital,
    risk_free_rate_annual: f.risk_free_rate_annual, min_trade_unit: Number(f.min_trade_unit),
    fee_per_unit: f.fee_per_unit, slippage: f.slippage,
    ...(!f.automatic_tick && { price_tick: f.price_tick }),
    ...(f.source_task_id && { source_task_id: f.source_task_id }),
    ...(f.source_run_id && { source_run_id: f.source_run_id }),
  }
}

export function serverIssues(error?: ApiError) {
  const issues: Issues = {}
  if (error?.status === 422 && Array.isArray(error.details)) {
    for (const detail of error.details) {
      if (!Array.isArray(detail.loc) || typeof detail.msg !== 'string') continue
      issues[detail.loc.slice(1).join('.') || 'body'] = detail.msg
    }
  }
  return issues
}
