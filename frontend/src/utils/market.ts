import type { Bar, Coverage, Instrument, Period } from '@/types/market'
import { ApiError } from './errors'
import { sessionDate } from './backtests'

export const periodLabel = { d: '日线', '1m': '1 分钟' }

export function initialDates(period: Period, coverage?: Coverage) {
  const end_date = sessionDate(coverage?.last_ts || new Date().toISOString())
  const days = period === 'd' ? 365 : 5
  const start = new Date(Date.parse(end_date) - days * 86400000).toISOString().slice(0, 10)
  const first = coverage && sessionDate(coverage.first_ts)
  return { start_date: first && first > start ? first : start, end_date }
}

export function verifyBars(rows: Bar[], query: string) {
  const params = new URLSearchParams(query)
  const start = Date.parse(params.get('start')!)
  const end = Date.parse(params.get('end')!)
  let previous = -Infinity
  for (const row of rows) {
    const time = Date.parse(row.datetime)
    if (row.instrument_key !== params.get('instrument_key') || row.interval !== params.get('interval')
      || !(time > previous && time >= start && time < end)
      || ![row.open_price, row.high_price, row.low_price, row.close_price, row.volume].every(Number.isFinite)) {
      throw new ApiError({ code: 'IDENTITY_MISMATCH', message: '行情身份或收盘时刻异常' })
    }
    previous = time
  }
  return rows
}

export const emptyFilter = { search: '', market: '', product: '', period: '' }
export function matching(items: Instrument[], filter: typeof emptyFilter) {
  const term = filter.search.trim().toLowerCase()
  return items.filter(row => (!filter.market || row.exchange === filter.market)
    && (!filter.product || (row.instrument_type || '待核实') === filter.product)
    && (!filter.period || row.coverage.some(c => c.interval === filter.period))
    && (term.includes('.') ? row.instrument_key.toLowerCase() === term
      : row.instrument_key.toLowerCase().includes(term) || row.name?.toLowerCase().includes(term)))
}

export function selectRows(selected: Set<string>, rows: Instrument[], value: boolean) {
  const next = new Set(selected)
  for (const row of rows) {
    if (value) next.add(row.instrument_key)
    else next.delete(row.instrument_key)
  }
  return next
}
