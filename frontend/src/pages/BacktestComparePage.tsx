import { useEffect, useRef } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'

import { getComparison, getDaily } from '@/api/backtests'
import { Figure, QueryState, ReturnLink } from '@/components/BacktestShared'
import EquityChart from '@/components/EquityChart'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import type { Comparison } from '@/types/backtest'
import { reportPath, sessionDate } from '@/utils/backtests'
import { metricFormat } from '@/utils/financial'

const labels = {
  comparable: '运行条件可比',
  conditions_differ: '运行条件不同',
  insufficient_information: '记录不足，无法确认可比性',
}

// 浏览器后退会恢复来源历史项的 key，页面内“返回对比”则显式携带定位信息。
let executionOrigin: string | undefined

function raw(value: unknown) {
  if (value == null) return '未记录'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}

type Item = Comparison['metrics']['items'][number]

function original(metric: string, side: Item['a']) {
  if (side.status !== 'defined' || side.value == null) {
    return <span className="absent">— {side.status === 'undefined' ? '无定义 · ' : ''}{side.reason || '未记录'}</span>
  }
  return <Figure value={side.value} format={metricFormat(metric)} signed={metric === 'nav_total_return'}
    unit={metric === 'trade_count' ? ' 笔' : ''} />
}

function delta(status: Comparison['status'], item: Item) {
  if (status !== 'comparable' || item.difference_status !== 'computed' || item.difference == null
    || item.a.status !== 'defined' || item.b.status !== 'defined') {
    return '— ' + (item.difference_reason || item.a.reason || item.b.reason || labels[status])
  }
  return <Figure value={item.difference} signed directional={item.metric === 'nav_total_return'}
    format={item.difference_unit === 'percentage_point' ? 'points' : metricFormat(item.metric)}
    unit={item.metric === 'trade_count' ? ' 笔' : ''} />
}

