import type { Daily, Execution, Trade } from '@/types/backtest'
import { sessionDate } from './backtests'

export function equityRows(a: Daily[], b?: Daily[]) {
  const byDate = (rows: Daily[]) => new Map(rows.map(row => [sessionDate(row.as_of), row]))
  const left = byDate(a)
  const right = byDate(b ?? [])
  return [...new Set([...left.keys(), ...right.keys()])].sort().map(date => ({
    date, a: left.get(date), b: right.get(date),
  }))
}

// 保留原始平仓顺序，用同一批次、时刻、价格、数量的第 N 次平仓匹配第 N 条执行。
export function closingEvents(trades: Trade[], events: Execution[]) {
  const matches = new Map<string, Execution[]>()
  for (const e of events) {
    if (!['close', 'stop_loss'].includes(e.kind)) continue
    const key = JSON.stringify([e.session_ts, e.lot_id, e.price, e.qty])
    if (!matches.has(key)) matches.set(key, [])
    matches.get(key)!.push(e)
  }
  return trades.map(t => matches.get(JSON.stringify([t.exit_time, t.lot_id, t.exit_price, t.qty]))?.shift())
}

export function formatPercent(raw: string) {
  const [whole, fraction = ''] = raw.replace(/^-/, '').split('.')
  const integer = (whole + fraction.padEnd(2, '0').slice(0, 2)).replace(/^0+(?=\d)/, '')
  return (raw.startsWith('-') ? '-' : '') + integer + '.' + fraction.slice(2).padEnd(2, '0') + '%'
}
