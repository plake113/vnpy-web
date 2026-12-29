import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { getInspection, getMaintenance, getRawBars } from '@/api/market'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import type { Bar, Batch, Inspection, InspectionDay } from '@/types/market'
import { sessionDate, timestamp } from '@/utils/backtests'
import { barsChecksum, periodLabel, type CatalogCheck } from '@/utils/market'
import { Figure, QueryState } from './BacktestShared'
import { coverageQuery, type Selection } from './DataCheck'

export function Pager({ page, pages, change }: { page: number; pages: number; change: (page: number) => void }) {
  return <div className="bt-actions">
    <button className="bt-button" disabled={page <= 1} onClick={() => change(page - 1)}>上一页</button>
    第 {page} / {pages} 页
    <button className="bt-button" disabled={page >= pages} onClick={() => change(page + 1)}>下一页</button>
  </div>
}

export function RawBars({ query }: { query: string }) {
  const [page, change] = useState(1)
  const { data, ...state } = useBacktestQuery(getRawBars, query + '&page_size=20&page=' + page)
  if (!data) return <QueryState name="原始数据" {...state} />
  if (!data.total) return <p>该周期暂无行情</p>
  return <>
    <div className="bt-heading"><small>共 {data.total} 根 · 北京时间升序</small>
      <Pager page={page} pages={data.pages} change={change} /></div>
    <div className="bt-scroll raw-bars">
      <table><thead><tr>{['收盘时刻', '开', '高', '低', '收', '成交量', '成交额'].map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{data.items.map((row, i) => <tr key={row.datetime + ':' + i}>
          <td>{timestamp(row.datetime)}</td>
          {(['open_price', 'high_price', 'low_price', 'close_price'] as const).map(key =>
            <td key={key}><Figure value={row[key]} format="price" /></td>)}
          <td><Figure value={row.volume} format="volume" /></td><td><Figure value={row.turnover} format="amount" /></td>
        </tr>)}</tbody>
      </table>
    </div>
  </>
}


const labels = { complete: '完整', incomplete: '不完整', missing: '缺失', closed: '非交易日', unknown: '待核实', uncovered: '首段未覆盖' }
const evidence = { verified: '不复权证据齐全', unknown: '不复权证据待核实', rejected: '批次核对未通过', error: '账本暂不可读' }
const quality = { passed: '通过', unknown: '待核实', abnormal: '异常' }
const usable = { available: '可用', unavailable: '不可用', unknown: '待核实', not_applicable: '需另查日线' }

const operations = { import_csv: 'CSV 导入', sync: '历史同步', ingest: '行情写入', unknown: '操作待核实' }

export function BatchList({ items, history = false }: { items: Batch[]; history?: boolean }) {
  const { state } = useLocation()
  return <div className="batch-list">{items.map((b, i) => {
    const scope = b.actual_start && b.actual_end && inspectionQuery({
      instrument_key: b.instrument_key, interval: b.interval,
      start_date: sessionDate(b.actual_start), end_date: sessionDate(b.actual_end),
    })
    return <div key={i}>
      <div className="bt-heading"><strong>{b.instrument_key} · {periodLabel[b.interval]} · {b.source}</strong>
        <small>{timestamp(b.recorded_at)} 记账（北京）</small></div>
      <p>{operations[b.operation] ?? operations.unknown} · 已提交 {b.written_rows} 根
        {b.matched_rows != null && ' · 当前区间命中 ' + b.matched_rows + ' 根'}</p>
      <p>{scope ? '实际收盘范围（北京）' + timestamp(b.actual_start) + ' 至 ' + timestamp(b.actual_end) : '实际范围待核实'}</p>
      <p>{b.evidence_type === 'operator_assertion' ? '操作人声明' : b.evidence_type === 'provider_parameter' ? '供应商参数' : '依据待核实'} · {b.adjustment_mode === 'none' ? '不复权' : '口径待核实'}</p>
      <div className="bt-heading"><code>{b.batch_id}</code>
        {history && scope && <Link className="bt-link" state={state} to={'/data?tab=quality&' + scope}>检查该范围 →</Link>}</div>
    </div>
  })}</div>
}

export function Maintenance({ recent = false }: { recent?: boolean }) {
  const [page, change] = useState(1)
  const { data, ...state } = useBacktestQuery(getMaintenance, String(page))
  return <section className="inspection">
    {!recent && <Guidance />}
    <h3>{recent ? '最近导入 · 最多三条' : '已提交导入批次 · 按记账时间倒序'}</h3>
    <p>仅证明当时写入的范围与数量。当前覆盖需另查，合并及其他操作历史待核实。</p>
    {!data ? <QueryState name="导入批次" {...state} /> : !data.total ? <p>暂无已提交导入批次。</p> : <>
      <BatchList history items={recent ? data.items.slice(0, 3) : data.items} />
      {!recent && <Pager page={page} pages={data.pages} change={change} />}
    </>}
  </section>
}

export function Guidance({ data }: { data?: Inspection }) {
  const has = (status: InspectionDay['status']) => data?.days.some(day => day.status === status)
  return <div className="maintenance-advice">
    <strong>由操作人核对并通过命令行处理</strong>
    <ul>
      {(!data || (data.interval === 'd' && has('missing'))) &&
        <li>日线缺失时，核实参考交易日与供应商原始日线，确认漏采后按缺失日期补采，勿推断停牌。</li>}
      {(!data || (data.interval === '1m' && (has('missing') || has('incomplete')))) &&
        <li>分钟不完整时，逐根比对交易时段和收盘时刻，排除午休。将 YYYY-MM 换成增量所属月份，
          合并前用 <code>python -m app.cli.market_store merge --month YYYY-MM --dry-run</code> 预览。</li>}
      {(!data || (data.rows > 0 && data.evidence !== 'verified')) &&
        <li>不复权证据不足时，核对原始供应商参数或 CSV 声明与行级批次归属。不能凭最近一次导入认定旧记录通过。</li>}
      {data?.evidence === 'error' && <li>先检查批次账本可读性，再重试来源查询。</li>}
      {has('unknown') && <li>先核对 000300.XSHG 参考日历与对应时段。依据不足时无法推算缺口。</li>}
      {has('uncovered') && <li>首段未覆盖，请核对首个有效会话和申请起点。</li>}
      {data && !data.rows && <li>区间无记录，请核对标的键、周期和首尾日期。</li>}
      {data?.quality === 'abnormal' && <li>对照异常日原始记录检查重复、量价和收盘时间，保留原始证据。</li>}
    </ul>
    <p>补采或导入请在 backend 下查看 <code>python -m app.cli.market_history sync --help</code> 或
      <code> python -m app.cli.market_history import-csv --help</code>。处理后重新检查原区间，页面不会改写行情或补跑任务。</p>
  </div>
}

const describe = (d: InspectionDay) => d.day + ' · ' + labels[d.status] + ' · 预期 ' + (d.expected ?? '未知') + ' / 实际 ' + d.actual +
  (d.problems.length ? ' · ' + d.problems.join('、') : '')
function Calendar({ data, initialDay }: { data: Inspection; initialDay?: string }) {
  const [year, choose] = useState((initialDay || data.end_date).slice(0, 4))
  const [day, open] = useState(initialDay || '')
  const visible = data.days.filter(d => d.day.startsWith(year))
  const years = [...new Set(data.days.map(d => d.day.slice(0, 4)))]
  const selected = visible.find(d => d.day === day)
  const query = coverageQuery({ instrument_key: data.instrument_key, interval: data.interval, start_date: day, end_date: day })
  return <>
    <div className="bt-heading"><h3>覆盖日历</h3>
      {years.length > 1 && <select aria-label="覆盖年份" value={year} onChange={e => { choose(e.target.value); open('') }}>
        {years.map(y => <option key={y}>{y}</option>)}
      </select>}
    </div>
    <small>{data.basis}。首段未覆盖不计为连续会话内缺口。</small>
    <div className="coverage-legend">{Object.entries(labels).map(([k, v]) => <span key={k}><i data-day={k} />{v}</span>)}</div>
    {Array.from(new Set(visible.map(d => d.day.slice(5, 7))), month => <div className="coverage-month" key={month}>
      <small>{month}月</small><div>{visible.filter(d => d.day.slice(5, 7) === month).map(d =>
        <button data-day={d.status} key={d.day} title={describe(d)} aria-label={describe(d)} aria-pressed={day === d.day}
          onClick={() => open(d.day)}>{d.day.slice(-2)}</button>)}</div>
    </div>)}
    <details><summary>查看逐日问题和处理建议</summary>
      <Guidance data={data} />
      <div className="problem-days">{visible.filter(d => d.problems.length || ['missing', 'incomplete'].includes(d.status)).map(d =>
        <button key={d.day} className="bt-link" onClick={() => open(d.day)}>{describe(d)}</button>)}</div>
    </details>
    {selected && <section className="day-records"><strong>{describe(selected)}</strong>
      <button className="bt-link" onClick={() => open('')}>返回日历</button>
      <RawBars key={query} query={query} />
    </section>}
  </>
}

function Sources({ data, retry }: { data: Inspection; retry: () => void }) {
  return <>
    <h3>来源追踪 · {evidence[data.evidence]}</h3>
    <p>已核对 {data.rows - data.unverified_rows} / {data.rows} 根，只列与该区间实际记录匹配的已提交批次。</p>
    {!!data.unverified_rows && <p>未核实 {data.unverified_rows} 根，具体原因见逐日问题。不能据此认定已复权。</p>}
    {data.evidence === 'error' && <button className="bt-link" onClick={retry}>重试来源</button>}
    <BatchList items={data.batches} />
  </>
}

export function inspectionQuery({ instrument_key, interval, start_date, end_date }: Selection) {
  return new URLSearchParams({ instrument_key, interval, start_date, end_date }).toString()
}

export type ReportCheck = (key: string, check: CatalogCheck) => void

export function CheckResult({ selection, source = false, initialDay, report, revision = 0 }: {
  selection: Selection; source?: boolean; initialDay?: string; report?: ReportCheck; revision?: number
}) {
  const key = inspectionQuery(selection)
  const { instrument_key, interval, start_date, end_date } = selection
  const { data, retry, error } = useBacktestQuery(getInspection, key)
  const previous = useRef<string | undefined>(undefined)
  const [changed, flag] = useState(false)
  const [pending, wait] = useState(false)
  const lastRevision = useRef(revision)
  useEffect(() => {
    if (lastRevision.current === revision) return
    lastRevision.current = revision
    wait(true)
    retry()
  }, [revision, retry])
  useEffect(() => {
    const refresh = () => { wait(true); retry() }
    window.addEventListener('focus', refresh)
    return () => window.removeEventListener('focus', refresh)
  }, [retry])
  useEffect(() => {
    if (!data && !error) return
    wait(false)
    if (data) {
      flag(!!previous.current && previous.current !== data.version)
      previous.current = data.version ?? undefined
    }
  }, [data, error])
  useEffect(() => {
    if (!report || (interval !== 'd' && interval !== '1m')) return
    const status = pending ? 'expired' : error ? 'failed' : data?.quality
    if (status) report(instrument_key, { interval, start_date, end_date, status })
  }, [report, instrument_key, interval, start_date, end_date, pending, error, data])
  return <section className="inspection">
    <div className="bt-heading"><strong>{selection.instrument_key} · {selection.interval === 'd' ? '日线' : '1 分钟'}</strong>
      <button className="bt-link" disabled={pending} onClick={() => { wait(true); retry() }}>{error ? '单独重试' : '重新检查'}</button></div>
    {pending ? <p>旧结论已失效，正在核对…</p> : !data ? <QueryState name="区间检查" error={error} retry={retry} /> : <>
      {changed && <p role="status">数据版本已变，原结论已过期。以下为重新检查的结果。</p>}
      <p>{data.start_date} 至 {data.end_date} · {data.rows} 根 · 检查于 {timestamp(data.checked_at)}</p>
      <small title={data.version ?? undefined}>{data.version ? '数据版本 ' + data.version.slice(0, 12) : '批次账本暂不可读，版本待核实'}</small>
      <div className="check-result"><strong>数据质量 · {quality[data.quality]}</strong>
        <strong>日线回测条件 · {usable[data.backtest]}</strong></div>
      <p>{data.reason}</p>
      {!data.rows && <p>该区间暂无行情记录。</p>}
      {source && <Sources data={data} retry={retry} />}
      <Calendar key={key} data={data} initialDay={initialDay} />
      {!source && <Sources data={data} retry={retry} />}
    </>}
  </section>
}

export function ChartEvidence({ selection, rows }: { selection: Selection; rows: Bar[] }) {
  const { data, error, retry } = useBacktestQuery(getInspection, inspectionQuery(selection))
  const issue = data?.days.find(d => ['missing', 'incomplete'].includes(d.status) || d.problems.some(p => p.includes('异常')))
  const unknown = data?.days.some(d => d.status === 'unknown')
  const checksum = useMemo(() => barsChecksum(rows), [rows])
  const stale = data && (data.bars_checksum !== checksum || data.rows !== rows.length || Date.parse(data.last_ts ?? '') !== Date.parse(rows[rows.length - 1].datetime))
  const focusDay = stale ? undefined : issue?.day ?? data?.days.find(d => d.problems.length)?.day
  const query = inspectionQuery(selection) + (focusDay ? '&day=' + focusDay : '')
  return <div className="chart-evidence">
    <span>不复权展示 · {error ? '来源读取失败' : !data ? '正在核查来源…' : stale ? '数据已变化，请重新加载行情' : evidence[data.evidence]}</span>
    {(error || data?.evidence === 'error') && <button className="bt-link" onClick={retry}>重试来源</button>}
    {selection.interval === '1m' && <span>午休不补柱</span>}
    {data && !stale && <span>{issue ? issue.day + ' ' + labels[issue.status] + ' · 缺口或异常原因待核实' : unknown ? '缺口待核实，时段或日历依据不足' : '参考范围内未见内部缺口'}</span>}
    <Link className="bt-link" to={'/data?tab=quality&source=1&' + query} state={{ market: inspectionQuery(selection) }}>核查来源 →</Link>
  </div>
}
