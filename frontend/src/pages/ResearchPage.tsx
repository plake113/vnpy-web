import { Link } from 'react-router-dom'

import SectionArt from '@/components/SectionArt'
import type { ResearchPageInfo } from '@/routes/navigation'

export default function ResearchPage({ page }: { page: Exclude<ResearchPageInfo, { path: '/backtests' }> }) {
  return (
    <>
      <title>{page.name + ' · newone'}</title>
      <h1>{page.name}</h1>
      <section className="page-scope">
        <SectionArt path={page.path} />
        <h2>{page.summary}</h2>
        <p>{page.unavailable}</p>
        <Link className="return-link" to="/">
          <svg className="icon" aria-hidden="true" viewBox="0 0 24 24">
            <path d="M21 12H3m6-6-6 6 6 6" />
          </svg>
          返回工作台
        </Link>
      </section>
    </>
  )
}
