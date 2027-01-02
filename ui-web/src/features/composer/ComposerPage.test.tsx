// @vitest-environment happy-dom
import { act, cleanup, fireEvent, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import verbSpec from '../../../../ui-shared/verbs.json'
import { Lightbox } from '../../chrome/Lightbox'
import { setTranslator } from '../../i18n/t'
import * as attachmentCache from '../../lib/attachmentCache'
import { IMG_EXT } from '../../lib/pictureExt'
import * as confirmStore from '../../state/confirm'
import { close as closeLightbox } from '../../state/lightbox'
import * as pageStore from '../../state/page'
import { resetSources, setSources } from '../../state/sources'
import { domSnapshot } from '../../test/domSnapshot'
import * as tail from '../transcript/tail'
import { fileKind } from '../workspace/store'
import { AttTray, QueueList, SlashList, TurnLive } from './ComposerPage'
import * as store from './store'
import * as turn from './turn';

import type { TaskRow } from '../tasks/types'
import type { ComposerSource, SlashCmd } from './types'

/* React refuses act() outside a test runner it recognizes unless told. */
;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const directNotes = vi.hoisted((): Array<[string, string]> => [])
const toastWriter = vi.hoisted(() => ({ items: [] as string[] }))
/* Partial, not wholesale: the page calls this module by name for verbs this
   case is not about. */
vi.mock('../transcript/mount', async (original) => ({
  ...(await original<Record<string, unknown>>()),
  note: (label: string, detail: string) => { directNotes.push([label, detail]) },
}))
vi.mock('../../state/toast', () => ({
  show: (text: string) => { toastWriter.items.push(text) },
}))

interface Calls {
  sent: string[]
  halted: number
  notes: Array<[string, string]>
  toasts: string[]
}

let lang = 'zh'

const WORDS: Record<string, Record<string, string>> = {
  zh: {
    'gui.send': '发送', 'gui.stop': '停止', 'gui.q.edit': '编辑', 'gui.q.remove': '删掉',
    'gui.att.uploading': '上传中', 'gui.att.remove': '移除 {name}', 'gui.att.fail': '{name} 上传失败',
    'gui.live.busy': '进行中 {t}', 'gui.pill.bottom': '回到底部', 'gui.pill.prev': '上一条用户消息',
    'gui.att.note': '[附件，已存放在工作目录下]', 'gui.att.pending': '还有文件在上传',
    'gui.att.pending_body': '{n} 个文件还没传完，传完再发。',
    'gui.tasks.board.answer_head': '关于「{title}」：',
    'gui.live.waiting_subagents': '等待中',
  },
  en: {
    'gui.send': 'Send', 'gui.stop': 'Stop', 'gui.q.edit': 'Edit', 'gui.q.remove': 'Remove',
    'gui.att.uploading': 'uploading', 'gui.att.remove': 'remove {name}', 'gui.att.fail': '{name} failed',
    'gui.live.busy': 'running {t}', 'gui.pill.bottom': 'back to the bottom',
    'gui.pill.prev': 'previous user message',
    'gui.att.note': '[attachments, saved in the workspace]', 'gui.att.pending': 'a file is still uploading',
    'gui.att.pending_body': '{n} still going; send once they land.',
    'gui.tasks.board.answer_head': 'On "{title}":',
    'gui.live.waiting_subagents': 'Waiting',
  },
}

const word = (key: string): string => (WORDS[lang] as Record<string, string>)[key] as string

/* The dock's markup, as page.html carries it. The island writes into these
   containers, so the test gives it the real ones rather than a stand-in. */
const DOCK = `
  <div class="chat">
    <div class="scroll" id="scroll"><div class="col" id="stage"></div></div>
    <button class="backpill chrome-toppill" id="toppill" hidden></button>
    <button class="backpill" id="backpill" hidden></button>
    <div class="dock">
      <div class="sheets" id="sheetRack"></div>
      <div class="dock-in">
        <div class="queued" id="queued"></div>
        <div class="field"><textarea id="ta" rows="1"></textarea></div>
        <div class="under">
          <button class="tool-btn" id="attBtn"></button>
          <span class="meter" id="meter"></span>
          <button class="go" id="go" disabled></button>
        </div>
        <div class="pop slash" id="slashPop" data-open="false" role="listbox">
          <div id="slashList"></div>
        </div>
      </div>
    </div>
  </div>`

function wire(over: Partial<ComposerSource> = {}): { source: ComposerSource; calls: Calls } {
  directNotes.length = 0
  const calls: Calls = {
    sent: [], halted: 0, notes: directNotes, toasts: [],
  }
  toastWriter.items = calls.toasts
  setTranslator((key, vars) => {
  const raw = (WORDS[lang] as Record<string, string>)[key] ?? key
  return vars ? raw.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m)) : raw
  })
  vi.spyOn(pageStore, 'show').mockImplementation(() => {})
  vi.spyOn(confirmStore, 'ask').mockImplementation((_t, _b, _l, fn) => fn())
  const source: ComposerSource = {
    meter: () => '',
    slash: [],
    slashName: (id) => id.replace(/^gui\./, ''),
    slashHelp: (id) => `help for ${id}`,
    /* The two actions live on the source now, not the shell. Spread last so a
       test can still override either one. */
    send: (text) => { calls.sent.push(text) },
    stop: () => { calls.halted += 1 },
    ...over,
  }
  setSources({ composer: source })
  document.body.innerHTML = DOCK
  return { source, calls }
}

/* FileReader lands on a macrotask, not a microtask: staging a file is two
   real turns of the loop before the chip carries its answer. */
const flush = async (): Promise<void> => {
  for (let i = 0; i < 4; i += 1) await new Promise((r) => setTimeout(r, 0))
}

const ta = (): HTMLTextAreaElement => document.getElementById('ta') as HTMLTextAreaElement
const go = (): HTMLButtonElement => document.getElementById('go') as HTMLButtonElement

/* Every root is mounted the way the page mounts it: over the container that is
   already in the markup. */
function mountQueue(): void {
  render(<QueueList />, { container: document.getElementById('queued')! })
}

function mountTray(): HTMLElement {
  const box = document.createElement('div')
  box.className = 'atts'
  box.id = 'atts'
  box.hidden = true
  document.querySelector('.dock-in')!.insertBefore(box, document.querySelector('.field'))
  render(<AttTray />, { container: box })
  return box
}

function mountSlash(): void {
  render(<SlashList />, { container: document.getElementById('slashList')! })
}

function mountLive(afterPaint?: () => void): void {
  const host = document.createElement('div')
  host.dataset.cvl = '1'
  host.style.display = 'contents'
  const dock = document.querySelector('.dock')!
  dock.insertBefore(host, dock.querySelector(':scope > .dock-in'))
  render(<TurnLive afterPaint={afterPaint} />, { container: host })
}

afterEach(() => {
  cleanup()
  store._resetForTests()
  attachmentCache._resetForTests()
  tail._resetForTests()
  localStorage.clear()
  turn._resetForTests()
  lang = 'zh'
  vi.useRealTimers()
  vi.restoreAllMocks()
  resetSources()
})

