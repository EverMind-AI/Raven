// @vitest-environment happy-dom
import { act, cleanup, fireEvent, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as look from '../../../state/look'
import { resetSources, setSources } from '../../../state/sources'
import { install, modelSource, mount, source as settingsSource } from '../../../test/settingsHarness'
import * as store from '../store'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const toasts = vi.hoisted(() => ({ calls: [] as string[] }))
vi.mock('../../../state/toast', () => ({ show: (t: string) => { toasts.calls.push(t) }, subscribe: () => () => {}, get: () => [] }))


beforeEach(() => {
  setSources({ settings: settingsSource, model: modelSource })
})

afterEach(() => {
  cleanup()
  store._resetForTests()
  vi.restoreAllMocks()
  resetSources()
  localStorage.clear()
  look.load()
  toasts.calls = []
})

describe('general page', () => {
  it('the language pick goes to the source, which owns what a flip means', async () => {
    const { calls } = install()
    await mount('general')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.general.lang_en')) })
    expect(calls).toEqual([['setLang', 'en']])
  })

  it('the theme pick writes the look store and the document attribute, not the config', async () => {
    const { calls } = install()
    await mount('general')
    await act(async () => { fireEvent.click(screen.getByText('gui.settings.general.theme_dark')) })
    expect(look.get().theme).toBe('dark')
    expect(document.documentElement.dataset.theme).toBe('dark')
    const cards = screen.getAllByRole('radio')
    expect(cards.map((c) => c.textContent)).toEqual([
      'gui.settings.general.theme_system', 'gui.settings.general.theme_light', 'gui.settings.general.theme_dark',
    ])
    expect(cards.map((c) => c.getAttribute('aria-checked'))).toEqual(['false', 'false', 'true'])
    expect(calls).toEqual([])
  })

  it('switches avatar style locally without changing playback or theme', async () => {
    const { calls } = install()
    look.set({ theme: 'dark', motion: 'off' })
    await mount('general')
    const material = screen.getByText('gui.settings.general.avatar_material')
    const flat = screen.getByText('gui.settings.general.avatar_flat')
    expect(material.getAttribute('aria-pressed')).toBe('true')
    await act(async () => { fireEvent.click(flat) })
    expect(flat.getAttribute('aria-pressed')).toBe('true')
    expect(material.getAttribute('aria-pressed')).toBe('false')
    expect(look.avatars.get()).toEqual({ flat: true, paused: true })
    await act(async () => { fireEvent.click(material) })
    expect(look.get()).toMatchObject({ avatar: 'material', motion: 'off', theme: 'dark' })
    expect(calls).toEqual([])
  })

  it('turns motion off from General, pausing avatars and persisting the choice', async () => {
    const { calls } = install()
    await mount('general')
    const sw = screen.getByRole('switch', { name: 'gui.set.motion' })
    expect(sw.getAttribute('aria-checked')).toBe('false')
    await act(async () => { fireEvent.click(sw) })
    expect(sw.getAttribute('aria-checked')).toBe('true')
    expect(look.get().motion).toBe('off')
    expect(document.documentElement.dataset.motion).toBe('off')
    expect(look.avatars.get()).toEqual({ flat: false, paused: true })
    expect(JSON.parse(localStorage.getItem('raven.gui.look') || '{}')).toMatchObject({ motion: 'off' })
    look.load()
    expect(look.get().motion).toBe('off')
    expect(look.avatars.get().paused).toBe(true)
    await act(async () => { fireEvent.click(screen.getByRole('switch', { name: 'gui.set.motion' })) })
    expect(look.get().motion).toBe('on')
    expect(look.avatars.get().paused).toBe(false)
    expect(calls).toEqual([])
  })

  it('says what each setting is for under its name', async () => {
    install()
    await mount('general')
    const rows: Array<[string, string]> = [
      ['gui.settings.general.language', 'gui.settings.general.language_sub'],
      ['gui.settings.general.theme', 'gui.settings.general.theme_sub'],
      ['gui.settings.general.avatar', 'gui.settings.general.avatar_sub'],
      ['gui.set.motion', 'gui.set.motion_hint'],
    ]
    for (const [title, sub] of rows) {
      const el = screen.getByText(title, { selector: '.settings-gen-t' })
      expect(el.nextElementSibling!.textContent).toBe(sub)
    }
  })

  it('offers no desktop-notification switch', async () => {
    /* The row is gone from the page, not from the tree: src/lib/notifications
       and its writer in state/session/runtime.ts are untouched, and this is
       what says the reader is no longer offered the setting. */
    Object.defineProperty(window, 'Notification', { value: { permission: 'granted', requestPermission: async () => 'granted' }, configurable: true })
    install()
    await mount('general')
    expect(screen.queryByRole('switch', { name: 'gui.settings.general.notify' })).toBeNull()
    expect(screen.queryByText('gui.settings.general.notify')).toBeNull()
  })
})
