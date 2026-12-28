import { usePreferencesStore } from '@/stores/preferencesStore'

function Options<T extends string>({ label, values, selected, select }: {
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
    <Options label="涨跌配色" selected={prefs.priceScheme} select={prefs.setPriceScheme}
      values={{ cn: '红涨绿跌', intl: '绿涨红跌' }} />
    <div className="price-key">
      <span data-trend="up">▲ 上涨</span><span data-trend="down">▼ 下跌</span><span>＝ 平盘</span>
    </div>
    <small>立即应用到本机页面。业务状态和数据质量标记使用独立颜色。</small>
  </div>
}
