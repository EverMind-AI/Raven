// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetTranslator, setTranslator } from '../../i18n/t'
import { ESC_LABEL, chordLabel } from '../../lib/platform'
import { _resetForTests as sessionReset, setCurrent } from '../../lib/session'
import * as confirmStore from '../../state/confirm'
import * as pageStore from '../../state/page'
import { _resetForTests as draftsReset } from '../../state/sheetDrafts'
import { _resetForTests, add as rackAdd, forget, remove as rackRemove, session, sync } from '../../state/sheetRack'
import { mountPageRoot } from '../../test/pageRoot'
import { _resetForTests as approveReset, closeApproval, open, openApproval } from './approve'

import type { ApprovalHandlers } from './approve'


function wire(): void {
  setTranslator((key) => key)
  vi.spyOn(pageStore, 'show').mockImplementation(() => {})
  vi.spyOn(confirmStore, 'ask').mockImplementation(() => {})
  document.body.innerHTML =
    '<div class="chat"><div class="dock"><div class="sheets" id="sheetRack"></div>'
    + '<div class="dock-in"></div></div></div>'
  /* The sheets render from the page's own root (src/chrome/SheetRack.tsx), so it
     has to be standing before one is raised. */
  unmount = mountPageRoot()
}

let unmount: (() => void) | null = null

const rack = (): HTMLElement => document.getElementById('sheetRack')!
const sheets = (): HTMLElement[] => [...rack().querySelectorAll<HTMLElement>('.csheet')]
const opts = (): HTMLElement[] => [...rack().querySelectorAll<HTMLElement>('.opt')]
/* Capture phase, because that is where the handler listens. */
const key = (k: string, over: Partial<KeyboardEventInit> = {}): void => {
  document.dispatchEvent(new KeyboardEvent('keydown', { key: k, bubbles: true, ...over }))
}
const allowKey = (over: Partial<KeyboardEventInit> = {}): void => key('Enter', { metaKey: true, ...over })
const broaderKey = (): void => key('Enter', { metaKey: true, shiftKey: true })

const outlineSummary = (open: boolean): { root: HTMLElement; target: HTMLElement } => {
  const details = document.createElement('details')
  details.className = 'workspace-md-menu'
  if (open) {
    details.open = true
    details.setAttribute('open', '')
  }
  const summary = document.createElement('summary')
  details.appendChild(summary)
  return { root: details, target: summary }
}

const selfAnsweredLayer = (className: string): { root: HTMLElement; target: HTMLElement } => {
  if (className === 'workspace-md-menu') return outlineSummary(true)
  const layer = document.createElement('div')
  layer.className = className
  layer.tabIndex = 0
  return { root: layer, target: layer }
}

beforeEach(() => {
  sessionReset()
  setCurrent('a')
  _resetForTests()
  draftsReset()
  wire()
})

afterEach(() => {
  if (unmount) unmount()
  unmount = null
  approveReset()
  sessionReset()
  resetTranslator()
  document.body.innerHTML = ''
})

