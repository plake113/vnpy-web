import { Component, lazy, Suspense, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useLocation, useSearchParams } from 'react-router-dom'

import { getDaily, getExecutions, getPositions, getTrades } from '@/api/backtests'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import type { Execution, LedgerRow, Replay, Report } from '@/types/backtest'
import { eventLabels, replayStatus } from '@/utils/replay'
import { inMonth, recordDay, reportMonth } from '@/utils/report'
import { MonthScope } from './ReportPerformance'
import { sessionDate } from '@/utils/backtests'
import { compareValues } from '@/utils/financial'
import { closingEvents, isProfit, ledgerFormat } from '@/utils/ledger'
import { Figure, QueryState } from './BacktestShared'
import EquityChart from './EquityChart'

const tabs = { trades: '平仓交易', executions: '执行事件', daily: '每日账户', positions: '每日持仓' }
type Kind = keyof typeof tabs
const columns: Record<Kind, Record<string, string>> = {
  trades: { lot_id: '批次', entry_time: '开仓日', exit_time: '平仓日', qty: '数量', entry_price: '开仓价',
    exit_price: '平仓价', realized_pnl: '净盈亏', allocated_open_fee: '开仓费', close_fee: '平仓费', holding_sessions: '持仓会话' },
  executions: { seq: '执行序号', session_ts: '交易日', kind: '事件', lot_id: '批次', price: '价格',
    qty: '数量', fee: '费用', realized_pnl: '盈亏', reason: '原因' },
  daily: { as_of: '交易日', nav: '盯市净值', realized_equity: '已实现权益', daily_pnl: '当日损益',
    unrealized_pnl: '浮动盈亏', position_qty: '持仓数量', available_funds: '可用资金', daily_return: '日收益率' },
  positions: { as_of: '交易日', lot_id: '批次', direction: '方向', entry_time: '开仓日', remaining_qty: '剩余数量',
    entry_price: '开仓价', initial_stop: '初始止损', current_stop: '当前止损', mark_price: '盯市价', unrealized_pnl: '浮动盈亏' },
}

const ReplayChart = lazy(() => import('./ReplayChart'))

class ReplayBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed ? <p role="alert">日线图暂不可用，请重试行情。账本可独立查看。</p> : this.props.children
  }
}

function display(row: LedgerRow, field: string) {
  const value = row[field]
  if (value == null) return '—'
  if (['entry_time', 'exit_time', 'as_of', 'session_ts'].includes(field)) return sessionDate(String(value))
  return field === 'kind' ? eventLabels[value] ?? value : value
}

