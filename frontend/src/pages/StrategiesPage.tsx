import { lazy, Suspense, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { getStrategies } from '@/api/workflow'
import { QueryState } from '@/components/BacktestShared'
import { OpenConfig } from '@/components/ResearchActions'
import { StrategyInputs } from '@/components/StrategyInputs'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import { useCollapsed, useSplit } from '@/hooks/useLayout'
import type { Strategy } from '@/types/workflow'
import { parameterIssues, selectVersion, strategyKey } from '@/utils/configuration'

const StrategyGuide = lazy(() => import('@/components/StrategyGuide'))
const StrategyPlans = lazy(() => import('@/components/StrategyPlans'))
const StrategyHistory = lazy(() => import('@/components/StrategyHistory'))
const tabs = { guide: '策略说明', parameters: '参数配置', plans: '参数方案', history: '历史回测' }
const purpose = (item: Strategy) => item.purpose.includes('链路验证') ? '链路验证' : '研究策略'

function StrategyView({ strategy }: { strategy: Strategy }) {
  const [params, setParams] = useSearchParams()
  const tab = Object.keys(tabs).find(key => key === params.get('tab')) ?? 'guide'
  const [values, change] = useState<Record<string, string>>({})
  const [bars, setBars] = useState('')
  const [source, setSource] = useState('')
  const invalid = !!bars && (!/^\d+$/.test(bars) || !Number.isSafeInteger(Number(bars)) || Number(bars) <= 0)
  function choose(key: string) {
    const next = new URLSearchParams(params)
    next.set('strategy_id', strategy.strategy_id)
    next.set('strategy_version', strategy.strategy_version)
    next.set('tab', key)
    setParams(next, { replace: true })
  }
  return <section className="bt-panel strategy-info">
    <div className="bt-heading">
      <h2>{strategy.strategy_id} · 版本 {strategy.strategy_version}</h2>
      <OpenConfig origin={source ? '策略 · ' + strategy.strategy_id + ' v' + strategy.strategy_version + ' · 载自方案「' + source + '」' : '策略'}
        values={{ ...selectVersion(strategy), strategy_parameters: { ...values }, lookback_bars: bars }}>
        配置回测
      </OpenConfig>
    </div>
    <nav className="bt-tabs" aria-label="策略研究">
      {Object.entries(tabs).map(([key, label]) =>
        <button key={key} aria-pressed={key === tab} onClick={() => choose(key)}>{label}</button>)}
    </nav>
    <div className="strategy-body">
      <Suspense fallback={<p role="status">正在打开…</p>}>
        {tab === 'guide' && <>
          <div><h2>{purpose(strategy)} · {strategy.interval === 'd' ? '日线' : strategy.interval}</h2>
            <p>{strategy.purpose}</p></div>
          <StrategyGuide strategy={strategy} />
          <small>静态观察窗口下限 {strategy.minimum_lookback_bars} 根。实际要求以参数预检为准。</small>
          <button className="bt-link" onClick={() => choose('parameters')}>填写参数 →</button>
        </>}
        {tab === 'parameters' && <>
          {source && <p className="bt-notice">载自方案「{source}」。后续修改仅影响当前配置。</p>}
          <StrategyInputs strategy={strategy} values={values} update={change} errors={parameterIssues(strategy, values)} />
          <label>观察窗口（根）<input value={bars} onChange={e => setBars(e.target.value)} inputMode="numeric" aria-invalid={invalid} />
            {invalid && <small className="field-error">请输入正整数</small>}
            <small>静态下限 {strategy.minimum_lookback_bars} 根。进入回测配置补全条件后，预检会给出实际最小窗口。</small>
          </label>
          <button className="bt-link" onClick={() => choose('plans')}>管理参数方案 →</button>
        </>}
        {tab === 'plans' && <StrategyPlans strategy={strategy} values={values} onLoad={(name, copy) => {
          change(copy); setSource(name); choose('parameters')
        }} />}
        {tab === 'history' && <StrategyHistory strategy={strategy} />}
      </Suspense>
    </div>
  </section>
}

function matches(item: Strategy, params: URLSearchParams) {
  const kind = params.get('kind')
  const interval = params.get('interval')
  const term = params.get('q')?.trim().toLowerCase() ?? ''
  return (!interval || item.interval === interval) && (!kind || purpose(item) === kind)
    && [item.strategy_id, item.strategy_version, item.purpose].join(' ').toLowerCase().includes(term)
}

export function Catalog({ items, retry }: { items: Strategy[]; retry: () => void }) {
  const [params, setParams] = useSearchParams()
  const [collapsed, collapse] = useCollapsed('strategies')
  const split = useSplit('strategyWidth', '策略目录宽度', 'left', 270)
  const search = params.get('q') ?? ''
  const kind = params.get('kind') ?? ''
  const interval = params.get('interval') ?? ''
  const selected = { strategy_id: params.get('strategy_id') ?? '', strategy_version: params.get('strategy_version') ?? '' }
  const filtered = items.filter(item => matches(item, params))
  const requested = selected.strategy_id && selected.strategy_version
  const active = requested ? items.find(item => strategyKey(item) === strategyKey(selected)) : filtered[0]
  function select(item: Strategy) {
    if (requested && item === active) return
    const next = new URLSearchParams({ strategy_id: item.strategy_id, strategy_version: item.strategy_version })
    for (const key of ['q', 'kind', 'interval']) if (params.has(key)) next.set(key, params.get(key)!)
    setParams(next, { replace: true })
  }
  function filter(key: string, value: string) {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    // 旧版本已下架时，搜索目录不能替用户选择新版本。
    if (active && !matches(active, next)) {
      for (const name of ['strategy_id', 'strategy_version', 'tab', 'all', 'page', 'pick']) next.delete(name)
    }
    setParams(next, { replace: true })
  }
  if (!items.length && !requested) return <section className="bt-empty">尚无已登记策略。<button className="bt-link" onClick={retry}>重新加载</button></section>
  return (
    <div ref={split.host} className="strategy-layout">
      <aside className="bt-panel strategy-list" style={collapsed ? undefined : { flexBasis: split.size }}>
        <div className="bt-heading">
          <button className="bt-link" onClick={() => collapse(!collapsed)}>{collapsed ? '展开目录' : '收起目录'}</button>
          {!collapsed && <button className="bt-link" onClick={retry}>刷新目录</button>}
        </div>
        {!collapsed && <>
          <input type="search" aria-label="搜索策略" placeholder="搜索名称、标识或版本" value={search} onChange={e => filter('q', e.target.value)} />
          <div className="bt-actions">
            <select aria-label="用途" value={kind} onChange={e => filter('kind', e.target.value)}>
              <option value="">全部用途</option><option>研究策略</option><option>链路验证</option>
            </select>
            <select aria-label="周期" value={interval} onChange={e => filter('interval', e.target.value)}>
              <option value="">全部周期</option><option value="d">日线</option>
            </select>
          </div>
          {requested && !filtered.length && <small>{items.length ? '没有匹配的策略。' : '尚无已登记策略。'}</small>}
          {filtered.map(item => <button key={strategyKey(item)} className="strategy-option"
            aria-pressed={item === active} onClick={() => select(item)}>
            <strong>{item.strategy_id} · {item.strategy_version}</strong>
            <small>{purpose(item)} · {item.interval === 'd' ? '日线' : item.interval}</small>
          </button>)}
        </>}
      </aside>
      {!collapsed && <div {...split.separator} />}
      {active ? <StrategyView key={JSON.stringify([strategyKey(active), active.parameters, active.constraints])} strategy={active} />
        : requested ? <section className="bt-panel strategy-info">
          <div className="strategy-body">
            <h2>{selected.strategy_id} · 版本 {selected.strategy_version}（未登记）</h2>
            <p className="bt-notice">仅可查阅历史。新回测请明确重选已登记版本并重新预检。</p>
            <Suspense fallback={<p role="status">正在打开历史…</p>}><StrategyHistory strategy={selected} /></Suspense>
          </div>
        </section> : <div className="bt-empty">没有匹配的策略。<button className="bt-link" onClick={() => {
          setParams({}, { replace: true }); collapse(false)
        }}>清除筛选</button></div>}
    </div>
  )
}

export default function StrategiesPage() {
  const { data, ...query } = useBacktestQuery(getStrategies, 'catalog')
  return <div className="bt research">
    <title>策略 · newone</title>
    <div className="bt-heading"><h1>策略</h1><span>只读目录 · 按版本研究</span></div>
    {data ? <Catalog items={data} retry={query.retry} /> : <QueryState name="策略目录" {...query} />}
  </div>
}
