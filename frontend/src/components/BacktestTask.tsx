import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'

import { useWorkbench } from '@/stores/workbenchStore'
import { useWorkflow } from '@/stores/workflowStore'
import { getTask } from '@/api/backtests'
import { CopyDiagnostic, Facts, QueryState } from '@/components/BacktestShared'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { CopyButton, OpenConfig, PendingSubmission } from '@/components/ResearchActions'
import { DataCheck } from './DataCheck'
import { fromTask } from '@/utils/configuration'
import type { TaskDetail, TaskSummary } from '@/types/backtest'
import { requestNumber, stageText, statusLabels, taskReportPath, timestamp } from '@/utils/backtests'

function TaskStatus({ task }: { task: TaskSummary | TaskDetail }) {
  return <span className="bt-status" data-status={task.status}>{statusLabels[task.status]}</span>
}

function TaskReport({ task }: { task: TaskSummary | TaskDetail }) {
  const { pathname, search } = useLocation()
  const path = taskReportPath(task)
  return path && <><Link className="bt-link" to={path} state={{ listSearch: pathname === '/backtests' ? search : '?tab=tasks' }}>查看报告</Link> <Link className="bt-link" target="_blank" rel="noopener" to={path}>新标签打开</Link></>
}

export function TaskTable({ items }: { items: TaskSummary[] }) {
  const [params] = useSearchParams()
  return (
    <div className="bt-scroll">
      <table>
        <thead><tr>
          <th>任务标识</th><th>策略 / 版本</th><th>标的</th><th>状态</th>
          <th>阶段 / 进度</th><th aria-sort="descending">创建时间（北京）↓</th><th>操作</th>
        </tr></thead>
        <tbody>
          {items.map(task => {
            const target = new URLSearchParams(params)
            target.set('task_id', task.task_id)
            return (
              <tr key={task.task_id}>
                <td><CopyButton label={task.task_id} id={task.task_id} text={() => task.task_id} /></td>
                <td><strong>{task.strategy_id}</strong><small>版本 {task.strategy_version}</small></td>
                <td>{task.instrument_key}</td>
                <td><TaskStatus task={task} /></td>
                <td>{stageText(task)}</td>
                <td className="bt-time">{timestamp(task.created_at)}</td>
                <td><div className="bt-actions">
                  <Link className="bt-link" to={'?' + target} state={{ openedTask: true }}>详情</Link>
                  <TaskReport task={task} />
                </div></td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

export function TaskContent({ task, queryId }: { task: TaskDetail; queryId?: string }) {
  const request = task.request
  const [inspecting, inspect] = useState(false)
  return (
    <>
      <div className="bt-heading">
        <h2>{request.strategy_id} · {request.strategy_version}　{request.instrument_key}</h2>
        <TaskStatus task={task} />
      </div>
      <p>{stageText(task)}</p>
      {!task.recovery_required && <div className="bt-actions">
        {['failed', 'interrupted'].includes(task.status) && <>
          <button className="bt-button" onClick={() => inspect(true)}>核查原区间</button>
          {inspecting && <DataCheck request={request} back="返回原任务" close={() => inspect(false)} />}
        </>}
        {['succeeded', 'failed', 'cancelled', 'interrupted'].includes(task.status) &&
          <OpenConfig origin="任务复跑" values={fromTask(task)}>修改并复跑</OpenConfig>}
      </div>}
      {task.recovery_required && <p role="alert">发布待核对，请等待服务端确认结果。</p>}
      {task.error && (
        <div className="bt-notice">
          <strong>{task.error.code}</strong>
          <p>{task.error.message}</p>
          <CopyDiagnostic code={task.error.code} originalId={task.request_id} queryId={queryId} />
        </div>
      )}
      {taskReportPath(task) && (
        <div className="bt-notice">
          <TaskReport task={task} />
          <p>已发布运行 <code>{task.run_id}</code></p>
        </div>
      )}
      <Facts rows={[
        ['创建时间', timestamp(task.created_at)], ['开始时间', timestamp(task.started_at)],
        ['更新时间', timestamp(task.updated_at)], ['结束时间', timestamp(task.finished_at)],
        ['初次提交请求编号', requestNumber(task.request_id)], ['本次查询请求编号', requestNumber(queryId)],
      ]} />
      <h2>原始请求</h2>
      <p>以下为初次提交时保存的规范化配置。</p>
      <pre>{JSON.stringify(request, null, 2)}</pre>
    </>
  )
}

export function TaskDrawer({ id, close }: { id: string; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const { data, ...state } = useBacktestQuery(getTask, id)
  const viewed = data?.task.task_id
  useEffect(() => {
    if (data) useWorkflow.getState().observePublication(data.task)
  }, [data])
  useEffect(() => {
    if (viewed) useWorkbench.getState().visit({ kind: 'task', id: viewed })
  }, [viewed])
  const retry = state.retry
  useEffect(() => {
    if (!data || data.task.finished_at) return
    const timer = window.setTimeout(retry, 1500)
    return () => window.clearTimeout(timer)
  }, [data, retry])
  useLayoutEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])
  return (
    <dialog ref={dialog} className="bt-drawer" aria-labelledby="bt-task-title"
      onKeyDown={event => {
        if (event.key !== 'Escape' || event.nativeEvent.isComposing) return
        event.stopPropagation()
        event.preventDefault()
        if (!event.repeat) close()
      }}
      onCancel={event => { event.stopPropagation(); event.preventDefault(); close() }}>
      <div className="bt-heading">
        <h2 id="bt-task-title">任务详情</h2>
        <div className="bt-actions">
          {data && <button className="bt-link" onClick={state.retry}>刷新详情</button>}
          <button className="bt-button" onClick={close}>关闭</button>
        </div>
      </div>
      <p>任务标识 <code>{id}</code></p>
      <PendingSubmission />
      {data ? <TaskContent key={id} {...data} /> : <QueryState name="任务详情" {...state} />}
    </dialog>
  )
}
