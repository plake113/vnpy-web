import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import type { IChartApi, UTCTimestamp } from 'lightweight-charts'
import { getBars } from '@/api/market'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { readPreference, remember, useFocusChart } from '@/hooks/useLayout'
import { formatValue, trend } from '@/utils/financial'
import type { Bar, Period } from '@/types/market'
import { sessionDate, timestamp } from '@/utils/backtests'
import { movingAverages, periodLabel } from '@/utils/market'
import { QueryState } from './BacktestShared'
import type { Selection } from './DataCheck'
import { OpenConfig } from './ResearchActions'

function Candles({ rows, selection }: { rows: Bar[]; selection: Selection }) {
  const { focused, toggle, button } = useFocusChart()
  const averages = useMemo(() => movingAverages(rows), [rows])
  const [hover, inspect] = useState<number>()
  const [locked, lock] = useState<number>()
  const marker = useRef<HTMLDivElement>(null)
  const pin = useRef<() => void>(() => {})
  const lockTime = useRef<UTCTimestamp | null>(null)
  const time = (row: Bar) => Date.parse(row.datetime) / 1000 as UTCTimestamp
  useEffect(() => {
    lockTime.current = locked == null ? null : time(rows[locked])
    pin.current()
  }, [locked, rows])
  const [error, fail] = useState(false)
  const [range, select] = useState<string[]>([])
  const [selecting, picking] = useState(false)
  const el = useRef<HTMLDivElement>(null)
  const chart = useRef<IChartApi | null>(null)
  const { instrument_key, interval, start_date, end_date } = selection
  const last = rows[rows.length - 1]
  const index = locked ?? hover ?? rows.length - 1
  const current = rows[index]
  const direction = trend(current.close_price - current.open_price)
  const zoomKey = 'zoom.' + instrument_key + '.' + interval
  const clickTimer = useRef<number | undefined>(undefined)
  const mark = useRef<(dates: string[]) => void>(() => {})
  const selected = useRef(range)
  const pick = useRef<(index: number) => void>(() => {})
  useEffect(() => {
    selected.current = range
    mark.current(range)
    pick.current = i => {
      lock(i)
      if (!selecting) return
      select([...range, rows[i].datetime].sort())
      if (range.length) picking(false)
    }
  }, [range, selecting, rows])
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
      const lines = averages.map(({ values }) => {
        const line = graph.addSeries(lib.LineSeries, {
          priceFormat, priceLineVisible: false, lastValueVisible: false, lineWidth: 1,
        })
        line.setData(rows.map((r, i) => {
          const value = values[i]
          return value == null ? { time: time(r) } : { time: time(r), value }
        }))
        return line
      })
      const volume = graph.addSeries(lib.HistogramSeries, { priceFormat: { type: 'volume' }, priceLineVisible: false }, 1)
      const markers = lib.createSeriesMarkers(price)
      unwatch = watchPalette(graph, host, token => {
        const up = token('price-up'), down = token('price-down'), flat = token('price-flat')
        const volUp = token('volume-up'), volDown = token('volume-down')
        const color = (r: Bar, rise = up, fall = down) =>
          r.close_price === r.open_price ? flat : r.close_price > r.open_price ? rise : fall
        price.setData(rows.map(r => ({
          time: time(r), open: r.open_price, high: r.high_price, low: r.low_price, close: r.close_price,
          color: color(r), wickColor: color(r),
        })))
        volume.setData(rows.map(r => ({ time: time(r), value: r.volume, color: color(r, volUp, volDown) })))
        lines.forEach((line, i) => line.applyOptions({ color: token('ma-' + averages[i].period) }))
        mark.current = dates => markers.setMarkers(dates.map((date, i) => ({
          time: Date.parse(date) / 1000 as UTCTimestamp, position: 'aboveBar', shape: 'arrowDown',
          color: token('accent'), text: i ? '止' : '起',
        })))
        mark.current(selected.current)
      })
      pin.current = bindPin(graph, marker.current!, () => lockTime.current)
      graph.panes()[1]?.setHeight(88)
      const scale = graph.timeScale()
      const saved = new URLSearchParams(readPreference(zoomKey) || '')
      const from = Number(saved.get('from')), to = Number(saved.get('to'))
      if (saved.get('start') === start_date && saved.get('end') === end_date
        && Number.isFinite(from) && Number.isFinite(to) && to > from && to >= 0 && from < rows.length) {
        scale.setVisibleLogicalRange({ from, to })
      } else scale.fitContent()
      scale.subscribeVisibleLogicalRangeChange(range => {
        if (!range) return
        clearTimeout(timer)
        timer = window.setTimeout(() => remember(zoomKey, new URLSearchParams({
          start: start_date, end: end_date, from: String(range.from), to: String(range.to),
        }).toString()), 80)
      })
      const indexAt = (logical?: number) => logical == null ? undefined : Math.round(logical)
      graph.subscribeCrosshairMove(e => {
        const i = indexAt(e.logical)
        inspect(i != null && rows[i] ? i : undefined)
      })
      graph.subscribeClick(e => {
        const i = indexAt(e.logical)
        if (i != null && rows[i]) {
          clearTimeout(clickTimer.current)
          clickTimer.current = window.setTimeout(() => pick.current(i), 260)
        }
      })
      fail(false)
    }).catch(() => { if (!disposed) fail(true) })
    return () => {
      disposed = true
      unwatch?.()
      pin.current = () => {}
      clearTimeout(timer)
      mark.current = () => {}
      clearTimeout(clickTimer.current)
      chart.current?.remove()
      chart.current = null
    }
  }, [rows, averages, interval, zoomKey, start_date, end_date])
  const dates = range.length === 2 ? { start_date: sessionDate(range[0]), end_date: sessionDate(range[1]) }
    : { start_date, end_date }
  return <section className={'bt-panel chart-panel price-chart' + (focused ? ' is-focused' : '')}>
    <div className="bt-heading">
      <h2>{instrument_key} · {periodLabel[interval as Period]}</h2>
      <button className="bt-button focus-toggle" ref={button} onClick={toggle}>{focused ? '退出专注' : '专注查看'}</button>
    </div>
    <p className="bt-muted">历史行情 · {rows.length} 根 · 最后收盘 {timestamp(last.datetime)}（北京）</p>
    <div className="bt-actions chart-legend quote-readout">
      <strong>{locked != null && '已锁定 '}{timestamp(current.datetime)}</strong>
      <span>开 {formatValue(current.open_price, 'price')}</span><span>高 {formatValue(current.high_price, 'price')}</span>
      <span>低 {formatValue(current.low_price, 'price')}</span>
      <span data-trend={direction}>收 {formatValue(current.close_price, 'price')} {direction === 'up' ? '涨' : direction === 'down' ? '跌' : '平'}</span>
      <span>VOL 成交量 {formatValue(current.volume, 'volume')}</span>
    </div>
    <div className="bt-actions chart-legend">
      {averages.map(({ period, values }) => <span key={period} style={{ color: 'var(--ma-' + period + ')' }}>
        MA{period} {values[index] == null ? '—' : formatValue(values[index], 'price')}
      </span>)}
      <small>原始报价与成交量 · 均线预热不足留空</small>
    </div>
    {error && <p role="alert">图表加载失败，可在数据页核对原始记录。</p>}
    <div className="chart-frame" onDoubleClick={() => { clearTimeout(clickTimer.current); toggle() }}>
      <div className="chart-host" ref={el} />
      <div ref={marker} className="chart-pin" aria-hidden hidden />
    </div>
    <div className="bt-actions">
      <button className="bt-button" disabled={locked == null} onClick={() => lock(undefined)}>解除锁定</button>
      <button className="bt-button" onClick={() => chart.current?.timeScale().fitContent()}>复位缩放</button>
      <button className="bt-button" onClick={() => { picking(!selecting && !range.length); select([]) }}>
        {selecting ? '取消选区' : range.length ? '清空选区' : '选择区间'}</button>
      <span role="status">{range.map(timestamp).join(' 至 ')} {selecting && (range.length ? '请选择终点' : '请在图上选择起点')}</span>
      <Link className="bt-link" to={'/data?' + new URLSearchParams({ instrument_key, interval, ...dates })}>检查数据</Link>
      <OpenConfig origin="行情" values={{ instrument_key, ...dates }}
        note={interval === '1m' ? '仅带入标的和交易日期，回测使用日线。' : undefined}>配置日线回测</OpenConfig>
    </div>
    <div className="bt-heading">
      <small>单击锁定 · 滚轮缩放 · 拖动平移 · 双击切换专注 · 行情批次待核实</small>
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
