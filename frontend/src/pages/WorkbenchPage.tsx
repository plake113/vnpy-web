import { lazy, Suspense, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'

import { getTask } from '@/api/backtests'
import { QueryState, RunPreview } from '@/components/BacktestShared'
import { OpenConfig } from '@/components/ResearchActions'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { useHistorySources, useLatestTasks } from '@/hooks/useWorkbench'
import { sections } from '@/routes/navigation'
import { useWorkbench } from '@/stores/workbenchStore'
import { useWorkflow } from '@/stores/workflowStore'
import type { ReportSummary } from '@/types/backtest'
import type { Draft } from '@/types/workflow'
import { reportPath, stageText, statusLabels, taskReportPath, timestamp } from '@/utils/backtests'
import { readDrafts } from '@/utils/researchStorage'
import { filters, recentRuns, taskPath, type Context, type Filter, type Recent } from '@/utils/workbench'

const SectionArt = lazy(() => import('@/components/SectionArt'))

export function FirstSteps() {
  return <section className="bt-panel first-steps">
    <h2>开始第一次研究</h2>
    <p>先确认历史行情覆盖，再选策略和日期。预检后由你确认提交。</p>
    <div>
      <Link to="/data"><Suspense fallback={null}><SectionArt path="/data" /></Suspense><strong>01　检查数据 →</strong></Link>
      <Link to="/strategies"><Suspense fallback={null}><SectionArt path="/strategies" /></Suspense><strong>02　浏览策略 →</strong></Link>
      <OpenConfig origin="首次引导" className="start-config">
        <Suspense fallback={null}><SectionArt path="/backtests" /></Suspense><strong>03　配置回测 →</strong>
      </OpenConfig>
    </div>
  </section>
}

function ResumeTask({ id }: { id: string }) {
  const { data, ...state } = useBacktestQuery(getTask, id)
  const latest = useLatestTasks(s => s.checked?.items.find(t => t.task_id === id))
  if (!data) return <QueryState name="上次任务" {...state} />
  const task = data.task
  const current = latest && !task.finished_at && Date.parse(latest.updated_at) >= Date.parse(task.updated_at) ? latest : task
  const path = taskReportPath(current)
  return <div className="resume-object">
    <h3>{task.request.strategy_id} · v{task.request.strategy_version}　{task.request.instrument_key}</h3>
    <p>{task.recovery_required && !current.finished_at ? '发布待核对' : statusLabels[current.status]} · {stageText(current)}</p>
    <code>{id}</code>
    {task.error && <p role="alert">{task.error.message}</p>}
    <div className="bt-actions">
      <Link className="bt-button primary" to={taskPath(id)} state={{ openedTask: true }}>查看任务详情</Link>
      {path && <Link className="bt-link" to={path} state={{ workbench: true }}>打开报告</Link>}
    </div>
  </div>
}

function Resume({ context, drafts }: { context: Context; drafts?: Draft[] }) {
  if (context.kind === 'report') return <RunPreview id={context.id} search={context.search} home />
  if (context.kind === 'task') return <ResumeTask id={context.id} />
  const draft = drafts?.find(d => d.id === context.id)
  if (!draft) return <p className="bt-notice">{drafts ? '上次草稿已移除。' : '无法读取上次草稿，请检查本机存储。'}
    <Link className="bt-link" to="/backtests?tab=drafts">查看草稿</Link></p>
  return <div className="resume-object">
    <h3>{draft.name}</h3>
    <p>{draft.config.strategy_id || '待选策略'}　{draft.config.instrument_key || '待选标的'}</p>
    <small>本机草稿 · {timestamp(draft.updated_at)} 保存</small>
    <OpenConfig origin="本机草稿" draft={draft}>继续编辑</OpenConfig>
  </div>
}

function Library({ reports, drafts }: { reports?: ReportSummary[]; drafts?: Draft[] }) {
  const { favorites, favorite } = useWorkbench()
  return <aside className="bt-panel library">
    <h2>收藏报告 <small>{favorites.length}</small></h2>
    {!favorites.length && <p>打开报告，点「☆ 收藏报告」即可固定在这里。</p>}
    <div className="library-list">
      {favorites.map(id => {
        const report = reports?.find(r => r.run_id === id)
        return <div key={id}>
          <Link to={reportPath(id)} state={{ workbench: true }}>
            <strong>{report ? report.strategy.id + ' · ' + report.instrument_key : reports ? '报告不可用或已移走' : '待核对报告'}</strong>
            <code title={id}>{id}</code>
          </Link>
          <button className="bt-link" title={id} onClick={() => favorite(id, false)}>移除</button>
        </div>
      })}
    </div>
    <div className="bt-heading"><h2>本机草稿 <small>{drafts?.length ?? '未知'}</small></h2>
      <Link className="bt-link" to="/backtests?tab=drafts">管理草稿 →</Link></div>
    {!drafts ? <p role="alert">草稿读取失败，请检查本机存储。</p> : !drafts.length ? <p>尚未保存草稿</p>
      : drafts.slice(0, 3).map(draft => <OpenConfig key={draft.id} origin="本机草稿" draft={draft}
        className="draft-link">{draft.name}</OpenConfig>)}
  </aside>
}

export function RecentList({ rows }: { rows: Recent[] }) {
  return <div className="bt-scroll"><table>
    <thead><tr><th>策略 / 版本</th><th>标的</th><th>状态</th><th>创建时间（北京）</th><th>操作</th></tr></thead>
    <tbody>{rows.map(({ id, run, task, strategy, version, instrument, at }) => <tr key={id}>
      <td>{strategy} · v{version}<small title={run ?? task?.task_id}>{(run ?? task?.task_id)?.slice(0, 8)}</small></td><td>{instrument}</td>
      <td><span className="bt-status" data-status={run ? 'succeeded' : task?.status}>
        {run ? '已完成' : task && statusLabels[task.status]}</span></td>
      <td>{timestamp(at)}</td>
      <td>{run ? <Link className="bt-link" title={run} to={reportPath(run)} state={{ workbench: true }}>查看报告</Link>
        : task && <Link className="bt-link" title={task.task_id} to={taskPath(task.task_id)} state={{ openedTask: true }}>
          {task.status === 'failed' || task.status === 'interrupted' ? '查看原因' : '任务详情'}</Link>}</td>
    </tr>)}</tbody>
  </table></div>
}

export default function WorkbenchPage() {
  const { reports, tasks } = useHistorySources()
  const [filter, setFilter] = useState<Filter>('全部')
  const { recent, favorites, temporary } = useWorkbench()
  const { pending, recoveries, storageError, draftVersion } = useWorkflow()
  const drafts = useMemo(() => {
    try { return readDrafts() } catch { return undefined }
  }, [draftVersion])
  const partial = reports.error || tasks.error
  const complete = !!reports.data && !!tasks.data
  const all = useMemo(() => recentRuns(reports.data ?? [], tasks.data ?? [], '全部'), [reports.data, tasks.data])
  const rows = filter === '全部' ? all : recentRuns(reports.data ?? [], tasks.data ?? [], filter)
  const newest = all[0]
  const context: Context | null = recent ?? (drafts?.length ? { kind: 'draft', id: drafts[0].id }
    : !complete || !newest ? null : newest.run ? { kind: 'report', id: newest.run }
    : { kind: 'task', id: newest.task!.task_id })
  const first = complete && !context && !pending && !recoveries.length && !storageError && !temporary
    && !favorites.length && drafts?.length === 0
  return <div className="bt workbench">
    <title>工作台 · newone</title>
    <div className="bt-heading"><h1>工作台</h1><div className="bt-actions">
      <Link className="bt-button" to="/backtests?tab=drafts">本机草稿</Link>
      <OpenConfig origin="工作台">新建回测</OpenConfig>
    </div></div>
    {partial && <div className="bt-notice" role="alert">
      历史范围不完整，{reports.error && '报告列表'}{reports.error && tasks.error && '和'}{tasks.error && '任务列表'}读取失败。
      <button className="bt-link" onClick={() => { reports.retry(); tasks.retry() }}>重新读取</button>
    </div>}
    {first ? <FirstSteps /> : <div className="bench-grid">
      <section className="bt-panel resume">
        <div className="bt-heading"><h2>继续研究</h2><Link className="bt-link" to="/backtests">查看历史 →</Link></div>
        {context ? <Resume context={context} drafts={drafts} />
          : <p className="bt-empty">{partial ? '无法确认最近记录，请重试。' : !complete ? '正在核对研究记录…' : '没有可恢复的历史，请检查本机记录。'}</p>}
      </section>
      <Library reports={reports.data} drafts={drafts} />
    </div>}
    {!first && <section className="bt-panel recents">
      <div className="bt-heading">
        <h2>{complete ? '最近回测' : '回测记录'}</h2>
        <div className="bt-actions">{filters.map(f => <button key={f} className="bt-button"
          aria-pressed={filter === f} onClick={() => setFilter(f)}>{f}</button>)}</div>
        <Link className="bt-link" to="/backtests">全部历史 →</Link>
      </div>
      {rows.length ? <RecentList rows={rows} /> : <p className="bt-empty">
        {partial ? '当前无法核对全部记录。' : complete ? '没有符合筛选的记录。' : '正在读取…'}</p>}
    </section>}
    <nav className="bench-shortcuts" aria-label="研究入口">
      {sections.flatMap(s => s.pages.map(p => <Link key={p.path} to={p.path}>{p.name} ↗</Link>))}
    </nav>
  </div>
}
