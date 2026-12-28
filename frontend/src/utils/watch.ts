type Group = { name: string; keys: string[] }
type Watch = { groups: Group[]; active: number; recent: string[] }
export type WatchAction = { type: 'visit' | 'add' | 'remove' | 'new' | 'rename' | 'move' | 'switch'; value: string; target?: string }

export const newWatch = (): Watch => ({ groups: [{ name: '我的自选', keys: [] }], active: 0, recent: [] })

export function parseWatch(input: unknown) {
  const state = input as Watch
  const keys = (list: string[]) => Array.isArray(list) && list.every(k => typeof k === 'string' && k.trim()) && new Set(list).size === list.length
  if (!keys(state.recent) || !Array.isArray(state.groups) || !Number.isInteger(state.active) || !state.groups[state.active] ||
    state.groups.some(g => !g.name.trim() || !keys(g.keys))) throw new Error('自选数据损坏')
  return state
}

export function updateWatch(state: Watch, { type, value, target }: WatchAction): Watch {
  const { groups, active, recent } = state
  const current = groups[active]
  const name = value.trim()
  if (type === 'visit') return { ...state, recent: [value, ...recent.filter(k => k !== value)].slice(0, 50) }
  if (type === 'switch') return { ...state, active: Number(value) }
  if (type === 'rename' || type === 'new') {
    if (!name) throw new Error('分组名称不能为空')
    if (groups.some((g, i) => g.name === name && (type === 'new' || i !== active))) throw new Error('分组名称已存在')
    if (type === 'new') return { ...state, active: groups.length, groups: [...groups, { name, keys: [] }] }
    return { ...state, groups: groups.map((g, i) => i === active ? { ...g, name } : g) }
  }
  const keys = [...current.keys]
  if (type === 'add') {
    if (keys.includes(value)) throw new Error('标的已在当前分组中')
    keys.push(value)
  } else {
    const from = keys.indexOf(value), to = keys.indexOf(target ?? '')
    if (from < 0 || (type === 'move' && to < 0)) return state
    keys.splice(from, 1)
    if (type === 'move') keys.splice(to, 0, value)
  }
  return { ...state, groups: groups.map((g, i) => i === active ? { ...g, keys } : g) }
}
