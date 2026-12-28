import { create } from 'zustand'
import { mergeEvents, type Context, type Notice } from '@/utils/workbench'

const key = 'newone.workbench.v1'
interface Saved {
  favorites: string[]
  recent: Context | null
  events: Notice[]
}
const empty: Saved = { favorites: [], recent: null, events: [] }
const validId = (id: unknown) => typeof id === 'string' && !!id.trim() && id !== '.' && id !== '..'

function read(): Saved {
  const raw = localStorage.getItem(key)
  if (raw == null) return empty
  const data = JSON.parse(raw)
  const last = data?.recent
  if (!Array.isArray(data?.favorites) || !data.favorites.every(validId)
    || !Array.isArray(data.events) || !data.events.every((e: Notice) => e && validId(e.id) && validId(e.taskId)
      && (!e.runId || validId(e.runId)) && typeof e.title === 'string' && typeof e.read === 'boolean'
      && typeof e.at === 'string' && Number.isFinite(Date.parse(e.at)))
    || (last !== null && (!last || !validId(last.id) || !['report','task','draft'].includes(last.kind)
      || (last.search != null && typeof last.search !== 'string')))) throw new Error('工作台记录无效')
  return { favorites: [...new Set<string>(data.favorites)], recent: last, events: data.events }
}

interface Workbench extends Saved {
  temporary: boolean
  sync: () => void
  favorite: (id: string, on: boolean) => void
  visit: (recent: Context) => void
  notify: (events: Notice[]) => void
  markRead: (id?: string) => void
}

export const useWorkbench = create<Workbench>((set, get) => {
  function update(change: (current: Saved) => Partial<Saved>) {
    const { favorites, recent, events, temporary } = get()
    let before = { favorites, recent, events }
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
      if (incoming.length) update(({ events }) => ({ events: mergeEvents(events, incoming) }))
    },
    markRead(id) {
      update(({ events }) => ({ events: events.map(e => !id || id === e.id ? { ...e, read: true } : e) }))
    },
  }
})

export function syncWorkbench(event: StorageEvent) {
  if (!event.key || event.key === key) useWorkbench.getState().sync()
}
