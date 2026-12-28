import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useWorkbench } from '@/stores/workbenchStore'
import { destination } from '@/utils/workbench'
import { timestamp } from '@/utils/backtests'
import type { Toast } from '@/stores/appStore'

export default function Notifications({ close, history }: { close: () => void; history: Toast[] }) {
  const { events, markRead } = useWorkbench()
  const [unread, filter] = useState(false)
  const items = events.filter(e => !unread || !e.read)
  return <>
    <div className="bt-actions">
      <button className="bt-button" aria-pressed={!unread} onClick={() => filter(false)}>全部</button>
      <button className="bt-button" aria-pressed={unread} onClick={() => filter(true)}>未读</button>
      <button className="bt-link" disabled={!events.some(e => !e.read)} onClick={() => markRead()}>全部已读</button>
    </div>
    <p>来自最近查询到的任务，最多保留 100 条。关闭页面后不推送。</p>
    {!items.length && <p>{unread ? '没有未读事件' : '暂无任务事件'}</p>}
    {items.map(item => <Link key={item.id} className="tool-row" to={destination(item)}
      onClick={() => { markRead(item.id); close() }}>
      <strong>{!item.read && '● 未读　'}{item.title}</strong>
      <small>{timestamp(item.at)} · {item.runId ? '查看报告' : '查看任务'}</small>
      <code>{item.runId ?? item.taskId}</code>
    </Link>)}
    {!!history.length && <details><summary>本次会话提示</summary>
      {history.map(t => <p key={t.id}>{t.message}</p>)}</details>}
  </>
}
