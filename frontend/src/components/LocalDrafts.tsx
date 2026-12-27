import { useState } from 'react'
import { useAppStore } from '@/stores/appStore'
import { useWorkflow } from '@/stores/workflowStore'
import type { Draft } from '@/types/workflow'
import { timestamp } from '@/utils/backtests'
import { deleteDraft, readDrafts } from '@/utils/researchStorage'
import { Modal, OpenConfig } from './ResearchActions'

export default function LocalDrafts() {
  useWorkflow(state => state.draftVersion)
  const [deleting, setDeleting] = useState<Draft>()
  const push = useAppStore(state => state.pushToast)
  let drafts: Draft[]
  try { drafts = readDrafts() } catch {
    return <p role="alert">本机草稿读取失败，请检查浏览器存储后刷新。原有内容未改写。</p>
  }
  function remove(draft: Draft) {
    try {
      deleteDraft(draft)
      useWorkflow.getState().sync()
      setDeleting(undefined)
      push('已删除该草稿', 'success')
    } catch { push('删除失败，请确认草稿和存储状态。', 'error') }
  }
  return (
    <>
      <div className="bt-heading bt-compare">
        <span>保存在当前浏览器。保存草稿不会提交任务或生成报告。</span>
        <OpenConfig origin="本机草稿">新建草稿</OpenConfig>
      </div>
      {!drafts.length ? <p className="bt-empty">暂无本机草稿</p> : (
        <div className="bt-scroll">
          <table>
            <thead><tr><th>草稿名称</th><th>策略</th><th>版本</th><th>标的</th><th>保存时间</th><th>操作</th></tr></thead>
            <tbody>{drafts.map(draft => (
              <tr key={draft.id}>
                <td>{draft.name}</td><td>{draft.config.strategy_id || '—'}</td><td>{draft.config.strategy_version || '—'}</td>
                <td>{draft.config.instrument_key || '—'}</td><td>{timestamp(draft.updated_at)}</td>
                <td><div className="bt-actions">
                  <OpenConfig className="bt-link" origin="本机草稿" draft={draft}>编辑</OpenConfig>
                  <button className="bt-link" onClick={() => setDeleting(draft)}>删除</button>
                </div></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      {deleting && <Modal title="删除草稿" close={() => setDeleting(undefined)}>
        <h2>删除“{deleting.name}”？</h2>
        <p>只删除这份本机草稿，任务、报告与恢复副本将保留。</p>
        <div className="bt-actions">
          <button className="bt-button" onClick={() => setDeleting(undefined)}>取消</button>
          <button className="bt-button primary" onClick={() => remove(deleting)}>确认删除</button>
        </div>
      </Modal>}
    </>
  )
}
