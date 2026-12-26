import { Link, Route, Routes } from 'react-router-dom'

import ResearchPage from '@/pages/ResearchPage'
import WorkbenchPage from '@/pages/WorkbenchPage'
import { sections } from './navigation'

export default function ResearchRoutes() {
  return (
    <Routes>
      <Route path="/" element={<WorkbenchPage />} />
      {sections.map(({ pages }) =>
        pages.map((page) => (
          <Route key={page.path} path={page.path} element={<ResearchPage page={page} />} />
        )),
      )}
      <Route
        path="*"
        element={
          <>
            <title>页面未找到 · newone</title>
            <h1>页面未找到</h1>
            <Link className="return-link" to="/">返回工作台</Link>
          </>
        }
      />
    </Routes>
  )
}
