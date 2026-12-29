import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { useTaskMonitor } from '@/hooks/useWorkbench'
import { useWorkbench } from '@/stores/workbenchStore'
import { fetchHealth, fetchReadiness } from '@/api/health'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { useShortcut } from '@/hooks/useLayout'
import { sections } from '@/routes/navigation'
import { useAppStore, type Toast } from '@/stores/appStore'
import { useWorkflow } from '@/stores/workflowStore'
import { usePreferencesStore } from '@/stores/preferencesStore'
import { stageText, statusLabels, timestamp } from '@/utils/backtests'
import AppearanceSettings from './AppearanceSettings'
import { TaskDrawer } from './BacktestTask'
import { QueryState } from './BacktestShared'
import { CopyButton, Modal, OpenConfig } from './ResearchActions'

const Notifications = lazy(() => import('./Notifications'))

function WorkspaceClock() {
  const [now, set] = useState(() => new Date())
  useEffect(() => {
    const handle = window.setTimeout(() => set(new Date()), 60_000 - Date.now() % 60_000)
    return () => window.clearTimeout(handle)
  }, [now])
  return <time dateTime={now.toISOString()}>北京时间 {timestamp(now.toISOString()).slice(0, 16)}</time>
}

const destinations = [{ name: '工作台', path: '/' }, ...sections.flatMap(s => [...s.pages]),
  { name: '任务记录', path: '/backtests?tab=tasks' }, { name: '本机草稿', path: '/backtests?tab=drafts' },
  { name: '新建回测', path: '' }]
function Commands({ close }: { close: () => void }) {
  const [filter, setFilter] = useState('')
  const [index, select] = useState(0)
  const navigate = useNavigate()
  const action = useRef<HTMLButtonElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const results = destinations.filter(d => (d.name + d.path).includes(filter.trim().toLowerCase()))
  return <>
    <input ref={input} type="search" aria-label="搜索页面" placeholder="输入页面名称，↑ ↓ 选择，回车前往" value={filter}
      data-initial-focus onChange={e => { setFilter(e.target.value); select(0) }}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing || e.keyCode === 229 || !results.length) return
        if (e.key === 'Enter') {
          e.preventDefault()
          const path = results[index].path
          if (!path) action.current?.click()
          else { close(); navigate(path) }
        }
        if (['ArrowUp', 'ArrowDown'].includes(e.key)) {
          e.preventDefault()
          select((index + results.length + (e.key === 'ArrowUp' ? -1 : 1)) % results.length)
        }
      }} />
    {results.map((item, i) => !item.path
      ? <OpenConfig key="new" trigger={action} origin="命令面板" className={'tool-row' + (i === index ? ' selected' : '')}>
        新建回测 <small>打开配置</small></OpenConfig>
      : <Link className="tool-row" aria-current={i === index} to={item.path}
      key={item.path} onClick={close}>{item.name} <small>{item.path}</small></Link>)}
    {!results.length && <p>没有匹配的命令　<button className="bt-link"
      onClick={() => { setFilter(''); input.current?.focus() }}>清除搜索</button></p>}
  </>
}

function RecentTasks({ open, monitor }: { open: (id: string) => void; monitor: ReturnType<typeof useTaskMonitor> }) {
  const { checked, retry, error } = monitor
  if (!checked) return <QueryState name="最近任务" error={error} retry={retry} />
  return <>
    {error && <p role="alert">查询失败，以下为上次状态。</p>}
    <div className="bt-heading"><small>检查于 {timestamp(checked.at)}</small>
      <button className="bt-link" onClick={retry}>{error ? '重试' : '刷新'}</button></div>
    {checked.items.map(t => <button className="tool-row" key={t.task_id} onClick={() => open(t.task_id)}>
      <strong>{t.instrument_key} · {statusLabels[t.status]} · {t.strategy_id}</strong>
      <small>任务 {t.task_id}</small>
      <small>{timestamp(t.created_at)} · {stageText(t)}</small>
    </button>)}
    {!checked.items.length && <p>暂无任务记录</p>}
  </>
}

function useHealth() {
  const health = useBacktestQuery(fetchHealth, '')
  const ready = useBacktestQuery(fetchReadiness, '')
  const retryHealth = health.retry, retryReady = ready.retry
  useEffect(() => {
    function check() { retryHealth(); retryReady() }
    window.addEventListener('online', check)
    const timer = window.setInterval(check, 60000)
    return () => { window.clearInterval(timer); window.removeEventListener('online', check) }
  }, [retryHealth, retryReady])
  const label = health.error ? '连接中断' : ready.error || ready.data?.status === 'degraded' || ready.data?.database === 'unavailable'
    ? '部分异常' : health.data && ready.data ? '正常' : '检查中'
  return { health, ready, label }
}

