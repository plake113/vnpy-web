import { lazy, Suspense } from 'react'
import { listFilters } from '@/utils/backtests'
import { Modal } from './ResearchActions'

const CheckResult = lazy(() => import('./Inspection').then(m => ({ default: m.CheckResult })))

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

export function DataCheck({ request, close, back }: {
  request: Omit<Selection, 'interval'>; close: () => void; back: string
}) {
  const { instrument_key, start_date, end_date } = request
  const selection = { instrument_key, start_date, end_date, interval: 'd' }
  return <Modal title="日线数据检查" wide close={close}>
    <div className="bt-heading">
      <h2>日线数据检查</h2>
      <button className="bt-button" onClick={close}>{back}</button>
    </div>
    <div className="editor-body">
      <p>{instrument_key} · {start_date} 至 {end_date} · 只读检查，不执行回测</p>
      <Suspense fallback={<p>正在打开核查…</p>}>
        <CheckResult key={coverageQuery(selection)} selection={selection} />
      </Suspense>
    </div>
  </Modal>
}
