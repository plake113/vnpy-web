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
