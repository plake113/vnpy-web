import { useCallback, useState } from 'react'
import { readPreference, remember } from './useLayout'

// 图表按请求重新挂载。浏览器拒绝持久化时，切换标的也保留当前标签页的修改。
const session = new Map<string, string>()

export function useMarketPreference<T>(key: string, defaults: () => T, parse: (value: unknown) => T) {
  const [initial] = useState(() => {
    try {
      const text = session.get(key) ?? readPreference(key)
      return { value: text == null ? defaults() : parse(JSON.parse(text)), temporary: session.has(key) }
    } catch { return { value: defaults(), temporary: true } }
  })
  const [value, set] = useState(initial.value)
  const [temporary, warn] = useState(initial.temporary)
  const update = useCallback((next: T) => {
    const text = JSON.stringify(next)
    if (initial.temporary || !remember(key, text)) {
      session.set(key, text)
      warn(true)
    } else session.delete(key)
    set(next)
  }, [key, initial])
  return [value, update, temporary] as const
}
