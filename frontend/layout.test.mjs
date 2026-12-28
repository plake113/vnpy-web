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
const { http } = await load('api/client.ts')
const { coverageQuery } = await load('components/DataCheck.tsx')
const { getBars, getDirectory, getRawBars } = await load('api/market.ts')
const { matching, emptyFilter, selectRows, verifyBars, movingAverages } = await load('utils/market.ts')
const { clampSize, readPreference, remember } = await load('hooks/useLayout.ts')
const { default: App } = await load('App.tsx')
const signal = new AbortController().signal
const instrument_key = '600000.XSHG'
const query = coverageQuery({ instrument_key, interval: '1m', start_date: '2024-01-02', end_date: '2024-01-02' })
function bar(i) {
  const datetime = new Date(Date.UTC(2024, 0, 2, 1, 31 + i + (i >= 120 ? 90 : 0))).toISOString()
  return { instrument_key, interval: '1m', datetime, open_price: 1, high_price: 1, low_price: 1, close_price: 1, volume: 1 }
}
const response = (config, data) => ({ config, status: 200, headers: {}, data })

test('上海自然日与 240 根分钟线跨页，午休不补柱，末日 15 点保留', async () => {
  const params = new URLSearchParams(query)
  assert.equal(params.get('start'), '2024-01-01T16:00:00.000Z')
  assert.equal(params.get('end'), '2024-01-02T16:00:00.000Z')
  const rows = Array.from({ length: 240 }, (_, i) => bar(i))
  http.defaults.adapter = async config => {
    const { page, page_size } = config.params
    assert.equal(config.url, '/market/bars?' + query)
    return response(config, { page, page_size, items: rows.slice((page-1)*page_size, page*page_size),
      total: 240, pages: Math.ceil(240/page_size) })
  }
  const result = await getBars(query, signal)
  assert.deepEqual(result, rows)
  const series = movingAverages(result.map((row, i) => ({ ...row, close_price: i + 1 })))
  assert.deepEqual(series.map(s => s.period), [5, 10, 20, 60])
  for (const { period, values } of series) {
    assert.ok(values.slice(0, period - 1).every(v => v === null))
    for (const i of [period - 1, 99, 100, 120, 200, 239]) {
      assert.equal(values[i], i + 1 - (period - 1) / 2)
    }
  }
  assert.equal(result[119].datetime, '2024-01-02T03:30:00.000Z')
  assert.equal(result[120].datetime, '2024-01-02T05:01:00.000Z')
  assert.equal(result.at(-1).datetime, '2024-01-02T07:00:00.000Z')
})

test('拒绝换键、换周期、越界、乱序、重复与残缺原始页，空数据正常', async () => {
  for (const rows of [[bar(1), bar(1)], [bar(2), bar(1)], [bar(1400)], [{ ...bar(1), interval: 'd' }],
    [{ ...bar(0), instrument_key: '600000.XSHE' }]]) assert.throws(() => verifyBars(rows, query))
  assert.deepEqual(verifyBars([], query), [])
  http.defaults.adapter = async c => response(c, { page: 1, page_size: 20, items: [bar(0)], total: 25 })
  await assert.rejects(getRawBars(query + '&page=1&page_size=20', signal))
})

test('目录拒绝跨页重复，筛选按完整标的，选中本页不覆盖其他页', async () => {
  const row = { instrument_key, exchange: 'XSHG', name: '甲', coverage: [{ interval: 'd' }] }
  const other = { ...row, instrument_key: '600000.XSHE', exchange: 'XSHE' }
  http.defaults.adapter = async c => response(c, { page: c.params.page, pages: 2, total: 2,
    items: [row], scope: 'published_ts_major', metadata_available: false })
  await assert.rejects(getDirectory('', signal))
  assert.deepEqual(matching([row, other], { ...emptyFilter, search: '甲', market: 'XSHG', period: 'd' }), [row])
  const both = selectRows(new Set(), [row, other], true)
  assert.deepEqual([...selectRows(both, [row], false)], [other.instrument_key])
  assert.equal(both.size, 2)
})

test('布局偏好与运行地址分离，收窄不覆盖之前的大小', () => {
  const values = new Map()
  globalThis.localStorage = { getItem: k => values.get(k), setItem: (k,v) => values.set(k,v) }
  remember('watchWidth', '320')
  assert.equal(clampSize(Number(readPreference('watchWidth')), 216, 280), 280)
  assert.equal(clampSize(Number(readPreference('watchWidth')), 216, 500), 320)
  delete globalThis.localStorage
  assert.equal(readPreference('watchWidth'), null)
  const html = renderToStaticMarkup(createElement(MemoryRouter, {
    initialEntries: ['/backtests/compare?base_run_id=z&candidate_run_id=a'],
  }, createElement(App)))
  assert.match(html, /报告对比 · A z \/ B a/)
  for (const label of ['折叠侧栏','显示设置','快捷命令','系统状态','任务','通知','切换到深色']) {
    assert.ok(html.includes('aria-label="' + label + '"'))
  }
  assert.doesNotMatch(html, /Idempotency-Key|watchWidth/)
})
