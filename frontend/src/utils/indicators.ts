import type { Bar } from '@/types/market'
import { maWindows } from './market'

export interface Layer {
  id: string
  enabled: boolean
  params: number[]
  labels: string[]
  color: string
  width: 1 | 2 | 3 | 4
}
type Values = (number | null)[]
export interface Plot { name: string; values: Values; histogram?: boolean }

export function defaults(): Layer[] {
  const layer = (id: string, params: number[], labels = ['周期'], enabled = false): Layer =>
    ({ id, params, labels, enabled, width: 1, color: '' })
  return [
    ...maWindows.map(n => layer('MA' + n, [n], ['周期'], true)), layer('VOL', [], [], true),
    layer('EMA', [12]), layer('BOLL', [20, 2], ['周期', '倍数']),
    layer('MACD', [12, 26, 9], ['快线', '慢线', '信号']), layer('RSI', [14]),
    layer('KDJ', [9, 3, 3], ['周期', 'K 平滑', 'D 平滑']),
  ]
}

export function validate(layer: Layer) {
  if (!Array.isArray(layer.params) || layer.params.length !== layer.labels.length ||
    layer.params.some((n, i) => !Number.isFinite(n) || n <= 0 || n > 500 ||
      (layer.labels[i] !== '倍数' && !Number.isInteger(n)))) return '周期须为 1–500 的整数，倍数须大于 0 且不超过 500'
  if (layer.id === 'MACD' && layer.params[0] >= layer.params[1]) return '快线周期必须小于慢线周期'
  if (![1, 2, 3, 4].includes(layer.width) || typeof layer.color !== 'string' ||
    (layer.color && !/^#[0-9a-f]{6}$/i.test(layer.color)) || typeof layer.enabled !== 'boolean') return '颜色、线宽或显隐设置无效'
  return ''
}

export function restoreLayers(value: unknown): Layer[] {
  const base = defaults()
  if (!Array.isArray(value) || value.length !== base.length) throw new Error('指标设置不完整')
  return base.map((layer, i) => {
    const next = { ...value[i], labels: layer.labels }
    if (next.id !== layer.id || validate(next)) throw new Error('指标设置无效')
    return next
  })
}

// 简单均值初始化。信号线从首个有效 DIF 开始积累，预热空位不按零处理。
function ema(data: Values, n: number): Values {
  let value = 0, count = 0
  return data.map(x => {
    if (x == null) return null
    if (++count <= n) {
      value += x
      if (count < n) return null
      value /= n
    } else value += (x - value) * 2 / (n + 1)
    return value
  })
}

export function calculate(rows: Bar[], { id, params: [n, m, s] }: Layer): Plot[] {
  const prices = rows.map(r => r.close_price)
  const line = (name: string, values: Values, histogram = false) => ({ name, values, histogram })
  switch (id) {
    case 'VOL': return [line('VOL', rows.map(r => r.volume), true)]
    case 'EMA': return [line('EMA' + n, ema(prices, n))]
    case 'MACD': {
      const fast = ema(prices, n)
      const dif = ema(prices, m).map((v, i) => v == null ? null : fast[i]! - v)
      const dea = ema(dif, s)
      return [line('DIF', dif), line('DEA', dea), line('MACD', dea.map((v, i) => v == null ? null : 2 * (dif[i]! - v)), true)]
    }
    case 'RSI': {
      let gain = 0, loss = 0
      const rsi = prices.map((price, i) => {
        if (!i) return null
        const delta = price - prices[i - 1]
        gain = (i <= n ? gain : gain * (n - 1) / n) + Math.max(delta, 0)
        loss = (i <= n ? loss : loss * (n - 1) / n) + Math.max(-delta, 0)
        return i < n ? null : gain + loss ? 100 * gain / (gain + loss) : 50
      })
      return [line('RSI' + n, rsi)]
    }
    case 'KDJ': {
      let k = 50, d = 50
      const values = rows.map((r, i) => {
        if (i + 1 < n) return null
        let high = -Infinity, low = Infinity
        for (let j = i + 1 - n; j <= i; j++) {
          high = Math.max(high, rows[j].high_price)
          low = Math.min(low, rows[j].low_price)
        }
        const rsv = high === low ? 50 : 100 * (r.close_price - low) / (high - low)
        k += (rsv - k) / m
        d += (k - d) / s
        return [k, d, 3 * k - 2 * d]
      })
      return ['K', 'D', 'J'].map((name, i) => line(name, values.map(v => v?.[i] ?? null)))
    }
    default: {
      let sum = 0
      const mean = prices.map((x, i) => {
        sum += x
        if (i >= n) sum -= prices[i - n]
        return i + 1 < n ? null : sum / n
      })
      if (id !== 'BOLL') return [line('MA' + n, mean)]
      const spread = mean.map((avg, i) => {
        if (avg == null) return 0
        let sq = 0
        for (let j = i + 1 - n; j <= i; j++) sq += (prices[j] - avg) ** 2
        return m * Math.sqrt(sq / n)
      })
      return [line('BOLL', mean), line('上轨', mean.map((v, i) => v == null ? null : v + spread[i])),
      line('下轨', mean.map((v, i) => v == null ? null : v - spread[i]))]
    }
  }
}
