import { Link, useLocation, useSearchParams } from 'react-router-dom'

import { getComparison } from '@/api/backtests'
import { QueryState, ReturnLink } from '@/components/BacktestShared'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { reportPath } from '@/utils/backtests'

const labels = {
  comparable: '运行条件可比',
  conditions_differ: '运行条件不同',
  insufficient_information: '记录不足，无法确认可比性',
}

function ComparisonSummary({ query }: { query: string }) {
  const { state } = useLocation()
  const { data, ...request } = useBacktestQuery(getComparison, query)
  if (!data) return <QueryState name="报告对比" {...request} />
  return (
    <>
      <div className="bt-notice">
        <h2>{labels[data.status]}</h2>
        {data.reasons.map(reason => <p key={reason}>{reason}</p>)}
      </div>
      <div className="bt-scroll">
        <table>
          <thead><tr><th>顺序</th><th>策略 / 版本</th><th>运行标识</th><th>操作</th></tr></thead>
          <tbody>
            {[data.base, data.candidate].map((side, index) =>
              <tr key={side.run_id}>
                <td>{index ? 'B · 候选' : 'A · 基准'}</td>
                <td>{side.strategy_id} · {side.strategy_version}</td>
                <td><code>{side.run_id}</code></td>
                <td><Link className="bt-link" to={reportPath(side.run_id)} state={state}>查看报告</Link></td>
              </tr>)}
          </tbody>
        </table>
      </div>
      <p className="bt-muted">当前显示服务端核对的运行身份和可比性。指标差值、曲线与执行差异尚未接入。</p>
    </>
  )
}

export default function BacktestComparePage() {
  const [params] = useSearchParams()
  const base = params.get('base_run_id')
  const candidate = params.get('candidate_run_id')
  return (
    <div className="bt">
      <title>报告对比 · newone</title>
      <ReturnLink />
      <h1>报告对比</h1>
      {base && candidate && base !== candidate
        ? <ComparisonSummary query={new URLSearchParams({ base_run_id: base, candidate_run_id: candidate }).toString()} />
        : <p role="alert">请返回回测中心，按 A、B 顺序选择两份不同的报告。</p>}
    </div>
  )
}
