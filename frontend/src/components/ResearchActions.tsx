import { useEffect, useLayoutEffect, useRef, type ReactNode } from 'react'
import { Link } from 'react-router-dom'

import { getTask } from '@/api/backtests'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { useOpenEditor, useSubmit } from '@/hooks/useWorkflow'
import { useAppStore } from '@/stores/appStore'
import { draftEditor, useWorkflow } from '@/stores/workflowStore'
import type { Configuration, Draft, Editor, Intent } from '@/types/workflow'
import type { ApiError } from '@/utils/errors'
import { stageText, statusLabels } from '@/utils/backtests'
import { clearRecovery, localId, saveDraft } from '@/utils/researchStorage'

export function Modal({ title, close, children, wide = false, drawer = false }: {
  title: string; close: () => void; children: ReactNode; wide?: boolean; drawer?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    dialog.querySelector<HTMLInputElement>('[data-initial-focus]')?.focus()
    return () => {
      // 放弃编辑会同时卸载确认框和编辑器。先还原内层焦点，再交还外层触发按钮。
      for (const child of Array.from(dialog.querySelectorAll<HTMLDialogElement>('dialog[open]')).reverse()) {
        child.close()
      }
      dialog.close()
    }
  }, [])
  return (
    <dialog ref={ref} className={drawer ? 'bt bt-drawer instrument-detail' : wide ? 'bt bt-drawer research-editor' : 'bt research-dialog'}
      aria-label={title}
      onKeyDown={event => {
        // 连续 Escape 时浏览器的原生 cancel 事件可能不可取消。先由最上层处理按键。
        if (event.key !== 'Escape' || event.nativeEvent.isComposing) return
        event.stopPropagation()
        event.preventDefault()
        if (!event.repeat) close()
      }}
      onCancel={event => { event.stopPropagation(); event.preventDefault(); close() }}>
      {children}
    </dialog>
  )
}

export function OpenConfig({ origin, values, draft, note, children, className = 'bt-button primary' }: {
  origin: string; values?: Partial<Configuration>; draft?: Draft; note?: string; children: ReactNode; className?: string
}) {
  const { start, open, choice, setChoice } = useOpenEditor()
  const recovery = useWorkflow(s => s.recovery)
  const pending = useWorkflow(s => s.pending)
  const push = useAppStore(s => s.pushToast)
  function continueWith(next: Editor, old: Editor, keep: boolean) {
    try {
      if (keep) saveDraft({ ...old, name: (old.name || old.origin) + ' · 恢复副本', id: localId(), savedAt: undefined })
      clearRecovery(old.id)
      useWorkflow.getState().sync()
      open(next)
    } catch { push('无法保存恢复副本，请继续编辑原配置。', 'error') }
  }
  return <>
    <button type="button" className={className} disabled={!!pending}
      onClick={() => draft ? open(draftEditor(draft)) : start(origin, values, note)}>{children}</button>
    {choice && recovery && (
      <Modal title="处理恢复副本" close={() => setChoice(undefined)}>
        <h2>发现未保存的编辑</h2>
        <p>{recovery.name || recovery.origin} · {recovery.config.instrument_key || '待选标的'}</p>
        <p>已保存的草稿将保留。继续打开新配置前，请选择如何处理这份副本。</p>
        <div className="bt-actions">
          <button className="bt-button primary" onClick={() => open(recovery, true)}>恢复编辑</button>
          <button className="bt-button" onClick={() => continueWith(choice, recovery, true)}>另存副本并继续</button>
          <button className="bt-link" onClick={() => continueWith(choice, recovery, false)}>放弃副本并继续</button>
          <button className="bt-link" onClick={() => setChoice(undefined)}>取消</button>
        </div>
      </Modal>
    )}
  </>
}

export function CopyButton({ text, label, id }: { text: () => string; label: string; id?: string }) {
  const push = useAppStore(s => s.pushToast)
  return <button className={id ? 'bt-id' : 'bt-link'} title={id && '复制 ' + id}
    aria-label={id && '复制标识 ' + id} onClick={async () => {
    try {
      await navigator.clipboard.writeText(text())
      push('已复制到剪贴板', 'success')
    } catch { push('复制失败，请检查浏览器剪贴板权限。', 'error') }
  }}>{label}</button>
}

export function PendingSubmission() {
  const submit = useSubmit()
  const pending = useWorkflow(s => s.pending)
  const sending = useWorkflow(s => s.sending)
  const submissionError = useWorkflow(s => s.submissionError)
  return pending && <PendingNotice pending={pending} sending={sending}
    submissionError={submissionError} replay={() => submit()} />
}

export function PendingNotice({ pending, sending, submissionError, replay }: {
  pending: Intent; sending: boolean; submissionError?: ApiError; replay: () => void
}) {
  const conflict = submissionError?.code === 'BACKTEST_IDEMPOTENCY_CONFLICT'
  return <div className="bt-notice" role="status">
    <strong>{sending ? '正在核对提交' : '提交待确认'} · {pending.request.strategy_id} · {pending.request.instrument_key}</strong>
    {!sending && <>
      <p>{conflict ? '同一提交键已对应其他配置，请核查原任务。不能改键重试。'
        : '未获得明确回执。仅可用原配置和原提交键核对，不会自动重发。'}</p>
      <details><summary>查看原提交配置</summary><pre>{JSON.stringify(pending.request, null, 2)}</pre></details>
      {submissionError && <small>核对结果 · {submissionError.code}</small>}
      <button className="bt-button" disabled={conflict} onClick={replay}>按原意图核对</button>
    </>}
  </div>
}

function TrackedTask({ id }: { id: string }) {
  const { data, error, retry } = useBacktestQuery(getTask, id)
  const task = data?.task
  useEffect(() => {
    if (!task || task.finished_at || task.recovery_required) return
    const handle = window.setTimeout(retry, 2000)
    return () => window.clearTimeout(handle)
  }, [task, retry])
  return <Link className="bt-link" to={'/backtests?tab=tasks&task_id=' + encodeURIComponent(id)}>
    {task ? task.recovery_required ? '发布待核对' : statusLabels[task.status] + ' · ' + stageText(task)
      : error ? '任务查询失败' : '最近任务'}
  </Link>
}

export function ResearchStatus() {
  const { recovery, pending, editor, storageError, lastTask } = useWorkflow()
  const { open } = useOpenEditor()
  return (
    <div className="bt research-status">
      <div className="bt-actions">
        {lastTask && <TrackedTask id={lastTask} />}
        {!editor && !pending && recovery &&
          <button className="bt-button" onClick={() => open(recovery, true)}>恢复编辑 · {recovery.name || recovery.origin}</button>}
      </div>
      {!editor && <PendingSubmission />}
      {!editor && storageError && <p role="alert">{storageError}</p>}
    </div>
  )
}
