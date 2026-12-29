import type { Bar, Coverage, Inspection, Instrument, Period } from '@/types/market'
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

export function verifyBars(rows: Bar[], query: string, allowDuplicates = false) {
  const params = new URLSearchParams(query)
  const start = Date.parse(params.get('start')!)
  const end = Date.parse(params.get('end')!)
  let previous = -Infinity
  for (const row of rows) {
    const time = Date.parse(row.datetime)
    if (row.instrument_key !== params.get('instrument_key') || row.interval !== params.get('interval')
      || !(time >= start && time < end) || time < previous || !allowDuplicates && time === previous
      || ![row.open_price, row.high_price, row.low_price, row.close_price, row.volume].every(Number.isFinite)) {
      throw new ApiError({ code: 'IDENTITY_MISMATCH', message: '行情身份或收盘时刻异常' })
    }
    previous = time
  }
  return rows
}

export const checkLabels = {
  unchecked: '未检查', passed: '通过', abnormal: '异常', unknown: '待核实', failed: '请求失败', expired: '已过期',
}
export type CatalogCheck = Pick<Inspection, 'interval' | 'start_date' | 'end_date'> & {
  status: keyof typeof checkLabels
}
export function checkStatus(check: CatalogCheck | undefined, period: string) {
  if (!check) return 'unchecked'
  return period && period !== check.interval ? 'expired' : check.status
}
export const emptyFilter = { search: '', market: '', product: '', period: '', status: '' }
export function matching(items: Instrument[], filter: typeof emptyFilter, checks: Record<string, CatalogCheck> = {}) {
  const term = filter.search.trim().toLowerCase()
  return items.filter(row => (!filter.market || row.exchange === filter.market)
    && (!filter.product || (row.instrument_type || '待核实') === filter.product)
    && (!filter.period || row.coverage.some(c => c.interval === filter.period))
    && (!filter.status || checkStatus(checks[row.instrument_key], filter.period) === filter.status)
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

export const maWindows = [5, 10, 20, 60] as const

/** 只在完整分页核验后计算，以实际观测根数预热，不补午休、周末或缺失的 K 线。 */
export function movingAverages(rows: Pick<Bar, 'close_price'>[], windows: readonly number[] = maWindows) {
  return windows.map(period => {
    let sum = 0
    const values = rows.map((row, index) => {
      sum += row.close_price
      if (index >= period) sum -= rows[index - period].close_price
      return index + 1 < period ? null : sum / period
    })
    return { period, values }
  })
}

/** 按大端双精度逐根计算 Adler-32，识别图表分页与区间核查之间的行情修订。 */
export function barsChecksum(rows: Bar[]) {
  const buffer = new DataView(new ArrayBuffer(56))
  const bytes = new Uint8Array(buffer.buffer)
  let a = 1, b = 0
  for (const row of rows) {
    const fields = [Date.parse(row.datetime), row.open_price, row.high_price, row.low_price, row.close_price, row.volume, row.turnover]
    fields.forEach((v, i) => buffer.setFloat64(i * 8, v))
    for (const byte of bytes) { a += byte; b += a }
    a %= 65521
    b %= 65521
  }
  return b * 65536 + a
}