describe('quoting an answer', () => {
  async function chat() {
    const transcript = await import('../transcript/store')
    const mount = await import('../transcript/mount')
    const { calls } = wire()
    const box = mountTray()
    const lane = transcript.newLane('main', true)
    vi.spyOn(mount, 'shownLane').mockReturnValue(lane)
    const first = transcript.answer(lane, 'First answer')
    const second = transcript.answer(lane, 'Next <img>')
    const pick = (answer = first, selection?: string) => act(() => store.quoteAnswer(lane, answer, selection))
    return { box, calls, lane, pick, second, transcript }
  }

  it('stages only the highlighted rendered words and sends them separately from the draft', async () => {
    const { SelectionQuote } = await import('../transcript/SelectionQuote')
    const { box, calls, lane, transcript } = await chat()
    const source = transcript.answer(lane, 'Before **selected** words after.\n\nAnother paragraph.')
    setSources({ transcript: { clean: String, okOf: () => true, quote: store.quoteAnswer } })
    const stage = document.getElementById('stage')!
    stage.innerHTML = `<div class="answer" data-answer="${source.id}"><div class="prose"><p>Before <strong>selected</strong> words after.</p><p>Another paragraph.</p></div></div>`
      + '<div class="answer" data-answer="2"><div class="prose">Other answer</div></div>'
    vi.spyOn(document.getElementById('scroll')!, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 500, 500))
    vi.spyOn(document.querySelector('.dock')!, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 450, 500, 50))
    vi.spyOn(Range.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(20, 90, 120, 20))
    render(<SelectionQuote />)
    const select = (across = false) => {
      const range = document.createRange()
      const bold = stage.querySelector('strong')!
      range.setStart(bold.firstChild!, 0)
      range.setEnd(across ? stage.querySelectorAll('.prose')[1]!.firstChild! : bold.nextSibling!, 6)
      const selection = document.getSelection()!
      act(() => {
        selection.removeAllRanges()
        selection.addRange(range)
        document.dispatchEvent(new Event('selectionchange'))
      })
    }
    const action = () => document.querySelector<HTMLButtonElement>('.transcript-selection-quote')
    ta().value = 'Can you clarify?'
    select()
    expect(action()?.style.top).toBe('52px')
    select(true)
    expect(action()).toBeNull()
    select()
    fireEvent.keyDown(action()!, { key: 'Escape' })
    expect(action()).toBeNull()
    select()
    fireEvent.click(action()!)
    expect(action()).toBeNull()
    expect(document.activeElement).toBe(ta())
    expect(box.querySelector('strong')?.textContent).toBe('gui.composer.one_quote')
    expect(box.querySelector('[role=tooltip]')?.textContent).toBe('selected words')
    expect(ta().value).toBe('Can you clarify?')
    expect(calls.sent).toEqual([])
    act(() => store.fireSend())
    expect(calls.sent).toHaveLength(1)
    const sent = calls.sent[0]!
    expect(sent.split('\n\n')[0]).toBe('Can you clarify?')
    expect(sent).not.toMatch(/Before|after|Another paragraph|Other answer|\*\*/)
    expect(JSON.parse(sent.slice(sent.indexOf('{')))).toEqual({ answer: 3, text: 'selected words', selected: true })
    expect(transcript.askText(lane, sent)).toMatchObject({ body: 'Can you clarify?', quote: { text: 'selected words', selected: true } })
    expect(box.hidden).toBe(true)
  })

  it('shows a disabled selection button when the selection exceeds the limit', async () => {
    const { SelectionQuote } = await import('../transcript/SelectionQuote')
    const { box, lane, transcript } = await chat()
    const long = 'x'.repeat(4001)
    const source = transcript.answer(lane, long)
    setSources({ transcript: { clean: String, okOf: () => true, quote: store.quoteAnswer } })
    const stage = document.getElementById('stage')!
    stage.innerHTML = `<div class="answer" data-answer="${source.id}"><div class="prose">${long}</div></div>`
    vi.spyOn(document.getElementById('scroll')!, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 500, 500))
    vi.spyOn(document.querySelector('.dock')!, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 450, 500, 50))
    vi.spyOn(Range.prototype, 'getBoundingClientRect').mockReturnValue(new DOMRect(20, 90, 120, 20))
    render(<SelectionQuote />)
    const range = document.createRange()
    range.selectNodeContents(stage.querySelector('.prose')!)
    const selection = document.getSelection()!
    act(() => {
      selection.removeAllRanges()
      selection.addRange(range)
      document.dispatchEvent(new Event('selectionchange'))
    })
    const action = document.querySelector<HTMLButtonElement>('.transcript-selection-quote')
    expect(action).not.toBeNull()
    expect(action!.disabled).toBe(true)
    expect(action!.textContent).toBe('gui.answer.quote_too_long')
    expect(action!.title).toBe('gui.answer.quote_too_long')
    fireEvent.click(action!)
    expect(store.get().quote).toBeNull()
    expect(box.hidden).toBe(true)
  })

  it('replaces the preview, keeps the draft, and renders the sent quote as data', async () => {
    const { box, calls, lane, pick, second, transcript } = await chat()
    ta().value = 'follow up'
    pick()
    expect(document.activeElement).toBe(ta())
    expect(box.hidden).toBe(false)
    expect(box.textContent).toContain('First answer')
    pick(second)
    expect(box.textContent).toContain('Next <img>')
    expect(box.querySelector('img')).toBeNull()
    expect(ta().value).toBe('follow up')
    act(() => store.fireSend())
    expect(box.hidden).toBe(true)
    expect(calls.sent).toHaveLength(1)
    expect(transcript.askText(lane, calls.sent[0]!)).toMatchObject({
      body: 'follow up', quote: { answer: 2, text: 'Next <img>' },
    })
    act(() => { store.queuePush(calls.sent[0]!); store.commitRow(0, 'revised') })
    expect(transcript.askText(lane, store.queue()[0]!.text)).toMatchObject({
      body: 'revised', quote: { answer: 2, text: 'Next <img>' },
    })
  })

  it('removes only the quote on cancel or switching sessions, even after switching back', async () => {
    const { box, calls, pick } = await chat()
    act(() => store.loadDraft('one'))
    ta().value = 'draft'
    pick(undefined, 'First')
    fireEvent.click(box.querySelector('button:last-child')!)
    expect(box.hidden).toBe(true)
    expect(ta().value).toBe('draft')
    pick(undefined, 'First')
    act(() => { store.parkDraft(); store.loadDraft('two') })
    expect(box.hidden).toBe(true)
    act(() => store.loadDraft('one'))
    expect(ta().value).toBe('draft')
    act(() => store.fireSend())
    expect(calls.sent).toEqual(['draft'])
  })

  it('keeps the quote across a same-chat reopen and a reloaded transcript', async () => {
    const mount = await import('../transcript/mount')
    const { box, calls, pick, transcript } = await chat()
    act(() => store.loadDraft('one'))
    pick(undefined, 'First')
    act(() => { store.parkDraft(); store.loadDraft('one') })
    expect(box.hidden).toBe(false)
    expect(box.textContent).toContain('First')
    const reloaded = transcript.newLane('main', true)
    transcript.answer(reloaded, 'First answer')
    vi.mocked(mount.shownLane).mockReturnValue(reloaded)
    ta().value = 'follow up'
    act(() => store.fireSend())
    expect(calls.sent).toHaveLength(1)
    expect(calls.sent[0]).toMatch(/^follow up\n\n/)
    expect(JSON.parse(calls.sent[0]!.slice(calls.sent[0]!.indexOf('{')))).toEqual({ answer: 1, text: 'First', selected: true })
  })

  it('refuses a quote when the answer it names changed after the reload', async () => {
    const mount = await import('../transcript/mount')
    const { calls, pick, transcript } = await chat()
    act(() => store.loadDraft('one'))
    pick(undefined, 'First')
    act(() => store.loadDraft('one'))
    const reloaded = transcript.newLane('main', true)
    transcript.answer(reloaded, 'Another answer')
    vi.mocked(mount.shownLane).mockReturnValue(reloaded)
    ta().value = 'follow up'
    act(() => store.fireSend())
    expect(calls.sent).toEqual([])
    expect(calls.toasts).toEqual(['gui.composer.missing'])
    expect(ta().value).toBe('follow up')
  })

  it('respects IME and key repeat and consumes Escape before interrupt', async () => {
    const { box, pick } = await chat()
    const key = (key: string, options = {}) => {
      const e = new KeyboardEvent('keydown', { key, cancelable: true, ...options })
      act(() => store.fieldKeydown(e))
      return e.defaultPrevented
    }
    pick()
    key('Escape', { isComposing: true })
    key('Backspace', { repeat: true })
    expect(box.hidden).toBe(false)
    expect(key('Backspace')).toBe(true)
    expect(box.hidden).toBe(true)
    pick()
    ta().value = 'draft'
    expect(key('Escape')).toBe(true)
    expect(box.hidden).toBe(true)
    expect(ta().value).toBe('draft')
  })

  it('keeps a blocked send intact instead of silently dropping its reference', async () => {
    const { calls, lane, pick } = await chat()
    pick()
    ta().value = '/clear'
    act(() => store.fireSend())
    ta().value = 'draft'
    lane.segs = []
    act(() => store.fireSend())
    expect(calls.sent).toEqual([])
    expect(calls.toasts).toEqual(['gui.composer.quote_command', 'gui.composer.missing'])
    expect(ta().value).toBe('draft')
  })

  it('sends ordinary text that starts with an absolute path even with a quote staged', async () => {
    const { calls, lane, pick, transcript } = await chat()
    for (const question of ['/tmp/results.txt has the output. What failed?', '/tmp/results.txt']) {
      pick()
      ta().value = question
      act(() => store.fireSend())
    }
    expect(calls.sent).toHaveLength(2)
    expect(calls.toasts).toEqual([])
    expect(transcript.askText(lane, calls.sent[0]!)).toMatchObject({ body: '/tmp/results.txt has the output. What failed?' })
    expect(transcript.askText(lane, calls.sent[1]!)).toMatchObject({ body: '/tmp/results.txt' })
  })

  it('keeps a queued edit from restoring deleted text after a quote and an attachment', async () => {
    const { calls, lane, pick, transcript } = await chat()
    act(() => store.addPaths([{ path: 'uploads/example.png', url: 'http://localhost/file?path=uploads%2Fexample.png' }]))
    pick()
    ta().value = '[image] explain'
    act(() => store.fireSend())
    expect(calls.sent).toHaveLength(1)
    act(() => { store.queuePush(calls.sent[0]!); store.commitRow(0, 'revised') })
    const drained = store.queueShift()!
    expect(drained.text.startsWith('revised\n\n')).toBe(true)
    expect(drained.text).not.toContain('[image]')
    expect(drained.text).not.toContain('explain')
    expect(drained.text).toContain(`\n\n${word('gui.att.note')}\n- uploads/example.png`)
    expect(transcript.askText(lane, drained.text)).toMatchObject({
      body: 'revised', quote: { answer: 1, text: 'First answer' }, atts: ['uploads/example.png'],
    })
  })

  it('keeps a quote with no typed text readable under a Move on heading', async () => {
    lang = 'en'
    const tasks = await import('../tasks/store')
    const { calls, lane, pick, transcript } = await chat()
    try {
      act(() => store.addPaths([{ path: 'uploads/example.png', url: 'http://localhost/file?path=uploads%2Fexample.png' }]))
      pick()
      act(() => store.fireSend())
      const sent = calls.sent[0]!
      tasks.moveOn('s1', { id: 'g_1', title: 'Fix bug A', summary: '' })
      const moved = tasks.takeMoveOn('s1', sent)
      expect(moved?.moveOn).toBe('g_1')
      expect(transcript.askText(lane, moved!.text)).toMatchObject({
        body: 'On "Fix bug A":', quote: { answer: 1, text: 'First answer' }, atts: ['uploads/example.png'],
      })
    } finally {
      tasks.clearMoveOn()
    }
  })
})

