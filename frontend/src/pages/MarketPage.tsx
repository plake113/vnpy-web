import { lazy, Suspense, useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Modal } from '@/components/ResearchActions'
import { ChartSettings } from '@/components/AppearanceSettings'
import { usePreferencesStore } from '@/stores/preferencesStore'
import { getDirectory } from '@/api/market'
import { QueryState } from '@/components/BacktestShared'
import { coverageQuery, type Selection } from '@/components/DataCheck'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { readPreference, remember, useCollapsed, useSplit } from '@/hooks/useLayout'
import type { Instrument, Period } from '@/types/market'
import { initialDates, periodLabel } from '@/utils/market'

const Watchlist = lazy(() => import('@/components/Watchlist'))
const MarketChart = lazy(() => import('@/components/MarketChart'))

function selectionFor(key: string, period: Period, item?: Instrument, fallback?: Selection) {
  const saved = new URLSearchParams(readPreference('dates.' + key + '.' + period) || '')
  const coverage = item?.coverage.find(c => c.interval === period)
  const dates = !coverage && fallback && fallback.instrument_key === key
    ? { start_date: fallback.start_date, end_date: fallback.end_date } : initialDates(period, coverage)
  const result = {
    instrument_key: key, interval: period,
    start_date: saved.get('start_date') || '', end_date: saved.get('end_date') || ''
  }
  return coverageQuery(result) ? result : { ...result, ...dates }
}

function RangeForm({ current, apply }: { current: Selection; apply: (value: Selection) => void }) {
  const [form, set] = useState(current)
  return <form className="range-form bt-actions" onSubmit={e => {
    e.preventDefault()
    if (coverageQuery(form)) apply({ ...form, instrument_key: form.instrument_key.trim() })
  }}>
    <label>标的代码（含 MIC）<input value={form.instrument_key} placeholder="代码.MIC" required
      onChange={e => set({ ...form, instrument_key: e.target.value })} /></label>
    <label>开始日期<input type="date" required value={form.start_date}
      onChange={e => set({ ...form, start_date: e.target.value })} /></label>
    <label>结束日期<input type="date" required value={form.end_date}
      onChange={e => set({ ...form, end_date: e.target.value })} /></label>
    <button className="bt-button primary" disabled={!form.instrument_key.trim() || !coverageQuery(form)}>查看行情</button>
    {form.start_date > form.end_date && form.end_date && <small role="alert">结束日期不能早于开始日期。</small>}
  </form>
}

export default function MarketPage() {
  const [settings, show] = useState(false)
  const preferred = usePreferencesStore(s => s.defaultPeriod)
  const [visited, visit] = useState('')
  const [params, setParams] = useSearchParams()
  const { data, ...state } = useBacktestQuery(getDirectory, 'directory')
  const [collapsed, collapse] = useCollapsed('watchlist')
  const split = useSplit('watchWidth', '标的列表宽度', 'right', 290)
  const current = useMemo(() => {
    const saved = new URLSearchParams(readPreference('market') || '')
    const first = data?.items.find(row => row.coverage.length > 1)
      ?? data?.items.find(row => row.coverage.some(c => c.interval === preferred)) ?? data?.items[0]
    const source = params.has('instrument_key') || params.has('interval') ? params : saved
    const key = source.get('instrument_key') || first?.instrument_key || ''
    const item = data?.items.find(i => i.instrument_key === key)
    const requested = params.get('interval')
    const period = requested === '1m' || requested === 'd' ? requested
      : item?.coverage.some(c => c.interval === preferred) ? preferred : item?.coverage[0]?.interval ?? preferred
    const range = source === saved && saved.get('interval') !== period ? params : source
    const defaults = selectionFor(key, period, item)
    return {
      ...defaults, start_date: range.get('start_date') || defaults.start_date,
      end_date: range.get('end_date') || defaults.end_date
    }
  }, [data, params, preferred])
  // 仅凭完整键直达时，先等覆盖边界，避免把当天日期误记为用户选定的历史范围。
  const waiting = !data && !state.error && !params.get('start_date') && !params.get('end_date')
  const query = waiting ? '' : coverageQuery(current)
  useEffect(() => {
    if (!query) return
    const value = new URLSearchParams(current).toString()
    remember('dates.' + current.instrument_key + '.' + current.interval, value)
    remember('market', value)
  }, [current, query])
  function choose(key: string, period: Period) {
    const value = selectionFor(key, period, data?.items.find(i => i.instrument_key === key), current)
    setParams(new URLSearchParams(value))
  }
  return <div className="bt research">
    <title>{'行情 · ' + (current.instrument_key ? current.instrument_key + ' · ' : '') + 'newone'}</title>
    <div className="bt-heading">
      <h1>行情</h1><span>历史行情 · 北京时间 · 按收盘时刻展示</span>
      <button className="bt-button" onClick={() => show(true)}>图表设置</button>
      {settings && <Modal title="图表设置" close={() => show(false)}>
        <div className="bt-heading"><h2>图表设置</h2><button className="bt-button" onClick={() => show(false)}>关闭</button></div>
        <ChartSettings />
      </Modal>}
      <button className="bt-button" aria-expanded={!collapsed} onClick={() => collapse(!collapsed)}>
        {collapsed ? '展开标的列表' : '收起标的列表'}</button>
    </div>
    <div ref={split.host} className="market-layout">
      <div className="market-main">
        <RangeForm key={JSON.stringify(current)} current={current} apply={value => setParams({ ...value })} />
        <div className="bt-actions">{(['d', '1m'] as const).map(period =>
          <button className={'bt-button' + (period === current.interval ? ' primary' : '')} key={period}
            aria-pressed={period === current.interval} onClick={() => choose(current.instrument_key, period)}>{periodLabel[period]}</button>)}
        </div>
        {waiting ? <p className="bt-empty" role="status">正在读取历史覆盖，可直接输入完整键与日期。</p>
          : query ? <Suspense fallback={<p>正在打开图表…</p>}><MarketChart key={query} selection={current} query={query} visit={visit} /></Suspense>
            : <p className="bt-empty">输入完整标的键并选择有效日期，或从标的列表选择。</p>}
      </div>
      {!collapsed && <div {...split.separator} />}
      <aside className="bt-panel watchlist" style={{ flexBasis: split.size, display: collapsed ? 'none' : undefined }}>
        <Suspense fallback={<p>正在打开标的列表…</p>}><Watchlist items={data?.items} available={data?.available} active={current.instrument_key} visited={visited}
          expand={() => collapse(false)} choose={key => {
            const periods = data?.items.find(i => i.instrument_key === key)?.coverage
            choose(key, periods?.some(c => c.interval === current.interval) ? current.interval : periods?.[0]?.interval ?? current.interval)
          }}>
          {!data && <QueryState name="标的目录" {...state} />}
        </Watchlist></Suspense>
      </aside>
    </div>
  </div>
}