function RecordTable({ rows, kind, seqs, month, view }: {
  month: string | null; view: (day: string, batch: string, event?: number) => void
  rows: LedgerRow[]; kind: Kind; seqs: (number | undefined)[]
}) {
  const { state } = useLocation()
  const [params, setParams] = useSearchParams()
  const [filter, search] = useState('')
  const [width, resize] = useState(110)
  const [hidden, hide] = useState<string[]>([])
  const [sort, order] = useState({ key: '', direction: 1 })
  const [page, go] = useState(0)
  const lot = params.get('lot')
  const date = params.get('date')
  const seq = params.get('seq')
  useEffect(() => { search(''); go(0) }, [lot, date, seq, month])
  const fields = Object.keys(columns[kind]).filter(key => !hidden.includes(key))
  function locate(tab: Kind, day = '', batch = '', event = '') {
    const next = new URLSearchParams(params)
    next.set('ledger', tab)
    for (const [key, value] of Object.entries({ date: day, lot: batch, seq: event })) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    search('')
    go(0)
    setParams(next, { replace: true, state })
  }
  const visible = useMemo(() => {
    const results = rows.map((row, index) => ({
      row, index, day: recordDay(row),
    })).filter(({ row, day }) =>
      inMonth(row, month) && (!date || date === day) && (!lot || kind === 'daily' || String(row.lot_id) === lot)
      && (!seq || kind !== 'executions' || String(row.seq) === seq)
      && (!filter || Object.keys(columns[kind]).some(k => String(display(row, k)).includes(filter))))
    if (sort.key) results.sort((x, y) => {
      const a = x.row[sort.key]
      const b = y.row[sort.key]
      if (a == null || b == null) return a === b ? 0 : a == null ? 1 : -1
      return sort.direction * compareValues(a, b)
    })
    return results
  }, [rows, kind, filter, sort, date, lot, seq, month])
  const pages = Math.max(1, Math.ceil(visible.length / 20))
  const index = Math.min(page, pages - 1)
  return <>
    <div className="bt-actions ledger-tools">
      <input type="search" aria-label="筛选明细" placeholder="筛选全部明细" value={filter}
        onChange={e => { search(e.target.value); go(0) }} />
      <details><summary>显示列</summary>
        {Object.entries(columns[kind]).map(([key, label]) => <label key={key}>
          <input type="checkbox" checked={fields.includes(key)} disabled={fields.length === 1 && fields.includes(key)}
            onChange={() => hide(hidden.includes(key) ? hidden.filter(h => h !== key) : [...hidden, key])} />{label}
        </label>)}
      </details>
      <label>列宽 <input type="range" min="80" max="240" value={width} onChange={e => resize(Number(e.target.value))} /></label>
      <button className="bt-link" onClick={() => locate(kind)}>清除筛选</button>
    </div>
    <p className="bt-muted">已读取 {rows.length} 条 · 匹配 {visible.length} 条
      {date && ' · ' + date}{lot && kind !== 'daily' && ' · 批次 ' + lot}
      {seq && kind === 'executions' && ' · 执行序号 ' + seq}</p>
    {!visible.length ? <p className="bt-empty">{kind === 'positions' && date && !lot && !filter
      ? '该日期没有在场持仓。' : '没有匹配的明细，可清除筛选查看全部记录。'}</p>
      : <div className="bt-scroll">
        <table>
          <thead><tr><th>关联</th>{fields.map(key =>
            <th key={key} className={ledgerFormat(key) || key === 'seq' ? 'bt-number' : ''} style={{ minWidth: width }}>
              <button onClick={() => { order({ key, direction: sort.key === key ? -sort.direction : 1 }); go(0) }}>
                {columns[kind][key]}{sort.key === key && (sort.direction === 1 ? ' ↑' : ' ↓')}
              </button>
            </th>)}</tr></thead>
          <tbody>{visible.slice(index * 20, (index + 1) * 20).map(({ row, day, index: source }) => {
            const batch = String(row.lot_id ?? '')
            const event = kind === 'executions' ? Number(row.seq) : kind === 'trades' ? seqs[source] : undefined
            return <tr key={source} className={kind === 'executions' && seq === String(row.seq) ? 'focus-event' : ''}>
              <td><div className="bt-actions">
                <button className="bt-link" onClick={() => view(day, batch, event)}>图上查看{event != null && ' #' + event}</button>
                {kind !== 'daily' && <button className="bt-link" onClick={() => locate('daily', day)}>账户</button>}
                {kind !== 'positions' && <button className="bt-link" onClick={() => locate('positions', day, batch)}>当日持仓</button>}
                {batch && <button className="bt-link" onClick={() => locate('positions', '', batch)}>批次 {batch}</button>}
                {kind === 'trades' && (event != null
                  ? <button className="bt-link" onClick={() => locate('executions', day, batch, String(event))}>执行 #{event}</button>
                  : <small>未定位执行</small>)}
                {kind !== 'trades' && kind !== 'executions' &&
                  <button className="bt-link" onClick={() => locate('executions', day, batch)}>执行</button>}
              </div></td>
              {fields.map(key => {
                const format = ledgerFormat(key)
                const reason = row[key + '_unavailable_reason']
                return <td key={key} className={format || key === 'seq' ? 'bt-number' : ''}>
                  {format ? <Figure value={row[key]} format={format} signed={isProfit(key)}
                    reason={typeof reason === 'string' ? reason : null} /> : display(row, key)}
                </td>
              })}
            </tr>
          })}</tbody>
        </table>
      </div>}
    {pages > 1 && <div className="bt-actions">
      <button className="bt-button" disabled={!index} onClick={() => go(index - 1)}>上一页</button>
      {index + 1} / {pages}
      <button className="bt-button" disabled={index === pages - 1} onClick={() => go(index + 1)}>下一页</button>
    </div>}
  </>
}

