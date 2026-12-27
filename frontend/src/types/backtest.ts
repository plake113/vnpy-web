// 仅声明只读视图消费的 API 字段。摘要与详情的可用字段不同。
type Parameters = Record<string, number | string>

interface RunIdentity {
  run_id: string
  created_at: string
  schema_version: number
  formula_version: string
  instrument_key: string
  requested_date_range: { start_date: string; end_date: string; timezone: string | null }
  actual_sessions: { first_session: string; last_session: string; session_count: number }
}

export interface ReportSummary extends RunIdentity {
  strategy: { id: string; version: string }
  summary: {
    initial_capital: string
    final_nav: string
    closed_trade_count: number
    fill_count: number
  }
}

export interface Report extends RunIdentity {
  strategy: ReportSummary['strategy'] & {
    parameters: Parameters | null
    parameters_unavailable_reason: string | null
  }
  engine: { id: string; version: string }
  initial_capital: string
  currency: string | null
  lookback_bars: number | null
  risk_free_rate_annual: string | null
  instrument_spec: {
    min_trade_unit: number | null
    price_tick: string | null
    fee_per_unit: string | null
    slippage: string | null
    sources: Record<string, string | null> | null
  } | null
  market_data: { snapshot_id: string | null } | null
  attribution: { sources: string[] | null; unavailable_reason: string | null }
  unrecorded_fields: string[]
  metrics: {
    values: Record<string, unknown>
    unavailable: Record<string, string>
    metric_units: Record<string, string> | null
    short_sample: { is_short_sample: boolean; reason: string } | null
  }
}

export type TaskStatus =
  | 'accepted' | 'running' | 'cancel_requested' | 'publishing'
  | 'succeeded' | 'failed' | 'cancelled' | 'interrupted'

interface TaskIdentity {
  task_id: string
  request_id: string
  status: TaskStatus
  stage: 'preparing' | 'loading' | 'simulating' | 'packaging' | 'publishing' | null
  progress: { completed_sessions: number; total_sessions: number | null }
  run_id: string | null
  created_at: string
  started_at: string | null
  updated_at: string
  finished_at: string | null
}

interface TaskStrategy {
  strategy_id: string
  strategy_version: string
  instrument_key: string
}

export type TaskSummary = TaskIdentity & TaskStrategy

export interface TaskDetail extends TaskIdentity {
  request: TaskStrategy & {
    strategy_parameters: Parameters
    start_date: string
    end_date: string
    initial_capital: string
    lookback_bars: number
    risk_free_rate_annual: string
    min_trade_unit: number
    price_tick?: string
    slippage: string
    fee_per_unit: string
    source_task_id?: string
    source_run_id?: string
  }
  recovery_required: boolean
  error: { code: string; message: string } | null
}

interface ComparisonSide {
  run_id: string
  strategy_id: string
  strategy_version: string
}

export interface Comparison {
  base: ComparisonSide
  candidate: ComparisonSide
  status: 'comparable' | 'conditions_differ' | 'insufficient_information'
  reasons: string[]
}
