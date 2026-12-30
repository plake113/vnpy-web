/** 本机外观与布局偏好。与草稿、研究记录及运行配置分开存储。 */
import { create } from 'zustand'
import { readPreference, remember } from '@/hooks/useLayout'
import { useAppStore } from './appStore'

export type ThemeMode = 'light' | 'dark' | 'system'
export type PriceScheme = 'cn' | 'intl'
export type Density = 'compact' | 'standard' | 'relaxed'

interface Appearance {
  theme: ThemeMode
  priceScheme: PriceScheme
  density: Density
}

export function readAppearance(): Appearance {
  const theme = readPreference('theme')
  const density = readPreference('density')
  return {
    theme: theme === 'dark' || theme === 'light' ? theme : 'system',
    priceScheme: readPreference('priceScheme') === 'intl' ? 'intl' : 'cn',
    density: density === 'compact' || density === 'relaxed' ? density : 'standard',
  }
}

export const noticeNames = {
  completed: '回测完成', task: '任务异常与取消', market: '行情读取异常', connection: '服务连接异常',
} as const
export type Category = keyof typeof noticeNames
type Workspace = {
  startup: 'home' | 'market' | 'last'
  rememberRail: boolean
  railCollapsed: boolean
  defaultPeriod: 'd' | '1m'
  grid: boolean
  crosshair: boolean
}
type Preferences = Appearance & Workspace & Record<Category, boolean>
const defaults: Preferences = {
  theme: 'system', density: 'standard', priceScheme: 'cn',
  startup: 'home', rememberRail: true, railCollapsed: false,
  defaultPeriod: 'd', grid: true, crosshair: true,
  completed: true, task: true, market: true, connection: true,
}

export function readPreferences(): Preferences {
  const startup = readPreference('startup')
  const rememberRail = readPreference('rememberRail') !== 'false'
  return {
    ...readAppearance(), startup: startup === 'market' || startup === 'last' ? startup : 'home',
    rememberRail, railCollapsed: rememberRail && readPreference('rail') === 'true',
    defaultPeriod: readPreference('defaultPeriod') === '1m' ? '1m' : 'd',
    grid: readPreference('grid') !== 'false', crosshair: readPreference('crosshair') !== 'false',
    completed: readPreference('completed') !== 'false', task: readPreference('task') !== 'false',
    market: readPreference('marketAlerts') !== 'false', connection: readPreference('connection') !== 'false',
  }
}

interface PreferencesState extends Preferences {
  temporary: boolean
  change: (values: Partial<Preferences>) => void
  reset: () => void
  setTheme: (theme: ThemeMode) => void
  setPriceScheme: (scheme: PriceScheme) => void
  setDensity: (density: Density) => void
  setRailCollapsed: (collapsed: boolean) => void
}

export const usePreferencesStore = create<PreferencesState>((set, get) => {
  function change(values: Partial<Preferences>) {
    set(values)
    const prefs = get()
    const updates: Record<string, unknown> = { ...values }
    if ('rememberRail' in values || 'railCollapsed' in values) {
      updates.rail = prefs.rememberRail && prefs.railCollapsed
      delete updates.railCollapsed
    }
    for (const [key, value] of Object.entries(updates)) {
      if (!remember(key === 'market' ? 'marketAlerts' : key, String(value))) set({ temporary: true })
    }
  }
  return {
    ...readPreferences(), temporary: false, change,
    setTheme: theme => change({ theme }),
    setPriceScheme: priceScheme => change({ priceScheme }),
    setDensity: density => change({ density }),
    setRailCollapsed: railCollapsed => change({ railCollapsed }),
    reset() {
      set({ temporary: false })
      change(defaults)
      // 画线、自选等也使用布局前缀，只重置这里明确列出的显示偏好。
      for (const key of ['watchlist','strategies','watchWidth','strategyWidth','equityHeight','replayHeight']) {
        if (!remember(key, '')) set({ temporary: true })
      }
      if (typeof window !== 'undefined') window.dispatchEvent(new Event('newone-reset-layout'))
      useAppStore.getState().pushToast(get().temporary ? '已恢复默认值，仅本次会话有效。' : '已恢复默认偏好。', 'success')
    },
  }
})

// 只保存站内研究地址和公开导航参数。重复 pick 及 A/B 顺序原样保留。
const locationKeys = new Set([
  'tab','section','ledger','date','lot','seq','month','base_run_id','candidate_run_id','focus',
  'strategy_id','strategy_version','instrument_key','interval','start_date','end_date','day','source',
  'task_id','page','status','created_from','created_to','pick','preview','draft_id','kind','q',
])

function researchPath(input: string) {
  if (!input.startsWith('/') || input.startsWith('//') || /[\\\x00-\x1f]/.test(input)) return
  const url = new URL(input, 'https://local.invalid')
  const path = url.pathname
  if (!/^\/(?:market|data|strategies|backtests(?:\/compare|\/reports\/[^/]+)?)?\/?$/.test(path)
    || input.split(/[?#]/)[0] !== path) return
  const query = new URLSearchParams()
  for (const [key, value] of url.searchParams) if (locationKeys.has(key)) query.append(key, value)
  return path + (query.size ? '?' + query : '')
}

export function saveLocation(input: string) {
  const path = researchPath(input)
  if (path && !remember('lastPage', path)) usePreferencesStore.setState({ temporary: true })
}

export function startupPath(input: string) {
  if (input !== '/') return input
  const mode = readPreference('startup')
  if (mode === 'market') return '/market'
  if (mode === 'last') return researchPath(readPreference('lastPage') || '') ?? '/'
  return '/'
}
