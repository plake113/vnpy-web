import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { getDirectory } from '@/api/market'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import type { Instrument, Period } from '@/types/market'
import { sessionDate, timestamp } from '@/utils/backtests'
import { emptyFilter, matching, periodLabel, selectRows } from '@/utils/market'
import { Facts, Figure, QueryState } from './BacktestShared'
import { CheckResult, Pager, RawBars } from './Inspection'
import { coverageQuery } from './DataCheck'
import { Modal } from './ResearchActions'

function Detail({ item, close }: { item: Instrument; close: () => void }) {
  const [period, set] = useState<Period>(item.coverage.some(c => c.interval === 'd') ? 'd' : '1m')
  const coverage = item.coverage.find(c => c.interval === period)
  const [selectedYear, changeYear] = useState('')
  const first = coverage ? sessionDate(coverage.first_ts) : ''
  const last = coverage ? sessionDate(coverage.last_ts) : ''
  const year = selectedYear || last.slice(0, 4)
  const years = coverage ? Array.from({ length: Number(last.slice(0, 4)) - Number(first.slice(0, 4)) + 1 },
    (_, i) => String(Number(last.slice(0, 4)) - i)) : []
  const selection = {
    instrument_key: item.instrument_key, interval: period,
    start_date: first > year + '-01-01' ? first : year + '-01-01', end_date: last < year + '-12-31' ? last : year + '-12-31'
  }
  const query = coverage && coverageQuery(selection)
  return <Modal title="标的详情" close={close} drawer>
    <div className="bt-heading"><h2>{item.instrument_key}</h2><button className="bt-button" onClick={close}>关闭</button></div>
    <h3>基本信息</h3>
    <Facts rows={[
      ['名称', item.name || '待核实'], ['市场', item.exchange], ['资产大类', item.asset_class || '待核实'],
      ['品种', item.instrument_type || '待核实'], ['最小价格变动', item.tick_size ?? '待核实'],
      ['交易单位', item.lot_size ?? '待核实'],
    ]} />
    <h3>数据覆盖</h3>
    {item.coverage.map(c => <p key={c.interval}>{periodLabel[c.interval]} · {c.rows} 根<br />
      {timestamp(c.first_ts)} 至 {timestamp(c.last_ts)}（北京）</p>)}
    <p>主数据来源　{item.source || '待核实'}</p>
    <div className="bt-heading"><h3>核查周期</h3>
      <div className="bt-actions">{(['d', '1m'] as const).map(p => <button key={p}
        className={'bt-button' + (period === p ? ' primary' : '')} aria-pressed={period === p}
        onClick={() => { set(p); changeYear('') }}>{periodLabel[p]}</button>)}
        {coverage && <select aria-label="核查年份" value={year} onChange={e => changeYear(e.target.value)}>
          {years.map(y => <option key={y}>{y}</option>)}</select>}
        <Link className="bt-link" to={'/market?' + new URLSearchParams({ instrument_key: item.instrument_key, interval: period })}>查看行情</Link>
      </div>
    </div>
    {query && <CheckResult key={'inspection:' + query} selection={selection} />}
    <h3>所选年份原始数据</h3>
    {query ? <RawBars key={'raw:' + query} query={query} /> : <p>该周期暂无行情</p>}
  </Modal>
}

function BatchCheck({ keys, close }: { keys: string[]; close: () => void }) {
  const [period, set] = useState('d')
  const [start, from] = useState('')
  const [end, to] = useState('')
  const [attempt, run] = useState(0)
  const dates = { interval: period, start_date: start, end_date: end }
  return <Modal title="批量检查" close={close} wide>
    <div className="bt-heading"><h2>检查 {keys.length} 个标的</h2><button className="bt-button" onClick={close}>返回列表</button></div>
    <div className="bt-actions range-form">
      <label>周期<select value={period} onChange={e => { set(e.target.value); run(0) }}><option value="d">日线</option><option value="1m">1 分钟</option></select></label>
      <label>开始日期<input type="date" value={start} onChange={e => { from(e.target.value); run(0) }} /></label>
      <label>结束日期<input type="date" value={end} onChange={e => { to(e.target.value); run(0) }} /></label>
      <button className="bt-button primary" disabled={!coverageQuery({ ...dates, instrument_key: keys[0] })} onClick={() => run(attempt + 1)}>开始检查</button>
    </div>
    {attempt > 0 && keys.map(instrument_key => <CheckResult key={instrument_key + ':' + attempt} selection={{ ...dates, instrument_key }} />)}
  </Modal>
}

