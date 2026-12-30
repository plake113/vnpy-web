import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type HTMLAttributes } from 'react'

export function readPreference(key: string) {
  try { return localStorage.getItem('newone.layout.' + key) } catch { return null }
}

export function remember(key: string, value: string) {
  try {
    localStorage.setItem('newone.layout.' + key, value)
    return true
  } catch { return false }
}

export function useCollapsed(key: string) {
  const [value, set] = useState(() => readPreference(key) === 'true')
  useEffect(() => {
    const reset = () => set(false)
    window.addEventListener('newone-reset-layout', reset)
    return () => window.removeEventListener('newone-reset-layout', reset)
  }, [])
  return [value, (next: boolean) => { set(next); remember(key, String(next)) }] as const
}

export function useNarrow() {
  const [narrow, set] = useState(false)
  useLayoutEffect(() => {
    const media = matchMedia('(max-width: 899px)')
    const update = () => set(media.matches)
    update()
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])
  return narrow
}

export function clampSize(size: number, min: number, max: number) {
  return Math.max(min, Math.min(max, Math.round(size)))
}

/** 仅拖动或按键时写入偏好。自动收窄不会覆盖桌面尺寸。 */
export function useSplit(key: string, label: string, side: 'right' | 'top' | 'left', initial: number) {
  const host = useRef<HTMLDivElement>(null)
  const drag = useRef<{ origin: number; size: number } | null>(null)
  const [preferred, set] = useState(() => Number(readPreference(key)) || initial)
  useEffect(() => {
    const reset = () => set(initial)
    window.addEventListener('newone-reset-layout', reset)
    return () => window.removeEventListener('newone-reset-layout', reset)
  }, [initial])
  const [limit, resize] = useState(600)
  const vertical = side === 'top'
  const min = vertical ? 210 : 216
  const max = Math.max(min, limit)
  const size = clampSize(preferred, min, max)
  useLayoutEffect(() => {
    const update = () => resize(Math.round(vertical ? window.innerHeight * 0.66 : (host.current?.clientWidth || 0) * 0.44))
    const observer = new ResizeObserver(update)
    if (host.current) observer.observe(host.current)
    window.addEventListener('resize', update)
    update()
    return () => { observer.disconnect(); window.removeEventListener('resize', update) }
  }, [vertical])
  function change(value: number) {
    const next = clampSize(value, min, max)
    set(next)
    remember(key, String(next))
  }
  const direction = side === 'right' ? -1 : 1
  const separator: HTMLAttributes<HTMLDivElement> = {
    role: 'separator', tabIndex: 0, className: 'split-bar', 'aria-label': label,
    'aria-orientation': vertical ? 'horizontal' : 'vertical',
    'aria-valuemin': min, 'aria-valuemax': max, 'aria-valuenow': size, 'aria-valuetext': size + ' 像素',
    onPointerDown(e) {
      if (e.button !== 0) return
      e.currentTarget.setPointerCapture(e.pointerId)
      drag.current = { origin: vertical ? e.clientY : e.clientX, size }
    },
    onPointerMove(e) {
      if (!drag.current || !e.currentTarget.hasPointerCapture(e.pointerId)) return
      change(drag.current.size + direction * ((vertical ? e.clientY : e.clientX) - drag.current.origin))
    },
    onLostPointerCapture() { drag.current = null },
    onKeyDown(e) {
      const keys = vertical ? ['ArrowUp', 'ArrowDown'] : ['ArrowLeft', 'ArrowRight']
      if (!keys.includes(e.key)) return
      e.preventDefault()
      change(size + direction * (e.key === keys[0] ? -16 : 16))
    },
  }
  return { host, size, separator }
}

export function useFocusChart() {
  const [focused, focus] = useState(false)
  const button = useRef<HTMLButtonElement>(null)
  const position = useRef(0)
  function toggle() {
    if (!focused) position.current = document.querySelector('main')?.scrollTop ?? 0
    focus(!focused)
  }
  useLayoutEffect(() => {
    if (!focused) return
    const main = document.querySelector('main')
    const exit = button.current
    exit?.focus({ preventScroll: true })
    function escape(e: KeyboardEvent) {
      if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing || e.keyCode === 229 || document.querySelector('dialog[open]')
        || (e.target instanceof Element && e.target.closest('input,textarea,select,[contenteditable],[role=textbox]'))) return
      e.preventDefault()
      focus(false)
    }
    window.addEventListener('keydown', escape)
    return () => {
      window.removeEventListener('keydown', escape)
      if (main) requestAnimationFrame(() => { main.scrollTop = position.current })
    }
  }, [focused])
  return { focused, toggle, button }
}

const darkQuery = '(prefers-color-scheme: dark)'
function subscribeSystem(update: () => void) {
  const media = matchMedia(darkQuery)
  media.addEventListener('change', update)
  return () => media.removeEventListener('change', update)
}

export function resolveTheme(theme: string, dark: boolean) {
  return theme === 'system' ? (dark ? 'dark' : 'light') : theme
}

export function useTheme(theme: string, priceScheme: string, density: string, grid: boolean, crosshair: boolean) {
  const systemDark = useSyncExternalStore(subscribeSystem, () => matchMedia(darkQuery).matches, () => false)
  const resolved = resolveTheme(theme, systemDark)
  useLayoutEffect(() => {
    const root = document.documentElement
    if (root.dataset.theme !== resolved) root.dataset.theme = resolved
    if (root.dataset.priceScheme !== priceScheme) root.dataset.priceScheme = priceScheme
    root.dataset.density = density
    root.dataset.grid = String(grid)
    root.dataset.crosshair = String(crosshair)
  }, [resolved, priceScheme, density, grid, crosshair])
  return resolved
}

export function shortcut(e: KeyboardEvent) {
  if (e.isComposing || e.keyCode === 229 || e.defaultPrevented || e.repeat || e.altKey) return
  if (e.metaKey) return !e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === 'k' ? 'commands' : undefined
  if (e.ctrlKey && e.shiftKey && e.key.toLowerCase() === 'l') return 'sidebar'
  if (e.ctrlKey && !e.shiftKey && e.key.toLowerCase() === 'k') return 'commands'
  if (!e.ctrlKey && e.key === '?') return 'help'
}

export function useShortcut(open: (action: 'commands' | 'sidebar' | 'help') => void) {
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const action = shortcut(e)
      if (!action || document.querySelector('dialog[open]') || (e.target instanceof Element
        && e.target.closest('input,textarea,select,[contenteditable],[role=textbox]'))) return
      e.preventDefault()
      open(action)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])
}
