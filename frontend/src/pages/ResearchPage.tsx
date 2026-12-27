import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { coverageQuery, DataCheck } from '@/components/DataCheck'
import { OpenConfig } from '@/components/ResearchActions'
import type { ResearchPageInfo } from '@/routes/navigation'

export default function ResearchPage({ page }: { page: Extract<ResearchPageInfo, { path: '/market' | '/data' }> }) {
  const [params] = useSearchParams()
  const [selection, setSelection] = useState({
    instrument_key: params.get('instrument_key') ?? '', start_date: params.get('start_date') ?? '',
    end_date: params.get('end_date') ?? '', interval: params.get('interval') === '1m' ? '1m' : 'd',
  })
  const { interval, ...dates } = selection
  const [query, check] = useState('')
  function update(field: string, value: string) {
    setSelection({ ...selection, [field]: value, ...(field === 'instrument_key' && { start_date: '', end_date: '' }) })
    check('')
  }
  const market = page.path === '/market'
  return <div className="bt research">
    <title>{page.name + ' · newone'}</title><h1>{page.name}</h1>
    <section className="bt-panel strategy-body">
      <h2>{market ? '选择研究区间' : '检查历史覆盖'}</h2>
      <div className="research-fields">
        <label>标的代码（含 MIC）<input value={selection.instrument_key} onChange={e => update('instrument_key', e.target.value)} /></label>
        <label>研究周期<select value={interval} onChange={e => update('interval', e.target.value)}>
          <option value="d">日线</option><option value="1m">1 分钟</option>
        </select></label>
        <label>开始日期<input type="date" value={selection.start_date} onChange={e => update('start_date', e.target.value)} /></label>
        <label>结束日期<input type="date" value={selection.end_date} onChange={e => update('end_date', e.target.value)} /></label>
      </div>
      <div className="bt-actions">
        <button className="bt-button" disabled={!coverageQuery(selection)} onClick={() => check(coverageQuery(selection))}>检查数据</button>
        <Link className="bt-link" to={(market ? '/data?' : '/market?') + new URLSearchParams(selection)}>
          {market ? '前往数据页' : '返回行情'}
        </Link>
        <OpenConfig origin={page.name} values={dates}
          note={interval === '1m' ? '仅带入标的和交易日期，回测使用日线。' : undefined}>配置日线回测</OpenConfig>
      </div>
      {selection.start_date > selection.end_date && selection.end_date && <p role="alert">结束日期不能早于开始日期。</p>}
      {query && <DataCheck query={query} />}
      <p className="bt-muted">{market ? '行情图表尚未接入，可按标的和日期选择区间。' : '当前可查区间记录数，批次质量明细尚未接入。'}</p>
    </section>
  </div>
}