export function ComparisonDetails({ data }: { data: Comparison }) {
  const { state, search, key } = useLocation()
  const [params] = useSearchParams()
  const { base, candidate, strategy, metrics, executions } = data
  const a = useBacktestQuery(getDaily, base.run_id)
  const b = useBacktestQuery(getDaily, candidate.run_id)
  const diff = executions.first_difference
  const target = useRef<HTMLElement>(null)
  const focus = params.get('focus')
  const ready = !!(a.data || a.error) && !!(b.data || b.error)
  useEffect(() => {
    if (ready && (focus === 'execution' || key === executionOrigin)) {
      target.current?.scrollIntoView({ block: 'center' })
      executionOrigin = undefined
    }
  }, [focus, ready, key])
  const swapped = new URLSearchParams(params)
  swapped.set('base_run_id', candidate.run_id)
  swapped.set('candidate_run_id', base.run_id)
  const list = new URLSearchParams(state?.listSearch)
  list.delete('pick')
  list.append('pick', candidate.run_id)
  list.append('pick', base.run_id)
  const back = new URLSearchParams(params)
  back.set('focus', 'execution')
  const conditions = [strategy.strategy_id, strategy.strategy_version, strategy.parameters, ...data.conditions]
  return (
    <>
      <div className="bt-notice">
        <div className="bt-heading">
          <h2>{labels[data.status]}{strategy.single_parameter_control && ' · 单参数变化'}</h2>
          <Link className="bt-button" to={'?' + swapped} state={{ ...state, listSearch: '?' + list }}>交换 A/B</Link>
        </div>
        {data.reasons.map(reason => <p key={reason}>{reason}</p>)}
        {strategy.parameter_changes.map(change => <p key={change.name}>
          {change.name}　{raw(change.a_value)} → {raw(change.b_value)}
        </p>)}
      </div>
      <div className="bt-scroll">
        <table>
          <thead><tr><th>顺序</th><th>策略 / 版本</th><th>运行标识</th><th>操作</th></tr></thead>
          <tbody>
            {[base, candidate].map((side, index) =>
              <tr key={side.run_id}>
                <td>{index ? 'B · 候选' : 'A · 基准'}</td>
                <td>{side.strategy_id} · {side.strategy_version}</td>
                <td><code>{side.run_id}</code></td>
                <td><Link className="bt-link" to={reportPath(side.run_id)}
                  state={{ ...state, comparison: search }}>查看报告</Link></td>
              </tr>)}
          </tbody>
        </table>
      </div>
      <details className="compare-fields">
        <summary>核对策略、费用、窗口与行情快照（{conditions.length} 项）</summary>
        <div className="bt-scroll">
          <table>
            <thead><tr><th>条件</th><th>A</th><th>B</th><th>核对结果</th></tr></thead>
            <tbody>{conditions.map(c => <tr key={c.field}>
              <td>{c.label}</td><td>{raw(c.a_value)}</td><td>{raw(c.b_value)}</td>
              <td>{c.reason ?? ({ same: '相同', different: '不同', missing: '缺失' })[c.status]}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </details>
      <h2>核心指标</h2>
      {[metrics.base_short_sample, metrics.candidate_short_sample].map((sample, i) =>
        sample.is_short_sample !== false && <p key={i} className="bt-muted">
          {i ? 'B' : 'A'} · {sample.is_short_sample ? '短样本' : '未记录短样本标记'}
        </p>)}
      <div className="bt-scroll">
        <table className="comparison-values">
          <thead><tr><th>指标</th><th>A · 基准</th><th>B · 候选</th><th>B − A</th></tr></thead>
          <tbody>{metrics.items.map(item => <tr key={item.metric}>
            <td>{item.label}</td><td>{original(item.metric, item.a)}</td>
            <td>{original(item.metric, item.b)}</td><td>{delta(data.status, item)}</td>
          </tr>)}</tbody>
        </table>
      </div>
      {a.data && b.data ? <EquityChart a={a.data} b={b.data} /> : <>
        {!a.data && <QueryState name="A 逐日权益" {...a} />}
        {!b.data && <QueryState name="B 逐日权益" {...b} />}
      </>}
      <section className="bt-panel compare-events" ref={target}>
        <h2>首次执行差异</h2>
        {diff ? <>
          <p>{sessionDate(diff.session_ts)}　{({ a_missing: 'A 缺少该记录', b_missing: 'B 缺少该记录',
            field_change: '事件字段不同' })[diff.difference_kind]}</p>
          {diff.field_differences.map(field =>
            <p key={field.field}>{field.label}　{raw(field.a_value)} → {raw(field.b_value)}</p>)}
          <div className="bt-actions">
            {[diff.a_event, diff.b_event].map((event, i) => event &&
              <Link key={i} className="bt-button" onClick={() => { executionOrigin = key }}
                to={reportPath((i ? candidate : base).run_id) + '?' + new URLSearchParams({
                  section: 'trades', ledger: 'executions', date: sessionDate(event.session_ts), seq: String(event.seq),
                })} state={{ ...state, comparison: '?' + back }}>
                定位 {i ? 'B' : 'A'} 执行 #{event.seq} · {event.kind}
              </Link>)}
          </div>
        </> : <p>{executions.status === 'identical' && data.status !== 'insufficient_information'
          ? '两侧执行账本未发现差异。' : '记录不足，无法确认执行是否相同。'}</p>}
        <small>按账本会话与执行序号定位，执行时间不能说明信号产生时间。</small>
      </section>
    </>
  )
}

function ComparisonSummary({ query }: { query: string }) {
  const { data, ...request } = useBacktestQuery(getComparison, query)
  return data ? <ComparisonDetails data={data} /> : <QueryState name="报告对比" {...request} />
}

export default function BacktestComparePage() {
  const [params] = useSearchParams()
  const base = params.get('base_run_id')
  const candidate = params.get('candidate_run_id')
  return (
    <div className="bt">
      <title>{'报告对比' + (base && candidate ? ' · A ' + base + ' / B ' + candidate : '') + ' · newone'}</title>
      <ReturnLink />
      <h1>报告对比</h1>
      {base && candidate && base !== candidate
        ? <ComparisonSummary query={new URLSearchParams({ base_run_id: base, candidate_run_id: candidate }).toString()} />
        : <p role="alert">请返回回测中心，按 A、B 顺序选择两份不同的报告。</p>}
    </div>
  )
}
