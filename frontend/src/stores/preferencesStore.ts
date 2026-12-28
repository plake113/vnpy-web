/** 本机外观与布局偏好。与草稿、研究记录及运行配置分开存储。 */
import { create } from 'zustand'
import { readPreference, remember } from '@/hooks/useLayout'
import { useAppStore } from './appStore'

export type ThemeMode = 'light' | 'dark' | 'system'
export type PriceScheme = 'cn' | 'intl'
export type Density = 'compact' | 'standard' | 'relaxed'

interface Appearance {
  theme: ThemeMode
  priceScheme: PriceScheme
  density: Density
}

export function readAppearance(): Appearance {
  const theme = readPreference('theme')
  const density = readPreference('density')
  return {
    theme: theme === 'dark' || theme === 'light' ? theme : 'system',
    priceScheme: readPreference('priceScheme') === 'intl' ? 'intl' : 'cn',
    density: density === 'compact' || density === 'relaxed' ? density : 'standard',
  }
}

interface PreferencesState extends Appearance {
  railCollapsed: boolean
  setTheme: (theme: ThemeMode) => void
  setPriceScheme: (scheme: PriceScheme) => void
  setDensity: (density: Density) => void
  setRailCollapsed: (collapsed: boolean) => void
}

export const usePreferencesStore = create<PreferencesState>((set) => {
  function change(update: Partial<Appearance>) {
    set(update)
    for (const [key, value] of Object.entries(update)) {
      if (!remember(key, value)) useAppStore.getState().pushToast('无法保存外观偏好，仅在本次会话生效。', 'error')
    }
  }
  return {
    ...readAppearance(),
    railCollapsed: readPreference('rail') === 'true',
    setTheme: theme => change({ theme }),
    setPriceScheme: priceScheme => change({ priceScheme }),
    setDensity: density => change({ density }),
    setRailCollapsed: railCollapsed => { set({ railCollapsed }); remember('rail', String(railCollapsed)) },
  }
})
