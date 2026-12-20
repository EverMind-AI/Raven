// @vitest-environment happy-dom
/* The workspace (state/workdir.ts), as the page draws it: the chip on a
   draft's "@" menu (src/chrome/AtMenu.tsx) naming the default or the folder
   picked, the popover off it (src/chrome/WorkdirPopover.tsx) with default /
   recent folders / the host's folder dialog or the in-page walk, the tag
   beside a conversation's title
   (src/chrome/WorkdirTag.tsx) that names the folder it runs in, how a pick is
   staged for the create and dropped with the draft, the walk through the
   workspace source's listing with a folder the engine would refuse greyed and
   explained, and the two notes for a page with nothing to browse or a listing
   that failed. */
import { act } from 'react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { resetTranslator, setTranslator } from '../i18n/t'
import { _resetForTests as resetSession, setCurrent } from '../lib/session'
import { absorb, resetCapabilities } from '../rpc/capabilities'
import { mountPageRoot } from '../test/pageRoot'
import { resetSources, setSources } from './sources'
import * as wd from './workdir'

import type { RailSource, SessRow } from '../features/rail/types'
import type { DirListing, WorkspaceSource } from '../features/workspace/types'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

let unmount = (): void => {}
let rows: SessRow[] = []

function rail(next: SessRow[]): void {
  rows = next
  setSources({
    rail: {
      snapshot: () => ({ rows, cur: null, busy: false }),
      replace: () => {},
      open: () => {},
    } satisfies RailSource,
  })
}

const row = (id: string, workdir: string | null): SessRow => ({ id, title: id, workdir, persisted: true })

/* A gateway elsewhere: it may offer the walk, but no dialog of its own can
   reach the reader, so the menu's last row is the in-page browser. */
function workspace(dirs?: WorkspaceSource['dirs']): void {
  setSources({
    workspace: {
      shortPath: (p) => p,
      hostPlatform: () => 'darwin',
      hostIsLocal: () => false,
      ...(dirs ? { dirs } : {}),
    } satisfies WorkspaceSource,
  })
}

/* The gateway on this desktop, with its folder dialog: the menu's last row
   opens that instead. */
function desktop(pickDir: WorkspaceSource['pickDir']): void {
  absorb(['jsonrpc-2.0', 'subscriptions', 'cli-dispatch', 'folder-dialog-v1'])
  setSources({
    workspace: {
      shortPath: (p) => p,
      hostPlatform: () => 'darwin',
      hostIsLocal: () => true,
      dirs: async () => ({ path: '/home/me', parent: '/home', home: '/home/me', ok: true, entries: [] }),
      pickDir,
    } satisfies WorkspaceSource,
  })
}

beforeEach(() => {
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  rail([])
  unmount = mountPageRoot()
})

afterEach(() => {
  act(() => { unmount() })
  unmount = () => {}
  wd._resetForTests()
  resetSession()
  resetSources()
  resetCapabilities()
  resetTranslator()
  document.body.innerHTML = ''
})

/* The folder is chosen from a row of the "@" menu, which is also what names it.
   Opened here rather than stubbed, because whether the row is offered at all is
   half of what these cases are about. */
const atBtn = (): HTMLButtonElement => document.getElementById('atBtn') as HTMLButtonElement
function folderRow(): HTMLButtonElement | null {
  if (document.getElementById('atPop')!.dataset.open !== 'true') act(() => atBtn().click())
  const rows = [...document.querySelectorAll<HTMLButtonElement>('#atPop .prow')]
  return rows.find((row) => row.querySelector('.nm')?.textContent === 'gui.at.folder') ?? null
}
/** What that row says the folder is, or '' where the row is not offered. */
const name = (): string => folderRow()?.querySelector('.chrome-at-count')?.textContent ?? ''
const tag = (): HTMLElement => document.getElementById('wdTag')!
const pop = (): HTMLElement => document.getElementById('wdPop')!
const prows = (): HTMLButtonElement[] => [...pop().querySelectorAll<HTMLButtonElement>('.prow')]
const byName = (text: string): HTMLButtonElement => prows().find((r) => r.querySelector('.nm')?.textContent === text)!
const settle = async (): Promise<void> => { await act(async () => { await Promise.resolve(); await Promise.resolve() }) }
const openFolders = (): void => {
  act(() => wd.draw())
  act(() => folderRow()!.click())
}

