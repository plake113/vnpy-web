import type { TaskDetail } from './backtest'

export type RunRequest = TaskDetail['request']
export type Preflight = {
  normalized_request: Omit<RunRequest, 'price_tick'> & { price_tick: string | null }
  required_lookback_bars: number
  runtime_checks_required: string[]
  notice: string
}

export interface Strategy {
  strategy_id: string
  strategy_version: string
  purpose: string
  interval: string
  minimum_lookback_bars: number
  parameters: {
    name: string
    description: string
    value_type: 'integer' | 'decimal'
    required: boolean
    minimum: number | string | null
    maximum: number | string | null
  }[]
  constraints: { code: string; parameters: string[]; description: string }[]
}

// 编辑值和 API 请求分开，空串、尾零和手动价格都能原样恢复。
export interface Configuration {
  strategy_id: string
  strategy_version: string
  strategy_parameters: Record<string, string>
  instrument_key: string
  start_date: string
  end_date: string
  lookback_bars: string
  initial_capital: string
  risk_free_rate_annual: string
  min_trade_unit: string
  fee_per_unit: string
  slippage: string
  price_tick: string
  automatic_tick: boolean
  source_task_id?: string
  source_run_id?: string
}

export type Draft = {
  id: string
  name: string
  origin?: string
  note?: string
  updated_at: string
  config: Configuration
}

export type Editor = {
  id: string
  origin: string
  origins?: Partial<Record<keyof Configuration, string>>
  savedAt?: string
  name: string
  config: Configuration
  note?: string
}

// 同一草稿可由多个标签同时打开。编辑身份只用于本机恢复和核对，不进入 API 请求。
export type ActiveEditor = Editor & { editId: string }
export type Recovery = ActiveEditor & { editedAt: string }
export type Intent = { key: string; request: RunRequest; editorId: string; editId?: string }