describe('the approval sheet', () => {
  it('raises one sheet in the asking conversation, quoting the request', () => {
    open('rm -rf build/')
    expect(sheets().length).toBe(1)
    expect(rack().querySelector('.what')!.textContent).toBe('rm -rf build/')
    expect(sheets()[0]!.dataset.sess).toBe(session())
  })

  it('marks itself as asking, so whatever else is docked can step aside', () => {
    /* The reader cannot get on until they answer this, and the rack is shared --
       a running graph is tall enough to push the question below the fold. The
       sweeps read the mark to know what they may replace. */
    open('rm -rf build/')

    expect(sheets()[0]!.dataset.asks).toBe('1')
  })

  /* Which conversation asked is the caller's to say, because it is not always
     the one on screen: a turn the reader stepped away from can block on an
     approval at any moment. Filed under the open conversation instead, the
     question docks over a conversation it has nothing to do with -- and the one
     that asked shows nothing pending while its turn stays paused on the server
     waiting for the answer. */
  it('files the request under the conversation named by the caller', () => {
    setCurrent('b')
    open('rm -rf build/', () => {}, () => {}, 'a')

    /* Nothing over the composer the reader is actually looking at. */
    expect(sheets().length).toBe(0)

    setCurrent('a')
    sync()
    expect(sheets().length).toBe(1)
    expect(sheets()[0]!.dataset.sess).toBe('a')
    expect(rack().querySelector('.what')!.textContent).toBe('rm -rf build/')
  })

  it('docks where the reader is when the caller names no conversation', () => {
    setCurrent('b')
    open('rm -rf build/')
    expect(sheets()[0]!.dataset.sess).toBe('b')
  })

  /* The named conversation has to reach every scoped call, not just the filing:
     a request for A while B is on screen must not withdraw B's pending question,
     and must not be answerable off the keyboard of the reader looking at B. */
  it('scopes replacement and the keyboard to the conversation that asked', () => {
    const said: string[] = []
    setCurrent('b')
    open('B asks', () => said.push('B-allow'), () => said.push('B-deny'))
    open('A asks', () => said.push('A-allow'), () => said.push('A-deny'), 'a')

    /* B's question is untouched, and it is still B's that answers here. */
    expect(sheets().length).toBe(1)
    expect(rack().querySelector('.what')!.textContent).toBe('B asks')
    allowKey()
    expect(said).toEqual(['B-allow'])

    setCurrent('a')
    sync()
    expect(rack().querySelector('.what')!.textContent).toBe('A asks')
    allowKey()
    expect(said).toEqual(['B-allow', 'A-allow'])
  })

  /* The same scoping, in the order that catches the withdrawal handle rather
     than the filing: the away request is registered FIRST, so a subsequent
     request in the open conversation is what would reach for it. Registered
     under the open conversation instead, this is a silent withdrawal -- no
     callback runs, the sheet is gone, and A's turn waits on the server for an
     answer no UI can give any more. */
  it('registers the withdrawal handle under the conversation that asked', () => {
    const said: string[] = []
    setCurrent('b')
    open('A asks', () => said.push('A-allow'), () => said.push('A-deny'), 'a')
    open('B asks', () => said.push('B-allow'), () => said.push('B-deny'))

    setCurrent('a')
    sync()
    expect(sheets().length).toBe(1)
    expect(rack().querySelector('.what')!.textContent).toBe('A asks')
    expect(said).toEqual([])
    allowKey()
    expect(said).toEqual(['A-allow'])
  })

  /* The same card as the gate's: deny first, focused and marked, allow last,
     and no corner cross. */
  it('offers deny first and focused, allow last, each with its key', () => {
    open('do it')
    expect(opts().map((b) => b.textContent)).toEqual([`gui.confirm.deny${ESC_LABEL}`, `gui.confirm.allow${chordLabel()}`])
    expect(opts()[0]!.className).toContain('go')
    expect(opts()[1]!.className).not.toContain('go')
    expect(document.activeElement).toBe(opts()[0])
    expect(rack().querySelector('.csheet .ic')).toBeNull()
    expect(rack().querySelector('.cp-acts')!.closest('.body')).toBeNull()
  })

  it('answers allow on the last option and takes the sheet down', () => {
    const said: string[] = []
    open('do it', () => said.push('allow'), () => said.push('deny'))
    opts()[1]!.click()
    expect(said).toEqual(['allow'])
    expect(sheets().length).toBe(0)
  })

  it('answers deny on the first option and consumes Escape before the page sees it', () => {
    const said: string[] = []
    const pageKey = vi.fn()
    document.addEventListener('keydown', pageKey)
    try {
      open('a', () => said.push('allow'), () => said.push('deny'))
      opts()[0]!.click()
      open('b', () => said.push('allow'), () => said.push('deny'))
      key('Escape')
      expect(said).toEqual(['deny', 'deny'])
      expect(pageKey).not.toHaveBeenCalled()
      key('Escape')
      expect(said).toEqual(['deny', 'deny'])
      expect(pageKey).toHaveBeenCalledTimes(1)
    } finally {
      document.removeEventListener('keydown', pageKey)
    }
  })

  it('leaves Escape aimed at a clipped tooltip to the tooltip, not the sheet', () => {
    const said: string[] = []
    open('a', () => said.push('allow'), () => said.push('deny'))
    const tip = document.createElement('div')
    tip.className = 'tipp'
    tip.dataset.on = 'true'
    tip.dataset.scroll = 'true'
    tip.tabIndex = 0
    document.body.appendChild(tip)
    tip.focus()
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    tip.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(false)
    expect(said).toEqual([])
    expect(sheets().length).toBe(1)
    key('Escape')
    expect(said).toEqual(['deny'])
  })

  it.each(['workspace-md-pop', 'workspace-md-menu', 'trajectory-wf-tip'])(
    'leaves Escape aimed at %s to that layer, not the sheet',
    (className) => {
      const said: string[] = []
      open('a', () => said.push('allow'), () => said.push('deny'))
      const { root, target } = selfAnsweredLayer(className)
      document.body.appendChild(root)
      target.focus()
      const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
      target.dispatchEvent(esc)
      expect(esc.defaultPrevented).toBe(false)
      expect(said).toEqual([])
      expect(sheets().length).toBe(1)
      root.remove()
      key('Escape')
      expect(said).toEqual(['deny'])
    },
  )

  it('takes Escape from a focused closed outline summary as a denial', () => {
    const said: string[] = []
    open('a', () => said.push('allow'), () => said.push('deny'))
    const { root, target } = outlineSummary(false)
    document.body.appendChild(root)
    target.focus()
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    target.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(true)
    expect(said).toEqual(['deny'])
    expect(sheets().length).toBe(0)
    root.remove()
  })

  it('reads Escape and Cmd+Enter as answers, and a digit as nothing', () => {
    const said: string[] = []
    open('a', () => said.push('allow'), () => said.push('deny'))
    key('Escape')
    open('b', () => said.push('allow'), () => said.push('deny'))
    allowKey()
    open('c', () => said.push('allow'), () => said.push('deny'))
    key('1')
    key('2')
    key('Enter')
    expect(said).toEqual(['deny', 'allow'])
    /* Control is the same chord off a Mac. */
    key('Enter', { ctrlKey: true })
    expect(said).toEqual(['deny', 'allow', 'allow'])
  })

  /* The turn is blocked on one answer, so a second one must not arrive -- from
     any door. Clicking allow and then pressing Escape used to be reachable in
     the gap before the sheet left the DOM. */
  it('answers once, whichever door is used twice', () => {
    const said: string[] = []
    open('a', () => said.push('allow'), () => said.push('deny'))
    const deny = opts()[0]!
    const allow = opts()[1]!
    allow.click()
    deny.click()
    key('Escape')
    allowKey()
    expect(said).toEqual(['allow'])
  })

  /* A sheet parked with another conversation still has its document handler.
     Answering from the keyboard while looking at a different conversation would
     reply on behalf of a turn the reader is not watching. */
  it('ignores the keyboard while its conversation is not the open one', () => {
    const said: string[] = []
    open('a', () => said.push('allow'), () => said.push('deny'))
    setCurrent('b')
    sync()
    allowKey()
    key('Escape')
    expect(said).toEqual([])
    /* And it is still answerable when the reader comes back. */
    setCurrent('a')
    sync()
    allowKey()
    expect(said).toEqual(['allow'])
  })

  it('leaves an input method alone mid-composition', () => {
    const said: string[] = []
    open('a', () => said.push('allow'), () => said.push('deny'))
    allowKey({ isComposing: true })
    key('Escape', { keyCode: 229 })
    expect(said).toEqual([])
    allowKey()
    expect(said).toEqual(['allow'])
  })

  /* The withdrawal that makes replacement clean is scoped to one conversation,
     because the rack is. A single page-wide slot took down another
     conversation's pending question with neither callback run -- and that turn
     is still paused on the server, with no UI left that could answer it. The
     reader's only clue would be a conversation that never finishes. */
  it("leaves another conversation's pending question alone", () => {
    const said: string[] = []
    open('A asks', () => said.push('A-allow'), () => said.push('A-deny'))
    setCurrent('b')
    sync()
    open('B asks', () => said.push('B-allow'), () => said.push('B-deny'))
    expect(rack().querySelector('.what')!.textContent).toBe('B asks')

    setCurrent('a')
    sync()
    expect(sheets().length).toBe(1)
    expect(rack().querySelector('.what')!.textContent).toBe('A asks')
    /* Still answerable, and answering it answers A. */
    expect(said).toEqual([])
    allowKey()
    expect(said).toEqual(['A-allow'])
  })

  it('replaces the pending question rather than stacking a second', () => {
    open('first')
    open('second')
    expect(sheets().length).toBe(1)
    expect(rack().querySelector('.what')!.textContent).toBe('second')
  })

  /* close() is for a question that stopped mattering -- a cancelled turn -- so
     it must not answer on the reader's behalf. */
  it('closes without answering when the caller withdraws it', () => {
    const said: string[] = []
    const a = open('a', () => said.push('allow'), () => said.push('deny'))
    a.close()
    expect(sheets().length).toBe(0)
    expect(said).toEqual([])
    /* And the withdrawn sheet's handler is gone with it. */
    allowKey()
    expect(said).toEqual([])
  })

  /* The one property with no behavioural signature, so it is pinned where it is
     observable: at the registration boundary. A leaked handler cannot produce a
     wrong answer -- the `answered` latch and the `isConnected` check each block
     it on their own -- which is exactly why removing the removeEventListener
     leaves every other case in this file green. What it produces is one document
     listener per approval, for the life of the page, on a screen whose whole job
     is to keep asking.

     Three exits, and they are the three that end in `close`. There is a fourth
     that does not: `sheets.forget(key)`, which a deleted conversation triggers,
     takes the element out of the bucket and the DOM without asking this module,
     so `answered` stays false and the handler stays registered. It is inert --
     the `isConnected` check sees a detached sheet -- but it is retention, and the
     door it needs is a teardown the rack invokes on removal rather than
     bookkeeping kept out here. Named rather than asserted, because the fix is a
     change to the rack. */
  it('unregisters its key handler on every exit, the one the rack owns included', () => {
    type Listener = EventListenerOrEventListenerObject
    const live = new Set<Listener>()
    const realAdd = document.addEventListener.bind(document)
    const realRemove = document.removeEventListener.bind(document)
    const spy = (keep: (fn: Listener) => void, pass: typeof realAdd) =>
      ((type: string, fn: Listener, opts?: boolean | object) => {
        if (type === 'keydown') keep(fn)
        pass(type as 'keydown', fn as EventListener, opts as boolean)
      }) as typeof document.addEventListener
    document.addEventListener = spy((fn) => live.add(fn), realAdd)
    document.removeEventListener = spy((fn) => live.delete(fn), realRemove)
    try {
      open('answered', () => {}, () => {})
      expect(live.size).toBe(1)
      opts()[0]!.click()
      expect(live.size).toBe(0)

      const withdrawn = open('withdrawn', () => {}, () => {})
      expect(live.size).toBe(1)
      withdrawn.close()
      expect(live.size).toBe(0)

      /* And the one a new request replaced, which leaves through dropClass
         rather than through either door. */
      open('replaced', () => {}, () => {})
      open('replacing', () => {}, () => {})
      expect(live.size).toBe(1)

      /* The exit this module is not told about: the conversation is deleted
         while its question is still on screen. `forget` removes the sheet
         straight from the rack, so nothing here runs unless the rack runs it --
         which is the whole reason the takedown is registered there. */
      forget(session())
      expect(live.size).toBe(0)
    } finally {
      document.addEventListener = realAdd
      document.removeEventListener = realRemove
    }
  })

  /* Deleting the conversation is not answering the question: neither callback
     may run, and nothing may be left listening on behalf of a conversation that
     no longer exists. */
  it('takes a pending question down with its conversation, answering neither way', () => {
    const said: string[] = []
    open('mid-question', () => said.push('allow'), () => said.push('deny'))
    expect(sheets().length).toBe(1)
    forget('a')
    expect(sheets().length).toBe(0)
    expect(said).toEqual([])
    /* And the keyboard is no longer answering for it. */
    allowKey()
    expect(said).toEqual([])
  })

  /* The teardown ends in this module's own close, which calls back into the
     rack's remove. Whatever order those two do their work in, one pass has to
     be the end of it. */
  it('takes a sheet down once, though its takedown re-enters the rack', () => {
    let ran = 0
    const a = open('once', () => { ran += 1 }, () => { ran += 1 })
    a.close()
    a.close()
    expect(ran).toBe(0)
    expect(sheets().length).toBe(0)
  })

  it('names itself for a screen reader and takes the focus', () => {
    open('a')
    const sheet = sheets()[0]!
    expect(sheet.getAttribute('role')).toBe('dialog')
    expect(sheet.getAttribute('aria-modal')).toBe('true')
    expect(sheet.getAttribute('aria-label')).toBe('gui.confirm.title')
    expect(document.activeElement).toBe(opts()[0])
  })
})