const pageSize = 10
export default function InstrumentCatalog() {
  const { data, ...state } = useBacktestQuery(getDirectory, 'directory')
  const [filter, update] = useState(emptyFilter)
  const [selected, select] = useState(new Set<string>())
  const [page, change] = useState(1)
  const [checking, check] = useState(false)
  const [detail, show] = useState<Instrument>()
  const [order, sort] = useState('asc')
  function filterBy(field: keyof typeof filter, value: string) {
    update({ ...filter, [field]: value })
    change(1)
    select(new Set())
  }
  const rows = useMemo(() => matching(data?.items ?? [], filter).sort((a, b) =>
    a.instrument_key.localeCompare(b.instrument_key) * (order === 'asc' ? 1 : -1)), [data, filter, order])
  if (!data) return <QueryState name="标的目录" {...state} />
  const { items } = data
  const products = new Map<string, number>()
  for (const row of items) {
    const product = row.instrument_type || '待核实'
    products.set(product, (products.get(product) ?? 0) + 1)
  }
  const current = rows.slice((page - 1) * pageSize, page * pageSize)
  const allPage = !!current.length && current.every(r => selected.has(r.instrument_key))
  return <section className="bt-panel instrument-catalog">
    <div className="catalog-tools">
      <div className="bt-heading"><h2>标的目录 · {items.length} 个</h2><small>已发布日线与分钟线的并集 · 不含未合并增量</small></div>
      {!data.available && <p role="alert">主数据暂不可用，仅展示行情键和覆盖。</p>}
      <p className="bt-muted">{Array.from(products, ([name, count]) => name + ' ' + count).join('　')}</p>
    </div>
    <div className="bt-filters">
      <label>代码或名称<input type="search" value={filter.search} onChange={e => filterBy('search', e.target.value)} /></label>
      <label>市场<select value={filter.market} onChange={e => filterBy('market', e.target.value)}>
        <option value="">全部市场</option>{[...new Set(items.map(i => i.exchange))].sort().map(m => <option key={m}>{m}</option>)}
      </select></label>
      <label>品种<select value={filter.product} onChange={e => filterBy('product', e.target.value)}>
        <option value="">全部品种</option>{[...products.keys()].map(p => <option key={p}>{p}</option>)}
      </select></label>
      <label>周期<select value={filter.period} onChange={e => filterBy('period', e.target.value)}>
        <option value="">全部周期</option><option value="d">日线</option><option value="1m">1 分钟</option>
      </select></label>
    </div>
    <div className="bt-actions catalog-tools">
      <label><input type="checkbox" checked={allPage} disabled={!current.length}
        onChange={e => select(selectRows(selected, current, e.target.checked))} /> 选中本页</label>
      <button className="bt-link" disabled={!rows.length} onClick={() => select(selectRows(selected, rows, true))}>跨页选中全部 {rows.length} 项</button>
      <span>已选 {selected.size} 项</span>
      <button className="bt-button" disabled={!selected.size} onClick={() => check(true)}>检查所选</button>
      <button className="bt-link" disabled={!selected.size} onClick={() => select(new Set())}>清空选择</button>
      <button className="bt-link" onClick={() => { sort(order === 'asc' ? 'desc' : 'asc'); change(1) }}>
        全部匹配按标的键 {order === 'asc' ? '↑' : '↓'}</button>
    </div>
    {current.length ? <>
      <p className="coverage-key"><span>● 已发布根数</span><span>○ 未记录该周期覆盖</span> 覆盖不代表逐日完整。</p>
      <div className="bt-scroll"><table className="catalog-table"><thead><tr>
        {['选择', '标的键', '名称', '市场', '品种', '日线（根）', '1 分钟（根）', '操作'].map(h => <th key={h}>{h}</th>)}
      </tr></thead><tbody>{current.map(row => <tr key={row.instrument_key}>
        <td><input type="checkbox" aria-label={'选择 ' + row.instrument_key} checked={selected.has(row.instrument_key)}
          onChange={e => select(selectRows(selected, [row], e.target.checked))} /></td>
        <td><button className="bt-link" onClick={() => show(row)}>{row.instrument_key}</button></td>
        <td>{row.name || '待核实'}</td><td>{row.exchange}</td><td>{row.instrument_type || '待核实'}</td>
        {['d', '1m'].map(p => {
          const count = row.coverage.find(c => c.interval === p)?.rows
          return <td key={p}><span className="coverage-mark" aria-hidden>{count == null ? '○' : '●'}</span>
            <Figure value={count} format="count" /></td>
        })}
        <td><button className="bt-link" onClick={() => show(row)}>详情</button></td>
      </tr>)}</tbody></table></div>
      <div className="bt-footer"><span>匹配 {rows.length} 个标的</span>
        <Pager page={page} pages={Math.ceil(rows.length / pageSize)} change={change} /></div>
    </> : <p className="bt-empty">{items.length ? '没有匹配的标的' : '暂无已发布行情'}</p>}
    {checking && <BatchCheck keys={[...selected]} close={() => check(false)} />}
    {detail && <Detail item={detail} close={() => show(undefined)} />}
  </section>
}
