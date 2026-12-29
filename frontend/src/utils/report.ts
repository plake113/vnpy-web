import type { Daily, Episode, LedgerRow, Report, Trade } from '@/types/backtest'
import { sessionDate } from './backtests'
import { compareValues, parts } from './financial'

export function fullRange(rows: Daily[], report: Report) {
  const range = report.actual_sessions
  return rows.length > 0 && rows.length === range.session_count
    && Date.parse(rows[0].as_of) === Date.parse(range.first_session)
    && Date.parse(rows.at(-1)!.as_of) === Date.parse(range.last_session)
    && rows.every((r, i) => !i || Date.parse(r.as_of) > Date.parse(rows[i - 1].as_of))
}

// 金额、幅度以落盘谷底为准。最长段只记录首尾，取段内原值最低的首个会话。
export function drawdownRange(rows: Daily[], key: 'nav' | 'realized_equity', event?: Episode | null) {
  if (!event || typeof event.recovered !== 'boolean' || event.recovered !== (event.recovered_at !== null)) return null
  const index = (time?: string) => time ? rows.findIndex(r => Date.parse(r.as_of) === Date.parse(time)) : -1
  const peak = event.peak_session === null ? null : index(event.peak_session)
  const recovery = event.recovered_at === null ? null : index(event.recovered_at)
  const start = (peak ?? -1) + 1
  const end = (recovery ?? rows.length) - 1
  if ((peak !== null && peak < 0) || end < start) return null
  const duration = end - start + 1
  let trough = index(event.trough_session)
  if (event.duration_sessions != null) {
    if (index(event.start_session) !== start || index(event.end_session) !== end || event.duration_sessions !== duration) return null
    trough = start
    for (let i = start + 1; i <= end; i++) {
      if (compareValues(rows[i][key], rows[trough][key]) < 0) trough = i
    }
  }
  if (trough < start || trough > end) return null
  return { peak, trough, recovery, end: recovery ?? end, duration }
}

export function recordDay(row: LedgerRow) {
  return sessionDate(String(row.as_of ?? row.session_ts ?? row.exit_time))
}

export function inMonth(row: LedgerRow, month: string | null) {
  return !month || recordDay(row).slice(0, 7) === month
}

export function reportMonth(report: Report, params: URLSearchParams) {
  const month = params.get('month')
  return report.metrics.monthly_returns?.some(m => m.month === month) ? month : null
}

export function monthQuery(params: URLSearchParams, month: string | null, section: string) {
  const next = new URLSearchParams(params)
  for (const k of ['date', 'lot', 'seq', 'month']) next.delete(k)
  if (params.get('section') !== 'trades') next.delete('ledger')
  next.set('section', section)
  if (month) next.set('month', month)
  return '?' + next
}

// 辅助拆分只在展示时求比值。先以同一精度相减、汇总，避免大额净值相减损失精度。
function commonScale(values: string[]) {
  const decimals = values.map(parts)
  const scale = decimals.reduce((max, v) => Math.max(max, v.scale), 0)
  return decimals.map(({ digits, scale: places }) => digits * 10n ** BigInt(scale - places))
}

export function yearsOf(rows: Daily[], initial: string) {
  const byYear = new Map<string, Daily[]>()
  for (const row of rows) {
    const year = recordDay(row).slice(0, 4)
    if (!byYear.has(year)) byYear.set(year, [])
    byYear.get(year)!.push(row)
  }
  let base = initial
  return [...byYear].map(([year, days]) => {
    const last = days.at(-1)!
    const [begin, end] = commonScale([base, last.nav])
    base = last.nav
    const value = begin > 0n ? Number(end - begin) / Number(begin) : null
    return { year, first: recordDay(days[0]), last: recordDay(last), value }
  })
}

export function tradeShares(trades: Trade[]) {
  const amounts = commonScale(trades.map(t => t.realized_pnl))
  const total = amounts.reduce((sum, n) => n > 0n ? sum + n : sum, 0n)
  return amounts.map(n => n > 0n ? Number(n) / Number(total) : null)
}

export function distribution(rows: Daily[]) {
  const bins = ['≤ −2%', '(−2%, −1%]', '(−1%, 0)', '零收益', '(0, 1%)', '[1%, 2%)', '≥ 2%', '无定义']
    .map(label => ({ label, count: 0 }))
  for (const { daily_return: v } of rows) {
    const bin = v == null ? 7 : compareValues(v, '-0.02') <= 0 ? 0 : compareValues(v, '-0.01') <= 0 ? 1
      : compareValues(v, 0) < 0 ? 2 : compareValues(v, 0) === 0 ? 3 : compareValues(v, '0.01') < 0 ? 4
      : compareValues(v, '0.02') < 0 ? 5 : 6
    bins[bin].count++
  }
  return bins
}
