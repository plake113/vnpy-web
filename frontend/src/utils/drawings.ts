import type { IChartApi, IPrimitivePaneRenderer, ISeriesApi, UTCTimestamp } from 'lightweight-charts'
import type { Bar } from '@/types/market'
import { sessionDate } from './backtests'

export const tools = ['水平线', '趋势线', '矩形', '文字', '测量', '选区'] as const
export type Tool = typeof tools[number]
export type Point = { time: string; price: number }
export type Drawing = { kind: Tool; a: Point; b?: Point; label: string; color: string }
export const twoPoints = (kind: Tool) => kind !== '水平线' && kind !== '文字'

export function measure(a: Point, b: Point) {
  const [start, end] = [a.time, b.time].sort((x, y) => Date.parse(x) - Date.parse(y))
  return { start, end, delta: b.price - a.price }
}

export function parseDrawings(input: unknown): Drawing[] {
  const valid = (p: Point) => Number.isFinite(Date.parse(p.time)) && Number.isFinite(p.price)
  if (!Array.isArray(input) || input.some(d => !tools.includes(d.kind) || !valid(d.a) || (twoPoints(d.kind) && !valid(d.b))
    || typeof d.label !== 'string' || !/^#[0-9a-f]{6}$/i.test(d.color))) throw new Error('标注无效')
  return input
}

export function restoreRange(value: unknown, rows: Bar[]): string[] {
  if (!Array.isArray(value) || value.length !== 2 || !value.every(t => rows.some(row => row.datetime === t))) return []
  return [...value].sort((a, b) => Date.parse(a) - Date.parse(b))
}

export function dailyValues(instrument_key: string, range: string[]) {
  return { instrument_key, ...(range.length === 2 && { start_date: sessionDate(range[0]), end_date: sessionDate(range[1]) }) }
}

// 使用主图原生绘图扩展。每次绘制均从收盘时间和价格换算坐标，不保存屏幕像素。
export function attachDrawings(graph: IChartApi, price: ISeriesApi<'Candlestick'>) {
  let shapes: Drawing[] = []
  let cursor: { time: UTCTimestamp; color: string } | undefined
  let update = () => { }
  function locate(p: Point) {
    const x = graph.timeScale().timeToCoordinate(Date.parse(p.time) / 1000 as UTCTimestamp)
    const y = price.priceToCoordinate(p.price)
    return x == null || y == null ? null : { x, y }
  }
  const renderer: IPrimitivePaneRenderer = {
    draw(target) {
      target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
        if (cursor) {
          const x = graph.timeScale().timeToCoordinate(cursor.time)
          if (x != null) {
            ctx.save()
            ctx.fillStyle = cursor.color
            ctx.fillRect(x - 1, 0, 2, mediaSize.height)
            ctx.restore()
          }
        }
        for (const d of shapes) {
          const a = locate(d.a), b = d.b && locate(d.b)
          if (!a || (d.b && !b)) continue
          ctx.save()
          ctx.strokeStyle = d.color
          ctx.fillStyle = d.color
          ctx.lineWidth = 1.7
          ctx.font = 'bold 13px sans-serif'
          if (d.kind === '矩形' && b) {
            ctx.fillStyle = d.color + '20'
            ctx.fillRect(a.x, a.y, b.x - a.x, b.y - a.y)
            ctx.strokeRect(a.x, a.y, b.x - a.x, b.y - a.y)
            ctx.fillStyle = d.color
          } else if (d.kind === '水平线' || b) {
            if (d.kind === '测量') ctx.setLineDash([5, 3])
            ctx.beginPath()
            ctx.moveTo(b ? a.x : 0, a.y)
            ctx.lineTo(b?.x ?? mediaSize.width, b?.y ?? a.y)
            ctx.stroke()
          }
          for (const pt of [a, b]) if (pt) {
            ctx.beginPath(); ctx.arc(pt.x, pt.y, 3.5, 0, Math.PI * 2); ctx.fill()
          }
          const text = d.label || (d.kind === '水平线' ? String(d.a.price) : '')
          if (text) ctx.fillText(text, Math.max(2, Math.min(a.x + 6, mediaSize.width - ctx.measureText(text).width - 5)), a.y - 7)
          ctx.restore()
        }
      })
    },
  }
  const views = [{ renderer: () => renderer }]
  price.attachPrimitive({ attached({ requestUpdate }) { update = requestUpdate }, paneViews: () => views })
  return (next: Drawing[], pin?: typeof cursor) => {
    shapes = next
    cursor = pin
    update()
  }
}
