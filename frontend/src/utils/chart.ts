import type { IChartApi, Time, UTCTimestamp } from 'lightweight-charts'
import { timestamp } from './backtests'

type Library = typeof import('lightweight-charts')

export function axisTime(time: Time, minute: boolean) {
  if (typeof time === 'string') return time
  if (typeof time === 'number') return timestamp(new Date(time * 1000).toISOString()).slice(0, minute ? 16 : 10)
  return [time.year, String(time.month).padStart(2, '0'), String(time.day).padStart(2, '0')].join('-')
}

export function createResearchChart(lib: Library, host: HTMLElement, minute = false) {
  return lib.createChart(host, {
    autoSize: true, crosshair: { mode: lib.CrosshairMode.Normal },
    rightPriceScale: { borderVisible: false },
    localization: { locale: 'zh-CN', timeFormatter: (time: Time) => axisTime(time, minute) },
    timeScale: {
      borderVisible: false, timeVisible: minute, secondsVisible: false, lockVisibleTimeRangeOnResize: true,
      fixLeftEdge: true, fixRightEdge: true, tickMarkMaxCharacterLength: minute ? 11 : 10,
      tickMarkFormatter: (time: Time) => axisTime(time, minute).slice(minute ? 5 : 0),
    },
  })
}

export type Token = (name: string) => string

// 只更新图表样式。重新挂载会丢掉当前可见范围、十字光标和选区。
export function watchPalette(graph: IChartApi, host: HTMLElement, paint: (token: Token) => void) {
  function update() {
    const css = getComputedStyle(host)
    const token: Token = name => css.getPropertyValue('--' + name).trim()
    const prefs = document.documentElement.dataset
    const grid = { color: token('grid-line'), visible: prefs.grid !== 'false' }
    const visible = prefs.crosshair !== 'false'
    const cursor = { visible, labelVisible: visible, color: token('text-secondary'), labelBackgroundColor: token('chart-label') }
    const scale = graph.timeScale()
    const range = scale.getVisibleLogicalRange()
    graph.applyOptions({
      grid: { vertLines: grid, horzLines: grid },
      layout: { background: { color: token('surface-canvas') }, textColor: token('text-secondary'),
        panes: { separatorColor: token('grid-line') } },
      crosshair: { vertLine: cursor, horzLine: cursor },
    })
    paint(token)
    if (range) scale.setVisibleLogicalRange(range)
  }
  update()
  const observer = new MutationObserver(update)
  observer.observe(document.documentElement, { attributeFilter: ['data-theme', 'data-price-scheme', 'data-grid', 'data-crosshair'] })
  return () => observer.disconnect()
}

export function bindPin(graph: IChartApi, marker: HTMLElement, time: () => Time | null) {
  const scale = graph.timeScale()
  function pin() {
    const at = time()
    const x = at == null ? null : scale.timeToCoordinate(at)
    marker.hidden = x == null || x < 0 || x > scale.width()
    if (x != null) marker.style.left = x + 'px'
  }
  scale.subscribeVisibleLogicalRangeChange(pin)
  scale.subscribeSizeChange(pin)
  pin()
  return pin
}

// 行情浏览与运行复盘使用相同的 UTC 收盘轴、涨跌偏好与影线样式。
export function candle(time: UTCTimestamp, open: number, high: number, low: number, close: number, token: Token) {
  const color = token(open === close ? 'price-flat' : close > open ? 'price-up' : 'price-down')
  return { time, open, high, low, close, color, wickColor: color }
}
