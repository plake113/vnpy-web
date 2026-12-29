import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { backtestRoutes } from '@/routes/navigation'

export function useReportPicker() {
  const { search, pathname } = useLocation()
  const [params, setParams] = useSearchParams()
  const returnState = { listSearch: search, fromStrategies: pathname === '/strategies' }
  const selected = [...new Set(params.getAll('pick').filter(Boolean))].slice(0, 2)
  function changeSelection(ids: string[]) {
    const next = new URLSearchParams(params)
    next.delete('pick')
    for (const id of ids) next.append('pick', id)
    setParams(next, { replace: true })
  }
  const comparison = selected.length === 2
    ? new URLSearchParams({ base_run_id: selected[0], candidate_run_id: selected[1] }) : null
  const controls = (
    <div className="bt-heading bt-compare">
      <span>{selected.length ? selected.map((id, i) => (i ? 'B · ' : 'A · ') + id).join('　') : '按顺序选择两份报告进行对比'}</span>
      <div className="bt-actions">
        {selected.length > 0 && <button className="bt-link" onClick={() => changeSelection([])}>清空</button>}
        {comparison && <button className="bt-link" onClick={() => changeSelection([selected[1], selected[0]])}>交换 A/B</button>}
        {comparison
          ? <><Link className="bt-button" to={backtestRoutes.compare + '?' + comparison} state={returnState}>对比报告</Link>
            <Link className="bt-link" target="_blank" rel="noopener" to={backtestRoutes.compare + '?' + comparison}>新标签对比 ↗</Link></>
          : <button className="bt-button" disabled>对比报告</button>}
      </div>
    </div>
  )
  function checkbox(runId: string) {
    const picked = selected.includes(runId)
    return <input type="checkbox" aria-label={'选择运行 ' + runId} checked={picked}
      disabled={!picked && selected.length === 2}
      onChange={() => changeSelection(picked ? selected.filter(id => id !== runId) : [...selected, runId])} />
  }
  return { controls, checkbox, returnState }
}
