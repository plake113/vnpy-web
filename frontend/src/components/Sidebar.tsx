import { useLayoutEffect, useRef } from 'react'
import { Link, matchPath, useLocation } from 'react-router-dom'

import AppearanceSettings from './AppearanceSettings'
import { backtestRoutes, sections, type ResearchPageInfo } from '@/routes/navigation'

type PagePath = '/' | ResearchPageInfo['path']

const icons: Record<PagePath, string> = {
  '/': 'M3 3h7v9H3zM14 3h7v5h-7zM3 16h7v5H3zM14 12h7v9h-7z',
  '/market': 'M5 4v3m0 8v4M3 7h4v8H3zM12 2v2m-2 0h4v6h-4zM12 10v5m7-7v4m-2 0h4v6h-4zm2 6v4',
  '/data': 'M4 6c0-5 16-5 16 0S4 11 4 6Zm0 0v12c0 5 16 5 16 0V6M4 12c0 5 16 5 16 0',
  '/strategies': 'M3 4h7v7H3zM3 14h7v7H3zM13 14h7v7h-7zM13 7l4-4 4 4-4 4z',
  '/backtests': 'M3 5v5h5M3 10a9 9 0 1 1 2 8M12 7v5l3 2',
}

function Icon({ path }: { path: string }) {
  return <svg aria-hidden="true" className="icon" viewBox="0 0 24 24"><path d={path} /></svg>
}

function PageLink({ path, name }: { path: PagePath; name: string }) {
  // 与 Route 使用相同的匹配规则，包括带尾斜杠的直达地址。
  const { pathname } = useLocation()
  const active = matchPath(path, pathname)
    || (path === '/backtests' && Object.values(backtestRoutes).some(route => matchPath(route, pathname)))
  return (
    <Link title={name} aria-label={name} to={path} aria-current={active ? 'page' : undefined}>
      <Icon path={icons[path]} />
      <span>{name}</span>
    </Link>
  )
}

export default function Sidebar({ menu, close }: { menu: boolean; close: () => void }) {
  const panel = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = panel.current
    if (!dialog) return
    dialog.showModal()
    return () => dialog.close()
  }, [menu])
  const settings = useRef<HTMLDialogElement>(null)

  const sidebar = (
    <aside className="sidebar">
      <div className="brand">
        <Icon path="M2 18 9 11 13 15 22 5M15 5h7v7" />
        <span>newone</span>
        {menu && <button aria-label="关闭菜单" onClick={close}>×</button>}
      </div>
      <nav aria-label="主导航" onClick={e => { if (menu && (e.target as Element).closest('a')) close() }}>
        <PageLink path="/" name="工作台" />
        {sections.map(({ label, pages }) => (
          <div role="group" aria-label={label} key={label}>
            <div className="nav-label">{label}</div>
            {pages.map(({ path, name }) => (
              <PageLink key={path} path={path} name={name} />
            ))}
          </div>
        ))}
      </nav>
      <button
        className="settings-trigger" title="系统设置" aria-label="系统设置"
        aria-haspopup="dialog"
        onClick={() => settings.current?.showModal()}
      >
        <Icon path="M3 7h5m6 0h7M3 17h9m6 0h3M8 7a3 3 0 1 1 6 0 3 3 0 1 1-6 0M12 17a3 3 0 1 1 6 0 3 3 0 1 1-6 0" />
        <span>系统设置</span>
      </button>
      <dialog ref={settings} aria-labelledby="settings-title" className="settings-dialog">
        <form method="dialog">
          <h2 id="settings-title">系统设置</h2>
          <button aria-label="关闭"><Icon path="M6 6l12 12M18 6 6 18" /></button>
        </form>
        <dl>
          <dt>语言</dt><dd>简体中文</dd>
          <dt>时区</dt><dd>北京时间（UTC+8）</dd>
        </dl>
        <AppearanceSettings />
      </dialog>
    </aside>
  )
  return menu ? <dialog className="nav-menu" aria-label="导航菜单" ref={panel}
    onCancel={e => { if (e.target === panel.current) { e.preventDefault(); close() } }}>
    {sidebar}
  </dialog> : sidebar
}
