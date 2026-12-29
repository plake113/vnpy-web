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
const { TaskTable, TaskContent } = await load('components/BacktestTask.tsx')
const { ReportContent } = await load('pages/BacktestReportPage.tsx')
const { ReportTable } = await load('pages/BacktestsPage.tsx')
// 静态渲染遇到 Suspense 不会等待模块加载，确保 Vite 关闭前模块已就绪。
await load('components/RunPreview.tsx')
const { default: LocalDrafts } = await load('components/LocalDrafts.tsx')
const { QueryState } = await load('components/BacktestShared.tsx')
const { listFilters, diagnostic, statusLabels, timestamp } = await load('utils/backtests.ts')
const { http } = await load('api/client.ts')
const { getTask, getReport, getReports, getTasks, getComparison } = await load('api/backtests.ts')

function render(component, props, url = '/backtests') {
  return renderToStaticMarkup(createElement(MemoryRouter, { initialEntries: [url] },
    createElement(component, props)))
}

const task = {
  task_id: 't1', status: 'succeeded', run_id: 'r1', request_id: 'initial',
  created_at: '2026-11-01T01:00:00Z', started_at: null, finished_at: null, updated_at: '2026-11-01T01:00:00Z',
  strategy_id: 'dual-ma-long', strategy_version: '1', instrument_key: '600000.XSHG',
  stage: 'publishing', progress: { completed_sessions: 24, total_sessions: 24 },
}
const identity = {
  run_id: 'cli-1', created_at: task.created_at, schema_version: 1, formula_version: '1',
  strategy: { id: task.strategy_id, version: task.strategy_version },
  instrument_key: task.instrument_key,
  requested_date_range: { start_date: '2024-01-01', end_date: '2024-01-28' },
  actual_sessions: { first_session: '2024-01-02T07:00:00Z', last_session: '2024-01-26T07:00:00Z', session_count: 19 },
}

test('相同参数、同一创建时间的任务各自引用自己的运行，按任务标识打开详情', () => {
  const html = render(TaskTable, { items: [task, { ...task, task_id: 't2', run_id: 'r2' }] },
    '/backtests?tab=tasks&status=succeeded&page=2')
  const rows = html.split('<tbody>')[1].split('</tr>')
  for (const [index, suffix] of ['1', '2'].entries()) {
    assert.ok(rows[index].includes('status=succeeded&amp;page=2&amp;task_id=t' + suffix))
    assert.ok(rows[index].includes('href="/backtests/reports/r' + suffix + '"'))
    assert.equal(rows[index].match(/查看报告/g).length, 1)
  }
})

test('进度满格、失败、取消、中断和缺运行标识均不开放报告', () => {
  for (const status of Object.keys(statusLabels)) {
    const item = { ...task, status, run_id: status === 'succeeded' ? null : 'unrelated' }
    const html = render(TaskTable, { items: [item] }, '/backtests?tab=tasks')
    assert.ok(html.includes(statusLabels[status]))
    assert.match(html, /task_id=t1/)
    assert.doesNotMatch(html, /查看报告|unrelated/)
    const detail = render(TaskContent, { task: { ...item, request: {} } })
    assert.doesNotMatch(detail, /查看报告|已发布运行|unrelated/)
  }
})

test('详情保留规范化请求、空时间、未知进度、两个请求编号和实际失败信息', () => {
  const item = {
    ...task, status: 'failed', stage: 'preparing', run_id: null,
    progress: { completed_sessions: 0, total_sessions: null },
    request: { fee_per_unit: '0', initial_capital: '100000.001' },
    error: { code: 'BACKTEST_TASK_EXECUTION_FAILED', message: '缺少元数据' },
  }
  const html = render(TaskContent, { task: item, queryId: 'current' })
  assert.match(html, /初次提交请求编号.*initial.*本次查询请求编号.*current/)
  assert.match(html, /开始时间<\/dt><dd>—.*结束时间<\/dt><dd>—/)
  assert.match(html, /缺少元数据.*复制脱敏诊断/)
  assert.match(html, /100000.001/)
  assert.doesNotMatch(html, /price_tick|null 会话|查看报告/)
  const copied = diagnostic(item.error.code, 'current', 'initial')
  assert.match(copied, /BACKTEST_TASK_EXECUTION_FAILED.*\n时间 .*Z\n初次提交请求编号 initial\n本次查询请求编号 current$/)
  assert.doesNotMatch(diagnostic('bad:token', 'D:/private/file', 'Bearer abc'), /private|abc|token/)
})

test('报告创建日期使用北京时间含结束日，跨年、闰日和无效区间均明确处理', () => {
  const filter = query => listFilters(new URLSearchParams(query), false)
  const { key, filtered } = filter('created_from=2026-12-31&created_to=2026-12-31&strategy_version=2&page=3')
  assert.equal(filtered, true)
  assert.deepEqual(Object.fromEntries(new URLSearchParams(key)), {
    strategy_version: '2', page: '3',
    created_from: '2026-12-30T16:00:00.000Z', created_to: '2026-12-31T16:00:00.000Z',
  })
  assert.equal(timestamp('2026-12-31T16:00:00Z'), '2027-01-01 00:00:00')
  assert.equal(filter('created_from=2024-02-29').filtered, true)
  assert.equal(filter('created_to=2025-02-29'), null)
  assert.equal(filter('created_from=2026-02-01&created_to=2026-01-31'), null)
  assert.equal(filter('pick=r1&page=2').filtered, false)
})

test('任务筛选仅发送状态、标的、策略与分页，详情及其他入口参数不进入列表请求', () => {
  const params = new URLSearchParams('status=failed&instrument_key=600000.XSHG&strategy_id=s&strategy_version=2&task_id=t1&page=4&pick=r1')
  assert.deepEqual(Object.fromEntries(new URLSearchParams(listFilters(params, true).key)), {
    strategy_id: 's', instrument_key: '600000.XSHG', status: 'failed', page: '4',
  })
})