function Health({ health, ready }: ReturnType<typeof useHealth>) {
  const lastAdmission = useWorkflow(s => s.lastAdmission)
  return <>
    <p className="connection-state" data-state={health.data ? 'ok' : health.error ? 'error' : 'pending'}>
      服务连接　{health.data ? '正常 · ' + health.data.version : health.error ? '不可用' : '正在检查'}</p>
    <p>数据库　{ready.data ? (ready.data.database === 'ok' ? '就绪' : '不可用') : ready.error ? '未就绪，无法确认连接' : '正在检查'}</p>
    <p>检查时间　{timestamp(health.data?.timestamp ?? null)}（北京）</p>
    <p>{lastAdmission ? '上次提交反馈 · ' + lastAdmission : '执行权限未确认。任务占用执行名额时仍可浏览报告。'}</p>
    <button className="bt-button" onClick={() => { health.retry(); ready.retry() }}>重新检查</button>
  </>
}

type Tool = '显示设置' | '快捷命令' | '系统状态' | '任务' | '通知'
const paths: Record<Tool, string> = {
  快捷命令: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
  系统状态: 'M2 12h5l3-8 4 16 3-8h5',
  任务: 'M9 6h12M9 12h12M9 18h12M2 5l2 2 2-3M2 11l2 2 2-3M2 17l2 2 2-3',
  显示设置: 'M3 6h3m4 0h11M3 12h11m4 0h3M3 18h3m4 0h11M6 4h4v4H6zM14 10h4v4h-4zM6 16h4v4H6z',
  通知: 'M5 10a7 7 0 0 1 14 0v4l2 3H3l2-3zM10 20a2 2 0 0 0 4 0',
}
function Icon({ path }: { path: string }) {
  return <svg className="icon" aria-hidden="true" viewBox="0 0 24 24"><path d={path} /></svg>
}

export default function Toolbar({ theme, narrow, expanded, toggle }: { theme: string; narrow: boolean; expanded: boolean; toggle: () => void }) {
  const { key } = useLocation()
  const [tool, show] = useState<Tool | '快捷键帮助'>()
  const monitor = useTaskMonitor()
  const { active } = monitor
  const system = useHealth()
  const unread = useWorkbench(s => s.events.filter(e => !e.read).length)
  const progress = monitor.unconfirmed ? '发布待核对' : monitor.error ? '查询失败'
    : active ? statusLabels[active.status] + (active.stage ? ' · ' + stageText(active) : '') : ''
  const [task, open] = useState('')
  const [history, update] = useState<Toast[]>([])
  const { setTheme } = usePreferencesStore()
  const label = narrow ? '打开菜单' : expanded ? '折叠侧栏' : '展开侧栏'
  const mode = theme === 'dark' ? '切换到浅色' : '切换到深色'
  function close() { show(undefined); open('') }
  useEffect(close, [key])
  useShortcut(action => action === 'sidebar' ? toggle() : show(action === 'commands' ? '快捷命令' : '快捷键帮助'))
  useEffect(() => useAppStore.subscribe(({ toasts }, previous) => {
    const latest = toasts.at(-1)
    if (latest && toasts.length > previous.toasts.length) update(old => [latest, ...old].slice(0, 20))
  }), [])
  return <header className="workspace-bar">
    <button aria-label={label} title={label} aria-expanded={expanded} onClick={toggle}>
      <Icon path="M3 5h18M3 12h18M3 19h18" /></button>
    <strong>newone</strong>
    <WorkspaceClock />
    {(Object.keys(paths) as Tool[]).map(item => <button key={item} aria-label={item} aria-haspopup="dialog"
      title={item === '快捷命令' ? '快捷命令 Ctrl+K' : item}
      onClick={() => { show(item); if (item === '任务') { monitor.retry(); if (active && !monitor.error) open(active.task_id) } }}>
      <Icon path={paths[item]} /><span>{item}{item === '快捷命令' && <kbd>Ctrl K</kbd>}</span>
      {item === '系统状态' && <em className="system-label" data-state={system.label}>{system.label}</em>}
      {item === '任务' && progress && <em className="task-progress">{progress}</em>}
      {item === '通知' && unread > 0 && <em className="notice-count">{unread}</em>}
    </button>)}
    <button title={mode} aria-label={mode} onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
      <Icon path={theme === 'dark' ? 'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1' : 'M20 15A9 9 0 0 1 9 3a9 9 0 1 0 11 12Z'} />
    </button>
    <CopyButton label="复制地址" text={() => window.location.href} />
    {tool && <Modal title={tool} close={close}>
      <div className="bt-heading"><h2>{tool}</h2><button className="bt-button" onClick={close}>关闭</button></div>
      {tool === '快捷命令' && <Commands close={close} />}
      {tool === '显示设置' && <AppearanceSettings />}
      {tool === '系统状态' && <Health {...system} />}
      {tool === '快捷键帮助' && <div>
        <p>Ctrl + K　快捷命令</p><p>Ctrl + Shift + L　切换侧栏</p>
        <p>?　快捷键帮助</p><p>↑ ↓　选择命令　Enter　打开</p><p>Esc　退出当前层</p>
        <small>输入法、输入框和弹窗优先。没有提交、取消任务或删除快捷键。</small>
      </div>}
      {tool === '任务' && <RecentTasks open={open} monitor={monitor} />}
      {tool === '通知' && <Suspense fallback={<p>正在打开通知…</p>}>
        <Notifications close={close} history={history} /></Suspense>}
      {task && <TaskDrawer key={task} id={task} close={() => open('')} />}
    </Modal>}
  </header>
}
