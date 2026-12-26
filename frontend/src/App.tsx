import { useEffect, useState } from 'react'
import { useLocation } from 'react-router-dom'

import Sidebar from '@/components/Sidebar'
import ResearchRoutes from '@/routes'
import '@/styles/workspace.css'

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

export default function App() {
  const { pathname } = useLocation()
  return (
    <div className="workspace">
      <Sidebar />
      <div className="workspace-body">
        <header className="workspace-bar">
          <span>
            <svg className="icon" aria-hidden="true" viewBox="0 0 24 24">
              <path d="m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5" />
            </svg>
            量化研究工作区
          </span>
          <WorkspaceClock />
        </header>
        <main key={pathname}>
          <div className="workspace-content">
            <ResearchRoutes />
          </div>
        </main>
      </div>
    </div>
  )
}