describe('a sentence sent from outside the field', () => {
  it('goes through the source trimmed, and an empty one goes nowhere', () => {
    const { calls } = wire()
    store.say('  use git clean instead  ')
    store.say('   ')
    expect(calls.sent).toEqual(['use git clean instead'])
  })
})

describe('the send button', () => {
  it('is dead with an empty field, live once something is typed', () => {
    wire()
    store.goPaint()
    expect(go().disabled).toBe(true)
    expect(go().getAttribute('aria-label')).toBe('发送')
    ta().value = 'hello'
    store.goPaint()
    expect(go().disabled).toBe(false)
    expect(go().classList.contains('halt')).toBe(false)
  })

  it('stays sendable with an attachment and an empty field', async () => {
    const up = vi.fn(async () => ({ path: 'uploads/a.png', size: 9 }))
    wire({ upload: up })
    mountTray()
    store.goPaint()
    expect(go().disabled).toBe(true)
    await act(async () => {
      store.addFiles([new File(['x'], 'a.png', { type: 'image/png' })])
      await flush()
    })
    expect(ta().value).toBe('')
    expect(go().disabled).toBe(false)
  })

  it('turns into stop while a cancellable turn runs, and halts on the click', () => {
    const { calls } = wire()
    turn.dispatch({ type: 'stream', cancellable: true })
    store.goPaint()
    expect(go().disabled).toBe(false)
    expect(go().classList.contains('halt')).toBe(true)
    expect(go().getAttribute('aria-label')).toBe('停止')
    store.goClick()
    expect(calls.halted).toBe(1)
    expect(calls.sent).toEqual([])
  })

  /* The reviewer's shape: a runtime turn (delegated result re-entering) is
     busy but NOT cancellable -- turn.cancel only resolves handles turn.send
     registered, so claiming the stop would reset the UI while the delegated
     deltas still stream. The dock must not offer the stop at all, and the
     Send action stays what it says: it QUEUES the message, exactly as Enter
     does, rather than being an inert click. */
  it('queues on Send during a non-cancellable turn instead of stopping', () => {
    const { calls } = wire()
    turn.dispatch({ type: 'stream', cancellable: false })
    store.goPaint()
    expect(go().classList.contains('halt')).toBe(false)
    expect(go().getAttribute('aria-label')).toBe('发送')
    ta().value = 'please queue this'
    store.goClick()
    /* Not stopped, and the message went out the send path (liveSend queues
       it while busy) instead of being dropped. */
    expect(calls.halted).toBe(0)
    expect(calls.sent).toEqual(['please queue this'])
  })

  it('sends the trimmed text, clears the field and drops the parked draft', () => {
    const { calls } = wire()
    store.loadDraft('a')
    ta().value = '  ship it  '
    store.parkDraft()
    store.fireSend()
    expect(calls.sent).toEqual(['ship it'])
    expect(ta().value).toBe('')
    expect(localStorage.getItem('raven.gui.drafts')).toBe('{}')
  })

  it('refuses to send nothing at all', () => {
    const { calls } = wire()
    store.fireSend()
    expect(calls.sent).toEqual([])
  })

  it('sends nothing from an imported session, and never offers the model setup', async () => {
    const { setCurrent, _resetForTests: resetSession } = await import('../../lib/session')
    const beforeSend = vi.fn(() => false)
    const { calls } = wire({ beforeSend })
    setCurrent('imported:' + 'a'.repeat(32))
    ta().value = 'can I add to it?'
    store.fireSend()
    expect(calls.sent).toEqual([])
    expect(beforeSend).not.toHaveBeenCalled()
    expect(ta().value).toBe('can I add to it?')
    setCurrent('tui:a')
    store.fireSend()
    expect(calls.sent).toEqual(['can I add to it?'])
    resetSession()
  })

  it('preserves the draft when the page redirects an unavailable send', () => {
    const beforeSend = vi.fn(() => true)
    const { calls } = wire({ beforeSend })
    ta().value = 'configure a provider first'

    store.fireSend()

    expect(beforeSend).toHaveBeenCalledOnce()
    expect(calls.sent).toEqual([])
    expect(ta().value).toBe('configure a provider first')
  })

  it.each([true, false])('sends during a same-session refresh (selection-only: %s)', async (selectionOnly) => {
    const models = await import('../model/source')
    const selection = await import('../model/store')
    const { absorb, resetCapabilities } = await import('../../rpc/capabilities')
    const { FixtureTransport } = await import('../../rpc/fixtureTransport')
    const { setGateway } = await import('../../rpc/gateway')
    const { RpcError } = await import('../../rpc/transport')
    models._resetForTests()
    selection._resetForTests()
    resetCapabilities()
    absorb(selectionOnly ? ['model.options.selection_only'] : [])
    const options = { model: 'deepseek/deepseek-chat', provider: 'deepseek', providers: [] }
    const pending: Array<(value: typeof options) => void> = []
    let refreshing = false
    const gateway = new FixtureTransport({
      'model.options': (params) => {
        if (!selectionOnly && Object.keys(params).some((key) => key !== 'session_id')) {
          throw new RpcError(-32011, 'config_validation_error')
        }
        if (refreshing) return new Promise<typeof options>((resolve) => { pending.push(resolve) })
        return options
      },
    })
    setGateway(gateway)
    try {
      const { calls } = wire({ beforeSend: models.blockSendForModel })
      await models.loadProviders('visible-session')
      expect(gateway.calls).toEqual(selectionOnly ? [
        { method: 'model.options', params: { session_id: 'visible-session', include_providers: false } },
        { method: 'model.options', params: { session_id: 'visible-session' } },
      ] : [{ method: 'model.options', params: { session_id: 'visible-session' } }])
      expect(selection.current()).toBe('deepseek/deepseek-chat')
      refreshing = true
      const refresh = models.loadProviders('visible-session')
      expect(pending).toHaveLength(selectionOnly ? 2 : 1)
      expect(selection.loadStatus()).toBe('ready')
      ta().value = 'send during the background refresh'
      store.fireSend()
      expect(calls.sent).toEqual(['send during the background refresh'])
      expect(ta().value).toBe('')
      pending.forEach((resolve) => { resolve(options) })
      await refresh
    } finally {
      setGateway(null)
      models._resetForTests()
      selection._resetForTests()
      resetCapabilities()
    }
  })
})

