import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'

import { useWorkbench } from '@/stores/workbenchStore'
import { useWorkflow } from '@/stores/workflowStore'
import { canCancel } from '@/api/backtests'
import { CopyDiagnostic, Facts, QueryState } from '@/components/BacktestShared'
import { useTaskDetail } from '@/hooks/useTaskDetail'
import { CopyButton, Modal, OpenConfig, PendingSubmission } from '@/components/ResearchActions'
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

export function TaskContent({ task, queryId, cancelId, onCancel, sending, embedded }: {
  task: TaskDetail; queryId?: string; cancelId?: string; onCancel?: () => void; sending?: boolean; embedded?: boolean
}) {
  const request = task.request
  const [inspecting, inspect] = useState(false)
  const [confirming, confirm] = useState(false)
  return (
    <>
      <div className="bt-heading">
        <h2>{request.strategy_id} · {request.strategy_version}　{request.instrument_key}</h2>
        <TaskStatus task={task} />
      </div>
      <p>{stageText(task)}</p>
      {task.status === 'cancel_requested' && <p role="status" className="bt-notice">
        取消申请已受理，正在清理。清理完成前仍占用执行名额。
      </p>}
      {task.status === 'publishing' && <p>任务已进入发布阶段，不能取消。请等待服务端核对结果。</p>}
      {task.status === 'cancelled' && <p>任务已取消，未生成报告。</p>}
      {onCancel && canCancel(task) && <>
        <button className="bt-button" disabled={sending} onClick={() => confirm(true)}>
          {sending ? '正在申请取消…' : '取消任务'}
        </button>
        {confirming && <Modal title="确认取消任务" close={() => confirm(false)}>
          <h2>确认取消任务？</h2>
          <p>{request.strategy_id} · {request.instrument_key}</p>
          <code>{task.task_id}</code>
          <p>计算中的任务需等待清理。已进入发布阶段的任务无法取消。关闭详情不影响任务。</p>
          <div className="bt-actions">
            <button className="bt-button" data-initial-focus onClick={() => confirm(false)}>继续执行</button>
            <button className="bt-button primary" onClick={() => { confirm(false); onCancel() }}>确认取消</button>
          </div>
        </Modal>}
      </>}
      {!task.recovery_required && !embedded && <div className="bt-actions">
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
          {!embedded && <TaskReport task={task} />}
          <p>已发布运行 <code>{task.run_id}</code></p>
        </div>
      )}
      <Facts rows={[
        ['创建时间', timestamp(task.created_at)], ['开始时间', timestamp(task.started_at)],
        ['更新时间', timestamp(task.updated_at)], ['结束时间', timestamp(task.finished_at)],
        ['初次提交请求编号', requestNumber(task.request_id)], ['本次查询请求编号', requestNumber(queryId)],
        ...(cancelId ? [['取消请求编号', requestNumber(cancelId)] as [string, string]] : []),
      ]} />
      <h2>原始请求</h2>
      <p>以下为初次提交时保存的规范化配置。</p>
      <pre>{JSON.stringify(request, null, 2)}</pre>
    </>
  )
}

export function TaskDrawer({ id, close, embedded = false }: { id: string; close: () => void; embedded?: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const { data, error, retry, sending, cancel, cancelId, notice } = useTaskDetail(id)
  const viewed = data?.task.task_id
  useEffect(() => {
    if (data) useWorkflow.getState().observePublication(data.task)
  }, [data])
  useEffect(() => {
    if (viewed) useWorkbench.getState().visit({ kind: 'task', id: viewed })
  }, [viewed])
  useLayoutEffect(() => {
    const element = dialog.current!
    element.showModal()
    return () => element.close()
  }, [])
  return (
    <dialog ref={dialog} className="bt-drawer" aria-label="任务详情"
      onKeyDown={event => {
        if (event.key !== 'Escape' || event.nativeEvent.isComposing) return
        event.stopPropagation()
        event.preventDefault()
        if (!event.repeat) close()
      }}
      onCancel={event => { event.stopPropagation(); event.preventDefault(); close() }}>
      <div className="bt-heading">
        <h2>任务详情</h2>
        <div className="bt-actions">
          {data && <button className="bt-link" disabled={sending} onClick={retry}>刷新详情</button>}
          <button className="bt-button" onClick={close}>{embedded ? '返回配置' : '关闭'}</button>
        </div>
      </div>
      <p>任务标识 <code>{id}</code></p>
      {!embedded && <PendingSubmission />}
      {notice && <p role="alert" className="bt-notice">{notice}</p>}
      {data ? <TaskContent key={id} {...data} onCancel={cancel} cancelId={cancelId} sending={sending} embedded={embedded} />
        : <QueryState name="任务详情" error={error} retry={retry} />}
    </dialog>
  )
}
