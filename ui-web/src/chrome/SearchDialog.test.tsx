// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as turn from '../features/composer/turn'
import * as store from '../features/rail/store'
import * as source from '../features/transcript/source'
import { setTranslator } from '../i18n/t'
import { setCurrent } from '../lib/session'
import { resetCapabilities } from '../rpc/capabilities'
import { setGateway } from '../rpc/gateway'
import * as find from '../state/find'
import * as pageStore from '../state/page'
import * as jump from '../state/session/jump'
import * as registry from '../state/session/registry'
import { resetSources, setSources } from '../state/sources'
import { SearchDialog } from './SearchDialog'

import type { RailSource, SessRow } from '../features/rail/types'
import type { ResultOf } from '../rpc/generated'
import type { RpcTransport } from '../rpc/transport'

type Hit = ResultOf<'session.search'>['hits'][number]

interface MountOptions {
  hits?: Hit[]
  reply?: (method: string, params: unknown) => Promise<unknown>
}

/* The rail island's row list is a snapshot the dialog reads, opening a
   conversation goes through the source, and the message half goes through the
   gateway: the three seams production wires. */
function mount(rows: SessRow[], term = '', opts: MountOptions = {}): { calls: string[] } {
  const calls: string[] = []
  setSources({
    rail: {
      snapshot: () => ({ rows, cur: null, busy: false }),
      replace: () => {},
      open: (s: SessRow) => calls.push(s.id),
    } as unknown as RailSource,
  })
  store.set({ snap: { rows, cur: null, busy: false }, skel: false })
  const reply = opts.reply
  setGateway({
    call: (method: string, params: unknown) => {
      if (reply) return reply(method, params)
      if (method === 'session.search') {
        return Promise.resolve({ hits: opts.hits ?? [], scanned: 1, truncated: false })
      }
      return Promise.reject({ code: -32601 })
    },
  } as unknown as RpcTransport)
  find.set({ open: true, query: term })
  render(<SearchDialog />)
  return { calls }
}

const field = (): HTMLInputElement => document.getElementById('sfind') as HTMLInputElement
const veil = (): HTMLElement => document.getElementById('findVeil')!
const hits = (): HTMLElement[] => [...document.querySelectorAll<HTMLElement>('.chrome-find-hit')]
const messages = (): HTMLElement[] => [...document.querySelectorAll<HTMLElement>('.chrome-find-msg')]
const marked = (): Array<string | null> => [...document.querySelectorAll('.chrome-find-hit mark')].map((m) => m.textContent)

beforeEach(() => {
  setCurrent(null)
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  vi.spyOn(pageStore, 'show').mockImplementation(() => {})
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  find._resetForTests()
  resetSources()
  setGateway(null)
  resetCapabilities()
  jump._resetForTests()
  turn._resetForTests()
  document.body.innerHTML = ''
})

