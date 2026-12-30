import { create } from 'zustand'
import { useEffect, useRef } from 'react'
import { allReports, allTasks, getTask, getTasks } from '@/api/backtests'
import { useWorkflow } from '@/stores/workflowStore'
import { useWorkbench } from '@/stores/workbenchStore'
import type { TaskSummary } from '@/types/backtest'
import { taskEvents } from '@/utils/workbench'
import { useBacktestQuery } from './useBacktestQuery'

type Checked = { items: TaskSummary[]; at: string; total: number }
export const useLatestTasks = create<{ checked?: Checked }>(() => ({}))

export function useHistorySources() {
  const reports = useBacktestQuery(allReports, '')
  const tasks = useBacktestQuery(allTasks, '')
  useEffect(() => {
    if (tasks.data) useWorkbench.getState().notify(taskEvents(tasks.data))
  }, [tasks.data])
  // 顶栏只轮询最近一页。任务集合或终态改变时才重新核对完整的两侧历史。
  const revision = useLatestTasks(s => s.checked?.items.map(t => t.task_id + ':' + t.status).join(','))
  const previous = useRef(revision)
  const refreshTasks = tasks.retry, refreshReports = reports.retry
  useEffect(() => {
    const changed = previous.current != null && previous.current !== revision
    previous.current = revision
    if (!changed) return
    refreshTasks()
    refreshReports()
  }, [revision, refreshTasks, refreshReports])
  return { reports, tasks }
}

// 仅在跟踪非终态时轮询。跨页常驻，进入终态或查询失败即停止，恢复时只重查。
export function useTaskMonitor() {
  const lastTask = useWorkflow(s => s.lastTask)
  const unconfirmed = useWorkflow(s => s.unconfirmedTask)
  const { data, error, retry, checkedAt } = useBacktestQuery(getTasks, '')
  const checked = useLatestTasks(s => s.checked)
  useEffect(() => {
    if (lastTask) retry()
  }, [lastTask, retry])
  useEffect(() => {
    window.addEventListener('online', retry)
    window.addEventListener('focus', retry)
    return () => {
      window.removeEventListener('online', retry)
      window.removeEventListener('focus', retry)
    }
  }, [retry])
  useEffect(() => {
    if (!data) return
    useLatestTasks.setState({ checked: { items: data.items, total: data.total, at: new Date().toISOString() } })
    useWorkbench.getState().notify(taskEvents(data.items))
    if (!unconfirmed && !data.items.some(t => !t.finished_at)) return
    const timer = window.setTimeout(retry, 2200)
    return () => window.clearTimeout(timer)
  }, [data, retry, unconfirmed])
  const active = checked?.items.find(t => !t.finished_at)
  // 列表没有恢复标记。即使任务从最近一页消失，也只凭同一标识的详情解除阻塞。
  const publishing = unconfirmed || (active?.status === 'publishing' ? active.task_id : null)
  useEffect(() => {
    if (!publishing) return
    const controller = new AbortController()
    getTask(publishing, controller.signal).then(({ task }) => {
      if (!controller.signal.aborted) useWorkflow.getState().observePublication(task)
    }).catch(() => { /* 查询异常时保留最后一次已确认的阻塞状态。 */ })
    return () => controller.abort()
  }, [publishing, checked])
  return { checked, active, unconfirmed, error, retry, checkedAt }
}
