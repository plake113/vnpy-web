import { create } from 'zustand'

import { submitIntent } from '@/api/workflow'
import { rememberSubmission } from '@/utils/submissionMemory'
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
  lastAdmission?: { at: string; message: string; taskId?: string | null }
  lastTask: string | null
  unconfirmedTask: string | null
  observePublication: (task: TaskDetail) => void
  sync: () => void
  begin: (editor: Editor, restored?: boolean) => void
  change: (update: Partial<Pick<Editor, 'name' | 'config' | 'origins'>>) => void
  save: () => boolean
  finish: () => void
  submit: (request?: RunRequest) => Promise<string | undefined>
}

const storageWarning = '本机存储不可用或记录损坏，无法保证刷新后恢复。请检查浏览器存储。'
const publicationKey = 'newone.unconfirmed-publication.v1'
const rejection: Record<string, string> = {
  BACKTEST_TASKS_DISABLED: '服务处于只读模式。仍可预检、保存草稿和查看已发布报告。',
  BACKTEST_TASK_STORAGE_UNAVAILABLE: '任务存储不可用，请保存草稿并检查服务状态。',
  BACKTEST_RESULT_ROOT_NOT_WRITABLE: '结果目录不可写，请保存草稿并检查目录权限。',
  BACKTEST_TASK_BUSY: '提交时执行名额被占用。未排队，名额释放后请自行确认提交。',
  BACKTEST_TASK_RECOVERY_REQUIRED: '发布待核对，请等待服务端确认。不会自动补交。',
  BACKTEST_SOURCE_NOT_TERMINAL: '来源任务尚未结束。',
  BACKTEST_IDEMPOTENCY_CONFLICT: '同一提交键已对应其他配置，请核查原任务，不能改键重试。',
}

export function submissionMessage(error: ApiError) {
  return rejection[error.code] ?? '未受理，请核对配置和服务状态。'
}

export function activeTaskId(error?: ApiError) {
  if (error?.code !== 'BACKTEST_TASK_BUSY' && error?.code !== 'BACKTEST_TASK_RECOVERY_REQUIRED') return null
  const details = error.details
  return details && typeof details === 'object' && 'active_task_id' in details
    && typeof details.active_task_id === 'string' && details.active_task_id.trim() ? details.active_task_id : null
}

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
    const last = get().submissionError
    if (last?.code === 'BACKTEST_TASK_BUSY' && activeTaskId(last) === task.task_id && task.finished_at) {
      set({ submissionError: undefined })
    }
    if (task.recovery_required && get().unconfirmedTask !== task.task_id) {
      set({ unconfirmedTask: task.task_id })
      try { localStorage.setItem(publicationKey, task.task_id) } catch { set({ storageError: storageWarning }) }
    } else if (task.recovery_required === false && get().unconfirmedTask === task.task_id &&
      ['succeeded', 'failed', 'cancelled', 'interrupted'].includes(task.status)) {
      try {
        if (localStorage.getItem(publicationKey) === task.task_id) localStorage.removeItem(publicationKey)
      } catch { set({ storageError: storageWarning }) }
      set({ unconfirmedTask: null, ...(get().submissionError?.code === 'BACKTEST_TASK_RECOVERY_REQUIRED'
        ? { submissionError: undefined } : {}) })
    }
  },
  sync() {
    let storageError = ''
    try {
      if (!get().sending) set({ pending: readIntent() })
      set({ lastTask: localStorage.getItem(lastTaskKey) })
      if (!get().unconfirmedTask) set({ unconfirmedTask: localStorage.getItem(publicationKey) || null })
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
      const { task, replayed } = await submitIntent(intent)
      try { rememberSubmission(intent.request) } catch {
        set({ storageError: '任务已受理，上次提交条件的本机记忆未更新。' })
      }
      try {
        localStorage.setItem(lastTaskKey, task.task_id)
        clearRecovery(intent.editorId)
      } catch { set({ storageError: storageWarning }) }
      try { forgetIntent(intent) } catch { set({ storageError: storageWarning }) }
      set({ lastTask: task.task_id, sending: false, pending: null, dirty: false, editor: null,
        lastAdmission: { at: new Date().toISOString(),
          message: replayed ? '同键重放，新增写入条件未确认' : '上次提交已受理' },
        recovery: get().recovery?.id === intent.editorId ? null : get().recovery })
      return task.task_id
    } catch (cause) {
      const error = toApiError(cause)
      const active = activeTaskId(error)
      if (error.code === 'BACKTEST_TASK_RECOVERY_REQUIRED' && active) {
        set({ unconfirmedTask: active })
        try { localStorage.setItem(publicationKey, active) } catch { set({ storageError: storageWarning }) }
      }
      if (['BACKTEST_TASKS_DISABLED', 'BACKTEST_TASK_STORAGE_UNAVAILABLE', 'BACKTEST_RESULT_ROOT_NOT_WRITABLE',
        'BACKTEST_TASK_BUSY', 'BACKTEST_TASK_RECOVERY_REQUIRED'].includes(error.code)) {
        set({ lastAdmission: { at: new Date().toISOString(), message: submissionMessage(error), taskId: active } })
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