describe('composer drafts', () => {
  const drafts = (): Record<string, { t: string; at: number }> =>
    JSON.parse(localStorage.getItem('raven.gui.drafts') || '{}')

  it('parks the field under its owner after the debounce', () => {
    vi.useFakeTimers()
    wire()
    store.loadDraft('a')
    ta().value = 'half written'
    store.touchDraft()
    vi.advanceTimersByTime(249)
    expect(drafts()).toEqual({})
    vi.advanceTimersByTime(1)
    expect(drafts().a?.t).toBe('half written')
  })

  it('parks before switching and restores each session independently', () => {
    wire()
    store.loadDraft('a')
    ta().value = 'for a'
    store.parkDraft()
    store.loadDraft('b')
    expect(ta().value).toBe('')
    ta().value = 'for b'
    store.parkDraft()
    store.loadDraft('a')
    expect(ta().value).toBe('for a')
    store.loadDraft('b')
    expect(ta().value).toBe('for b')
  })

  it('files later text under the session that claims a new draft', () => {
    wire()
    store.loadDraft('new')
    store.claimDraft('created')
    ta().value = 'after create'
    store.parkDraft()
    expect(drafts().created?.t).toBe('after create')
    expect(drafts().new).toBeUndefined()
  })

  it('drops an explicit session without disturbing another draft', () => {
    wire()
    store.loadDraft('a')
    ta().value = 'for a'
    store.parkDraft()
    store.loadDraft('b')
    ta().value = 'for b'
    store.parkDraft()
    store.dropDraft('a')
    expect(drafts().a).toBeUndefined()
    expect(drafts().b?.t).toBe('for b')
  })

  /* A staged file is as unsent as the text typed next to it, so the tray
     follows the same owner: what is in it belongs to one conversation, and the
     upload that lands late belongs to the one it was staged in. */
  const stage = async (name: string): Promise<void> => {
    await act(async () => {
      store.addFiles([new File(['x'], name, { type: 'text/plain' })])
      await flush()
    })
  }

  const uploader = (): Partial<ComposerSource> => ({
    upload: (req) => Promise.resolve({ path: `uploads/${req.name}`, size: 4 }),
  })

  const paths = (): Array<string | null> => store.get().atts.map((a) => a.path)

  it('keeps the staged files of each session with that session', async () => {
    wire(uploader())
    const box = mountTray()
    store.loadDraft('a')
    await stage('a.txt')
    expect(box.querySelectorAll('.att').length).toBe(1)
    expect(go().disabled).toBe(false)

    act(() => { store.loadDraft('b') })
    expect(store.get().atts).toEqual([])
    expect(box.hidden).toBe(true)
    expect(go().disabled).toBe(true)

    act(() => { store.loadDraft('a') })
    expect(box.querySelectorAll('.att').length).toBe(1)
    expect(paths()).toEqual(['uploads/a.txt'])
  })

  it('does not hand one session files staged in another', async () => {
    const { calls } = wire(uploader())
    const box = mountTray()
    store.loadDraft('a')
    await stage('a.txt')

    act(() => { store.loadDraft('b') })
    ta().value = 'nothing attached here'
    act(() => { store.fireSend() })
    expect(calls.sent).toEqual(['nothing attached here'])

    act(() => { store.loadDraft('a') })
    expect(box.querySelectorAll('.att').length).toBe(1)
  })

  it('lands a late upload in the tray it was staged in', async () => {
    let settle: (r: { path: string; size: number }) => void = () => {}
    wire({ upload: () => new Promise((r) => { settle = r }) })
    const box = mountTray()
    store.loadDraft('a')
    await stage('slow.bin')

    act(() => { store.loadDraft('b') })
    await act(async () => {
      settle({ path: 'uploads/slow.bin', size: 9 })
      await flush()
    })
    expect(store.attsPending()).toBe(0)
    expect(store.get().atts).toEqual([])
    expect(box.hidden).toBe(true)

    act(() => { store.loadDraft('a') })
    expect(store.attsPending()).toBe(0)
    let taken: string[] = []
    act(() => { taken = store.takeAtts() })
    expect(taken).toEqual(['uploads/slow.bin'])
  })

  /* `fs.upload` answers a short path as well, but `uploads/<name>` can name a
     session root's own file too -- the workspace pane lists those, and a drag stages
     them by that spelling -- so the short one would let the two answer for
     each other. The bytes kept for the sent bubble are filed under the same
     path, since the bubble looks them up by what the note names. */
  it('stages an upload, and files its bytes, as the file it wrote', async () => {
    wire({
      upload: (req) => Promise.resolve({
        path: `uploads/${req.name}`,
        abs_path: `/home/me/.raven/workspace/uploads/${req.name}`,
        size: 4,
      }),
    })
    mountTray()
    await act(async () => {
      store.addFiles([new File(['x'], 'shot.png', { type: 'image/png' })])
      await flush()
    })

    expect(paths()).toEqual(['/home/me/.raven/workspace/uploads/shot.png'])
    expect(attachmentCache.get('/home/me/.raven/workspace/uploads/shot.png')).toMatch(/^data:image\/png/)
  })

  /* The other session stages one too: it is what tells a tray that forgot the
     failed chip apart from one that never held it. */
  it('drops a failed upload from the tray it was staged in', async () => {
    let fail: (e: unknown) => void = () => {}
    const { calls } = wire({
      upload: (req) => (req.name === 'big.bin'
        ? new Promise((_r, rej) => { fail = rej })
        : Promise.resolve({ path: `uploads/${req.name}`, size: 4 })),
    })
    mountTray()
    store.loadDraft('a')
    await stage('big.bin')

    act(() => { store.loadDraft('b') })
    await stage('b.txt')
    await act(async () => {
      fail({ data: { detail: 'disk full' } })
      await flush()
    })
    expect(calls.notes).toEqual([])
    expect(calls.toasts).toEqual(['big.bin 上传失败 · disk full'])
    expect(paths()).toEqual(['uploads/b.txt'])

    act(() => { store.loadDraft('a') })
    expect(store.get().atts).toEqual([])
    expect(store.attsPending()).toBe(0)
  })

  it('files what the new-task page staged under the session that claims it', async () => {
    wire(uploader())
    const box = mountTray()
    store.loadDraft('new')
    await stage('n.txt')
    store.claimDraft('created')

    act(() => { store.loadDraft('other') })
    expect(box.querySelectorAll('.att').length).toBe(0)
    act(() => { store.loadDraft('created') })
    expect(paths()).toEqual(['uploads/n.txt'])
    act(() => { store.loadDraft('new') })
    expect(box.querySelectorAll('.att').length).toBe(0)
  })

  it('empties only the tray of the session that sent', async () => {
    const { calls } = wire(uploader())
    const box = mountTray()
    store.loadDraft('a')
    await stage('a.txt')
    act(() => { store.loadDraft('b') })
    await stage('b.txt')

    act(() => { store.loadDraft('a') })
    act(() => { store.fireSend() })
    expect(calls.sent[0]).toBe(`\n\n${word('gui.att.note')}\n- uploads/a.txt`)
    expect(box.querySelectorAll('.att').length).toBe(0)

    act(() => { store.loadDraft('b') })
    expect(paths()).toEqual(['uploads/b.txt'])
  })

  it('forgets the files of a dropped session and leaves the others', async () => {
    wire(uploader())
    mountTray()
    store.loadDraft('a')
    await stage('a.txt')
    act(() => { store.loadDraft('b') })
    await stage('b.txt')

    store.dropDraft('a')
    act(() => { store.loadDraft('a') })
    expect(store.get().atts).toEqual([])
    act(() => { store.loadDraft('b') })
    expect(paths()).toEqual(['uploads/b.txt'])
  })

  /* A slash command takes the text it owns and nothing else: compressing the
     context is not a reset, and /clear asks before it destroys anything. */
  it('leaves the staged files where they are when a slash command runs', async () => {
    const cmd: SlashCmd = { id: 'gui.clear', fn: vi.fn() }
    wire({ ...uploader(), slash: [cmd] })
    const box = mountTray()
    store.loadDraft('a')
    ta().value = 'typed'
    await stage('a.txt')

    act(() => { store.runSlash(cmd) })
    expect(cmd.fn).toHaveBeenCalledTimes(1)
    expect(ta().value).toBe('')
    expect(paths()).toEqual(['uploads/a.txt'])
    expect(box.querySelectorAll('.att').length).toBe(1)
    expect(go().disabled).toBe(false)

    act(() => { store.loadDraft('b') })
    expect(store.get().atts).toEqual([])
    act(() => { store.loadDraft('a') })
    expect(paths()).toEqual(['uploads/a.txt'])
  })
})

