import { useEffect, useMemo, useRef, useState } from 'react'
import * as lib from 'lightweight-charts'
import { useSplit } from '@/hooks/useLayout'
import type { Execution, LedgerRow, Replay, Report, Trade } from '@/types/backtest'
import { sessionDate } from '@/utils/backtests'
import { candle, createResearchChart, watchPalette, type Token } from '@/utils/chart'
import { attachDrawings } from '@/utils/drawings'
import { trend } from '@/utils/financial'
import { movingAverages } from '@/utils/market'
import { eventLabels, maPeriods, marked, overlays } from '@/utils/replay'
import { recordDay } from '@/utils/report'
import { Figure } from './BacktestShared'

const labels = { fills: '开平仓', holding: '持仓区间', stop: '止损与更新', trade: '盈亏连线', ma: '策略均线' }
const layers = { fills: true, holding: true, stop: true, trade: true, ma: true }

interface Props {
  report: Report
  data: Replay
  positions?: LedgerRow[]
  trades?: Trade[]
  executions?: Execution[]
  date: string | null
  seq: string | null
  lot: string | null
  select: (day: string, event?: Execution) => void
}

function eventColor(event: Execution, token: Token) {
  const tone = trend(event.realized_pnl)
  return token(event.kind === 'open' ? 'accent' : tone ? 'price-' + tone : 'chart-secondary')
}

const time = (ts: string) => Date.parse(ts) / 1000 as lib.UTCTimestamp

