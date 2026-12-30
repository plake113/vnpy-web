import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useWorkbench } from '@/stores/workbenchStore'
import { destination } from '@/utils/workbench'
import { timestamp } from '@/utils/backtests'
import type { Toast } from '@/stores/appStore'

export default function Notifications({ close, history, status }: { close: () => void; status: () => void; history: Toast[] }) {
  const { events, markRead, temporary } = useWorkbench()
  const [unread, filter] = useState(false)
  const items = events.filter(e => !unread || !e.read)
  return <>
    <div className="bt-actions">
      <button className="bt-button" aria-pressed={!unread} onClick={() => filter(false)}>全部</button>
      <button className="bt-button" aria-pressed={unread} onClick={() => filter(true)}>未读</button>
      <button className="bt-link" disabled={!events.some(e => !e.read)} onClick={() => markRead()}>全部已读</button>
    </div>
    <p>按任务、行情和连接查询记录，最多保留 100 条。关闭页面后不推送。</p>
    {temporary && <p role="alert">本机存储不可用，通知与已读状态仅本次会话有效。</p>}
    {!items.length && <p>{unread ? '没有未读事件' : '暂无通知'}</p>}
    {items.map(item => {
      const path = destination(item)
      const action = !path ? '查看系统状态' : item.category === 'market' ? '查看数据' : item.runId ? '查看报告' : '查看任务'
      const content = <>
        <strong>{!item.read && '● 未读　'}{item.title}</strong>
        <small>{timestamp(item.at)} · {action}</small>
        {item.taskId && <code>{item.runId ?? item.taskId}</code>}
      </>
      return <article className="notice-item" key={item.id}>
        {path ? <Link className="tool-row" to={path} onClick={() => { markRead(item.id); close() }}>{content}</Link>
          : <button className="tool-row" onClick={() => { markRead(item.id); status() }}>{content}</button>}
        {!item.read && <button className="bt-link" onClick={() => markRead(item.id)}>标为已读</button>}
      </article>
    })}
    {!!history.length && <details><summary>本次会话提示</summary>
      {history.map(t => <p key={t.id}>{t.message}</p>)}</details>}
  </>
}
