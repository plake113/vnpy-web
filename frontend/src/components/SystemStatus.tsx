import type { useApiHealth } from '@/hooks/useApiHealth'
import { useWorkflow } from '@/stores/workflowStore'
import { statusLabels, timestamp } from '@/utils/backtests'

function Evidence({ name, value, at }: { name: string; value: string; at?: string }) {
  return <div><dt>{name}</dt><dd>{value}{at && <small>{timestamp(at)}</small>}</dd></div>
}

export function SystemStatus({ health, ready, label, monitor, market }: ReturnType<typeof useApiHealth>) {
  const admission = useWorkflow(s => s.lastAdmission)
  const { active, checked, unconfirmed, error } = monitor
  const busy = admission?.taskId && (!checked || admission.at > checked.at) ? admission.taskId : null
  const occupied = unconfirmed || busy || (!error && active?.task_id)
  const slot = unconfirmed ? '发布待核对' : occupied ? '占用中' : !checked || error ? '未确认'
    : checked.total > checked.items.length ? '最近一页无活动任务，名额未确认' : '未发现活动任务'
  const task = occupied ? occupied + (active?.task_id === occupied && !error ? ' · ' + statusLabels[active.status] : '')
    : error ? '任务查询失败' : checked && checked.total === checked.items.length ? '无' : '未确认'
  const taskAt = busy ? admission?.at : monitor.checkedAt ?? checked?.at
  return <>
    <p><strong className="system-label" data-state={label}>{label}</strong> · 检查时间为北京时间</p>
    <dl className="system-checks">
      <Evidence name="服务连接" value={health.data?.status === 'ok' ? '正常 · ' + health.data.version
        : health.error || health.data ? '无法确认服务存活' : '检查中'} at={health.checkedAt} />
      <Evidence name="数据库" value={ready.data ? (ready.data.status === 'ready' && ready.data.database === 'ok'
        ? '就绪' : '未就绪，依赖主数据的查询可能受限') : ready.error ? '未确认，检查失败' : '检查中'} at={ready.checkedAt} />
      <Evidence name="最近行情" value={market ? market.source + (market.ok ? '读取成功' : '读取失败') : '未确认'} at={market?.at} />
      <Evidence name="写入条件" value={admission?.message ?? '执行权限未确认'} at={admission?.at} />
      <Evidence name="执行名额" value={slot} at={taskAt} />
      <Evidence name="当前任务" value={task} at={taskAt} />
    </dl>
    <p>写入条件仅取自实际提交。名额占用不影响浏览历史。重新检查只查询服务、数据库和最近任务。</p>
    <button className="bt-button" onClick={() => { health.retry(); ready.retry(); monitor.retry() }}>重新检查</button>
  </>
}
