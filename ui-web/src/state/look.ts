/* The served front end's persisted appearance preference and its DOM effect. */

import { makeStore } from './store'

export interface LookState {
  avatar?: 'material' | 'flat'
  pauseAvatars?: boolean
  theme: string
  codeFont: string
  motion: string
}

const KEY = 'raven.gui.look'
const DEFAULT: LookState = { theme: 'light', codeFont: 'system', motion: 'on' }

let state: LookState = { ...DEFAULT }

export const avatars = makeStore({ flat: false, paused: false })

function updateAvatars(): void {
  avatars.set({ flat: state.avatar === 'flat', paused: state.motion === 'off' || !!state.pauseAvatars })
}

type NativeWindow = Window & {
  webkit?: { messageHandlers?: { raven?: { postMessage(value: unknown): void } } }
}

function tellNativeTheme(): void {
  /* The stored preference, not the scheme it currently resolves to: "system"
     is what lets the native window follow the OS again. Posting the effective
     theme pinned the app to whatever it was showing, so System was unreachable
     and later OS appearance changes were ignored. */
  try {
    const native = window as NativeWindow
    native.webkit?.messageHandlers?.raven?.postMessage({ type: 'theme', value: state.theme })
  } catch {
    /* The browser host may expose a partial native bridge. */
  }
}

function apply(): void {
  const data = document.documentElement.dataset
  if (state.theme === 'system') delete data.theme
  else data.theme = state.theme
  data.motion = state.motion
  data.font = state.codeFont
  updateAvatars()
  tellNativeTheme()
}

function save(): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(state))
  } catch {
    /* Storage may be unavailable in private mode or over quota. */
  }
}

export function load(): void {
  state = { ...DEFAULT }
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(KEY) || 'null')
    if (raw && typeof raw === 'object') {
      const value = raw as Partial<LookState>
      if (value.theme) state.theme = value.theme
      if (value.codeFont) state.codeFont = value.codeFont
      if (value.avatar === 'flat' || value.avatar === 'material') state.avatar = value.avatar
      if (typeof value.pauseAvatars === 'boolean') state.pauseAvatars = value.pauseAvatars
      if (value.motion) state.motion = value.motion
    }
  } catch {
    /* The defaults are the fallback for malformed or unavailable storage. */
  }
  apply()
}

export const get = (): LookState => ({ ...state })

export function set(patch: Partial<LookState>): void {
  if (patch.avatar) state.avatar = patch.avatar
  if (patch.pauseAvatars !== undefined) state.pauseAvatars = patch.pauseAvatars
  if (patch.theme) state.theme = patch.theme
  if (patch.codeFont) state.codeFont = patch.codeFont
  if (patch.motion) state.motion = patch.motion
  apply()
  save()
}

/* Test seam only: the theme the reader picked is the module's. */
export function _resetForTests(): void {
  state = { ...DEFAULT }
  avatars._resetForTests()
}
