import { useEffect, useRef, useState } from 'react'
import { useBlocker, useNavigate } from 'react-router-dom'

import { getStrategies } from '@/api/workflow'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { usePreflight, useSubmit } from '@/hooks/useWorkflow'
import { activeTaskId, ownsIntent, submissionMessage, useWorkflow } from '@/stores/workflowStore'
import type { ActiveEditor, Configuration } from '@/types/workflow'
import { selectVersion, serverIssues, strategyKey } from '@/utils/configuration'
import { updateFields } from '@/utils/submissionMemory'
import { CopyDiagnostic, QueryState } from './BacktestShared'
import { TaskDrawer } from './BacktestTask'
import { coverageQuery, DataCheck } from './DataCheck'
import { Modal, PendingSubmission } from './ResearchActions'
import { StrategyInputs } from './StrategyInputs'

const labels = {
  instrument_key: '标的代码（含 MIC）', start_date: '开始日期（含）', end_date: '结束日期（含）',
  lookback_bars: '观察窗口（根）', initial_capital: '初始资金', risk_free_rate_annual: '年化无风险利率（小数）',
  min_trade_unit: '最小交易单位', fee_per_unit: '每单位费用', slippage: '每单位滑点', price_tick: '最小价格变动',
}
const checks: Record<string, string> = {
  contract_metadata: '合约元数据', trading_calendar: '交易日历',
  market_data_integrity: '行情完整性', batch_attribution: '批次归属',
}

