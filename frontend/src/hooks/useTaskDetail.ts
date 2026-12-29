import { useCallback, useEffect, useRef, useState } from 'react'
import { cancelTask, canCancel, getTask } from '@/api/backtests'
import { toApiError, type ApiError } from '@/utils/errors'

type Detail = Awaited<ReturnType<typeof getTask>>

export function useTaskDetail(id: string) {
  const [data, setData] = useState<Detail>()
  const [error, setError] = useState<ApiError>()
  const [notice, setNotice] = useState('')
  const [cancelId, setCancelId] = useState<string>()
  const [sending, setSending] = useState(false)
  const [revision, setRevision] = useState(0)
  const retry = useCallback(() => setRevision(n => n + 1), [])
  const poll = useRef<AbortController | null>(null)
  const cancelling = useRef(false)

  useEffect(() => {
    if (cancelling.current) return
    const controller = new AbortController()
    poll.current = controller
    setError(undefined)
    getTask(id, controller.signal).then(detail => {
      if (controller.signal.aborted) return
      setData(detail)
      if (['cancelled', 'cancel_requested'].includes(detail.task.status)) setNotice('')
    }, cause => {
      if (controller.signal.aborted) return
      setData(undefined)
      setError(toApiError(cause))
    })
    return () => controller.abort()
  }, [id, revision])

  useEffect(() => {
    if (!data || data.task.finished_at || sending) return
    const timer = window.setTimeout(retry, 1500)
    return () => window.clearTimeout(timer)
  }, [data, retry, sending])

  async function cancel() {
    if (!data || data.task.task_id !== id || !canCancel(data.task) || cancelling.current) return
    cancelling.current = true
    // 取消前在途的 GET 可能仍返回 running，不能让旧状态覆盖取消回执。
    poll.current?.abort()
    setSending(true)
    setNotice('')
    try {
      const receipt = await cancelTask(data.task)
      setCancelId(receipt.cancelId)
      setData({ ...data, task: receipt.task })
    } catch (cause) {
      const failure = toApiError(cause)
      setCancelId(failure.requestId ?? undefined)
      setNotice(failure.status === 409 ? '取消过晚，已请求最新任务状态。'
        : failure.code === 'BACKTEST_TASKS_DISABLED' ? '服务处于只读模式，不能取消。'
        : '未能确认取消结果，已重新查询任务。请以服务端状态为准。')
      setData(undefined)
      retry()
    } finally {
      cancelling.current = false
      setSending(false)
    }
  }
  return { data, error, retry, notice, sending, cancel, cancelId }
}
