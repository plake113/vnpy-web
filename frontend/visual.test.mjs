import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { createServer } from 'vite'

const vite = await createServer({
  server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const load = path => vite.ssrLoadModule('/src/' + path)
const { compareValues, formatValue, trend } = await load('utils/financial.ts')
const { axisTime } = await load('utils/chart.ts')
const { readAppearance, usePreferencesStore } = await load('stores/preferencesStore.ts')
const { resolveTheme } = await load('hooks/useLayout.ts')
const { default: Appearance } = await load('components/AppearanceSettings.tsx')
const { default: EquityChart } = await load('components/EquityChart.tsx')
const { Figure } = await load('components/BacktestShared.tsx')
const { ReportContent } = await load('pages/BacktestReportPage.tsx')

function render(component, props, path = '/') {
  return renderToStaticMarkup(createElement(MemoryRouter, { initialEntries: [path] }, createElement(component, props)))
}

test('默认跟随系统，用户手选不随系统改变，三项偏好可独立恢复', () => {
  const saved = new Map()
  globalThis.localStorage = { getItem: k => saved.get(k), setItem: (k,v) => saved.set(k,v) }
  try {
    const defaults = { theme: 'system', priceScheme: 'cn', density: 'standard' }
    assert.deepEqual(readAppearance(), defaults)
    assert.equal(resolveTheme('system', true), 'dark')
    assert.equal(resolveTheme('system', false), 'light')
    assert.equal(resolveTheme('light', true), 'light')
    assert.equal(resolveTheme('dark', false), 'dark')
    assert.match(render(Appearance), /true">跟随系统.*true">标准.*true">红涨绿跌/)
    const prefs = usePreferencesStore.getState()
    prefs.setTheme('dark')
    prefs.setDensity('relaxed')
    prefs.setPriceScheme('intl')
    assert.deepEqual(readAppearance(), { theme: 'dark', priceScheme: 'intl', density: 'relaxed' })
    const { theme, priceScheme, density } = usePreferencesStore.getState()
    assert.deepEqual({ theme, priceScheme, density }, readAppearance())
    for (const key of saved.keys()) saved.set(key, 'invalid')
    assert.deepEqual(readAppearance(), defaults)
    usePreferencesStore.setState(defaults)
  } finally { delete globalThis.localStorage }
})

test('显示舍入保留原值，单位、方向、真实零与极小非零可区分', () => {
  assert.equal(formatValue('12345.675', 'amount'), '12,345.68')
  assert.equal(formatValue('1e-3', 'price'), '0.0010')
  assert.equal(formatValue('0.02', 'percent', true), '+2.00%')
  assert.equal(formatValue('2', 'points', true), '+2.00 个百分点')
  assert.equal(formatValue('-0.000', 'percent', true), '0.00%')
  assert.equal(formatValue('-1e-7', 'percent', true), '>-0.01%')
  assert.equal(formatValue('1e-7', 'percent', true), '<+0.01%')
  assert.deepEqual([1, -1, '-0', null, undefined].map(trend), ['up','down','flat',undefined,undefined])
  assert.match(render(Figure, { value: '-0.01234567890123456789', format: 'percent', signed: true }),
    /data-trend="down".*原值 -0\.01234567890123456789.*-1\.23%/)
  assert.match(render(Figure, { value: null, format: 'percent' }), /未记录/)
  assert.match(render(Figure, { value: null, reason: '无平仓', format: 'percent' }), /无定义 · 无平仓/)
})

test('相同显示值按完整十进制排序，超过安全整数也不丢精度', () => {
  const x = '9007199254740992.0000000000000001'
  const y = '9007199254740992.0000000000000002'
  assert.equal(formatValue(x, 'amount'), formatValue(y, 'amount'))
  assert.deepEqual([y,'0',x,'-' + x,'-' + y].sort(compareValues), ['-' + y,'-' + x,'0',x,y])
  assert.equal(compareValues('.00300', '3e-3'), 0)
})

test('月度图使用落盘单位，涨跌、零、无定义与未观测月份独立呈现', () => {
  const report = {
    strategy: { id: 'ma', version: '1', parameters: {} }, run_id: 'R', requested_date_range: {},
    actual_sessions: { first_session: '2024-01-01', last_session: '2024-05-10' }, unrecorded_fields: [],
    metrics: { monthly_return_units: { month_return: 'return' }, monthly_returns: [
      { month: '2024-01', month_return: '0' }, { month: '2024-03', month_return: '-0.01' },
      { month: '2024-04', month_return: null, unavailable: { month_return: '月初净值为零' } },
      { month: '2024-05', month_return: '0.02' },
    ] },
  }
  const monthly = () => render(ReportContent, { report }, '/backtests/reports/R?section=performance')
  assert.match(monthly(), /flat.*0\.00%.*未观测.*down.*-1\.00%.*无定义.*up.*\+2\.00%.*月初净值为零/)
  report.metrics.monthly_return_units = null
  assert.doesNotMatch(monthly(), /data-trend|0\.00%/)
  report.metrics.monthly_returns = null
  assert.match(monthly(), /未记录可展示的月度收益/)
})

test('分钟轴按北京收盘时刻，权益锁定按真实交易日，不拿末值填缺口', () => {
  assert.equal(axisTime(Date.parse('2024-01-02T05:01:00Z') / 1000, true), '2024-01-02 13:01')
  assert.equal(axisTime({year:2024,month:1,day:2}, false), '2024-01-02')
  const a = [{ as_of: '2024-01-02', nav: '411', nav_drawdown_pct: null, nav_drawdown_pct_unavailable_reason: '无有效峰值' }]
  const b = [{ as_of: '2024-01-03', nav: '922', nav_drawdown_pct: '0' }]
  const at = day => render(EquityChart, { a, b }, '/?date=2024-01-0' + day)
  assert.match(at(2), /411\.00.*无定义 · 无有效峰值.*B 盯市净值 — 未观测/)
  assert.match(at(3), /A 盯市净值 — 未观测.*922\.00.*0.00%/)
  assert.doesNotMatch(at(4), /411\.00|922\.00/)
})

test('跨页独立定位两条曲线与三类回撤，期末不补恢复日，初始资金无日期', async () => {
  const { drawdownRange } = await load('utils/report.ts')
  const day = i => new Date(Date.UTC(2024, 0, i, 7)).toISOString()
  const daily = Array.from({ length: 106 }, (_, i) => ({
    as_of: day(i + 1), nav: i === 102 ? '85' : '90', realized_equity: i === 104 ? '60' : '70',
  }))
  const pct = { peak_session: null, trough_session: day(1), recovered: true, recovered_at: day(2) }
  const amount = { ...pct, peak_session: day(40), trough_session: day(41), recovered_at: day(42) }
  const longest = { peak_session: day(100), start_session: day(101), end_session: day(106),
    recovered: false, recovered_at: null, duration_sessions: 6 }
  const details = { max_pct_episode: pct, max_amount_episode: amount, longest_duration_episode: longest }
  assert.equal(drawdownRange(daily, 'nav', details.max_pct_episode).peak, null)
  assert.equal(drawdownRange(daily, 'nav', amount).trough, 40)
  assert.deepEqual(drawdownRange(daily, 'nav', longest), { peak: 99, trough: 102, recovery: null, end: 105, duration: 6 })
  assert.equal(drawdownRange(daily, 'realized_equity', longest).trough, 104)
  assert.equal(drawdownRange(daily.slice(0, 100), 'nav', longest), null)
  assert.equal(drawdownRange(daily, 'nav', { ...pct, recovered_at: null }), null)
  assert.equal(drawdownRange(daily, 'nav', null), null)
})

test('年度以期初和上年末衔接，按月限制明细，分布保留缺值，无盈利不算贡献', async () => {
  const { yearsOf, distribution, tradeShares, inMonth } = await load('utils/report.ts')
  const rows = [['2023-12-29','110','0.1'],['2024-02-01','110','0'],['2024-02-02','99',null]]
    .map(([as_of, nav, daily_return]) => ({ as_of, nav, daily_return }))
  assert.deepEqual(yearsOf(rows, '100').map(y => [y.year, Number(y.value)]), [['2023',0.1],['2024',-0.1]])
  assert.equal(yearsOf(rows, '0')[0].value, null)
  assert.deepEqual(distribution(rows).map(r => r.count), [0,0,0,1,0,0,1,1])
  assert.deepEqual(tradeShares([{realized_pnl:'0'}, {realized_pnl:'-1'}]), [null,null])
  assert.deepEqual(tradeShares([{realized_pnl:'1'}, {realized_pnl:'3'}, {realized_pnl:'-1'}]).map(x=>x && Number(x)), [0.25,0.75,null])
  assert.equal(inMonth({entry_time:'2024-01-20',exit_time:'2024-02-03'},'2024-02'),true)
  assert.equal(inMonth({session_ts:'2024-02-03'},'2024-01'),false)
  assert.equal(inMonth({as_of:'2024-02-03'},null),true)
})

test('同日多批次、分笔平仓与止损更新只用原始价格，缺参无均线', async () => {
  const { overlays, maPeriods, replayStatus } = await load('utils/replay.ts')
  const a = '2024-01-01', b = '2024-01-02', c = '2024-01-03'
  const positions = [1,2].flatMap(lot_id => [a,b].map(as_of => ({lot_id, as_of, entry_time:a,
    entry_price:'10', initial_stop:'7', current_stop:as_of === a ? '7' : '8', remaining_qty:10})))
  const trades = [2,3].map((qty,i) => ({lot_id:1, entry_time:a, exit_time:c, entry_price:'10',
    exit_price:String(11+i), qty, realized_pnl: i ? '-1' : '1'}))
  const lines = overlays(positions, trades, [a,b,c])
  assert.deepEqual(lines.filter(l=>l.kind==='trade').map(l=>[l.lot,l.qty,l.tone]), [[1,2,'up'],[1,3,'down']])
  assert.equal(lines.find(l=>l.lot===2 && l.kind==='holding').to,b)
  assert.ok(lines.some(l=>l.kind==='stop' && l.lot===1 && l.endPrice===8))
  assert.equal(overlays([],trades,[a,b]).length,0)
  assert.deepEqual(maPeriods({id:'dual-ma-long',version:'1',parameters:null}),[])
  assert.deepEqual(maPeriods({id:'dual-ma-long',version:'1',parameters:{fast_period:6,slow_period:20}}),[6,20])
  const report = {run_id:'A',instrument_key:'K',market_data:{snapshot_id:'original'},actual_sessions:{session_count:1}}
  const data = {run_id:'A',instrument_key:'K',recorded_snapshot_id:'original',snapshot_id:'original',status:'matched',bars:[{}]}
  assert.equal(replayStatus(report,data),'matched')
  for(const wrong of [{snapshot_id:'revision'},{recorded_snapshot_id:null},{bars:[{},{}]}])
    assert.equal(replayStatus(report,{...data,...wrong}),'unverified')
})

test('选择月份只保留有效观测，复盘默认平仓，清除后不复用日期、批次或执行序号', async () => {
  const { MonthScope } = await load('components/ReportPerformance.tsx')
  const { reportMonth, monthQuery, fullRange } = await load('utils/report.ts')
  const days = ['2024-01-31', '2024-02-01', '2024-02-29'].map(as_of => ({as_of}))
  const report = { actual_sessions: {first_session: days[0].as_of, last_session: days[2].as_of, session_count: 3},
    metrics:{monthly_returns:[{month:'2024-01'},{month:'2024-02'}]}}
  assert.equal(reportMonth(report, new URLSearchParams('month=2024-03')),null)
  const path = '/?section=performance&month=2024-02&ledger=executions&seq=55&lot=7&date=2024-02-29'
  const html = render(MonthScope, {report, days}, path)
  assert.match(html,/2024-02-01 至 2024-02-29 · 2 个会话/)
  assert.match(html,/href="\/\?section=trades&amp;month=2024-02"/)
  assert.doesNotMatch(html,/ledger=|seq=|lot=|date=/)
  assert.equal(monthQuery(new URLSearchParams('section=trades&month=2024-02&date=2024-02-01&ledger=daily'), null,'trades'),
    '?section=trades&ledger=daily')
  assert.equal(fullRange([days[0],days[0],days[2]],report),false)
  assert.match(render(MonthScope,{report, days:days.slice(0,2)},path),/实际会话范围待核实/)
})

test('旧包不补回撤区间与均线，不把无止损依据的在场记录补成交易', async () => {
  const { maPeriods, overlays, replayStatus } = await load('utils/replay.ts')
  const a = [{as_of:'2024-01-01',nav:'100',realized_equity:'100',initial_capital:'100'}]
  const report = {actual_sessions:{first_session:a[0].as_of,last_session:a[0].as_of,session_count:1},
    metrics:{values:{max_asset_drawdown_pct:'0'},unavailable:{}}}
  const html = render(EquityChart,{a,report})
  assert.match(html,/无回撤/)
  assert.match(html,/区间依据未记录或不完整/)
  assert.doesNotMatch(html,/截至 .* 未恢复/)
  assert.deepEqual(maPeriods({id:'dual-ma-long',version:'2',parameters:{fast_period:5,slow_period:20}}),[])
  const pos = {lot_id:1,as_of:a[0].as_of,entry_time:a[0].as_of,entry_price:'10',current_stop:'8',initial_stop:null}
  assert.deepEqual(overlays([pos], [], [pos.as_of]).map(l=>l.kind),['holding'])
  const data = {run_id:'A',instrument_key:'K',bars:[{}],status:'matched',snapshot_id:'x',recorded_snapshot_id:'x'}
  assert.equal(replayStatus({...report,run_id:'A',instrument_key:'K'},data),'unverified')
  assert.equal(replayStatus({...report,run_id:'A',instrument_key:'L'},data),'unavailable')
})

test('启动优先直达地址，保留 A/B 顺序和报告位置，重置偏好不碰研究资料', async () => {
  const { startupPath, saveLocation, readPreferences } = await load('stores/preferencesStore.ts')
  const research = ['newone.layout.draw.v1.600000.XSHG.d', 'newone.layout.range.v1.600000.XSHG.d',
    'newone.backtest-drafts.v1', 'newone.workbench.v1', 'newone.layout.watch.v1',
    'newone.strategy-plans.v1.["dual-ma-long","1"]', 'newone.backtest-intent.v1',
    'newone.backtest-recovery.v1', 'newone.unconfirmed-publication.v1']
  const saved = new Map(research.map(k => [k, 'original']))
  const local = {getItem:k=>saved.get(k),setItem:(k,v)=>saved.set(k,v),removeItem:k=>saved.delete(k)}
  globalThis.localStorage = local
  try {
    const prefs = usePreferencesStore.getState()
    prefs.change({ startup: 'last', grid: false, crosshair: false, defaultPeriod: '1m' })
    const pair = '/backtests/compare?base_run_id=B&candidate_run_id=A&focus=execution'
    saveLocation(pair + '&secret=unsafe')
    assert.equal(startupPath('/'),pair)
    assert.equal(startupPath('/data?tab=quality'),'/data?tab=quality')
    assert.equal(startupPath('/?direct=1'),'/?direct=1')
    const path = '/backtests/reports/A?section=trades&ledger=executions&seq=3'
    saveLocation(path)
    assert.equal(startupPath('/'),path)
    for (const bad of ['//elsewhere/market','https://elsewhere','/unknown','/backtests/reports/..']) {
      saveLocation(bad)
      assert.equal(startupPath('/'),path)
    }
    prefs.setRailCollapsed(true)
    assert.equal(readPreferences().railCollapsed,true)
    prefs.change({rememberRail:false})
    assert.equal(readPreferences().railCollapsed,false)
    assert.equal(readPreferences().defaultPeriod,'1m')
    prefs.reset()
    assert.equal(startupPath('/'),'/')
    const defaults = readPreferences()
    assert.deepEqual([defaults.startup, defaults.rememberRail, defaults.railCollapsed, defaults.defaultPeriod,
      defaults.grid, defaults.crosshair], ['home',true,false,'d',true,true])
    for (const key of research) assert.equal(saved.get(key), 'original', key)
    local.setItem=()=>{throw Error('quota')}
    prefs.change({startup:'market'})
    assert.equal(usePreferencesStore.getState().temporary,true)
    assert.equal(usePreferencesStore.getState().startup,'market')
  } finally { delete globalThis.localStorage }
})
