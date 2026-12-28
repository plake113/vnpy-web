import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { getDaily, getReport } from '@/api/backtests'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import type { Daily, Report } from '@/types/backtest'
import { reportPath, sessionDate } from '@/utils/backtests'
import { fromReport } from '@/utils/configuration'
import { Favorite, Figure, QueryState } from './BacktestShared'
import { OpenConfig } from './ResearchActions'

export function navPoints(rows: Daily[], sessions: Report['actual_sessions']) {
  if (rows.length < 2 || rows.length !== sessions.session_count
    || Date.parse(rows[0].as_of) !== Date.parse(sessions.first_session)
    || Date.parse(rows[rows.length - 1].as_of) !== Date.parse(sessions.last_session)) return null
  if (rows.some(row => !Number.isFinite(Date.parse(row.as_of)))) return null
  const points = rows.map(row => ({
    time: sessionDate(row.as_of), value: row.nav == null || row.nav === '' ? NaN : Number(row.nav),
  }))
  if (points.some((p, i) => !Number.isFinite(p.value) || (i > 0 && p.time <= points[i-1].time))) return null
  return points
}

function MiniChart({ points }: { points: NonNullable<ReturnType<typeof navPoints>> }) {
  const el = useRef<HTMLDivElement>(null)
  const [failed, fail] = useState(false)
  useEffect(() => {
    let disposed = false
    let cleanup: (() => void) | undefined
    Promise.all([import('lightweight-charts'), import('@/utils/chart')]).then(([lib, { watchPalette }]) => {
      if (disposed) return
      const host = el.current!
      const chart = lib.createChart(host, {
        autoSize: true, handleScale: false, handleScroll: false, rightPriceScale: { visible: false },
        timeScale: { visible: false, lockVisibleTimeRangeOnResize: true, minBarSpacing: 0.001 },
        crosshair: { mode: lib.CrosshairMode.Hidden },
        grid: { vertLines: { visible: false }, horzLines: { visible: false } },
      })
      const line = chart.addSeries(lib.LineSeries, { priceLineVisible: false, lastValueVisible: false })
      line.setData(points)
      const stop = watchPalette(chart, host, token => line.applyOptions({ color: token('accent') }))
      chart.timeScale().fitContent()
      cleanup = () => { stop(); chart.remove() }
    }).catch(() => { if (!disposed) fail(true) })
    return () => { disposed = true; cleanup?.() }
  }, [points])
  return failed ? <p>净值图加载失败，请打开报告核对。</p>
    : <div className="nav-mini" ref={el} aria-label="盯市净值缩略图" role="img" />
}

function Trace({ report }: { report: Report }) {
  const { data, error, retry } = useBacktestQuery(getDaily, report.run_id)
  const points = useMemo(() => data && navPoints(data, report.actual_sessions), [data, report])
  if (error) return <p role="alert">净值读取不完整 <button className="bt-link" onClick={retry}>重试</button></p>
  if (!data) return <small>正在读取逐日净值…</small>
  return points ? <div>
    <MiniChart points={points} />
    <div className="bt-heading"><small>{points[0].time}</small><small>盯市净值</small><small>{points[points.length - 1].time}</small></div>
  </div> : <small>逐日净值不足或区间不完整，无法展示走势。</small>
}

export function SummaryFigures({ report }: { report: Report }) {
  const { values, unavailable, metric_units } = report.metrics
  return <dl className="preview-figures">
    {([['nav_total_return','总收益率','return'], ['max_asset_drawdown_pct','最大资产回撤率','ratio']] as const)
      .map(([key, label, unit]) => {
        const v = values[key]
        const value = typeof v === 'number' || typeof v === 'string' ? v : null
        return <div key={key}><dt>{label}</dt><dd>{value != null && metric_units?.[key] !== unit
          ? <small>{value} · 单位未记录或不匹配</small>
          : <Figure value={value} format="percent" signed={unit === 'return'} reason={unavailable[key]} />}</dd></div>
      })}
  </dl>
}

export default function RunPreview({ id, search, home = false }: { id: string; search?: string; home?: boolean }) {
  const { data, ...state } = useBacktestQuery(getReport, id)
  if (!data) return <QueryState name="报告摘要" {...state} />
  const { strategy, instrument_key } = data
  return <div className="run-preview">
    <div>
      <h3>{strategy.id} · v{strategy.version}</h3>
      <p>{instrument_key}　日线</p>
      <small>参数　{strategy.parameters == null ? '未记录' :
        Object.entries(strategy.parameters).map(([k,v]) => k + ' = ' + v).join('，') || '无专属参数'}</small>
      <SummaryFigures report={data} />
    </div>
    <Trace key={id} report={data} />
    <div className="bt-actions">
      <Link className="bt-button primary" state={home ? { workbench: true } : { listSearch: search }}
        to={reportPath(id) + (home && search ? '?' + search : '')}>打开报告</Link>
      <OpenConfig className="bt-button" origin="报告复跑" values={fromReport(data)}
        note="仅带入已记录的运行配置，请核对交易规格并补齐未记录项。">修改并复跑</OpenConfig>
      <Favorite id={id} />
      <code title={id}>{id}</code>
    </div>
  </div>
}
