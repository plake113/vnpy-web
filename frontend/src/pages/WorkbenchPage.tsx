import { useEffect } from 'react'
import { Link } from 'react-router-dom'

import SectionArt from '@/components/SectionArt'
import { OpenConfig } from '@/components/ResearchActions'
import { QueryState } from '@/components/BacktestShared'
import { fetchHealth } from '@/api/health'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { useAppStore } from '@/stores/appStore'
import { sections } from '@/routes/navigation'

export default function WorkbenchPage() {
  const { error, retry } = useBacktestQuery(fetchHealth, 'health')
  const push = useAppStore(s => s.pushToast)
  useEffect(() => {
    if (error) push('无法确认后端状态，可展开故障详情重试。', 'error')
  }, [error, push])
  return (
    <>
      <title>工作台 · newone</title>
      <div className="bt-heading"><h1>工作台</h1><OpenConfig origin="工作台">新建回测</OpenConfig></div>
      {error && <details className="bt bt-notice">
        <summary>无法确认后端状态 · 查看故障详情</summary>
        <QueryState name="服务状态" error={error} retry={retry} />
      </details>}
      {sections.map(({ label, pages }) => (
        <section className="entry-section" key={label}>
          <h2>{label}</h2>
          <div className="entry-list">
            {pages.map(({ name, path, summary }) => (
              <Link className="entry" key={path} to={path}>
                <div>
                  <h3>{name}</h3>
                  <p>{summary}</p>
                  <svg className="icon" aria-hidden="true" viewBox="0 0 24 24">
                    <path d="M3 12h18m-6-6 6 6-6 6" />
                  </svg>
                </div>
                <SectionArt path={path} />
              </Link>
            ))}
          </div>
        </section>
      ))}
      <p className="scope-note">
        <svg className="icon" aria-hidden="true" viewBox="0 0 24 24">
          <circle cx="12" cy="12" r="9" />
          <path d="M12 11v5m0-9v.5" />
        </svg>
        日线回测需预检并确认后才会提交。行情按历史收盘时刻展示，批次质量明细尚未接入。
      </p>
    </>
  )
}
