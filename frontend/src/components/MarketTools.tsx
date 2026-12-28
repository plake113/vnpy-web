import { useEffect, useState } from 'react'
import { useMarketPreference } from '@/hooks/useMarketPreference'
import { timestamp } from '@/utils/backtests'
import { measure, parseDrawings, restoreRange, tools, twoPoints, type Drawing, type Point, type Tool } from '@/utils/drawings'
import { defaults, restoreLayers, validate, type Layer } from '@/utils/indicators'
import type { Bar } from '@/types/market'
import { Modal } from './ResearchActions'

function Settings({ layers, apply, close }: { layers: Layer[]; apply: (next: Layer[]) => void; close: () => void }) {
  const [draft, set] = useState(layers)
  function change(i: number, patch: Partial<Layer>) { set(draft.map((d, j) => i === j ? { ...d, ...patch } : d)) }
  return <Modal title="技术指标" close={close} wide>
    <div className="bt-heading"><h2>技术指标</h2><button className="bt-button" onClick={close}>取消</button></div>
    <p>完整窗口后才显示。EMA 用均值起算，BOLL 用总体标准差，RSI 用 Wilder 平滑，K、D 初值为 50。</p>
    {draft.map((d, i) => <div className="layer-edit" key={d.id}>
      <label><input type="checkbox" checked={d.enabled} onChange={e => change(i, { enabled: e.target.checked })} />{d.id}</label>
      {d.labels.map((label, j) => <label key={label}>{label}
        <input aria-label={d.id + ' ' + label} type="number" min="1" max="500" step={label === '倍数' ? 'any' : 1} value={d.params[j] || ''}
          onChange={e => change(i, { params: d.params.map((v, k) => k === j ? Number(e.target.value) : v) })} /></label>)}
      <label>颜色<input aria-label={d.id + ' 颜色'} type="color" value={d.color || '#5267cc'} onChange={e => change(i, { color: e.target.value })} /></label>
      <button className="bt-link" disabled={!d.color} onClick={() => change(i, { color: '' })}>{d.color ? '随主题' : '自动'}</button>
      {d.id !== 'VOL' && <label>线宽<select aria-label={d.id + ' 线宽'} value={d.width}
        onChange={e => change(i, { width: Number(e.target.value) as Layer['width'] })}>{[1, 2, 3, 4].map(n => <option key={n}>{n}</option>)}</select></label>}
      {validate(d) && <small role="alert">{validate(d)}</small>}
    </div>)}
    <div className="bt-actions"><button className="bt-button primary" disabled={draft.some(d => !!validate(d))}
      onClick={() => { apply(draft); close() }}>应用指标</button>
      <button className="bt-button" onClick={() => set(defaults())}>恢复默认</button></div>
  </Modal>
}

function EditDrawing({ drawing, rows, save, close }: {
  drawing: Drawing; rows: Bar[]; save: (d: Drawing) => void; close: () => void
}) {
  const [draft, set] = useState(drawing)
  const valid = (p: Point) => Number.isFinite(p.price) && rows.some(r => r.datetime === p.time)
  return <Modal title="编辑标注" close={close}>
    <h2>{drawing.kind} · 编辑标注</h2>
    <div className="annotation-form">
      {(['a', 'b'] as const).map(k => {
        const point = draft[k]
        if (!point) return null
        const i = rows.findIndex(r => r.datetime === point.time)
        return <div key={k}>
          <label>{k === 'a' ? '锚点' : '终点'} · {timestamp(point.time)}（北京）
            <input type="range" aria-label={k + ' 时刻'} min="0" max={rows.length - 1} value={Math.max(i, 0)}
              onChange={e => set({ ...draft, [k]: { ...point, time: rows[Number(e.target.value)].datetime } })} /></label>
          <label>价格<input type="number" step="any" value={Number.isFinite(point.price) ? point.price : ''}
            onChange={e => set({ ...draft, [k]: { ...point, price: e.target.valueAsNumber } })} /></label>
          {i < 0 && <p>原锚点不在当前区间，需调整时刻或重新加载原区间。</p>}
        </div>
      })}
      <label>文字<input data-initial-focus maxLength={120} value={draft.label} onChange={e => set({ ...draft, label: e.target.value })} /></label>
      <label>颜色<input type="color" value={draft.color} onChange={e => set({ ...draft, color: e.target.value })} /></label>
    </div>
    <div className="bt-actions"><button className="bt-button primary" disabled={!valid(draft.a) || !!draft.b && !valid(draft.b)
      || draft.kind === '文字' && !draft.label.trim()} onClick={() => save(draft)}>保存标注</button>
      <button className="bt-button" onClick={close}>取消</button></div>
  </Modal>
}

