/** 全局偏好（zustand）：主题、涨跌配色、侧栏折叠。 */

import { readPreference, remember } from '@/hooks/useLayout'
import { create } from 'zustand'

export type ThemeMode = 'light' | 'dark' | 'system'
export type PriceScheme = 'cn' | 'intl'

interface PreferencesState {
  theme: ThemeMode
  priceScheme: PriceScheme
  railCollapsed: boolean
  setTheme: (theme: ThemeMode) => void
  setPriceScheme: (scheme: PriceScheme) => void
  setRailCollapsed: (collapsed: boolean) => void
}

const theme = readPreference('theme')
export const usePreferencesStore = create<PreferencesState>((set) => ({
  theme: theme === 'dark' || theme === 'system' ? theme : 'light',
  priceScheme: 'cn',
  railCollapsed: readPreference('rail') === 'true',
  setTheme: (theme) => { set({ theme }); remember('theme', theme) },
  setPriceScheme: (priceScheme) => set({ priceScheme }),
  setRailCollapsed: (railCollapsed) => { set({ railCollapsed }); remember('rail', String(railCollapsed)) },
}))
