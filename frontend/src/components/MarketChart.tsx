import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import type { IChartApi, UTCTimestamp } from 'lightweight-charts'
import { getBars } from '@/api/market'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { readPreference, remember, useFocusChart } from '@/hooks/useLayout'
import { formatValue, trend } from '@/utils/financial'
import type { Bar, Period } from '@/types/market'
import { sessionDate, timestamp } from '@/utils/backtests'
import { periodLabel } from '@/utils/market'
import { attachDrawings, dailyValues, type Drawing, type Point } from '@/utils/drawings'
import { calculate } from '@/utils/indicators'
import { useMarketTools } from './MarketTools'
import { ChartEvidence } from './Inspection'
import { QueryState } from './BacktestShared'
import type { Selection } from './DataCheck'
import { OpenConfig } from './ResearchActions'

const time = (r: Bar) => Date.parse(r.datetime) / 1000 as UTCTimestamp
const shade = (id: string, i: number) => 'ma-' + (/^MA\d/.test(id) ? id.slice(2) : [10, 5, 20][i])

function Candles({ rows, selection }: { rows: Bar[]; selection: Selection }) {
  const { focused, toggle, button } = useFocusChart()
  const frame = useRef<HTMLDivElement>(null)
  const focus = () => frame.current?.focus({ preventScroll: true })
  const { instrument_key, interval, start_date, end_date } = selection
  const tools = useMarketTools(rows, instrument_key + '.' + interval, focus)
  const layers = useMemo(() => tools.layers.filter(l => l.enabled).map(layer => ({
    ...layer, plots: calculate(rows, layer),
  })), [rows, tools.layers])
  const { range } = tools
  const [hover, inspect] = useState<number>()
  const cursorKey = 'cursor.' + instrument_key + '.' + interval
  const [locked, lock] = useState<number | undefined>(() => {
    const cursor = readPreference(cursorKey)
    const i = cursor ? rows.findIndex(row => row.datetime === cursor) : -1
    return i < 0 ? undefined : i
  })
  useEffect(() => {
    if (document.activeElement === document.body) focus()
  }, [])
  const marker = useRef<HTMLDivElement>(null)
  const pin = useRef<() => void>(() => { })
  const lockTime = useRef<UTCTimestamp | null>(null)
  useEffect(() => {
    lockTime.current = locked == null ? null : time(rows[locked])
    remember(cursorKey, locked == null ? '' : rows[locked].datetime)
    pin.current()
  }, [locked, rows, cursorKey])
  const [error, fail] = useState(false)
  const el = useRef<HTMLDivElement>(null)
  const chart = useRef<IChartApi | null>(null)
  const last = rows[rows.length - 1]
  const index = locked ?? hover ?? rows.length - 1
  const current = rows[index]
  const direction = trend(current.close_price - current.open_price)
  const zoomKey = 'zoom.' + instrument_key + '.' + interval
  const clickTimer = useRef<number | undefined>(undefined)
  const mark = useRef<(dates: string[]) => void>(() => { })
  const paint = useRef<(shapes: Drawing[]) => void>(() => { })
  const controller = useRef(tools)
  useEffect(() => {
    controller.current = tools
    paint.current(tools.shapes)
  })
  useEffect(() => mark.current(range), [range])
  useEffect(() => {
    let disposed = false
    const host = el.current!
    let unwatch: (() => void) | undefined
    let timer: number | undefined
    Promise.all([import('lightweight-charts'), import('@/utils/chart')]).then(([lib, helpers]) => {
      const { bindPin, createResearchChart, watchPalette } = helpers
      if (disposed) return
      const graph = createResearchChart(lib, host, interval === '1m')
      chart.current = graph
      const priceFormat = { type: 'price' as const, precision: 4, minMove: 0.0001 }
      const price = graph.addSeries(lib.CandlestickSeries, { borderVisible: false, priceFormat })
      paint.current = attachDrawings(graph, price)
      paint.current(controller.current.shapes)
      let pane = 0
      const plots = layers.flatMap(layer => {
        const p = ['VOL', 'MACD', 'RSI', 'KDJ'].includes(layer.id) ? ++pane : 0
        return layer.plots.map(({ values, histogram }, j) => {
          const series = histogram ? graph.addSeries(lib.HistogramSeries, {
            priceFormat: layer.id === 'VOL' ? { type: 'volume' } : priceFormat, priceLineVisible: false, lastValueVisible: false,
          }, p) : graph.addSeries(lib.LineSeries, {
            priceFormat, priceLineVisible: false, lastValueVisible: false, lineWidth: layer.width, lineStyle: j as 0 | 1 | 2,
          }, p)
          return { series, layer, values, j, histogram }
        })
      })
      const markers = lib.createSeriesMarkers(price)
      const stop = watchPalette(graph, host, token => {
        const up = token('price-up'), down = token('price-down'), flat = token('price-flat')
        const volUp = token('volume-up'), volDown = token('volume-down')
        const color = (r: Bar, rise = up, fall = down) =>
          r.close_price === r.open_price ? flat : r.close_price > r.open_price ? rise : fall
        price.setData(rows.map(r => ({
          time: time(r), open: r.open_price, high: r.high_price, low: r.low_price, close: r.close_price,
          color: color(r), wickColor: color(r),
        })))
        for (const { series, layer, values, j, histogram } of plots) {
          series.applyOptions({ color: layer.color || token(shade(layer.id, j)) })
          series.setData(rows.map((r, i) => {
            const value = values[i]
            if (value == null) return { time: time(r) }
            const fill = layer.id === 'VOL' ? color(r, volUp, volDown) : value > 0 ? volUp : volDown
            return { time: time(r), value, ...(histogram && { color: layer.color || fill }) }
          }))
        }
        mark.current = dates => markers.setMarkers(dates.map((date, i) => ({
          time: Date.parse(date) / 1000 as UTCTimestamp, position: 'aboveBar', shape: 'arrowDown',
          color: token('accent'), text: i ? '止' : '起',
        })))
        mark.current(controller.current.range)
      })
      pin.current = bindPin(graph, marker.current!, () => lockTime.current)
      graph.panes().slice(1).forEach(p => p.setHeight(82))
      const scale = graph.timeScale()
      const saved = new URLSearchParams(readPreference(zoomKey) || '')
      const from = Number(saved.get('from')), to = Number(saved.get('to'))
      if (saved.get('start') === start_date && saved.get('end') === end_date
        && Number.isFinite(from) && Number.isFinite(to) && to > from && to >= 0 && from < rows.length) {
        scale.setVisibleLogicalRange({ from, to })
      } else scale.fitContent()
      const saveZoom = () => {
        const view = scale.getVisibleLogicalRange()
        if (view) remember(zoomKey, new URLSearchParams({
          start: start_date, end: end_date, from: String(view.from), to: String(view.to),
        }).toString())
      }
      scale.subscribeVisibleLogicalRangeChange(() => {
        clearTimeout(timer)
        timer = window.setTimeout(saveZoom, 80)
      })
      window.addEventListener('pagehide', saveZoom)
      unwatch = () => { window.removeEventListener('pagehide', saveZoom); saveZoom(); stop() }
      graph.subscribeCrosshairMove(e => {
        const i = Math.round(e.logical ?? -1)
        inspect(rows[i] ? i : undefined)
      })
      graph.subscribeClick(e => {
        const i = Math.round(e.logical ?? -1)
        if (!rows[i]) return
        focus()
        const value = e.point && !e.paneIndex ? price.coordinateToPrice(e.point.y) : null
        const point: Point | null = value == null ? null : { time: rows[i].datetime, price: Number(value.toFixed(6)) }
        clearTimeout(clickTimer.current)
        if (controller.current.tool) {
          if (point) controller.current.pick(point)
        } else clickTimer.current = window.setTimeout(() => lock(i), 230)
      })
      fail(false)
    }).catch(() => { if (!disposed) fail(true) })
    return () => {
      disposed = true
      unwatch?.()
      pin.current = () => { }
      clearTimeout(timer)
      mark.current = () => { }
      paint.current = () => { }
      clearTimeout(clickTimer.current)
      chart.current?.remove()
      chart.current = null
    }
  }, [rows, layers, interval, zoomKey, start_date, end_date])
  function step(dir: number) {
    const i = Math.max(0, Math.min(rows.length - 1, index + dir))
    clearTimeout(clickTimer.current)
    lock(i)
    const scale = chart.current?.timeScale(), view = scale?.getVisibleLogicalRange()
    if (!view || !scale) return
    const shift = i < view.from ? i - view.from - 1 : i > view.to ? i - view.to + 1 : 0
    if (shift) scale.setVisibleLogicalRange({ from: view.from + shift, to: view.to + shift })
  }
  useEffect(() => {
    function arrow(e: KeyboardEvent) {
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.isComposing || e.keyCode === 229 ||
        document.querySelector('dialog[open]') || e.target instanceof Element &&
        e.target.closest('input,textarea,select,[contenteditable],[role=separator]')) return
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault()
        focus()
        step(e.key === 'ArrowLeft' ? -1 : 1)
      }
    }
    window.addEventListener('keydown', arrow)
    return () => window.removeEventListener('keydown', arrow)
  })
  const dates = range.length === 2 ? { start_date: sessionDate(range[0]), end_date: sessionDate(range[1]) }
    : { start_date, end_date }
  return <section className={'bt-panel chart-panel price-chart' + (focused ? ' is-focused' : '')}>
    <div className="bt-heading">
      <h2>{instrument_key} · {periodLabel[interval as Period]}</h2>
      <button className="bt-button focus-toggle" ref={button} onClick={toggle}>{focused ? '退出专注' : '专注查看'}</button>
    </div>
    <p className="bt-muted">历史行情 · {rows.length} 根 · 最后收盘 {timestamp(last.datetime)}（北京）</p>
    {tools.panel}
    <div className="bt-actions chart-legend quote-readout">
      <strong>{locked != null && '已锁定 '}{timestamp(current.datetime)}</strong>
      <span>开 {formatValue(current.open_price, 'price')}</span><span>高 {formatValue(current.high_price, 'price')}</span>
      <span>低 {formatValue(current.low_price, 'price')}</span>
      <span data-trend={direction}>收 {formatValue(current.close_price, 'price')} {direction === 'up' ? '涨' : direction === 'down' ? '跌' : '平'}</span>
      {layers.some(l => l.id === 'VOL') && <span>VOL 成交量 {formatValue(current.volume, 'volume')}</span>}
    </div>
    <div className="bt-actions chart-legend">
      {layers.filter(l => l.id !== 'VOL').flatMap(layer => layer.plots.map(({ name, values }, j) =>
        <span key={layer.id + j} style={{ color: layer.color || 'var(--' + shade(layer.id, j) + ')' }}>
          {name} {values[index] == null ? '—' : formatValue(values[index], 'price')}
        </span>))}
      <small>预热不足留空</small>
    </div>
    {error && <p role="alert">图表加载失败，可在数据页核对原始记录。</p>}
    <div className="chart-frame" tabIndex={0} ref={frame} aria-label="历史 K 线，左右逐根查看"
      style={{ minHeight: 240 + layers.filter(l => ['VOL', 'MACD', 'RSI', 'KDJ'].includes(l.id)).length * 84 }}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing || e.ctrlKey || e.metaKey || e.altKey) return
        if (e.key === 'Escape' && !e.defaultPrevented && locked != null) { e.preventDefault(); lock(undefined) }
      }}
      onDoubleClick={e => {
        clearTimeout(clickTimer.current)
        const graph = chart.current
        if (!graph || tools.tool) return
        const rect = e.currentTarget.getBoundingClientRect()
        if (e.clientX - rect.left >= graph.timeScale().width()) {
          graph.panes().forEach((_, i) => graph.priceScale('right', i).setAutoScale(true))
        } else if (e.clientY - rect.top < graph.paneSize(0).height) toggle()
      }}>
      <div className="chart-host" ref={el} />
      <div ref={marker} className="chart-pin" aria-hidden hidden />
    </div>
    <div className="bt-actions">
      <button className="bt-button" disabled={locked == null} onClick={() => lock(undefined)}>解除锁定</button>
      <button className="bt-button" onClick={() => chart.current?.timeScale().fitContent()}>复位缩放</button>
      {range.length === 2 && <span role="status">选区　{range.map(timestamp).join(' 至 ')}</span>}
      <Link className="bt-link" state={{ market: new URLSearchParams({ ...selection }).toString() }} to={'/data?' + new URLSearchParams({ instrument_key, interval, ...dates })}>检查数据</Link>
      <OpenConfig origin="行情" values={dailyValues(instrument_key, range)}
        note={(interval === '1m' ? '分钟图仅用于研究，回测使用日线。' : '') + (range.length !== 2 ? '尚未选区间，请确认起止日期。' : '仅带入标的和交易日期。')}>配置日线回测</OpenConfig>
    </div>
    <ChartEvidence selection={selection} rows={rows} />
    <div className="bt-heading">
      <small>单击锁定 · 左右逐根 · 上下切标的 · 键入代码搜索 · 双击主图专注</small>
      <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">Charts by TradingView</a>
    </div>
  </section>
}

export default function MarketChart({ selection, query, visit }: { selection: Selection; query: string; visit: (id: string) => void }) {
  const { data, ...state } = useBacktestQuery(getBars, query)
  useEffect(() => { if (data?.length) visit(selection.instrument_key) }, [data, visit, selection.instrument_key])
  if (!data) return <QueryState name="历史行情" {...state} />
  if (!data.length) return <p className="bt-empty">所选区间暂无行情，请检查标的、周期与日期。</p>
  return <Candles rows={data} selection={selection} />
}
