import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { useFocusChart, useSplit } from '@/hooks/useLayout'
import type { Token } from '@/utils/chart'
import { Figure } from './BacktestShared'
import type { IChartApi } from 'lightweight-charts'
import { drawdownRange, fullRange } from '@/utils/report'
import type { Daily, Report } from '@/types/backtest'
import { equityRows } from '@/utils/ledger'

const kinds = [
  ['max_pct_episode', '最大回撤幅度', 'pct'],
  ['max_amount_episode', '最大回撤金额', 'amount'],
  ['longest_duration_episode', '最长回撤期', 'duration_sessions'],
] as const

function locations(report: Report, days: Daily[]) {
  const complete = fullRange(days, report)
  return (['asset', 'realized_equity'] as const).flatMap((key, curve) => {
    const details = report.metrics.drawdown_details?.[key]
    return kinds.map(([field, name, suffix]) => {
      const metric = 'max_' + (curve ? 'realized' : 'asset') + '_drawdown_' + suffix
      const raw = report.metrics.values[metric]
      const value = typeof raw === 'number' || typeof raw === 'string' ? raw : null
      const range = complete && drawdownRange(days, curve ? 'realized_equity' : 'nav', details?.[field])
      const reason = !complete ? '会话记录不完整' : details?.unavailable?.[field] ?? report.metrics.unavailable[metric]
        ?? (value != null && Number(value) === 0 ? '无回撤' : '区间依据未记录或不完整')
      return { curve, name, value, range, reason, suffix, unit: report.metrics.metric_units?.[metric] }
    })
  })
}

