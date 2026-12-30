import type { ReportSummary, TaskSummary } from '@/types/backtest'
import { reportPath, statusLabels, taskReportPath } from './backtests'

export type Context = { kind: 'task' | 'report' | 'draft'; id: string; search?: string }
export type Recent = {
  id: string; at: string; instrument: string; strategy: string; version: string
  run?: string; task?: TaskSummary
}

export const taskPath = (id: string) => '/backtests?tab=tasks&task_id=' + encodeURIComponent(id)
export const filters = ['全部', '已完成', '需处理'] as const
export type Filter = typeof filters[number]

// 两个列表均为 UTC，保留同一毫秒内的微秒顺序。
export function instant(date: string) {
  const fraction = date.match(/\.(\d+)/)?.[1] ?? ''
  return Date.parse(date) * 1000 + Number(fraction.padEnd(6, '0').slice(3, 6))
}

export function recentRuns(reports: ReportSummary[], tasks: TaskSummary[], filter: Filter) {
  const entries = new Map<string, Recent>()
  for (const task of tasks) {
    const run = taskReportPath(task) ? task.run_id! : undefined
    const id = run ? 'run:' + run : 'task:' + task.task_id
    entries.set(id, { id, at: task.created_at, instrument: task.instrument_key, strategy: task.strategy_id,
      version: task.strategy_version, run, task })
  }
  for (const report of reports) {
    // 只有相同 run_id 可以归并，展示报告时采用发布运行的创建时刻。
    const id = 'run:' + report.run_id
    entries.set(id, { id, at: report.created_at, instrument: report.instrument_key, strategy: report.strategy.id,
      version: report.strategy.version, run: report.run_id, task: entries.get(id)?.task })
  }
  return [...entries.values()].filter(row => {
    if (filter === '已完成') return !!row.run
    if (filter === '需处理') return row.task?.status === 'failed' || row.task?.status === 'interrupted'
    return true
  }).sort((a, b) => instant(b.at) - instant(a.at) || a.id.localeCompare(b.id)).slice(0, 5)
}

type NoticeBase = { id: string; at: string; title: string; read: boolean }
export type TaskNotice = NoticeBase & { category: 'completed' | 'task'; taskId: string; runId?: string }
export type Notice = TaskNotice | (NoticeBase & { category: 'market' | 'connection'; taskId?: never; runId?: never })
export function taskEvents(tasks: TaskSummary[]) {
  return tasks.flatMap((task): TaskNotice[] => {
    if (!task.finished_at || !['succeeded', 'failed', 'interrupted', 'cancelled'].includes(task.status)) return []
    const runId = taskReportPath(task) ? task.run_id! : undefined
    return [{ category: runId ? 'completed' : 'task', id: task.task_id + ':' + task.status, at: task.finished_at, taskId: task.task_id, runId,
      title: task.instrument_key + ' · ' + task.strategy_id + ' · ' + statusLabels[task.status], read: false }]
  })
}

export function mergeEvents(current: Notice[], incoming: Notice[]) {
  const byId = new Map(current.map(item => [item.id, item]))
  for (const item of incoming) if (!byId.has(item.id)) byId.set(item.id, item)
  return [...byId.values()].sort((a,b) => instant(b.at) - instant(a.at) || a.id.localeCompare(b.id)).slice(0, 100)
}

export function destination(event: Notice) {
  if (!event.taskId) return event.category === 'market' ? '/data' : null
  return event.runId ? reportPath(event.runId) : taskPath(event.taskId)
}
