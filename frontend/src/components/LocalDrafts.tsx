import { useState, type FormEvent } from 'react'
import { useAppStore } from '@/stores/appStore'
import { timestamp } from '@/utils/backtests'

// 本机草稿独立于服务端任务与已发布运行，仅保留回测对象。
const key = 'newone.backtest-drafts.v1'
const fields = { name: '草稿名称', strategy_id: '策略标识', strategy_version: '策略版本', instrument_key: '标的代码' }
type Draft = Record<keyof typeof fields, string> & { id: string; updated_at: string }

function readDrafts(): Draft[] | null {
  try {
    const values: unknown = JSON.parse(localStorage.getItem(key) ?? '[]')
    if (!Array.isArray(values) || !values.every(item => item && typeof item.id === 'string'
      && typeof item.updated_at === 'string' && Number.isFinite(Date.parse(item.updated_at))
      && Object.keys(fields).every(name => typeof item[name] === 'string'))) return null
    return values
  } catch {
    return null
  }
}

export default function LocalDrafts() {
  const [drafts, setDrafts] = useState(readDrafts)
  const [editing, setEditing] = useState<Draft | 'new'>()
  const push = useAppStore(state => state.pushToast)

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!editing) return
    const form = new FormData(event.currentTarget)
    const name = String(form.get('name')).trim()
    if (!name) return push('请填写草稿名称', 'error')
    try {
      const current = readDrafts()
      if (!current || (editing !== 'new' && !current.some(item =>
        item.id === editing.id && item.updated_at === editing.updated_at))) {
        return push('草稿已变化或无法读取，请重新打开。', 'error')
      }
      const draft = {
        id: editing === 'new' ? crypto.getRandomValues(new Uint32Array(4)).join('-') : editing.id,
        updated_at: new Date().toISOString(),
        name, strategy_id: String(form.get('strategy_id')),
        strategy_version: String(form.get('strategy_version')),
        instrument_key: String(form.get('instrument_key')),
      }
      const next = [draft, ...current.filter(item => item.id !== draft.id)]
      localStorage.setItem(key, JSON.stringify(next))
      setDrafts(next)
      setEditing(undefined)
      push('草稿已保存在本机', 'success')
    } catch {
      push('保存失败，请检查浏览器本机存储权限和空间。', 'error')
    }
  }

  if (!drafts) return <p role="alert">本机草稿读取失败，请检查浏览器存储后刷新。原有内容未改写。</p>
  return (
    <>
      <div className="bt-heading bt-compare">
        <span>仅在当前浏览器保存策略、版本和标的。草稿不会提交任务或生成报告。</span>
        {!editing && <button className="bt-button" onClick={() => setEditing('new')}>新建草稿</button>}
      </div>
      {editing && (
        <form className="bt-filters" onSubmit={save}>
          {Object.entries(fields).map(([field, label]) =>
            <label key={field}>{label}
              <input name={field} required={field === 'name'} maxLength={128}
                defaultValue={editing === 'new' ? '' : editing[field as keyof Draft]} />
            </label>)}
          <button className="bt-button primary">保存草稿</button>
          <button type="button" className="bt-link" onClick={() => setEditing(undefined)}>取消</button>
        </form>
      )}
      {!drafts.length && !editing && <p className="bt-empty">暂无本机草稿</p>}
      {drafts.length > 0 && (
        <div className="bt-scroll">
          <table>
            <thead><tr><th>草稿名称</th><th>策略</th><th>版本</th><th>标的</th><th>保存时间</th><th>操作</th></tr></thead>
            <tbody>{drafts.map(draft => (
              <tr key={draft.id}>
                <td>{draft.name}</td><td>{draft.strategy_id || '—'}</td><td>{draft.strategy_version || '—'}</td>
                <td>{draft.instrument_key || '—'}</td><td>{timestamp(draft.updated_at)}</td>
                <td><button className="bt-link" disabled={!!editing} onClick={() => setEditing(draft)}>编辑</button></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
    </>
  )
}
