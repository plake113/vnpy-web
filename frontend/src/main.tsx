import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { createBrowserRouter, RouterProvider } from 'react-router-dom'

// 令牌与基础样式必须先于页面样式进入模块图，保证构建产物的声明顺序稳定。
import './styles/tokens.css'
import './styles/base.css'

import App from './App'
import { startupPath } from '@/stores/preferencesStore'

const container = document.getElementById('root')
if (!container) {
  throw new Error('未找到 #root 挂载节点')
}

// 只在启动时解析一次，之后仍可正常回到工作台。
const entry = location.pathname + location.search + location.hash
const page = startupPath(entry)
if (page !== entry) history.replaceState(history.state, '', page)

// 使用数据路由的导航拦截，浏览器后退和应用内跳转共用草稿离开确认。
const router = createBrowserRouter([{ path: '*', element: <App /> }])
createRoot(container).render(
  <StrictMode>
    <RouterProvider router={router} />
  </StrictMode>,
)
