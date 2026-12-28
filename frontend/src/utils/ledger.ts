import type { Daily, Execution, Trade } from '@/types/backtest'
import type { Format } from './financial'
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

export function ledgerFormat(field: string): Format | undefined {
  if (field === 'daily_return') return 'percent'
  if (['nav', 'realized_equity', 'available_funds', 'daily_pnl', 'realized_pnl', 'unrealized_pnl',
    'fee', 'allocated_open_fee', 'close_fee'].includes(field)) return 'amount'
  if (field.endsWith('price') || field.endsWith('_stop')) return 'price'
  if (field.endsWith('qty') || field === 'holding_sessions') return 'count'
}

export function isProfit(field: string) {
  return field.endsWith('_pnl') || field === 'daily_return'
}
