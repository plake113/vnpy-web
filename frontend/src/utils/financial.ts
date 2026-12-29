/** 账本与配置共享原值比较。舍入只用于最终显示，不回写输入。 */
export const decimal = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d{1,3})?$/

export function parts(value: string) {
  const [main, exp] = value.toLowerCase().split('e')
  return { digits: BigInt(main.replace('.', '')), scale: (main.split('.')[1]?.length ?? 0) - Number(exp ?? 0) }
}

export function compareDecimal(a: string, b: string) {
  const x = parts(a)
  const y = parts(b)
  const scale = Math.max(x.scale, y.scale)
  return x.digits * 10n ** BigInt(scale - x.scale) - y.digits * 10n ** BigInt(scale - y.scale)
}

type Value = string | number
export function compareValues(a: Value, b: Value) {
  if (!decimal.test(String(a)) || !decimal.test(String(b))) return String(a).localeCompare(String(b))
  const diff = compareDecimal(String(a), String(b))
  return diff === 0n ? 0 : diff > 0n ? 1 : -1
}

export type Format = 'amount' | 'ratio' | 'percent' | 'points' | 'price' | 'count' | 'volume' | 'normalized'
const precision = { amount: 2, ratio: 2, percent: 2, points: 2, price: 4, count: 0, volume: 2, normalized: 5 }

export function metricFormat(metric: string): Format {
  if (['nav_total_return', 'max_asset_drawdown_pct', 'win_rate'].includes(metric)) return 'percent'
  return metric === 'trade_count' ? 'count' : 'ratio'
}

export function trend(value: Value | null | undefined) {
  if (value == null || !decimal.test(String(value))) return undefined
  const { digits } = parts(String(value))
  return digits > 0n ? 'up' : digits < 0n ? 'down' : 'flat'
}

export function formatValue(value: Value, format: Format, signed = false) {
  if (!decimal.test(String(value))) return '—'
  const { digits, scale } = parts(String(value))
  const places = precision[format]
  const shift = places + (format === 'percent' ? 2 : 0) - scale
  const magnitude = digits < 0n ? -digits : digits
  const factor = 10n ** BigInt(Math.abs(shift))
  const rounded = shift < 0 ? (magnitude + factor / 2n) / factor : magnitude * factor
  // 非零微量绝不和真实的零显示成同一个数。
  const tiny = rounded === 0n && magnitude !== 0n
  const boundary = tiny ? (digits < 0n ? '>' : '<') : ''
  const sign = digits < 0n ? '-' : signed && digits > 0n ? '+' : ''
  const raw = String(tiny ? 1n : rounded).padStart(places + 1, '0')
  const integer = (places ? raw.slice(0, -places) : raw).replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  const fraction = places ? '.' + raw.slice(-places) : ''
  const unit = format === 'percent' ? '%' : format === 'points' ? ' 个百分点' : ''
  return boundary + sign + integer + fraction + unit
}
