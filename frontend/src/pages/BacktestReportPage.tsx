import { useEffect } from 'react'
import { useWorkbench } from '@/stores/workbenchStore'
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom'

import { getReport } from '@/api/backtests'
import { Facts, Favorite, Figure, QueryState, ReturnLink } from '@/components/BacktestShared'
import { OpenConfig, CopyButton } from '@/components/ResearchActions'
import { ReportEquity, RunLedger } from '@/components/RunLedger'
import { fromReport } from '@/utils/configuration'
import { metricFormat, trend } from '@/utils/financial'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import type { Report } from '@/types/backtest'
import { sessionDate, timestamp } from '@/utils/backtests'

const sections = {
  overview: '总览', performance: '绩效分析', trades: '交易复盘', configuration: '运行配置',
}

const metrics = [
  ['nav_total_return', '总收益率', 'return'],
  ['max_asset_drawdown_pct', '最大资产回撤率', 'ratio'],
  ['sharpe', '夏普比率', 'ratio'],
  ['win_rate', '胜率', 'ratio'],
  ['payoff_ratio', '盈亏比', 'ratio'],
  ['trade_count', '平仓交易数', 'count'],
] as const

function Overview({ report }: { report: Report }) {
  const { values, unavailable, metric_units, short_sample } = report.metrics
  return (
    <>
      <dl className="bt-metrics">
        {metrics.map(([key, label, unit]) => {
          const value = values[key]
          const recorded = typeof value === 'string' || typeof value === 'number'
          const hasUnit = metric_units?.[key] === unit
          const reason = unavailable[key] ?? (recorded ? '单位未记录或不匹配，显示原值' : '未记录')
          return (
            <div key={key}>
              <dt>{label}</dt>
              <dd>{recorded ? hasUnit
                ? <Figure value={value} format={metricFormat(key)} signed={unit === 'return'} unit={unit === 'count' ? ' 笔' : ''} />
                : value : '—'}</dd>
              {(!recorded || !hasUnit) && <small>{unavailable[key] ? '无定义 · ' : ''}{reason}</small>}
            </div>
          )
        })}
      </dl>
      {short_sample?.is_short_sample && <p className="bt-notice">短样本 · {short_sample.reason}</p>}
      {!short_sample && <p className="bt-notice">未记录短样本标记。</p>}
      <ReportEquity id={report.run_id} currency={report.currency} />
      <h2>运行摘要</h2>
      <Facts rows={[
        ['运行创建时间（北京）', timestamp(report.created_at)],
        ['申请区间', report.requested_date_range.start_date + ' 至 ' + report.requested_date_range.end_date],
        ['初始资金', <Figure value={report.initial_capital} format="amount" />], ['币种', report.currency],
        ['结果包版本', 'v' + report.schema_version], ['指标公式版本', report.formula_version],
      ]} />
      <p className="bt-muted">总收益率与最大资产回撤率按盯市净值统计。胜率、盈亏比和平仓交易数仅使用已平仓交易。指标取自已发布结果包。</p>
    </>
  )
}

function MonthlyReturns({ report }: { report: Report }) {
  const { monthly_returns: months, monthly_return_units: units } = report.metrics
  if (!months?.length) return <p className="bt-empty">结果包未记录可展示的月度收益。</p>
  const byMonth = new Map(months.map(row => [row.month, row]))
  const years = [...new Set(months.map(row => row.month.slice(0, 4)))]
  const columns = Array.from({ length: 12 }, (_, i) => String(i + 1).padStart(2, '0'))
  const percent = units?.month_return === 'return'
  return <>
    <h2>月度收益</h2>
    <p className="bt-muted">按结果包记录的交易所本地月份展示。空格表示没有观测，零值按原值展示。</p>
    {!percent && <p className="bt-notice">月收益单位未记录或不匹配，仅显示原值。</p>}
    <div className="bt-scroll monthly">
      <table aria-label="月度收益">
        <thead><tr><th>年</th>{columns.map(m => <th key={m}>{Number(m)} 月</th>)}</tr></thead>
        <tbody>{years.map(y => <tr key={y}><th scope="row">{y}</th>{columns.map(m => {
          const row = byMonth.get(y + '-' + m)
          if (!row) return <td key={m} aria-label="未观测" title="未观测" />
          const value = row.month_return
          return <td key={m} data-trend={percent ? trend(value) : undefined}>
            {value == null ? <span title={row.unavailable.month_return}>— 无定义</span>
              : percent ? <Figure value={value} format="percent" signed /> : value}
          </td>
        })}</tr>)}</tbody>
      </table>
    </div>
    {months.map(row => row.month_return == null &&
      <p key={row.month} className="bt-muted">{row.month} · {row.unavailable.month_return || '未记录原因'}</p>)}
    <p className="bt-muted">仅展示已发布的月收益。交易质量、利润来源和按月下钻尚未接入。</p>
  </>
}

