import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import type { IChartApi, Time, UTCTimestamp } from 'lightweight-charts'
import { getBars } from '@/api/market'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { readPreference, remember, useFocusChart } from '@/hooks/useLayout'
import { usePreferencesStore } from '@/stores/preferencesStore'
import type { Bar, Period } from '@/types/market'
import { sessionDate, timestamp } from '@/utils/backtests'
import { periodLabel } from '@/utils/market'
import { QueryState } from './BacktestShared'
import type { Selection } from './DataCheck'
import { OpenConfig } from './ResearchActions'

function Candles({ rows, selection }: { rows: Bar[]; selection: Selection }) {
  const { focused, toggle, button } = useFocusChart()
  const theme = usePreferencesStore(s => s.theme)
  const [hover, inspect] = useState<Bar>()
  const [error, fail] = useState(false)
  const [range, select] = useState<string[]>([])
  const [selecting, picking] = useState(false)
  const el = useRef<HTMLDivElement>(null)
  const chart = useRef<IChartApi | null>(null)
  const { instrument_key, interval, start_date, end_date } = selection
  const last = rows[rows.length - 1]
  const current = hover ?? last
  const zoomKey = 'zoom.' + instrument_key + '.' + interval
  const clickTimer = useRef<number | undefined>(undefined)
  const mark = useRef<(dates: string[]) => void>(() => {})
  const selected = useRef(range)
  const pick = useRef<(date: string) => void>(() => {})
  useEffect(() => {
    selected.current = range
    mark.current(range)
    pick.current = date => {
      if (!selecting) return
      select([...range, date].sort())
      if (range.length) picking(false)
    }
  }, [range, selecting])
  useEffect(() => {
    let disposed = false
    const host = el.current!
    import('lightweight-charts').then(({ createChart, CandlestickSeries, HistogramSeries, ColorType, createSeriesMarkers }) => {
      if (disposed) return
      const css = getComputedStyle(host)
      const token = (key: string) => css.getPropertyValue('--' + key).trim()
      const up = token('price-up'), down = token('price-down')
      const grid = { color: token('grid-line') }
      const format = (time: Time) => timestamp(new Date(Number(time) * 1000).toISOString())
      const minute = interval === '1m'
      const graph = createChart(host, {
        autoSize: true, grid: { vertLines: grid, horzLines: grid },
        layout: { background: { type: ColorType.Solid, color: token('surface-canvas') }, textColor: token('text-secondary') },
        rightPriceScale: { borderVisible: false },
        localization: { locale: 'zh-CN', timeFormatter: (time: Time) => format(time).slice(0, minute ? 16 : 10) },
        timeScale: { borderVisible: false, timeVisible: minute, secondsVisible: false,
          lockVisibleTimeRangeOnResize: true,
          tickMarkFormatter: (time: Time) => minute ? format(time).slice(5, 16) : format(time).slice(0, 10) },
      })
      chart.current = graph
      const price = graph.addSeries(CandlestickSeries, {
        upColor: up, downColor: down, wickUpColor: up, wickDownColor: down, borderVisible: false,
        priceFormat: { type: 'price', precision: 4, minMove: 0.0001 },
      })
      const volume = graph.addSeries(HistogramSeries, { priceFormat: { type: 'volume' }, priceLineVisible: false }, 1)
      const time = (row: Bar) => Date.parse(row.datetime) / 1000 as UTCTimestamp
      price.setData(rows.map(r => ({ time: time(r), open: r.open_price, high: r.high_price, low: r.low_price, close: r.close_price })))
      volume.setData(rows.map(r => ({ time: time(r), value: r.volume, color: r.close_price >= r.open_price ? up : down })))
      const markers = createSeriesMarkers(price)
      mark.current = dates => markers.setMarkers(dates.map((date, i) => ({
        time: Date.parse(date) / 1000 as UTCTimestamp, position: 'aboveBar', shape: 'arrowDown',
        color: token('accent'), text: i ? '止' : '起',
      })))
      mark.current(selected.current)
      graph.panes()[1]?.setHeight(88)
      const scale = graph.timeScale()
      const saved = new URLSearchParams(readPreference(zoomKey) || '')
      const from = Number(saved.get('from')), to = Number(saved.get('to'))
      if (saved.get('start') === start_date && saved.get('end') === end_date
        && Number.isFinite(from) && Number.isFinite(to) && to > from && to >= 0 && from < rows.length) {
        scale.setVisibleLogicalRange({ from, to })
      } else scale.fitContent()
      let timer: number | undefined
      scale.subscribeVisibleLogicalRangeChange(range => {
        if (!range) return
        clearTimeout(timer)
        timer = window.setTimeout(() => remember(zoomKey, new URLSearchParams({
          start: start_date, end: end_date, from: String(range.from), to: String(range.to),
        }).toString()), 80)
      })
      graph.subscribeCrosshairMove(e => inspect(e.logical == null ? undefined : rows[Math.round(e.logical)]))
      graph.subscribeClick(e => {
        const row = e.logical == null ? undefined : rows[Math.round(e.logical)]
        if (row) {
          clearTimeout(clickTimer.current)
          clickTimer.current = window.setTimeout(() => pick.current(row.datetime), 260)
        }
      })
      fail(false)
    }).catch(() => { if (!disposed) fail(true) })
    return () => {
      disposed = true
      mark.current = () => {}
      clearTimeout(clickTimer.current)
      chart.current?.remove()
      chart.current = null
    }
  }, [rows, theme, interval, zoomKey, start_date, end_date])
  const dates = range.length === 2 ? { start_date: sessionDate(range[0]), end_date: sessionDate(range[1]) }
    : { start_date, end_date }
  return <section className={'bt-panel chart-panel price-chart' + (focused ? ' is-focused' : '')}>
    <div className="bt-heading">
      <h2>{instrument_key} · {periodLabel[interval as Period]}</h2>
      <button className="bt-button focus-toggle" ref={button} onClick={toggle}>{focused ? '退出专注' : '专注查看'}</button>
    </div>
    <p className="bt-muted">历史行情 · {rows.length} 根 · 最后收盘 {timestamp(last.datetime)}（北京）</p>
    <div className="bt-actions quote-readout">
      <strong>{timestamp(current.datetime)}</strong>
      <span>开 {current.open_price}</span><span>高 {current.high_price}</span><span>低 {current.low_price}</span>
      <span>收 {current.close_price}</span><span>量 {current.volume}</span>
    </div>
    {error && <p role="alert">图表加载失败，可在数据页核对原始记录。</p>}
    <div className="chart-frame" onDoubleClick={() => { clearTimeout(clickTimer.current); toggle() }}>
      <div className="chart-host" ref={el} />
    </div>
    <div className="bt-actions">
      <button className="bt-button" onClick={() => chart.current?.timeScale().fitContent()}>复位缩放</button>
      <button className="bt-button" onClick={() => { picking(!selecting && !range.length); select([]) }}>
        {selecting ? '取消选区' : range.length ? '清空选区' : '选择区间'}</button>
      <span role="status">{range.map(timestamp).join(' 至 ')} {selecting && (range.length ? '请选择终点' : '请在图上选择起点')}</span>
      <Link className="bt-link" to={'/data?' + new URLSearchParams({ instrument_key, interval, ...dates })}>检查数据</Link>
      <OpenConfig origin="行情" values={{ instrument_key, ...dates }}
        note={interval === '1m' ? '仅带入标的和交易日期，回测使用日线。' : undefined}>配置日线回测</OpenConfig>
    </div>
    <div className="bt-heading">
      <small>滚轮缩放 · 拖动平移 · 双击切换专注 · 行情批次待核实</small>
      <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">Charts by TradingView</a>
    </div>
  </section>
}

export default function MarketChart({ selection, query }: { selection: Selection; query: string }) {
  const { data, ...state } = useBacktestQuery(getBars, query)
  if (!data) return <QueryState name="历史行情" {...state} />
  if (!data.length) return <p className="bt-empty">所选区间暂无行情，请检查标的、周期与日期。</p>
  return <Candles rows={data} selection={selection} />
}
