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
