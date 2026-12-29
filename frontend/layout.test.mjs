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

test('按实际缺口、未知日历和无批次证据分别解释人工处理步骤', async () => {
  const { Guidance } = await load('components/Inspection.tsx')
  const advice = (interval, status, evidence = 'verified') => renderToStaticMarkup(createElement(Guidance, {
    data: { interval, days: [{ status }], evidence, rows: 2 },
  }))
  assert.match(advice('d', 'missing'), /日线缺失/)
  assert.match(advice('1m', 'incomplete'), /分钟不完整.*午休/)
  assert.match(advice('d', 'complete', 'unknown'), /不复权证据.*原始/)
  assert.doesNotMatch(advice('d', 'unknown'), /日线缺失/)
  assert.match(advice('d', 'unknown'), /参考日历/)
})

test('维护记录只展示可核实操作与北京时间实际写入范围，重查沿用周期及首尾日', async () => {
  const { BatchList } = await load('components/Inspection.tsx')
  const batch = { instrument_key, interval: '1m', source: 'XT', batch_id: 'ib-a', written_rows: 2,
    recorded_at: '2024-02-02T03:00:00Z', actual_start: '2024-01-31T07:00:00Z',
    actual_end: '2024-02-01T01:31:00Z', operation: 'sync', evidence_type: 'provider_parameter', adjustment_mode: 'none' }
  const html = renderToStaticMarkup(createElement(MemoryRouter, null,
    createElement(BatchList, { history: true, items: [batch, { ...batch, batch_id: 'ib-b', operation: 'unknown' }] })))
  assert.match(html, /历史同步/)
  assert.match(html, /操作待核实/)
  assert.match(html, /2024-01-31 15:00/)
  assert.match(html, /2024-02-01 09:31/)
  assert.match(html, /tab=quality.*instrument_key=600000.XSHG.*interval=1m.*start_date=2024-01-31.*end_date=2024-02-01/)
  assert.doesNotMatch(html, /已合并|修复成功/)
})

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
  const checks = { [row.instrument_key]: { interval: '1m', status: 'passed' } }
  assert.deepEqual(matching([row, other], { ...emptyFilter, status: 'passed' }, checks), [row])
  assert.deepEqual(matching([row, other], { ...emptyFilter, status: 'unchecked' }, checks), [other])
  assert.deepEqual(matching([row], { ...emptyFilter, period: 'd', status: 'passed' }, checks), [])
  assert.deepEqual(matching([row], { ...emptyFilter, period: 'd', status: 'expired' }, checks), [row])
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

test('额外指标默认关闭，完整窗口起算，MACD 先预热慢线再预热信号', async () => {
  const { defaults, calculate, validate } = await load('utils/indicators.ts')
  const rows = [1,2,3,4,5].map((close_price,i) => ({...bar(i), close_price,high_price:close_price,low_price:close_price}))
  const layers = defaults()
  assert.deepEqual(layers.filter(l=>l.enabled).map(l=>l.id), ['MA5','MA10','MA20','MA60','VOL'])
  const series = (id, params) => calculate(rows,{...layers.find(l=>l.id===id),params,enabled:true}).map(l=>l.values)
  assert.deepEqual(series('EMA',[3])[0],[null,null,2,3,4])
  assert.deepEqual(series('BOLL',[2,2]).map(v=>v[1]),[1.5,2.5,0.5])
  assert.deepEqual(series('MACD',[2,3,2]).map(v=>v[3]),[0.5,0.5,0])
  assert.deepEqual(series('RSI',[2])[0],[null,null,100,100,100])
  assert.deepEqual(series('KDJ',[2,2,2]).map(v=>v[1]),[75,62.5,100])
  assert.match(validate({...layers.find(l=>l.id==='MACD'),params:[9,6,2]}),/快/)
  assert.match(validate({...layers[0],params:[0]}),/周期/)
})

test('自选分组与访问记录独立，移动不复制，失效的组名和重复添加有反馈', async () => {
  const { updateWatch, newWatch } = await load('utils/watch.ts')
  const a='600000.XSHG', b='600000.XSHE'
  let state = newWatch()
  const apply = (type,value,target) => state=updateWatch(state,{type,value,target})
  apply('add',a); apply('add',b)
  assert.throws(()=>apply('add',a),/已在/)
  assert.throws(()=>apply('rename','  '),/名称/)
  apply('move',b,a); apply('new','组二'); apply('add',a); apply('rename','跟踪')
  apply('visit',a); apply('visit',b); apply('visit',a); apply('remove',a)
  assert.deepEqual(state.recent,[a,b])
  assert.deepEqual(state.groups.map(g=>g.keys),[[b,a],[]])
})

test('测量首尾按时间排序，方向相反时价差取反，选区只恢复实际存在的两端', async () => {
  const { measure, restoreRange, dailyValues } = await load('utils/drawings.ts')
  const a = { time:bar(1).datetime,price:11 }, b = { time:bar(3).datetime,price:13 }
  assert.deepEqual(measure(a,b),{start:a.time,end:b.time,delta:2})
  assert.deepEqual(measure(b,a),{start:a.time,end:b.time,delta:-2})
  assert.deepEqual(restoreRange([b.time,a.time],[bar(1),bar(2),bar(3)]),[a.time,b.time])
  assert.deepEqual(restoreRange([b.time,a.time],[bar(1),bar(2)]),[])
  assert.deepEqual(dailyValues(instrument_key,[]),{instrument_key})
  assert.deepEqual(dailyValues(instrument_key,[a.time,b.time]),{instrument_key,start_date:'2024-01-02',end_date:'2024-01-02'})
})

test('区间检查只读且绑定标的、周期和申请区间，拒绝串标及日期错位', async () => {
  const { getInspection } = await load('api/market.ts')
  const params={instrument_key,interval:'1m',start_date:'2024-01-02',end_date:'2024-01-02'}
  const result={...params,days:[{day:params.start_date,actual:0}],rows:0,batches:[]}
  http.defaults.adapter=async config=>{
    assert.equal(config.method,'get')
    assert.equal(config.url,'/market/inspection')
    return response(config,result)
  }
  const key=new URLSearchParams(params).toString()
  assert.equal((await getInspection(key,signal)).instrument_key,instrument_key)
  result.instrument_key='600000.XSHE'
  await assert.rejects(getInspection(key,signal))
  result.instrument_key=instrument_key
  result.days[0].day='2024-01-03'
  await assert.rejects(getInspection(key,signal))
})

test('分页读取的行情与核查使用同一量价校验值，单根修订也能识别',async()=>{
  const { barsChecksum }=await load('utils/market.ts')
  const row={datetime:'2024-01-02T05:20:00.000Z',open_price:10,high_price:10,low_price:10,close_price:10,volume:100,turnover:1000}
  assert.equal(barsChecksum([row]),4239722140)
  assert.notEqual(barsChecksum([row]),barsChecksum([{...row,volume:101}]))
})
