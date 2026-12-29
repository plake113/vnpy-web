import assert from 'node:assert/strict'
import { after, beforeEach, test } from 'node:test'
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
const { ApiError } = await load('utils/errors.ts')
const { buildRequest, configIssues, emptyConfig, fromTask, fromReport, parameterIssues, selectVersion, serverIssues } =
  await load('utils/configuration.ts')
const { readDrafts, saveDraft, deleteDraft, readIntent, readRecovery } = await load('utils/researchStorage.ts')
const { useWorkflow, draftEditor } = await load('stores/workflowStore.ts')
const { useAppStore } = await load('stores/appStore.ts')
const { validateRun, getStrategies } = await load('api/workflow.ts')
const { getDaily } = await load('api/backtests.ts')
const { closingEvents, equityRows } = await load('utils/ledger.ts')
const { ComparisonDetails } = await load('pages/BacktestComparePage.tsx')
const { TaskContent } = await load('components/BacktestTask.tsx')
const { PendingNotice } = await load('components/ResearchActions.tsx')
const { coverageQuery } = await load('components/DataCheck.tsx')

const render = (component, props) => renderToStaticMarkup(createElement(MemoryRouter, null, createElement(component, props)))
const strategy = {
  strategy_id: 'dual-ma-long', strategy_version: '1',
  parameters: ['fast_period', 'slow_period'].map((name, i) => ({ name, required: true, value_type: 'integer', minimum: i + 1 })),
  constraints: [{ code: 'fast_lt_slow', parameters: ['fast_period', 'slow_period'] }],
}
const form = {
  ...emptyConfig, ...selectVersion(strategy), strategy_parameters: { fast_period: '5', slow_period: '20' },
  instrument_key: '600000.XSHG', start_date: '2024-01-01', end_date: '2024-01-24',
  initial_capital: '100000.00000000000000000100', risk_free_rate_annual: '0', lookback_bars: '21',
  min_trade_unit: '100', slippage: '0', fee_per_unit: '0',
}
const request = () => buildRequest(form, strategy)
const editor = { id: 'e1', config: form, origin: '策略', name: '部分填写' }
const store = useWorkflow.getState
const signal = new AbortController().signal
const response = (config, data, status = 200) => ({ config, data, headers: {}, status })
const storage = new Map()
beforeEach(() => {
  storage.clear()
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: {
    getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k),
  } })
  useWorkflow.setState(useWorkflow.getInitialState(), true)
  useAppStore.setState(useAppStore.getInitialState(), true)
  http.defaults.adapter = () => { throw new Error('意外请求') }
})

test('参数声明约束两个关联字段，切换版本清空参数与窗口，不允许混入未知项', () => {
  const invalid = parameterIssues(strategy, { fast_period: '20', slow_period: '20' })
  assert.deepEqual(Object.keys(invalid), ['strategy_parameters.fast_period', 'strategy_parameters.slow_period'])
  assert.equal(Object.keys(parameterIssues(strategy, {})).length, 2)
  assert.throws(() => buildRequest({ ...form, strategy_parameters: { ...form.strategy_parameters, extra: '0' } }, strategy))
  assert.throws(() => buildRequest(form, { ...strategy, strategy_version: '2' }))
  const smoke = { strategy_id: 'smoke-long', strategy_version: '1', parameters: [], constraints: [] }
  const changed = { ...form, ...selectVersion(smoke) }
  assert.equal(changed.lookback_bars, '')
  assert.deepEqual(buildRequest({ ...changed, lookback_bars: '1' }, smoke).strategy_parameters, {})
})

