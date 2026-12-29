import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToReadableStream, renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { createServer } from 'vite'

// 用现有的 Vite 配置加载真实页面，每次从指定地址启动，不需要端口或后端。
const vite = await createServer({
  server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { default: App } = await vite.ssrLoadModule('/src/App.tsx')

// 同步静态渲染前预载行情右栏和概览批次，避免测试结束时仍有模块请求。
await vite.ssrLoadModule('/src/components/Watchlist.tsx')
await vite.ssrLoadModule('/src/components/Inspection.tsx')

const pages = [
  ['/', '工作台'],
  ['/market', '行情'],
  ['/data', '数据'],
  ['/strategies', '策略'],
  ['/backtests', '回测'],
]

function render(url) {
  return renderToStaticMarkup(createElement(MemoryRouter, { initialEntries: [url] }, createElement(App)))
}

// 回测中心按路由加载，等待 Suspense 完成后再检查实际页面和任务详情。
async function renderBacktests(url) {
  const stream = await renderToReadableStream(createElement(MemoryRouter, { initialEntries: [url] }, createElement(App)))
  await stream.allReady
  // 忽略流式渲染在相邻文本节点之间插入的水合注释。
  return (await new Response(stream).text()).replaceAll('<!-- -->', '')
}

function links(markup) {
  return Array.from(markup.matchAll(/<a\b[^>]*>/g), ([tag]) => ({
    path: tag.match(/href="([^"]+)"/)?.[1],
    active: tag.includes('aria-current="page"'),
  }))
}

test('工作台和分组侧栏按相同顺序提供研究入口，设置独立于导航', () => {
  const html = render('/')
  const nav = html.match(/<nav\b[^>]*>(.*?)<\/nav>/s)[1]
  const main = html.match(/<main\b[^>]*>(.*?)<\/main>/s)[1]
  assert.equal(nav.replace(/<[^>]*>/g, ''), '工作台市场行情数据研究策略回测')
  assert.deepEqual(links(nav).map(link => link.path), pages.map(([path]) => path))
  assert.deepEqual(links(main.match(/<nav[^>]*aria-label="研究入口"[^>]*>(.*?)<\/nav>/s)[1]).map(link => link.path), pages.slice(1).map(([path]) => path))
  assert.match(html, /<\/nav><button[^>]*aria-haspopup="dialog"[^>]*>.*?系统设置<\/span><\/button>/s)
})

for (const [path, name] of pages) {
  test('独立访问和刷新后仅选中' + name, async () => {
    for (const url of [path, path.replace(/\/$/, '') + '/?from=workbench#top']) {
      const html = path === '/backtests' ? await renderBacktests(url) : render(url)
      assert.deepEqual(links(html).filter(link => link.active).map(link => link.path), [path], url)
      assert.ok(html.includes('<title>' + name + ' · newone</title>'))
      assert.ok(html.includes('<h1>' + name + '</h1>'))
      if (path === '/backtests') {
        assert.match(html, /aria-current="location"[^>]*>回测报告<.*?>任务记录<.*?>本机草稿</)
        assert.match(html, /正在读取回测报告列表/)
      } else if (path === '/strategies') {
        assert.match(html, /正在读取策略目录/)
      } else if (path === '/data') {
        assert.match(html, /正在读取行情概览/)
      } else if (path === '/market') {
        assert.match(html, /历史行情/)
      }
      assert.doesNotMatch(html, /登录|创建项目|实验|模拟交易|下单|收益率|[+-]?\d+(\.\d+)?%/)
    }
  })
}

test('未知地址提供返回入口，不冒充主页面', () => {
  for (const path of ['/data/unknown', '/backtests/unknown', '/backtests/reports']) {
    const html = render(path)
    assert.match(html, /页面未找到/)
    assert.match(html, /返回工作台/)
    assert.ok(links(html).every(link => !link.active))
  }
})

test('报告和有序对比在刷新后仍属于回测，不需要先打开任务列表', async () => {
  for (const [path, expected] of [
    ['/backtests/reports/cli-1?section=trades', '回测报告 · cli-1'],
    ['/backtests/compare?base_run_id=b&candidate_run_id=a', '报告对比'],
  ]) {
    const html = await renderBacktests(path)
    assert.deepEqual(links(html).filter(link => link.active).map(link => link.path), ['/backtests'])
    assert.ok(html.includes(expected))
    assert.match(html, /返回回测中心/)
    assert.doesNotMatch(html, /正在读取任务记录/)
  }
})

test('任务直达保留状态、策略、标的和当前任务，无任务结果时也可定位', async () => {
  const html = await renderBacktests('/backtests?tab=tasks&strategy_id=s&instrument_key=600000.XSHG&status=failed&task_id=t1')
  assert.match(html, /aria-current="location"[^>]*>任务记录/)
  assert.match(html, /value="failed" selected=""/)
  assert.match(html, /value="s"/)
  assert.match(html, /value="600000.XSHG"/)
  assert.match(html, /任务标识 <code>t1<\/code>/)
  assert.match(html, /正在读取任务详情/)
  assert.doesNotMatch(html, /查看报告|暂无任务/)
})
