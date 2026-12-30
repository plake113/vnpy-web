import { generatePath } from 'react-router-dom'
import { backtestRoutes } from '@/routes/navigation'
import type { TaskStatus, TaskSummary } from '@/types/backtest'

export const statusLabels: Record<TaskStatus, string> = {
  accepted: '已受理', running: '运行中', cancel_requested: '取消中', publishing: '发布中',
  succeeded: '已成功', failed: '失败', cancelled: '已取消', interrupted: '已中断',
}

const stages = {
  preparing: '准备', loading: '加载行情', simulating: '模拟执行',
  packaging: '打包', publishing: '发布',
}

export function stageText({ stage, progress }: Pick<TaskSummary, 'stage' | 'progress'>) {
  const name = stage ? stages[stage] : '—'
  return progress.total_sessions == null ? name
    : name + ' · ' + progress.completed_sessions + ' / ' + progress.total_sessions + ' 会话'
}

export function reportPath(runId: string) {
  return generatePath(backtestRoutes.report, { runId })
}

export function taskReportPath({ status, run_id }: Pick<TaskSummary, 'status' | 'run_id'>) {
  return status === 'succeeded' && run_id?.trim() ? reportPath(run_id) : null
}

const beijing = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'medium',
})

export function timestamp(time: string | null) {
  return time ? beijing.format(new Date(time)) : '—'
}

export function sessionDate(time: string) {
  return timestamp(time).slice(0, 10)
}

// 页面以北京时间选择含首尾的自然日，接口接收带时区的左闭右开区间。
function boundary(date: string, nextDay: boolean) {
  const start = Date.parse(date + 'T00:00:00+08:00')
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(start)
    || new Date(start + 8 * 3600_000).toISOString().slice(0, 10) !== date) return null
  return new Date(start + (nextDay ? 86400_000 : 0)).toISOString()
}

export function listFilters(search: URLSearchParams, tasks: boolean) {
  const filters = new URLSearchParams()
  const fields = ['strategy_id', 'instrument_key', tasks ? 'status' : 'strategy_version']
  for (const field of fields) {
    const value = search.get(field)?.trim()
    if (value) filters.set(field, value)
  }
  if (!tasks) {
    const from = search.get('created_from')
    const to = search.get('created_to')
    if (from && to && from > to) return null
    for (const name of ['created_from', 'created_to']) {
      const date = search.get(name)
      if (!date) continue
      const instant = boundary(date, name === 'created_to')
      if (!instant) return null
      filters.set(name, instant)
    }
  }
  const filtered = filters.size > 0
  filters.set('page', search.get('page') || '1')
  return { key: filters.toString(), filtered }
}

// 诊断只复制白名单字段，不序列化请求、异常详情或消息正文。
export function requestNumber(value?: string | null) {
  return value && /^[\w.-]{1,128}$/.test(value) ? value : '—'
}

export function diagnosticCode(code: string) {
  return /^[A-Z][A-Z0-9_]{0,127}$/.test(code) ? code : '—'
}

export function diagnostic(code: string, queryId?: string | null, originalId?: string) {
  return [
    '错误码 ' + diagnosticCode(code),
    '时间 ' + new Date().toISOString(),
    ...(originalId ? ['初次提交请求编号 ' + requestNumber(originalId)] : []),
    '本次查询请求编号 ' + requestNumber(queryId),
  ].join('\n')
}
