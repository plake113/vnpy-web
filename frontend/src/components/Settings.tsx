import { useState } from 'react'
import { noticeNames, usePreferencesStore, type Category } from '@/stores/preferencesStore'
import AppearanceSettings, { ChartSettings, Options, Shortcuts } from './AppearanceSettings'
import { Modal } from './ResearchActions'

const sections = ['外观', '工作区', '图表', '通知', '快捷键', '关于'] as const

export default function Settings({ close }: { close: () => void }) {
  const [section, select] = useState<typeof sections[number]>('外观')
  const [confirm, ask] = useState(false)
  const prefs = usePreferencesStore()
  return <Modal title="系统设置" close={close}>
    <div className="bt-heading"><h2>系统设置</h2><button className="bt-button" onClick={close}>关闭</button></div>
    <div className="settings-body">
      <nav aria-label="设置分类">
        {sections.map(name => <button key={name} className="bt-button" aria-pressed={name === section}
          onClick={() => select(name)}>{name}</button>)}
      </nav>
      <section aria-label={section}>
        {section === '外观' && <AppearanceSettings />}
        {section === '图表' && <ChartSettings />}
        {section === '工作区' && <div className="appearance">
          <Options label="启动时打开" selected={prefs.startup} select={startup => prefs.change({ startup })}
            values={{ home: '工作台', market: '行情', last: '上次页面' }} />
          <small>从首页启动时生效。直接链接优先。</small>
          <label><input type="checkbox" checked={prefs.rememberRail}
            onChange={e => prefs.change({ rememberRail: e.target.checked })} /> 记忆桌面侧栏折叠状态</label>
          <p>简体中文 · 北京时间（UTC+8）</p>
        </div>}
        {section === '通知' && <div className="appearance">
          {(Object.keys(noticeNames) as Category[]).map(key => <label key={key}>
            <input type="checkbox" checked={prefs[key]} onChange={e => prefs.change({ [key]: e.target.checked })} /> {noticeNames[key]}
          </label>)}
          <small>按页面查询结果记录最近 100 条。关闭某类提醒会保留历史。关闭页面后不推送。</small>
        </div>}
        {section === '快捷键' && <Shortcuts />}
        {section === '关于' && <>
          <h3>newone · 研究工作区 V1</h3>
          <p>用于历史行情研究和单标的日线回测。无实盘交易入口。</p>
          <p>本机偏好与研究资料保存在当前浏览器，不跨设备同步。服务版本与检查时间见顶栏系统状态。</p>
          <p>简体中文 · 北京时间（UTC+8）</p>
        </>}
      </section>
    </div>
    <div className="bt-actions">
      <button className="bt-button" onClick={() => ask(true)}>恢复默认偏好</button>
      {prefs.temporary
        ? section !== '外观' && section !== '图表' && <small role="alert">本机保存失败，仅本次会话有效。</small>
        : <small>更改即时应用，保存在本机。</small>}
    </div>
    {confirm && <Modal title="确认恢复默认偏好" close={() => ask(false)}>
      <h3>恢复默认偏好？</h3>
      <p>将重置外观、布局、启动页、图表和通知偏好。自选、画线、收藏、参数方案、草稿、已有通知和历史报告均保留。</p>
      <div className="bt-actions">
        <button className="bt-button" onClick={() => ask(false)}>取消</button>
        <button className="bt-button primary" onClick={() => { prefs.reset(); ask(false) }}>确认恢复</button>
      </div>
    </Modal>}
  </Modal>
}
