import { useCallback, useEffect, useState } from 'react'
import { toApiError, type ApiError } from '@/utils/errors'

type Result<T> = { data: T; error?: never } | { data?: never; error: ApiError }

/** 不同标识、筛选或页码之间不借用上次响应。关闭抽屉也只取消查询。 */
export function useBacktestQuery<T>(
  read: (key: string, signal: AbortSignal) => Promise<T>,
  key: string | null,
  keepOnRetry = true,
) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<{ key: string; attempt: number; value: Result<T> }>()

  useEffect(() => {
    if (key === null) {
      setResult(undefined)
      return
    }
    const controller = new AbortController()
    const finish = (value: Result<T>) => {
      if (!controller.signal.aborted) setResult({ key, attempt, value })
    }
    read(key, controller.signal).then(
      data => finish({ data }),
      error => finish({ error: toApiError(error) }),
    )
    return () => controller.abort()
  }, [read, key, attempt])

  const current = result?.key === key && ((keepOnRetry && result.value.data) || result.attempt === attempt) ? result.value : undefined
  const retry = useCallback(() => setAttempt(n => n + 1), [])
  return { data: current?.data, error: current?.error, retry }
}
