import { useEffect, useRef, useState } from 'react'
import { getStrategies } from '@/api/workflow'
import { useAppStore } from '@/stores/appStore'
import type { Strategy } from '@/types/workflow'
import { parameterIssues, strategyKey } from '@/utils/configuration'
import { ApiError } from '@/utils/errors'
import { loadPlan, readPlans, removePlan, savePlan, type StrategyPlan } from '@/utils/strategyPlans'
import { Modal } from './ResearchActions'
import { StrategyInputs } from './StrategyInputs'

type Values = Record<string, string>
type Edit = { original?: StrategyPlan; name: string; note: string; parameters: Values }

export default function StrategyPlans({ strategy, values, onLoad }: {
  strategy: Strategy; values: Values; onLoad: (name: string, parameters: Values) => void
}) {
  const [plans, setPlans] = useState(() => readPlans(strategy))
  const [edit, setEdit] = useState<Edit>()
  const [deleting, setDeleting] = useState<StrategyPlan>()
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const request = useRef<AbortController | null>(null)
  const push = useAppStore(s => s.pushToast)
  useEffect(() => {
    const refresh = () => setPlans(readPlans(strategy))
    window.addEventListener('storage', refresh)
    return () => window.removeEventListener('storage', refresh)
  }, [strategy])
  useEffect(() => () => request.current?.abort(), [])

  function begin(original?: StrategyPlan) {
    const source = original?.parameters ?? values
    const parameters = Object.fromEntries(Object.entries(source).filter(([key]) =>
      strategy.parameters.some(p => p.name === key)))
    setError('')
    setEdit({ original, name: original?.name ?? '', note: original?.note ?? '', parameters })
  }

  function save() {
    if (!edit) return
    try {
      const result = savePlan(strategy, edit, edit.original)
      setPlans(result)
      setEdit(undefined)
      push(result.temporary ? '方案仅本次会话有效。' : '已保存到本机。', 'success')
    } catch (e) {
      setPlans(readPlans(strategy))
      setError(e instanceof Error ? e.message : '无法保存方案。')
    }
  }

  function remove() {
    if (!deleting) return
    try {
      const result = removePlan(strategy, deleting)
      setPlans(result)
      push(result.temporary ? '删除仅本次会话有效。' : '已删除方案。', 'success')
    } catch (e) {
      setPlans(readPlans(strategy))
      push(e instanceof Error ? e.message : '无法删除方案。', 'error')
    }
    setDeleting(undefined)
  }

  async function load(plan: StrategyPlan) {
    const controller = new AbortController()
    request.current = controller
    setLoading(true)
    try {
      const catalog = await getStrategies('catalog', controller.signal)
      if (controller.signal.aborted) return
      const current = catalog.find(s => strategyKey(s) === strategyKey(strategy))
      if (!current) throw new Error('该版本已不在目录中，请刷新目录后明确重选。')
      const copy = loadPlan(current, plan)
      if (JSON.stringify([current.parameters, current.constraints]) !== JSON.stringify([strategy.parameters, strategy.constraints])) {
        throw new Error('参数声明已变化，请刷新目录后重新载入。')
      }
      onLoad(plan.name, copy)
    } catch (e) {
      if (controller.signal.aborted) return
      setPlans(readPlans(strategy))
      push(e instanceof Error && !(e instanceof ApiError) ? e.message : '无法核对策略目录，请稍后重新载入。', 'error')
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }

  return <>
    <div className="bt-heading">
      <h2>本机方案 · {plans.items.length}</h2>
      <button className="bt-button" disabled={loading} onClick={() => begin()}>新建方案</button>
    </div>
    <small>新建时复制当前参数。保存不提交任务，载入后可独立修改。观察窗口在参数配置中单独填写。</small>
    {plans.temporary && <p className="bt-notice" role="alert">本机存储不可用或记录损坏。更改仅本次会话有效，刷新后丢失。</p>}
    {loading && <p role="status">正在核对最新版本声明…</p>}
    {!plans.items.length && <p className="bt-empty">此版本暂无方案。</p>}
    <div className="strategy-cards">
      {plans.items.map(plan => <article className="strategy-card" key={plan.revision}>
        <h3>{plan.name}</h3>
        <small>{Object.entries(plan.parameters).map(([name, value]) => name + ' = ' + (value || '未填写')).join('，') || '无专属参数'}</small>
        {plan.note && <p>{plan.note}</p>}
        <div className="bt-actions">
          <button className="bt-button" disabled={loading} onClick={() => load(plan)}>载入</button>
          <button className="bt-link" disabled={loading} onClick={() => begin(plan)}>编辑</button>
          <button className="bt-link" disabled={loading} onClick={() => setDeleting(plan)}>删除</button>
        </div>
      </article>)}
    </div>
    {edit && <Modal wide title="参数方案" close={() => setEdit(undefined)}>
      <div className="bt-heading">
        <h2>{edit.original ? '编辑' : '新建'}方案 · {strategy.strategy_id} v{strategy.strategy_version}</h2>
      </div>
      <div className="editor-body">
        <div className="research-fields">
          <label>方案名称 *<input data-initial-focus value={edit.name} onChange={e => {
            setEdit({ ...edit, name: e.target.value }); setError('')
          }} /></label>
          <label>备注<input value={edit.note} onChange={e => setEdit({ ...edit, note: e.target.value })} /></label>
        </div>
        <fieldset><legend>策略参数</legend>
          <StrategyInputs strategy={strategy} values={edit.parameters} errors={parameterIssues(strategy, edit.parameters)}
            update={parameters => { setEdit({ ...edit, parameters }); setError('') }} />
        </fieldset>
        {error && <p role="alert">{error}</p>}
      </div>
      <footer>
        <button className="bt-button" onClick={() => setEdit(undefined)}>取消</button>
        <button className="bt-button primary" onClick={save}>保存方案</button>
      </footer>
    </Modal>}
    {deleting && <Modal title="删除方案" close={() => setDeleting(undefined)}>
      <h2>删除「{deleting.name}」？</h2>
      <p>已载入的参数、草稿和历史报告都会保留。</p>
      <div className="bt-actions">
        <button className="bt-button" data-initial-focus onClick={() => setDeleting(undefined)}>取消</button>
        <button className="bt-button primary" onClick={remove}>确认删除</button>
      </div>
    </Modal>}
  </>
}
