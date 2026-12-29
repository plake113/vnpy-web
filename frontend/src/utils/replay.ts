import type { Execution, LedgerRow, Replay, Report, Trade } from '@/types/backtest'
import { sessionDate } from './backtests'
import { trend } from './financial'
import { recordDay } from './report'

export const eventLabels: Record<string, string> = {
  open: '开仓', close: '平仓', stop_loss: '止损', stop_update: '调止损', skipped: '跳过',
  expired: '过期', ended: '结束', rejected: '拒绝',
}

export function replayStatus(report: Report, data: Replay): Replay['status'] {
  if (data.run_id !== report.run_id || data.instrument_key !== report.instrument_key || !data.bars.length) return 'unavailable'
  if (data.status !== 'matched') return data.status
  return data.snapshot_id && data.snapshot_id === data.recorded_snapshot_id
    && data.snapshot_id === report.market_data?.snapshot_id && data.bars.length === report.actual_sessions.session_count
    ? 'matched' : 'unverified'
}

export function maPeriods({ id, version, parameters }: Report['strategy']) {
  if (id !== 'dual-ma-long' || version !== '1' || !parameters) return []
  const fast = Number(parameters.fast_period), slow = Number(parameters.slow_period)
  return Number.isSafeInteger(fast) && fast > 0 && Number.isSafeInteger(slow) && slow > fast ? [fast, slow] : []
}

export function marked(e: Execution) {
  return ['open', 'close', 'stop_loss', 'stop_update'].includes(e.kind) && e.price != null
}

interface Segment {
  kind: 'holding' | 'trade' | 'stop'
  lot: number
  from: string
  to: string
  price: number
  endPrice: number
  qty?: number
  tone?: 'up' | 'down' | 'flat'
}

// 仅连接账本中有依据的端点。持仓只延至最后一条在场记录或实际平仓日。
export function overlays(positions: LedgerRow[], trades: Trade[], days: string[]): Segment[] {
  const index = new Map(days.map((day, i) => [day, i]))
  const lines: Segment[] = []
  const held = new Map<number, Segment>()
  const last = new Map<number, { date: string; stop: number }>()
  function extend(lot: number, from: string, to: string, price: number) {
    if (!index.has(from) || !index.has(to)) return
    const prior = held.get(lot)
    if (!prior) held.set(lot, { kind: 'holding', lot, from, to, price, endPrice: price })
    else if (prior.to < to) prior.to = to
  }
  for (const r of positions) {
    const lot = Number(r.lot_id), from = sessionDate(String(r.entry_time)), to = recordDay(r)
    if (!index.has(to)) continue
    extend(lot, from, to, Number(r.entry_price))
    if (r.current_stop == null || r.initial_stop == null) continue
    const endPrice = Number(r.current_stop)
    const prev = last.get(lot)
    if (prev && index.get(prev.date)! + 1 === index.get(to)) {
      lines.push({ kind: 'stop', lot, from: prev.date, to, price: prev.stop, endPrice: prev.stop })
      if (prev.stop !== endPrice) lines.push({ kind: 'stop', lot, from: to, to, price: prev.stop, endPrice })
    } else {
      lines.push({ kind: 'stop', lot, from: to, to, price: from === to ? Number(r.initial_stop) : endPrice, endPrice })
    }
    last.set(lot, { date: to, stop: endPrice })
  }
  for (const trade of trades) {
    const from = sessionDate(trade.entry_time), to = recordDay(trade)
    if (!index.has(from) || !index.has(to)) continue
    const price = Number(trade.entry_price), lot = trade.lot_id
    extend(lot, from, to, price)
    lines.push({ kind: 'trade', from, to, lot, price, endPrice: Number(trade.exit_price),
      qty: trade.qty, tone: trend(trade.realized_pnl) })
  }
  return [...held.values(), ...lines]
}
