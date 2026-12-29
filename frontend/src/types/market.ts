import type { Page } from './api'

export type Period = '1m' | 'd'
export interface Coverage {
  interval: Period
  rows: number
  first_ts: string
  last_ts: string
}
export interface Instrument {
  instrument_key: string
  symbol: string
  exchange: string
  name: string | null
  asset_class: string | null
  instrument_type: string | null
  source: string | null
  tick_size: string | null
  lot_size: number | null
  coverage: Coverage[]
}
export interface Directory extends Page<Instrument> {
  scope: 'published_ts_major'
  metadata_available: boolean
}
export interface Bar {
  instrument_key: string
  interval: Period
  datetime: string
  open_price: number
  high_price: number
  low_price: number
  close_price: number
  volume: number
  turnover: number
}

export interface Batch {
  batch_id: string
  instrument_key: string
  interval: Period
  source: string
  recorded_at: string
  operation: 'import_csv' | 'sync' | 'ingest' | 'unknown'
  actual_start: string
  actual_end: string
  evidence_type: 'provider_parameter' | 'operator_assertion'
  adjustment_mode: string
  written_rows: number
  matched_rows: number | null
}

export interface InspectionDay {
  day: string
  status: 'complete' | 'incomplete' | 'missing' | 'closed' | 'unknown' | 'uncovered'
  expected: number | null
  actual: number
  problems: string[]
}

export interface Inspection {
  instrument_key: string
  interval: Period
  start_date: string
  end_date: string
  checked_at: string
  version: string | null
  basis: string
  rows: number
  bars_checksum: number
  last_ts: string | null
  days: InspectionDay[]
  batches: Batch[]
  unverified_rows: number
  evidence: 'verified' | 'unknown' | 'rejected' | 'error'
  quality: 'passed' | 'abnormal' | 'unknown'
  backtest: 'available' | 'unavailable' | 'unknown' | 'not_applicable'
  reason: string
}
