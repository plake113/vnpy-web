import { create } from 'zustand'

import { submitIntent } from '@/api/workflow'
import type { TaskDetail } from '@/types/backtest'
import type { Draft, Editor, Intent, RunRequest } from '@/types/workflow'
import { toApiError, type ApiError } from '@/utils/errors'
import {
  clearRecovery, forgetIntent, lastTaskKey, localId, persistIntent, readIntent,
  readRecovery, saveDraft, saveRecovery,
} from '@/utils/researchStorage'
import { useWorkbench } from './workbenchStore'
import { useAppStore } from './appStore'

interface Workflow {
  editor: Editor | null
  recovery: Editor | null
  dirty: boolean
  draftVersion: number
  storageError: string
  pending: Intent | null
  sending: boolean
  submissionError?: ApiError
  lastTask: string | null
  unconfirmedTask: string | null
  observePublication: (task: TaskDetail) => void
  sync: () => void
  begin: (editor: Editor, restored?: boolean) => void
  change: (update: Partial<Pick<Editor, 'name' | 'config'>>) => void
  save: () => boolean
  finish: () => void
  submit: (request?: RunRequest) => Promise<string | undefined>
}

const storageWarning = '本机存储不可用或记录损坏，无法保证刷新后恢复。请检查浏览器存储。'
const toast = (message: string, error = false) => useAppStore.getState().pushToast(message, error ? 'error' : 'success')

export function draftEditor(draft: Draft): Editor {
  return { id: draft.id, savedAt: draft.updated_at, origin: draft.origin ?? '本机草稿',
    note: draft.note, name: draft.name, config: draft.config }
}

export const useWorkflow = create<Workflow>((set, get) => ({
  editor: null, recovery: null, dirty: false, draftVersion: 0, storageError: '',
  pending: null, sending: false, lastTask: null,
  unconfirmedTask: null,
  observePublication(task) {
    if (task.recovery_required) set({ unconfirmedTask: task.task_id })
    else if (task.recovery_required === false && get().unconfirmedTask === task.task_id &&
      ['succeeded', 'failed', 'cancelled', 'interrupted'].includes(task.status)) {
      set({ unconfirmedTask: null, ...(get().submissionError?.code === 'BACKTEST_TASK_RECOVERY_REQUIRED'
        ? { submissionError: undefined } : {}) })
    }
  },
  sync() {
    let storageError = ''
    try {
      if (!get().sending) set({ pending: readIntent() })
      set({ lastTask: localStorage.getItem(lastTaskKey) })
    } catch { storageError = storageWarning }
    try { set({ recovery: readRecovery() }) } catch { storageError = storageWarning }
    set({ storageError, draftVersion: get().draftVersion + 1 })
  },
  begin(editor, restored = false) {
    if (editor.savedAt) useWorkbench.getState().visit({ kind: 'draft', id: editor.id })
    set({ editor, dirty: restored, submissionError: undefined })
  },
  change(update) {
    const current = get().editor
    if (!current || get().sending || get().pending) return
    const editor = { ...current, ...update }
    set({ editor, dirty: true, submissionError: undefined })
    try {
      saveRecovery(editor)
      set({ recovery: editor, storageError: '' })
    } catch { set({ storageError: storageWarning }) }
  },
  save() {
    const editor = get().editor
    if (!editor || get().pending) return false
    try {
      const draft = saveDraft(editor)
      useWorkbench.getState().visit({ kind: 'draft', id: draft.id })
      set({ editor: draftEditor(draft), dirty: false, draftVersion: get().draftVersion + 1 })
      try {
        clearRecovery(editor.id)
        set({ recovery: null, storageError: '' })
      } catch { set({ storageError: storageWarning }) }
      toast('草稿已保存在本机')
      return true
    } catch {
      toast('保存失败，请检查存储权限、剩余空间或其他标签页的改动。', true)
      return false
    }
  },
  finish() {
    const editor = get().editor
    if (editor) {
      try {
        clearRecovery(editor.id)
        set({ recovery: readRecovery() })
      } catch { set({ storageError: storageWarning }) }
    }
    set({ editor: null, dirty: false, submissionError: undefined })
  },
  async submit(request) {
    const { editor, pending, sending } = get()
    if (sending || (request && (!editor || pending || get().unconfirmedTask))) return
    let intent: Intent
    try {
      if (request && editor) {
        intent = { request: structuredClone(request), editorId: editor.id, key: localId() }
        persistIntent(intent)
      } else {
        if (!pending || JSON.stringify(readIntent()) !== JSON.stringify(pending)) {
          get().sync()
          return
        }
        intent = pending
      }
    } catch {
      get().sync()
      set({ storageError: '无法持久保存或核对提交意图，本次没有发送请求。请先检查本机存储。' })
      return
    }
    set({ sending: true, pending: intent, submissionError: undefined })
    try {
      const task = await submitIntent(intent)
      try {
        localStorage.setItem(lastTaskKey, task.task_id)
        clearRecovery(intent.editorId)
      } catch { set({ storageError: storageWarning }) }
      try { forgetIntent(intent) } catch { set({ storageError: storageWarning }) }
      set({ lastTask: task.task_id, sending: false, pending: null, dirty: false, editor: null,
        recovery: get().recovery?.id === intent.editorId ? null : get().recovery })
      return task.task_id
    } catch (cause) {
      const error = toApiError(cause)
      if (error.code === 'BACKTEST_TASK_RECOVERY_REQUIRED' && error.details && typeof error.details === 'object'
        && 'active_task_id' in error.details && typeof error.details.active_task_id === 'string') {
        set({ unconfirmedTask: error.details.active_task_id })
      }
      // 重放时得到拒绝也不能推翻首次请求可能已受理的事实。
      const rejected = !!request && error.code !== 'BACKTEST_IDEMPOTENCY_CONFLICT'
        && (error.status === 422 || (error.code.startsWith('BACKTEST_') && [404, 409, 503].includes(error.status ?? 0)))
      if (rejected) {
        try { forgetIntent(intent) } catch { set({ storageError: storageWarning }) }
      }
      set({ sending: false, pending: rejected ? null : intent, submissionError: error })
    }
  },
}))
