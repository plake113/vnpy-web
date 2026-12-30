import { useLayoutEffect, useRef, type ReactNode, type Ref } from 'react'

import { useOpenEditor, useSubmit } from '@/hooks/useWorkflow'
import { useAppStore } from '@/stores/appStore'
import { draftEditor, submissionMessage, useWorkflow } from '@/stores/workflowStore'
import type { Configuration, Draft, Intent, Recovery } from '@/types/workflow'
import { timestamp } from '@/utils/backtests'
import type { ApiError } from '@/utils/errors'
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
        if (event.key !== 'Escape' || event.defaultPrevented || event.nativeEvent.isComposing || event.keyCode === 229) return
        event.stopPropagation()
        event.preventDefault()
        if (!event.repeat) close()
      }}
      onCancel={event => { event.stopPropagation(); event.preventDefault(); close() }}>
      {children}
    </dialog>
  )
}

export function OpenConfig({ trigger, origin, values, draft, note, children, className = 'bt-button primary' }: {
  trigger?: Ref<HTMLButtonElement>; origin: string; values?: Partial<Configuration>; draft?: Draft; note?: string; children: ReactNode; className?: string
}) {
  const { start, open, choice, setChoice } = useOpenEditor()
  const pending = useWorkflow(s => s.pending)
  const push = useAppStore(s => s.pushToast)
  function continueWith(keep: boolean) {
    if (!choice || pending) return
    const { next, copy: old } = choice
    try {
      if (keep) saveDraft({ ...old, name: (old.name || old.origin) + ' · 恢复副本', id: localId(), savedAt: undefined })
      clearRecovery(old)
      useWorkflow.getState().sync()
      open(next, 'continue')
    } catch {
      setChoice(undefined)
      useWorkflow.getState().sync()
      push('副本已变化或存储不可用，未清除最新编辑。请重新核对。', 'error')
    }
  }
  return <>
    <button ref={trigger} type="button" className={className} disabled={!!pending}
      onClick={() => draft ? open(draftEditor(draft)) : start(origin, values, note)}>{children}</button>
    {choice && (
      <Modal title="处理恢复副本" close={() => setChoice(undefined)}>
        <h2>发现未保存的编辑</h2>
        <p>{copyLabel(choice.copy)}</p>
        <p>这份副本可能仍在其他标签页编辑。已保存的草稿不受影响。</p>
        <div className="bt-actions">
          <button className="bt-button primary" disabled={!!pending} onClick={() => open(choice.copy, 'restore')}>恢复编辑</button>
          <button className="bt-button" disabled={!!pending} onClick={() => open(choice.next, 'continue')}>保留副本并继续</button>
          <button className="bt-button" disabled={!!pending} onClick={() => continueWith(true)}>另存副本并继续</button>
          <button className="bt-link" disabled={!!pending} onClick={() => continueWith(false)}>放弃副本并继续</button>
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
      {submissionError && <small>核对结果 · {submissionError.code}
        {!conflict && submissionError.code.startsWith('BACKTEST_') && ' · ' + submissionMessage(submissionError)}</small>}
      <button className="bt-button" disabled={conflict} onClick={replay}>按原意图核对</button>
    </>}
  </div>
}

function copyLabel(copy: Recovery) {
  const time = copy.editedAt ? timestamp(copy.editedAt) : '旧版副本'
  return [copy.name || copy.origin, copy.config.instrument_key || '待选标的', time].join(' · ')
}

export function ResearchStatus() {
  const { recoveries, pending, editor, storageError } = useWorkflow()
  const { open } = useOpenEditor()
  return (
    <div className="bt research-status">
      <div className="bt-actions">
        {!editor && !pending && recoveries.map(copy =>
          <button key={copy.editId} className="bt-button" onClick={() => open(copy, 'restore')}>
            恢复编辑 · {copyLabel(copy)}
          </button>)}
      </div>
      {!editor && <PendingSubmission />}
      {!editor && storageError && <p role="alert">{storageError}</p>}
    </div>
  )
}
