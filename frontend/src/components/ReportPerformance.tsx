import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { getDaily, getTrades } from '@/api/backtests'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import type { Daily, Report, Trade } from '@/types/backtest'
import { trend, type Format } from '@/utils/financial'
import { distribution, fullRange, inMonth, monthQuery, recordDay, reportMonth, tradeShares, yearsOf } from '@/utils/report'
import { Facts, Figure, QueryState } from './BacktestShared'

function MonthlyReturns({ report }: { report: Report }) {
  const [params] = useSearchParams()
  const { state } = useLocation()
  const { monthly_returns: months, monthly_return_units: units } = report.metrics
  if (!months?.length) return <p className="bt-empty">结果包未记录可展示的月度收益。</p>
  const byMonth = new Map(months.map(row => [row.month, row]))
  const years = [...new Set(months.map(row => row.month.slice(0, 4)))]
  const columns = Array.from({ length: 12 }, (_, i) => String(i + 1).padStart(2, '0'))
  const percent = units?.month_return === 'return'
  return <>
    <h2>月度收益</h2>
    <p className="bt-muted">按结果包记录的交易所本地月份展示。空格表示没有观测，零值按原值展示。</p>
    {!percent && <p className="bt-notice">月收益单位未记录或不匹配，仅显示原值。</p>}
    <div className="bt-scroll monthly">
      <table aria-label="月度收益">
        <thead><tr><th>年</th>{columns.map(m => <th key={m}>{Number(m)} 月</th>)}</tr></thead>
        <tbody>{years.map(y => <tr key={y}><th scope="row">{y}</th>{columns.map(m => {
          const row = byMonth.get(y + '-' + m)
          if (!row) return <td key={m} aria-label="未观测" title="未观测" />
          const value = row.month_return
          return <td key={m} data-trend={percent ? trend(value) : undefined}>
            <Link state={state} aria-label={row.month + ' 明细'} aria-current={params.get('month') === row.month ? 'true' : undefined}
              to={monthQuery(params, row.month, 'performance')}>
            {value == null ? <span title={row.unavailable.month_return}>— 无定义</span>
              : percent ? <Figure value={value} format="percent" signed /> : value}
            </Link>
          </td>
        })}</tr>)}</tbody>
      </table>
    </div>
    {months.map(row => row.month_return == null &&
      <p key={row.month} className="bt-muted">{row.month} · {row.unavailable.month_return || '未记录原因'}</p>)}
  </>
}


export function MonthScope({ report, days }: { report: Report; days?: Daily[] }) {
  const [params] = useSearchParams()
  const { state } = useLocation()
  const month = reportMonth(report, params)
  if (!month) return null
  const rows = days && fullRange(days, report) ? days.filter(r => inMonth(r, month)) : []
  const ledger = params.get('section') === 'trades'
  return <div className="bt-actions bt-notice">
    <strong>{month} 明细</strong>
    {rows.length ? recordDay(rows[0]) + ' 至 ' + recordDay(rows.at(-1)!) + ' · ' + rows.length + ' 个会话' : '实际会话范围待核实'}
    {!ledger && <Link className="bt-link" state={state} to={monthQuery(params, month, 'trades')}>查看当月账本 →</Link>}
    <Link className="bt-link" state={state} to={monthQuery(params, null, ledger ? 'trades' : 'performance')}>清除月份</Link>
  </div>
}

const groups: [string, [string, string, Format][]][] = [
  ['收益表现', [['nav_total_return', '总收益率', 'percent'], ['nav_total_pnl', '净损益', 'amount'], ['cagr', '年化复合收益率', 'percent']]],
  ['交易质量', [['trade_count', '平仓交易数', 'count'], ['win_rate', '胜率', 'percent'], ['payoff_ratio', '盈亏比', 'ratio']]],
  ['利润来源', [['gross_profit', '总盈利', 'amount'], ['gross_loss', '总亏损', 'amount'], ['closed_net_pnl', '平仓净盈亏', 'amount']]],
  ['风险分析', [['max_asset_drawdown_pct', '最大资产回撤率', 'percent'], ['sharpe', '夏普比率', 'ratio'], ['sortino', '索提诺比率', 'ratio']]],
]

