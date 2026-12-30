import { usePreferencesStore } from '@/stores/preferencesStore'

export function Options<T extends string>({ label, values, selected, select }: {
  label: string; values: Record<T, string>; selected: T; select: (value: T) => void
}) {
  return <fieldset>
    <legend>{label}</legend>
    <div className="appearance-options">
      {(Object.keys(values) as T[]).map(key =>
        <button type="button" key={key} aria-pressed={selected === key}
          onClick={() => select(key)}>{values[key]}</button>)}
    </div>
  </fieldset>
}

export default function AppearanceSettings() {
  const prefs = usePreferencesStore()
  return <div className="appearance">
    <Options label="外观" selected={prefs.theme} select={prefs.setTheme}
      values={{ system: '跟随系统', light: '浅色', dark: '深色' }} />
    <Options label="表格密度" selected={prefs.density} select={prefs.setDensity}
      values={{ compact: '紧凑', standard: '标准', relaxed: '宽松' }} />
    <PriceSettings />
    <small>立即应用到本机页面。业务状态和数据质量标记使用独立颜色。</small>
    {prefs.temporary && <small role="alert">本机保存失败，仅本次会话有效。</small>}
  </div>
}

function PriceSettings() {
  const prefs = usePreferencesStore()
  return <>
    <Options label="涨跌配色" selected={prefs.priceScheme} select={prefs.setPriceScheme}
      values={{ cn: '红涨绿跌', intl: '绿涨红跌' }} />
    <div className="price-key">
      <span data-trend="up">▲ 上涨</span><span data-trend="down">▼ 下跌</span><span>＝ 平盘</span>
    </div>
  </>
}

export function ChartSettings() {
  const prefs = usePreferencesStore()
  return <div className="appearance">
    <Options label="默认行情周期" selected={prefs.defaultPeriod}
      select={defaultPeriod => prefs.change({ defaultPeriod })} values={{ d: '日线', '1m': '1 分钟' }} />
    <small>指定周期的链接优先。标的缺少默认周期时，使用已有周期。</small>
    <label><input type="checkbox" checked={prefs.grid}
      onChange={e => prefs.change({ grid: e.target.checked })} /> 显示网格</label>
    <label><input type="checkbox" checked={prefs.crosshair}
      onChange={e => prefs.change({ crosshair: e.target.checked })} /> 显示十字光标</label>
    <PriceSettings />
    {prefs.temporary && <small role="alert">本机保存失败，仅本次会话有效。</small>}
  </div>
}

export function Shortcuts() {
  return <div>
    <p>Ctrl + K　快捷命令　　↑ ↓　选择命令　　Enter　打开</p>
    <p>Ctrl + Shift + L　切换侧栏</p>
    <p>?　快捷键帮助　　Esc　退出当前层</p>
    <h3>行情</h3>
    <p>字母或数字搜索代码，按 ↑ ↓ 换标的，按 ← → 逐根查看。</p>
    <p>滚轮缩放，拖动平移。双击主图切换放大，双击价格轴自动缩放。</p>
    <small>输入法、输入框和弹窗优先。没有提交、取消任务或删除快捷键。</small>
  </div>
}