export default function EquityChart({ a, b, currency, report }: {
  a: Daily[]; b?: Daily[]; currency?: string | null; report?: Report
}) {
  const { focused, toggle, button } = useFocusChart()
  const split = useSplit('equityHeight', '调整权益图高度', 'top', 334)
  const [params, setParams] = useSearchParams()
  const { state } = useLocation()
  const rows = useMemo(() => equityRows(a, b), [a, b])
  const picks = useMemo(() => report ? locations(report, a) : [], [report, a])
  const [picked, pick] = useState(-1)
  const selection = picks[picked]
  const range = selection?.range
  const [normalized, normalize] = useState(false)
  const [visible, show] = useState([true, true])
  const [hover, setHover] = useState('')
  const [failed, setFailed] = useState(false)
  const element = useRef<HTMLDivElement>(null)
  const marker = useRef<HTMLDivElement>(null)
  const chart = useRef<IChartApi | null>(null)
  const locked = params.get('date')
  const pin = useRef<() => void>(() => {})
  const lockDate = useRef(locked)
  useEffect(() => {
    lockDate.current = locked
    pin.current()
  }, [locked])
  const current = locked || hover ? rows.find(r => r.date === (locked || hover)) : rows.at(-1)
  const canNormalize = [a, ...(b ? [b] : [])].every(list => Number(list[0]?.initial_capital) > 0)
  const names = b ? ['A 盯市净值', 'B 盯市净值'] : ['盯市净值', '已实现权益']
  function lock(date: string) {
    const next = new URLSearchParams(params)
    if (date && !date.startsWith(next.get('month') ?? '')) next.delete('month')
    if (date) next.set('date', date)
    else next.delete('date')
    next.delete('seq')
    next.delete('lot')
    setParams(next, { replace: true, state })
  }
  const lockRef = useRef(lock)
  useEffect(() => { lockRef.current = lock })
  useEffect(() => {
    const el = element.current
    if (!el || !rows.length) return
    let disposed = false
    let unwatch: (() => void) | undefined
    Promise.all([import('lightweight-charts'), import('@/utils/chart')]).then(([lib, helpers]) => {
      const { bindPin, createResearchChart, watchPalette } = helpers
      if (disposed) return
      const { LineSeries, LineStyle } = lib
      const graph = createResearchChart(lib, el)
      const paint: ((token: Token) => void)[] = []
      chart.current = graph
      for (const i of [0, 1]) {
        const equity = i === 1 && !b ? 'realized_equity' : 'nav'
        for (const pane of [0, 1]) {
          const series = graph.addSeries(LineSeries, {
            lineWidth: pane ? 1 : 2, lineStyle: i ? LineStyle.Dashed : LineStyle.Solid,
            lastValueVisible: false, priceLineVisible: false, visible: visible[i],
            priceFormat: pane ? { type: 'percent' } : { type: 'price', precision: normalized ? 5 : 2, minMove: normalized ? 0.00001 : 0.01 },
          }, pane)
          const selected = range && selection.curve === i
          if (selected) {
            const flags = lib.createSeriesMarkers(series)
            paint.push(token => {
              if (pane) return
              const color = token(i ? 'chart-secondary' : 'accent')
              flags.setMarkers([
                ...(range.peak == null ? [] : [{ index: range.peak, text: '峰值' }]),
                { index: range.trough, text: '谷底' },
                ...(range.recovery == null ? [] : [{ index: range.recovery, text: '恢复' }]),
              ].map(({ index, text }) => ({
                time: rows[index].date, text, shape: 'circle', color,
                position: index === range.trough ? 'belowBar' : 'aboveBar',
              })))
            })
          }
          paint.push(token => series.applyOptions({
            color: token(i ? 'chart-secondary' : 'accent'), lineWidth: selected ? 3 : pane ? 1 : 2,
          }))
          series.setData(rows.map((row, index) => {
            const day = i && b ? row.b : row.a
            const time = row.date
            if (!day) return { time }
            const raw = pane ? day[equity + '_drawdown_pct'] : day[equity]
            if (raw == null) return { time }
            const value = pane ? Number(raw) * 100 : Number(raw) / (normalized ? Number(day.initial_capital) : 1)
            // 空白点保留共同时间轴，前一点的出线设为透明，避免跨缺口连线。
            const next = i && b ? rows[index + 1]?.b : rows[index + 1]?.a
            const gap = index < rows.length - 1 && (!next || (pane && next[equity + '_drawdown_pct'] == null))
            return Number.isFinite(value) ? { time, value, ...(gap && { color: 'transparent' }) } : { time }
          }))
        }
      }
      unwatch = watchPalette(graph, el, token => paint.forEach(apply => apply(token)))
      graph.panes()[1]?.setHeight(86)
      const dateAt = (x: number) => rows[Math.round(graph.timeScale().coordinateToLogical(x) ?? -1)]?.date
      graph.subscribeCrosshairMove(e => setHover(e.point ? dateAt(e.point.x) ?? '' : ''))
      graph.subscribeClick(e => {
        const date = e.point && dateAt(e.point.x)
        if (date) lockRef.current(date)
      })
      if (range) graph.timeScale().setVisibleLogicalRange({ from: (range.peak ?? 0) - 1, to: range.end + 1 })
      else graph.timeScale().fitContent()
      pin.current = bindPin(graph, marker.current!, () => lockDate.current)
      setFailed(false)
    }).catch(() => { if (!disposed) setFailed(true) })
    return () => {
      disposed = true
      unwatch?.()
      pin.current = () => {}
      chart.current?.remove()
      chart.current = null
    }
  }, [rows, visible, normalized, b, range, selection])

  if (!rows.length) return <p>未记录逐日权益。</p>
  const session = current?.a
  const date = current?.date ?? locked ?? hover
  const unit = currency ?? (b ? '各自原币' : '币种未记录')
  const next = new URLSearchParams(params)
  next.set('section', 'trades')
  next.set('ledger', 'daily')
  next.delete('month')
  next.set('date', date)
  next.delete('seq')
  next.delete('lot')
  return (
    <section className={'bt-panel equity chart-panel' + (focused ? ' is-focused' : '')}>
      <div className="bt-heading">
        <h2>权益与回撤</h2>
        <button ref={button} className="bt-button focus-toggle" onClick={toggle}>{focused ? '退出专注' : '专注查看'}</button>
        <div className="bt-actions">
          {names.map((name, i) => <label key={name}>
            <input type="checkbox" checked={visible[i]} disabled={!visible[1 - i]}
              onChange={() => { pick(-1); show(visible.map((v, index) => i === index ? !v : v)) }} /> {name}
          </label>)}
          <button className="bt-button" disabled={!canNormalize} onClick={() => normalize(!normalized)}>
            {normalized ? '显示金额' : '归一化'}
          </button>
          <button className="bt-button" onClick={() => { chart.current?.timeScale().fitContent(); lock(''); setHover(''); if (selection) show([true, true]); pick(-1) }}>复位</button>
        </div>
      </div>
      <p className="bt-muted">{rows[0].date} 至 {rows.at(-1)?.date} · {rows.length} 个日期 · 上图{normalized ? '以初始资金为 1' : '金额（' + unit + '）'}，下图各自回撤率（%）</p>
      {!!picks.length && <div className="drawdown-picks">
        {names.map((label, i) => <div key={label} className="bt-actions">
          <strong>{label}</strong>
          {picks.map(({ curve, name, range: span, reason, value, suffix, unit }, index) => curve === i &&
            <button key={name} className="bt-button" disabled={!span} aria-pressed={picked === index}
              aria-label={label + ' · ' + name} onClick={() => {
                if (!span) return
                pick(index)
                show([i === 0, i === 1])
                lock(rows[span.trough].date)
              }}>{name} {unit === 'sessions_count' || unit === 'amount' || unit === 'ratio'
                ? <Figure value={value} format={suffix === 'pct' ? 'percent' : suffix === 'amount' ? 'amount' : 'count'}
                  unit={suffix === 'duration_sessions' ? ' 日' : ''} /> : value}
              {!span && <small>{reason}</small>}
            </button>)}
        </div>)}
        {range && <p role="status"><strong>{names[selection.curve]} · {selection.name}</strong>
          {'　峰值 ' + (range.peak === null ? '初始资金' : rows[range.peak].date)}
          {'　谷底 ' + rows[range.trough].date}
          {range.recovery === null ? '　截至 ' + rows[range.end].date + ' 未恢复' : '　恢复 ' + rows[range.recovery].date}
          {'　低于峰值 ' + range.duration + ' 个交易日'}</p>}
      </div>}
      {failed && <p role="alert">图表加载失败，可通过下方日期选择器逐日核对。</p>}
      <div ref={split.host} className="chart-frame" style={focused ? undefined : { height: split.size }}>
        <div className="chart-host" ref={element} />
        <div ref={marker} className="chart-pin" aria-hidden hidden />
      </div>
      {!focused && <div {...split.separator} />}
      <div className="bt-actions">
        <label>锁定日期 <select value={locked ?? ''} onChange={e => lock(e.target.value)}>
          <option value="">跟随光标</option>
          {locked && !current && <option value={locked}>{locked} · 未观测</option>}
          {rows.map(r => <option key={r.date}>{r.date}</option>)}
        </select></label>
        <strong>{date}</strong>
        {!b && session && params.get('section') !== 'trades' &&
          <Link replace state={state} className="bt-link" to={'?' + next}>查看当日账本 →</Link>}
      </div>
      <div className="bt-actions chart-legend">
        {names.map((name, i) => {
          const day = i && b ? current?.b : session
          const key = i && !b ? 'realized_equity' : 'nav'
          const reason = day?.[key + '_drawdown_pct_unavailable_reason']
          return <span className="line-label" key={name}>
            {name} {day ? <>
              <Figure value={normalized ? Number(day[key]) / Number(day.initial_capital) : day[key]}
                format={normalized ? 'normalized' : 'amount'} />
              {' · 回撤 '}<Figure value={day[key + '_drawdown_pct']} format="percent"
                reason={typeof reason === 'string' ? reason : null} />
            </> : '— 未观测'}
          </span>
        })}
      </div>
      {!b && session && <p>当日损益 <Figure value={session.daily_pnl} format="amount" signed />　浮动盈亏 <Figure
        value={session.unrealized_pnl} format="amount" signed />（{unit}）　持仓 <Figure value={session.position_qty} format="count" /></p>}
      <div className="bt-heading"><small>滚轮缩放 · 拖动平移 · 点击锁定日期，悬停读数查看原值</small>
        <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">Charts by TradingView</a>
      </div>
    </section>
  )
}