function TradeList({ trades }: { trades: Trade[] }) {
  const shares = tradeShares(trades)
  if (!trades.length) return <p className="bt-muted">本范围没有平仓交易，无盈利贡献。</p>
  return <>
    <p className="bt-muted">{shares.some(v => v !== null) ? '盈利贡献按本范围每笔正净盈亏占全部正净盈亏的比例展示。' : '本范围没有盈利交易，贡献比例无定义。'}</p>
    <div className="bt-scroll trade-breakdown">
      <table aria-label="分笔盈亏与盈利贡献">
        <thead><tr><th>平仓日</th><th>批次</th><th className="bt-number">数量</th><th className="bt-number">净盈亏</th><th>盈利贡献</th></tr></thead>
        <tbody>{trades.map((t, i) => <tr key={i}>
          <td>{recordDay(t)}</td><td>{t.lot_id}</td><td className="bt-number">{t.qty}</td>
          <td className="bt-number"><Figure value={t.realized_pnl} format="amount" signed /></td>
          <td>{shares[i] == null ? '—' : <><meter min={0} max={1} value={shares[i]} /> <Figure value={shares[i]} format="percent" /></>}</td>
        </tr>)}</tbody>
      </table>
    </div>
  </>
}

export default function ReportPerformance({ report }: { report: Report }) {
  const [params] = useSearchParams()
  const month = reportMonth(report, params)
  const daily = useBacktestQuery(getDaily, report.run_id)
  const trades = useBacktestQuery(getTrades, report.run_id)
  const metrics = report.metrics
  const full = daily.data && fullRange(daily.data, report)
  const days = full && daily.data ? daily.data.filter(r => inMonth(r, month)) : []
  const count = metrics.values?.trade_count
  const scope = month || '全区间'
  return <>
    <MonthlyReturns report={report} />
    <MonthScope report={report} days={daily.data} />
    <h2>全报告指标</h2>
    <p className="bt-muted">按已发布口径 · 金额以{report.currency || '原币（币种未记录）'}计 · 月份仅限制下方明细</p>
    {metrics.short_sample?.is_short_sample && <p className="bt-notice">短样本 · {metrics.short_sample.reason}</p>}
    <div className="analysis-groups">{groups.map(([title, fields]) => <section key={title}>
      <h3>{title}</h3>
      <Facts rows={fields.map(([field, label, format]) => {
        const v = metrics.values?.[field]
        const raw = typeof v === 'string' || typeof v === 'number' ? v : null
        const unit = metrics.metric_units?.[field]
        const known = format === 'percent' ? unit === (['nav_total_return', 'cagr'].includes(field) ? 'return' : 'ratio') : unit === format
        return [label, raw != null && !known ? raw + '（原值）' :
          <Figure value={raw} format={format} reason={metrics.unavailable?.[field]} />]
      })} />
    </section>)}</div>
    <h2>年度收益</h2>
    <p className="bt-muted">按报告内各自然年的实际会话拆分，年末盯市净值相对上年末，首年相对初始资金。首尾年可能不足一年。</p>
    {!daily.data ? <QueryState name="年度收益与日收益分布所需的逐日明细" {...daily} />
      : !full ? <p className="bt-notice">逐日记录与报告范围不一致，暂停年度收益与日收益分布。</p>
      : <Facts rows={yearsOf(daily.data, report.initial_capital).map(y => [y.first + ' 至 ' + y.last,
        <Figure value={y.value} format="percent" signed reason="期初净值非正" />])} />}
    <h2>{scope} · 分笔盈亏与盈利贡献</h2>
    {!trades.data ? <QueryState name="平仓明细" {...trades} />
      : count != null && Number(count) !== trades.data.length ? <p className="bt-notice">平仓笔数与结果包不一致，暂停分笔统计。</p>
      : <TradeList trades={trades.data.filter(t => inMonth(t, month))} />}
    <h2>{scope} · 日收益分布</h2>
    {days.length ? <div className="return-bins">{distribution(days).map(({ label, count }) =>
      <div key={label}><span>{label}</span><meter min={0} max={days.length} value={count} />{count} 日</div>)}</div>
      : <p className="bt-muted">没有可核实的完整逐日记录。</p>}
  </>
}
