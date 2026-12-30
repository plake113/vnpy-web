import { lazy, Suspense, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { getInventory, type InventoryRow } from '@/api/market'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { Figure, QueryState, RefreshStatus } from '@/components/BacktestShared'
import { timestamp } from '@/utils/backtests'
import { coverageQuery } from '@/components/DataCheck'
import { OpenConfig } from '@/components/ResearchActions'
import type { ResearchPageInfo } from '@/routes/navigation'

const InstrumentCatalog = lazy(() => import('@/components/InstrumentCatalog'))
const CheckResult = lazy(() => import('@/components/Inspection').then(m => ({ default: m.CheckResult })))
const Maintenance = lazy(() => import('@/components/Inspection').then(m => ({ default: m.Maintenance })))
const tabs = { overview: '概览', instruments: '标的管理', quality: '质量检查', maintenance: '数据维护' }

export function Inventory({ daily, bars }: { daily: InventoryRow | null; bars: InventoryRow[] }) {
  return <section className="inventory">
    <h2>全库行情覆盖</h2>
    <p>按北京时间显示首尾收盘时刻。全库覆盖不能证明单一标的在区间内连续。</p>
    {!daily && <p>暂无日线记录</p>}
    {!bars.length && <p>暂无分钟线记录</p>}
    {(daily || bars.length > 0) && <div className="bt-scroll">
      <table><thead><tr><th>周期</th><th className="bt-number">记录数（根）</th>
        <th>首次收盘</th><th>末次收盘</th></tr></thead>
        <tbody>{[...(daily ? [daily] : []), ...bars].map(row => <tr key={row.month}>
          <td>{row.month === 'd' ? '日线' : '1 分钟 · ' + row.month}</td>
          <td className="bt-number"><Figure value={row.rows} format="count" /></td>
          <td>{timestamp(row.first_ts)}</td><td>{timestamp(row.last_ts)}</td>
        </tr>)}</tbody>
      </table>
    </div>}
    <p>概览未提供标的数量、品种分布和存储占用，均待核实。已提交批次见数据维护。</p>
    {!daily && !bars.length && <p><Link className="bt-link" to="?tab=maintenance">查看数据维护与导入建议 →</Link></p>}
    <Link className="bt-link" to="?tab=quality">检查单标的历史覆盖 →</Link>
  </section>
}

function Overview() {
  const { data, ...state } = useBacktestQuery(getInventory, '', 'retain')
  return <>
    {data ? <><RefreshStatus name="行情概览" {...state} />
      {(!state.error || data.daily || data.bars.length > 0) && <Inventory {...data} />}</> : <QueryState name="行情概览" {...state} />}
    <div className="inventory"><Suspense fallback={<p>正在读取批次…</p>}><Maintenance recent /></Suspense></div>
  </>
}

export default function ResearchPage({ page }: { page: Extract<ResearchPageInfo, { path: '/data' }> }) {
  const { search } = useLocation()
  return <DataWorkspace key={search} name={page.name} />
}

function DataWorkspace({ name }: { name: string }) {
  const [params] = useSearchParams()
  const { state } = useLocation()
  const tab = params.get('tab') ?? (params.has('instrument_key') ? 'quality' : 'overview')
  const [selection, setSelection] = useState({
    instrument_key: params.get('instrument_key') ?? '', start_date: params.get('start_date') ?? '',
    end_date: params.get('end_date') ?? '', interval: params.get('interval') === '1m' ? '1m' : 'd',
  })
  const { interval, ...dates } = selection
  const [query, check] = useState(coverageQuery(selection))
  const [expired, expire] = useState('')
  const [attempt, retry] = useState(0)
  function update(field: string, value: string) {
    if (query) expire(selection.instrument_key + ' · ' + interval + ' · ' + dates.start_date + ' 至 ' + dates.end_date)
    setSelection({ ...selection, [field]: value })
    check('')
  }
  const scope = coverageQuery(selection) ? new URLSearchParams(selection).toString() : ''
  const returnPath = '?tab=quality&' + scope
  return <div className="bt research">
    <title>{name + ' · newone'}</title><h1>{name}</h1>
    <nav className="bt-tabs" aria-label="数据页">
      {Object.entries(tabs).map(([key, label]) => {
        const next = new URLSearchParams(scope)
        if (!expired && !attempt && params.has('source')) next.set('source', '1')
        if (!expired && !attempt && params.has('day')) next.set('day', params.get('day')!)
        next.set('tab', key)
        return <Link key={key} to={'?' + next} state={state} aria-current={tab === key ? 'location' : undefined}>{label}</Link>
      })}
    </nav>
    {tab === 'quality' ? <details className="bt-panel" open>
      <summary className="catalog-tools">检查历史覆盖</summary>
      <div className="strategy-body">
        <div className="research-fields">
          <label>标的代码（含 MIC）<input value={selection.instrument_key} onChange={e => update('instrument_key', e.target.value)} /></label>
          <label>研究周期<select value={interval} onChange={e => update('interval', e.target.value)}>
            <option value="d">日线</option><option value="1m">1 分钟</option>
          </select></label>
          <label>开始日期<input type="date" value={selection.start_date} onChange={e => update('start_date', e.target.value)} /></label>
          <label>结束日期<input type="date" value={selection.end_date} onChange={e => update('end_date', e.target.value)} /></label>
        </div>
        <div className="bt-actions">
          <button className="bt-button" disabled={!scope} onClick={() => { check(coverageQuery(selection)); expire(''); retry(attempt + 1) }}>检查数据</button>
          <Link className="bt-link" to={'/market?' + (state?.market || new URLSearchParams(selection))}>
            返回行情
          </Link>
          <OpenConfig origin={name} values={dates}
            note={interval === '1m' ? '仅带入标的和交易日期，回测使用日线。' : undefined}>配置日线回测</OpenConfig>
        </div>
        {selection.start_date > selection.end_date && selection.end_date && <p role="alert">结束日期不能早于开始日期。</p>}
        {expired && <p role="status">原检查已过期 · {expired}，请重新检查。</p>}
        {query && <>
          <Link className="bt-link" state={state} to={'?tab=maintenance&' + scope}>查看维护记录与处理建议 →</Link>
          <Suspense fallback={<p>正在打开核查…</p>}>
            <CheckResult key={query} revision={attempt} selection={selection} source={params.has('source')} initialDay={!attempt ? params.get('day') ?? undefined : undefined} />
          </Suspense>
        </>}
      </div>
    </details> : tab === 'instruments' ? <Suspense fallback={<p>正在打开标的目录…</p>}><InstrumentCatalog /></Suspense> : tab === 'maintenance'
      ? <section className="inventory"><h2>数据维护</h2>
        {scope && <Link className="bt-link" state={state} to={returnPath}>
          返回并重查 {selection.instrument_key} · {interval === 'd' ? '日线' : '1 分钟'} · {dates.start_date} 至 {dates.end_date} →
        </Link>}
        <Suspense fallback={<p>正在读取批次…</p>}><Maintenance /></Suspense>
        <Link className="bt-link" state={state} to={'?tab=overview&' + scope}>返回全库概览</Link></section>
      : <Overview />}
  </div>
}
