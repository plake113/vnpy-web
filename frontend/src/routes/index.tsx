import { Link, Route, Routes } from 'react-router-dom'

import BacktestComparePage from '@/pages/BacktestComparePage'
import BacktestReportPage from '@/pages/BacktestReportPage'
import BacktestsPage from '@/pages/BacktestsPage'
import MarketPage from '@/pages/MarketPage'
import ResearchPage from '@/pages/ResearchPage'
import StrategiesPage from '@/pages/StrategiesPage'
import WorkbenchPage from '@/pages/WorkbenchPage'
import { backtestRoutes, sections } from './navigation'

export default function ResearchRoutes() {
  return (
    <Routes>
      <Route path="/" element={<WorkbenchPage />} />
      {sections.map(({ pages }) =>
        pages.map((page) => (
          <Route key={page.path} path={page.path} element={
            page.path === '/backtests' ? <BacktestsPage />
              : page.path === '/strategies' ? <StrategiesPage /> : page.path === '/market' ? <MarketPage /> : <ResearchPage page={page} />
          } />
        )),
      )}
      <Route path={backtestRoutes.report} element={<BacktestReportPage />} />
      <Route path={backtestRoutes.compare} element={<BacktestComparePage />} />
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
