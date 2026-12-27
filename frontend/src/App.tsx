import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { useLocation } from 'react-router-dom'

import Sidebar from '@/components/Sidebar'
import ConfigDrawer from '@/components/ConfigDrawer'
import { CopyButton, ResearchStatus } from '@/components/ResearchActions'
import { useWorkflow } from '@/stores/workflowStore'
import ResearchRoutes from '@/routes'
import { useAppStore } from '@/stores/appStore'
import '@/styles/workspace.css'
import '@/styles/backtests.css'
import '@/styles/research.css'

const beijingTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

function WorkspaceClock() {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const untilNextMinute = 60_000 - (Date.now() % 60_000)
    const timer = window.setTimeout(() => setNow(new Date()), untilNextMinute)
    return () => window.clearTimeout(timer)
  }, [now])

  return (
    <time dateTime={now.toISOString()}>
      <svg className="icon" aria-hidden="true" viewBox="0 0 24 24">
        <circle cx="12" cy="12" r="9" />
        <path d="M12 7v5l3 2" />
      </svg>
      北京时间 {beijingTime.format(now)}
    </time>
  )
}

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
    <div className="workspace-toast" role="status">
      {toast.message}
      <button aria-label="关闭提示" onClick={() => dismiss(toast.id)}>×</button>
    </div>,
    Array.from(document.querySelectorAll('dialog[open]')).at(-1) ?? document.body,
  )
}

export default function App() {
  const { pathname } = useLocation()
  const editor = useWorkflow(s => s.editor)
  const sync = useWorkflow(s => s.sync)
  useEffect(() => {
    sync()
    window.addEventListener('storage', sync)
    return () => window.removeEventListener('storage', sync)
  }, [sync])
  return (
    <div className="workspace">
      <Sidebar />
      <ToastRegion />
      {editor && <ConfigDrawer key={editor.id} editor={editor} />}
      <div className="workspace-body">
        <header className="workspace-bar">
          <span>
            <svg className="icon" aria-hidden="true" viewBox="0 0 24 24">
              <path d="m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5" />
            </svg>
            量化研究工作区
          </span>
          <div className="bt-actions">
            <CopyButton label="复制地址" text={() => window.location.href} />
            <WorkspaceClock />
          </div>
        </header>
        <main key={pathname}>
          <div className="workspace-content">
            <ResearchStatus />
            <ResearchRoutes />
          </div>
        </main>
      </div>
    </div>
  )
}