describe('the permission approval sheet', () => {
  const base = {
    approvalId: 'ap-1', command: 'rm file.txt', description: 'Delete files',
    kind: 'shell.exec', family: 'delete_command', origin: { kind: 'user', name: '' },
    evidence: { command: 'rm file.txt', cwd: '/w' },
  }
  const suggested = {
    ...base, approvalId: 'ap-s', command: 'git push origin HEAD', family: 'publish_command', suggestedPattern: 'git push *',
    evidence: { command: 'git push origin HEAD', cwd: '/w' },
  }
  /* One sheet per request id, so a case that opens several gives each its own. */
  let n = 0
  const fresh = <T extends { approvalId: string }>(req: T): T => ({ ...req, approvalId: `${req.approvalId}-${++n}` })
  const sheets = () => [...document.querySelectorAll<HTMLElement>('.csheet')]
  const opts = () => [...document.querySelectorAll<HTMLButtonElement>('.csheet .opt')]
  const landed = () => document.querySelector<HTMLElement>('.cp-land')
  const said: Array<[string, string, string | undefined]> = []
  const handlers = (more: Partial<ApprovalHandlers> = {}): ApprovalHandlers => ({
    onChoice: (c, f, p) => { said.push([c, f, p]) },
    ...more,
  })
  const tick = () => new Promise((r) => setTimeout(r, 0))

  beforeEach(() => { said.length = 0 })

  /* A connection the sandbox refused while a command ran: asked about after the
     fact, by the address and the program, with the command that met it. */
  const net = {
    ...base, approvalId: 'ap-net', command: '/usr/bin/curl -> example.com:443; /usr/bin/git -> github.com:22',
    kind: 'sandbox.network', family: '',
    evidence: {
      targets: [
        { binary: '/usr/bin/curl', host: 'example.com', port: 443, reason: 'transparent_tcp_policy_denied' },
        { binary: '/usr/bin/git', host: 'github.com', port: 22, reason: 'transparent_tcp_policy_denied' },
      ],
      command: 'curl https://example.com && git fetch',
    } as Record<string, unknown>,
  }
  const oneTarget = {
    ...net, approvalId: 'ap-net1',
    evidence: { targets: [(net.evidence.targets as unknown[])[0]], command: 'curl https://example.com' },
  }

  it('lists every blocked connection and the command that met them', () => {
    openApproval(fresh(net), handlers())
    expect(document.querySelector('.csheet .q')!.textContent).toBe('gui.confirm.title.sandbox_network_many')
    expect(document.querySelector('.cp-why')!.textContent).toBe('gui.confirm.why.sandbox_network_many')
    expect([...document.querySelectorAll('.csheet .cp-ev-path')].map((el) => el.textContent)).toEqual(
      ['/usr/bin/curl -> example.com:443', '/usr/bin/git -> github.com:22'])
    expect(document.querySelector('.csheet .what .cp-ev-cmd')!.textContent).toBe('curl https://example.com && git fetch')
  })

  it('asks about a single blocked connection by its address', () => {
    setTranslator((k, vars) => (k === 'gui.confirm.title.sandbox_network' ? `reach ${String(vars?.target)}?` : k))
    openApproval(fresh(oneTarget), handlers())
    expect(document.querySelector('.csheet .q')!.textContent).toBe('reach example.com:443?')
  })

  it('offers the session as the broader grant of a blocked connection, and no rule to save', () => {
    openApproval(fresh(net), handlers())
    expect(opts().map((b) => b.textContent)).toEqual(
      [`gui.confirm.deny${ESC_LABEL}`, `gui.confirm.allow_session${chordLabel(true)}`, `gui.confirm.allow${chordLabel()}`])
    expect(rack().querySelector('.cp-rule')).toBeNull()
  })

  /* An answer here that lasts beyond the refused sandbox can also open the
     sandbox every conversation shares, so the card explains what such an
     answer reaches whenever the evidence marks the request as reaching it;
     without that mark it says nothing. */
  it('shows the shared-sandbox note only when the request reaches the shared sandbox', () => {
    openApproval(fresh({ ...net, evidence: { ...net.evidence, shared: true } }), handlers())
    expect(document.querySelector('.csheet .cp-ev-note')!.textContent).toBe('gui.confirm.ev.net_shared')
    sheets().forEach((el) => el.remove())
    openApproval(fresh(net), handlers())
    expect(document.querySelector('.csheet .cp-ev-note')).toBeNull()
  })

  it('words the question by the family and quotes the command as the evidence', () => {
    openApproval(base, handlers())
    expect(sheets()[0]!.getAttribute('aria-label')).toBe('gui.confirm.title.delete_command')
    expect(document.querySelector('.csheet .q')!.textContent).toBe('gui.confirm.title.delete_command')
    expect(document.querySelector('.cp-why')!.textContent).toBe('gui.confirm.why.delete_command')
    expect(document.querySelector('.csheet .what')!.textContent).toBe('rm file.txt')
    expect(sheets()[0]!.dataset.asks).toBe('1')
  })

  it('offers deny first and focused, allow once last, and one broader grant between them', () => {
    /* No rule can be written for this one, so the middle answer is the grant
       that lasts as long as the conversation -- the only thing that stops the
       same question repeating through a task. */
    openApproval(base, handlers())
    expect(opts().map((b) => b.textContent)).toEqual(
      [`gui.confirm.deny${ESC_LABEL}`, `gui.confirm.allow_session${chordLabel(true)}`, `gui.confirm.allow${chordLabel()}`])
    expect(opts()[0]!.className).toContain('go')
    expect(document.activeElement).toBe(opts()[0])

    /* A rule can be written for this one, and it takes that middle slot rather
       than adding a fourth answer beside it. */
    openApproval(suggested, handlers())
    expect(opts().map((b) => b.textContent)).toEqual(
      [`gui.confirm.deny${ESC_LABEL}`, `gui.confirm.always${chordLabel(true)}`, `gui.confirm.allow${chordLabel()}`])
  })

  /* The broader grant's button is one word, so the rule it would save is said
     on its own line before it is pressed -- with the pattern set as code, in
     the place the catalogue's sentence puts it. */
  it('names the rule a saved grant writes on a line of its own', () => {
    setTranslator((k, vars) => (k === 'gui.confirm.always_rule' ? `saves ${String(vars?.pattern)} everywhere` : k))
    openApproval(suggested, handlers())
    const rule = rack().querySelector('.cp-rule')!
    expect(rule.textContent).toBe('saves git push * everywhere')
    expect(rule.querySelector('code')!.textContent).toBe('git push *')
    expect(opts()[1]!.firstElementChild!.textContent).toBe('gui.confirm.always')
  })

  /* Refusing is the Deny button and Esc; a cross in the corner read as "not
     now" rather than as the refusal it sends. */
  it('draws no close cross, the refusal being on the foot', () => {
    openApproval(base, handlers())
    expect(rack().querySelector('.csheet .ic')).toBeNull()
    expect(rack().querySelector('.hd .q')!.textContent).toBe('gui.confirm.title.delete_command')
  })

  /* The body scrolls when the text runs long; the answers are its sibling, so
     no amount of text can push them out of the card (the layout half is
     scripts/gates/approval-card-css.test.mjs). */
  it('keeps the answers outside the part that scrolls', () => {
    openApproval(suggested, handlers())
    const acts = rack().querySelector('.cp-acts')!
    expect(acts.closest('.body')).toBeNull()
    expect(acts.parentElement!.classList.contains('csheet')).toBe(true)
  })

  it('says no rule when the grant saves none', () => {
    openApproval(base, handlers())
    expect(rack().querySelector('.cp-rule')).toBeNull()
  })

  it('sends the session grant the engine knows by name', () => {
    openApproval(base, handlers())
    opts()[1]!.click()
    expect(said).toEqual([['allow_session', '', undefined]])
  })

  /* The gate grants no session key for a change to Raven's own configuration,
     so a "for this conversation" answer would promise to stop asking and then
     ask again. The card shows the change itself, not the tool's arguments. */
  it('asks about a configuration change once, as the old and new value', () => {
    const cfg = {
      ...base, approvalId: 'ap-cfg', command: "raven_config action='set'", kind: 'config.change', family: '',
      evidence: { action: 'set', setting: 'tools.exec.timeout', was: '60', value: '300', effect: 'next_turn' },
    }
    openApproval(cfg, handlers())
    expect(opts().map((b) => b.textContent)).toEqual([`gui.confirm.deny${ESC_LABEL}`, `gui.confirm.allow${chordLabel()}`])
    broaderKey()
    expect(said).toEqual([])
    expect(document.querySelector('.cp-why')!.textContent).toBe('gui.confirm.why.config_change')
    expect(document.querySelector('.cp-ev-path')!.textContent).toBe('tools.exec.timeout')
    expect(document.querySelector('.cp-del')!.textContent).toBe('- 60\n')
    expect(document.querySelector('.cp-add')!.textContent).toBe('+ 300')
    expect(document.querySelector('.cp-cfg-note')!.textContent).toBe('gui.confirm.cfg.effect.next_turn')
    expect(document.querySelector('.cp-cfg-warn')).toBeNull()
    opts()[1]!.click()
    expect(said).toEqual([['allow', '', undefined]])

    openApproval(fresh({ ...cfg, evidence: { action: 'set', setting: 'x', was: '60', was_default: true, value: '1' } }), handlers())
    expect(document.querySelector('.cp-del')!.textContent).toBe('- 60 gui.confirm.cfg.reset\n')

    openApproval(fresh({ ...cfg, evidence: { action: 'restart', target: 'reload' } }), handlers())
    expect(document.querySelector('.cp-ev')!.textContent).toContain('gui.confirm.cfg.reload')
    openApproval(fresh({ ...cfg, evidence: { action: 'restart', target: 'restart' } }), handlers())
    expect(document.querySelector('.cp-ev')!.textContent).toContain('gui.confirm.cfg.restart')

    openApproval(fresh({ ...cfg, evidence: { action: 'unset', setting: 'x', was: '1', sensitive: 'loosens' } }), handlers())
    expect(document.querySelector('.cp-add')!.textContent).toBe('+ gui.confirm.cfg.reset')
    expect(document.querySelector('.cp-cfg-warn')!.textContent).toBe('gui.confirm.cfg.sensitive')

    setTranslator((k, vars) => (vars ? `${k}(${Object.values(vars).join(',')})` : k))
    openApproval(fresh({ ...cfg, evidence: { action: 'set', setting: 'x', value: '1', sensitive: 'loosens', sensitive_key: 'permissions.mode' } }), handlers())
    expect(document.querySelector('.cp-cfg-warn')!.textContent).toBe('gui.confirm.cfg.sensitive(gui.confirm.cfg.why.permissions.mode)')
    setTranslator((key) => key)

    openApproval(fresh({ ...cfg, evidence: { action: 'test', setting: 'subagents.Raven-Research', change: 'Run it' } }), handlers())
    expect(document.querySelector('.cp-ev')!.textContent).toBe('gui.confirm.cfg.test')

    /* An unset that is a choice says which one, on both sides of the diff. */
    openApproval(fresh({ ...cfg, evidence: { action: 'unset', setting: 'm', was: 'a/b', unset_to: 'main_model' } }), handlers())
    expect(document.querySelector('.cp-add')!.textContent).toBe('+ gui.confirm.cfg.unset_to.main_model')
    openApproval(fresh({ ...cfg, evidence: { action: 'set', setting: 'm', value: 'a/b', was_unset: true, unset_to: 'main_model' } }), handlers())
    expect(document.querySelector('.cp-del')!.textContent).toBe('- gui.confirm.cfg.unset_to.main_model\n')
  })

  /* Seen live: connecting Pi on Raven's openrouter key showed the whole
     subagents table as the old value, the call's JSON as the new one, and no
     word about the lend. An add says who is connected and on whose key. */
  it('lays out an add as the agents it connects, with the lend and its warning', () => {
    setTranslator((k, vars) => (vars ? `${k}(${Object.values(vars).join(',')})` : k))
    const add = {
      ...base, approvalId: 'ap-add', command: "raven_config action='add'", kind: 'config.change', family: '',
      evidence: {
        action: 'add', setting: 'subagents', change: 'Connect sub-agent: pi',
        agents: [{ preset: 'pi', lend_key: 'openrouter', title: 'Pi' }, { preset: 'codex', model: 'gpt-5' }],
        sensitive: 'billed to that key', sensitive_key: 'subagents.*.lendKeys',
      },
    }
    openApproval(fresh(add), handlers())
    const card = document.querySelector('.csheet .cp-ev')!
    expect(card.querySelector('.cp-diff')).toBeNull()
    expect(card.textContent).toContain('gui.confirm.cfg.add_lend(Pi,openrouter)')
    expect(card.textContent).toContain('gui.confirm.cfg.add(codex)')
    expect(card.querySelector('.cp-cfg-note')!.textContent).toBe('gui.confirm.cfg.add_model(gpt-5)')
    expect(card.querySelector('.cp-cfg-warn')!.textContent).toBe('gui.confirm.cfg.sensitive(gui.confirm.cfg.why.subagents.*.lendKeys)')
  })

  /* Seen live: asked to switch the search vendor and set its key, the agent
     changed the vendor, then told the reader to go to Settings for the key.
     One card now carries both; the key itself is typed on the credential card
     that follows the allow (features/composer/credential.ts), never here. */
  it('lays out every change of a batch, and says where each key is entered', async () => {
    const batch = {
      ...base, approvalId: 'ap-key', command: "raven_config action='set'", kind: 'config.change', family: '',
      evidence: {
        action: 'set',
        changes: [
          { action: 'set', setting: 'tools.web.search.provider', was: 'serper', was_default: true, value: 'tavily', effect: 'next_turn' },
          { action: 'set', setting: 'tools.web.providers.tavily.apiKey', secret: true, was: 'not set', enterable: true },
          { action: 'set', setting: 'tools.media.speech.apiKey', secret: true, was: 'set' },
        ],
      },
    }
    openApproval(fresh(batch), handlers())
    const paths = [...document.querySelectorAll('.csheet .cp-ev-path')].map((el) => el.textContent)
    expect(paths).toEqual(['tools.web.search.provider', 'tools.web.providers.tavily.apiKey', 'tools.media.speech.apiKey'])
    expect(document.querySelector('.csheet input')).toBeNull()
    const text = document.querySelector('.csheet')!.textContent
    expect(text).toContain('gui.confirm.cfg.key_field')
    expect(text).toContain('gui.confirm.cfg.key_no_field')
    expect(text).toContain('gui.confirm.cfg.key_is_set')
    opts()[1]!.click()
    await tick()
    expect(said).toEqual([['allow', '', undefined]])
  })

  /* The one sweep that could still strand a turn. A confirm request arriving on
     the same conversation used to take the gate's pending ask down with it, and
     nothing under that ask retires it but an answer: the call would then wait
     for the day-long floor. Confirm and clarify both have deadlines of their
     own, so sparing this one costs nothing and losing it costs the turn. */
  it('is left standing when a confirm request arrives on the same conversation', () => {
    const said: string[] = []
    openApproval(base, handlers({ onChoice: (c) => { said.push(c) } }))
    expect(sheets().length).toBe(1)

    open('rm -rf build/', () => said.push('confirm-yes'), () => said.push('confirm-no'))
    expect(sheets().length).toBe(2)
    /* And it is still the one that can be answered. */
    const gate = sheets().find((el) => el.dataset.noDeadline === '1')!
    expect(gate).toBeTruthy()
    expect(gate.querySelector('.opt')).toBeTruthy()
  })

  /* The landed sheet after a refusal carries a field. A reader typing into it
     for longer than the linger would have watched it vanish mid-sentence, with
     nothing sent and the words gone. */
  /* The gate cuts an oversized account down to what a person reads
     (PermissionGate._clamped) and marks it. Rendering the clipped value without
     the mark is the one thing the cap must not cause: the reader would answer
     about a change they can only see part of, with nothing saying so. */
  it('says so in every layout when the engine shortened the evidence', () => {
    const cases = [
      { kind: 'file.write', evidence: { path: '/w/big.py', created: false, diff: '-a\n+b', truncated: true } },
      { kind: 'mcp.call', evidence: { server: 's', tool: 't', input: 'x'.repeat(40), truncated: true } },
      { kind: 'shell.exec', evidence: { command: 'rm -rf x', cwd: '/w', truncated: true } },
      { kind: 'unknown', evidence: { input: 'y'.repeat(40), truncated: true } },
      { kind: 'config.change', evidence: { action: 'set', setting: 'a.b', value: 'z'.repeat(40), truncated: true } },
    ]
    for (const c of cases) {
      openApproval(fresh({ ...base, ...c, family: '' }), handlers())
      const mark = document.querySelector('.cp-ev-cut')
      expect(mark?.textContent, c.kind).toBe('gui.confirm.ev.cut')
      /* Outside the box that scrolls. Inside it, the mark sits at the end of
         however much evidence there is -- and the reader who never scrolls,
         who is the one it exists for, never reaches it. */
      expect(mark!.closest('.cp-ev'), c.kind).toBeNull()
      expect(mark!.closest('.what'), c.kind).toBeNull()
    }
    /* And stays quiet when nothing was cut. */
    openApproval(fresh({ ...base, kind: 'file.write', family: '', evidence: { path: '/w/a.py', diff: '-a\n+b' } }), handlers())
    expect(document.querySelector('.cp-ev-cut')).toBeNull()
  })

  it('lays out a write as its path and diff, an MCP call as its tool and input, the rest as arguments', () => {
    const diff = '--- a\n+++ b\n@@ -1 +1 @@\n-x = 1\n+x = 2'
    openApproval(fresh({ ...base, kind: 'file.write', family: '', evidence: { path: '/w/a.py', created: false, diff } }), handlers())
    expect(document.querySelector('.csheet .q')!.textContent).toBe('gui.confirm.title.file_write')
    expect(document.querySelector('.cp-ev-path')!.textContent).toBe('/w/a.py')
    expect([...document.querySelectorAll('.cp-diff .cp-add')].map((e) => e.textContent!.trim())).toEqual(['+x = 2'])
    expect([...document.querySelectorAll('.cp-diff .cp-del')].map((e) => e.textContent!.trim())).toEqual(['-x = 1'])
    /* The file header repeats the path line; the room goes to the change. */
    expect(document.querySelector('.cp-diff')!.textContent).not.toContain('--- a')

    openApproval(fresh({ ...base, kind: 'file.write', family: '', evidence: { path: '/w/new.py', created: true } }), handlers())
    expect(document.querySelector('.cp-ev-path')!.textContent).toBe('/w/new.py · gui.confirm.ev.created')
    expect(document.querySelector('.cp-ev-none')!.textContent).toBe('gui.confirm.ev.nodiff')

    openApproval(fresh({
      ...base, kind: 'mcp.call', family: '',
      evidence: { server: 'notion', tool: 'create_page', input: { title: 'weekly' } },
    }), handlers())
    expect(document.querySelector('.csheet .q')!.textContent).toBe('gui.confirm.title.mcp_call')
    expect(document.querySelector('.cp-ev-path')!.textContent).toBe('notion.create_page')
    expect(document.querySelector('.cp-json')!.textContent).toContain('"title": "weekly"')

    openApproval(fresh({ ...base, kind: 'unknown', family: '', evidence: { input: { n: 3 } } }), handlers())
    expect(document.querySelector('.csheet .q')!.textContent).toBe('gui.confirm.title.unknown')
    expect(document.querySelector('.cp-json')!.textContent).toContain('"n": 3')
  })

  it('names a sub-agent as the one asking, and Raven otherwise', () => {
    setTranslator((key, vars) => `${key}|${String(vars?.who ?? '')}`)
    openApproval(fresh({ ...base, origin: { kind: 'subagent', name: 'raven-code' } }), handlers())
    expect(document.querySelector('.cp-why')!.textContent).toBe('gui.confirm.why.delete_command|raven-code')
    openApproval(fresh(base), handlers())
    expect(document.querySelector('.cp-why')!.textContent).toBe('gui.confirm.why.delete_command|Raven')
  })

  it('answers at once and leaves nothing behind when there is nothing to do', () => {
    openApproval(base, handlers())
    opts()[2]!.click()
    expect(said).toEqual([['allow', '', undefined]])
    /* The sheet going is the receipt. A line that only repeats the press is one
       more thing to read, and the rack is where the reader is trying to work. */
    expect(sheets().length).toBe(0)
    expect(landed()).toBeNull()
  })

  it('leaves nothing behind after a refusal either', () => {
    openApproval(base, handlers())
    opts()[0]!.click()
    expect(said).toEqual([['deny', '', undefined]])
    expect(sheets().length).toBe(0)
  })

  it('sends the suggested rule with a saved grant, and the landed sheet can take it back', async () => {
    /* The undo says only "take back what this answer wrote" -- it carries no
       pattern, because what the answer put on disk is the engine's to know. */
    let undone = 0
    openApproval(suggested, handlers({ onRevoke: async () => { undone += 1; return true } }))
    opts()[1]!.click()
    expect(said).toEqual([['allow_always', '', 'git push *']])
    expect(landed()!.querySelector('.cp-land-text')!.textContent).toBe('gui.confirm.land.always')

    landed()!.querySelector<HTMLButtonElement>('.cp-undo')!.click()
    await tick()
    expect(undone).toBe(1)
    expect(landed()!.textContent).toBe('gui.confirm.land.revoked')
    expect(landed()!.querySelector('.cp-undo')).toBeNull()
  })

  it('says so when the rule could not be taken back', async () => {
    openApproval(fresh(suggested), handlers({ onRevoke: async () => false }))
    opts()[1]!.click()
    landed()!.querySelector<HTMLButtonElement>('.cp-undo')!.click()
    await tick()
    expect(landed()!.textContent).toBe('gui.confirm.land.revoke_failed')
  })

  it('reads Escape, Cmd+Enter and Shift+Cmd+Enter, deny being the default', () => {
    openApproval(fresh(suggested), handlers())
    key('Escape')
    openApproval(fresh(suggested), handlers())
    allowKey()
    openApproval(fresh(suggested), handlers())
    broaderKey()
    expect(said.map(([c]) => c)).toEqual(['deny', 'allow', 'allow_always'])
    expect(said[2]![2]).toBe('git push *')
  })

  it.each(['input', 'textarea'])('consumes Escape from %s without also reaching the page', (tag) => {
    const pageKey = vi.fn()
    document.addEventListener('keydown', pageKey)
    try {
      openApproval(base, handlers())
      const field = document.createElement(tag)
      rack().appendChild(field)
      field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
      expect(said.map(([choice]) => choice)).toEqual(['deny'])
      expect(sheets()).toHaveLength(0)
      expect(pageKey).not.toHaveBeenCalled()
      key('Escape')
      expect(pageKey).toHaveBeenCalledTimes(1)
    } finally {
      document.removeEventListener('keydown', pageKey)
    }
  })

  it('leaves Escape aimed at a clipped tooltip to the tooltip, not the gate', () => {
    openApproval(base, handlers())
    const tip = document.createElement('div')
    tip.className = 'tipp'
    tip.dataset.on = 'true'
    tip.dataset.scroll = 'true'
    tip.tabIndex = 0
    document.body.appendChild(tip)
    tip.focus()
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    tip.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(false)
    expect(said).toEqual([])
    expect(sheets()).toHaveLength(1)
    key('Escape')
    expect(said.map(([choice]) => choice)).toEqual(['deny'])
  })

  it.each(['workspace-md-pop', 'workspace-md-menu', 'trajectory-wf-tip'])(
    'leaves Escape aimed at %s to that layer, not the gate',
    (className) => {
      openApproval(base, handlers())
      const { root, target } = selfAnsweredLayer(className)
      document.body.appendChild(root)
      target.focus()
      const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
      target.dispatchEvent(esc)
      expect(esc.defaultPrevented).toBe(false)
      expect(said).toEqual([])
      expect(sheets()).toHaveLength(1)
      root.remove()
      key('Escape')
      expect(said.map(([choice]) => choice)).toEqual(['deny'])
    },
  )

  it('takes Escape from a focused closed outline summary as a gate denial', () => {
    openApproval(base, handlers())
    const { root, target } = outlineSummary(false)
    document.body.appendChild(root)
    target.focus()
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    target.dispatchEvent(esc)
    expect(esc.defaultPrevented).toBe(true)
    expect(said.map(([choice]) => choice)).toEqual(['deny'])
    expect(sheets()).toHaveLength(0)
    root.remove()
  })

  /* With no rule to save, the broader grant is the conversation's, and the
     chord follows it rather than doing nothing. */
  it('takes Shift+Cmd+Enter as the conversation grant when there is no rule', () => {
    openApproval(base, handlers())
    broaderKey()
    expect(said.map(([c]) => c)).toEqual(['allow_session'])
  })

  it('answers nothing to a digit or a bare Enter', () => {
    openApproval(base, handlers())
    key('1')
    key('2')
    key('3')
    key('Enter', { altKey: true, metaKey: true })
    expect(said).toEqual([])
    expect(sheets().length).toBe(1)
  })

  it('draws each answer with the key that gives it', () => {
    openApproval(base, handlers())
    expect(opts().map((b) => b.querySelector('kbd')?.textContent))
      .toEqual([ESC_LABEL, chordLabel(true), chordLabel()])
    expect(rack().querySelector('.opt .n')).toBeNull()
  })

  it('answers once, whichever door is used twice', () => {
    openApproval(base, handlers())
    const [deny, , allow] = opts()
    allow!.click()
    deny!.click()
    key('Escape')
    expect(said.map(([c]) => c)).toEqual(['allow'])
  })

  it('ignores the keyboard while its conversation is not the open one', () => {
    openApproval(base, handlers())
    setCurrent('b')
    sync()
    allowKey()
    key('Escape')
    expect(said).toEqual([])
    setCurrent('a')
    sync()
    allowKey()
    expect(said.map(([c]) => c)).toEqual(['allow'])
  })

  it('withdraws silently when the server closes the request, and leaves a landed answer alone', () => {
    openApproval(base, handlers())
    closeApproval('ap-1')
    expect(sheets().length).toBe(0)
    expect(said).toEqual([])

    openApproval(suggested, handlers())
    opts()[1]!.click()
    closeApproval('ap-s')
    expect(landed()).not.toBeNull()
  })

  it('takes a landed sheet down with the next request in the same conversation', () => {
    openApproval(suggested, handlers())
    opts()[1]!.click()
    expect(landed()).not.toBeNull()
    openApproval({ ...base, approvalId: 'ap-2' }, handlers())
    expect(landed()).toBeNull()
    expect(sheets().length).toBe(1)
  })

  it('says so when the engine did not take the answer, where an answer that landed says nothing', async () => {
    openApproval(base, handlers({ onChoice: () => Promise.resolve(false) }))
    opts()[2]!.click()
    /* Nothing yet: as far as the page knows the answer was taken. */
    expect(landed()).toBeNull()
    await tick()
    expect(landed()!.textContent).toBe('gui.confirm.land.unsent')

    openApproval({ ...base, approvalId: 'ap-2' }, handlers({ onChoice: () => Promise.reject(new Error('socket')) }))
    opts()[2]!.click()
    await tick()
    expect(landed()!.textContent).toBe('gui.confirm.land.unsent')
  })

  it('reads no chord pressed in a field, where it is the field\'s -- Escape still refuses', () => {
    const ta = document.createElement('textarea')
    document.body.appendChild(ta)
    openApproval(suggested, handlers())
    ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', metaKey: true, bubbles: true }))
    ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', metaKey: true, shiftKey: true, bubbles: true }))
    expect(said).toEqual([])
    ta.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    expect(said.map(([c]) => c)).toEqual(['deny'])
  })

  it('leaves the keyboard to a sheet docked above it, and takes it back when that one goes', () => {
    openApproval(base, handlers())
    const above = document.createElement('div')
    above.className = 'csheet'
    rackAdd(above, session())
    broaderKey()
    allowKey()
    expect(said).toEqual([])
    rackRemove(above)
    allowKey()
    expect(said.map(([c]) => c)).toEqual(['allow'])
  })

  it('opens one sheet per request, so a replay after a reload does not stack a second', () => {
    openApproval(base, handlers())
    openApproval(base, handlers())
    expect(sheets().length).toBe(1)
    opts()[2]!.click()
    expect(said.map(([c]) => c)).toEqual(['allow'])
  })
})