export function useMarketTools(rows: Bar[], key: string, focus: () => void) {
  const [layers, apply, layerWarning] = useMarketPreference('indicators.v1', defaults, restoreLayers)
  const [marks, save, markWarning] = useMarketPreference('draw.v1.' + key, (): Drawing[] => [], parseDrawings)
  const [range, select, rangeWarning] = useMarketPreference('range.v1.' + key, (): string[] => [], v => restoreRange(v, rows))
  const [settings, configure] = useState(false)
  const [expanded, expand] = useState(false)
  const [tool, start] = useState<Tool>()
  const [point, anchor] = useState<Point>()
  const [editing, edit] = useState<{ index: number; drawing: Drawing }>()
  const [removing, remove] = useState<number>()
  const [ruler, setRuler] = useState<Drawing>()
  const measurement = ruler && measure(ruler.a, ruler.b!)
  function begin(kind?: Tool) { anchor(undefined); start(kind); focus() }
  function pick(p: Point) {
    if (!tool) return
    if (!point && twoPoints(tool)) { anchor(p); return }
    const d: Drawing = { kind: tool, a: point ?? p, b: point ? p : undefined, label: '', color: '#3576e8' }
    if (tool === '选区') select(restoreRange([d.a.time, p.time], rows))
    else if (tool === '测量') setRuler({ ...d, color: '#e08724' })
    else if (tool === '文字') edit({ index: marks.length, drawing: d })
    else save([...marks, d])
    begin()
  }
  useEffect(() => {
    function escape(e: KeyboardEvent) {
      if (e.key !== 'Escape' || e.isComposing || e.keyCode === 229 || e.defaultPrevented || (e.target instanceof Element && e.target.closest('input,textarea,select,[contenteditable]')) || document.querySelector('dialog[open]')) return
      if (tool || expanded) {
        e.preventDefault()
        if (tool) begin()
        else { expand(false); focus() }
      }
    }
    window.addEventListener('keydown', escape, true)
    return () => window.removeEventListener('keydown', escape, true)
  })
  const shapes = [...marks]
  if (ruler) shapes.push(ruler)
  if (point) shapes.push({ kind: '文字', a: point, color: '#de8124', label: '起点' })
  const panel = <>
    <div className="bt-actions">
      <button className="bt-button" onClick={() => configure(true)}>指标</button>
      <button className="bt-button" aria-expanded={expanded} onClick={() => { expand(!expanded); begin() }}>画线 · {marks.length}</button>
      <button className="bt-button" onClick={() => begin(tool === '选区' ? undefined : '选区')}>{tool === '选区' ? '取消选区' : '选择区间'}</button>
      {!!range.length && <button className="bt-link" onClick={() => { select([]); begin() }}>清空选区</button>}
      <button className="bt-button" onClick={() => begin(tool === '测量' ? undefined : '测量')}>{tool === '测量' ? '取消测量' : '测量'}</button>
      {ruler && <button className="bt-link" onClick={() => { setRuler(undefined); begin() }}>清除测量</button>}
    </div>
    {expanded && <div className="drawing-list">
      <div className="bt-actions">{tools.slice(0, 4).map(t => <button className="bt-button" aria-pressed={tool === t}
        key={t} onClick={() => begin(tool === t ? undefined : t)}>{t}</button>)}</div>
      {marks.map((d, i) => <div key={i} className="bt-actions">
        <span style={{ color: d.color }}>●</span><small>{d.kind}　{d.label}　{timestamp(d.a.time)} @ {d.a.price}
          {d.b && ' → ' + timestamp(d.b.time) + ' @ ' + d.b.price}</small>
        <button className="bt-link" onClick={() => edit({ index: i, drawing: d })}>编辑</button>
        <button className="bt-link" onClick={() => remove(i)}>删除</button>
      </div>)}
    </div>}
    {tool && <strong role="status">{tool} · 请在主图选择{point ? '终点' : twoPoints(tool) ? '起点' : '位置'}，Esc 取消</strong>}
    {measurement && <small>测量　{timestamp(measurement.start)} 至 {timestamp(measurement.end)}　价差 {measurement.delta > 0 ? '+' : ''}{Number(measurement.delta.toFixed(6))}</small>}
    {(markWarning || layerWarning || rangeWarning) && <p role="alert">本机图表设置无法保存或读取，变更仅本次有效。</p>}
    {settings && <Settings layers={layers} apply={apply} close={() => { configure(false); focus() }} />}
    {editing && <EditDrawing rows={rows} drawing={editing.drawing} close={() => { edit(undefined); focus() }}
      save={d => { const next = [...marks]; next[editing.index] = d; save(next); edit(undefined); focus() }} />}
    {removing != null && <Modal title="删除标注" close={() => remove(undefined)}>
      <h2>确认删除这条{marks[removing].kind}？</h2>
      <div className="bt-actions"><button className="bt-button" onClick={() => remove(undefined)}>取消</button>
        <button className="bt-button primary" onClick={() => { save(marks.filter((_, i) => i !== removing)); remove(undefined) }}>确认删除</button></div>
    </Modal>}
  </>
  return { panel, layers, range, shapes, pick, tool }
}
