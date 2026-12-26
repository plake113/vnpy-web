import assert from 'node:assert/strict'
import { after, test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { MemoryRouter } from 'react-router-dom'
import { createServer } from 'vite'

// 用现有的 Vite 配置加载真实页面，每次从指定地址启动，不需要端口或后端。
const vite = await createServer({
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
})
after(() => vite.close())
const { default: App } = await vite.ssrLoadModule('/src/App.tsx')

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
  assert.deepEqual(links(main).map(link => link.path), pages.slice(1).map(([path]) => path))
  assert.match(html, /<\/nav><button[^>]*aria-haspopup="dialog"[^>]*>.*?系统设置<\/button>/s)
})

for (const [path, name] of pages) {
  test('独立访问和刷新后仅选中' + name, () => {
    for (const url of [path, path.replace(/\/$/, '') + '/?from=workbench#top']) {
      const html = render(url)
      assert.deepEqual(links(html).filter(link => link.active).map(link => link.path), [path], url)
      assert.ok(html.includes('<title>' + name + ' · newone</title>'))
      assert.ok(html.includes('<h1>' + name + '</h1>'))
      assert.match(html, /尚未接入/)
      assert.doesNotMatch(html, /登录|创建项目|实验|模拟交易|下单|收益率|[+-]?\d+(\.\d+)?%/)
    }
  })
}

test('未知地址提供返回入口，不冒充主页面', () => {
  const html = render('/data/unknown')
  assert.match(html, /页面未找到/)
  assert.match(html, /返回工作台/)
  assert.ok(links(html).every(link => !link.active))
})
