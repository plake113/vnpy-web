import { create } from 'zustand'
import { usePreferencesStore } from './preferencesStore'
import { localId } from '@/utils/researchStorage'
import { instant, mergeEvents, type Context, type Notice, type TaskNotice } from '@/utils/workbench'

const key = 'newone.workbench.v1'
export type MarketSource = '标的目录' | '历史行情' | '行情明细' | '行情概览' | '区间核查' | '数据维护' | '报告日线'
type Source = MarketSource | '服务连接' | '数据库就绪'
type StoredNotice = Notice | (Omit<TaskNotice, 'category'> & { category?: undefined })
interface Saved {
  faults: Source[]
  muted: Partial<Record<'completed' | 'task', string>>
  favorites: string[]
  recent: Context | null
  events: Notice[]
}
const empty: Saved = { faults: [], muted: {}, favorites: [], recent: null, events: [] }
const validId = (id: unknown) => typeof id === 'string' && !!id.trim() && id !== '.' && id !== '..'

function read(): Saved {
  const raw = localStorage.getItem(key)
  if (raw == null) return empty
  const data = JSON.parse(raw)
  const last = data?.recent
  if (!Array.isArray(data?.favorites) || !data.favorites.every(validId)
    || !Array.isArray(data.events) || !data.events.every((e: StoredNotice) => e && validId(e.id) && (
      e.category === 'market' || e.category === 'connection' ? !e.taskId && !e.runId
        : (e.category === undefined || e.category === 'task' || e.category === 'completed') && validId(e.taskId))
      && (!e.runId || validId(e.runId)) && typeof e.title === 'string' && typeof e.read === 'boolean'
      && typeof e.at === 'string' && Number.isFinite(Date.parse(e.at)))
    || (last !== null && (!last || !validId(last.id) || !['report','task','draft'].includes(last.kind)
      || (last.search != null && typeof last.search !== 'string')))) throw new Error('工作台记录无效')
  const muted = data.muted ?? {}
  if (typeof muted !== 'object' || Object.values(muted).some(at => typeof at !== 'string' || !Number.isFinite(Date.parse(at)))
    || !Array.isArray(data.faults ?? [])) throw new Error('通知状态无效')
  // 旧记录只有任务事件，按是否有明确运行引用补上分类，保留已读状态。
  const events = data.events.map((event: StoredNotice): Notice => event.category ? event
    : { ...event, category: event.runId ? 'completed' : 'task' })
  return { favorites: [...new Set<string>(data.favorites)], recent: last, events,
    faults: data.faults ?? [], muted }
}

interface Workbench extends Saved {
  temporary: boolean
  sync: () => void
  favorite: (id: string, on: boolean) => void
  visit: (recent: Context) => void
  notify: (events: TaskNotice[]) => void
  marketCheck?: { source: MarketSource; ok: boolean; at: string }
  observe: (source: Source, ok: boolean) => void
  markRead: (id?: string) => void
}

export const useWorkbench = create<Workbench>((set, get) => {
  function update(change: (current: Saved) => Partial<Saved>) {
    const { favorites, recent, events, faults, muted, temporary } = get()
    let before = { favorites, recent, events, faults, muted }
    try {
      if (!temporary) before = read()
      const next = { ...before, ...change(before) }
      if (!temporary && JSON.stringify(before) !== JSON.stringify(next)) localStorage.setItem(key, JSON.stringify(next))
      set(next)
    } catch { set({ ...before, ...change(before), temporary: true }) }
  }
  return {
    ...empty, temporary: false,
    sync() {
      if (get().temporary) return
      try { set(read()) } catch { set({ temporary: true }) }
    },
    favorite(id, on) {
      update(({ favorites }) => ({ favorites: on ? [...new Set([id, ...favorites])] : favorites.filter(x => x !== id) }))
    },
    visit(recent) { update(() => ({ recent })) },
    notify(incoming) {
      if (!incoming.length) return
      const prefs = usePreferencesStore.getState()
      update(({ events, muted }) => {
        // 记住关闭期间各类最新的终态时间，重新开启时不补发这段历史。
        const through = { ...muted }
        const visible = incoming.filter(({ category, at }) => {
          const last = through[category]
          if (last && instant(last) >= instant(at)) return false
          if (prefs[category]) return true
          through[category] = at
          return false
        })
        return { events: mergeEvents(events, visible), muted: through }
      })
    },
    observe(source, ok) {
      const at = new Date().toISOString()
      const connection = source === '服务连接' || source === '数据库就绪'
      if (!connection) set({ marketCheck: { source, ok, at } })
      const category = connection ? 'connection' : 'market'
      update(({ faults, events }) => {
        if (ok) return { faults: faults.filter(x => x !== source) }
        if (faults.includes(source)) return {}
        const next = [...faults, source]
        if (!usePreferencesStore.getState()[category]) return { faults: next }
        const event: Notice = { id: source + ':' + localId(), at, category, read: false,
          title: source + (connection ? '异常' : '读取失败') }
        return { faults: next, events: mergeEvents(events, [event]) }
      })
    },
    markRead(id) {
      update(({ events }) => ({ events: events.map(e => !id || id === e.id ? { ...e, read: true } : e) }))
    },
  }
})

export function syncWorkbench(event: StorageEvent) {
  if (!event.key || event.key === key) useWorkbench.getState().sync()
}
