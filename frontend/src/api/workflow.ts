import type { Page } from '@/types/api'
import type { TaskDetail } from '@/types/backtest'
import type { Intent, Preflight, RunRequest, Strategy } from '@/types/workflow'
import { ApiError } from '@/utils/errors'
import { http } from './client'

export async function readPages<T>(path: string, signal: AbortSignal) {
  const rows: T[] = []
  let total: number | undefined
  for (let page = 1; ; page++) {
    try {
      const { data } = await http.get<Page<T>>(path, { params: { page, page_size: 100 }, signal })
      total ??= data.total
      if (data.page !== page || data.total !== total || !Array.isArray(data.items)
        || (page < data.pages && data.items.length !== data.page_size)) throw new Error()
      rows.push(...data.items)
      if (page >= data.pages) {
        if (rows.length !== total) throw new Error()
        return rows
      }
      if (!data.items.length || rows.length >= total) throw new Error()
    } catch (cause) {
      throw new ApiError({
        code: 'INCOMPLETE_PAGE', message: '未能完整读取数据',
        requestId: cause instanceof ApiError ? cause.requestId : null,
        details: { page, loaded: rows.length, total }, cause,
      })
    }
  }
}

export function getStrategies(_key: string, signal: AbortSignal) {
  return readPages<Strategy>('/backtest-strategies', signal)
}

export async function validateRun(request: RunRequest, signal: AbortSignal) {
  const { data } = await http.post<Preflight>('/backtest-tasks/validate', request, { signal })
  if (!data?.normalized_request || !Number.isSafeInteger(data.required_lookback_bars)
    || !Array.isArray(data.runtime_checks_required)) throw new Error('预检响应无效')
  return data
}

export async function submitIntent(intent: Intent) {
  const { data, status } = await http.post<TaskDetail>('/backtest-tasks', intent.request, {
    headers: { 'Idempotency-Key': intent.key },
  })
  if (![200, 202].includes(status) || !data?.task_id) throw new Error('无法确认受理')
  return data
}

export async function checkCoverage(query: string, signal: AbortSignal) {
  const params = new URLSearchParams(query)
  params.set('page_size', '1')
  const { data } = await http.get<Page<{ datetime: string }>>('/market/bars', { params, signal })
  if (!Number.isSafeInteger(data?.total)) throw new Error('查询响应无效')
  return data
}
