import type { Strategy } from '@/types/workflow'
import { parameterIssues, strategyKey } from './configuration'
import { localId } from './researchStorage'

type Version = Pick<Strategy, 'strategy_id' | 'strategy_version'>
type Fields = { name: string; note: string; parameters: Record<string, string> }
export type StrategyPlan = Version & Fields & { revision: string }

const keyFor = (version: Version) => 'newone.strategy-plans.v1.' + strategyKey(version)
// 某版本一旦进入临时模式，整次页面会话均使用该副本，避免覆盖无法读取的旧记录。
const session = new Map<string, StrategyPlan[]>()

function validate(strategy: Strategy, parameters: Fields['parameters']) {
  const reasons = Object.values(parameterIssues(strategy, parameters))
  if (reasons.length) throw new Error('方案不符合当前版本声明，请编辑后再载入。' + [...new Set(reasons)].join('；'))
}

export function readPlans(version: Version) {
  const key = keyFor(version)
  const temporary = session.get(key)
  if (temporary) return { items: temporary, temporary: true }
  try {
    return { items: readLocal(version), temporary: false }
  } catch {
    session.set(key, [])
    return { items: [], temporary: true }
  }
}

function readLocal(version: Version) {
  const items: StrategyPlan[] = JSON.parse(localStorage.getItem(keyFor(version)) ?? '[]')
  if (!Array.isArray(items) || items.some(p => !p || strategyKey(p) !== strategyKey(version)
    || typeof p.revision !== 'string' || !p.revision || typeof p.name !== 'string' || !p.name.trim()
    || typeof p.note !== 'string' || !p.parameters || typeof p.parameters !== 'object' || Array.isArray(p.parameters)
    || Object.values(p.parameters).some(v => typeof v !== 'string'))
    || new Set(items.map(p => p.revision)).size !== items.length
    || new Set(items.map(p => p.name.trim())).size !== items.length) {
    throw new Error('本机方案已损坏，未覆盖原内容。')
  }
  return items
}

function current(version: Version, original?: StrategyPlan) {
  if (original && strategyKey(original) !== strategyKey(version)) throw new Error('方案与策略版本不匹配。')
  const { items } = readPlans(version)
  if (original && !items.some(p => p.revision === original.revision)) {
    throw new Error('本机方案已变化，请重新选择。')
  }
  return items
}

function write(version: Version, items: StrategyPlan[]) {
  const key = keyFor(version)
  if (!session.has(key)) {
    try {
      localStorage.setItem(key, JSON.stringify(items))
      return { items, temporary: false }
    } catch { /* 写入被禁用或超出容量时保留当前编辑。 */ }
  }
  session.set(key, items)
  return { items, temporary: true }
}

export function savePlan(strategy: Strategy, fields: Fields, original?: StrategyPlan) {
  const name = fields.name.trim()
  if (!name) throw new Error('请填写方案名称。')
  const rest = current(strategy, original).filter(p => p.revision !== original?.revision)
  if (rest.some(p => p.name === name)) throw new Error('此版本已有同名方案，请更换名称。')
  validate(strategy, fields.parameters)
  const plan = {
    strategy_id: strategy.strategy_id, strategy_version: strategy.strategy_version,
    name, note: fields.note, revision: localId(), parameters: { ...fields.parameters },
  }
  return write(strategy, [plan, ...rest])
}

export function loadPlan(strategy: Strategy, plan: StrategyPlan) {
  const saved = current(strategy, plan).find(p => p.revision === plan.revision)!
  validate(strategy, saved.parameters)
  return { ...saved.parameters }
}

export function removePlan(version: Version, plan: StrategyPlan) {
  return write(version, current(version, plan).filter(p => p.revision !== plan.revision))
}
