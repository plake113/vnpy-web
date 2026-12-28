import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { useFocusChart, useSplit } from '@/hooks/useLayout'
import { usePreferencesStore } from '@/stores/preferencesStore'
import type { IChartApi } from 'lightweight-charts'
import type { Daily } from '@/types/backtest'
import { equityRows, formatPercent } from '@/utils/ledger'

const pct = (value?: string | null) => value == null ? '—' : formatPercent(value)

export default function EquityChart({ a, b }: { a: Daily[]; b?: Daily[] }) {
  const { focused, toggle, button } = useFocusChart()
  const split = useSplit('equityHeight', '调整权益图高度', 'top', 334)
  const theme = usePreferencesStore(s => s.theme)
  const [params, setParams] = useSearchParams()
  const { state } = useLocation()
  const rows = useMemo(() => equityRows(a, b), [a, b])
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
  const current = rows.find(r => r.date === (locked || hover)) ?? rows.at(-1)
  const canNormalize = [a, ...(b ? [b] : [])].every(list => Number(list[0]?.initial_capital) > 0)
  const names = b ? ['A 盯市净值', 'B 盯市净值'] : ['盯市净值', '已实现权益']
  function lock(date: string) {
    const next = new URLSearchParams(params)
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
    import('lightweight-charts').then(({ createChart, LineSeries, ColorType, LineStyle, CrosshairMode }) => {
      if (disposed) return
      const css = getComputedStyle(el)
      const token = (key: string) => css.getPropertyValue('--' + key).trim()
      const grid = { color: token('grid-line') }
      const graph = createChart(el, {
        autoSize: true, grid: { vertLines: grid, horzLines: grid },
        layout: { background: { type: ColorType.Solid, color: token('surface-canvas') }, textColor: token('text-secondary') },
        crosshair: { mode: CrosshairMode.Normal }, timeScale: { borderVisible: false, lockVisibleTimeRangeOnResize: true },
        rightPriceScale: { borderVisible: false }, localization: { locale: 'zh-CN' },
      })
      chart.current = graph
      for (const i of [0, 1]) {
        const equity = i === 1 && !b ? 'realized_equity' : 'nav'
        const color = token(i ? 'status-warning' : 'accent')
        for (const pane of [0, 1]) {
          const series = graph.addSeries(LineSeries, {
            color, lineWidth: pane ? 1 : 2, lineStyle: i ? LineStyle.Dashed : LineStyle.Solid,
            lastValueVisible: false, priceLineVisible: false, visible: visible[i],
            priceFormat: pane ? { type: 'percent' } : { type: 'price', precision: normalized ? 5 : 2, minMove: normalized ? 0.00001 : 0.01 },
          }, pane)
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
            return Number.isFinite(value) ? { time, value, color: gap ? 'transparent' : color } : { time }
          }))
        }
      }
      graph.panes()[1]?.setHeight(86)
      const dateAt = (x: number) => rows[Math.round(graph.timeScale().coordinateToLogical(x) ?? -1)]?.date
      graph.subscribeCrosshairMove(e => setHover(e.point ? dateAt(e.point.x) ?? '' : ''))
      graph.subscribeClick(e => {
        const date = e.point && dateAt(e.point.x)
        if (date) lockRef.current(date)
      })
      pin.current = () => {
        if (!marker.current) return
        const scale = graph.timeScale()
        const x = lockDate.current ? scale.timeToCoordinate(lockDate.current) : null
        marker.current.hidden = x == null || x < 0 || x > scale.width()
        if (x != null) marker.current.style.left = x + 'px'
      }
      graph.timeScale().subscribeVisibleLogicalRangeChange(pin.current)
      graph.timeScale().subscribeSizeChange(pin.current)
      graph.timeScale().fitContent()
      pin.current()
      setFailed(false)
    }).catch(() => { if (!disposed) setFailed(true) })
    return () => {
      disposed = true
      pin.current = () => {}
      chart.current?.remove()
      chart.current = null
    }
  }, [rows, visible, normalized, b, theme])

  if (!current) return <p>未记录逐日权益。</p>
  const session = current.a
  const next = new URLSearchParams(params)
  next.set('section', 'trades')
  next.set('ledger', 'daily')
  next.set('date', current.date)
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
              onChange={() => show(visible.map((v, index) => i === index ? !v : v))} /> {name}
          </label>)}
          <button className="bt-button" disabled={!canNormalize} onClick={() => normalize(!normalized)}>
            {normalized ? '显示金额' : '归一化'}
          </button>
          <button className="bt-button" onClick={() => { chart.current?.timeScale().fitContent(); lock(''); setHover('') }}>复位</button>
        </div>
      </div>
      <p className="bt-muted">{rows[0].date} 至 {rows.at(-1)?.date} · {rows.length} 个日期 · 上图{normalized ? '以初始资金为 1' : '金额'}，下图各自回撤率</p>
      {failed && <p role="alert">图表加载失败，可通过下方日期选择器逐日核对。</p>}
      <div ref={split.host} className="chart-frame" style={focused ? undefined : { height: split.size }}>
        <div className="chart-host" ref={element} />
        <div ref={marker} className="chart-pin" aria-hidden hidden />
      </div>
      {!focused && <div {...split.separator} />}
      <div className="bt-actions">
        <label>锁定日期 <select value={locked ?? ''} onChange={e => lock(e.target.value)}>
          <option value="">跟随光标</option>
          {rows.map(r => <option key={r.date}>{r.date}</option>)}
        </select></label>
        <strong>{current.date}</strong>
        {!b && params.get('section') !== 'trades' &&
          <Link replace state={state} className="bt-link" to={'?' + next}>查看当日账本 →</Link>}
      </div>
      <p className="bt-actions">
        <span>{names[0]} {session?.nav ?? '—'} · 回撤 {pct(session?.nav_drawdown_pct)}</span>
        <span>{names[1]} {(b ? current.b?.nav : session?.realized_equity) ?? '—'} · 回撤 {pct(b ? current.b?.nav_drawdown_pct : session?.realized_equity_drawdown_pct)}</span>
      </p>
      {!b && session && <p>当日损益 {session.daily_pnl}　浮动盈亏 {session.unrealized_pnl}　持仓 {session.position_qty}</p>}
      <div className="bt-heading"><small>滚轮缩放 · 拖动平移 · 点击锁定日期，读数保留原值</small>
        <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">Charts by TradingView</a>
      </div>
    </section>
  )
}
