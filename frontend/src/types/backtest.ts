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

export interface MonthlyReturn {
  month: string
  month_start_nav: string | null
  month_end_nav: string | null
  previous_nav: string | null
  month_return: string | null
  closed_net_pnl: string | null
  trade_count: number | null
  unavailable: Record<string, string>
}

export interface Episode {
  peak_session: string | null
  trough_session?: string
  recovered: boolean
  recovered_at: string | null
  duration_sessions?: number
  start_session?: string
  end_session?: string
}
interface CurveDetails {
  max_pct_episode: Episode | null
  max_amount_episode: Episode | null
  longest_duration_episode: Episode | null
  unavailable: Record<string, string>
}

export interface Replay {
  run_id: string
  instrument_key: string
  recorded_snapshot_id: string | null
  snapshot_id: string | null
  status: 'matched' | 'different' | 'unverified' | 'unavailable'
  reason: string
  bars: { ts: string; open: string; high: string; low: string; close: string; volume: string; amount: string }[]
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
    drawdown_details?: { asset: CurveDetails; realized_equity: CurveDetails } | null
    monthly_returns: MonthlyReturn[] | null
    monthly_return_units: Record<string, string> | null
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
  can_cancel: boolean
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
  conditions: Condition[]
  strategy: {
    strategy_id: Condition
    strategy_version: Condition
    parameters: Condition
    single_parameter_control: boolean
    parameter_changes: { name: string; a_value: unknown; b_value: unknown; status: string }[]
  }
  metrics: {
    items: {
      metric: string; label: string; a: MetricSide; b: MetricSide
      difference: number | string | null; difference_unit: string
      difference_status: string; difference_reason: string | null
    }[]
    base_short_sample: { is_short_sample: boolean | null }
    candidate_short_sample: { is_short_sample: boolean | null }
  }
  executions: {
    status: string
    first_difference: {
      session_ts: string; difference_kind: 'a_missing' | 'b_missing' | 'field_change'
      a_event: Execution | null; b_event: Execution | null
      field_differences: { field: string; label: string; a_value: unknown; b_value: unknown }[]
    } | null
  }
}

interface Condition {
  field: string; label: string; a_value: unknown; b_value: unknown
  status: 'same' | 'different' | 'missing'; reason: string | null
}

interface MetricSide { value: number | string | null; status: string; reason: string | null }

export type LedgerRow = Record<string, string | number | null>
export interface Daily extends LedgerRow {
  as_of: string; nav: string; realized_equity: string; initial_capital: string
  nav_drawdown_pct: string | null; realized_equity_drawdown_pct: string | null
  daily_pnl: string; unrealized_pnl: string; position_qty: number
}
export interface Execution extends LedgerRow {
  seq: number; session_ts: string; kind: string; lot_id: number | null; qty: number | null; price: string | null
}
export interface Trade extends LedgerRow {
  lot_id: number; exit_time: string; exit_price: string; qty: number
  entry_time: string; entry_price: string; realized_pnl: string
}