function Configuration({ report }: { report: Report }) {
  const { strategy, instrument_spec: spec, attribution, market_data } = report
  const params = strategy.parameters === null ? strategy.parameters_unavailable_reason ?? '未记录'
    : Object.entries(strategy.parameters).map(([key, value]) => key + ' = ' + value).join('，') || '无专属参数'
  return (
    <>
      <h2>策略与账户</h2>
      <Facts rows={[
        ['申请区间', report.requested_date_range.start_date + ' 至 ' + report.requested_date_range.end_date],
        ['实际区间', sessionDate(report.actual_sessions.first_session) + ' 至 ' + sessionDate(report.actual_sessions.last_session)],
        ['直接复跑来源', '结果包未记录'],
        ['策略标识', strategy.id], ['版本', strategy.version], ['生效参数', params],
        ['回看窗口', report.lookback_bars], ['初始资金', <Figure value={report.initial_capital} format="amount" />], ['币种', report.currency],
        ['年化无风险利率（小数）', report.risk_free_rate_annual],
        ['引擎', report.engine.id + ' · ' + report.engine.version],
      ]} />
      <h2>实际交易规格与行情</h2>
      <p className="bt-muted">结果包记录实际生效值，原提交请求请在对应任务详情中核对。</p>
      <Facts rows={[
        ['最小交易单位', spec?.min_trade_unit], ['最小价格变动', spec?.price_tick],
        ['每单位费用', spec?.fee_per_unit], ['每单位滑点', spec?.slippage],
        ['规格来源', spec?.sources && Object.entries(spec.sources).map(([key, value]) => key + ' · ' + (value ?? '未记录')).join('，')],
        ['行情来源', attribution.sources?.join('、') || attribution.unavailable_reason],
        ['行情快照', market_data?.snapshot_id],
      ]} />
      {!!report.unrecorded_fields.length && <p className="bt-notice">旧包未记录字段　{report.unrecorded_fields.join('、')}</p>}
    </>
  )
}

export function ReportContent({ report }: { report: Report }) {
  const [params] = useSearchParams()
  const { state } = useLocation()
  const section = params.get('section') ?? 'overview'
  const { strategy, actual_sessions: sessions } = report
  return (
    <>
      <header className="bt-sticky">
        <div className="bt-heading">
          <ReturnLink />
          <div className="bt-actions">
            <Link className="bt-link" to={'/strategies?' + new URLSearchParams({
              strategy_id: strategy.id, strategy_version: strategy.version, tab: 'history',
            })}>此版本历史</Link>
            <Favorite id={report.run_id} />
            <CopyButton text={() => report.run_id} label="复制运行标识" />
            <OpenConfig origin="报告复跑" values={fromReport(report)}
              note={report.strategy.parameters == null || report.unrecorded_fields.length
                ? '历史包有未记录项，请核对并显式补齐。' : '沿用已记录的实际规格，价格变动以显式值带入。'}>
              修改并复跑
            </OpenConfig>
          </div>
        </div>
        <div className="bt-heading">
          <h1>{strategy.id} <span>版本 {strategy.version}</span></h1>
          <code>运行 {report.run_id}</code>
        </div>
        <p>{report.instrument_key}　日线　实际会话 {sessionDate(sessions.first_session)} 至 {sessionDate(sessions.last_session)} · {sessions.session_count} 日</p>
        <nav className="bt-tabs" aria-label="报告分析">
          {Object.entries(sections).map(([key, label]) =>
            <Link key={key} to={'?' + new URLSearchParams({ ...Object.fromEntries(params), section: key })} state={state}
              aria-current={section === key ? 'location' : undefined}>{label}</Link>)}
        </nav>
      </header>
      <section className="bt-section">
        {section === 'configuration' ? <Configuration report={report} />
          : section === 'trades' ? <RunLedger id={report.run_id} currency={report.currency} />
          : section === 'performance' ? <MonthlyReturns report={report} />
          : <Overview report={report} />}
      </section>
    </>
  )
}

export default function BacktestReportPage() {
  const { runId = '' } = useParams()
  const { data, ...state } = useBacktestQuery(getReport, runId)
  const { search } = useLocation()
  useEffect(() => {
    if (!data) return
    const params = new URLSearchParams(search)
    for (const key of [...params.keys()]) {
      if (!['section', 'ledger', 'date', 'lot', 'seq'].includes(key)) params.delete(key)
    }
    useWorkbench.getState().visit({ kind: 'report', id: data.run_id, search: params.toString() })
  }, [data, search])
  return (
    <div className="bt">
      <title>{'回测报告 · ' + runId + ' · newone'}</title>
      {data ? <ReportContent report={data} /> : <>
        <ReturnLink />
        <h1>回测报告</h1>
        <code>运行 {runId}</code>
        <QueryState name="回测报告" {...state} />
      </>}
    </div>
  )
}