export default function ReplayChart({ report, data, positions, trades, executions, date, seq, lot, select }: Props) {
  const panel = useSplit('replayHeight', '调整日线图高度', 'top', 340)
  const [visible, show] = useState(layers)
  const [hover, inspect] = useState('')
  const host = useRef<HTMLDivElement>(null)
  const graph = useRef<lib.IChartApi | null>(null)
  const dates = useMemo(() => new Map(data.bars.map(b => [sessionDate(b.ts), b])), [data])
  const days = useMemo(() => [...dates.keys()], [dates])
  const lines = useMemo(() => overlays(positions ?? [], trades ?? [], days), [positions, trades, days])
  const averages = useMemo(() => movingAverages(data.bars.map(b => ({ close_price: Number(b.close) })),
    maPeriods(report.strategy)), [data, report])
  const current = executions?.find(e => String(e.seq) === seq && recordDay(e) === date)
  const batch = lot || (current?.lot_id != null ? String(current.lot_id) : '')
  const onSelect = useRef(select)
  const update = useRef<() => void>(() => {})
  const redraw = useRef<() => void>(() => {})
  const options = useRef({ date, batch, current, visible })
  useEffect(() => { onSelect.current = select })
  useEffect(() => {
    options.current = { date, batch, current, visible }
    redraw.current()
  }, [date, batch, current, visible])

  useEffect(() => {
    const el = host.current!
    const g = createResearchChart(lib, el)
    graph.current = g
    const scale = g.timeScale()
    const price = g.addSeries(lib.CandlestickSeries, {
      borderVisible: false, priceFormat: { type: 'price', precision: 4, minMove: 0.0001 },
    })
    const draw = attachDrawings(g, price)
    const markers = lib.createSeriesMarkers(price)
    const ma = averages.map(avg => {
      const series = g.addSeries(lib.LineSeries, { priceLineVisible: false, lastValueVisible: false, lineWidth: 1 })
      series.setData(data.bars.map((bar, i) => {
        const value = avg.values[i], t = time(bar.ts)
        return value == null ? { time: t } : { time: t, value }
      }))
      return series
    })
    const at = (day: string) => time(dates.get(day)!.ts)
    const events = executions?.filter(e => marked(e) && dates.has(recordDay(e))) ?? []
    let priceLine: lib.IPriceLine | undefined
    update.current = () => {
      const day = options.current.date
      const i = day ? days.indexOf(day) : -1
      const view = scale.getVisibleLogicalRange()
      if (view && i >= 0 && (i < view.from || i > view.to)) {
        const half = Math.max(3, (view.to - view.from) / 2)
        scale.setVisibleLogicalRange({ from: i - half, to: i + half })
      }
    }
    const unwatch = watchPalette(g, el, token => {
      price.setData(data.bars.map(b => candle(time(b.ts), +b.open, +b.high, +b.low, +b.close, token)))
      redraw.current = () => {
        const { current: selected, visible: active, batch: chosen, date: locked } = options.current
        ma.forEach((series, i) => series.applyOptions({ visible: active.ma, color: token(i ? 'ma-20' : 'ma-5') }))
        draw(lines.filter(l => active[l.kind] && (!chosen || String(l.lot) === chosen)).map(l => ({
          kind: '趋势线', a: { time: dates.get(l.from)!.ts, price: l.price },
          b: { time: dates.get(l.to)!.ts, price: l.endPrice },
          color: token(l.kind === 'holding' ? 'accent' : l.kind === 'stop' ? 'chart-secondary' : 'price-' + l.tone),
          label: l.kind === 'trade' ? '#' + l.lot + ' ×' + l.qty : '',
        })), locked && dates.has(locked) ? { time: at(locked), color: token('accent') } : undefined)
        markers.setMarkers(events.filter(e => e.kind.startsWith('stop') ? active.stop : active.fills).map(e => ({
          id: String(e.seq), time: at(recordDay(e)), position: e.kind === 'open' ? 'belowBar' : 'aboveBar',
          shape: e.kind === 'open' ? 'arrowUp' : e.kind === 'close' ? 'arrowDown' : 'square',
          text: eventLabels[e.kind] + ' #' + e.seq, color: eventColor(e, token),
          size: e.seq === selected?.seq ? 1.6 : 1,
        })))
        if (priceLine) price.removePriceLine(priceLine)
        priceLine = selected?.price != null && dates.has(recordDay(selected)) ? price.createPriceLine({
          price: Number(selected.price), title: '#' + selected.seq, color: eventColor(selected, token),
        }) : undefined
      }
      redraw.current()
    })
    const dayAt = (t?: lib.Time) => typeof t === 'number' ? sessionDate(new Date(t * 1000).toISOString()) : ''
    g.subscribeCrosshairMove(e => inspect(dayAt(e.time)))
    g.subscribeClick(e => {
      const hit = e.hoveredInfo?.objectId ?? e.hoveredObjectId
      const event = hit == null ? undefined : events.find(item => String(item.seq) === String(hit))
      const day = event ? recordDay(event) : dayAt(e.time)
      if (day) onSelect.current(day, event)
    })
    scale.fitContent()
    update.current()
    return () => {
      unwatch()
      graph.current = null
      update.current = redraw.current = () => {}
      g.remove()
    }
  }, [data, dates, days, lines, averages, executions])
  useEffect(() => { update.current() }, [date, seq])

  const cursor = date || hover || days.at(-1)!
  const bar = dates.get(cursor)
  const dayEvents = executions?.filter(e => recordDay(e) === cursor)
  return <>
    <div className="bt-actions">
      {(Object.keys(labels) as (keyof typeof labels)[]).map(k => {
        const disabled = k === 'ma' && !averages.length
        return <label key={k}><input type="checkbox" checked={!disabled && visible[k]} disabled={disabled}
          onChange={() => show({ ...visible, [k]: !visible[k] })} />
          {labels[k]}{disabled && '（无适用参数）'}</label>
      })}
      <button className="bt-link" onClick={() => graph.current?.timeScale().fitContent()}>复位缩放</button>
      {(date || batch) && <button className="bt-link" onClick={() => select('')}>解除定位</button>}
    </div>
    <div className="bt-actions chart-legend">
      <strong>{cursor}</strong>
      {bar ? <>开 {bar.open}　高 {bar.high}　低 {bar.low}　收 {bar.close}</> : '本日无对应日线'}
      {visible.ma && averages.map((m, i) => <span key={m.period} style={{ color: i ? 'var(--ma-20)' : 'var(--ma-5)' }}>
        MA{m.period} <Figure value={m.values[days.indexOf(cursor)]} format="price" reason="预热不足" />
      </span>)}
    </div>
    <div ref={panel.host} className="chart-frame" style={{ height: panel.size }}>
      <div className="chart-host" ref={host} />
    </div>
    <div {...panel.separator} />
    <div className="bt-actions replay-events">
      {batch && <strong>选中批次 {batch}</strong>}
      {dayEvents?.map(e => <button className="bt-button" key={e.seq} aria-pressed={String(e.seq) === seq}
        onClick={() => select(cursor, e)}>
        {eventLabels[e.kind] ?? e.kind} #{e.seq}{e.lot_id != null && ' · 批次 ' + e.lot_id}
        {e.price != null && ' · ' + e.price}{e.qty != null && ' × ' + e.qty}
        {e.realized_pnl != null && <>　<Figure value={e.realized_pnl} format="amount" signed /></>}
      </button>)}
      {!dayEvents?.length && <small>{executions ? '当日没有执行事件' : '执行明细暂不可用'}</small>}
    </div>
    <div className="bt-heading"><small>点标记查看原执行，点日线锁定当日。持仓与止损按批次记录，连线按分笔净盈亏着色，× 表示数量。</small>
      <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">Charts by TradingView</a>
    </div>
  </>
}
