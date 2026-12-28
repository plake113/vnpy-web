import { useCollapsed, useSplit } from '@/hooks/useLayout'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { getStrategies } from '@/api/workflow'
import { QueryState } from '@/components/BacktestShared'
import { OpenConfig } from '@/components/ResearchActions'
import { StrategyInputs } from '@/components/StrategyInputs'
import { useBacktestQuery } from '@/hooks/useBacktestQuery'
import type { Strategy } from '@/types/workflow'
import { parameterIssues, selectVersion, strategyKey } from '@/utils/configuration'

const purpose = (item: Strategy) => item.purpose.includes('链路验证') ? '链路验证' : '研究策略'

function StrategyView({ strategy }: { strategy: Strategy }) {
  const [tab, choose] = useState('策略说明')
  const [values, change] = useState<Record<string, string>>({})
  const [bars, setBars] = useState('')
  const history = new URLSearchParams({ strategy_id: strategy.strategy_id, strategy_version: strategy.strategy_version })
  return <section className="bt-panel strategy-info">
    <div className="bt-heading">
      <h2>{strategy.strategy_id} · 版本 {strategy.strategy_version}</h2>
      <OpenConfig origin="策略" values={{ ...selectVersion(strategy), strategy_parameters: values, lookback_bars: bars }}>
        配置回测
      </OpenConfig>
    </div>
    <nav className="bt-tabs">
      {['策略说明', '参数配置', '参数方案', '历史回测'].map(name =>
        <button key={name} aria-pressed={name === tab} onClick={() => choose(name)}>{name}</button>)}
    </nav>
    <div className="strategy-body">
      {tab === '策略说明' && <>
        <h2>{purpose(strategy)} · {strategy.interval === 'd' ? '日线' : strategy.interval}</h2>
        <p>{strategy.purpose}</p>
        <p>静态观察窗口下限 {strategy.minimum_lookback_bars} 根。实际要求以参数预检为准。</p>
        <button className="bt-link" onClick={() => choose('参数配置')}>填写参数 →</button>
      </>}
      {tab === '参数配置' && <>
        <StrategyInputs strategy={strategy} values={values} update={change} errors={parameterIssues(strategy, values)} />
        <label>观察窗口（根）<input value={bars} onChange={e => setBars(e.target.value)} inputMode="numeric" /></label>
      </>}
      {tab === '参数方案' && <p>本机参数方案尚未接入，可先在参数配置中填写并带入回测。</p>}
      {tab === '历史回测' && <Link className="bt-link" to={'/backtests?' + history}>查看此版本已发布报告 →</Link>}
    </div>
  </section>
}

function Catalog({ items, retry }: { items: Strategy[]; retry: () => void }) {
  const [selected, select] = useState('')
  const [collapsed, collapse] = useCollapsed('strategies')
  const split = useSplit('strategyWidth', '策略目录宽度', 'left', 270)
  const [search, setSearch] = useState('')
  const [kind, setKind] = useState('')
  const [interval, setInterval] = useState('')
  const filtered = items.filter(item => (!interval || item.interval === interval) && (!kind || purpose(item) === kind)
    && [item.strategy_id, item.strategy_version, item.purpose].join(' ').toLowerCase().includes(search.trim().toLowerCase()))
  const active = filtered.find(item => strategyKey(item) === selected) ?? filtered[0]
  if (!items.length) return <section className="bt-empty">尚无已登记策略。<button className="bt-link" onClick={retry}>重新加载</button></section>
  return (
    <div ref={split.host} className="strategy-layout">
      <aside className="bt-panel strategy-list" style={collapsed ? undefined : { flexBasis: split.size }}>
        <button className="bt-link" onClick={() => collapse(!collapsed)}>{collapsed ? '展开目录' : '收起目录'}</button>
        {!collapsed && <>
          <input type="search" aria-label="搜索策略" placeholder="搜索名称、标识或版本" value={search} onChange={e => setSearch(e.target.value)} />
          <div className="bt-actions">
            <select aria-label="用途" value={kind} onChange={e => setKind(e.target.value)}>
              <option value="">全部用途</option><option>研究策略</option><option>链路验证</option>
            </select>
            <select aria-label="周期" value={interval} onChange={e => setInterval(e.target.value)}>
              <option value="">全部周期</option><option value="d">日线</option>
            </select>
          </div>
          {filtered.map(item => <button key={strategyKey(item)} className="strategy-option"
            aria-pressed={item === active} onClick={() => select(strategyKey(item))}>
            <strong>{item.strategy_id} · {item.strategy_version}</strong>
            <small>{purpose(item)} · {item.interval === 'd' ? '日线' : item.interval}</small>
          </button>)}
        </>}
      </aside>
      {!collapsed && <div {...split.separator} />}
      {active ? <StrategyView key={strategyKey(active)} strategy={active} />
        : <div className="bt-empty">没有匹配的策略。<button className="bt-link" onClick={() => {
          setKind(''); setInterval(''); setSearch(''); collapse(false)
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
