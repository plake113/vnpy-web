import { useEffect } from 'react'
import { fetchHealth, fetchReadiness, type HealthResponse, type ReadinessResponse } from '@/api/health'
import { useBacktestQuery } from './useBacktestQuery'
import type { useTaskMonitor } from './useWorkbench'
import { useWorkbench } from '@/stores/workbenchStore'
import { useAppStore } from '@/stores/appStore'

type Check<T> = { data?: T; error?: unknown }

export function systemLabel(health: Check<HealthResponse>, ready: Check<ReadinessResponse>, fault = false) {
  if (health.error || health.data && health.data.status !== 'ok') return '连接中断'
  if (!health.data || !ready.data && !ready.error) return '检查中'
  return fault || ready.error || ready.data?.status !== 'ready' || ready.data.database !== 'ok' ? '部分异常' : '正常'
}

type Monitor = ReturnType<typeof useTaskMonitor>
export function useApiHealth(monitor: Monitor) {
  const health = useBacktestQuery(fetchHealth, '', false)
  const ready = useBacktestQuery(fetchReadiness, '', false)
  const market = useWorkbench(s => s.marketCheck)
  const retryHealth = health.retry, retryReady = ready.retry
  const label = systemLabel(health, ready, market?.ok === false || !!monitor.error || !!monitor.unconfirmed)
  useEffect(() => {
    function check() { retryHealth(); retryReady() }
    window.addEventListener('online', check)
    window.addEventListener('offline', check)
    const timer = window.setInterval(check, 60000)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('online', check)
      window.removeEventListener('offline', check)
    }
  }, [retryHealth, retryReady])
  useEffect(() => {
    if (!health.data && !health.error) return
    const { observe } = useWorkbench.getState()
    const live = health.data?.status === 'ok'
    useAppStore.getState().setApiStatus(live ? 'online' : 'offline')
    observe('服务连接', live)
    if (live && (ready.data || ready.error)) {
      observe('数据库就绪', ready.data?.status === 'ready' && ready.data.database === 'ok')
    }
  }, [health.data, health.error, ready.data, ready.error])
  return { health, ready, label, monitor, market }
}
