import { marketRead } from './marketRead'
import type { Page } from '@/types/api'
import type { Comparison, Daily, Execution, LedgerRow, Replay, Report, ReportSummary, TaskDetail, TaskSummary, Trade } from '@/types/backtest'
import { readPages } from './workflow'
import { ApiError } from '@/utils/errors'
import { http } from './client'

function checkIdentity(matches: boolean) {
  if (!matches) {
    throw new ApiError({ code: 'IDENTITY_MISMATCH', message: '返回的记录与请求标识不符' })
  }
}

function pathId(id: string) {
  // URL 解析器会折叠点路径，不能让详情查询落到集合或其他资源。
  checkIdentity(Boolean(id.trim()) && id !== '.' && id !== '..')
  return encodeURIComponent(id)
}

async function list<T>(path: string, filters: string, signal: AbortSignal) {
  const params = new URLSearchParams(filters)
  params.set('page_size', '10')
  const { data } = await http.get<Page<T>>(path, { params, signal })
  if (!Array.isArray(data?.items)) {
    throw new ApiError({ code: 'INVALID_RESPONSE', message: '列表响应无效' })
  }
  return data
}

export function getReports(filters: string, signal: AbortSignal) {
  return list<ReportSummary>('/backtests', filters, signal)
}

export function getTasks(filters: string, signal: AbortSignal) {
  return list<TaskSummary>('/backtest-tasks', filters, signal)
}

export async function getTask(taskId: string, signal: AbortSignal) {
  const { data, headers } = await http.get<TaskDetail>('/backtest-tasks/' + pathId(taskId), { signal })
  checkIdentity(data?.task_id === taskId)
  return { task: data, queryId: headers['x-request-id'] as string | undefined }
}

export function canCancel(task: TaskDetail) {
  return task.can_cancel === true && !task.recovery_required && (task.status === 'accepted' || task.status === 'running')
}

export async function cancelTask(task: TaskDetail) {
  if (!canCancel(task)) throw new Error('当前任务不能取消')
  const { data, headers, status } = await http.post<TaskDetail>('/backtest-tasks/' + pathId(task.task_id) + '/cancel')
  checkIdentity(data?.task_id === task.task_id)
  if (data.run_id != null || data.can_cancel !== false
    || !(status === 200 && data.status === 'cancelled' || status === 202 && data.status === 'cancel_requested')) {
    throw new Error('无法确认取消结果')
  }
  return { task: data, cancelId: headers['x-request-id'] as string | undefined }
}

export async function getReport(runId: string, signal: AbortSignal) {
  const { data } = await http.get<Report>('/backtests/' + pathId(runId), { signal })
  checkIdentity(data?.run_id === runId)
  return data
}

export const getReplay = marketRead('报告日线', async (runId, signal) => {
  const { data } = await http.get<Replay>('/backtests/' + pathId(runId) + '/replay', { signal })
  checkIdentity(data?.run_id === runId && Array.isArray(data.bars))
  return data
}, data => data.status !== 'unavailable')

export async function getComparison(query: string, signal: AbortSignal) {
  const params = new URLSearchParams(query)
  const { data } = await http.get<Comparison>('/backtests/compare', { params, signal })
  checkIdentity(data?.base?.run_id === params.get('base_run_id')
    && data?.candidate?.run_id === params.get('candidate_run_id'))
  return data
}

function ledger<T>(name: string) {
  return (runId: string, signal: AbortSignal) =>
    readPages<T>('/backtests/' + pathId(runId) + '/' + name, signal)
}

export const getDaily = ledger<Daily>('daily')
export const getPositions = ledger<LedgerRow>('positions')
export const getExecutions = ledger<Execution>('executions')
export const getTrades = ledger<Trade>('trades')

// 首页按不同来源的时刻混排，必须先完整读取各自分页，不能只拼两个首页。
export const allReports = (_: string, signal: AbortSignal) => readPages<ReportSummary>('/backtests', signal)
export const allTasks = (_: string, signal: AbortSignal) => readPages<TaskSummary>('/backtest-tasks', signal)
