import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'

import { getReports, getTasks } from '@/api/backtests'
import { Figure, QueryState, RunPreview } from '@/components/BacktestShared'
import { TaskDrawer, TaskTable } from '@/components/BacktestTask'
import LocalDrafts from '@/components/LocalDrafts'
import { CopyButton, OpenConfig } from '@/components/ResearchActions'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { backtestRoutes } from '@/routes/navigation'
import type { Page } from '@/types/api'
import type { ReportSummary } from '@/types/backtest'
import { listFilters, reportPath, sessionDate, statusLabels, timestamp } from '@/utils/backtests'

const tabs = { reports: '回测报告', tasks: '任务记录', drafts: '本机草稿' }

function Filters({ tasks }: { tasks: boolean }) {
  const [params, setParams] = useSearchParams()
  const [invalid, setInvalid] = useState(false)
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const next = new URLSearchParams()
    if (tasks) next.set('tab', 'tasks')
    for (const [key, value] of new FormData(event.currentTarget)) {
      if (typeof value === 'string' && value.trim()) next.set(key, value.trim())
    }
    if (!listFilters(next, tasks)) return setInvalid(true)
    setInvalid(false)
    setParams(next)
  }
  function input(name: string, label: string, type = 'text') {
    return (
      <label>{label}
        <input name={name} type={type} maxLength={128} defaultValue={params.get(name) ?? ''}
          placeholder={type === 'text' ? '全部' : undefined} />
      </label>
    )
  }
  return (
    <form className="bt-filters" onSubmit={submit}>
      {tasks && (
        <label>任务状态
          <select name="status" defaultValue={params.get('status') ?? ''}>
            <option value="">全部状态</option>
            {Object.entries(statusLabels).map(([value, label]) =>
              <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
      )}
      {input('strategy_id', '策略标识')}
      {!tasks && input('strategy_version', '策略版本')}
      {input('instrument_key', '标的代码（含 MIC）')}
      {!tasks && <>
        {input('created_from', '创建日期从', 'date')}
        {input('created_to', '至（含当日）', 'date')}
      </>}
      <button className="bt-button primary">查询</button>
      <button className="bt-link" type="button" onClick={event => {
        event.currentTarget.form?.reset()
        setInvalid(false)
        setParams(tasks ? { tab: 'tasks' } : {})
      }}>重置</button>
      {invalid && <p role="alert">请检查创建日期，结束日不能早于开始日。</p>}
    </form>
  )
}

function ListResults<T>({ page, filtered, children }: {
  page: Page<T>; filtered: boolean; children: ReactNode
}) {
  const [params, setParams] = useSearchParams()
  const tasks = params.get('tab') === 'tasks'
  function go(number: number) {
    const next = new URLSearchParams(params)
    next.set('page', String(number))
    setParams(next)
  }
  if (!page.items.length) {
    return (
      <section className="bt-empty">
        <h2>{page.total ? '本页没有记录' : filtered ? '没有匹配的记录' : tasks ? '暂无任务记录' : '暂无可读的回测报告'}</h2>
        {page.total > 0 ? <button className="bt-link" onClick={() => go(1)}>返回第一页</button>
          : filtered ? <Link className="bt-link" to={tasks ? '?tab=tasks' : '/backtests'}>清除筛选</Link>
          : <p>{tasks ? '命令行生成的结果可在回测报告中直接查看。' : '请确认服务端结果目录中已有完整的已发布结果包。'}</p>}
      </section>
    )
  }
  return (
    <>
      {children}
      <footer className="bt-footer">
        <span>共 {page.total} 条 · 每页 {page.page_size} 条</span>
        <div className="bt-actions">
          <button className="bt-button" disabled={page.page <= 1} onClick={() => go(page.page - 1)}>上一页</button>
          {page.page} / {page.pages}
          <button className="bt-button" disabled={page.page >= page.pages} onClick={() => go(page.page + 1)}>下一页</button>
        </div>
      </footer>
    </>
  )
}

export function ReportTable({ items }: { items: ReportSummary[] }) {
  const { search } = useLocation()
  const [params, setParams] = useSearchParams()
  const [preview, showPreview] = useState('')
  const selected = [...new Set(params.getAll('pick').filter(Boolean))].slice(0, 2)
  function changeSelection(ids: string[]) {
    const next = new URLSearchParams(params)
    next.delete('pick')
    for (const id of ids) next.append('pick', id)
    setParams(next, { replace: true })
  }
  const comparison = selected.length === 2
    ? new URLSearchParams({ base_run_id: selected[0], candidate_run_id: selected[1] }) : null
  return (
    <>
      <div className="bt-heading bt-compare">
        <span>{selected.length ? selected.map((id, i) => (i ? 'B · ' : 'A · ') + id).join('　') : '按顺序选择两份报告进行对比'}</span>
        <div className="bt-actions">
          {selected.length > 0 && <button className="bt-link" onClick={() => changeSelection([])}>清空</button>}
          {comparison && <button className="bt-link" onClick={() => changeSelection([selected[1], selected[0]])}>交换 A/B</button>}
          {comparison
            ? <><Link className="bt-button" to={backtestRoutes.compare + '?' + comparison} state={{ listSearch: search }}>对比报告</Link>
              <Link className="bt-link" target="_blank" rel="noopener" to={backtestRoutes.compare + '?' + comparison}>新标签对比 ↗</Link></>
            : <button className="bt-button" disabled>对比报告</button>}
        </div>
      </div>
      {preview && items.some(item => item.run_id === preview) && <RunPreview key={preview} id={preview} search={search} />}
      <div className="bt-scroll">
        <table>
          <thead><tr>
            <th>对比 / 报告</th><th>策略 / 版本</th><th>标的</th><th>申请区间</th><th>实际会话</th>
            <th className="bt-number">期末净值（金额）</th><th className="bt-number">平仓 / 成交（笔）</th>
            <th aria-sort="descending">创建时间（北京）↓</th><th>操作</th>
          </tr></thead>
          <tbody>
            {items.map(({ run_id, strategy, instrument_key, requested_date_range: dates,
              actual_sessions: sessions, summary, created_at, schema_version }) => {
              const picked = selected.includes(run_id)
              return (
                <tr key={run_id}>
                  <td><div className="bt-actions"><input type="checkbox" aria-label={'选择运行 ' + run_id} checked={picked}
                    disabled={!picked && selected.length === 2}
                    onChange={() => changeSelection(picked ? selected.filter(id => id !== run_id) : [...selected, run_id])} />
                    <Link className="bt-link" to={reportPath(run_id)} state={{ listSearch: search }}
                      title={run_id}>查看报告</Link>
                    <button className="bt-link" aria-expanded={preview === run_id}
                      onClick={() => showPreview(preview === run_id ? '' : run_id)}>{preview === run_id ? '收起' : '预览'}</button>
                  </div></td>
                  <td><strong>{strategy.id}</strong><small>版本 {strategy.version} · 包 v{schema_version}</small></td>
                  <td>{instrument_key}</td>
                  <td>{dates.start_date}<small>至 {dates.end_date}</small></td>
                  <td>{sessionDate(sessions.first_session)}<small>至 {sessionDate(sessions.last_session)} · {sessions.session_count} 日</small></td>
                  <td className="bt-number"><Figure value={summary.final_nav} format="amount" /></td>
                  <td className="bt-number">{summary.closed_trade_count} / {summary.fill_count}</td>
                  <td className="bt-time">{timestamp(created_at)}</td>
                  <td><Link className="bt-link" target="_blank" rel="noopener" to={reportPath(run_id)}>新标签打开 ↗</Link> <CopyButton id={run_id} label={run_id} text={() => run_id} /></td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </>
  )
}

type FiltersApplied = { key: string; filtered: boolean }

function Reports({ filters }: { filters: FiltersApplied }) {
  const { data, ...state } = useBacktestQuery(getReports, filters.key)
  if (!data) return <QueryState name="回测报告列表" {...state} />
  return <ListResults page={data} filtered={filters.filtered}><ReportTable items={data.items} /></ListResults>
}

function Tasks({ filters }: { filters: FiltersApplied }) {
  const { data, ...state } = useBacktestQuery(getTasks, filters.key)
  const [params] = useSearchParams()
  const task = params.get('task_id')
  const previous = useRef(task)
  const { retry } = state
  useEffect(() => {
    if (!task && previous.current) retry()
    previous.current = task
  }, [retry, task])
  if (!data) return <QueryState name="任务记录" {...state} />
  return <ListResults page={data} filtered={filters.filtered}><TaskTable items={data.items} /></ListResults>
}

export default function BacktestsPage() {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  const { state } = useLocation()
  const requested = params.get('tab')
  const tab = requested === 'tasks' || requested === 'drafts' ? requested : 'reports'
  const tasks = tab === 'tasks'
  const filters = listFilters(params, tasks)
  const taskId = tasks && params.get('task_id')
  function closeTask() {
    if (state?.openedTask) return navigate(-1)
    const next = new URLSearchParams(params)
    next.delete('task_id')
    setParams(next, { replace: true })
  }
  return (
    <div className="bt">
      <title>回测 · newone</title>
      <div className="bt-heading"><h1>回测</h1>
        <div className="bt-actions"><small>单标的日线 · 北京时间</small><OpenConfig origin="回测中心">新建回测</OpenConfig></div>
      </div>
      <section className="bt-panel">
        <nav className="bt-tabs" aria-label="回测中心">
          {Object.entries(tabs).map(([key, label]) =>
            <Link aria-current={tab === key ? 'location' : undefined} key={key}
              to={key === 'reports' ? '/backtests' : '?tab=' + key}>{label}</Link>)}
        </nav>
        {tab === 'drafts' ? <LocalDrafts /> : <>
          <Filters key={tab + filters?.key} tasks={tasks} />
          {!filters ? <p role="alert">创建日期区间无效，请调整后查询。</p>
            : tasks ? <Tasks filters={filters} /> : <Reports filters={filters} />}
        </>}
      </section>
      {/* 复跑编辑期间保留详情及其焦点返回链。 */}
      {taskId && <TaskDrawer key={taskId} id={taskId} close={closeTask} />}
    </div>
  )
}
