import { useWorkbench, type MarketSource } from '@/stores/workbenchStore'

// 以完整业务读取为单位。翻页未完、主动中止或其他接口成功，均不能宣告本次故障解除。
export function marketRead<T>(source: MarketSource, read: (key: string, signal: AbortSignal) => Promise<T>,
  available: (data: T) => boolean = () => true) {
  return async (key: string, signal: AbortSignal) => {
    try {
      const data = await read(key, signal)
      if (!signal.aborted) useWorkbench.getState().observe(source, available(data))
      return data
    } catch (error) {
      if (!signal.aborted) useWorkbench.getState().observe(source, false)
      throw error
    }
  }
}
