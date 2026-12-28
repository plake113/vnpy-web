import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useMarketPreference } from '@/hooks/useMarketPreference'
import { useAppStore } from '@/stores/appStore'
import type { Instrument } from '@/types/market'
import { emptyFilter, matching, periodLabel } from '@/utils/market'
import { newWatch, parseWatch, updateWatch, type WatchAction } from '@/utils/watch'
import { Modal } from './ResearchActions'

const tabs = ['自选', '最近', '全部'] as const
const size = 12

export default function Watchlist({ items, active, visited, choose, expand, available, children }: {
  items?: Instrument[]; active: string; visited: string; choose: (key: string) => void
  expand: () => void; available?: boolean; children?: ReactNode
}) {
  const [watch, save, temporary] = useMarketPreference('watch.v1', newWatch, parseWatch)
  const [tab, switchTo] = useState<typeof tabs[number]>('全部')
  const [filter, set] = useState(emptyFilter)
  const [page, change] = useState(0)
  const [edit, editGroup] = useState<'new' | 'rename'>()
  const [name, rename] = useState('')
  const [error, fail] = useState('')
  const drag = useRef<{ key: string; y: number } | null>(null)
  const [target, highlight] = useState('')
  const suppressClick = useRef(false)
  const search = useRef<HTMLInputElement>(null)
  const push = useAppStore(s => s.pushToast)
  const group = watch.groups[watch.active]
  const directory = useMemo(() => new Map(items?.map(item => [item.instrument_key, item])), [items])
  const list = useMemo(() => {
    if (tab === '全部') return items ?? []
    return (tab === '最近' ? watch.recent : group.keys).map(key => directory.get(key) ?? {
      instrument_key: key, exchange: key.split('.').at(-1)!, symbol: key.split('.')[0], name: null, coverage: [],
      asset_class: null, instrument_type: null, source: null, tick_size: null, lot_size: null,
    })
  }, [items, tab, watch.recent, group, directory])
  const rows = useMemo(() => matching(list, filter), [list, filter])
  const pages = Math.ceil(rows.length / size)
  const at = Math.max(0, Math.min(page, pages - 1))
  function apply(action: WatchAction) {
    try {
      save(updateWatch(watch, action))
      if (action.type === 'add') push('已加入「' + group.name + '」', 'success')
      editGroup(undefined)
    } catch (e) {
      const message = (e as Error).message
      if (edit) fail(message)
      else push(message, 'error')
    }
  }
  useEffect(() => {
    if (visited && visited !== watch.recent[0]) save(updateWatch(watch, { type: 'visit', value: visited }))
  }, [visited, watch, save])
  function filterBy(field: keyof typeof emptyFilter, value: string) {
    set({ ...filter, [field]: value })
    change(0)
  }
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.defaultPrevented || e.isComposing || e.keyCode === 229 || e.altKey || e.ctrlKey || e.metaKey ||
        document.querySelector('dialog[open]') || (e.target instanceof Element && e.target.closest('input,textarea,select,[contenteditable],[role=separator]'))) return
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        if (!rows.length) return
        e.preventDefault()
        const i = rows.findIndex(r => r.instrument_key === active)
        const next = i < 0 ? 0 : Math.min(rows.length - 1, Math.max(0, i + (e.key === 'ArrowDown' ? 1 : -1)))
        if (i === next) return
        change(Math.floor(next / size))
        choose(rows[next].instrument_key)
      } else if (/^[a-z0-9]$/i.test(e.key)) {
        e.preventDefault()
        document.querySelector<HTMLButtonElement>('.is-focused .focus-toggle')?.click()
        expand()
        switchTo('全部')
        filterBy('search', e.key)
        requestAnimationFrame(() => search.current?.focus())
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })
  function focusChart() { document.querySelector<HTMLElement>('.price-chart .chart-frame')?.focus() }
  return <>
    <div className="bt-heading"><h2>标的列表</h2><small>{rows.length} 个</small></div>
    <div className="market-tabs">{tabs.map(t => <button key={t} aria-pressed={tab === t}
      onClick={() => { switchTo(t); change(0) }}>{t}</button>)}</div>
    <input type="search" aria-label="查找标的" ref={search} value={filter.search} placeholder="名称、代码或完整键"
      onChange={e => filterBy('search', e.target.value)}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing || e.keyCode === 229) return
        if (e.key === 'Escape') { e.preventDefault(); filterBy('search', ''); focusChart() }
        if (e.key === 'Enter' && rows.length) { choose(rows[0].instrument_key); focusChart() }
      }} />
    <div className="watch-filter">
      <select aria-label="筛选市场" value={filter.market} onChange={e => filterBy('market', e.target.value)}>
        <option value="">全部市场</option>{[...new Set([...list.map(i => i.exchange), filter.market])].filter(Boolean).sort().map(m => <option key={m}>{m}</option>)}
      </select>
      <select aria-label="筛选品种" value={filter.product} onChange={e => filterBy('product', e.target.value)}>
        <option value="">全部品种</option>{[...new Set([...list.map(i => i.instrument_type || '待核实'), filter.product])].filter(Boolean).map(p => <option key={p}>{p}</option>)}
      </select>
    </div>
    <div className="watch-group">
      <select aria-label="当前自选分组" value={watch.active} onChange={e => { apply({ type: 'switch', value: e.target.value }); change(0) }}>
        {watch.groups.map((g, i) => <option key={i} value={i}>{g.name} · {g.keys.length}</option>)}
      </select>
      {(['new', 'rename'] as const).map(t => <button key={t} className="bt-link" onClick={() => {
        editGroup(t); rename(t === 'new' ? '' : group.name); fail('')
      }}>{t === 'new' ? '新建组' : '改名'}</button>)}
    </div>
    {edit && <Modal title="自选分组" close={() => editGroup(undefined)}>
      <form onSubmit={e => { e.preventDefault(); apply({ type: edit, value: name }); change(0) }}>
        <h2>{edit === 'new' ? '新建自选组' : '重命名分组'}</h2>
        <label>分组名称<input data-initial-focus maxLength={40} value={name} onChange={e => rename(e.target.value)} /></label>
        {error && <p role="alert">{error}</p>}
        <div className="bt-actions"><button className="bt-button primary">保存分组</button>
          <button type="button" className="bt-button" onClick={() => editGroup(undefined)}>取消</button></div>
      </form>
    </Modal>}
    {temporary && <p role="alert">自选和最近记录未能持久保存，仅本次有效。</p>}
    {!items ? <div>{children}<small>目录不可用时只能查找本机记录，仍可在左侧输入完整键。</small></div>
      : <small>{tab === '全部' ? '仅已发布行情目录' : tab === '最近' ? '本机最近访问的 50 个标的' : '拖动或用箭头调整组内顺序'}{!available && ' · 主数据待核实'}</small>}
    {tab !== '自选' && visited === active && active && !directory.has(active) &&
      <button className="bt-link" onClick={() => apply({ type: 'add', value: active })}>加入当前标的</button>}
    <div className="watch-rows">
      {!rows.length && <p className="bt-empty">{tab === '自选' ? '当前组无匹配项，可在全部列表点 ☆ 加入。' : '暂无匹配标的，可直接输入完整键。'}</p>}
      {rows.slice(at * size, (at + 1) * size).map((item, index) => {
        const key = item.instrument_key, added = group.keys.includes(key), pos = at * size + index
        return <div key={key} className="watch-item" data-instrument={key} data-sortable={tab === '自选'} data-target={target === key}>
          <button className="tool-row" aria-pressed={key === active}
            onPointerDown={e => {
              if (tab !== '自选' || e.button !== 0) return
              suppressClick.current = false
              drag.current = { key, y: e.clientY }
              e.currentTarget.setPointerCapture(e.pointerId)
            }}
            onPointerMove={e => {
              if (!drag.current || Math.abs(e.clientY - drag.current.y) < 5) return
              suppressClick.current = true
              highlight(document.elementFromPoint(e.clientX, e.clientY)?.closest<HTMLElement>('[data-instrument]')?.dataset.instrument ?? '')
            }}
            onPointerCancel={() => { drag.current = null; highlight('') }}
            onPointerUp={e => {
              const moving = drag.current
              drag.current = null
              highlight('')
              if (!moving || Math.abs(e.clientY - moving.y) < 5) return
              suppressClick.current = true
              const destination = document.elementFromPoint(e.clientX, e.clientY)?.closest<HTMLElement>('[data-instrument]')?.dataset.instrument
              if (destination && destination !== moving.key) apply({ type: 'move', value: moving.key, target: destination })
            }}
            onClick={e => { if (!e.detail || !suppressClick.current) choose(key); suppressClick.current = false }}>
            <strong>{key}</strong><small>{item.name || '名称待核实'} · {item.coverage.map(c => periodLabel[c.interval]).join(' / ') || '覆盖待核实'}</small>
          </button>
          {tab === '自选' && <div>{[-1, 1].map(d => <button key={d} disabled={!rows[pos + d]} className="bt-link"
            aria-label={(d === 1 ? '下移' : '上移') + key} onClick={() => apply({ type: 'move', value: key, target: rows[pos + d].instrument_key })}>{d === 1 ? '↓' : '↑'}</button>)}</div>}
          <button className="bt-link watch-star" aria-label={(added ? '移出自选' : '加入自选') + key}
            onClick={() => apply({ type: added ? 'remove' : 'add', value: key })}>{added ? '★' : '☆'}</button>
        </div>
      })}
    </div>
    {pages > 1 && <div className="bt-heading"><button className="bt-link" disabled={!at} onClick={() => change(at - 1)}>上一页</button>
      <small>{at + 1} / {pages}</small><button className="bt-link" disabled={at + 1 >= pages} onClick={() => change(at + 1)}>下一页</button></div>}
  </>
}