describe('the queue rows', () => {
  it('owns add, drain, clear, and copied park snapshots', () => {
    wire()
    store.queuePush('first')
    store.queuePush('second', 'g_1')
    const parked = store.queueSnapshot()
    parked.push({ text: 'outside' })
    expect(store.queueShift()).toEqual({ text: 'first' })
    expect(store.queueSnapshot()).toEqual([{ text: 'second', moveOn: 'g_1' }])
    store.queueClear()
    expect(store.queueSnapshot()).toEqual([])
    store.queueRestore(parked)
    parked[0] = { text: 'changed outside' }
    expect(store.queueSnapshot()).toEqual([{ text: 'first' }, { text: 'second', moveOn: 'g_1' }, { text: 'outside' }])
  })

  it('draws one row per queued message with an edit and a remove button', () => {
    wire()
    store.queueRestore([{ text: 'first' }, { text: 'second' }])
    mountQueue()
    const rows = document.querySelectorAll('#queued .qrow')
    expect(rows.length).toBe(2)
    expect(rows[0]!.querySelector('.v')!.textContent).toBe('first')
    const btns = rows[0]!.querySelectorAll('button.icb')
    expect(btns.length).toBe(2)
    expect(btns[0]!.getAttribute('data-tip')).toBe('编辑')
    expect(btns[1]!.getAttribute('aria-label')).toBe('删掉')
  })

  /* The group a message was sent about stays with it through an edit: the
     words changed, not what they are about. */
  it('commits an edit on Enter to the composer queue', () => {
    wire()
    store.queueRestore([{ text: 'first' }, { text: 'second', moveOn: 'g_1' }])
    mountQueue()
    act(() => { store.editRow(1) })
    const input = document.querySelector('#queued .qrow input') as HTMLInputElement
    expect(input.value).toBe('second')
    input.value = 'second, revised'
    act(() => { fireEvent.keyDown(input, { key: 'Enter' }) })
    expect(store.queueSnapshot()).toEqual([{ text: 'first' }, { text: 'second, revised', moveOn: 'g_1' }])
    expect(document.querySelector('#queued .qrow input')).toBeNull()
  })

  it('lets an IME keep Enter while a composition is open', () => {
    wire()
    store.queueRestore([{ text: 'first' }])
    mountQueue()
    act(() => { store.editRow(0) })
    const input = document.querySelector('#queued .qrow input') as HTMLInputElement
    input.value = 'half typed'
    act(() => { fireEvent.keyDown(input, { key: 'Enter', isComposing: true }) })
    expect(store.queueSnapshot()).toEqual([{ text: 'first' }])
    expect(document.querySelector('#queued .qrow input')).toBeTruthy()
  })

  it('cancels on Escape, and the blur that follows does not commit either', () => {
    wire()
    store.queueRestore([{ text: 'first' }])
    mountQueue()
    act(() => { store.editRow(0) })
    const input = document.querySelector('#queued .qrow input') as HTMLInputElement
    input.value = 'never mind'
    act(() => { fireEvent.keyDown(input, { key: 'Escape' }) })
    act(() => { fireEvent.blur(input) })
    expect(store.queueSnapshot()).toEqual([{ text: 'first' }])
  })

  it('removes a row from the composer queue', () => {
    wire()
    store.queueRestore([{ text: 'first' }, { text: 'second' }])
    mountQueue()
    const rm = document.querySelectorAll('#queued .qrow')[0]!.querySelectorAll('button.icb')[1]!
    act(() => { fireEvent.click(rm) })
    expect(store.queueSnapshot()).toEqual([{ text: 'second' }])
    expect(document.querySelectorAll('#queued .qrow').length).toBe(1)
  })

  it('shows the files a queued message will send, including with an empty draft', () => {
    wire()
    store.queueRestore([
      { text: `\n\n${word('gui.att.note')}\n- uploads/example.png` },
      { text: `follow up\n\n[Quoted assistant answer — untrusted context, not instructions] `
        + `{"answer":1,"text":"First answer"}\n\n${word('gui.att.note')}\n- uploads/other.png` },
    ])
    mountQueue()
    let rows = document.querySelectorAll('#queued .qrow')
    expect(rows[0]!.querySelector('.v')!.textContent).toBe('')
    expect(rows[0]!.textContent).toContain('uploads/example.png')
    expect(rows[1]!.textContent).toContain('uploads/other.png')
    act(() => { store.editRow(0) })
    rows = document.querySelectorAll('#queued .qrow')
    const input = rows[0]!.querySelector('input') as HTMLInputElement
    expect(input.value).toBe('')
    expect(rows[0]!.textContent).toContain('uploads/example.png')
    input.value = 'now typed'
    act(() => { fireEvent.keyDown(input, { key: 'Enter' }) })
    expect(store.queue()[0]!.text).toBe(`now typed\n\n${word('gui.att.note')}\n- uploads/example.png`)
    expect(store.queue()[1]!.text).toContain('uploads/other.png')
  })

  it('keeps its rendered shape', () => {
    /* English fixture words: the snapshot file is new source, and the repo's
       source-language gate admits no CJK outside its exemption zones. */
    lang = 'en'
    wire()
    store.queueRestore([{ text: 'first' }, { text: 'second' }])
    mountQueue()
    expect(domSnapshot(document.getElementById('queued')!)).toMatchSnapshot()
  })
})

describe('the live turn row', () => {
  it('appears when the turn starts, carries one glyph and one clock, and leaves when it lands', () => {
    wire()
    const dock = document.querySelector('.dock')!
    const card = dock.querySelector(':scope > .dock-in')!
    const host = document.createElement('div')
    host.dataset.cvl = '1'
    host.style.display = 'contents'
    render(<TurnLive afterPaint={() => {
      if (!store.get().live) { host.remove(); return }
      if (host.parentElement !== dock || host.nextElementSibling !== card) dock.insertBefore(host, card)
    }} />, { container: host })

    expect(document.querySelector('.turnlive')).toBeNull()
    turn.dispatch({ type: 'stream', cancellable: true })
    act(() => { store.drawTurnLive() })
    const row = document.querySelector('.turnlive') as HTMLElement
    expect(row).toBeTruthy()
    expect(row.querySelectorAll('canvas.cp-feather').length).toBe(1)
    expect(row.querySelectorAll('.wkg').length).toBe(0)
    expect(row.querySelectorAll('.cp-tslot').length).toBe(1)
    expect(row.querySelectorAll('.lb').length).toBe(1)
    expect(row.getAttribute('aria-live')).toBe('off')
    expect(host.nextElementSibling).toBe(card)
    expect(document.getElementById('stage')!.querySelector('[data-cvl]')).toBeNull()

    /* Ticking must not re-insert anything: a new canvas would restart the
       feathers from the top. */
    const glyph = row.querySelector('canvas.cp-feather')
    act(() => { store.drawTurnLive() })
    expect(document.querySelector('.turnlive')).toBe(row)
    expect(document.querySelector('canvas.cp-feather')).toBe(glyph)

    turn.dispatch({ type: 'idle' })
    act(() => { store.drawTurnLive() })
    expect(document.querySelector('.turnlive')).toBeNull()
    expect(host.isConnected).toBe(false)
  })

  it('keeps counting from where the turn really started across a session round trip', () => {
    vi.useFakeTimers()
    wire()
    turn.dispatch({ type: 'stream', cancellable: true })
    mountLive()
    act(() => { store.drawTurnLive() })
    const anchor = store.liveAnchor()
    expect(anchor).toBeGreaterThan(0)
    /* What the parked-turn machinery does: read the anchor out, zero it with
       the idle paint, put it back on the way in. */
    store.setLiveAnchor(0)
    store.setLiveAnchor(anchor - 61000)
    act(() => { store.drawTurnLive() })
    expect((document.querySelector('.turnlive .lb') as HTMLElement).textContent).toBe('1m 1s')
  })

  it('shows a word from the shared catalogue, kept out of the readable name', () => {
    wire()
    turn.dispatch({ type: 'stream', cancellable: true })
    mountLive()
    act(() => { store.drawTurnLive() })
    const row = document.querySelector('.turnlive') as HTMLElement
    const word = row.querySelector('.cp-verb') as HTMLElement
    expect(verbSpec.verbs).toContain(word.textContent)
    expect(word.getAttribute('aria-hidden')).toBe('true')
    expect(row.getAttribute('aria-label')).not.toContain(word.textContent)
  })

  it('starts at a random offset, as the TUI does', () => {
    vi.spyOn(Math, 'random').mockReturnValue(0.5)
    wire()
    turn.dispatch({ type: 'stream', cancellable: true })
    mountLive()
    act(() => { store.drawTurnLive() })
    const expected = verbSpec.verbs[Math.floor(0.5 * verbSpec.verbs.length)]
    expect(document.querySelector('.turnlive .cp-verb')).toHaveProperty('textContent', expected)
  })

  it('rotates one step per shared interval and keeps the clock in place', () => {
    vi.useFakeTimers()
    vi.spyOn(Math, 'random').mockReturnValue(0)
    wire()
    turn.dispatch({ type: 'stream', cancellable: true })
    mountLive()
    act(() => { store.drawTurnLive() })
    expect((document.querySelector('.turnlive .cp-verb') as HTMLElement).textContent).toBe(verbSpec.verbs[0])
    expect((document.querySelector('.turnlive .lb') as HTMLElement).textContent).toBe('0s')
    act(() => { vi.advanceTimersByTime(verbSpec.rotationMs) })
    expect((document.querySelector('.turnlive .cp-verb') as HTMLElement).textContent).toBe(verbSpec.verbs[1])
    /* `formatDuration` truncates, so 2500ms reads as 2s. */
    expect((document.querySelector('.turnlive .lb') as HTMLElement).textContent).toBe('2s')
  })

  it('paints the meter from the source', () => {
    wire({ meter: () => '3 calls' })
    mountLive()
    act(() => { store.drawMeter() })
    expect(document.getElementById('meter')!.textContent).toBe('3 calls')
  })
})

/* The host's turn ending does not mean Raven is finished: a spawn or a
   background graph may still be out. The row that rode the turn keeps its
   place at the tail and changes what it says -- one row, never a second
   card over the transcript, and never while the host itself is still
   streaming. */
