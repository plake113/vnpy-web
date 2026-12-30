import { useCallback, useEffect, useState } from 'react'
import { toApiError, type ApiError } from '@/utils/errors'

type Result<T> = { data: T; error?: never } | { data?: never; error: ApiError }

/** 仅 retain 在刷新失败后仍保留同一查询的旧值和成功时间。false 用于每次都要重新核验的内容。 */
export function useBacktestQuery<T>(
  read: (key: string, signal: AbortSignal) => Promise<T>,
  key: string | null,
  keepOnRetry: boolean | 'retain' = true,
) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<{
    key: string; attempt: number; data?: T; error?: ApiError; checkedAt: string; updatedAt?: string
  }>()

  useEffect(() => {
    if (key === null) {
      setResult(undefined)
      return
    }
    const controller = new AbortController()
    const finish = (value: Result<T>) => {
      if (controller.signal.aborted) return
      const checkedAt = new Date().toISOString()
      setResult(prev => {
        const check = { key, attempt, checkedAt }
        if (!value.error) return { ...check, data: value.data, updatedAt: checkedAt }
        const saved = keepOnRetry === 'retain' && prev?.key === key ? prev : undefined
        return { ...check, error: value.error, data: saved?.data, updatedAt: saved?.updatedAt }
      })
    }
    read(key, controller.signal).then(
      data => finish({ data }),
      error => finish({ error: toApiError(error) }),
    )
    return () => controller.abort()
  }, [read, key, attempt, keepOnRetry])

  const current = result?.key === key ? result : undefined
  const pending = current?.attempt !== attempt
  const data = !pending || keepOnRetry ? current?.data : undefined
  const retry = useCallback(() => setAttempt(n => n + 1), [])
  return { data, error: pending ? undefined : current?.error, retry, refreshing: pending && data !== undefined,
    checkedAt: current?.checkedAt, updatedAt: current?.updatedAt }
}