describe('the workspace a draft picks', () => {
  it('names the default, then the folder by its last segment once picked', () => {
    act(() => wd.draw())
    expect(name()).toBe('gui.wd.none')
    expect(wd.get().paint).toMatchObject({ label: 'gui.wd.none', title: 'gui.wd.none_h', set: false, locked: false })
    expect(wd.staged()).toBeNull()
    expect(tag().hidden).toBe(true)

    act(() => wd.pick('/Users/me/proj/'))
    expect(wd.staged()).toBe('/Users/me/proj/')
    expect(name()).toBe('proj')
    expect(wd.base('C:\\work\\thesis')).toBe('thesis')
    expect(wd.base('/')).toBe('/')
    /* Still a draft: the tag is a conversation's. */
    expect(tag().hidden).toBe(true)
  })

  it('goes in a conversation, and the tag beside the title names the folder or the default instead', () => {
    rail([row('s1', '/w/thesis'), row('s2', null)])
    setCurrent('s1')
    act(() => wd.draw())
    expect(wd.get().paint).toMatchObject({ label: 'thesis', title: '/w/thesis', set: true, locked: true })
    /* Not offered at all: a conversation cannot change its folder. */
    expect(folderRow()).toBeNull()
    expect(tag().hidden).toBe(false)
    expect(tag().textContent).toBe('thesis')
    expect(tag().dataset.tip).toBe('/w/thesis')
    expect(tag().getAttribute('aria-label')).toBe('gui.wd.title: thesis')
    expect(tag().className).toBe('chrome-wd-tag')
    /* A click that arrives anyway raises nothing. */
    act(() => wd.toggle())
    expect(wd.isOpen()).toBe(false)

    /* The default folder is said too, in the quieter face, so a reader is
       never left wondering whether no tag means the default or a miss. */
    setCurrent('s2')
    act(() => wd.draw())
    expect(wd.get().paint).toMatchObject({ label: 'gui.wd.none', title: 'gui.wd.none_h', set: false, locked: true })
    expect(folderRow()).toBeNull()
    expect(tag().hidden).toBe(false)
    expect(tag().textContent).toBe('gui.wd.none')
    expect(tag().className).toBe('chrome-wd-tag chrome-wd-default')
  })

  it('keeps the folder path or default sentence as the tag description', () => {
    act(() => wd.draw())
    expect(tag().hidden).toBe(true)
    expect(tag().hasAttribute('aria-description')).toBe(false)

    rail([row('s1', '/w/thesis'), row('s2', null)])
    setCurrent('s1')
    act(() => wd.draw())
    expect(tag().getAttribute('aria-description')).toBe('/w/thesis')

    setCurrent('s2')
    act(() => wd.draw())
    expect(tag().getAttribute('aria-description')).toBe('gui.wd.none_h')
  })

  it('opens off the at menu with the default ticked, a rule, the recent folders once each, and the browse row', () => {
    rail([row('a', '/w/alpha'), row('b', null), row('c', '/w/alpha'), row('d', '/w/beta')])
    openFolders()
    expect(pop().dataset.open).toBe('true')
    expect(pop().dataset.view).toBe('menu')
    /* In the anchor of the button the row was picked from, which is what the
       stylesheet hangs it off. */
    expect(pop().parentElement).toBe(atBtn().closest('.chrome-anch'))
    expect(prows().map((r) => r.querySelector('.nm')?.textContent)).toEqual(['gui.wd.none', 'alpha', 'beta', 'gui.wd.open_remote'])
    expect(byName('gui.wd.none').getAttribute('aria-checked')).toBe('true')
    /* Names only; the path is on the row's title, and the rule stands between
       the default and the folders. */
    expect(byName('alpha').dataset.tip).toBe('/w/alpha')
    expect(pop().querySelector('.sub, .hd')).toBeNull()
    expect(byName('gui.wd.none').nextElementSibling!.className).toBe('chrome-hr')

    act(() => byName('beta').click())
    expect(wd.staged()).toBe('/w/beta')
    expect(name()).toBe('beta')
    /* A pick takes the popover down, and the chip is what says what was picked. */
    expect(pop().dataset.open).toBe('false')

    /* Back to the default takes the staged pick off again. */
    openFolders()
    expect(byName('beta').getAttribute('aria-checked')).toBe('true')
    act(() => byName('gui.wd.none').click())
    expect(wd.staged()).toBeNull()
    expect(name()).toBe('gui.wd.none')
  })

  it('draws no rule when there is nothing under the default', () => {
    openFolders()
    expect(prows().map((r) => r.querySelector('.nm')?.textContent)).toEqual(['gui.wd.none', 'gui.wd.open_remote'])
    expect(pop().querySelector('.chrome-hr')).toBeNull()
  })

  it('drops the pick with the draft, and the popover with it', () => {
    act(() => wd.pick('/w/beta'))
    openFolders()
    expect(pop().dataset.open).toBe('true')
    act(() => wd.clearStaged())
    expect(wd.staged()).toBeNull()
    expect(name()).toBe('gui.wd.none')
    expect(pop().dataset.open).toBe('false')
  })

  it('closes when the reader leaves the draft for a conversation while it stands open', () => {
    /* The pick locks on the switch; a popover left standing over it would still
       take a click and stage a folder for some later draft. */
    rail([row('s1', '/w/thesis')])
    openFolders()
    expect(pop().dataset.open).toBe('true')
    setCurrent('s1')
    act(() => wd.draw())
    expect(wd.get().paint?.locked).toBe(true)
    expect(pop().dataset.open).toBe('false')
    /* The rows stay for the stylesheet's exit; inert takes them out of reach
       in the same commit, so nothing can stage a folder. */
    expect(prows().map((r) => r.querySelector('.nm')?.textContent)).toContain('gui.wd.none')
    expect(pop().hasAttribute('inert')).toBe(true)
  })

  it('closes on a pointer landing outside it, and stays for one inside', async () => {
    const { installGlobalListeners } = await import('./globalListeners')
    installGlobalListeners()
    openFolders()
    const down = (target: Element): void => {
      act(() => { target.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, composed: true })) })
    }
    down(byName('gui.wd.open_remote'))
    expect(pop().dataset.open).toBe('true')
    down(document.getElementById('ta')!)
    expect(pop().dataset.open).toBe('false')
    expect(wd.isOpen()).toBe(false)
  })

  it('opens the desktop\'s own folder dialog where the gateway is this desktop, and stages what it answers', async () => {
    let asked = 0
    desktop(async () => { asked += 1; return { path: '/w/chosen', ok: true } })
    openFolders()
    expect(prows().map((r) => r.querySelector('.nm')?.textContent)).toEqual(['gui.wd.none', 'gui.wd.open'])
    act(() => byName('gui.wd.open').click())
    /* The menu goes down with the click -- the dialog it opened is the
       reader's window now -- and takes no second press while that one is up. */
    expect(pop().dataset.open).toBe('false')
    expect(wd.isPicking()).toBe(true)
    await settle()
    expect(asked).toBe(1)
    expect(wd.staged()).toBe('/w/chosen')
    expect(name()).toBe('chosen')
    expect(pop().dataset.open).toBe('false')
    expect(wd.isPicking()).toBe(false)
  })

  it('walks the gateway\'s folders instead where the address is this desktop but the host has no dialog', async () => {
    /* A gateway in a container, or on a headless box reached through a
       forwarded port, is served at a loopback address all the same: only the
       handshake can say there is no dialog to open, and asking for one anyway
       is what used to put "no folder dialog" on the menu. */
    let asked = 0
    desktop(async () => { asked += 1; return { path: '/w/chosen', ok: true } })
    absorb(['jsonrpc-2.0', 'subscriptions', 'cli-dispatch'])
    openFolders()
    expect(prows().map((r) => r.querySelector('.nm')?.textContent)).toEqual(['gui.wd.none', 'gui.wd.open_remote'])
    act(() => byName('gui.wd.open_remote').click())
    await settle()
    expect(asked).toBe(0)
    expect(wd.isPicking()).toBe(false)
    expect(pop().dataset.open).toBe('true')
    expect(pop().dataset.view).toBe('browse')
    expect(pop().querySelector('.chrome-wd-p')?.getAttribute('data-tip')).toBe('/home/me')
    expect(pop().querySelector('.chrome-wd-err')).toBeNull()
  })

  it('leaves the folder alone when the dialog is dismissed, and says nothing', async () => {
    desktop(async () => ({ ok: false }))
    openFolders()
    act(() => byName('gui.wd.open').click())
    await settle()
    expect(wd.staged()).toBeNull()
    /* Nothing to report and nothing to go back to: a dismissal is an answer,
       so the menu that went down with the click stays down. */
    expect(pop().dataset.open).toBe('false')
    expect(wd.isPicking()).toBe(false)
    expect(pop().querySelector('.chrome-wd-err')).toBeNull()
  })

  it('declines a chosen folder the engine would refuse, and brings the menu back to say so', async () => {
    desktop(async () => ({ path: '/home/me/raven-home', ok: false }))
    openFolders()
    act(() => byName('gui.wd.open').click())
    expect(pop().dataset.open).toBe('false')
    await settle()
    expect(wd.staged()).toBeNull()
    expect(pop().dataset.open).toBe('true')
    expect(pop().querySelector('.chrome-wd-err')?.textContent).toBe('gui.wd.blocked')
  })

  it('drops a folder the dialog answers after the draft became a conversation', async () => {
    let release: (r: { path: string; ok: boolean }) => void = () => {}
    desktop(() => new Promise((resolve) => { release = resolve }))
    rail([row('s1', '/w/thesis')])
    openFolders()
    act(() => byName('gui.wd.open').click())
    setCurrent('s1')
    act(() => wd.draw())
    await act(async () => { release({ path: '/w/late', ok: true }); await Promise.resolve() })
    await settle()
    expect(wd.staged()).toBeNull()
  })

  it('reports a dialog that failed, on the menu', async () => {
    desktop(async () => { throw { data: { detail: 'no display' } } })
    openFolders()
    act(() => byName('gui.wd.open').click())
    await settle()
    expect(pop().querySelector('.chrome-wd-err')?.textContent).toBe('gui.wd.failed {"detail":"no display"}')
    expect(wd.isPicking()).toBe(false)
  })

  it('walks the listing and offers the folder only where the engine would take it', async () => {
    const asked: Array<string | undefined> = []
    /* Agent home is /srv/raven-home/workspace here, so /srv/raven-home is an
       ancestor: not a workspace itself, but its `projects` is a fine one. */
    const listings: Record<string, DirListing> = {
      '': { path: '/srv', parent: '/', home: '/home/me', ok: true,
        entries: [{ name: 'proj', path: '/srv/proj', ok: true }, { name: 'raven-home', path: '/srv/raven-home', ok: false }] },
      '/srv/raven-home': { path: '/srv/raven-home', parent: '/srv', home: '/home/me', ok: false,
        entries: [{ name: 'projects', path: '/srv/raven-home/projects', ok: true }, { name: 'workspace', path: '/srv/raven-home/workspace', ok: false }] },
      '/srv/raven-home/projects': { path: '/srv/raven-home/projects', parent: '/srv/raven-home', home: '/home/me', ok: true, entries: [] },
      '/home/me': { path: '/home/me', parent: '/home', home: '/home/me', ok: true, entries: [] },
    }
    workspace(async (p) => { asked.push(p); return listings[p || '']! })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()
    expect(asked).toEqual([undefined])
    expect(wd.get().view).toBe('browse')
    expect(pop().dataset.view).toBe('browse')
    expect(pop().querySelector('.chrome-wd-p')?.getAttribute('data-tip')).toBe('/srv')
    expect(prows().map((r) => r.querySelector('.nm')?.textContent)).toEqual(['proj', 'raven-home'])
    /* Marked and explained, but still a way in. */
    const anc = byName('raven-home')
    expect(anc.disabled).toBe(false)
    expect(anc.classList.contains('chrome-wd-off')).toBe(true)
    expect(anc.dataset.tip).toBe('gui.wd.blocked')
    expect(anc.getAttribute('aria-description')).toBe('gui.wd.blocked')
    expect(byName('proj').getAttribute('aria-description')).toBe('/srv/proj')
    act(() => anc.click())
    await settle()
    expect(asked.at(-1)).toBe('/srv/raven-home')
    const use = (): HTMLButtonElement => pop().querySelector<HTMLButtonElement>('.chrome-wd-use')!
    expect(use().disabled).toBe(true)
    expect(use().closest('[data-tip]')?.getAttribute('data-tip')).toBe('gui.wd.blocked')
    expect(use().hasAttribute('data-tip')).toBe(false)
    expect(use().getAttribute('aria-description')).toBe('gui.wd.blocked')
    expect(byName('projects').classList.contains('chrome-wd-off')).toBe(false)
    expect(byName('workspace').classList.contains('chrome-wd-off')).toBe(true)
    act(() => byName('projects').click())
    await settle()
    expect(pop().querySelector('.chrome-wd-list .note')?.textContent).toBe('gui.wd.empty')
    expect(use().disabled).toBe(false)
    /* Home and up. */
    const [home, up] = [...pop().querySelectorAll<HTMLButtonElement>('.chrome-wd-nav')]
    expect(up!.disabled).toBe(false)
    act(() => home!.click())
    await settle()
    expect(asked.at(-1)).toBe('/home/me')
    act(() => up!.click())
    await settle()
    expect(asked.at(-1)).toBe('/home')
  })

  it('stages the folder the browser stands in, and goes back to the menu', async () => {
    workspace(async () => ({ path: '/w/proj', parent: '/w', home: '/home/me', ok: true, entries: [] }))
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()
    act(() => pop().querySelector<HTMLButtonElement>('.chrome-wd-use')!.click())
    expect(wd.staged()).toBe('/w/proj')
    expect(name()).toBe('proj')
    expect(pop().dataset.open).toBe('false')

    openFolders()
    expect(byName('proj').getAttribute('aria-checked')).toBe('true')
    act(() => byName('gui.wd.open_remote').click())
    await settle()
    expect(wd.get().view).toBe('browse')
    act(() => pop().querySelectorAll<HTMLButtonElement>('.chrome-wd-btn')[0]!.click())
    expect(wd.get().view).toBe('menu')
    expect(byName('gui.wd.none')).toBeTruthy()
  })

  it('says so when there is nothing to browse, and reports a refused listing in place', async () => {
    workspace()
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()
    expect(wd.get().view).toBe('menu')
    expect(pop().querySelector('.chrome-wd-err')?.textContent).toBe('gui.wd.not_live')

    workspace(async () => { throw { data: { detail: 'not a directory' } } })
    act(() => byName('gui.wd.open_remote').click())
    await settle()
    expect(pop().querySelector('.chrome-wd-err')?.textContent).toBe('gui.wd.failed {"detail":"not a directory"}')
    /* Still on the menu: the refusal did not replace it. */
    expect(byName('gui.wd.none')).toBeTruthy()
  })

  it('offers the other drives where the walk reached a drive root, and enters the one chosen', async () => {
    /* A drive root has no parent, so a browser that started under C: can reach
       no other drive by walking. The listing names them; the browser shows
       them as a view of their own, and a click re-reads through `browse`. */
    const asked: Array<string | undefined> = []
    /* C: holds the agent's own data here, so its row is greyed and explained
       like any ancestor folder -- and still a way in. */
    const drives = [
      { name: 'C:\\', path: 'C:\\', ok: false },
      { name: 'D:\\', path: 'D:\\', ok: true },
    ]
    const listings: Record<string, DirListing> = {
      'C:\\': { path: 'C:\\', parent: null, home: 'C:\\Users\\me', ok: true, roots: drives, entries: [] },
      'D:\\': { path: 'D:\\', parent: null, home: 'C:\\Users\\me', ok: true, roots: drives, entries: [{ name: 'projects', path: 'D:\\projects', ok: true }] },
      'D:\\projects': { path: 'D:\\projects', parent: 'D:\\', home: 'C:\\Users\\me', ok: true, roots: [], entries: [] },
    }
    workspace(async (p) => { asked.push(p ?? 'C:\\'); return listings[p ?? 'C:\\']! })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()
    expect(pop().querySelector<HTMLButtonElement>('.chrome-wd-drives')).not.toBeNull()
    act(() => pop().querySelector<HTMLButtonElement>('.chrome-wd-drives')!.click())
    await settle()
    expect(wd.get().view).toBe('drives')
    expect(pop().dataset.view).toBe('drives')
    expect(prows().map((r) => r.querySelector('.nm')?.textContent)).toEqual(['C:\\', 'D:\\'])
    expect(byName('C:\\').classList.contains('chrome-wd-off')).toBe(true)
    expect(byName('C:\\').dataset.tip).toBe('gui.wd.blocked')
    expect(byName('C:\\').getAttribute('aria-description')).toBe('gui.wd.blocked')
    expect(byName('C:\\').disabled).toBe(false)
    expect(byName('D:\\').classList.contains('chrome-wd-off')).toBe(false)
    expect(byName('D:\\').dataset.tip).toBe('D:\\')
    expect(byName('D:\\').getAttribute('aria-description')).toBe('D:\\')
    act(() => byName('D:\\').click())
    await settle()
    expect(asked.at(-1)).toBe('D:\\')
    expect(wd.get().view).toBe('browse')
    expect(pop().querySelector('.chrome-wd-p')?.getAttribute('data-tip')).toBe('D:\\')
    expect(prows().map((r) => r.querySelector('.nm')?.textContent)).toEqual(['projects'])
  })

  it('offers no list of drives where there is one root', async () => {
    workspace(async () => ({ path: '/', parent: null, home: '/home/me', ok: true, roots: [], entries: [] }))
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()
    expect(pop().querySelector('.chrome-wd-drives')).toBeNull()
  })

  it('reads a folder path typed into the bar, and says so when it is refused', async () => {
    const asked: Array<string | undefined> = []
    workspace(async (p) => {
      asked.push(p)
      if (p === '/nope') throw { data: { detail: 'not a directory' } }
      return { path: p ?? '/home/me', parent: '/home', home: '/home/me', ok: true, entries: [] }
    })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()
    const field = (): HTMLInputElement => pop().querySelector<HTMLInputElement>('.chrome-wd-typed')!
    expect(field().value).toBe('/home/me')
    act(() => {
      field().value = '/home/me/undone'
      field().dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, isComposing: true }))
    })
    await settle()
    /* An IME's Enter commits its candidate. It must not read the half-composed
       path or remount the field out from under the composition. */
    expect(asked).toEqual([undefined])
    expect(field().value).toBe('/home/me/undone')
    act(() => {
      field().value = '/srv/elsewhere'
      field().dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => {
      field().dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
      await Promise.resolve()
    })
    await settle()
    expect(asked.at(-1)).toBe('/srv/elsewhere')
    expect(pop().querySelector('.chrome-wd-p')?.getAttribute('data-tip')).toBe('/srv/elsewhere')
    expect(field().value).toBe('/srv/elsewhere')

    act(() => {
      field().value = '/nope'
      field().dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => {
      field().dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
      await Promise.resolve()
    })
    await settle()
    expect(pop().querySelector('.chrome-wd-err')?.textContent).toBe('gui.wd.failed {"detail":"not a directory"}')
    expect(wd.get().view).toBe('browse')
    /* The refused path stays in the bar so it can be corrected, while the
       browser stays where it stood. */
    expect(pop().querySelector('.chrome-wd-p')?.getAttribute('data-tip')).toBe('/srv/elsewhere')
    expect(field().value).toBe('/srv/elsewhere')
  })

  it('uses the listed folder exactly, including a trailing space in its name', async () => {
    /* A Windows directory reached through the extended path prefix can end in
       a space, and the host lists it with that character. The browser's Use
       must ask for the listed folder itself, not a trimmed sibling. */
    const asked: Array<string | undefined> = []
    const listed = '\\\\?\\C:\\srv\\typed '
    workspace(async (p) => {
      asked.push(p)
      if (p === 'C:/srv') {
        return {
          path: 'C:/srv',
          parent: 'C:/',
          home: 'C:/Users/me',
          ok: true,
          entries: [{ name: 'typed ', path: listed, ok: true }],
        }
      }
      return { path: p ?? 'C:/srv', parent: 'C:/', home: 'C:/Users/me', ok: true, entries: [] }
    })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()

    await act(async () => {
      await wd.browse(listed)
    })
    await settle()
    expect(wd.get().listing?.path).toBe(listed)

    await act(async () => {
      await wd.useHere(listed)
    })
    await settle()
    expect(asked.at(-1)).toBe(listed)
    expect(wd.staged()).toBe(listed)
  })

  it('uses a path typed into the bar when Use this folder is pressed before Enter', async () => {
    const asked: Array<string | undefined> = []
    workspace(async (p) => {
      asked.push(p)
      return { path: p ?? '/home/me', parent: '/home', home: '/home/me', ok: true, entries: [] }
    })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()

    const field = pop().querySelector<HTMLInputElement>('.chrome-wd-typed')!
    act(() => {
      field.value = '/srv/typed'
      field.dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => {
      pop().querySelector<HTMLButtonElement>('.chrome-wd-use')!.click()
      await Promise.resolve()
    })
    await settle()

    expect(asked.at(-1)).toBe('/srv/typed')
    expect(wd.staged()).toBe('/srv/typed')
    expect(pop().dataset.open).toBe('false')
  })

  it('reads a listed name ending in a space exactly, when Enter reads the bar', async () => {
    /* The same name as the case above, entered rather than pressed: the bar's
       Enter reads the path too, and it must read the listed folder itself.
       Trimming it here would ask for a sibling the host never listed. */
    const asked: Array<string | undefined> = []
    const listed = '\\\\?\\C:\\srv\\typed '
    workspace(async (p) => {
      asked.push(p)
      if (p === 'C:/srv') {
        return {
          path: 'C:/srv',
          parent: 'C:/',
          home: 'C:/Users/me',
          ok: true,
          entries: [{ name: 'typed ', path: listed, ok: true }],
        }
      }
      return { path: p ?? 'C:/srv', parent: 'C:/', home: 'C:/Users/me', ok: true, entries: [] }
    })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()

    await act(async () => {
      await wd.go(listed)
    })
    await settle()
    expect(asked).toContain(listed)
    expect(wd.get().listing?.path).toBe(listed)
  })

  it('reads a pasted path without the whitespace around it', async () => {
    /* A paste carries the whitespace around it -- a newline off a terminal,
       a space off a clipboard -- and the folder it names does not. The host
       refuses the padded path outright, so the bar reads it again without
       the padding and stands where that read landed. */
    const asked: Array<string | undefined> = []
    workspace(async (p) => {
      asked.push(p)
      if (p !== undefined && p !== p.trim()) throw { data: { detail: 'not a directory' } }
      return { path: p ?? '/home/me', parent: '/home', home: '/home/me', ok: true, entries: [] }
    })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()

    await act(async () => {
      await wd.go(' /srv/elsewhere\n')
    })
    await settle()
    expect(asked).toEqual([undefined, ' /srv/elsewhere\n', '/srv/elsewhere'])
    expect(wd.get().listing?.path).toBe('/srv/elsewhere')
    expect(pop().querySelector('.chrome-wd-err')).toBeNull()
  })

  it('says the refusal of the path as typed when the unpadded one is refused too', async () => {
    /* Both reads refused: the reader is told about the path they typed, not
       about the one the bar tried second. */
    const asked: Array<string | undefined> = []
    workspace(async (p) => {
      asked.push(p)
      throw { data: { detail: `not a directory: ${p}` } }
    })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()

    await act(async () => {
      await wd.go(' /nope ')
    })
    await settle()
    expect(asked).toEqual([undefined, ' /nope ', '/nope'])
    expect(pop().querySelector('.chrome-wd-err')?.textContent).toBe('gui.wd.failed {"detail":"not a directory:  /nope "}')
  })

  it('uses a pasted path without the whitespace around it, when Use reads the bar', async () => {
    /* The same padding read through the other door: Use reads the bar before
       it picks, so the folder it stages is the one the read landed on. */
    const asked: Array<string | undefined> = []
    workspace(async (p) => {
      asked.push(p)
      if (p !== undefined && p !== p.trim()) throw { data: { detail: 'not a directory' } }
      return { path: p ?? '/home/me', parent: '/home', home: '/home/me', ok: true, entries: [] }
    })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()

    await act(async () => {
      await wd.useHere(' /srv/elsewhere\n')
    })
    await settle()
    expect(asked).toEqual([undefined, ' /srv/elsewhere\n', '/srv/elsewhere'])
    expect(wd.staged()).toBe('/srv/elsewhere')
  })

  it('holds the first Use while its typed read is in flight, so a double press cannot name the folder it left', async () => {
    /* The read sets loading and bumps asked, so the path bar comes back holding
       the folder the browser stands in while the typed path is on its way. A
       second press in that gap must not name that older folder and stage it. */
    const asked: Array<string | undefined> = []
    let release: (listing: DirListing) => void = () => {}
    workspace(async (p) => {
      asked.push(p)
      if (p === '/srv/typed') return new Promise<DirListing>((resolve) => { release = resolve })
      return { path: p ?? '/srv', parent: '/', home: '/home/me', ok: true, entries: [] }
    })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()

    const use = (): HTMLButtonElement => pop().querySelector<HTMLButtonElement>('.chrome-wd-use')!
    act(() => {
      const field = pop().querySelector<HTMLInputElement>('.chrome-wd-typed')!
      field.value = '/srv/typed'
      field.dispatchEvent(new Event('input', { bubbles: true }))
    })
    act(() => use().click())
    expect(use().disabled).toBe(true)
    expect(pop().querySelector<HTMLInputElement>('.chrome-wd-typed')!.value).toBe('/srv')
    act(() => use().click())
    /* The disabled press raises nothing; the guard covers a press that still
       arrives before the remount paints. */
    await act(async () => { await wd.useHere('/srv') })
    expect(wd.staged()).toBeNull()

    await act(async () => {
      release({ path: '/srv/typed', parent: '/srv', home: '/home/me', ok: true, entries: [] })
      await Promise.resolve()
    })
    await settle()

    expect(asked).toEqual([undefined, '/srv/typed'])
    expect(wd.staged()).toBe('/srv/typed')
    expect(pop().dataset.open).toBe('false')
  })

  it('keeps a press guarded after an earlier press that lost the browser answers late', async () => {
    /* A press whose read is still out when the reader goes back and walks in
       again has lost the browser: its answer is dropped. It must not release
       the guard the press now holding the browser owns. */
    const pending: Array<(listing: DirListing) => void> = []
    workspace((p) => {
      if (p === '/srv/first' || p === '/srv/second') {
        return new Promise<DirListing>((resolve) => { pending.push(resolve) })
      }
      return Promise.resolve({ path: p ?? '/srv', parent: '/', home: '/home/me', ok: true, entries: [] })
    })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()

    const use = (): HTMLButtonElement => pop().querySelector<HTMLButtonElement>('.chrome-wd-use')!
    const type = (value: string): void => {
      const field = pop().querySelector<HTMLInputElement>('.chrome-wd-typed')!
      field.value = value
      field.dispatchEvent(new Event('input', { bubbles: true }))
    }
    act(() => type('/srv/first'))
    act(() => use().click())
    expect(use().disabled).toBe(true)

    act(() => wd.close())
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()
    act(() => type('/srv/second'))
    act(() => use().click())
    expect(use().disabled).toBe(true)

    await act(async () => {
      pending[0]!({ path: '/srv/first', parent: '/srv', home: '/home/me', ok: true, entries: [] })
      await Promise.resolve()
    })
    await settle()
    expect(wd.staged()).toBeNull()

    /* The press still standing: a third press while its read is out is held.
       Named through the store because the button is disabled while loading. */
    await act(async () => { await wd.useHere('/srv') })
    expect(wd.staged()).toBeNull()

    await act(async () => {
      pending[1]!({ path: '/srv/second', parent: '/srv', home: '/home/me', ok: true, entries: [] })
      await Promise.resolve()
    })
    await settle()
    expect(wd.staged()).toBe('/srv/second')
  })

  it('takes a real double click as one press of Use', async () => {
    /* The browser delivers two clicks for a double click; the second lands while
       the first read is out. A conversation cannot change its folder later, so
       the folder staged has to be the typed one. */
    const asked: Array<string | undefined> = []
    let release: (listing: DirListing) => void = () => {}
    workspace(async (p) => {
      asked.push(p)
      if (p === '/srv/typed') return new Promise<DirListing>((resolve) => { release = resolve })
      return { path: p ?? '/srv', parent: '/', home: '/home/me', ok: true, entries: [] }
    })
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()

    const field = pop().querySelector<HTMLInputElement>('.chrome-wd-typed')!
    act(() => {
      field.value = '/srv/typed'
      field.dispatchEvent(new Event('input', { bubbles: true }))
    })
    const use = (): HTMLButtonElement => pop().querySelector<HTMLButtonElement>('.chrome-wd-use')!
    act(() => use().click())
    /* The second click of a double click lands on the button the remount put
       back, whose handler reads the folder now in the bar. */
    act(() => use().click())
    expect(wd.staged()).toBeNull()

    await act(async () => {
      release({ path: '/srv/typed', parent: '/srv', home: '/home/me', ok: true, entries: [] })
      await Promise.resolve()
    })
    await settle()
    expect(asked).toEqual([undefined, '/srv/typed'])
    expect(wd.staged()).toBe('/srv/typed')
  })

  it('withholds the pick when the typed path is a folder the engine would refuse', async () => {
    /* Standing in a folder the engine takes, a drive root it would refuse is
       named in the bar and Use is pressed: the drive is walked into and the
       pick is withheld, as a refused row's is. */
    const listings: Record<string, DirListing> = {
      'D:\\projects': { path: 'D:\\projects', parent: 'D:\\', home: 'C:\\Users\\me', ok: true, roots: [], entries: [] },
      'C:\\': { path: 'C:\\', parent: null, home: 'C:\\Users\\me', ok: false, roots: [], entries: [] },
    }
    workspace(async (p) => listings[p ?? 'D:\\projects']!)
    openFolders()
    act(() => byName('gui.wd.open_remote').click())
    await settle()

    const field = (): HTMLInputElement => pop().querySelector<HTMLInputElement>('.chrome-wd-typed')!
    expect(field().value).toBe('D:\\projects')
    expect(pop().querySelector<HTMLButtonElement>('.chrome-wd-use')!.disabled).toBe(false)
    act(() => {
      field().value = 'C:\\'
      field().dispatchEvent(new Event('input', { bubbles: true }))
    })
    await act(async () => {
      pop().querySelector<HTMLButtonElement>('.chrome-wd-use')!.click()
      await Promise.resolve()
    })
    await settle()

    expect(wd.staged()).toBeNull()
    expect(pop().dataset.open).toBe('true')
    expect(pop().querySelector('.chrome-wd-err')?.textContent).toBe('gui.wd.blocked')
    expect(pop().querySelector<HTMLButtonElement>('.chrome-wd-use')!.disabled).toBe(true)
  })
})