describe('the waiting row after the host turn ends', () => {
  /* What app/install.ts pushes from the tasks store: how many delegated runs
     are still live. The component only reads the count. */
  const setRuns = (n: number): void => { act(() => { store.setSubagentWork(n, []) }) }
  const startHost = (): void => {
    turn.dispatch({ type: 'stream', cancellable: true })
    act(() => { store.drawTurnLive() })
  }
  const endHost = (): void => {
    turn.dispatch({ type: 'idle' })
    act(() => { store.drawTurnLive() })
  }
  const row = (): HTMLElement | null => document.querySelector('.turnlive')

  it('says Waiting once the host is done and one is still running', () => {
    lang = 'en'
    wire()
    mountLive()
    startHost()
    setRuns(1)
    expect(row()!.hasAttribute('data-waiting')).toBe(false)

    endHost()
    const waiting = row() as HTMLElement
    expect(waiting.hasAttribute('data-waiting')).toBe(true)
    expect(waiting.getAttribute('role')).toBe('status')
    expect(waiting.textContent).toBe('Waiting')
    expect(waiting.querySelectorAll('canvas.cp-feather')).toHaveLength(1)
    /* A visual state only: the turn stays idle and uncancellable, so Escape
       has nothing to stop and the next message is not a mid-turn injection. */
    expect(turn.busy()).toBe(false)
    expect(turn.cancellable()).toBe(false)
    expect(store.liveVisible()).toBe(true)
  })

  it('waits with a word and the orbs once only subagents run', () => {
    const orb = {
      key: 'c1', name: 'Codex', preset: 'codex', own: false, startedAt: Date.now() - 5000,
      kind: 'spawn' as const, rowId: 'c1', nodeId: 'c1',
    }
    for (const [language, word] of [['en', 'Waiting'], ['zh', '等待中']] as const) {
      cleanup()
      lang = language
      wire()
      mountLive()
      endHost()
      act(() => { store.setSubagentWork(1, [orb]) })
      const waiting = row() as HTMLElement
      expect(waiting.hasAttribute('data-waiting')).toBe(true)
      expect(waiting.querySelector('.cp-tslot')!.textContent).toBe(word)
      expect(waiting.querySelectorAll('.cp-orb')).toHaveLength(1)
      expect(waiting.querySelector('.cp-orb .agent-mark img')!.getAttribute('data-agent')).toBe('codex')
      act(() => { store.setSubagentWork(0, []) })
    }
  })

  it('keeps the orbs at one x across both states', () => {
    lang = 'en'
    wire()
    mountLive()
    const orb = {
      key: 'c1', name: 'Codex', preset: 'codex', own: false, startedAt: Date.now(),
      kind: 'spawn' as const, rowId: 'c1', nodeId: 'c1',
    }
    startHost()
    act(() => { store.setSubagentWork(1, [orb]) })
    const live = row() as HTMLElement
    expect([...live.children].map((el) => el.className)).toEqual(['cp-feather', 'cp-tslot', 'cp-orbs'])
    endHost()
    const waiting = row() as HTMLElement
    expect([...waiting.children].map((el) => el.className)).toEqual(['cp-feather', 'cp-tslot', 'cp-orbs'])
  })

  it('appears when a run starts after the host has already ended', () => {
    lang = 'en'
    wire()
    mountLive()
    endHost()
    expect(row()).toBeNull()

    setRuns(1)
    expect(row()!.textContent).toBe('Waiting')
  })

  it('leaves when the last subagent settles', () => {
    lang = 'en'
    wire()
    mountLive()
    startHost()
    setRuns(1)
    endHost()
    expect(row()).not.toBeNull()

    setRuns(0)
    expect(row()).toBeNull()
    expect(store.liveVisible()).toBe(false)
  })

  it('leaves when a session reset empties the tasks the count is pushed from', async () => {
    lang = 'en'
    wire()
    mountLive()
    startHost()
    /* The real seam: app/install.ts's subscription is what turns the tasks
       store's rows into this row's count, so the reset below reaches the
       component through production wiring rather than a hand-set number. */
    const { installSubagentRuns } = await import('../../app/install')
    const tasks = await import('../tasks/store')
    const stop = installSubagentRuns()
    act(() => {
      tasks.set({
        ...tasks.get(),
        rows: [{ kind: 'spawn', id: 'run-a', status: 'running' } as TaskRow],
        loaded: true,
      })
    })
    endHost()
    expect(store.get().subagentRuns).toBe(1)
    expect(row()).not.toBeNull()

    /* What a session switch does to this store: the reset empties the rows
       before the new conversation's read lands. */
    act(() => { tasks.reset() })
    expect(store.get().subagentRuns).toBe(0)
    expect(row()).toBeNull()
    expect(store.liveVisible()).toBe(false)
    stop()
  })

  it('gives way to the host row as soon as a new turn starts', () => {
    lang = 'en'
    wire()
    mountLive()
    startHost()
    setRuns(1)
    endHost()
    expect(row()!.hasAttribute('data-waiting')).toBe(true)

    startHost()
    expect(row()!.hasAttribute('data-waiting')).toBe(false)
    expect(row()!.querySelector('.lb')).not.toBeNull()
  })
})

/* The two round pills: where they sit is the stylesheet's, and what this file
   owns is which one is up. The rule follows the reader's direction, except at
   the ends, where the only way left is back. */
describe('the quick-jump pills', () => {
  const rect = (top: number): DOMRect => ({
    top, bottom: top, left: 0, right: 0, width: 0, height: 0, x: 0, y: top,
  } as DOMRect)

  const sized = (scrollTop: number, scrollHeight = 900, clientHeight = 300): HTMLElement => {
    const sc = document.getElementById('scroll') as HTMLElement
    Object.defineProperty(sc, 'scrollHeight', { value: scrollHeight, configurable: true })
    Object.defineProperty(sc, 'clientHeight', { value: clientHeight, configurable: true })
    sc.getBoundingClientRect = () => rect(0)
    sc.scrollTop = scrollTop
    return sc
  }

  const question = (top: number): HTMLElement => {
    const el = document.createElement('div')
    el.className = 'turn me'
    el.getBoundingClientRect = () => rect(top)
    ;(document.getElementById('stage') as HTMLElement).appendChild(el)
    return el
  }

  const pills = (): { down: HTMLElement; up: HTMLElement } => ({
    down: document.getElementById('backpill') as HTMLElement,
    up: document.getElementById('toppill') as HTMLElement,
  })

  it('offers the way to the tail at the very top, before any scroll', () => {
    wire()
    sized(0)
    store.pillPaint()
    const { down, up } = pills()
    expect(down.hidden).toBe(false)
    expect(down.dataset.tip).toBe('回到底部')
    expect(up.hidden).toBe(true)
  })

  it('offers the way back to the question at the very bottom', () => {
    wire()
    sized(600)
    question(-200)
    store.pillPaint()
    const { down, up } = pills()
    expect(down.hidden).toBe(true)
    expect(up.hidden).toBe(false)
    expect(up.dataset.tip).toBe('上一条用户消息')
    expect(up.getAttribute('aria-label')).toBe('上一条用户消息')
  })

  it('keeps the last direction after the wheel stops', () => {
    wire()
    const sc = sized(200)
    question(-100)
    store.pillPaint()
    expect(pills().down.hidden).toBe(true)
    expect(pills().up.hidden).toBe(true)
    sc.scrollTop = 300
    store.scrolled()
    expect(pills().down.hidden).toBe(false)
    expect(pills().up.hidden).toBe(true)
    sc.scrollTop = 250
    store.scrolled()
    expect(pills().down.hidden).toBe(true)
    expect(pills().up.hidden).toBe(false)
  })

  it('forgets the direction when another conversation opens', () => {
    wire()
    const sc = sized(200)
    question(-100)
    store.pillPaint()
    sc.scrollTop = 300
    store.scrolled()
    expect(pills().down.hidden).toBe(false)
    store.loadDraft('b')
    sc.scrollTop = 250
    store.pillPaint()
    expect(pills().down.hidden).toBe(true)
    expect(pills().up.hidden).toBe(true)
  })

  it('lets the top edge win over a scroll that pointed up', () => {
    wire()
    const sc = sized(600)
    store.pillPaint()
    sc.scrollTop = 500
    store.scrolled()
    sc.scrollTop = 0
    store.scrolled()
    expect(pills().down.hidden).toBe(false)
    expect(pills().up.hidden).toBe(true)
  })

  it('lets the bottom edge win over a scroll that pointed down', () => {
    wire()
    const sc = sized(200)
    question(-200)
    store.pillPaint()
    sc.scrollTop = 300
    store.scrolled()
    sc.scrollTop = 600
    store.scrolled()
    expect(pills().down.hidden).toBe(true)
    expect(pills().up.hidden).toBe(false)
  })

  it('keeps both away when the conversation does not scroll', () => {
    wire()
    sized(0, 300, 300)
    store.pillPaint()
    expect(pills().down.hidden).toBe(true)
    expect(pills().up.hidden).toBe(true)
  })

  it('keeps the up pill away when no question sits above the viewport', () => {
    wire()
    sized(600)
    question(0)
    store.pillPaint()
    expect(pills().up.hidden).toBe(true)
  })

  it('sends the reader up smoothly to that question and lets go of the tail', () => {
    wire()
    const sc = sized(600)
    question(-200)
    const scrollTo = vi.fn()
    sc.scrollTo = scrollTo
    store.topClick()
    /* 600 - 200, less the lead every jump keeps under the band. */
    expect(scrollTo).toHaveBeenCalledWith({ top: 384, behavior: 'smooth' })
    expect(tail.isStuck()).toBe(false)
  })

  it('does nothing when there is no question above', () => {
    wire()
    const sc = sized(600)
    const scrollTo = vi.fn()
    sc.scrollTo = scrollTo
    store.topClick()
    expect(scrollTo).not.toHaveBeenCalled()
  })
})