test('十进制按原始精度检查闭区间，零费用有效，手动价格必须为正，自动价格省略', () => {
  const decimal = { ...strategy, constraints: [], parameters: [
    { name: 'threshold', required: true, value_type: 'decimal', minimum: '0.1', maximum: '0.100000000000000001' },
  ] }
  const params = { threshold: '0.1000000000000000010' }
  assert.deepEqual(buildRequest({ ...form, strategy_parameters: params }, decimal).strategy_parameters, params)
  for (const threshold of ['0.100000000000000002', '0.099999999999999999', 'Infinity', 'NaN']) {
    assert.ok(parameterIssues(decimal, { threshold })['strategy_parameters.threshold'])
  }
  const body = request()
  assert.equal(body.initial_capital, form.initial_capital)
  assert.equal(body.fee_per_unit, '0')
  assert.equal(Object.hasOwn(body, 'price_tick'), false)
  for (const [key, value] of Object.entries({
    price_tick: '0', initial_capital: '0', slippage: '-1', min_trade_unit: '1.5', fee_per_unit: '-0.01',
    risk_free_rate_annual: '', start_date: '2024-02-31', end_date: '2023-01-01', instrument_key: '600000.SH',
  })) assert.ok(configIssues({ ...form, automatic_tick: false, [key]: value }, strategy)[key], key)
  assert.equal(buildRequest({ ...form, automatic_tick: false, price_tick: '0.0100' }, strategy).price_tick, '0.0100')
  const coverage = new URLSearchParams(coverageQuery({ ...form, interval: 'd' }))
  assert.equal(coverage.get('start'), '2023-12-31T16:00:00.000Z')
  assert.equal(coverage.get('end'), '2024-01-24T16:00:00.000Z')
})

test('只读预检请求不带提交键，保留较长窗口和自动价格，422 按字段定位', async () => {
  const sent = { ...request(), lookback_bars: 50 }
  http.defaults.adapter = async config => {
    assert.equal(config.url, '/backtest-tasks/validate')
    assert.equal(config.headers.has('Idempotency-Key'), false)
    assert.deepEqual(JSON.parse(config.data), sent)
    return response(config, { normalized_request: { ...sent, price_tick: null }, required_lookback_bars: 21,
      runtime_checks_required: ['contract_metadata'] })
  }
  const result = await validateRun(sent, signal)
  assert.equal(result.required_lookback_bars, 21)
  assert.equal(result.normalized_request.lookback_bars, 50)
  assert.equal(Object.hasOwn(sent, 'price_tick'), false)
  assert.equal(readIntent(), null)
  const details = [{ loc: ['body', 'lookback_bars'], msg: '不足' },
    { loc: ['body', 'strategy_parameters', 'slow_period'], msg: '需填写' }]
  assert.deepEqual(serverIssues({ status: 422, details }), { lookback_bars: '不足', 'strategy_parameters.slow_period': '需填写' })
})

test('草稿、恢复副本独立保存，丢弃、删除、恢复另存不影响其他草稿', () => {
  const partial = { ...form, end_date: '', source_run_id: 'cli-id' }
  const saved = saveDraft({ ...editor, config: partial })
  const other = saveDraft({ ...editor, id: 'e2' })
  store().begin(draftEditor(saved))
  store().change({ config: form })
  const copy = readRecovery()
  assert.deepEqual(copy.config, form)
  assert.deepEqual(readDrafts().find(d => d.id === editor.id).config, partial)
  store().finish()
  assert.equal(readRecovery(), null)
  assert.equal(readIntent(), null)
  deleteDraft(saved)
  assert.deepEqual(readDrafts(), [other])
  const restored = saveDraft(copy)
  assert.notEqual(restored.id, saved.id)
  assert.deepEqual(readDrafts(), [restored, other])
})

test('存储失败不能假报保存成功或发送不持久的提交', async () => {
  let calls = 0
  http.defaults.adapter = async config => { calls++; return response(config, { task_id: 'unexpected' }) }
  localStorage.setItem = () => { throw new Error('quota') }
  store().begin(editor)
  store().change({ name: '编辑中' })
  assert.equal(store().save(), false)
  assert.equal(store().dirty, true)
  assert.equal(store().editor.name, '编辑中')
  assert.equal(useAppStore.getState().toasts.some(t => t.tone === 'success'), false)
  await store().submit(request())
  assert.match(store().storageError, /没有发送/)
  assert.equal(calls, 0)
})

test('双击只发一次，首次回执丢失后刷新不自动重发，显式重放同键同配置，主动复跑使用新键', async () => {
  const submissions = []
  http.defaults.adapter = async config => {
    submissions.push({ url: config.url, key: config.headers.get('Idempotency-Key'), body: JSON.parse(config.data) })
    if (submissions.length === 1) throw new Error('断开')
    return submissions.length === 2 ? response(config, { task_id: 'original' }) : response(config, { task_id: 'new' }, 202)
  }
  store().begin(editor)
  const body = request()
  const first = store().submit(body)
  body.initial_capital = '1'
  await Promise.all([first, store().submit(request())])
  assert.equal(submissions.length, 1)
  assert.equal(submissions[0].url, '/backtest-tasks')
  assert.deepEqual(readIntent().request, request())
  useWorkflow.setState(useWorkflow.getInitialState(), true)
  store().sync()
  assert.equal(submissions.length, 1)
  const html = render(PendingNotice, store())
  assert.match(html, /提交待确认/)
  assert.ok(!html.includes(submissions[0].key))
  assert.equal(await store().submit(), 'original')
  assert.deepEqual(submissions[0], submissions[1])
  assert.equal(readIntent(), null)
  store().begin(editor)
  assert.equal(await store().submit({ ...request(), source_task_id: 'original' }), 'new')
  assert.notEqual(submissions[0].key, submissions[2].key)
  assert.equal(store().lastTask, 'new')
})

