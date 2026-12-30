import { lazy, Suspense, type ReactNode } from 'react'
import { Link, useLocation } from 'react-router-dom'

import { useWorkbench } from '@/stores/workbenchStore'
import { useAppStore } from '@/stores/appStore'
import { formatValue, trend, type Format } from '@/utils/financial'
import { diagnostic, diagnosticCode, requestNumber, timestamp } from '@/utils/backtests'
import type { ApiError } from '@/utils/errors'

export function Figure({ value, format, signed = false, directional = signed, unit = '', reason }: {
  value?: string | number | null; format: Format; signed?: boolean; directional?: boolean; unit?: string; reason?: string | null
}) {
  if (value == null) return <span className="absent">— {reason ? '无定义 · ' + reason : '未记录'}</span>
  return <span className="figure" data-trend={directional ? trend(value) : undefined} title={'原值 ' + value}>
    {formatValue(value, format, signed) + unit}
  </span>
}

export function CopyDiagnostic({ code, queryId, originalId }: {
  code: string; queryId?: string | null; originalId?: string
}) {
  const push = useAppStore(state => state.pushToast)
  async function copy() {
    try {
      await navigator.clipboard.writeText(diagnostic(code, queryId, originalId))
      push('已复制脱敏诊断', 'success')
    } catch {
      push('无法写入剪贴板，请检查浏览器权限。', 'error')
    }
  }
  return <button className="bt-link" onClick={copy}>复制脱敏诊断</button>
}

const errors: Record<string, string> = {
  BACKTEST_RESULT_NOT_FOUND: '找不到该运行的结果包，可能已被移走。',
  BACKTEST_RESULT_CORRUPT: '结果包损坏或不完整。',
  BACKTEST_RESULT_SCHEMA_UNSUPPORTED: '当前服务不支持该结果包版本。请使用兼容的服务读取，其他报告仍可查看。',
  BACKTEST_RESULT_DUPLICATE: '存在相同运行标识的多个结果包，无法确定原报告。',
  BACKTEST_RESULT_ROOT_NOT_CONFIGURED: '服务端尚未配置回测结果目录。',
  BACKTEST_RESULT_ROOT_UNAVAILABLE: '服务端暂时无法读取回测结果目录。',
  BACKTEST_TASK_NOT_FOUND: '找不到该任务，请核对任务标识。',
  BACKTEST_TASK_STORAGE_UNAVAILABLE: '任务记录暂时无法读取，仍可独立查看回测报告。',
  IDENTITY_MISMATCH: '返回的记录与请求标识不符，已停止显示。',
  INVALID_RESPONSE: '服务未返回可识别的列表。',
}

export function QueryState({ name, error, retry }: {
  name: string; error?: ApiError; retry: () => void
}) {
  if (!error) return <div className="bt-empty" role="status">正在读取{name}…
    <div className="query-skeleton" aria-hidden="true"><i /><i /><i /></div>
  </div>
  const page = error.code === 'INCOMPLETE_PAGE'
    ? error.details as { page: number; loaded: number; total?: number } : undefined
  const fallback = error.status === 422 ? '查询条件有误，请检查后重试。'
    : error.status === 404 ? '找不到该资源，请核对地址或返回列表。'
    : error.status ? '服务暂时无法完成查询。' : '无法连接到服务，请检查网络或后端状态。'
  return (
    <section className="bt-empty" role="alert">
      <h2><span className="error-icon" aria-hidden="true">!</span>{name}查询失败</h2>
      <p>{page ? '第 ' + page.page + ' 页未读取完整，已取得 ' + page.loaded + ' / ' + (page.total ?? '未知') + ' 条，已暂停展示。'
        : errors[error.code] ?? fallback}</p>
      <p>{diagnosticCode(error.code)} · 本次查询请求编号 {requestNumber(error.requestId)}</p>
      <div className="bt-actions">
        <button className="bt-button" onClick={retry}>重试</button>
        <button className="bt-link" onClick={() => window.dispatchEvent(new Event('newone-system-status'))}>查看系统状态</button>
        <CopyDiagnostic code={error.code} queryId={error.requestId} />
      </div>
    </section>
  )
}

export function RefreshStatus({ name, updatedAt, refreshing, retry, error }: {
  name: string; updatedAt?: string; refreshing?: boolean; retry: () => void; error?: ApiError
}) {
  return <>
    <div className="bt-actions query-refresh" role="status">
      <small>{error ? '刷新失败，保留原内容' : refreshing ? '正在刷新，显示原内容' : name} · 上次成功 {timestamp(updatedAt ?? null)}（北京）</small>
      {!error && <button className="bt-link" disabled={refreshing} onClick={retry}>刷新{name}</button>}
    </div>
    {error && <QueryState name={name} retry={retry} error={error} />}
  </>
}

export function ReturnLink() {
  const { state } = useLocation()
  if (state?.workbench) return <Link className="bt-link" to="/">← 返回工作台</Link>
  if (typeof state?.comparison === 'string') return (
    <Link className="bt-link" to={{ pathname: '/backtests/compare', search: state.comparison }}
      state={{ listSearch: state.listSearch, fromStrategies: state.fromStrategies }}>← 返回对比</Link>
  )
  const search = typeof state?.listSearch === 'string' ? state.listSearch : ''
  if (state?.fromStrategies) return <Link className="bt-link" to={{ pathname: '/strategies', search }}>← 返回策略历史</Link>
  const params = new URLSearchParams(search)
  return <Link className="bt-link" to={{ pathname: '/backtests', search }}>
    ← {params.has('task_id') ? '返回任务详情' : params.get('tab') === 'tasks' ? '返回任务记录' : '返回回测中心'}
  </Link>
}

export function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="bt-facts">
      {rows.map(([name, value]) => (
        <div key={name}><dt>{name}</dt><dd>{value ?? '未记录'}</dd></div>
      ))}
    </dl>
  )
}

export function Favorite({ id }: { id: string }) {
  const active = useWorkbench(s => s.favorites.includes(id))
  const favorite = useWorkbench(s => s.favorite)
  return <button className="bt-button" aria-pressed={active} onClick={() => favorite(id, !active)}>
    {active ? '★ 取消收藏' : '☆ 收藏报告'}
  </button>
}

const Preview = lazy(() => import('./RunPreview'))

export function RunPreview(props: { id: string; search?: string; home?: boolean }) {
  return <Suspense fallback={<p className="bt-empty">正在打开摘要…</p>}><Preview {...props} /></Suspense>
}
