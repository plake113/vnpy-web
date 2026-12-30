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
const { recentRuns, taskEvents, mergeEvents, destination } = await load('utils/workbench.ts')
const { useWorkbench } = await load('stores/workbenchStore.ts')
const { shortcut } = await load('hooks/useLayout.ts')
const { http } = await load('api/client.ts')
const { allReports, allTasks } = await load('api/backtests.ts')
const { getInventory } = await load('api/market.ts')
const { Inventory } = await load('pages/ResearchPage.tsx')
await load('components/SectionArt.tsx')
const { FirstSteps, RecentList } = await load('pages/WorkbenchPage.tsx')
const { navPoints, SummaryFigures } = await load('components/RunPreview.tsx')
const render = (c, props) => renderToStaticMarkup(createElement(MemoryRouter, {}, createElement(c, props)))
const signal = new AbortController().signal
const stamp = n => new Date(Date.UTC(2024, 0, 1, 0, 0, n)).toISOString()
const task = (n, status = 'succeeded') => ({
  task_id: 't' + n, run_id: status === 'succeeded' ? 'r' + n : null, status,
  strategy_id: 'ma', strategy_version: '1', instrument_key: '600000.XSHG',
  created_at: stamp(n), finished_at: status === 'running' ? null : stamp(n + 1),
})
const report = n => ({ run_id: 'r' + n, created_at: stamp(n), strategy: { id: 'ma', version: '1' }, instrument_key: '600000.XSHG' })

test('两侧跨页，按显式运行标识合并，先筛选再取五条，保留无任务的 CLI 报告', async () => {
  const reports = Array.from({ length: 102 }, (_, i) => report(102 - i))
  const tasks = [task(104,'running'),task(103,'failed'), ...reports.slice(1).map((_,i) => task(101-i)),task(0,'interrupted')]
  const pages = []
  http.defaults.adapter = async config => {
    assert.equal(config.method, 'get')
    const { page, page_size } = config.params
    pages.push(page)
    const list = config.url === '/backtests' ? reports : tasks
    return { config, status: 200, data: { page, page_size, pages: 2, total: list.length,
      items: list.slice((page-1)*page_size, page*page_size) } }
  }
  const r = await allReports('', signal)
  const t = await allTasks('', signal)
  assert.deepEqual(pages, [1,2,1,2])
  const rows = recentRuns(r,t,'全部')
  assert.deepEqual(rows.map(x=>x.id), ['task:t104','task:t103','run:r102','run:r101','run:r100'])
  assert.deepEqual(recentRuns(r,t,'需处理').map(x=>x.id), ['task:t103','task:t0'])
  assert.deepEqual(recentRuns(r,t,'已完成').map(x=>x.run), ['r102','r101','r100','r99','r98'])
  const html = render(RecentList,{ rows })
  assert.match(html, /task_id=t104.*任务详情.*task_id=t103.*查看原因.*reports\/r102.*查看报告/)
  http.defaults.adapter = async () => { throw new Error('offline') }
  await assert.rejects(allReports('', signal), e => e.code === 'INCOMPLETE_PAGE')
})

test('同毫秒内按微秒排序，不以配置和时间合并，缺失发布包仍保留原引用', () => {
  const rows = recentRuns([{...report(2),created_at:'2024-01-01T00:00:01.000009Z'}],
    [{...task(1),created_at:'2024-01-01T00:00:01.000001Z'}], '全部')
  assert.deepEqual(rows.map(r=>r.run), ['r2','r1'])
  assert.equal(recentRuns([],[{...task(1,'running'),run_id:'reserved'}], '全部')[0].run, undefined)
})

test('通知仅按实际终态生成，已读不改变任务，重复轮询不重置，最多一百条', () => {
  const tasks = Array.from({length:101}, (_,i)=>task(i))
  const current = mergeEvents([],taskEvents(tasks))
  assert.equal(current.length,100)
  assert.equal(destination(current[0]),'/backtests/reports/r100')
  assert.equal(taskEvents([task(101,'running')]).length,0)
  current[0].read = true
  assert.deepEqual(mergeEvents(current,taskEvents(tasks)),current)
  assert.equal(tasks[100].status,'succeeded')
  assert.match(destination(taskEvents([task(9,'failed')])[0]), /task_id=t9/)
})

