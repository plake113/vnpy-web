import type { ActiveEditor, Configuration, Draft, Editor, Intent, Recovery } from '@/types/workflow'
import { emptyConfig } from './configuration'

const draftsKey = 'newone.backtest-drafts.v1'
const recoveryKey = 'newone.backtest-recovery.v1'
const recoveryPrefix = 'newone.backtest-recovery.v2.'
const previousEditKey = 'newone.previous-edit.v1'
const intentKey = 'newone.backtest-intent.v1'
export const lastTaskKey = 'newone.last-task.v1'

export const localId = () => crypto.getRandomValues(new Uint32Array(4)).join('-')

function requireValid(valid: unknown): asserts valid {
  if (!valid) throw new Error('本机记录已变化或损坏，未覆盖原内容。')
}

function validConfig(config: Configuration) {
  return config && Object.entries(emptyConfig).every(([key, value]) =>
    typeof config[key as keyof Configuration] === typeof value)
    && config.strategy_parameters && !Array.isArray(config.strategy_parameters)
    && Object.values(config.strategy_parameters).every(value => typeof value === 'string')
    && (config.source_task_id == null || typeof config.source_task_id === 'string')
    && (config.source_run_id == null || typeof config.source_run_id === 'string')
}

export function readDrafts(): Draft[] {
  const list = JSON.parse(localStorage.getItem(draftsKey) ?? '[]')
  requireValid(Array.isArray(list))
  const ids = new Set<string>()
  return list.map(item => {
    requireValid(item && typeof item.id === 'string' && !ids.has(item.id)
      && typeof item.name === 'string' && Number.isFinite(Date.parse(item.updated_at)))
    ids.add(item.id)
    // 兼容 WEB14 的仅对象草稿，不根据当前目录推断参数或执行条件。
    const { strategy_id, strategy_version, instrument_key } = item
    const config = 'config' in item ? item.config : { ...emptyConfig, strategy_id, strategy_version, instrument_key }
    requireValid(validConfig(config))
    requireValid((item.origin == null || typeof item.origin === 'string')
      && (item.note == null || typeof item.note === 'string'))
    return { id: item.id, updated_at: item.updated_at, name: item.name, origin: item.origin, note: item.note, config }
  })
}

export function saveDraft(editor: Editor) {
  const current = readDrafts()
  const existing = current.find(item => item.id === editor.id)
  // 删除过的草稿仍可从恢复副本另存，绝不覆盖其他标签页保存的新版本。
  requireValid(!existing || existing.updated_at === editor.savedAt)
  // updated_at 也是保存时的版本检查依据，同一毫秒内连续保存也必须变化。
  const updated = existing ? Math.max(Date.now(), Date.parse(existing.updated_at) + 1) : Date.now()
  const draft: Draft = {
    id: !existing && editor.savedAt ? localId() : editor.id, updated_at: new Date(updated).toISOString(),
    name: editor.name.trim() || editor.config.instrument_key || editor.config.strategy_id || '未命名草稿',
    config: editor.config, origin: editor.origin, note: editor.note,
  }
  localStorage.setItem(draftsKey, JSON.stringify([draft, ...current.filter(item => item.id !== draft.id)]))
  return draft
}

export function deleteDraft(draft: Draft) {
  const current = readDrafts()
  requireValid(current.some(d => d.id === draft.id && d.updated_at === draft.updated_at))
  localStorage.setItem(draftsKey, JSON.stringify(current.filter(d => d.id !== draft.id)))
}

function recoveryPath(editId: string) {
  return editId === 'legacy' ? recoveryKey : recoveryPrefix + editId
}

function readCopy(editId: string): Recovery | null {
  const raw = localStorage.getItem(recoveryPath(editId))
  if (raw === null) return null
  const editor = JSON.parse(raw)
  requireValid(editor && typeof editor.id === 'string' && typeof editor.name === 'string'
    && typeof editor.origin === 'string' && (editor.note == null || typeof editor.note === 'string')
    && validConfig(editor.config))
  if (editId === 'legacy') return { ...editor, editId, editedAt: '' }
  requireValid(editor.editId === editId && typeof editor.editedAt === 'string' && Number.isFinite(Date.parse(editor.editedAt)))
  return editor
}

// 新标签会复制打开者的会话存储。只在原页面退出时交接，避免把活跃编辑交给新标签。
export function rememberOnExit(editor: ActiveEditor) {
  try { sessionStorage.setItem(previousEditKey, editor.editId) } catch { /* 仍可从本机列表找回。 */ }
}

export function previousEdit() {
  try { return sessionStorage.getItem(previousEditKey) } catch { return null }
}

export function readRecoveries() {
  const ids = new Set(['legacy'])
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i)
    if (key?.startsWith(recoveryPrefix)) ids.add(key.slice(recoveryPrefix.length))
  }
  const current = previousEdit()
  const copies: Recovery[] = []
  let damaged = false
  for (const id of ids) {
    try {
      const copy = readCopy(id)
      if (copy) copies.push(copy)
    } catch { damaged = true }
  }
  copies.sort((a, b) => Number(b.editId === current) - Number(a.editId === current)
    || b.editedAt.localeCompare(a.editedAt))
  return { copies, damaged }
}

export function saveRecovery(editor: ActiveEditor): Recovery {
  const copy = { ...editor, editedAt: new Date().toISOString() }
  localStorage.setItem(recoveryPath(editor.editId), JSON.stringify(copy))
  return copy
}

export function clearRecovery(owner: { id: string; editId?: string; editedAt?: string }) {
  // 旧提交意图没有编辑身份，不能凭草稿标识认领任何副本。
  if (!owner.editId) return
  const copy = readCopy(owner.editId)
  if (!copy) return
  requireValid(copy.id === owner.id)
  // 弹窗打开后其他标签可能继续输入，不能清除用户尚未见过的版本。
  if (owner.editedAt !== undefined) requireValid(JSON.stringify(copy) === JSON.stringify(owner))
  localStorage.removeItem(recoveryPath(owner.editId))
}

export function readIntent(): Intent | null {
  const raw = localStorage.getItem(intentKey)
  if (raw === null) return null
  const intent = JSON.parse(raw)
  requireValid(intent && typeof intent.editorId === 'string' && typeof intent.key === 'string'
    && (intent.editId === undefined || (typeof intent.editId === 'string' && /^[\d-]{7,64}$/.test(intent.editId)))
    && /^[\d-]{7,64}$/.test(intent.key) && typeof intent.request?.strategy_id === 'string')
  return intent
}

export function persistIntent(intent: Intent) {
  requireValid(!readIntent())
  localStorage.setItem(intentKey, JSON.stringify(intent))
  requireValid(JSON.stringify(readIntent()) === JSON.stringify(intent))
}

export function forgetIntent(intent: Intent) {
  if (readIntent()?.key === intent.key) localStorage.removeItem(intentKey)
}
