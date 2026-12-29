import { Link, useSearchParams } from 'react-router-dom'
import { getReport, getReports } from '@/api/backtests'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import type { ReportSummary } from '@/types/backtest'
import type { Strategy } from '@/types/workflow'
import { reportPath, timestamp } from '@/utils/backtests'
import { fromReport } from '@/utils/configuration'
import { ApiError } from '@/utils/errors'
import { QueryState } from './BacktestShared'
import { useReportPicker } from './ReportPicker'
import { OpenConfig } from './ResearchActions'
import { SummaryFigures } from './RunPreview'

export async function readHistory(filters: string, signal: AbortSignal) {
  const params = new URLSearchParams(filters)
  const page = await getReports(filters, signal)
  if (page.page !== Number(params.get('page')) || page.items.some(({ strategy }) =>
    strategy.id !== params.get('strategy_id') || strategy.version !== params.get('strategy_version'))) {
    throw new ApiError({ code: 'IDENTITY_MISMATCH', message: '报告与策略版本或页码不符' })
  }
  return page
}

// 列表只有期末净值等摘要，参数与两项指标仅查当前可见报告的已发布详情。
function Details({ item }: { item: ReportSummary }) {
  const { data, ...query } = useBacktestQuery(getReport, item.run_id)
  if (!data) return <QueryState name="报告详情" {...query} />
  const { strategy } = data
  if (strategy.id !== item.strategy.id || strategy.version !== item.strategy.version
    || data.instrument_key !== item.instrument_key) return <p role="alert">报告详情与列表不符，请重新查询。</p>
  return <>
    <small>参数　{strategy.parameters == null ? '未记录' :
      Object.entries(strategy.parameters).map(([k, v]) => k + ' = ' + v).join('，') || '无专属参数'}</small>
    <div className="bt-heading">
      <SummaryFigures report={data} />
      <OpenConfig className="bt-link" origin="报告复跑" values={fromReport(data)}
        note="仅带入已记录的运行配置，请核对交易规格并补齐未记录项。">修改并复跑</OpenConfig>
    </div>
  </>
}

export default function StrategyHistory({ strategy }: {
  strategy: Pick<Strategy, 'strategy_id' | 'strategy_version'>
}) {
  const [params, setParams] = useSearchParams()
  const { controls, checkbox, returnState } = useReportPicker()
  const all = params.get('all') === '1'
  const { strategy_id, strategy_version } = strategy
  const page = all && /^[1-9]\d*$/.test(params.get('page') ?? '') ? params.get('page')! : '1'
  const filters = new URLSearchParams({ strategy_id, strategy_version, page })
  const { data, ...query } = useBacktestQuery(readHistory, filters.toString())
  const tasks = new URLSearchParams({ tab: 'tasks', strategy_id })
  function go(number?: number) {
    const next = new URLSearchParams(params)
    if (number) next.set('all', '1')
    else next.delete('all')
    if (number && number > 1) next.set('page', String(number))
    else next.delete('page')
    setParams(next, { replace: true })
  }
  return <>
    <div className="bt-heading">
      <h2>{all ? '全部报告' : '最近五份报告'}{data && ' · 共 ' + data.total + ' 份'}</h2>
      <div className="bt-actions">
        <button className="bt-link" onClick={() => go(all ? undefined : 1)}>{all ? '收起历史' : '展开全部历史'}</button>
        <button className="bt-link" onClick={query.retry}>刷新</button>
      </div>
    </div>
    <small>创建时间为北京时间。失败、中断与取消请查
      <Link className="bt-link" to={'/backtests?' + tasks}>该策略各版本的任务记录 →</Link>
    </small>
    {!data ? <QueryState name="版本历史" {...query} /> : !data.items.length ?
      <div className="bt-empty">{data.total
        ? <button className="bt-link" onClick={() => go(1)}>本页无记录，返回第一页</button>
        : '此版本暂无已发布报告。'}</div> : <>
      {controls}
      <div className="strategy-cards">
        {(all ? data.items : data.items.slice(0, 5)).map(item =>
          <article key={item.run_id} className="strategy-card">
            <div className="bt-heading">
              <div className="bt-actions">{checkbox(item.run_id)}<strong>{item.instrument_key}</strong></div>
              <Link className="bt-link" to={reportPath(item.run_id)} state={returnState}>查看报告</Link>
            </div>
            <small>{timestamp(item.created_at)} · {item.run_id}</small>
            <Details item={item} />
          </article>)}
      </div>
      {all && <footer className="bt-footer">
        <button className="bt-button" disabled={data.page <= 1} onClick={() => go(data.page - 1)}>上一页</button>
        {data.page} / {data.pages}
        <button className="bt-button" disabled={data.page >= data.pages} onClick={() => go(data.page + 1)}>下一页</button>
      </footer>}
    </>}
  </>
}