describe('the search dialog', () => {
  it('counts the matching conversations', () => {
    mount([{ id: 'a', title: 'GTM research', last: 'made a table' }, { id: 'b', title: 'second task' }], 'gtm')
    expect(screen.getByText('gui.find.count_hits {"sessions":1,"hits":0}')).toBeTruthy()
    expect(hits().length).toBe(1)
  })

  it('marks the matched run in the title and the excerpt', () => {
    mount([{ id: 'a', title: 'GTM research', last: 'made a table' }], 'gtm')
    expect(marked()).toEqual(['GTM'])
  })

  it('leaves a row with no last line to its title', () => {
    mount([{ id: 'a', title: 'a lone note' }], 'lone')
    expect(hits()[0]!.querySelector('.chrome-find-title')!.textContent).toBe('a lone note')
    expect(hits()[0]!.querySelector('.chrome-find-excerpt')).toBeNull()
  })

  it('says so when nothing matches', async () => {
    mount([{ id: 'a', title: 'GTM research' }], 'zzz')
    await waitFor(() => expect(screen.getByText('gui.find.empty')).toBeTruthy())
    expect(hits()).toHaveLength(0)
  })

  it('treats a term of regex characters as text', () => {
    mount([{ id: 'a', title: '(a) notes' }], '(a')
    expect(document.querySelector('.chrome-find-title')!.textContent).toBe('(a) notes')
    expect(marked()).toEqual(['(a'])
  })

  it('moves the active row with the arrow keys and wraps', () => {
    mount([{ id: 'a', title: 'alpha' }, { id: 'b', title: 'beta' }], 'a')
    expect(document.getElementById('findhit-0')!.getAttribute('aria-selected')).toBe('true')
    fireEvent.keyDown(field(), { key: 'ArrowDown' })
    expect(document.getElementById('findhit-1')!.getAttribute('aria-selected')).toBe('true')
    fireEvent.keyDown(field(), { key: 'ArrowDown' })
    expect(document.getElementById('findhit-0')!.getAttribute('aria-selected')).toBe('true')
    fireEvent.keyDown(field(), { key: 'ArrowUp' })
    expect(document.getElementById('findhit-1')!.getAttribute('aria-selected')).toBe('true')
  })

  it('opens the active row on Enter and closes the dialog', () => {
    const h = mount([{ id: 'a', title: 'alpha' }, { id: 'b', title: 'beta' }], 'a')
    fireEvent.keyDown(field(), { key: 'ArrowDown' })
    fireEvent.keyDown(field(), { key: 'Enter' })
    expect(h.calls).toEqual(['b'])
    expect(find.get().open).toBe(false)
  })

  it('opens the clicked row', () => {
    const h = mount([{ id: 'a', title: 'alpha' }, { id: 'b', title: 'beta' }], 'a')
    fireEvent.click(hits()[0]!)
    expect(h.calls).toEqual(['a'])
    expect(find.get().open).toBe(false)
  })

  it('does nothing on Enter or the arrows until a term is typed', () => {
    const h = mount([{ id: 'a', title: 'alpha' }, { id: 'b', title: 'beta' }])
    fireEvent.keyDown(field(), { key: 'Enter' })
    fireEvent.keyDown(field(), { key: 'ArrowDown' })
    fireEvent.keyDown(field(), { key: 'ArrowDown' })
    fireEvent.keyDown(field(), { key: 'Enter' })
    expect(h.calls).toEqual([])
    expect(find.get().open).toBe(true)
  })

  it('keeps the active row scrolled into view', () => {
    const rows = Array.from({ length: 12 }, (_, i) => ({ id: `s${i}`, title: `session ${i}` }))
    mount(rows, 'session')
    const spy = vi.fn()
    HTMLElement.prototype.scrollIntoView = spy
    fireEvent.keyDown(field(), { key: 'ArrowDown' })
    fireEvent.keyDown(field(), { key: 'ArrowDown' })
    expect(spy).toHaveBeenLastCalledWith({ block: 'nearest' })
    expect(spy.mock.instances.at(-1)).toBe(document.getElementById('findhit-2'))
  })

  it('keeps Tab inside the card', () => {
    mount([{ id: 'a', title: 'alpha' }, { id: 'b', title: 'beta' }], 'a')
    const last = document.getElementById('findhit-1')!
    last.focus()
    fireEvent.keyDown(last, { key: 'Tab' })
    expect(document.activeElement).toBe(field())
  })

  it('keeps Shift+Tab inside the card', () => {
    mount([{ id: 'a', title: 'alpha' }, { id: 'b', title: 'beta' }], 'a')
    field().focus()
    fireEvent.keyDown(field(), { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(document.getElementById('findhit-1'))
  })

  it('closes on Escape without letting the page see it', () => {
    mount([{ id: 'a', title: 'alpha' }], 'a')
    let seen = 0
    const listener = (): void => {
      seen += 1
    }
    document.addEventListener('keydown', listener)
    fireEvent.keyDown(field(), { key: 'Escape' })
    document.removeEventListener('keydown', listener)
    expect(find.get().open).toBe(false)
    expect(seen).toBe(0)
  })

  it('closes on a click beside the card', () => {
    mount([{ id: 'a', title: 'alpha' }], 'a')
    fireEvent.click(veil())
    expect(find.get().open).toBe(false)
  })

  it('ignores Enter while an input method is composing', () => {
    const h = mount([{ id: 'a', title: 'alpha' }], 'a')
    fireEvent.keyDown(field(), { key: 'Enter', isComposing: true })
    expect(h.calls).toEqual([])
    expect(find.get().open).toBe(true)
  })

  it('empties the field when it closes and focuses it when it opens', () => {
    mount([{ id: 'a', title: 'alpha' }])
    expect(veil().hasAttribute('inert')).toBe(false)
    fireEvent.input(field(), { target: { value: 'gtm' } })
    expect(field().value).toBe('gtm')
    fireEvent.click(veil())
    expect(field().value).toBe('')
    expect(find.get().query).toBe('')
    expect(veil().hasAttribute('inert')).toBe(true)
    act(() => {
      find.toggle(true)
    })
    expect(document.activeElement).toBe(field())
    expect(veil().hasAttribute('inert')).toBe(false)
  })
})

describe('the message hits', () => {
  const hit = (over: Partial<Hit> = {}): Hit => ({
    session_id: 'a',
    message_index: 2,
    role: 'assistant',
    text: 'the beta answer',
    ...over,
  })

  it('draws a hit under the conversation it belongs to, with the query marked', async () => {
    mount([{ id: 'a', title: 'Alpha' }], 'beta', { hits: [hit()] })
    await waitFor(() => expect(messages()).toHaveLength(1))
    expect(document.querySelectorAll('.chrome-find-group')).toHaveLength(1)
    expect(messages()[0]!.textContent).toContain('the beta answer')
    expect(messages()[0]!.querySelector('mark')!.textContent).toBe('beta')
    expect(screen.getByText('gui.find.count_hits {"sessions":1,"hits":1}')).toBeTruthy()
  })

  it('keeps one header for a conversation that matches by name and by message', async () => {
    mount([{ id: 'a', title: 'Alpha', last: 'about alpha' }], 'alpha', { hits: [hit({ text: 'alpha noted' })] })
    await waitFor(() => expect(messages()).toHaveLength(1))
    expect(document.querySelectorAll('.chrome-find-group')).toHaveLength(1)
    expect(screen.getByText('gui.find.hits {"n":1}')).toBeTruthy()
  })

  it('opens the conversation at the hit on a click', async () => {
    const want = vi.spyOn(jump, 'want')
    const h = mount([{ id: 'a', title: 'Alpha' }], 'beta', { hits: [hit()] })
    await waitFor(() => expect(messages()).toHaveLength(1))
    fireEvent.click(messages()[0]!)
    expect(want).toHaveBeenCalledWith({ sessionId: 'a', index: 2, role: 'assistant' })
    expect(h.calls).toEqual(['a'])
    expect(find.get().open).toBe(false)
  })

  it('opens the conversation at the hit on Enter', async () => {
    const want = vi.spyOn(jump, 'want')
    mount([{ id: 'a', title: 'Alpha' }], 'beta', { hits: [hit()] })
    await waitFor(() => expect(messages()).toHaveLength(1))
    fireEvent.keyDown(field(), { key: 'ArrowDown' })
    fireEvent.keyDown(field(), { key: 'Enter' })
    expect(want).toHaveBeenCalledWith({ sessionId: 'a', index: 2, role: 'assistant' })
  })

  it('reveals a hit in the conversation already on screen', async () => {
    const reveal = vi.spyOn(source, 'revealHistoryMessage').mockReturnValue(true)
    const want = vi.spyOn(jump, 'want')
    mount([{ id: 'a', title: 'Alpha' }], 'beta', { hits: [hit()] })
    await waitFor(() => expect(messages()).toHaveLength(1))
    setCurrent('a')
    fireEvent.click(messages()[0]!)
    expect(reveal).toHaveBeenCalledWith(2, undefined, 'assistant')
    expect(want).not.toHaveBeenCalled()
    expect(find.get().open).toBe(false)
  })

  it('falls back to the local matches when the gateway has no search', async () => {
    mount([{ id: 'a', title: 'alpha' }], 'alpha', { reply: () => Promise.reject({ code: -32601 }) })
    await waitFor(() => expect(document.querySelector('.chrome-find-group')).toBeTruthy())
    expect(messages()).toHaveLength(0)
    expect(hits()).toHaveLength(1)
  })

  it('leaves out a hit whose conversation is no longer listed', async () => {
    mount([{ id: 'a', title: 'Alpha' }], 'beta', { hits: [hit({ session_id: 'gone' })] })
    await waitFor(() => expect(screen.getByText('gui.find.empty')).toBeTruthy())
    expect(messages()).toHaveLength(0)
  })

  it('does not ask the server while an input method is composing', async () => {
    const asked: string[] = []
    mount([{ id: 'a', title: 'alpha' }], '', {
      reply: (method) => {
        asked.push(method)
        return Promise.resolve({ hits: [], scanned: 1, truncated: false })
      },
    })
    fireEvent.compositionStart(field())
    fireEvent.input(field(), { target: { value: 'alp' } })
    await new Promise((resolve) => setTimeout(resolve, 350))
    expect(asked).toEqual([])
    fireEvent.compositionEnd(field())
    await waitFor(() => expect(asked).toEqual(['session.search']))
  })

  it('replays the open conversation when a live hit has no recorded row', async () => {
    /* The current lane's history read predates the live turn. Replaying the
       conversation gives the hit a fresh wire-index map; tail fallback would
       only take the reader to the wrong turn if the live turn has more than
       one message. */
    vi.spyOn(source, 'revealHistoryMessage').mockReturnValue(false)
    const want = vi.spyOn(jump, 'want')
    const replay = vi.spyOn(registry, 'replay').mockResolvedValue(undefined)
    mount([{ id: 'a', title: 'Alpha' }], 'beta', { hits: [hit()] })
    await waitFor(() => expect(messages()).toHaveLength(1))
    setCurrent('a')
    fireEvent.click(messages()[0]!)
    expect(want).toHaveBeenCalledWith({ sessionId: 'a', index: 2, role: 'assistant' })
    expect(replay).toHaveBeenCalledWith(expect.objectContaining({ id: 'a' }))
  })

  it('replays a live hit when the running turn settles', async () => {
    vi.spyOn(source, 'revealHistoryMessage').mockReturnValue(false)
    const toTail = vi.spyOn(source, 'revealTail').mockImplementation(() => {})
    const want = vi.spyOn(jump, 'want')
    const replay = vi.spyOn(registry, 'replay').mockResolvedValue(undefined)
    turn.dispatch({ type: 'stream', cancellable: true })
    mount([{ id: 'a', title: 'Alpha' }], 'beta', { hits: [hit()] })
    await waitFor(() => expect(messages()).toHaveLength(1))
    setCurrent('a')

    fireEvent.click(messages()[0]!)

    expect(toTail).toHaveBeenCalledTimes(1)
    expect(replay).not.toHaveBeenCalled()
    act(() => turn.dispatch({ type: 'idle' }))
    await waitFor(() => expect(want).toHaveBeenCalledWith({ sessionId: 'a', index: 2, role: 'assistant' }))
    expect(replay).toHaveBeenCalledWith(expect.objectContaining({ id: 'a' }))
  })

  it('does not draw a previous term hit while the replacement is pending', async () => {
    mount([{ id: 'a', title: 'Alpha' }], 'beta', {
      reply: (_method, params) => {
        if ((params as { query?: string }).query === 'beta') {
          return Promise.resolve({ hits: [hit()], scanned: 1, truncated: false })
        }
        return new Promise(() => {})
      },
    })
    await waitFor(() => expect(messages()).toHaveLength(1))

    fireEvent.input(field(), { target: { value: 'gamma' } })

    expect(messages()).toHaveLength(0)
  })
})
