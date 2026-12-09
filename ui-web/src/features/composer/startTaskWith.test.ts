// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { setTranslator } from '../../i18n/t'
import * as page from '../../state/page'
import * as settings from '../../state/settings'
import { answerInChat, askInChat, focusChat, startTaskWith } from './startTaskWith'

const PAGES = ['extAgentsPage', 'connectionsPage', 'skillsToolsPage', 'knowledgePage', 'memoryPage', 'tasksBoardPage', 'harnessPage']

/* The page as the two verbs reach it: the field, the draft row's button, the
   shell mark and the sections page.show writes, and the drawer it closes. The
   dialog's close is stubbed -- what it does to the veil and the rail is
   state/settings's own case. */
beforeEach(() => {
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  document.body.innerHTML =
    '<div class="app"></div><button id="newBtn"></button><textarea id="ta"></textarea>'
    + PAGES.map((id) => `<section class="page" id="${id}" data-open="false"><div class="work"></div></section>`).join('')
    + '<aside class="detail" id="detail" data-open="false"></aside>'
  vi.spyOn(settings, 'close').mockImplementation(() => {})
})

afterEach(() => {
  page._resetForTests()
  vi.restoreAllMocks()
})

const ta = (): HTMLTextAreaElement => document.getElementById('ta') as HTMLTextAreaElement

/* What the dock hears: it listens for `input` on the field (mount.tsx). */
const heard = (): string[] => {
  const seen: string[] = []
  ta().addEventListener('input', () => seen.push(ta().value))
  return seen
}

describe('askInChat', () => {
  it('closes the dialog, fills the field, tells the dock, and leaves the cursor on the line after the lead-in', () => {
    const seen = heard()
    askInChat('find me a skill')
    expect(settings.close).toHaveBeenCalledTimes(1)
    expect(ta().value).toBe('find me a skill\n')
    expect(seen).toEqual(['find me a skill\n'])
    expect(document.activeElement).toBe(ta())
    expect([ta().selectionStart, ta().selectionEnd]).toEqual([16, 16])
  })

  it('keeps what was typed, with the sentence after it', () => {
    ta().value = 'half a thought  \n'
    askInChat('find me a skill')
    expect(ta().value).toBe('half a thought\n\nfind me a skill\n')
    expect(ta().selectionStart).toBe(ta().value.length)
  })

  it('does not keep a draft that is only whitespace', () => {
    ta().value = '  \n'
    askInChat('x')
    expect(ta().value).toBe('x\n')
  })

  it('puts a module page away first, and asks nothing of the switch when none covers the chat', () => {
    page.show('extAgentsPage')
    askInChat('x')
    expect(page.get()).toBeNull()
    expect(document.getElementById('extAgentsPage')!.dataset.open).toBe('false')
    const show = vi.spyOn(page, 'show')
    askInChat('y')
    expect(show).not.toHaveBeenCalled()
  })
})

/* A Task Board group's answer draft: the questions with a slot under each,
   and the cursor in the first slot rather than at the end. */
describe('answerInChat', () => {
  it('fills the field with the draft, tells the dock, and puts the cursor where it is told', () => {
    const seen = heard()
    answerInChat('Q1\nA: \nQ2\nA: ', 6)
    expect(settings.close).toHaveBeenCalledTimes(1)
    expect(ta().value).toBe('Q1\nA: \nQ2\nA: ')
    expect(seen).toEqual(['Q1\nA: \nQ2\nA: '])
    expect(document.activeElement).toBe(ta())
    expect([ta().selectionStart, ta().selectionEnd]).toEqual([6, 6])
  })

  it('keeps what was typed, puts the draft after it, and moves the cursor with it', () => {
    ta().value = 'half a thought  \n'
    answerInChat('Q1\nA: ', 6)
    expect(ta().value).toBe('half a thought\n\nQ1\nA: ')
    expect(ta().selectionStart).toBe('half a thought\n\n'.length + 6)
  })

  it('puts a module page away first', () => {
    page.show('tasksBoardPage')
    answerInChat('Q1\nA: ', 6)
    expect(page.get()).toBeNull()
  })
})

describe('startTaskWith', () => {
  it('opens a fresh conversation and fills the field with the translated prompt', () => {
    let clicks = 0
    document.getElementById('newBtn')!.addEventListener('click', () => { clicks += 1 })
    const seen = heard()
    startTaskWith('gui.agent.ask_connect', 'codex', { reason: 'boom' })
    expect(clicks).toBe(1)
    expect(seen).toEqual(['gui.agent.ask_connect {"reason":"boom","name":"codex"}'])
    expect(document.activeElement).toBe(ta())
    expect(settings.close).not.toHaveBeenCalled()
  })
})

describe('focusChat', () => {
  it('puts the reader in the open conversation s composer and leaves what is typed alone', () => {
    ta().value = 'half a thought'

    focusChat()

    expect(document.activeElement).toBe(ta())
    expect(ta().value).toBe('half a thought')
  })
})