export function RunLedger({ report, replay }: {
  report: Report; replay: ReturnType<typeof useBacktestQuery<Replay>>
}) {
  const { run_id: id, currency } = report
  const { state } = useLocation()
  const [params, setParams] = useSearchParams()
  const requested = params.get('ledger') as Kind
  const kind = Object.hasOwn(tabs, requested) ? requested : 'trades'
  const daily = useBacktestQuery(getDaily, id)
  const positions = useBacktestQuery(getPositions, id)
  const executions = useBacktestQuery(getExecutions, id)
  const trades = useBacktestQuery(getTrades, id)
  const month = reportMonth(report, params)
  const date = params.get('date')
  const lot = params.get('lot')
  const chart = useRef<HTMLElement>(null)
  const direction = useRef<'chart' | 'table'>('table')
  const selected = { daily, positions, executions, trades }[kind]
  const table = useRef<HTMLElement>(null)
  const seq = params.get('seq')
  const ready = !!(daily.data || daily.error) && !!selected.data
  useEffect(() => {
    if (ready && seq && kind === 'executions' && direction.current === 'table') {
      table.current?.scrollIntoView({ block: 'end' })
    }
  }, [ready, seq, kind])
  function locate(day: string, batch: string, event: number | undefined, target: 'chart' | 'table') {
    direction.current = target
    const next = new URLSearchParams(params)
    for (const name of ['date', 'seq', 'lot']) next.delete(name)
    if (day) next.set('date', day)
    if (month && day && !day.startsWith(month)) next.delete('month')
    if (batch) next.set('lot', batch)
    if (event != null) {
      next.set('seq', String(event))
      next.set('ledger', 'executions')
    }
    setParams(next, { replace: true, state })
    if (target === 'chart') requestAnimationFrame(() => chart.current?.scrollIntoView({ block: 'end' }))
    else if (event != null) requestAnimationFrame(() => table.current?.scrollIntoView({ block: 'end' }))
  }
  function select(day: string, e?: Execution) {
    locate(day, String(e?.lot_id ?? ''), e?.seq, 'table')
  }
  const status = replay.data && replayStatus(report, replay.data)
  const seqs = useMemo(() => closingEvents(trades.data ?? [], executions.data ?? []).map(e => e?.seq),
    [trades.data, executions.data])
  function switchTo(name: string) {
    const next = new URLSearchParams(params)
    next.set('ledger', name)
    next.delete('seq')
    next.delete('lot')
    setParams(next, { replace: true, state })
  }
  return (
    <section className="research">
      <MonthScope report={report} days={daily.data} />
      {daily.data ? <EquityChart a={daily.data} currency={currency} /> : kind !== 'daily' && <QueryState name="逐日权益" {...daily} />}
      <section ref={chart} className="bt-panel equity replay">
        <div className="bt-heading"><h2>日线复盘</h2>
          <button className="bt-button" onClick={replay.retry}>{status === 'matched' ? '重新核验' : '重试行情'}</button>
        </div>
        {replay.data ? <>
          <p role="status" className={status === 'matched' ? 'bt-muted' : 'bt-notice'}>
            {status === 'matched' ? '本次日线与运行快照一致' : status === 'unavailable' ? '行情不可用，权益与原始账本仍可查看。'
              : (status === 'different' ? '快照不同' : '快照未核实') + '，仅按日期关联。'}
            {status !== 'matched' && replay.data.status === status && replay.data.reason + '。'}
            {'　不根据成交反推信号。'}
          </p>
          <details><summary>核验依据 · {replay.data.bars.length} 根日线</summary>
            <p>运行快照　<code>{report.market_data?.snapshot_id ?? '未记录'}</code></p>
            <p>本次日线　<code>{replay.data.snapshot_id ?? '证据不足'}</code></p>
          </details>
          {[positions, executions, trades].map((query, i) => query.error &&
            <QueryState key={i} name={['持仓与止损线', '执行标记', '盈亏连线'][i]} {...query} />)}
          {status !== 'unavailable' && <ReplayBoundary>
            <Suspense fallback={<p role="status">正在加载日线图…</p>}>
              <ReplayChart report={report} data={replay.data} date={date} seq={seq} lot={lot}
                positions={positions.data} executions={executions.data} trades={trades.data} select={select} />
            </Suspense>
          </ReplayBoundary>}
        </> : <QueryState name="复盘行情" {...replay} />}
      </section>
      <section ref={table}>
        <h2>交易复盘</h2>
        <small>北京时间 · 金额{currency ? '（' + currency + '）' : '（币种未记录）'} · 持仓跨度按交易会话计 · 悬停查看原值</small>
        <nav className="bt-tabs">
          {Object.entries(tabs).map(([key, label]) =>
            <button key={key} aria-pressed={kind === key} onClick={() => switchTo(key)}>{label}</button>)}
        </nav>
        {kind === 'trades' && executions.error && <QueryState name="关联执行" {...executions} />}
        {selected.data ? <RecordTable key={kind} kind={kind} rows={selected.data} seqs={seqs} month={month}
          view={(day, batch, event) => locate(day, batch, event, 'chart')} />
          : <QueryState name={tabs[kind]} {...selected} />}
      </section>
    </section>
  )
}

export function ReportEquity({ report }: { report: Report }) {
  const query = useBacktestQuery(getDaily, report.run_id)
  return query.data ? <EquityChart a={query.data} currency={report.currency} report={report} /> : <QueryState name="逐日权益" {...query} />
}
