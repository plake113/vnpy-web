import { lazy, Suspense } from 'react'
import { Link, Route, Routes } from 'react-router-dom'

import BacktestComparePage from '@/pages/BacktestComparePage'
import MarketPage from '@/pages/MarketPage'
import ResearchPage from '@/pages/ResearchPage'
import StrategiesPage from '@/pages/StrategiesPage'
import WorkbenchPage from '@/pages/WorkbenchPage'
import { backtestRoutes, sections } from './navigation'

const BacktestsPage = lazy(() => import('@/pages/BacktestsPage'))
const BacktestReportPage = lazy(() => import('@/pages/BacktestReportPage'))

export default function ResearchRoutes() {
  return (
    <Routes>
      <Route path="/" element={<WorkbenchPage />} />
      {sections.map(({ pages }) =>
        pages.map((page) => (
          <Route key={page.path} path={page.path} element={
            page.path === '/backtests' ? <Suspense fallback={<p role="status">正在打开回测中心…</p>}><BacktestsPage /></Suspense>
              : page.path === '/strategies' ? <StrategiesPage /> : page.path === '/market' ? <MarketPage /> : <ResearchPage page={page} />
          } />
        )),
      )}
      <Route path={backtestRoutes.report} element={
        <Suspense fallback={<p role="status">正在打开回测报告…</p>}><BacktestReportPage /></Suspense>
      } />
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