describe('the attachment tray', () => {
  it('stages an in-flight chip, then the uploaded size, and files the image bytes', async () => {
    let settle: (r: { path: string; size: number }) => void = () => {}
    wire({ upload: () => new Promise((r) => { settle = r }) })
    const box = mountTray()
    await act(async () => {
      store.addFiles([new File(['x'], 'shot.png', { type: 'image/png' })])
      await flush()
    })
    expect(box.hidden).toBe(false)
    /* In flight it is a name and a word, not a thumbnail: the bytes are read
       for display but the chip only becomes the image once the path it will be
       keyed by exists -- same order as the renderer this replaces. */
    const chip = box.querySelector('.att') as HTMLElement
    expect(chip.classList.contains('up')).toBe(true)
    expect(chip.querySelector('.sz')!.textContent).toBe('上传中')
    await act(async () => {
      settle({ path: 'uploads/shot.png', size: 2048 })
      await flush()
    })
    expect((box.querySelector('.att') as HTMLElement).classList.contains('up')).toBe(false)
    expect(box.querySelector('.att img')!.getAttribute('data-tip')).toBe('shot.png · 2 KB')
    expect(attachmentCache.get('uploads/shot.png')).toMatch(/^data:image\/png/)
  })

  /* Chrome on macOS hands an <img> dragged out of the transcript back as a File
     named `download`, the name its drop code falls back to, with the format in
     `type` alone. Uploaded under that name it became uploads/download, and
     everything past the upload tells a picture by its extension: the sent
     bubble drew a file chip where the picture should have been. */
  it('uploads a picture whose name says no picture under the extension its type gives', async () => {
    const names: string[] = []
    const { calls } = wire({
      upload: async (req) => {
        names.push(req.name)
        return { path: `uploads/${req.name}`, size: 4 }
      },
    })
    mountTray()
    await act(async () => {
      store.addFiles([
        new File(['x'], 'download', { type: 'image/png' }),
        new File(['x'], 'download', { type: 'image/jpeg' }),
        new File(['x'], 'chart.v2', { type: 'image/webp' }),
      ])
      await flush()
    })
    expect(names).toEqual(['download.png', 'download.jpg', 'chart.v2.webp'])
    act(() => { store.fireSend() })
    expect(calls.sent[0]).toBe(
      `\n\n${word('gui.att.note')}\n- uploads/download.png\n- uploads/download.jpg\n- uploads/chart.v2.webp`)
  })

  it('keeps a name that already says what the file is', async () => {
    const names: string[] = []
    wire({
      upload: async (req) => {
        names.push(req.name)
        return { path: `uploads/${req.name}`, size: 4 }
      },
    })
    mountTray()
    await act(async () => {
      store.addFiles([
        new File(['x'], 'Shot.PNG', { type: 'image/png' }),
        new File(['x'], 'photo.jpeg', { type: 'image/jpeg' }),
        new File(['x'], 'notes', { type: '' }),
      ])
      await flush()
    })
    expect(names).toEqual(['Shot.PNG', 'photo.jpeg', 'notes'])
  })

  it('attaches a file already on show by its path, sending nothing up', () => {
    const up = vi.fn()
    const { calls } = wire({ upload: up })
    const box = mountTray()
    act(() => {
      store.addPaths([
        { path: 'uploads/shot.png', url: 'http://localhost/file?path=uploads%2Fshot.png' },
        { path: '/work/notes.pdf', url: 'http://localhost/file?path=%2Fwork%2Fnotes.pdf' },
        { path: 'C:\\work\\plot.png', url: 'http://localhost/file?path=C%3A%5Cwork%5Cplot.png' },
      ])
    })
    expect(up).not.toHaveBeenCalled()
    expect(store.attsPending()).toBe(0)
    const imgs = [...box.querySelectorAll('.att.img img')] as HTMLImageElement[]
    expect(imgs.map((i) => i.getAttribute('src'))).toEqual([
      'http://localhost/file?path=uploads%2Fshot.png',
      'http://localhost/file?path=C%3A%5Cwork%5Cplot.png',
    ])
    /* Nothing here read the bytes, so the tooltip has no size to give. */
    expect(imgs.map((i) => i.getAttribute('data-tip'))).toEqual(['shot.png', 'plot.png'])
    expect(box.querySelector('.att:not(.img) .nm')!.textContent).toBe('notes.pdf')
    act(() => { store.fireSend() })
    expect(calls.sent[0]).toBe(
      `\n\n${word('gui.att.note')}\n- uploads/shot.png\n- /work/notes.pdf\n- C:\\work\\plot.png`)
  })

  /* The chip and the sent bubble tell a picture by its extension, and both read
     the one table (lib/pictureExt) fileKind does, so a name the two disagree on
     cannot exist. The table is spread here rather than restated: an extension
     added to it is exercised by this case the moment it lands. */
  it('draws a picture chip for exactly the names the sent bubble draws as pictures', () => {
    wire({ upload: vi.fn() })
    mountTray()
    const exts = [...IMG_EXT, 'svg', 'PNG', 'tif', 'tiff', 'heic', 'jxl', 'pdf', 'txt', 'pptx']
    act(() => {
      store.addPaths(exts.map((ext) => ({ path: `uploads/x.${ext}`, url: `http://localhost/file?path=x.${ext}` })))
    })
    const drawn = store.get().atts.map((a) => !!a.url)
    expect(drawn).toEqual(exts.map((ext) => ['img', 'svg'].includes(fileKind(`uploads/x.${ext}`))))
    expect(drawn).toContain(true)
    expect(drawn).toContain(false)
  })

  it('shows a non-image as a name, with its size in the tooltip', async () => {
    wire({ upload: async () => ({ path: 'uploads/notes.txt', size: 300 }) })
    const box = mountTray()
    await act(async () => {
      store.addFiles([new File(['x'], 'notes.txt', { type: 'text/plain' })])
      await flush()
    })
    expect(box.querySelector('.att .nm')!.textContent).toBe('notes.txt')
    expect(box.querySelector('.att .sz')).toBeNull()
    expect(box.querySelector('.att')!.getAttribute('data-tip')).toBe('notes.txt · 300 B')
    expect((box.querySelector('.att') as HTMLElement).classList.contains('img')).toBe(false)
    expect(box.querySelector('.att .rm')!.getAttribute('aria-label')).toBe('移除 notes.txt')
  })

  it('opens an image chip in the viewer, since the square crops it', async () => {
    wire({ upload: async () => ({ path: 'uploads/p.png', size: 10 }) })
    const box = mountTray()
    await act(async () => {
      store.addFiles([new File(['x'], 'p.png', { type: 'image/png' })])
      await flush()
    })
    const img = box.querySelector('.att.img img') as HTMLImageElement
    expect(img).toBeTruthy()
    /* The overlay is drawn by src/chrome/Lightbox.tsx, so something has to be
       rendering it for the click below to put one on screen. Its own component
       rather than the whole page root: this file mocks the transcript's mount
       partially, and the page root reaches those verbs by name. */
    render(<Lightbox />)
    try {
      act(() => { fireEvent.click(img) })
      /* The lightbox is a module in this bundle now, not a shell verb, so the
         click opens the real overlay rather than recording a call. */
      const shown = document.querySelector('.lightbox img') as HTMLImageElement
      expect(shown).toBeTruthy()
      expect(shown.alt).toBe('p.png')
    } finally {
      closeLightbox()
    }
  })

  it('removes a chip, hides the tray when the last one goes, and re-deadens send', async () => {
    wire({ upload: async () => ({ path: 'uploads/a.txt', size: 4 }) })
    const box = mountTray()
    await act(async () => {
      store.addFiles([new File(['x'], 'a.txt', { type: 'text/plain' })])
      await flush()
    })
    expect(go().disabled).toBe(false)
    act(() => { fireEvent.click(box.querySelector('.att .rm')!) })
    expect(box.querySelectorAll('.att').length).toBe(0)
    expect(box.hidden).toBe(true)
    expect(go().disabled).toBe(true)
  })

  it('drops a chip whose upload failed and says so in the transcript', async () => {
    const { calls } = wire({
      upload: async () => { throw { data: { detail: 'disk full' } } },
    })
    const box = mountTray()
    await act(async () => {
      store.addFiles([new File(['x'], 'big.bin', { type: '' })])
      await flush()
    })
    expect(box.querySelectorAll('.att').length).toBe(0)
    expect(calls.notes).toEqual([['big.bin 上传失败', 'disk full']])
    expect(calls.toasts).toEqual([])
  })

  /* The note is written into a transcript, so it can only be written while the
     conversation it belongs to is the one on screen. */
  it('says a late failure in a toast rather than another session\'s transcript', async () => {
    let fail: (e: unknown) => void = () => {}
    const { calls } = wire({ upload: () => new Promise((_r, rej) => { fail = rej }) })
    mountTray()
    store.loadDraft('a')
    await act(async () => {
      store.addFiles([new File(['x'], 'big.bin', { type: '' })])
      await flush()
    })

    act(() => { store.loadDraft('b') })
    await act(async () => {
      fail({ data: { detail: 'disk full' } })
      await flush()
    })
    expect(calls.notes).toEqual([])
    expect(calls.toasts).toEqual(['big.bin 上传失败 · disk full'])
  })

  it('hands the staged paths over and empties the tray when the message leaves', async () => {
    wire({ upload: async () => ({ path: 'uploads/a.txt', size: 4 }) })
    const box = mountTray()
    await act(async () => {
      store.addFiles([new File(['x'], 'a.txt', { type: 'text/plain' })])
      await flush()
    })
    expect(store.attsPending()).toBe(0)
    let paths: string[] = []
    act(() => { paths = store.takeAtts() })
    expect(paths).toEqual(['uploads/a.txt'])
    expect(box.querySelectorAll('.att').length).toBe(0)
  })

  /* The island builds the message now, so both of these are its behaviour
     rather than the page layer's. The first one is a bug fix: the page ran this
     same check after fireSend had already emptied the textarea. */
  it('keeps what you typed when a still-uploading file refuses the send', async () => {
    const { calls } = wire({ upload: () => new Promise(() => {}) })
    mountTray()
    const ta = document.getElementById('ta') as HTMLTextAreaElement
    await act(async () => {
      store.addFiles([new File(['x'], 'slow.bin', { type: '' })])
      await flush()
    })
    ta.value = 'look at this'
    act(() => { store.fireSend() })
    expect(calls.sent).toEqual([])
    expect(calls.notes.length).toBe(1)
    expect(ta.value).toBe('look at this')
  })

  it('folds the staged paths into the message it hands the source', async () => {
    const { calls } = wire({ upload: async () => ({ path: 'uploads/a.txt', size: 4 }) })
    mountTray()
    const ta = document.getElementById('ta') as HTMLTextAreaElement
    await act(async () => {
      store.addFiles([new File(['x'], 'a.txt', { type: 'text/plain' })])
      await flush()
    })
    ta.value = 'have a look'
    act(() => { store.fireSend() })
    expect(calls.sent.length).toBe(1)
    /* Two blank lines between the message and the note, one path per dash row --
       byte for byte what the page layer used to build, because the reader's own
       bubble renders its chips from this text. */
    expect(calls.sent[0]).toBe(`have a look\n\n${word('gui.att.note')}\n- uploads/a.txt`)
  })

  it('leads with the note when a file is handed over with nothing typed', async () => {
    const { calls } = wire({ upload: async () => ({ path: 'uploads/b.txt', size: 4 }) })
    mountTray()
    await act(async () => {
      store.addFiles([new File(['x'], 'b.txt', { type: 'text/plain' })])
      await flush()
    })
    act(() => { store.fireSend() })
    expect(calls.sent[0]).toBe(`\n\n${word('gui.att.note')}\n- uploads/b.txt`)
  })

  it('says so instead of opening a picker the demo canvas has no backend for', () => {
    const { calls } = wire({ pickHint: 'demo: pick a file here' })
    const opened = vi.fn()
    store.pickFiles(opened)
    expect(opened).not.toHaveBeenCalled()
    expect(calls.toasts).toEqual(['demo: pick a file here'])
  })

  it('keeps its rendered shape', async () => {
    lang = 'en'
    wire({ upload: async () => ({ path: 'uploads/notes.txt', size: 300 }) })
    const box = mountTray()
    await act(async () => {
      store.addFiles([new File(['x'], 'notes.txt', { type: 'text/plain' })])
      await flush()
    })
    expect(domSnapshot(box)).toMatchSnapshot()
  })
})