test('收藏按运行去重，清除失效收藏不改最近访问和已读历史，存储失败降级', () => {
  const values = new Map()
  globalThis.localStorage = { getItem:k=>values.get(k), setItem:(k,v)=>values.set(k,v) }
  const store = useWorkbench.getState
  try {
    for (const id of ['same-a','same-b','same-a']) store().favorite(id,true)
    assert.deepEqual(store().favorites,['same-a','same-b'])
    for (const kind of ['draft','report','task']) {
      store().visit({ kind,id:kind+'-id' })
      store().sync()
      assert.equal(store().recent.id,kind+'-id')
    }
    store().notify(taskEvents([task(7)]))
    store().markRead()
    store().favorite('same-b',false)
    store().sync()
    assert.equal(store().events[0].read,true)
    assert.equal(store().recent.id,'task-id')
    localStorage.setItem = () => { throw new Error('quota') }
    store().favorite('x',true)
    assert.equal(store().temporary,true)
    assert.deepEqual(store().favorites,['x','same-a'])
    assert.equal(values.size,1)
  } finally { delete globalThis.localStorage }
})

test('只以完整逐日序列作缩略图，净值真实零与未定义回撤分开', () => {
  const days = [{as_of:stamp(1),nav:'100'}, {as_of:stamp(90001),nav:'0'}]
  const sessions = { first_session:days[0].as_of,last_session:days[1].as_of,session_count:2 }
  assert.deepEqual(navPoints(days,sessions).map(p=>p.value),[100,0])
  assert.equal(navPoints(days.slice(0,1),sessions),null)
  assert.equal(navPoints(days,{...sessions,session_count:3}),null)
  assert.equal(navPoints(days.reverse(),sessions),null)
  const html = render(SummaryFigures,{report:{ metrics:{ values:{nav_total_return:'0',sharpe:55},
    unavailable:{max_asset_drawdown_pct:'无有效峰值'},metric_units:{nav_total_return:'return'} } }})
  assert.match(html,/总收益率.*0\.00%.*最大资产回撤率.*无有效峰值/)
  assert.doesNotMatch(html,/夏普|55/)
})

test('快捷键避让输入法、已处理事件和重复按键，首次引导只开放三个起点', () => {
  assert.equal(shortcut({key:'K',ctrlKey:true}),'commands')
  assert.equal(shortcut({key:'k',metaKey:true}),'commands')
  assert.equal(shortcut({key:'L',ctrlKey:true,shiftKey:true}),'sidebar')
  assert.equal(shortcut({key:'?'}),'help')
  for (const extra of [{keyCode:229},{isComposing:true},{defaultPrevented:true},{repeat:true},{altKey:true}]) {
    assert.equal(shortcut({key:'k',ctrlKey:true,...extra}),undefined)
  }
  const html = render(FirstSteps)
  assert.match(html,/检查数据.*浏览策略.*配置回测/)
  assert.doesNotMatch(html,/收益率|取消任务|确认提交<\/button>/)
})

test('全库日线空、分钟跨月和缺证据，错误响应不降级为空库', async () => {
  const bars = ['01','02'].map(m=>({month:'2024-'+m,rows:1001,
    first_ts:'2024-'+m+'-02T01:31:00Z',last_ts:'2024-'+m+'-02T07:00:00Z'}))
  http.defaults.adapter = async config => ({ config, status:200, data:{daily:null,bars} })
  const html = render(Inventory,await getInventory('',signal))
  assert.match(html,/暂无日线.*2024-01.*1,001.*09:31:00.*2024-02.*15:00:00.*待核实/)
  http.defaults.adapter = async config => ({ config,status:200,data:{bars:[]} })
  await assert.rejects(getInventory('',signal))
})

