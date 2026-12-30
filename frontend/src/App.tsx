import { lazy, Suspense, useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { useLocation } from 'react-router-dom'

import Sidebar from '@/components/Sidebar'
import Toolbar from '@/components/Toolbar'
import { readPreferences, saveLocation, usePreferencesStore } from '@/stores/preferencesStore'
import { useNarrow, useTheme } from '@/hooks/useLayout'
import { ResearchStatus } from '@/components/ResearchActions'
import { useWorkflow } from '@/stores/workflowStore'
import ResearchRoutes from '@/routes'
import { useAppStore } from '@/stores/appStore'
import '@/styles/workspace.css'
import '@/styles/backtests.css'
import '@/styles/research.css'
import '@/styles/market.css'
import '@/styles/workbench.css'
import { syncWorkbench, useWorkbench } from '@/stores/workbenchStore'

const ConfigDrawer = lazy(() => import('@/components/ConfigDrawer'))

function ToastRegion() {
  const toast = useAppStore(state => state.toasts[0])
  const dismiss = useAppStore(state => state.dismissToast)
  useEffect(() => {
    if (!toast) return
    const handle = window.setTimeout(() => dismiss(toast.id), 3000)
    return () => window.clearTimeout(handle)
  }, [toast, dismiss])
  if (!toast) return null
  // 原生模态框以外的内容不可交互，提示也要进入当前打开的对话框。
  return createPortal(
    <div className="workspace-toast" data-tone={toast.tone} role={toast.tone === 'error' ? 'alert' : 'status'}>
      <span aria-hidden="true">{toast.tone === 'success' ? '✓' : toast.tone === 'error' ? '!' : 'i'}</span>
      {toast.message}
      <button aria-label="关闭提示" onClick={() => dismiss(toast.id)}>×</button>
    </div>,
    Array.from(document.querySelectorAll('dialog[open]')).at(-1) ?? document.body,
  )
}

export default function App() {
  const { pathname, search, key } = useLocation()
  useEffect(() => saveLocation(pathname + search), [pathname, search])
  const narrow = useNarrow()
  const [menu, setMenu] = useState(false)
  const { railCollapsed, setRailCollapsed, theme, priceScheme, density, grid, crosshair, temporary: transient } = usePreferencesStore()
  const resolved = useTheme(theme, priceScheme, density, grid, crosshair)
  useEffect(() => setMenu(false), [key, narrow])
  const temporary = useWorkbench(s => s.temporary)
  const editor = useWorkflow(s => s.editor)
  const sync = useWorkflow(s => s.sync)
  useEffect(() => {
    sync()
    useWorkbench.getState().sync()
    function onStorage(event: StorageEvent) {
      syncWorkbench(event)
      if (event.key?.startsWith('newone.workbench.')) return
      if (!event.key || /^newone\.layout\.(theme|priceScheme|density|grid|crosshair|startup|defaultPeriod|rememberRail|rail|completed|task|marketAlerts|connection)$/.test(event.key)) {
        const prefs = readPreferences()
        if (!prefs.rememberRail) prefs.railCollapsed = usePreferencesStore.getState().railCollapsed
        usePreferencesStore.setState(prefs)
      }
      if (!event.key?.startsWith('newone.layout.')) sync()
    }
    function onPageHide(event: PageTransitionEvent) {
      useWorkflow.getState().pageHide(event.persisted)
    }
    window.addEventListener('storage', onStorage)
    window.addEventListener('pagehide', onPageHide)
    return () => {
      window.removeEventListener('storage', onStorage)
      window.removeEventListener('pagehide', onPageHide)
    }
  }, [sync])
  return (
    <div className={'workspace' + (!narrow && railCollapsed ? ' compact' : '')}>
      {(!narrow || menu) && <Sidebar menu={narrow} close={() => setMenu(false)} />}
      <ToastRegion />
      <div className="workspace-body">
        <Toolbar theme={resolved} narrow={narrow} expanded={narrow ? menu : !railCollapsed}
          toggle={() => narrow ? setMenu(!menu) : setRailCollapsed(!railCollapsed)} />
        <main key={pathname}>
          <div className="workspace-content">
            {transient && <p className="local-warning" role="alert">本机偏好保存失败，更改仅本次会话有效。</p>}
            {temporary && <p className="local-warning" role="alert">本机工作台存储不可用或记录损坏，收藏、最近访问和通知变更仅本次有效。</p>}
            <ResearchStatus />
            <ResearchRoutes />
          </div>
        </main>
      </div>
      {editor && <Suspense fallback={<div className="workspace-toast" role="status">正在打开配置…</div>}>
        <ConfigDrawer key={editor.id} editor={editor} />
      </Suspense>}
    </div>
  )
}
