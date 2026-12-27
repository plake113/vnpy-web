import { checkCoverage } from '@/api/workflow'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { listFilters, timestamp } from '@/utils/backtests'
import { QueryState } from './BacktestShared'

export interface Selection {
  instrument_key: string
  start_date: string
  end_date: string
  interval: string
}

export function coverageQuery(s: Selection) {
  if (!s.instrument_key || !s.start_date || !s.end_date) return ''
  const filters = listFilters(new URLSearchParams({ created_from: s.start_date, created_to: s.end_date }), false)
  if (!filters) return ''
  const dates = new URLSearchParams(filters.key)
  return new URLSearchParams({ instrument_key: s.instrument_key, interval: s.interval,
    start: dates.get('created_from')!, end: dates.get('created_to')! }).toString()
}

export function DataCheck({ query }: { query: string }) {
  const { data, ...state } = useBacktestQuery(checkCoverage, query)
  if (!data) return <QueryState name="区间数据" {...state} />
  return <div className="bt-notice">
    <h2>{data.total ? '区间内有 ' + data.total + ' 根 K 线' : '所选区间暂无行情'}</h2>
    {data.items[0] && <p>首根收盘时间（北京）{timestamp(data.items[0].datetime)}</p>}
    <p>数量仅供核查。实际交易日历、行级归属和行情完整性仍需在运行时验证。</p>
  </div>
}