test('报告摘要区分申请区间与实际会话，保留零值及 A/B 选择顺序，不推算收益', () => {
  const summary = { initial_capital: '100', final_nav: '199.1', closed_trade_count: 0, fill_count: 1 }
  const html = render(ReportTable, { items: [{ ...identity, summary }] }, '/backtests?pick=cli-2&pick=cli-1')
  assert.match(html, /base_run_id=cli-2&amp;candidate_run_id=cli-1/)
  assert.match(html, /2024-01-01.*2024-01-28.*2024-01-02.*2024-01-26.*19 日/)
  assert.match(html, /199.1.*0 \/ 1.*\/backtests\/reports\/cli-1/)
  assert.doesNotMatch(html, /任务详情|收益率|回撤|99.1%/)
  assert.match(html, /收起/)
  const hidden = render(ReportTable, { items: [{ ...identity, summary }] }, '/backtests?preview=')
  assert.doesNotMatch(hidden, /收起/)
  assert.match(hidden, /预览/)
})

test('命令行旧包不补参数；零收益、未定义胜率、零平仓、未记录单位分别呈现', () => {
  const report = {
    ...identity, strategy: { ...identity.strategy, parameters: null, parameters_unavailable_reason: '旧包未记录参数' },
    attribution: { sources: null }, unrecorded_fields: ['strategy.parameters'],
    engine: { id: 'engine', version: '1' }, initial_capital: '100000',
    metrics: {
      values: { nav_total_return: '0', trade_count: 0, win_rate: null, sharpe: '1.5' },
      metric_units: { nav_total_return: 'return', trade_count: 'count', win_rate: 'ratio' },
      unavailable: { win_rate: '没有平仓交易，胜率分母为 0' },
      short_sample: { is_short_sample: true, reason: '少于一年' },
    },
  }
  const html = render(ReportContent, { report })
  assert.match(html, /总收益率.*0\.00%.*1\.5.*单位未记录.*胜率.*—.*没有平仓交易.*0 笔.*短样本/)
  const config = render(ReportContent, { report }, '/backtests/reports/cli-1?section=configuration')
  assert.match(config, /旧包未记录参数/)
  assert.doesNotMatch(config, /无专属参数|fast_period/)
})

test('任务查询失败不显示空历史，结果包各类异常给出可区分的原因', () => {
  for (const [code, explanation] of [
    ['BACKTEST_RESULT_CORRUPT', '损坏'], ['BACKTEST_RESULT_NOT_FOUND', '移走'],
    ['BACKTEST_RESULT_SCHEMA_UNSUPPORTED', '不支持'], ['BACKTEST_RESULT_DUPLICATE', '多个结果包'],
    ['BACKTEST_TASK_STORAGE_UNAVAILABLE', '独立查看回测报告'],
  ]) {
    const html = render(QueryState, { name: '记录', error: { code, message: 'D:/private' } })
    assert.ok(html.includes(explanation))
    assert.match(html, /查询失败.*重试/)
    assert.doesNotMatch(html, /暂无|没有历史|private/)
  }
})

test('本机草稿没有任务或运行身份，损坏的存储也不会被当成空列表', () => {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  const draft = {
    id: 'draft-1', name: '未填完', strategy_id: 's', instrument_key: '',
    strategy_version: '', updated_at: '2026-12-20T16:00:00Z',
  }
  let stored = JSON.stringify([draft])
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true, value: { getItem: () => stored },
  })
  try {
    const html = render(LocalDrafts)
    assert.match(html, /未填完.*2026-12-21 00:00:00.*编辑/)
    assert.doesNotMatch(html, /查看报告|任务详情|run_id|task_id/)
    stored = '{'
    const broken = render(LocalDrafts)
    assert.match(broken, /本机草稿读取失败/)
    assert.doesNotMatch(broken, /暂无本机草稿|新建草稿/)
  } finally {
    if (descriptor) Object.defineProperty(globalThis, 'localStorage', descriptor)
    else delete globalThis.localStorage
  }
})

test('只读请求使用真实路径，详情和有序对比拒绝错配响应', async () => {
  const calls = []
  const previous = http.defaults.adapter
  const signal = new AbortController().signal
  http.defaults.adapter = async config => {
    assert.equal(config.method, 'get')
    calls.push(http.getUri(config))
    return { data: { ...task, items: [], base: { run_id: 'r1' }, candidate: { run_id: 'r2' } },
      status: 200, headers: { 'x-request-id': 'current' }, config }
  }
  try {
    await getReports('page=2', signal)
    await getTasks('status=failed&page=1', signal)
    const detail = await getTask('t1', signal)
    assert.equal(detail.task.request_id, 'initial')
    assert.equal(detail.queryId, 'current')
    await getReport('r1', signal)
    await getComparison('base_run_id=r1&candidate_run_id=r2', signal)
    assert.deepEqual(calls.map(path => path.slice(path.indexOf('/backtest'))), [
      '/backtests?page=2&page_size=10', '/backtest-tasks?status=failed&page=1&page_size=10',
      '/backtest-tasks/t1', '/backtests/r1', '/backtests/compare?base_run_id=r1&candidate_run_id=r2',
    ])
    await assert.rejects(getTask('t2', signal), { code: 'IDENTITY_MISMATCH' })
    await assert.rejects(getReport('r2', signal), { code: 'IDENTITY_MISMATCH' })
    await assert.rejects(getComparison('base_run_id=r2&candidate_run_id=r1', signal), { code: 'IDENTITY_MISMATCH' })
  } finally {
    http.defaults.adapter = previous
  }
})