test('拒绝和冲突分别处理，冲突不允许另起意图，错误消息不进入页面诊断', async () => {
  store().begin(editor)
  let code = 'BACKTEST_TASK_BUSY'
  http.defaults.adapter = async () => { throw new ApiError({ code, status: 409, message: 'private' }) }
  await store().submit(request())
  assert.equal(readIntent(), null)
  assert.equal(store().lastTask, null)
  code = 'BACKTEST_IDEMPOTENCY_CONFLICT'
  await store().submit(request())
  const pending = readIntent()
  assert.ok(pending)
  await store().submit(request())
  assert.deepEqual(readIntent(), pending)
  const html = render(PendingNotice, store())
  assert.match(html, /不能改键重试/)
  assert.doesNotMatch(html, /private/)
})

test('发布待核对时编辑后仍禁止新提交，只有同一任务的服务端终态能解除', async () => {
  store().begin(editor)
  let sends = 0
  http.defaults.adapter = async config => {
    if (++sends === 1) throw new ApiError({ status: 503, code: 'BACKTEST_TASK_RECOVERY_REQUIRED',
      message: '发布待核对', details: { active_task_id: 'blocked' } })
    return response(config, { task_id: 'next' }, 202)
  }
  await store().submit(request())
  store().change({ name: '继续编辑' })
  await store().submit(request())
  assert.equal(sends, 1)
  assert.equal(readIntent(), null)
  store().observePublication({ task_id: 'other', status: 'succeeded', recovery_required: false })
  assert.equal(store().unconfirmedTask, 'blocked')
  store().observePublication({ task_id: 'blocked', status: 'publishing', recovery_required: false })
  assert.equal(store().unconfirmedTask, 'blocked')
  store().observePublication({ task_id: 'blocked', status: 'interrupted', recovery_required: false })
  assert.equal(await store().submit(request()), 'next')
})

test('仅终态任务开放复跑，来源仅保留直接任务或历史运行，旧包不补猜缺失字段', () => {
  const source = { task_id: 'source', request: { ...request(), source_run_id: 'older' }, progress: {},
    stage: null, created_at: '2024-01-01', updated_at: '2024-01-01' }
  const next = buildRequest(fromTask(source), strategy)
  assert.equal(next.source_task_id, 'source')
  assert.equal(Object.hasOwn(next, 'source_run_id'), false)
  for (const status of ['cancelled', 'failed', 'interrupted', 'succeeded', 'accepted', 'running', 'cancel_requested', 'publishing']) {
    const html = render(TaskContent, { task: { ...source, status, recovery_required: status === 'publishing' } })
    assert.equal(html.includes('修改并复跑'), ['cancelled', 'failed', 'interrupted', 'succeeded'].includes(status))
    assert.equal(html.includes('核查原区间'), ['failed', 'interrupted'].includes(status))
    if (status === 'publishing') assert.match(html, /发布待核对/)
    assert.doesNotMatch(html, /查看报告/)
  }
  const legacy = fromReport({ run_id: 'cli-old', strategy: { id: 'dual-ma-long', version: '0', parameters: null },
    initial_capital: '1000', requested_date_range: form, instrument_key: form.instrument_key })
  assert.equal(legacy.source_run_id, 'cli-old')
  assert.equal(legacy.strategy_version, '0')
  assert.deepEqual(legacy.strategy_parameters, {})
  assert.equal(legacy.price_tick, '')
  assert.ok(configIssues(legacy).strategy_id)
})