test('真实任务与故障通知分类开关、持续故障去重、重新出现和已读持久化', async () => {
  const { usePreferencesStore } = await load('stores/preferencesStore.ts')
  const previous = usePreferencesStore.getState()
  const values = new Map()
  globalThis.localStorage = { getItem:k=>values.get(k), setItem:(k,v)=>values.set(k,v) }
  const store = useWorkbench.getState
  try {
    useWorkbench.setState({temporary:false})
    store().sync()
    store().notify(taskEvents(Array.from({length:101},(_,i)=>task(i))))
    assert.equal(store().events.length,100)
    usePreferencesStore.setState({completed:false,connection:false})
    store().notify(taskEvents([task(102),task(103,'failed')]))
    store().observe('服务连接',false)
    usePreferencesStore.setState({completed:true,connection:true})
    store().notify(taskEvents([task(102),task(103,'failed')]))
    store().observe('服务连接',false)
    assert.equal(store().events[0].taskId,'t103')
    assert.ok(!store().events.some(e=>e.taskId==='t102'))
    store().observe('服务连接',true)
    store().observe('服务连接',false)
    const connection=store().events[0]
    assert.equal(destination(connection),null)
    store().markRead(connection.id)
    store().sync()
    store().observe('服务连接',false)
    assert.equal(store().events[0].read,true)
    http.defaults.adapter = async () => ({data:{daily:null,bars:'bad'}})
    await assert.rejects(getInventory('',signal))
    await assert.rejects(getInventory('',signal))
    assert.equal(destination(store().events.find(x=>x.category==='market')),'/data')
    assert.equal(store().events.filter(x=>x.category==='market').length,1)
    assert.equal(store().events.filter(x=>!x.read).length,99)
    store().markRead()
    store().sync()
    assert.equal(store().events.filter(x=>!x.read).length,0)
    assert.equal(store().events.length,100)
  } finally { delete globalThis.localStorage; usePreferencesStore.setState(previous) }
})

test('系统状态区分检查中、中断和 HTTP 200 降级，名额占用不是故障', async () => {
  const { systemLabel } = await load('hooks/useApiHealth.ts')
  const { SystemStatus } = await load('components/SystemStatus.tsx')
  const health = {data:{status:'ok',version:'1.2.3'},checkedAt:stamp(2)}
  const ready = {data:{status:'ready',database:'ok'},checkedAt:stamp(3)}
  const monitor = {active:task(1,'running'),checked:{items:[task(1,'running')],at:stamp(4)}}
  assert.equal(systemLabel({},{}),'检查中')
  assert.equal(systemLabel({error:{}},ready),'连接中断')
  assert.equal(systemLabel(health,{data:{status:'degraded',database:'unavailable'}}),'部分异常')
  assert.equal(systemLabel(health,ready,true),'部分异常')
  const label = systemLabel(health,ready)
  assert.equal(label,'正常')
  const html=render(SystemStatus,{health,ready,label,monitor})
  for(const value of ['未确认','1.2.3','占用','t1','08:00:02','08:00:03','08:00:04']) assert.ok(html.includes(value),value)
})

test('首次骨架与查询异常各自提供恢复入口，不泄露请求原文', async () => {
  const { QueryState, RefreshStatus }=await load('components/BacktestShared.tsx')
  const props={name:'回测报告列表',retry:()=>{}}
  assert.match(render(QueryState,props),/skeleton/)
  const error={status:404,code:'D:/secret',message:'Bearer token',requestId:'C:/secret'}
  const html=render(RefreshStatus,{...props,error,updatedAt:stamp(1)})
  assert.match(html,/上次成功/)
  assert.match(html,/找不到/)
  assert.match(html,/重试/)
  assert.doesNotMatch(html,/secret|Bearer|暂无/)
  assert.match(render(QueryState,{...props,error:{...error,code:'BACKTEST_RESULT_SCHEMA_UNSUPPORTED'}}),/不支持该结果包版本/)
})

test('旧通知按明确运行引用补分类，保留已读和收藏，主动取消读取不报故障', async () => {
  const events=taskEvents([task(8),task(9,'failed')]).map(({category,...event})=>({...event,read:true}))
  const key='newone.workbench.v1'
  const values=new Map([[key,JSON.stringify({favorites:['r8'],recent:null,events})]])
  globalThis.localStorage={getItem:k=>values.get(k),setItem:(k,v)=>values.set(k,v)}
  const store = useWorkbench.getState
  try {
    useWorkbench.setState({temporary:false})
    store().sync()
    assert.deepEqual(store().events.map(e=>e.category),['completed','task'])
    assert.equal(destination(store().events[0]),'/backtests/reports/r8')
    const abort=new AbortController()
    abort.abort()
    await assert.rejects(getInventory('',abort.signal))
    store().notify(taskEvents([task(9,'failed'),task(8)]))
    assert.deepEqual(store().favorites,['r8'])
    assert.deepEqual(store().events.map(e=>e.read),[true,true])
    assert.deepEqual(store().faults,[])
  } finally { delete globalThis.localStorage }
})
