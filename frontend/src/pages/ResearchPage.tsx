import { lazy, Suspense, useState } from 'react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { getInventory, type InventoryRow } from '@/api/market'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { Figure, QueryState } from '@/components/BacktestShared'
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
    <Link className="bt-link" to="?tab=quality">检查单标的历史覆盖 →</Link>
  </section>
}

function Overview() {
  const { data, ...state } = useBacktestQuery(getInventory, '')
  return data ? <Inventory {...data} /> : <QueryState name="行情概览" {...state} />
}

export default function ResearchPage({ page }: { page: Extract<ResearchPageInfo, { path: '/data' }> }) {
  const [params] = useSearchParams()
  const { state } = useLocation()
  const tab = params.get('tab') ?? (params.has('instrument_key') ? 'quality' : 'overview')
  const [selection, setSelection] = useState({
    instrument_key: params.get('instrument_key') ?? '', start_date: params.get('start_date') ?? '',
    end_date: params.get('end_date') ?? '', interval: params.get('interval') === '1m' ? '1m' : 'd',
  })
  const { interval, ...dates } = selection
  const [query, check] = useState(params.has('source') || state?.market ? coverageQuery(selection) : '')
  const [attempt, retry] = useState(0)
  function update(field: string, value: string) {
    setSelection({ ...selection, [field]: value, ...(field === 'instrument_key' && { start_date: '', end_date: '' }) })
    check('')
  }
  return <div className="bt research">
    <title>{page.name + ' · newone'}</title><h1>{page.name}</h1>
    <nav className="bt-tabs" aria-label="数据页">
      {Object.entries(tabs).map(([key, label]) => {
        const next = new URLSearchParams(params)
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
          <button className="bt-button" disabled={!coverageQuery(selection)} onClick={() => { check(coverageQuery(selection)); retry(attempt + 1) }}>检查数据</button>
          <Link className="bt-link" to={'/market?' + (state?.market || new URLSearchParams(selection))}>
            返回行情
          </Link>
          <OpenConfig origin={page.name} values={dates}
            note={interval === '1m' ? '仅带入标的和交易日期，回测使用日线。' : undefined}>配置日线回测</OpenConfig>
        </div>
        {selection.start_date > selection.end_date && selection.end_date && <p role="alert">结束日期不能早于开始日期。</p>}
        {query && <Suspense fallback={<p>正在打开核查…</p>}><CheckResult key={query + ':' + attempt} selection={selection} source={params.has('source')} initialDay={!attempt ? params.get('day') ?? undefined : undefined} /></Suspense>}
      </div>
    </details> : tab === 'instruments' ? <Suspense fallback={<p>正在打开标的目录…</p>}><InstrumentCatalog /></Suspense> : tab === 'maintenance'
      ? <section className="inventory"><h2>数据维护</h2>
        <p>这里只读展示已提交的导入批次，补采、导入与合并仍通过命令行完成。</p>
        <Suspense fallback={<p>正在读取批次…</p>}><Maintenance /></Suspense>
        <Link className="bt-link" to="?tab=overview">返回全库概览</Link></section>
      : <Overview />}
  </div>
}