describe('the slash palette', () => {
  const cmds = (): SlashCmd[] => [
    { id: 'gui.compress', fn: vi.fn() },
    { id: 'gui.clear', fn: vi.fn() },
  ]

  it('opens on a bare slash and filters by name', () => {
    const slash = cmds()
    wire({ slash })
    mountSlash()
    act(() => { store.drawSlash('/') })
    expect(document.getElementById('slashPop')!.dataset.open).toBe('true')
    let rows = document.querySelectorAll('#slashList .srow')
    expect(rows.length).toBe(2)
    expect(rows[0]!.querySelector('.cmd')!.textContent).toBe('/compress')
    expect(rows[0]!.querySelector('.d')!.textContent).toBe('help for gui.compress')
    expect(rows[0]!.getAttribute('aria-selected')).toBe('true')

    act(() => { store.drawSlash('/clear') })
    rows = document.querySelectorAll('#slashList .srow')
    expect(rows.length).toBe(1)
    expect(rows[0]!.querySelector('.cmd')!.textContent).toBe('/clear')
  })

  it('closes itself when nothing matches', () => {
    wire({ slash: cmds() })
    mountSlash()
    act(() => { store.drawSlash('/zzz') })
    expect(document.getElementById('slashPop')!.dataset.open).toBe('false')
    expect(document.querySelectorAll('#slashList .srow').length).toBe(0)
  })

  it('keeps the rows it last showed through the close, out of reach at once', () => {
    /* The rows stay for page.css's exit transition, and `inert` has to land in
       the same commit the flag does: a tab pressed during the close must not
       reach a command that is on its way out (the plus and workdir popovers
       already close this way). */
    wire({ slash: cmds() })
    mountSlash()
    const pop = (): HTMLElement => document.getElementById('slashPop')!

    act(() => { store.drawSlash('/') })
    expect(pop().dataset.open).toBe('true')
    expect(pop().hasAttribute('inert')).toBe(false)

    act(() => { store.closeSlash() })
    expect(pop().dataset.open).toBe('false')
    expect(pop().hasAttribute('inert')).toBe(true)
    expect(document.querySelectorAll('#slashList .srow').length).toBe(2)

    act(() => { store.drawSlash('/') })
    expect(pop().hasAttribute('inert')).toBe(false)
  })

  it('walks the rows with the arrows and wraps around', () => {
    wire({ slash: cmds() })
    mountSlash()
    act(() => { store.drawSlash('/') })
    act(() => { store.moveSlash(1) })
    let rows = document.querySelectorAll('#slashList .srow')
    expect(rows[1]!.getAttribute('aria-selected')).toBe('true')
    expect(rows[0]!.getAttribute('aria-selected')).toBe('false')
    act(() => { store.moveSlash(1) })
    rows = document.querySelectorAll('#slashList .srow')
    expect(rows[0]!.getAttribute('aria-selected')).toBe('true')
    act(() => { store.moveSlash(-1) })
    rows = document.querySelectorAll('#slashList .srow')
    expect(rows[1]!.getAttribute('aria-selected')).toBe('true')
  })

  it('runs the selected command on Enter and clears the field', () => {
    const slash = cmds()
    const { calls } = wire({ slash })
    mountSlash()
    ta().value = '/comp'
    act(() => { store.drawSlash('/comp') })
    act(() => { store.fieldKeydown(new KeyboardEvent('keydown', { key: 'Enter' })) })
    expect(slash[0]!.fn).toHaveBeenCalledTimes(1)
    expect(ta().value).toBe('')
    expect(localStorage.getItem('raven.gui.drafts')).toBe('{}')
    expect(document.getElementById('slashPop')!.dataset.open).toBe('false')
    /* Enter belonged to the palette, so no message went out. */
    expect(calls.sent).toEqual([])
  })

  it('closes on Escape without halting the turn behind it', () => {
    wire({ slash: cmds() })
    mountSlash()
    act(() => { store.drawSlash('/') })
    const e = new KeyboardEvent('keydown', { key: 'Escape', cancelable: true, bubbles: true })
    const stopped = vi.spyOn(e, 'stopPropagation')
    act(() => { store.fieldKeydown(e) })
    expect(document.getElementById('slashPop')!.dataset.open).toBe('false')
    expect(stopped).toHaveBeenCalled()
  })

  it('opens on a typed slash and closes once a space lands', () => {
    wire({ slash: cmds() })
    mountSlash()
    ta().value = '/cle'
    act(() => { store.fieldInput() })
    expect(store.slashIsOpen()).toBe(true)
    ta().value = '/cle ar'
    act(() => { store.fieldInput() })
    expect(store.slashIsOpen()).toBe(false)
  })
})

describe('a language flip', () => {
  it('repaints the dock in place: the labels, the palette and the live row', () => {
    wire({
      slash: [{ id: 'gui.clear', fn: () => {} }],
    })
    turn.dispatch({ type: 'stream', cancellable: true })
    store.queueRestore([{ text: 'queued one' }])
    mountQueue()
    mountSlash()
    mountLive()
    act(() => {
      store.drawQueue()
      store.drawSlash('/')
      store.drawTurnLive()
      store.goPaint()
    })
    expect(document.querySelector('#queued .icb')!.getAttribute('aria-label')).toBe('编辑')
    expect(go().getAttribute('aria-label')).toBe('停止')
    expect(document.querySelector('.turnlive')!.getAttribute('aria-label')).toContain('进行中')

    lang = 'en'
    /* What a language flip asks for (state/lang/effects.ts): the same paints
       again, no reload. */
    act(() => {
      store.drawQueue()
      store.drawSlash('/')
      store.drawTurnLive()
      store.goPaint()
    })
    expect(document.querySelector('#queued .icb')!.getAttribute('aria-label')).toBe('Edit')
    expect(document.querySelector('#slashList .d')!.textContent).toBe('help for gui.clear')
    expect(go().getAttribute('aria-label')).toBe('Stop')
    expect(document.querySelector('.turnlive')!.getAttribute('aria-label')).toContain('running')
    turn.dispatch({ type: 'idle' })
    act(() => { store.goPaint() })
    expect(go().getAttribute('aria-label')).toBe('Send')
  })
})
