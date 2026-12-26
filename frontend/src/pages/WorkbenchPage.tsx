import { Link } from 'react-router-dom'

import SectionArt from '@/components/SectionArt'
import { sections } from '@/routes/navigation'

export default function WorkbenchPage() {
  return (
    <>
      <title>工作台 · newone</title>
      <h1>工作台</h1>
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
        当前可浏览各研究页面，业务数据和回测功能尚未接入。
      </p>
    </>
  )
}