export default function ConfigDrawer({ editor }: { editor: ActiveEditor }) {
  const { config: f } = editor
  const { dirty, storageError, change, save, finish, pending, sending, submissionError } = useWorkflow()
  const ownPending = ownsIntent(editor, pending)
  const locked = ownPending || sending
  const unconfirmed = useWorkflow(s => s.unconfirmedTask)
  const active = activeTaskId(submissionError)
  const [inspectingTask, setInspectingTask] = useState('')
  const navigate = useNavigate()
  const submit = useSubmit()
  const [leaving, setLeaving] = useState(false)
  const [inspecting, inspect] = useState(false)
  const [advanced, setAdvanced] = useState(true)
  const [showAll, setShowAll] = useState(false)
  const [review, setReview] = useState(false)
  const body = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (body.current) body.current.scrollTop = submissionError && !pending ? body.current.scrollHeight : 0
  }, [pending, submissionError, storageError])
  const { data: catalog, ...query } = useBacktestQuery(getStrategies, 'catalog')
  const strategy = catalog?.find(item => strategyKey(item) === strategyKey(f))
  const check = usePreflight(f, strategy, inspecting || locked)
  const verified = check.result?.data
  const issues = { ...check.issues, ...serverIssues(submissionError) }
  const coverage = coverageQuery({ ...f, interval: 'd' })
  const blocker = useBlocker(() => {
    const state = useWorkflow.getState()
    return !!state.editor
  })
  const blocked = blocker.state === 'blocked'
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    if (sending) blocker.reset()
    else if (!dirty || ownPending) {
      finish()
      blocker.proceed()
    }
  }, [blocker, dirty, ownPending, sending, finish])
  useEffect(() => { if (pending) setReview(false) }, [pending])
  function cancelLeave() {
    setLeaving(false)
    if (blocked) blocker.reset()
  }
  function leave() {
    finish()
    if (blocked) blocker.proceed()
    else navigate(-1)
  }
  function close() {
    if (sending) return
    if (dirty && !ownPending) setLeaving(true)
    else leave()
  }
  function update(fields: Partial<Configuration>) {
    const { config, origins } = updateFields(editor, fields)
    change({ config, origins })
  }
  function origin(name: keyof Configuration) {
    const label = editor.origins?.[name]
    if (typeof label === 'string') return label
    return editor.savedAt ? '本机草稿' : editor.origin
  }
  function field(name: keyof typeof labels) {
    const date = name.endsWith('_date')
    const issue = (showAll || f[name] || check.result?.error) && issues[name]
    return <label>
      {labels[name]}
      <input type={date ? 'date' : 'text'} value={f[name]} maxLength={256} name={name}
        inputMode={date || name === 'instrument_key' ? undefined : 'decimal'} aria-invalid={!!issue}
        onChange={event => update({ [name]: event.target.value })} />
      {f[name] && <small className="field-origin">{origin(name)}</small>}
      {issue && <small className="field-error">{issue}</small>}
    </label>
  }
  return (
    <Modal wide title="日线回测配置" close={close}>
      <header className="bt-heading">
        <div><h2>日线回测配置</h2><small>{editor.savedAt && '草稿 · '}{editor.origin} · {dirty ? '有未保存改动' : '单标的日线'}</small></div>
        <div className="bt-actions">
          <button className="bt-link" disabled={sending} onClick={() => navigate('/backtests')}>前往回测中心</button>
          <button className="bt-button" disabled={sending} onClick={close}>关闭</button>
        </div>
      </header>
      {inspectingTask && <TaskDrawer key={inspectingTask} id={inspectingTask} embedded
        close={() => { setInspectingTask(''); check.refresh() }} />}
      <div className="editor-body" ref={body}>
        {storageError && <p role="alert">{storageError}</p>}
        {editor.note && <p className="bt-notice">{editor.note}</p>}
        {(f.source_task_id || f.source_run_id) && <p className="bt-notice">
          直接来源 · {f.source_task_id ? '任务 ' + f.source_task_id : '运行 ' + f.source_run_id}
        </p>}
        {pending && !ownPending && <p className="bt-notice">
          另一份配置正在等待确认。可以继续编辑或保存本页草稿，核对完成前暂停新提交。
        </p>}
        <PendingSubmission />
        {inspecting && <DataCheck request={f} back="返回配置" close={() => { check.refresh(); inspect(false) }} />}
          <fieldset disabled={locked}>
            <legend>01　回测对象</legend>
            {!catalog && <QueryState name="策略目录" {...query} />}
            <div className="research-fields">
              <label>策略与版本
                <select value={strategy ? strategyKey(strategy) : ''} onChange={event => {
                  update(selectVersion(catalog?.find(s => strategyKey(s) === event.target.value)))
                  setShowAll(false)
                }}>
                  <option value="" disabled={!strategy}>{!catalog ? '正在核对版本' : f.strategy_id && !strategy
                    ? f.strategy_id + ' · ' + f.strategy_version + '（未登记）' : '请选择策略版本'}</option>
                  {catalog?.map(s => <option key={strategyKey(s)} value={strategyKey(s)}>
                    {s.strategy_id} · {s.strategy_version}{s.purpose.includes('链路验证') && '（链路验证）'}
                  </option>)}
                </select>
                {catalog && (showAll || f.strategy_id) && issues.strategy_id && <small className="field-error">{issues.strategy_id}</small>}
              </label>
              {field('instrument_key')}
            </div>
          </fieldset>
          <fieldset disabled={locked}>
            <legend>02　区间与数据</legend>
            <div className="research-fields">{field('start_date')}{field('end_date')}{field('lookback_bars')}</div>
            <div className="bt-heading">
              <small>当前 {f.lookback_bars || '—'} 根 · 静态下限 {strategy?.minimum_lookback_bars ?? '—'} 根
                {check.minimum > 0 && ' · 服务端要求 ' + check.minimum + ' 根'}</small>
              <div className="bt-actions">
                {check.minimum > 0 && String(check.minimum) !== f.lookback_bars &&
                  <button className="bt-link" onClick={() => update({ lookback_bars: String(check.minimum) })}>采用 {check.minimum} 根</button>}
                <button className="bt-link" disabled={!coverage} onClick={() => inspect(true)}>核查数据</button>
              </div>
            </div>
          </fieldset>
          <fieldset disabled={locked}>
            <legend>03　策略参数</legend>
            {Object.keys(f.strategy_parameters).length > 0 && <small className="field-origin">{origin('strategy_parameters')}</small>}
            {strategy ? <StrategyInputs strategy={strategy} values={f.strategy_parameters}
              update={strategy_parameters => update({ strategy_parameters })} errors={issues} />
              : catalog && f.strategy_id ? <div className="bt-notice">
                <p>来源版本未登记，仅供查阅。请在「策略与版本」重选，原参数和观察窗口将清空，其余输入保留。</p>
                <pre>{Object.keys(f.strategy_parameters).length ? JSON.stringify(f.strategy_parameters, null, 2) : '无可带入的参数'}</pre>
              </div> : <p>选择版本后填写参数。</p>}
          </fieldset>
          <fieldset disabled={locked}>
            <legend>04　账户设置</legend>
            <div className="research-fields">{field('initial_capital')}{field('risk_free_rate_annual')}</div>
          </fieldset>
          <fieldset disabled={locked}>
            <legend>05　交易设置</legend>
            <div className="research-fields">{field('min_trade_unit')}{field('fee_per_unit')}{field('slippage')}</div>
            <button className="bt-link" aria-expanded={advanced} onClick={() => setAdvanced(!advanced)}>
              {advanced ? '收起' : '展开'}高级设置 · {f.automatic_tick ? '自动解析价格变动' : '手动价格变动'}
            </button>
            {advanced && <>
              <label className="research-check"><input type="checkbox" checked={f.automatic_tick}
                onChange={event => update({ automatic_tick: event.target.checked })} />按元数据解析最小价格变动</label>
              {!f.automatic_tick && field('price_tick')}
            </>}
          </fieldset>
          {showAll && !check.request && <p role="alert">请先补全或修正配置。{issues.price_tick && !advanced && '请展开高级设置检查价格变动。'}</p>}
          {check.result?.error && <div className="bt-notice" role="alert">
            <strong>预检未通过</strong>
            <p>{Object.values(issues).join('　') || '暂时无法预检，请重试。'}</p>
            <CopyDiagnostic code={check.result.error.code} queryId={check.result.error.requestId} />
          </div>}
          {verified && <div className="bt-notice">
            <h2>预检通过 · 最小观察窗口 {verified.required_lookback_bars} 根</h2>
            <p>待运行时核验　{verified.runtime_checks_required.map(k => checks[k] ?? k).join('、')}</p>
            <p>{verified.notice}</p>
            {f.automatic_tick && <p>价格变动留空，运行时查询元数据。</p>}
            <pre>{JSON.stringify(verified.normalized_request, null, 2)}</pre>
          </div>}
          {submissionError && !pending && <div role="alert" className="bt-notice">
            <strong>{submissionMessage(submissionError)}</strong>
            <p>{submissionError.code}</p>
            {active && !unconfirmed && <p>任务 <code>{active}</code> <button className="bt-button"
              onClick={() => setInspectingTask(active)}>查看占用任务</button></p>}
            <CopyDiagnostic code={submissionError.code} queryId={submissionError.requestId} />
          </div>}
      </div>
      {!locked && <footer>
        {unconfirmed && <p role="alert">任务 {unconfirmed} 发布待核对。可保存草稿，服务端确认终态前暂停新提交。
          <button className="bt-link" onClick={() => setInspectingTask(unconfirmed)}>查看待核对任务</button></p>}
        <div className="bt-actions">
          <input aria-label="草稿名称" placeholder="草稿名称（可选）" value={editor.name} maxLength={128}
            onChange={e => change({ name: e.target.value })} />
          <button className="bt-button" onClick={() => save()}>保存草稿</button>
          {editor.savedAt && dirty && <button className="bt-link" onClick={() => save('copy')}>另存为新草稿</button>}
        </div>
        <div className="bt-actions">
          <button className="bt-button" onClick={() => { setShowAll(true); check.refresh() }}>预检配置</button>
          <button className="bt-button primary" disabled={!verified || !!unconfirmed || !!pending}
            onClick={() => setReview(true)}>核对并运行</button>
        </div>
        <small role="status">{verified ? '已通过预检，请核对上方规范化配置后确认。'
          : check.result?.error ? '预检未通过' : check.request ? '正在预检…' : '配置完整后自动预检'}</small>
      </footer>}
      {review && verified && !blocked && !pending && <Modal title="提交前核对" close={() => setReview(false)}>
        <h2>提交前核对 · 单标的日线</h2>
        {unconfirmed && <p role="alert">发布待核对，请先返回修改，等待服务端确认。</p>}
        <p>已通过预检 · 最小观察窗口 {verified.required_lookback_bars} 根</p>
        <pre>{JSON.stringify(verified.normalized_request, null, 2)}</pre>
        {f.automatic_tick && <p>价格变动将在运行时按元数据解析。</p>}
        <p>待运行时核验　{verified.runtime_checks_required.map(k => checks[k] ?? k).join('、')}</p>
        <div className="bt-actions">
          <button className="bt-button" onClick={() => setReview(false)}>返回修改</button>
          <button className="bt-button primary" disabled={!!unconfirmed} onClick={() => {
            setReview(false)
            if (check.request) void submit(check.request)
          }}>确认运行</button>
        </div>
      </Modal>}
      {(leaving || blocked) && !locked && <Modal title="离开配置" close={cancelLeave}>
        <h2>保留这次修改吗？</h2>
        <p>放弃只清除本次修改和对应恢复副本，之前保存的草稿将保留。</p>
        <div className="bt-actions">
          <button className="bt-button primary" disabled={sending} onClick={() => { if (save()) leave() }}>保存草稿并离开</button>
          <button className="bt-button" onClick={cancelLeave}>继续编辑</button>
          <button className="bt-link" disabled={sending} onClick={leave}>放弃修改</button>
        </div>
      </Modal>}
    </Modal>
  )
}