test('目录和逐日数据跨三页完整读取，第二页出错或截断时暂停展示并允许重新读取', async () => {
  let fail = true
  http.defaults.adapter = async config => {
    const { page, page_size } = config.params
    assert.equal(page_size, 100)
    if (page === 2 && fail) throw new ApiError({ code: 'HTTP_ERROR', message: 'failed', requestId: 'req2' })
    const items = Array.from({ length: page === 3 ? 1 : 100 }, (_, i) => 100 * (page - 1) + i)
    return response(config, { page, page_size, total: 201, pages: 3, items })
  }
  await assert.rejects(getDaily('run', signal), { code: 'INCOMPLETE_PAGE', requestId: 'req2',
    details: { page: 2, loaded: 100, total: 201 } })
  fail = false
  for (const rows of [await getDaily('run', signal), await getStrategies('', signal)]) {
    assert.equal(rows.length, 201)
    assert.deepEqual([rows[0], rows[99], rows[100], rows.at(-1)], [0, 99, 100, 200])
  }
  http.defaults.adapter = async config => response(config, { page: 1, pages: 1, page_size: 100, total: 2, items: [1] })
  await assert.rejects(getDaily('run', signal), { code: 'INCOMPLETE_PAGE' })
})

test('按实际日期对齐，缺日保持空白，平仓按批次和同日同价同量的出现顺序定位', () => {
  const day = n => ({ as_of: '2024-01-0' + n + 'T07:00:00Z' })
  const rows = equityRows([day(1), day(3)], [day(2), day(3)])
  assert.deepEqual(rows.map(r => [r.date, !!r.a, !!r.b]), [
    ['2024-01-01', true, false], ['2024-01-02', false, true], ['2024-01-03', true, true],
  ])
  const close = { exit_time: day(2).as_of, lot_id: 1, exit_price: '13.1', qty: 50 }
  const event = { session_ts: close.exit_time, lot_id: 1, price: '13.1', qty: 50, kind: 'close' }
  const events = [{ ...event, seq: 1, kind: 'skipped' }, { ...event, seq: 2, lot_id: 2 },
    { ...event, seq: 3 }, { ...event, seq: 4, kind: 'stop_loss' }]
  const matches = closingEvents([close, { ...close, lot_id: 2 }, close, close], events)
  assert.deepEqual(matches.map(e => e?.seq), [3, 2, 4, undefined])
})

test('可比且定义时采用服务端百分点差，单侧缺记录只提供另一侧跳转，信息不足不宣称相同', () => {
  const side = value => ({ status: 'defined', value })
  const item = { metric: 'nav_total_return', label: '总收益率', a: side('0.05'), b: side('0.07'),
    difference: '2', difference_unit: 'percentage_point', difference_status: 'computed' }
  const field = { status: 'same', field: 'x', label: '费用', a_value: '0', b_value: '0' }
  const event = { session_ts: '2024-01-22T07:00:00Z', seq: 101, kind: 'open' }
  const data = { base: { run_id: 'run-a' }, candidate: { run_id: 'run-b' }, conditions: [], reasons: [],
    status: 'comparable', strategy: { strategy_id: field, strategy_version: field, parameters: field, parameter_changes: [] },
    metrics: { items: [item], base_short_sample: {}, candidate_short_sample: {} },
    executions: { status: 'different', first_difference: { session_ts: event.session_ts, difference_kind: 'b_missing',
      a_event: event, b_event: null, field_differences: [] } } }
  const html = render(ComparisonDetails, { data })
  assert.match(html, /\+5\.00%.*\+7\.00%.*\+2\.00 个百分点/)
  assert.match(html, /run-a\?section=trades&amp;ledger=executions&amp;date=2024-01-22&amp;seq=101/)
  assert.doesNotMatch(html, /定位 B/)
  for (const status of ['conditions_differ', 'insufficient_information']) {
    assert.doesNotMatch(render(ComparisonDetails, { data: { ...data, status } }), /个百分点/)
  }
  item.b = { status: 'undefined', value: null, reason: '无定义' }
  assert.doesNotMatch(render(ComparisonDetails, { data }), /个百分点/)
  data.status = 'insufficient_information'
  data.executions = { status: 'identical', first_difference: null }
  assert.match(render(ComparisonDetails, { data }), /无法确认执行是否相同/)
})

test('重复故障合并，关闭提示不修改持久故障状态', () => {
  const app = useAppStore.getState
  app().setApiStatus('offline')
  app().pushToast('连接失败', 'error')
  app().pushToast('连接失败', 'error')
  assert.equal(app().toasts.length, 1)
  app().dismissToast(app().toasts[0].id)
  assert.equal(app().apiStatus, 'offline')
})
