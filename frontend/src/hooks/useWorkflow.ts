import { useEffect, useMemo, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'

import { validateRun } from '@/api/workflow'
import { useWorkflow } from '@/stores/workflowStore'
import type { Configuration, Editor, Preflight, Strategy } from '@/types/workflow'
import { buildRequest, configIssues, emptyConfig, serverIssues } from '@/utils/configuration'
import { toApiError, type ApiError } from '@/utils/errors'
import { localId } from '@/utils/researchStorage'

export function useOpenEditor() {
  const navigate = useNavigate()
  const { pathname, search, hash, state } = useLocation()
  const [choice, setChoice] = useState<Editor>()
  function open(editor: Editor, restore = false) {
    const workflow = useWorkflow.getState()
    if (workflow.pending || workflow.editor) return
    if (!restore && workflow.recovery) return setChoice(editor)
    workflow.begin(editor, restore)
    // 增加一个返回点。配置、提交键及预检结论均不进入浏览器地址或历史记录。
    navigate({ pathname, search, hash }, { state })
    setChoice(undefined)
  }
  function start(origin: string, values: Partial<Configuration> = {}, note?: string) {
    open({ origin, config: { ...emptyConfig, ...values }, name: '', id: localId(), note })
  }
  return { start, open, choice, setChoice }
}

export function useSubmit() {
  const navigate = useNavigate()
  const send = useWorkflow(state => state.submit)
  return async (request?: Parameters<typeof send>[0]) => {
    const task = await send(request)
    if (task) navigate('/backtests?tab=tasks&task_id=' + encodeURIComponent(task), { replace: !!request })
  }
}

interface Check {
  form: Configuration
  revision: number
  data?: Preflight
  error?: ApiError
}

export function usePreflight(form: Configuration, strategy: Strategy | undefined, paused: boolean) {
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<Check>()
  const errors = useMemo(() => configIssues(form, strategy), [form, strategy])
  const request = useMemo(() => strategy && !Object.keys(errors).length
    ? buildRequest(form, strategy) : undefined, [form, errors, strategy])

  useEffect(() => {
    if (!request || paused) return
    const controller = new AbortController()
    const timer = window.setTimeout(async () => {
      try {
        const data = await validateRun(request, controller.signal)
        if (!controller.signal.aborted) setResult({ form, revision, data })
      } catch (error) {
        if (!controller.signal.aborted) setResult({ form, revision, error: toApiError(error) })
      }
    }, 350)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [request, form, paused, revision])

  const current = !paused && request && result?.form === form && result.revision === revision ? result : undefined
  const issues = { ...errors, ...serverIssues(current?.error) }
  // 过短时现有接口只在字段级 422 中给出窗口。无法识别时仅展示服务端原文。
  const minimum = current?.data?.required_lookback_bars
    ?? Number(issues.lookback_bars?.match(/最小滚动观察窗口 (\d+)$/)?.[1])
  return { issues, minimum, request, result: current, refresh: () => setRevision(n => n + 1) }
}
