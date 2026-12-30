// @vitest-environment happy-dom
import { act, cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { setTranslator } from '../../i18n/t'
import * as confirmStore from '../../state/confirm'
import * as detail from '../../state/detail'
import * as pageStore from '../../state/page'
import { resetSources, setSources } from '../../state/sources'
import { domSnapshot } from '../../test/domSnapshot'
import { ExtAgentsApp } from './ExtAgentsPage'
import * as machines from './machines'
import * as store from './store'

import type { ExtAgentActArgs, ExtAgentModelChoice, ExtAgentRow, ExtAgentsSource, MachineRow, MachinesSource, PresetChoice, RegisterForm } from './types'

/* React refuses act() outside a test runner it recognizes unless told. */
;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const toastWriter = vi.hoisted(() => ({ items: [] as string[] }))
vi.mock('../../state/toast', () => ({
  show: (text: string) => {
    toastWriter.items.push(text)
  },
}))

/* The host's provider list, which the built-in row's pill picks from. */
const hostModels = vi.hoisted(() => ({
  providers: [] as Array<{ id: string; name: string; models: string[]; configured?: string[]; on: boolean }>,
  loads: 0,
}))
vi.mock('../model/source', () => ({
  defaultProviders: () => hostModels.providers,
  loadDefaultProviders: async () => {
    hostModels.loads += 1
  },
}))

function row(over: Partial<ExtAgentRow> = {}): ExtAgentRow {
  return {
    name: 'claude_code',
    preset: 'claude_code',
    kind: 'acp',
    configured: true,
    enabled: true,
    probe_status: 'ready',
    probe_detail: '',
    has_api_key: false,
    description: 'Claude Code CLI',
    test_running: false,
    last_test_ok: null,
    last_test_at_ms: null,
    last_test_detail: '',
    upgrade_to: null,
    ...over,
  }
}

/* The island runs against the same two seams production wires: a stand-in
   translator on setTranslator (it returns its key, so tests assert catalogue
   keys, not translations) and a fixture source on sources.extAgents. A write
   can be told to refuse, which is how the refusal states are reached. */
/* A registered machine with every field the row carries; the tests override what they read. */
function mrow(over: Partial<MachineRow> = {}): MachineRow {
  return {
    id: 'box',
    name: 'Lab box',
    transport: 'ssh',
    state: 'off',
    detail: '',
    agents: 0,
    node_version: '',
    node_current: false,
    auth: 'key',
    install: { running: false, ok: null, detail: '' },
    paths: [],
    problems: [],
    agents_here: [],
    agents_off_here: [],
    ...over,
  }
}

type MachinesOver = Partial<MachinesSource>

function install(
  rows: ExtAgentRow[],
  over: Partial<ExtAgentsSource> & { refuse?: (op: string) => string | null; machines?: MachineRow[]; machinesOver?: MachinesOver } = {},
) {
  const acts: Array<[string, string, ExtAgentActArgs]> = []
  const loads: boolean[] = []
  const rescans: boolean[] = []
  const refreshes: Array<[string, boolean]> = []
  const { refuse, machines: machineRows = [], machinesOver = {}, ...rest } = over
  /* The machines tab's source: the rows given, every write accepted, and
     what was asked of it, so a test reads the call rather than the paint. */
  const mcalls: Array<[string, unknown[]]> = []
  const machinesSource: MachinesSource = {
    list: async (refresh, id) => {
      mcalls.push(['list', [!!refresh, id]])
      return machineRows.map((r) => ({ ...r }))
    },
    add: async (form) => {
      mcalls.push(['add', [form]])
      return { ok: true, detail: 'reached', reason: '' }
    },
    installNode: async (id, dir) => {
      mcalls.push(['install', [id, dir]])
      return { started: true, detail: 'installing' }
    },
    doctor: async () => {
      mcalls.push(['doctor', []])
      return []
    },
    remove: async (id) => {
      mcalls.push(['remove', [id]])
      return { removed: true, detail: 'removed', agents: [] }
    },
    localKeys: async () => {
      mcalls.push(['localKeys', []])
      return []
    },
    ...machinesOver,
  }
  const source: ExtAgentsSource = {
    load: async (probe, rescan) => {
      loads.push(!!probe)
      rescans.push(!!rescan)
      return rows
    },
    act: async (op, r, args) => {
      acts.push([op, r.name, args || {}])
      const why = refuse ? refuse(op) : null
      if (why) throw { data: { detail: why } }
      /* Both real sources answer with the row as the write left it -- the rpc
         one by reloading the roster, the fixture one by mutating in place. */
      if (op === 'toggle') r.enabled = !!(args as { enabled?: boolean } | undefined)?.enabled
      if (op === 'connect') {
        r.configured = true
        r.enabled = true
      }
      if (op === 'update' && args?.description !== undefined) r.description = args.description
      return rows
    },
    presets: async () => [],
    connectOnMachine: async (choice, machine, remoteCwd) => {
      const name = `${choice.preset}@${machine}`
      acts.push(['connect_on_machine', name, { machine, remote_cwd: remoteCwd }])
      const why = refuse ? refuse('connect_on_machine') : null
      return why ? { refused: why } : { name }
    },
    cancelRun: async (name) => {
      acts.push(['cancel_run', name, {}])
      return true
    },
    refreshMenus: async (r, force) => {
      refreshes.push([r.name, !!force])
      const why = refuse ? refuse('refresh_menus') : null
      if (why) throw { data: { detail: why } }
      return { ok: true, detail: '', models: r.model_choices || [], effortChoices: [] }
    },
    ...rest,
  }
  const toasts: string[] = []
  toastWriter.items = toasts
  const confirms: string[] = []
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  vi.spyOn(pageStore, 'show').mockImplementation(() => {})
  vi.spyOn(confirmStore, 'ask').mockImplementation((title, _b, _l, fn) => {
    confirms.push(title)
    fn()
  })
  setSources({ extAgents: source, machines: machinesSource })
  document.body.innerHTML =
    '<section id="extAgentsPage"><div id="extAgentsBody"></div></section>' +
    '<aside id="detail" data-open="false"><b id="dTitle">—</b><div id="dBody"></div></aside>' +
    '<div id="menu" data-open="false"></div>'
  return { source, acts, loads, rescans, refreshes, toasts, confirms, mcalls }
}

async function mount() {
  const view = render(<ExtAgentsApp />, { container: document.getElementById('extAgentsBody')! })
  await act(async () => {
    store.open()
  })
  return view
}

const rowsOf = (): HTMLElement[] => [...document.querySelectorAll<HTMLElement>('.extAgents-card')]
const rowNamed = (name: string): HTMLElement =>
  rowsOf().find((r) => r.querySelector('.extAgents-t')!.textContent === name)!
const tabs = (): HTMLButtonElement[] => [...document.querySelectorAll<HTMLButtonElement>('.extAgents-tab')]
const tabLabel = (tab: HTMLElement): string => tab.firstChild!.textContent!
const tabLabels = (): string[] => tabs().map(tabLabel)
const tabNamed = (label: string): HTMLButtonElement => tabs().find((b) => tabLabel(b) === label)!
/* The card's corner control, by what it says: an icon button says it in its
   label, a tag in its text. */
const controlOf = (name: string): string | null => {
  const ctl = rowNamed(name).querySelector('.extAgents-ctl')!
  return ctl.querySelector('button')?.getAttribute('aria-label') ?? ctl.textContent
}
const buttonOf = (name: string): HTMLButtonElement | null => rowNamed(name).querySelector('.extAgents-ctl button')
const lineOf = (name: string): string | null => rowNamed(name).querySelector('.extAgents-one')!.textContent
/* The card's footer about the last thing that went wrong: the word and the
   reason. Null when the card carries none; the press is the corner control. */
const footOf = (name: string): { k: string | null; r: string | null } | null => {
  const f = rowNamed(name).querySelector('.extAgents-foot')
  if (!f) return null
  return {
    k: f.querySelector('.extAgents-foot-k')?.textContent ?? null,
    r: f.querySelector('.extAgents-foot-r')?.textContent ?? null,
  }
}
const ledOf = (name: string): string | null => rowNamed(name).querySelector('.extAgents-nm .extAgents-led')?.className ?? null
/* Which tab lists a card, read by pressing each one in turn -- the filter under
   test -- and coming back to All, where every other helper looks. */
const namesIn = async (label: string): Promise<string[]> => {
  await click(tabNamed(label))
  const names = rowsOf().map((r) => r.querySelector('.extAgents-t')!.textContent!)
  await click(tabNamed('gui.filter.all'))
  return names
}
const sectionOf = async (name: string): Promise<string | undefined> => {
  for (const label of ['gui.agent.g_on', 'gui.agent.g_avail', 'gui.agent.g_missing']) {
    if (tabNamed(label) && (await namesIn(label)).includes(name)) return label
  }
  return undefined
}

const sheet = (): HTMLElement | null => document.querySelector('#dBody .extAgents-sheet')
const sheetName = (): string | null => sheet()?.querySelector('h3')?.textContent ?? null
/* An agent's sheet says its state in the strip at the top of its body; a
   machine's sheet keeps the line under its name. */
const sheetStatus = (): string | null => sheet()?.querySelector('.extAgents-say-t b, .extAgents-by')?.textContent ?? null
const sheetWhen = (): string | null => sheet()?.querySelector('.extAgents-say-when')?.textContent ?? null
const sheetOut = (): HTMLButtonElement | null => sheet()?.querySelector<HTMLButtonElement>('.extAgents-out') ?? null
const sheetActs = (): Array<string | null> => [...(sheet()?.querySelectorAll('.extAgents-act button') ?? [])].map((b) => b.textContent)
const sheetTextarea = (): HTMLTextAreaElement | null => sheet()?.querySelector('textarea') ?? null

async function openSheet(name: string): Promise<void> {
  await act(async () => {
    rowNamed(name).click()
  })
}

const click = async (el: Element | null | undefined): Promise<void> => {
  expect(el, 'the control under test').toBeTruthy()
  await act(async () => {
    ;(el as HTMLElement).click()
  })
}

/* Enter on a control, the way a keyboard reaches it: keydown first (which is
   what the row listens for), then the activation the browser derives from it.
   `preventDefault` on the keydown is exactly what suppresses that activation,
   so the order matters and a plain `.click()` would not see the bug. */
const pressEnter = async (el: Element | null | undefined): Promise<void> => {
  expect(el, 'the control under test').toBeTruthy()
  await act(async () => {
    const target = el as HTMLElement
    const ev = new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })
    const prevented = !target.dispatchEvent(ev)
    if (!prevented) target.click()
  })
}

/* React installs its own `value` setter on the element, so assigning `.value`
   and firing `input` leaves its state untouched and the field reverts on the
   next render. The native setter is what React's onChange reads back. */
const typeInto = async (el: Element | null | undefined, text: string): Promise<void> => {
  expect(el, 'the field under test').toBeTruthy()
  const field = el as HTMLInputElement | HTMLTextAreaElement
  const proto = field instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')!.set!
  await act(async () => {
    setter.call(field, text)
    field.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

/* React delegates `onBlur` from the root and listens for `focusout`, not for
   the non-bubbling `blur`. */
const blur = async (el: Element | null | undefined): Promise<void> => {
  expect(el, 'the field under test').toBeTruthy()
  await act(async () => {
    ;(el as HTMLElement).dispatchEvent(new FocusEvent('focusout', { bubbles: true }))
  })
}

afterEach(() => {
  /* The real close path, not the island's closer alone: `sheetDismissed` arms a
     drop keyed on the drawer's generation, and only a close makes the next
     open a new generation. */
  act(() => {
    detail.close()
  })
  cleanup()
  resetSources()
  store._resetForTests()
  machines._resetForTests()
})

describe('the tabs', () => {
  it('files every card under connected, available or not installed, and All lists them in that order', async () => {
    install([
      row({ name: 'Raven', preset: undefined, kind: 'builtin', builtin: true, configured: false, probe_status: 'unknown' }),
      row({ name: 'Raven-Code', preset: undefined, vendored: true, configured: false, enabled: true }),
      row({ name: 'on_one' }),
      row({ name: 'off_one', enabled: false }),
      row({ name: 'hermes', preset: 'hermes', configured: false, enabled: false, probe_status: 'attention' }),
      row({ name: 'codex', preset: 'codex', configured: false, enabled: false, probe_status: 'missing' }),
      row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: false, enabled: false, probe_status: 'missing' }),
      row({ name: 'Raven-PPT', preset: undefined, vendored: true, configured: false, enabled: false, probe_status: 'attention' }),
    ])
    await mount()
    expect(tabLabels()).toEqual(['gui.filter.all', 'gui.agent.g_on', 'gui.agent.g_avail', 'gui.agent.g_missing'])
    expect(await namesIn('gui.agent.g_on')).toEqual(['Raven', 'Raven-Code', 'on_one'])
    /* Raven's own first, then the server's order. An endpoint whose probe says
       unreachable is not something to install; a shipped product is never
       absent, only unready, and both stay connectable. */
    expect(await namesIn('gui.agent.g_avail')).toEqual(['Raven-PPT', 'off_one', 'hermes', 'mirothinker'])
    expect(await namesIn('gui.agent.g_missing')).toEqual(['codex'])
    expect(rowsOf().map((r) => r.querySelector('.extAgents-t')!.textContent)).toEqual([
      'Raven', 'Raven-Code', 'on_one', 'Raven-PPT', 'off_one', 'hermes', 'mirothinker', 'codex',
    ])
    expect(tabs().map((b) => b.querySelector('.extAgents-tn')!.textContent)).toEqual(['8', '3', '4', '1'])
  })

  it('always offers All and Connected, and the other two only with cards in them', async () => {
    install([row({ name: 'codex', preset: 'codex', configured: false, enabled: false, probe_status: 'missing' })])
    await mount()
    expect(tabLabels()).toEqual(['gui.filter.all', 'gui.agent.g_on', 'gui.agent.g_missing'])
    await click(tabNamed('gui.agent.g_on'))
    expect(tabNamed('gui.agent.g_on').querySelector('.extAgents-tn')!.textContent).toBe('0')
    expect(rowsOf()).toEqual([])
    expect(document.querySelector('.extAgents-empty')!.textContent).toBe('gui.agent.none')
  })

  it('keeps an emptied tab in place rather than moving the reader off it', async () => {
    install([row({ name: 'off_one', enabled: false })])
    await mount()
    await click(tabNamed('gui.agent.g_avail'))
    await click(buttonOf('off_one'))
    expect(tabNamed('gui.agent.g_avail').getAttribute('aria-selected')).toBe('true')
    expect(rowsOf()).toEqual([])
    expect(document.querySelector('.extAgents-empty')!.textContent).toBe('gui.agent.none_avail')
    await click(tabNamed('gui.filter.all'))
    expect(tabLabels()).toEqual(['gui.filter.all', 'gui.agent.g_on'])
  })

  it('re-measures availability every time the page opens', async () => {
    const { loads } = install([row()])
    await mount()
    await act(async () => {
      store.open()
    })
    expect(loads).toEqual([true, true])
  })
})

describe('the Mira family card', () => {
  const family = (): HTMLElement | undefined => rowsOf().find((r) => r.querySelector('.extAgents-t')!.textContent === 'gui.agent.fam_mirasim')
  const picks = (): HTMLElement[] => [...document.querySelectorAll<HTMLElement>('.extAgents-pickrow')]
  const pickNamed = (name: string): HTMLElement => picks().find((p) => p.querySelector('.extAgents-picknm')!.textContent === name)!

  /* The preset names the server ships, in the order `presets.py` declares. */
  const members = (): ExtAgentRow[] =>
    ['claude', 'codex', 'kimi', 'antigravity', 'qwen', 'grok', 'dsh', 'pi', 'zcode'].map((id) =>
      row({ name: `${id}-Mira`, preset: `mirasim_${id}`, configured: false, enabled: false, probe_status: 'ready' }),
    )

  /* A member whose handshake offered these choices; every other member as is. */
  const withChoices = (rows: ExtAgentRow[], name: string, choices: ExtAgentModelChoice[]): ExtAgentRow[] =>
    rows.map((m) => (m.name === name ? { ...m, model_source: 'agent' as const, model_choices: choices } : m))
  const CODEX_CHOICES: ExtAgentModelChoice[] = [
    { value: 'gpt-5.5', name: 'GPT-5.5', group: 'OpenAI' },
    { value: 'gpt-6', name: 'GPT-6', group: 'OpenAI' },
  ]

  it('draws one card for nine presets, and says how many it stands for', async () => {
    install(members())
    await mount()
    expect(rowsOf().length).toBe(1)
    expect(family()!.querySelector('.extAgents-ctag')!.textContent).toBe('gui.agent.fam_n {"n":9}')
    expect(family()!.querySelector('.extAgents-one')!.textContent).toBe('gui.agent.fam_mirasim_about')
    /* The count beside the tab is the number of cards the reader can see. */
    expect(tabNamed('gui.filter.all').querySelector('.extAgents-tn')!.textContent).toBe('1')
  })

  it('draws one card per family even when its members split across sections', async () => {
    /* The All tab concatenates the three sections, each folded on its own --
       so a family with at least MIN_FAMILY members in two of them produces two
       cards wearing one key ('mirasim'). React keeps the first and drops the
       second, which here reads as a card that does not respond. Rare in
       practice -- the nine members share one executable, so they are usually
       all present or all absent -- and wrong whenever it happens. */
    /* Two sections, each with MIN_FAMILY folded members: `missing` is decided
       by the probe (the agent is not installed), `avail` by everything else,
       and both hold unconfigured presets. */
    const gone = new Set(['codex-Mira', 'kimi-Mira'])
    const all = members().map((member) =>
      gone.has(member.name) ? { ...member, probe_status: 'missing', probe_missing: 'mirasim' } : member,
    )
    install(all)
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      await mount()
      const cards = rowsOf().filter((c) => c.querySelector('.extAgents-t')!.textContent === 'gui.agent.fam_mirasim')
      expect(cards.length).toBe(2)
      const complaint = errors.mock.calls.map((call) => String(call[0])).find((text) => text.includes('same key'))
      expect(complaint, complaint ?? 'React reported no duplicate key').toBeUndefined()
    } finally {
      errors.mockRestore()
    }
  })

  it('names a refused member instead of offering to connect it from the drawer', async () => {
    /* The same verdict the card carries, for the same reason: the handshake
       already refused this agent for want of a credential, and the fix --
       signing in -- is outside this page, so a press here would spend a launch
       to arrive at the sentence the row already says. A `toggle` from here is
       answered with "no configured sub-agent named ...". */
    const all = members().map((member) =>
      member.name === 'codex-Mira' ? { ...member, needs_auth: true } : member,
    )
    const { acts } = install(all)
    await mount()
    await click(family())
    /* The drawer is a settings-list sheet, which is what page.css sizes to its
       content; it says what it is for on the line under its name. */
    expect(sheet()!.className).toContain('extAgents-sheet-list')
    expect(sheet()!.querySelector('.extAgents-maker')!.textContent).toBe('gui.agent.fam_lead')
    const go = pickNamed('codex-Mira').querySelector<HTMLButtonElement>('.extAgents-pickgo')!
    expect(go.textContent).toBe('gui.agent.unauthorized')
    expect(go.disabled).toBe(true)
    await click(go)
    expect(acts).toEqual([])
    /* Its siblings are unaffected: one refused member does not withhold the
       connect the others are offered. */
    const other = pickNamed('kimi-Mira').querySelector<HTMLButtonElement>('.extAgents-pickgo')!
    expect(other.disabled).toBe(false)
    expect(other.textContent).toBe('gui.agent.connect')
  })

  it('opens installation and recheck for a missing family member', async () => {
    const all = members().map((member) => ({ ...member, probe_status: 'missing', probe_missing: 'mirasim' }))
    const { acts, rescans } = install(all)
    await mount()
    await click(family())
    const member = pickNamed('codex-Mira')
    expect(member.querySelector('.extAgents-pickgo')!.textContent).toBe('gui.agent.go_install')
    expect(member.querySelector('.extAgents-pm')).toBe(null)
    await click(member.querySelector<HTMLElement>('.extAgents-pickgo')!)
    expect(acts).toEqual([])
    expect(document.querySelector('.extAgents-inst a')!.getAttribute('href')).toBe('https://mira.pro/download')
    const recheck = document.querySelector<HTMLButtonElement>('.extAgents-act button')!
    expect(recheck.textContent).toBe('gui.agent.recheck')
    all.forEach((entry) => { entry.probe_status = 'ready' })
    await click(recheck)
    expect(rescans.at(-1)).toBe(true)
    expect(document.querySelector('.extAgents-inst')).toBe(null)
    expect(document.querySelector('.extAgents-act')!.textContent).toContain('gui.agent.connect')
  })

  it('connects the agent picked out of it, and only then draws its card', async () => {
    const { acts } = install(members())
    await mount()
    await click(family())
    expect(picks().map((p) => p.querySelector('.extAgents-picknm')!.textContent)).toEqual([
      'claude-Mira',
      'codex-Mira',
      'kimi-Mira',
      'antigravity-Mira',
      'qwen-Mira',
      'grok-Mira',
      'dsh-Mira',
      'pi-Mira',
      'zcode-Mira',
    ])
    /* Opening the drawer changes nothing on the grid: the card is the only one. */
    expect(rowsOf().map((r) => r.querySelector('.extAgents-t')!.textContent)).not.toContain('codex-Mira')
    await click(pickNamed('codex-Mira').querySelector<HTMLElement>('.extAgents-pickgo')!)
    expect(acts).toEqual([['connect', 'codex-Mira', {}]])
    /* The card appears because the add wrote the row, beside the group card the
       other eight still sit behind -- and it is already a connected one. */
    expect(rowsOf().map((r) => r.querySelector('.extAgents-t')!.textContent)).toContain('codex-Mira')
    expect(family()).toBeTruthy()
    expect(rowNamed('codex-Mira').querySelector('.extAgents-ctl button')).toBe(null)
    /* Done, so the drawer gets out of the way of the card it made. */
    expect(detail.get().open).toBe(false)
  })

  /* A connect runs the agent for up to a minute, and the member is still folded
     into the card behind -- so the row it was asked on is the one place that
     can say so, and the drawer has to stay up until the add lands. */
  it('keeps the drawer up while the connect runs, and the row says it is running', async () => {
    const all = members()
    let land!: () => void
    const held = new Promise<void>((done) => {
      land = done
    })
    install(all, {
      act: async (op, r) => {
        await held
        if (op === 'connect') {
          r.configured = true
          r.enabled = true
        }
        return all
      },
    })
    await mount()
    await click(family())
    await click(pickNamed('codex-Mira').querySelector<HTMLElement>('.extAgents-pickgo')!)
    const go = pickNamed('codex-Mira').querySelector<HTMLButtonElement>('.extAgents-pickgo')!
    expect(detail.get().open).toBe(true)
    expect(go.disabled).toBe(true)
    expect(go.textContent).not.toBe('gui.agent.connect')
    expect(pickNamed('codex-Mira').querySelector<HTMLButtonElement>('.extAgents-pm')!.disabled).toBe(true)
    await act(async () => {
      land()
      await held
    })
    expect(detail.get().open).toBe(false)
    expect(rowNamed('codex-Mira')).toBeTruthy()
  })

  /* The model is the likeliest reason, and the one thing the row can change, so
     the refusal stays where the reader can change it and press again. */
  it('keeps a refused connect on its row, in the open drawer, with the reason', async () => {
    const all = members()
    install(all, {
      act: async (op, r) => {
        if (op === 'connect' && r.name === 'codex-Mira') {
          throw { data: { detail: 'model not served', remedy: { kind: 'model', command: '' } } }
        }
        return all
      },
    })
    await mount()
    await click(family())
    await click(pickNamed('codex-Mira').querySelector<HTMLElement>('.extAgents-pickgo')!)
    expect(detail.get().open).toBe(true)
    const line = pickNamed('codex-Mira').querySelector<HTMLElement>('.extAgents-pickone')!
    expect(line.classList.contains('extAgents-pickone-bad')).toBe(true)
    expect(line.textContent).toBe('gui.agent.st_connect_bad · gui.agent.why_model')
    expect(line.title).toBe('model not served')
    /* Still a member of the card: nothing was written. */
    expect(rowsOf().map((r) => r.querySelector('.extAgents-t')!.textContent)).not.toContain('codex-Mira')
    expect(pickNamed('codex-Mira').querySelector<HTMLButtonElement>('.extAgents-pickgo')!.disabled).toBe(false)
  })

  /* Every write refetches the roster, and a reload must not take a choice the
     reader has made but not yet sent: trying one agent and having it refused is
     exactly when they move on to the one they had already set up. */
  it('keeps the model picked on one row while another row s refusal reloads the roster', async () => {
    const all = withChoices(members(), 'codex-Mira', CODEX_CHOICES)
    const sent: Array<[string, string, ExtAgentActArgs]> = []
    install(all, {
      act: async (op, r, args) => {
        sent.push([op, r.name, args || {}])
        if (op === 'connect' && r.name === 'kimi-Mira') throw { data: { detail: 'not signed in' } }
        if (op === 'connect') {
          r.configured = true
          r.enabled = true
        }
        return all
      },
    })
    await mount()
    await click(family())
    await click(pickNamed('codex-Mira').querySelector<HTMLElement>('.extAgents-pm')!)
    await click([...document.querySelectorAll<HTMLElement>('.model-picker-model')].find((o) => o.textContent === 'GPT-6'))
    await click(pickNamed('kimi-Mira').querySelector<HTMLElement>('.extAgents-pickgo')!)
    expect(pickNamed('kimi-Mira').querySelector('.extAgents-pickone')!.classList.contains('extAgents-pickone-bad')).toBe(true)
    expect(pickNamed('codex-Mira').querySelector('.extAgents-mid')!.textContent).toBe('GPT-6')
    await click(pickNamed('codex-Mira').querySelector<HTMLElement>('.extAgents-pickgo')!)
    expect(sent.at(-1)).toEqual(['connect', 'codex-Mira', { model: 'gpt-6' }])
  })

  /* A menu read is a reader looking, so opening the picker asks again -- and
     the card-corner button asks forcibly. */
  it('re-reads a preset member menu when its picker opens, and on its button', async () => {
    const calls: Array<[string, boolean]> = []
    const all = withChoices(members(), 'codex-Mira', CODEX_CHOICES)
    install(all, {
      refreshMenus: async (r, force) => {
        calls.push([r.name, !!force])
        return {
          ok: true,
          detail: '',
          models: [...CODEX_CHOICES, { value: 'profile:x', name: 'deepseek-flash', group: 'Own key' }],
          effortChoices: [],
        }
      },
    })
    await mount()
    await click(family())
    const row = (): HTMLElement => pickNamed('codex-Mira')

    await click(row().querySelector<HTMLElement>('.extAgents-pm')!)
    await act(async () => {})

    expect(calls).toEqual([['codex-Mira', false]])
    expect(document.querySelector('.model-picker')!.textContent).toContain('Own key')

    await click(row().querySelector<HTMLElement>('.extAgents-mrf')!)
    await act(async () => {})

    expect(calls).toEqual([['codex-Mira', false], ['codex-Mira', true]])
  })

  /* The same for a model picker the reader has open: a reload -- any write's
     refetch, or the poll while some agent builds -- does not shut it under the
     cursor. */
  it('keeps a model picker open across a reload', async () => {
    install(withChoices(members(), 'codex-Mira', CODEX_CHOICES))
    await mount()
    await click(family())
    await click(pickNamed('codex-Mira').querySelector<HTMLElement>('.extAgents-pm')!)
    expect(document.querySelector('.model-picker')).toBeTruthy()
    await act(async () => {
      store.open()
    })
    expect(document.querySelector('.model-picker')).toBeTruthy()
  })

  /* The picker measures itself against the ROW: `anchorRow` sizes a popover from
     its anchor's left edge to 20px inside the drawer, and from the pill -- at the
     row's right -- it fell to its 320px floor. happy-dom does no layout, so the
     rects are stubbed; what this pins is which element the picker is sized from. */
  it('hangs the model picker off the row, so it opens as wide as the sheet s', async () => {
    install(withChoices(members(), 'codex-Mira', CODEX_CHOICES))
    await mount()
    await click(family())
    const rect = (left: number, right: number, top: number, bottom: number) => (): DOMRect =>
      ({ left, right, top, bottom, width: right - left, height: bottom - top, x: left, y: top, toJSON: () => ({}) }) as DOMRect
    const drawer = document.getElementById('detail')!
    drawer.classList.add('dpanel')
    drawer.getBoundingClientRect = rect(0, 540, 0, 900)
    const codex = pickNamed('codex-Mira')
    codex.getBoundingClientRect = rect(20, 520, 100, 146)
    codex.querySelector<HTMLElement>('.extAgents-pm')!.getBoundingClientRect = rect(262, 430, 109, 137)
    await click(codex.querySelector<HTMLElement>('.extAgents-pm')!)
    /* 540 - 20 - 20 from the row; the pill would have given the 320 floor. */
    const picker = document.querySelector<HTMLElement>('.model-picker')!
    expect(picker.style.width).toBe('500px')
    /* And not INSIDE it: `anchorRow` measures the anchor before the picker leaves
       the flow, so a picker within the row stretched the very rect it measured
       and every one flipped up over the drawer. A stub cannot stretch, so the
       containment itself is what is held here. */
    expect(codex.contains(picker)).toBe(false)
  })

  it('puts the model picker away when its row is connected', async () => {
    const { acts } = install(withChoices(members(), 'codex-Mira', CODEX_CHOICES))
    await mount()
    await click(family())
    await click(pickNamed('codex-Mira').querySelector<HTMLElement>('.extAgents-pm')!)
    expect(document.querySelector('.model-picker')).toBeTruthy()
    await click(pickNamed('codex-Mira').querySelector<HTMLElement>('.extAgents-pickgo')!)
    expect(document.querySelector('.model-picker')).toBe(null)
    expect(acts).toEqual([['connect', 'codex-Mira', {}]])
  })

  /* Both draw into the one drawer, so a sheet opened over the picker replaces
     it rather than drawing beside it. */
  it('puts the picker away when a card s sheet opens in its place', async () => {
    const all = [...members(), row({ name: 'codex', preset: 'codex' })]
    install(all)
    await mount()
    await click(family())
    expect(picks().length).toBe(9)
    await act(async () => {
      store.sheetOpen(all.at(-1)!)
    })
    expect(store.get().picking).toBe(null)
    expect(picks().length).toBe(0)
    expect(sheet()).toBeTruthy()
  })

  it('says deck generation cannot run when the route has no picture tool', async () => {
    const deck = row({
      name: 'Raven-Design',
      preset: 'Raven-Design',
      routes: [{ to: 'Raven-PPT', image_search_ready: false }],
    })
    install([deck])
    await mount()
    await act(async () => {
      store.sheetOpen(deck)
    })
    expect(sheet()!.textContent).toContain('gui.agent.route_no_picture')
  })

  it('draws no route warning when the picture search is ready', async () => {
    const deck = row({
      name: 'Raven-Design',
      preset: 'Raven-Design',
      routes: [{ to: 'Raven-PPT', image_search_ready: true }],
    })
    install([deck])
    await mount()
    await act(async () => {
      store.sheetOpen(deck)
    })
    expect(sheet()!.textContent).not.toContain('gui.agent.route_no_picture')
  })

  /* The reader's model rides the add, so the row is never connected on the
     agent's default first and moved afterwards. */
  it('sends the model picked for an agent with its connect, in the one write', async () => {
    const { acts } = install(
      withChoices(members(), 'codex-Mira', [
        { value: 'gpt-5.5', name: 'GPT-5.5', group: 'OpenAI' },
        { value: 'glm-5.3-flash', name: 'GLM 5.3 Flash', group: 'Platform' },
      ]),
    )
    await mount()
    await click(family())
    const codex = pickNamed('codex-Mira')
    await click(codex.querySelector<HTMLElement>('.extAgents-pm')!)
    /* The agent's own groups, as the left column: its choices, not Raven's providers. */
    /* By the name span: the button also carries the provider's icon letter. */
    const prov = [...document.querySelectorAll<HTMLElement>('.model-picker-prov')].find((p) =>
      [...p.querySelectorAll('span')].some((x) => x.textContent === 'Platform'),
    )
    expect(prov, 'the picker lists the agent s own groups').toBeTruthy()
    await click(prov!)
    const opt = [...document.querySelectorAll<HTMLElement>('.model-picker-model')].find((o) =>
      (o.textContent || '').includes('GLM 5.3 Flash'),
    )
    expect(opt, 'the picker lists the agent s own choices').toBeTruthy()
    await click(opt!)
    expect(codex.querySelector('.extAgents-mid')!.textContent).toBe('GLM 5.3 Flash')
    /* Reopened, it ticks the pick: the tick matches the value the agent lists,
       which here differs from the name the pill shows for it. */
    await click(codex.querySelector<HTMLElement>('.extAgents-pm')!)
    const ticked = [...document.querySelectorAll<HTMLElement>('.model-picker-model[aria-pressed="true"]')]
    expect(ticked.map((o) => o.textContent)).toEqual(['GLM 5.3 Flash✓'])
    await click(ticked[0]!)
    await click(codex.querySelector<HTMLElement>('.extAgents-pickgo')!)
    expect(acts).toEqual([['connect', 'codex-Mira', { model: 'glm-5.3-flash' }]])
  })

  /* An agent whose handshake offered no model choices runs on its own default,
     and the pill says so rather than opening an empty picker. */
  it('offers no model to pick when the agent advertised none', async () => {
    install(members())
    await mount()
    await click(family())
    const pm = pickNamed('claude-Mira').querySelector<HTMLButtonElement>('.extAgents-pm')!
    expect(pm.disabled).toBe(true)
    expect(pm.textContent).toBe('gui.agent.model_managed')
  })

  /* The mark of an agent run through Mira is Mira's, with the agent's
     over it -- on its card, not in the picker, where the drawer is already
     Mira's and the agent is what is being chosen. */
  it('draws a connected member s mark as the route with the agent over it', async () => {
    install(members().map((m) => (m.name === 'codex-Mira' ? { ...m, configured: true, enabled: true } : m)))
    await mount()
    const mark = rowNamed('codex-Mira').querySelector('.agent-mark')!
    expect(mark.querySelector(':scope > img')!.getAttribute('src')).toBe('assets/agents/mirasim.svg')
    expect(mark.querySelector('.agent-mark-badge img')!.getAttribute('src')).toBe('assets/agents/codex-color.svg')
    await click(family())
    const plain = pickNamed('claude-Mira').querySelector('.agent-mark')!
    expect(plain.querySelector(':scope > img')!.getAttribute('src')).toBe('assets/agents/claudecode-color.svg')
    expect(plain.querySelector('.agent-mark-badge')).toBe(null)
  })

  it('never folds a member that is already on the roster', async () => {
    const all = members().map((m) =>
      m.name === 'codex-Mira' ? { ...m, configured: true, enabled: true } : m,
    )
    install(all)
    await mount()
    expect(rowNamed('codex-Mira')).toBeTruthy()
    await click(family())
    expect(picks().map((p) => p.querySelector('.extAgents-picknm')!.textContent)).not.toContain('codex-Mira')
    expect(picks().length).toBe(8)
  })

  it('unfolds a family that has come down to one visible member', async () => {
    install([members()[0]!])
    await mount()
    expect(family()).toBeUndefined()
    expect(rowNamed('claude-Mira')).toBeTruthy()
  })

  it('folds only the presets that share the prefix', async () => {
    install([...members(), row({ name: 'codex', preset: 'codex', configured: false, enabled: false })])
    await mount()
    expect(rowNamed('codex')).toBeTruthy()
    expect(rowsOf().length).toBe(2)
  })
})

describe('a card', () => {
  it('says who it is in one line: the catalogue for a known agent, the probe or the transport otherwise', async () => {
    install([
      row({ name: 'claude_code' }),
      row({ name: 'antigravity', preset: 'antigravity' }),
      row({ name: 'Raven-Code', preset: undefined, vendored: true, configured: false }),
      row({ name: 'homemade', preset: undefined, configured: true, enabled: false, probe_status: 'attention', probe_detail: 'found, untested' }),
      row({ name: 'plain', preset: undefined, configured: true, enabled: true }),
      row({ name: 'moved', preset: undefined, configured: true, enabled: false, upgrade_to: 'acp' }),
    ])
    await mount()
    expect(lineOf('claude_code')).toBe('gui.agent.short_claude_code')
    expect(lineOf('antigravity')).toBe('gui.agent.short_antigravity')
    expect(lineOf('Raven-Code')).toBe('gui.agent.short_raven_code')
    expect(lineOf('homemade')).toBe('found, untested')
    expect(lineOf('plain')).toBe('gui.agent.kind_acp')
    expect(lineOf('moved')).toBe('gui.agent.kind_acp · gui.agent.tag_stale')
  })

  /* The tile hands the row's name to AgentMark, and that name is what picks
     one of the four own marks. A call site that drops it falls back to
     raven.svg for every own row, which no other assertion on this page sees. */
  it('draws an own agent s mark from the name its row carries', async () => {
    install([row({ name: 'Raven-Code', preset: undefined, vendored: true, configured: false })])
    await mount()
    const mark = rowNamed('Raven-Code').querySelector('.extAgents-tile-own .agent-mark > img')!
    expect(mark.getAttribute('src')).toBe('assets/avatars/raven-code-still.webp')
  })

  it('says which registered machine a card runs on, ahead of the line about it, and nothing on one that runs here', async () => {
    install([row({ name: 'claude_code' }), row({ name: 'claude_code@ravenx2', machine: 'ravenx2' })])
    await mount()
    expect(rowNamed('claude_code').querySelector('.extAgents-mc')).toBeNull()
    const chip = rowNamed('claude_code@ravenx2').querySelector('.extAgents-one .extAgents-mc')!
    expect(chip.textContent).toBe('ravenx2')
    expect(chip.getAttribute('title')).toBe('gui.agent.on_machine {"id":"ravenx2"}')
    /* The id leads the line about the agent, not the name row: a card is too
       narrow to carry both the name and the machine whole up there. */
    expect(rowNamed('claude_code@ravenx2').querySelector('.extAgents-nm .extAgents-mc')).toBeNull()
    expect(lineOf('claude_code@ravenx2')).toMatch(/gui\.agent\.short_claude_code$/)
  })

  it('carries a corner control only for connect and install, none once connected', async () => {
    install([
      row({ name: 'Raven', preset: undefined, kind: 'builtin', builtin: true, configured: false, probe_status: 'unknown' }),
      row({ name: 'on_one' }),
      row({ name: 'off_one', enabled: false }),
      row({ name: 'codex', preset: 'codex', configured: false, enabled: false, probe_status: 'missing' }),
    ])
    await mount()
    expect(controlOf('Raven')).toBe('')
    expect(controlOf('on_one')).toBe('')
    expect(controlOf('off_one')).toBe('gui.agent.connect')
    expect(controlOf('codex')).toBe('gui.agent.go_install')
    const labels = new Set(rowsOf().flatMap((r) => [...r.querySelectorAll('button')].map((b) => b.getAttribute('aria-label'))))
    expect(labels).toEqual(new Set(['gui.agent.connect', 'gui.agent.go_install']))
  })

  it('lights the dot only for a working agent, gold when the probe has a caveat', async () => {
    install([
      row({ name: 'on_one' }),
      row({ name: 'on_warn', probe_status: 'attention' }),
      row({ name: 'off_one', enabled: false }),
      row({ name: 'codex', preset: 'codex', configured: false, enabled: false, probe_status: 'missing' }),
    ])
    await mount()
    expect(ledOf('on_one')).toBe('extAgents-led')
    expect(ledOf('on_warn')).toBe('extAgents-led extAgents-led-warn')
    expect(ledOf('off_one')).toBeNull()
    expect(ledOf('codex')).toBeNull()
  })

  it('opens the sheet from the card, by mouse and by keyboard, but not from its control', async () => {
    const { acts } = install([row({ name: 'on_one' }), row({ name: 'off_one', enabled: false })])
    await mount()
    await pressEnter(rowNamed('on_one'))
    expect(sheetName()).toBe('on_one')
    await act(async () => {
      detail.close()
    })
    await pressEnter(buttonOf('off_one'))
    expect(acts).toEqual([['toggle', 'off_one', { enabled: true }]])
    expect(sheetName()).not.toBe('off_one')
  })
})

describe('connecting', () => {
  it('adds a preset, switches a configured row back on, and migrates a stale one after asking', async () => {
    const { acts, confirms } = install([
      row({ name: 'hermes', preset: 'hermes', configured: false, enabled: false, probe_status: 'attention' }),
      row({ name: 'off_one', enabled: false }),
      row({ name: 'moved', configured: true, enabled: false, upgrade_to: 'acp' }),
    ])
    await mount()
    await click(buttonOf('hermes'))
    await click(buttonOf('off_one'))
    await click(buttonOf('moved'))
    expect(acts).toEqual([
      ['connect', 'hermes', {}],
      ['toggle', 'off_one', { enabled: true }],
      ['migrate', 'moved', {}],
    ])
    expect(confirms).toEqual(['gui.agent.migrate_do'])
  })

  it('sends a key-less endpoint to the sheet instead of writing', async () => {
    const { acts } = install([row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: false, enabled: false })])
    await mount()
    await click(buttonOf('mirothinker'))
    expect(acts).toEqual([])
    expect(sheetName()).toBe('mirothinker')
  })

  it('shows the card testing for the length of a switch-on, with nothing else to press', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    const rows = [row({ name: 'off_one', enabled: false })]
    install(rows, {
      act: async (op, r, args) => {
        await gate
        if (op === 'toggle') r.enabled = !!(args as { enabled?: boolean } | undefined)?.enabled
        return rows
      },
    })
    await mount()
    await click(buttonOf('off_one'))
    expect(buttonOf('off_one')).toBeNull()
    expect(lineOf('off_one')).toBe('gui.agent.short_claude_code')
    expect(footOf('off_one')).toEqual({ k: 'gui.agent.testing', r: null })
    expect(ledOf('off_one')).toBe('extAgents-led extAgents-led-busy')
    await act(async () => {
      release()
      await gate
    })
    expect(await sectionOf('off_one')).toBe('gui.agent.g_on')
    expect(controlOf('off_one')).toBe('')
  })

  it('says testing on the sheet button too, since that is what the wait is', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    const rows = [row({ name: 'off_one', enabled: false })]
    install(rows, {
      act: async (op, r, args) => {
        await gate
        if (op === 'toggle') r.enabled = !!(args as { enabled?: boolean } | undefined)?.enabled
        return rows
      },
    })
    await mount()
    await openSheet('off_one')
    expect(sheetStatus()).toBe('gui.agent.st_off')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(sheetActs()).toEqual(['gui.agent.testing'])
    /* The press says what runs; the strip keeps the state the row is in, in
       the busy colour, rather than saying "testing" twice. */
    expect(sheetStatus()).toBe('gui.agent.st_off')
    expect(sheet()!.querySelector('.extAgents-stat')!.className).toContain('extAgents-stat-busy')
    await act(async () => {
      release()
      await gate
    })
  })

  /* The same `pending` covers every write this page makes, so the word has to
     come from which write it is. A disconnect reaches no gate at all -- the
     server pings only on the way on -- so it is neither testing the agent nor
     connecting to it. */
  it('says disconnecting while a disconnect is in flight', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    const rows = [row({ name: 'on_one', configured: true, enabled: true })]
    install(rows, {
      act: async (op, r, args) => {
        await gate
        if (op === 'toggle') r.enabled = !!(args as { enabled?: boolean } | undefined)?.enabled
        return rows
      },
    })
    await mount()
    await openSheet('on_one')
    await click(sheetOut())
    expect(footOf('on_one')).toEqual({ k: 'gui.agent.disconnecting', r: null })
    await act(async () => {
      release()
      await gate
    })
  })

  /* Before the first answer the grid is placeholders of a card's own shape,
     one per catalogue entry since the catalogue is the roster on every
     machine, not the empty message and a jump when the roster lands. Only
     before the first answer: a reload keeps the rows it has. */
  it('draws one placeholder card per catalogue entry until the roster arrives', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    const rows = [row({ name: 'claude_code' }), row({ name: 'off_one', enabled: false })]
    install(rows, {
      load: async () => {
        await gate
        return rows
      },
    })
    await mount()
    /* Twenty-two and not the agent catalogue's thirty: the nine Mira presets
       are one card while none of them has been opened out, so the skeleton has
       to draw one cell for them or the grid jumps by eight when the roster
       lands -- which is the whole reason this count is pinned. */
    expect(document.querySelectorAll('.extAgents-wcard').length).toBe(22)
    expect(document.querySelector('.extAgents-grid')!.getAttribute('aria-busy')).toBe('true')
    expect(document.querySelector('.extAgents-empty')).toBeNull()
    /* Every tab waits with the roster: the machines are a module of their own now, not a tab. */
    expect(document.querySelectorAll('.extAgents-tn').length).toBe(0)
    expect(document.querySelectorAll('.extAgents-tab .extAgents-wtn').length).toBe(2)
    await act(async () => {
      release()
      await gate
    })
    expect(document.querySelectorAll('.extAgents-wcard').length).toBe(0)
    expect(rowsOf().length).toBe(2)
    expect(tabLabel(tabNamed('gui.filter.all'))).toBe('gui.filter.all')
    /* A reload with rows in hand keeps them on screen. */
    await act(async () => {
      await store.load(true)
    })
    expect(document.querySelectorAll('.extAgents-wcard').length).toBe(0)
  })

  /* The slot under the line is never blank: with nothing wrong it says which
     state the row is in, so a grid reads the same whether or not a card is in
     trouble, and a strip that later replaces it takes no more room. Not the
     vendor: the mark beside the name already says that. */
  it('says how a card is doing under the line about it, when nothing is wrong', async () => {
    install([
      row({ name: 'tested', configured: true, enabled: true, last_test_ok: true, last_test_at_ms: Date.now() - 3 * 86400_000 }),
      row({ name: 'on_one', configured: true, enabled: true }),
      row({ name: 'off_one', enabled: false }),
      row({ name: 'gone', preset: 'codex', configured: false, enabled: false, probe_status: 'missing' }),
    ])
    await mount()
    expect(footOf('tested')!.k).toContain('gui.agent.hd_on_tested')
    expect(footOf('tested')!.k).toContain('gui.time.ago_d')
    expect(footOf('on_one')!.k).toBe('gui.agent.g_on')
    expect(footOf('off_one')!.k).toBe('gui.agent.g_avail')
    expect(footOf('gone')!.k).toBe('gui.agent.g_missing')
    for (const name of ['tested', 'on_one', 'off_one']) expect(rowNamed(name).querySelector('.extAgents-foot-quiet')).not.toBeNull()
    expect(buttonOf('tested')).toBeNull()
  })

  it('keeps a refusal on the card in red with a retry, and does not toast it', async () => {
    let refusals = 1
    const { acts, toasts } = install([row({ name: 'off_one', enabled: false })], {
      refuse: () => (refusals-- > 0 ? 'it did not answer a test message' : null),
    })
    await mount()
    await click(buttonOf('off_one'))
    /* The line about the agent stays as it was; what failed and the short
       reason are a footer under it, the sheet has the steps, and the corner,
       where every press on a card lives, offers the retry. */
    expect(rowNamed('off_one').querySelector('.extAgents-one')!.className).toBe('extAgents-one')
    expect(footOf('off_one')).toEqual({ k: 'gui.agent.st_connect_bad', r: 'gui.agent.why_open' })
    expect(controlOf('off_one')).toBe('gui.retry')
    expect(ledOf('off_one')).toBe('extAgents-led extAgents-led-bad')
    expect(toasts).toEqual([])
    await click(buttonOf('off_one'))
    expect(acts).toEqual([
      ['toggle', 'off_one', { enabled: true }],
      ['toggle', 'off_one', { enabled: true }],
    ])
    expect(await sectionOf('off_one')).toBe('gui.agent.g_on')
  })

  it('still toasts when the load that opens the page is the thing that fails', async () => {
    const { toasts } = install([], {
      load: async () => {
        throw { data: { detail: 'gateway away' } }
      },
    })
    await mount()
    expect(toasts).toEqual(['gui.agent.failed {"detail":"gateway away"}'])
  })
})

describe('disconnecting', () => {
  it('is done from the sheet, and moves the card to the available tab', async () => {
    const { acts } = install([row({ name: 'on_one' })])
    await mount()
    await openSheet('on_one')
    await click(sheetOut())
    expect(acts).toEqual([['toggle', 'on_one', { enabled: false }]])
    expect(await sectionOf('on_one')).toBe('gui.agent.g_avail')
    expect(controlOf('on_one')).toBe('gui.agent.connect')
  })
})

describe('the sheet', () => {
  it('names the agent and who makes it, offers Test in its strip and Disconnect on a row of its own', async () => {
    install([row({ name: 'claude_code' })])
    await mount()
    await openSheet('claude_code')
    expect(sheetName()).toBe('claude_code')
    expect(sheet()!.querySelector('.extAgents-maker')!.textContent).toBe('Anthropic')
    expect(sheetStatus()).toBe('gui.agent.g_on')
    expect(sheetWhen()).toBe('gui.agent.test_never')
    expect(sheet()!.querySelector('.extAgents-stat')!.className).toContain('extAgents-stat-good')
    expect(sheetActs()).toEqual(['gui.agent.test_label'])
    expect(sheetOut()!.textContent).toBe('gui.agent.disconnect')
  })

  it('offers nothing to press on the built-in loop', async () => {
    install([row({ name: 'Raven', preset: undefined, kind: 'builtin', builtin: true, configured: false, probe_status: 'unknown' })])
    await mount()
    await openSheet('Raven')
    expect(sheetActs()).toEqual([])
    expect(sheetOut()).toBeNull()
    expect(sheetStatus()).toBe('gui.agent.g_on')
    /* Never tested, and never offered a test: no line saying so. */
    expect(sheetWhen()).toBeNull()
    expect(sheet()!.querySelector('.extAgents-maker')!.textContent).toBe('gui.agent.by_raven')
    expect(sheetTextarea()).toBeNull()
    expect(sheet()!.querySelector('.extAgents-ro')!.textContent).toBe('Claude Code CLI')
  })

  it('reads the last verdict into the status line', async () => {
    install([
      row({ name: 'passed', last_test_ok: true, last_test_at_ms: 1 }),
      row({ name: 'failed', last_test_ok: false, last_test_at_ms: 1, last_test_detail: 'it returned nothing' }),
    ])
    await mount()
    await openSheet('passed')
    expect(sheetStatus()).toBe('gui.agent.g_on')
    expect(sheetWhen()).toContain('gui.agent.st_tested_ago')
    expect(sheetWhen()).toContain('gui.time.ago_d')
    await act(async () => {
      detail.close()
    })
    await openSheet('failed')
    /* The note takes the strip's place: what failed, when, and -- the server
       having named no fix -- its sentence as it came rather than folding the
       only reason away, with the retest at its foot. */
    expect(sheet()!.querySelector('.extAgents-stat')).toBeNull()
    const note = sheet()!.querySelector('.extAgents-note')!
    expect(note.getAttribute('role')).toBe('status')
    expect(note.querySelector('.extAgents-act')!.textContent).toBe('gui.agent.test_again')
    expect(note.querySelector('.extAgents-note-t')!.firstChild!.textContent).toBe('gui.agent.st_test_bad')
    expect(note.querySelector('.extAgents-note-when')!.textContent).toContain('gui.time.ago_d')
    expect(note.querySelector('.extAgents-note-p')!.textContent).toBe(
      `gui.agent.said_test ${JSON.stringify({ button: 'gui.agent.test_again' })}`,
    )
    expect(note.querySelector('.extAgents-note-said')!.textContent).toBe('it returned nothing')
    expect(note.querySelector('details')).toBeNull()
    expect(sheetActs()).toEqual(['gui.agent.test_again'])
    expect(sheetOut()).not.toBeNull()
    /* The card says it too, under the line about the agent, with a retest. */
    expect(rowNamed('failed').querySelector('.extAgents-one')!.className).toBe('extAgents-one')
    expect(footOf('failed')).toEqual({ k: 'gui.agent.st_test_bad', r: expect.stringContaining('gui.time.ago_d') })
    expect(controlOf('failed')).toBe('gui.agent.test_again_short')
    expect(ledOf('failed')).toBe('extAgents-led extAgents-led-bad')
  })

  /* A press in the strip is answered by a note that takes the strip's place,
     so the button the keyboard was on is unmounted. The reader would be left
     on the document exactly when the note asks for Retry. */
  it('moves the keyboard to the note when a refused press replaces the strip', async () => {
    install([row({ name: 'off_one', enabled: false })], { refuse: () => 'it did not answer a test message' })
    await mount()
    await openSheet('off_one')
    const go = sheet()!.querySelector<HTMLButtonElement>('.extAgents-act button')!
    expect(go.textContent).toBe('gui.agent.connect')
    go.focus()
    expect(document.activeElement).toBe(go)
    await click(go)
    expect(sheet()!.querySelector('.extAgents-note')).not.toBeNull()
    const retry = sheet()!.querySelector<HTMLButtonElement>('.extAgents-note .extAgents-act button')!
    expect(retry.textContent).toBe('gui.retry')
    expect(document.activeElement).toBe(retry)
  })

  /* A test runs through `run`, not the per-row `joining` map, and its note
     comes from the row rather than a stored refusal -- the same replacement,
     one marker over. */
  it('moves the keyboard to the note when a failed test replaces the strip', async () => {
    const r = row({ name: 'claude_code' })
    install([r], {
      act: async (op, rr) => {
        if (op === 'test') {
          rr.last_test_ok = false
          rr.last_test_at_ms = Date.now()
          rr.last_test_detail = 'it returned nothing'
        }
        return [r]
      },
    })
    await mount()
    await openSheet('claude_code')
    const test = sheet()!.querySelector<HTMLButtonElement>('.extAgents-act button')!
    expect(test.textContent).toBe('gui.agent.test_label')
    test.focus()
    await click(test)
    expect(sheet()!.querySelector('.extAgents-note')).not.toBeNull()
    const again = sheet()!.querySelector<HTMLButtonElement>('.extAgents-note .extAgents-act button')!
    expect(again.textContent).toBe('gui.agent.test_again')
    expect(document.activeElement).toBe(again)
  })

  /* The same remount with nothing to explain: the press that started the test
     is gone, so the strip has to take the keyboard back or the reader is left
     on the document. */
  it('returns the keyboard to the strip when a test passes', async () => {
    const r = row({ name: 'claude_code' })
    install([r], {
      act: async (op, rr) => {
        if (op === 'test') {
          rr.last_test_ok = true
          rr.last_test_at_ms = Date.now()
          rr.last_test_detail = ''
        }
        return [r]
      },
    })
    await mount()
    await openSheet('claude_code')
    const test = sheet()!.querySelector<HTMLButtonElement>('.extAgents-act button')!
    expect(test.textContent).toBe('gui.agent.test_label')
    test.focus()
    await click(test)
    const again = sheet()!.querySelector<HTMLButtonElement>('.extAgents-stat .extAgents-act button')!
    expect(again.textContent).toBe('gui.agent.test_label')
    expect(sheetWhen()).toContain('gui.agent.st_tested_ago')
    expect(document.activeElement).toBe(again)
    expect(document.activeElement).not.toBe(document.body)
  })

  /* A connect is the other write whose remount used to drop the keyboard. */
  it('returns the keyboard to the strip when a connect succeeds', async () => {
    const rows = [row({ name: 'off_one', enabled: false })]
    install(rows, {
      act: async (op, r, args) => {
        if (op === 'toggle') r.enabled = !!(args as { enabled?: boolean } | undefined)?.enabled
        if (op === 'connect') {
          r.configured = true
          r.enabled = true
        }
        return rows
      },
    })
    await mount()
    await openSheet('off_one')
    const go = sheet()!.querySelector<HTMLButtonElement>('.extAgents-act button')!
    expect(go.textContent).toBe('gui.agent.connect')
    go.focus()
    await click(go)
    await act(async () => {})
    expect(sheetStatus()).toBe('gui.agent.g_on')
    const next = sheet()!.querySelector<HTMLButtonElement>('.extAgents-stat .extAgents-act button')!
    expect(next.textContent).toBe('gui.agent.test_label')
    expect(document.activeElement).toBe(next)
  })

  /* Opening on a note is not a replacement: the sheet was mounted with it and
     took no focus away, so it must not take any now. */
  it('leaves focus alone when the sheet opens on a note that was already there', async () => {
    install([row({ name: 'failed', last_test_ok: false, last_test_at_ms: 1, last_test_detail: 'it returned nothing' })])
    await mount()
    const outside = document.createElement('button')
    document.body.appendChild(outside)
    outside.focus()
    await openSheet('failed')
    expect(sheet()!.querySelector('.extAgents-note')).not.toBeNull()
    expect(document.activeElement).toBe(outside)
    outside.remove()
  })

  it('runs a test from its action bar, says so while it runs, and offers to stop it', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    const rows = [row({ name: 'claude_code' })]
    const { acts } = install(rows, {
      act: async (op, r) => {
        acts.push([op, r.name, {}])
        if (op === 'test') await gate
        return rows
      },
    })
    await mount()
    await openSheet('claude_code')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(sheetStatus()).toBe('gui.agent.testing_head')
    /* A cli test can run for two minutes on the agent's own quota, so the
       running state keeps a control: Stop, in place of the Test that started it. */
    expect(sheetActs()).toEqual(['gui.stop'])
    expect((sheet()!.querySelector('.extAgents-act button') as HTMLButtonElement).disabled).toBe(false)
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(acts.map((a) => a[0])).toEqual(['test', 'test_cancel'])
    await act(async () => {
      release()
      await gate
    })
    expect(sheetActs()).toEqual(['gui.agent.test_label'])
  })

  it('writes what the agent is good at when the field is left, and keeps the old text when it is left blank', async () => {
    const { acts } = install([row({ name: 'claude_code', description: 'Claude Code CLI' })])
    await mount()
    await openSheet('claude_code')
    expect(sheetTextarea()!.value).toBe('Claude Code CLI')
    await typeInto(sheetTextarea(), 'Fixes the failing test')
    await blur(sheetTextarea())
    expect(sheet()!.querySelector('.extAgents-hint')!.textContent).toBe('gui.agent.good_at_hint {"agent":"claude_code"}')
    const hint = sheet()!.querySelector('.extAgents-hint')!
    expect(hint.id).toBeTruthy()
    expect(sheetTextarea()!.getAttribute('aria-describedby')).toBe(hint.id)
    expect(acts).toEqual([['update', 'claude_code', { description: 'Fixes the failing test' }]])
    await typeInto(sheetTextarea(), '   ')
    await blur(sheetTextarea())
    expect(acts.length).toBe(1)
    expect(sheetTextarea()!.value).toBe('Fixes the failing test')
  })

  it('holds a description typed for a preset until the connect that writes the row', async () => {
    const { acts } = install([row({ name: 'hermes', preset: 'hermes', configured: false, enabled: false, probe_status: 'attention' })])
    await mount()
    await openSheet('hermes')
    await typeInto(sheetTextarea(), 'Odd jobs')
    await blur(sheetTextarea())
    expect(acts).toEqual([])
    expect(sheetActs()).toEqual(['gui.agent.connect'])
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(acts).toEqual([['connect', 'hermes', { description: 'Odd jobs' }]])
  })

  it('takes a key for an endpoint and connects with it, once one is typed', async () => {
    const { acts } = install([row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: false, enabled: false })])
    await mount()
    await openSheet('mirothinker')
    const go = sheet()!.querySelector('.extAgents-act button') as HTMLButtonElement
    expect(go.textContent).toBe('gui.agent.connect')
    expect(go.disabled).toBe(true)
    const field = sheet()!.querySelector('.extAgents-fld input')
    await typeInto(field, ' sk-1 ')
    expect((sheet()!.querySelector('.extAgents-act button') as HTMLButtonElement).disabled).toBe(false)
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(acts).toEqual([['connect', 'mirothinker', { api_key: 'sk-1' }]])
  })

  /* A key the endpoint rejects is stored all the same, and used to take the
     field with it: the sheet then offered Connect, the gate refused the key,
     and the sentence said to change a key there was no field for. */
  it('lets an endpoint whose key is already stored type another, and switches it on with it', async () => {
    const { acts } = install([
      row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: false, has_api_key: true }),
    ])
    await mount()
    await openSheet('mirothinker')
    const field = sheet()!.querySelector('.extAgents-fld input') as HTMLInputElement
    expect(field.placeholder).toBe('gui.agent.key_set')
    const go = sheet()!.querySelector('.extAgents-act button') as HTMLButtonElement
    expect(go.textContent).toBe('gui.agent.connect')
    expect(go.disabled).toBe(false)
    await typeInto(field, ' sk-2 ')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(acts).toEqual([
      ['update', 'mirothinker', { api_key: 'sk-2' }],
      ['toggle', 'mirothinker', { enabled: true }],
    ])
  })

  it('keeps a plain press on a keyed endpoint as the connect it was', async () => {
    const { acts } = install([
      row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: false, has_api_key: true }),
    ])
    await mount()
    await openSheet('mirothinker')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(acts).toEqual([['toggle', 'mirothinker', { enabled: true }]])
  })

  it('does not switch a row on behind a key edit the server refused', async () => {
    const { acts } = install(
      [row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: false, has_api_key: true })],
      { refuse: (op) => (op === 'update' ? 'no' : null) },
    )
    await mount()
    await openSheet('mirothinker')
    await typeInto(sheet()!.querySelector('.extAgents-fld input'), 'sk-2')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(acts).toEqual([['update', 'mirothinker', { api_key: 'sk-2' }]])
    expect(sheetActs()).toEqual(['gui.retry'])
  })

  it('draws no key field on an endpoint that is connected', async () => {
    install([row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: true, has_api_key: true })])
    await mount()
    await openSheet('mirothinker')
    expect(sheet()!.querySelector('.extAgents-fld input')).toBeNull()
  })

  /* On a connected row the button retries whatever write was refused, and a
     key field beside it would let a stray keystroke displace that retry with
     a credential change nothing asked for. */
  it('keeps Retry for a connected endpoint whose description edit was refused, and draws no key field', async () => {
    const { acts } = install(
      [row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: true, has_api_key: true })],
      { refuse: (op) => (op === 'update' ? 'no' : null) },
    )
    await mount()
    await openSheet('mirothinker')
    await typeInto(sheetTextarea(), 'Odd jobs')
    await blur(sheetTextarea())
    expect(sheetActs()).toEqual(['gui.retry'])
    expect(sheet()!.querySelector('.extAgents-fld input')).toBeNull()
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(acts).toEqual([
      ['update', 'mirothinker', { description: 'Odd jobs' }],
      ['update', 'mirothinker', { description: 'Odd jobs' }],
    ])
  })

  it('ignores Enter while the key it took is still being written', async () => {
    const r = row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: false, has_api_key: true })
    const sent: string[] = []
    let land: (() => void) | null = null
    install([r], {
      act: (op) => {
        sent.push(op)
        return new Promise<ExtAgentRow[]>((resolve) => {
          land = () => resolve([r])
        })
      },
    })
    await mount()
    await openSheet('mirothinker')
    const field = sheet()!.querySelector('.extAgents-fld input')
    await typeInto(field, 'sk-2')
    await pressEnter(field)
    await pressEnter(field)
    expect(sent).toEqual(['update'])
    expect((sheet()!.querySelector('.extAgents-act button') as HTMLButtonElement).disabled).toBe(true)
    await act(async () => land!())
    expect(sent).toEqual(['update', 'toggle'])
    await act(async () => land!())
  })

  it.each([true, false])('draws no key field on an endpoint whose preset moved transport (key stored: %s), and connects it by migrating', async (has_api_key) => {
    const { acts, confirms } = install([
      row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: false, has_api_key, upgrade_to: 'acp' }),
    ])
    await mount()
    await openSheet('mirothinker')
    expect(sheet()!.querySelector('.extAgents-fld input')).toBeNull()
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(confirms).toEqual(['gui.agent.migrate_do'])
    expect(acts).toEqual([['migrate', 'mirothinker', {}]])
  })

  it('still takes a key for an endpoint that is on the roster without one', async () => {
    const { acts } = install([
      row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: true, has_api_key: false }),
    ])
    await mount()
    await openSheet('mirothinker')
    expect((sheet()!.querySelector('.extAgents-act button') as HTMLButtonElement).disabled).toBe(true)
    await typeInto(sheet()!.querySelector('.extAgents-fld input'), 'sk-3')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(acts).toEqual([['update', 'mirothinker', { api_key: 'sk-3' }]])
  })

  it('shows an absent agent how to get installed, and re-checks the machine on request', async () => {
    const rows = [row({ name: 'qwen', preset: 'qwen_code', configured: false, enabled: false, probe_status: 'missing' })]
    const { loads, rescans } = install(rows)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: vi.fn().mockResolvedValue(undefined) } })
    await mount()
    await openSheet('qwen')
    expect(sheetStatus()).toBe('gui.agent.not_installed')
    expect(sheet()!.querySelector('.extAgents-maker')!.textContent).toBe('gui.agent.by_qwen_code')
    expect(sheetOut()).toBeNull()
    expect(sheet()!.querySelector('.extAgents-cmd code')!.textContent).toBe('npm install -g @qwen-code/qwen-code')
    expect(sheet()!.querySelector<HTMLAnchorElement>('.extAgents-site')!.href).toBe('https://github.com/QwenLM/qwen-code')
    expect(sheetActs()).toEqual(['gui.agent.recheck'])
    await click(sheet()!.querySelector('.extAgents-cmd button'))
    expect(sheet()!.querySelector('.extAgents-cmd button')!.textContent).toBe('gui.agent.copied')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(loads).toEqual([true, true])
    /* The re-check reads the shell's PATH as it is now -- the agent was most
       likely installed while this page was open -- and opening the page did not
       pay for that. */
    expect(rescans).toEqual([false, true])
    expect(sheet()!.querySelector('.extAgents-probe')!.textContent).toBe('gui.agent.still_missing')
    rows[0]!.probe_status = 'attention'
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(sheet()!.querySelector('.extAgents-probe')).toBeNull()
    expect(await sectionOf('qwen')).toBe('gui.agent.g_avail')
    expect(sheetActs()).toEqual(['gui.agent.connect'])
  })

  it('names a refused agent on its card instead of offering to connect it', async () => {
    const { acts } = install([
      row({ name: 'codex', preset: 'codex', configured: false, enabled: false, probe_status: 'attention', needs_auth: true }),
    ])
    await mount()
    expect(await sectionOf('codex')).toBe('gui.agent.g_avail')
    expect(controlOf('codex')).toBe('gui.agent.unauthorized')
    expect(buttonOf('codex')).toBeNull()
    expect(acts).toEqual([])
    /* The sheet's strip says the same, and offers the one press that can take
       it back: a Test re-measures the handshake. */
    await openSheet('codex')
    expect(sheetStatus()).toBe('gui.agent.unauthorized')
    expect(sheet()!.querySelector('.extAgents-stat')!.className).toContain('extAgents-stat-warn')
    expect(sheetActs()).toEqual(['gui.agent.test_label'])
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(acts.map((a) => a.slice(0, 2))).toEqual([['test', 'codex']])
  })

  /* One verdict for the card and the sheet, from `healthOf`: a failed test
     reddens the card of a connected row the way the sheet already was, an off
     row keeps its section's word instead, and every dot names its state. */
  it('paints the card red for a connected row whose last test failed, and nothing for one that is off', async () => {
    install([
      row({ name: 'on_bad', last_test_ok: false, last_test_detail: 'no credential' }),
      row({ name: 'off_bad', enabled: false, last_test_ok: false, last_test_detail: 'no credential' }),
    ])
    await mount()
    expect(ledOf('on_bad')).toBe('extAgents-led extAgents-led-bad')
    expect(ledOf('off_bad')).toBeNull()
  })

  /* One line in the head, like every other state; what the check found is the
     note at the top of the body, in the warning colour, its words folded. */
  const said = (key: string, vars: Record<string, string>): string => `${key} ${JSON.stringify(vars)}`
  it("says in the sheet what the card's gold dot means, in a note of its own", async () => {
    install([row({ name: 'on_warn', probe_status: 'attention', probe_detail: 'launch config changed since the last test -- run a test' })])
    await mount()
    expect(ledOf('on_warn')).toBe('extAgents-led extAgents-led-warn')
    await openSheet('on_warn')
    /* The note stands in for the strip, in the warning colour, and carries the
       strip's press -- the test that clears a caveat. */
    expect(sheet()!.querySelector('.extAgents-stat')).toBeNull()
    const note = sheet()!.querySelector('.extAgents-note')!
    expect(note.className).toBe('extAgents-note extAgents-note-warn')
    expect(note.querySelector('.extAgents-act')!.textContent).toBe('gui.agent.test_label')
    expect(note.querySelector('.extAgents-note-t')!.textContent).toBe(said('gui.agent.warn_title', { agent: 'on_warn' }))
    expect(note.querySelector('.extAgents-note-p')!.textContent).toBe(
      said('gui.agent.warn_lead', { agent: 'on_warn', button: 'gui.agent.test_label' }),
    )
    expect(note.querySelector('details summary')!.textContent).toBe('gui.agent.probe_raw')
    expect(note.querySelector('details')!.textContent).toContain('launch config changed since the last test')

    const handed: Array<[string, string, Record<string, string>]> = []
    store.lendAskRaven((key, name, vars) => handed.push([key, name, vars]))
    await click(note.querySelector('.extAgents-note-ask'))
    store.lendAskRaven(null)
    expect(handed).toEqual([['gui.agent.ask_check', 'on_warn', { reason: 'launch config changed since the last test -- run a test' }]])
  })

  it('reads a check that found no credential as a sign-in', async () => {
    install([row({ name: 'Pi', probe_status: 'attention', needs_auth: true, probe_detail: 'connected, but no session could be opened' })])
    await mount()
    await openSheet('Pi')
    const note = sheet()!.querySelector('.extAgents-note')!
    expect(note.querySelector('.extAgents-note-t')!.textContent).toBe(said('gui.agent.bad_sign_in', { agent: 'Pi' }))
    expect(note.querySelector('.extAgents-note-p')!.textContent).toBe(
      said('gui.agent.fix_sign_in_bare', { agent: 'Pi', button: 'gui.agent.test_label' }),
    )
    expect(sheetActs()).toContain('gui.agent.test_label')
  })

  it('names the dot for a reader who cannot see its colour', async () => {
    install([row({ name: 'fine' }), row({ name: 'on_warn', probe_status: 'attention' }), row({ name: 'on_bad', last_test_ok: false })])
    await mount()
    const nameOf = (name: string): string | null => rowNamed(name).querySelector('.extAgents-led')!.getAttribute('aria-label')
    expect(nameOf('fine')).toContain('gui.agent.hd_on_by')
    expect(nameOf('on_warn')).toBe('gui.agent.hd_on_attention')
    expect(nameOf('on_bad')).toBe('gui.agent.hd_on_test_bad')
    /* The tooltip is on the name beside the dot, a target a pointer can find. */
    expect(rowNamed('on_warn').querySelector('.extAgents-nm')!.getAttribute('title')).toBe('gui.agent.hd_on_attention')
  })

  it('keeps its rendered shape, grid', async () => {
    install([
      row({ name: 'Raven', preset: undefined, kind: 'builtin', builtin: true, configured: false, probe_status: 'unknown' }),
      row({ name: 'claude_code' }),
      row({ name: 'hermes', preset: 'hermes', configured: false, enabled: false, probe_status: 'attention' }),
      row({ name: 'codex', preset: 'codex', configured: false, enabled: false, probe_status: 'missing' }),
    ])
    await mount()
    expect(domSnapshot(document.getElementById('extAgentsBody')!)).toMatchSnapshot()
  })

  it('keeps its rendered shape, sheet', async () => {
    install([row({ name: 'claude_code' })])
    await mount()
    await openSheet('claude_code')
    expect(domSnapshot(document.getElementById('dBody')!)).toMatchSnapshot()
  })

  /* A test that failed has to say so wherever it was pressed. The sheet offers
     Test from two states, and only one of them used to render the verdict: an
     unauthorized row whose handshake now passes but whose agent still cannot
     answer would drop the label, offer a plain Connect, and say nothing about
     the test that had just failed. */
  it('says a failed test failed on a row that is not connected', async () => {
    const r = row({ name: 'ua', configured: false, enabled: false, needs_auth: true, probe_status: 'attention' })
    const rows = [r]
    install(rows, {
      act: async (op) => {
        if (op === 'test') {
          r.needs_auth = false
          r.probe_status = 'ready'
          r.last_test_ok = false
          r.last_test_detail = 'it connected and then answered nothing'
        }
        return rows
      },
    })
    await mount()
    await openSheet('ua')
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.test_label'))
    /* The note stands in for the strip; the head names the maker. */
    expect(sheet()!.querySelector('.extAgents-stat')).toBeNull()
    expect(sheet()!.querySelector('.extAgents-maker')!.textContent).toBe('Anthropic')
    const note = sheet()!.querySelector('.extAgents-note')!
    expect(note.querySelector('.extAgents-note-t')!.textContent).toBe('gui.agent.st_test_bad')
    expect(note.querySelector('.extAgents-note-said')!.textContent).toBe('it connected and then answered nothing')
    /* The test cleared the handshake, so the bar is back to Connect, and the
       note names Connect rather than a Test the bar no longer offers. */
    expect(sheetActs()).toEqual(['gui.agent.connect'])
    expect(note.querySelector('.extAgents-note-p')!.textContent).toBe(
      `gui.agent.said_test ${JSON.stringify({ button: 'gui.agent.connect' })}`,
    )
  })

  /* The note and the bar are drawn from one state, so whatever the note tells
     the reader to press has to be on the bar, in every state a failed test can
     leave a row in. */
  it.each([
    ['connected', { configured: true, enabled: true }],
    ['unauthorized', { configured: false, enabled: false, needs_auth: true, probe_status: 'attention' }],
    ['available', { configured: false, enabled: false }],
    ['waiting on a key', { preset: 'mirothinker', kind: 'openai', configured: false, enabled: false }],
  ] as const)('names a press the bar offers, after a failed test on a %s row', async (_state, over) => {
    install([row({ name: 'x', last_test_ok: false, last_test_at_ms: 1, last_test_detail: 'it answered nothing', ...over })])
    await mount()
    await openSheet('x')
    const said = sheet()!.querySelector('.extAgents-note .extAgents-note-p')!.textContent!
    const named = (JSON.parse(said.slice(said.indexOf('{'))) as { button: string }).button
    expect(sheetActs()).toContain(named)
  })
})

/* A refusal the server could classify arrives with its fix as data. The sheet
   says it in the reader's language -- what is missing, the command on a line of
   its own, the button to press after -- and folds the server's English sentence
   under it. Every expectation spells the key and its arguments, so a fix drawn
   with the wrong words, the wrong agent or the wrong button fails here. */
describe('a refusal that names its fix', () => {
  const say = (key: string, vars: Record<string, string>): string => `${key} ${JSON.stringify(vars)}`
  const note = (): Element | null => sheet()?.querySelector('.extAgents-note') ?? null
  const title = (): string | null => note()?.querySelector('.extAgents-note-t')?.firstChild?.textContent ?? null
  const lead = (): string | null => note()?.querySelector('.extAgents-note-p')?.textContent ?? null
  const raw = (): HTMLDetailsElement | null => note()?.querySelector('details.extAgents-note-raw') ?? null
  const hermesSaid =
    'connected, but no session could be opened: Internal error: Hermes is not connected to any AI provider yet. ' +
    'Run `hermes model` to pick one (auth methods: hermes-setup)'

  it('says what a failed test needs, the command on its own line, and folds the English under it', async () => {
    install([
      row({
        name: 'Hermes Agent',
        preset: 'hermes',
        configured: false,
        enabled: false,
        needs_auth: true,
        probe_status: 'attention',
        last_test_ok: false,
        last_test_at_ms: 1,
        last_test_detail: hermesSaid,
        last_test_remedy: { kind: 'setup', command: 'hermes model' },
      }),
    ])
    await mount()
    await openSheet('Hermes Agent')
    expect(title()).toBe(say('gui.agent.bad_setup', { agent: 'Hermes Agent' }))
    expect(lead()).toBe(say('gui.agent.fix_setup', { agent: 'Hermes Agent', button: 'gui.agent.test_label' }))
    expect(sheetActs()).toContain('gui.agent.test_label')
    expect(note()!.querySelector('.extAgents-cmd code')!.textContent).toBe('hermes model')
    expect(raw()!.querySelector('summary')!.textContent).toBe('gui.agent.fix_raw')
    expect(raw()!.textContent).toContain(hermesSaid)
    expect(raw()!.open).toBe(false)
    expect(sheet()!.querySelector('.extAgents-stat')).toBeNull()
  })

  it('says a refused connect needs a sign-in, names Retry, and copies the command', async () => {
    const r = row({ name: 'Codex', preset: 'codex', configured: false, enabled: false })
    const said = 'sub-agent Codex did not answer a test message: it is installed but has no usable credential'
    install([r], {
      act: async (op) => {
        if (op === 'connect') throw { data: { detail: said, remedy: { kind: 'sign_in', command: 'npx -y @openai/codex login' } } }
        return [r]
      },
    })
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    await mount()
    await openSheet('Codex')
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    expect(sheet()!.querySelector('.extAgents-stat')).toBeNull()
    expect(sheet()!.querySelector('.extAgents-maker')!.textContent).toBe('OpenAI')
    expect(title()).toBe(say('gui.agent.bad_sign_in', { agent: 'Codex' }))
    expect(lead()).toBe(say('gui.agent.fix_sign_in', { agent: 'Codex', button: 'gui.retry' }))
    expect(sheetActs()).toEqual(['gui.retry'])
    expect(raw()!.textContent).toContain(said)
    await click(note()!.querySelector('.extAgents-cmd button'))
    expect(writeText).toHaveBeenCalledWith('npx -y @openai/codex login')
    expect(note()!.querySelector('.extAgents-cmd button')!.textContent).toBe('gui.agent.copied')
  })

  /* The note's link opens a conversation whose first message names the agent
     and the reason -- the classified title when there is one, else the
     server's own sentence -- for the reader to send. */
  it('hands a refused connect or a failed test to Raven with its reason', async () => {
    const handed: Array<[string, string, Record<string, string>]> = []
    store.lendAskRaven((key, name, vars) => handed.push([key, name, vars]))
    const codex = row({ name: 'Codex', preset: 'codex', configured: false, enabled: false })
    install([codex, row({ name: 'failed', last_test_ok: false, last_test_at_ms: 1, last_test_detail: 'it returned nothing\nstderr: -' })], {
      act: async (op) => {
        if (op === 'connect') throw { data: { detail: 'no usable credential', remedy: { kind: 'sign_in', command: 'codex login' } } }
        return [codex]
      },
    })
    await mount()
    await openSheet('Codex')
    expect(note()).toBeNull()
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    const ask = note()!.querySelector<HTMLButtonElement>('.extAgents-note-ask')!
    expect(ask.textContent).toBe('gui.agent.ask_raven')
    await click(ask)
    expect(handed).toEqual([['gui.agent.ask_connect', 'Codex', { reason: say('gui.agent.bad_sign_in', { agent: 'Codex' }) }]])

    await act(async () => {
      detail.close()
    })
    await openSheet('failed')
    await click(note()!.querySelector('.extAgents-note-ask'))
    expect(handed[1]).toEqual(['gui.agent.ask_test', 'failed', { reason: 'it returned nothing' }])
    store.lendAskRaven(null)
  })

  it('gives an endpoint row no command, since its key is fixed here and not in a terminal', async () => {
    install([
      row({
        name: 'MiroThinker',
        preset: 'mirothinker',
        kind: 'openai',
        last_test_ok: false,
        last_test_at_ms: 1,
        last_test_detail: 'it has no usable API key',
        last_test_remedy: { kind: 'api_key', command: '' },
      }),
    ])
    await mount()
    await openSheet('MiroThinker')
    expect(title()).toBe(say('gui.agent.bad_api_key', { agent: 'MiroThinker' }))
    /* An endpoint with no key is not connected, and its bar offers Connect
       beside the key field, not Test: the note names the press that is there. */
    expect(lead()).toBe(say('gui.agent.fix_api_key', { agent: 'MiroThinker', button: 'gui.agent.connect' }))
    expect(sheetActs()).toEqual(['gui.agent.connect'])
    expect(note()!.querySelector('.extAgents-cmd')).toBeNull()
  })

  it('offers the field again when the stored key is what the server refused', async () => {
    const r = row({ name: 'MiroThinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: false, has_api_key: true })
    const sent: string[] = []
    install([r], {
      act: async (op) => {
        sent.push(op)
        if (op === 'toggle' && sent.length === 1) {
          throw { data: { detail: 'HTTP 401: invalid api key', remedy: { kind: 'api_key', command: '' } } }
        }
        if (op === 'toggle') r.enabled = true
        return [r]
      },
    })
    await mount()
    await openSheet('MiroThinker')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(note()!.querySelector('.extAgents-note-p')!.textContent).toBe(say('gui.agent.fix_api_key', { agent: 'MiroThinker', button: 'gui.retry' }))
    expect(sheetActs()).toEqual(['gui.retry'])
    await typeInto(sheet()!.querySelector('.extAgents-fld input'), 'sk-2')
    expect(sheetActs()).toEqual(['gui.agent.connect'])
    expect(note()!.querySelector('.extAgents-note-p')!.textContent).toBe(say('gui.agent.fix_api_key', { agent: 'MiroThinker', button: 'gui.agent.connect' }))
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(sent).toEqual(['toggle', 'update', 'toggle'])
    expect(sheet()!.querySelector('.extAgents-fld input')).toBeNull()
    expect(note()).toBeNull()
  })

  it('names Connect in a bare connect refusal too, once a key is typed', async () => {
    const r = row({ name: 'MiroThinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: false, has_api_key: true })
    const sent: string[] = []
    install([r], {
      act: async (op) => {
        sent.push(op)
        if (op === 'toggle' && sent.length === 1) throw { data: { detail: 'HTTP 451: unavailable for legal reasons' } }
        if (op === 'toggle') r.enabled = true
        return [r]
      },
    })
    await mount()
    await openSheet('MiroThinker')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(note()!.querySelector('.extAgents-note-t')!.textContent).toBe(say('gui.agent.bad_connect', { agent: 'MiroThinker' }))
    expect(note()!.querySelector('.extAgents-note-p')!.textContent).toBe(say('gui.agent.said_connect', { button: 'gui.retry' }))
    expect(note()!.querySelector('.extAgents-note-said')!.textContent).toBe('HTTP 451: unavailable for legal reasons')
    await typeInto(sheet()!.querySelector('.extAgents-fld input'), 'sk-2')
    expect(sheetActs()).toEqual(['gui.agent.connect'])
    expect(note()!.querySelector('.extAgents-note-p')!.textContent).toBe(say('gui.agent.said_connect', { button: 'gui.agent.connect' }))
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(sent).toEqual(['toggle', 'update', 'toggle'])
  })

  /* A key typed beside an unrelated refusal is still the connect that spends
     it, so the button says Connect rather than the Retry the press would not
     make, and the refusal, whose retry that press will never be, leaves the
     head and the note. */
  it('names Connect, not Retry, once a key is typed beside a refused description, and drops that refusal', async () => {
    const r = row({ name: 'MiroThinker', preset: 'mirothinker', kind: 'openai', configured: true, enabled: false, has_api_key: true })
    const sent: string[] = []
    install([r], {
      act: async (op, _row, args) => {
        sent.push(op)
        if (op === 'update' && args?.description !== undefined) throw { data: { detail: 'disk full' } }
        if (op === 'toggle') r.enabled = true
        return [r]
      },
    })
    await mount()
    await openSheet('MiroThinker')
    await typeInto(sheetTextarea(), 'Odd jobs')
    await blur(sheetTextarea())
    expect(sheetActs()).toEqual(['gui.retry'])
    expect(note()!.querySelector('.extAgents-note-t')!.textContent).toBe('gui.agent.bad_save')
    await typeInto(sheet()!.querySelector('.extAgents-fld input'), 'sk-2')
    expect(sheetActs()).toEqual(['gui.agent.connect'])
    expect(note()).toBeNull()
    expect(sheet()!.querySelector('.extAgents-led-bad')).toBeNull()
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(sent).toEqual(['update', 'update', 'toggle'])
  })

  it('falls back to the failed test, not to nothing, once a typed key has superseded a refused description', async () => {
    const r = row({
      name: 'MiroThinker',
      preset: 'mirothinker',
      kind: 'openai',
      configured: true,
      enabled: false,
      has_api_key: true,
      last_test_ok: false,
      last_test_at_ms: 1,
      last_test_detail: 'it returned nothing',
    })
    install([r], {
      act: async (op, _row, args) => {
        if (op === 'update' && args?.description !== undefined) throw { data: { detail: 'disk full' } }
        return [r]
      },
    })
    await mount()
    await openSheet('MiroThinker')
    await typeInto(sheetTextarea(), 'Odd jobs')
    await blur(sheetTextarea())
    expect(note()!.querySelector('.extAgents-note-t')!.textContent).toBe('gui.agent.bad_save')
    await typeInto(sheet()!.querySelector('.extAgents-fld input'), 'sk-2')
    expect(note()!.querySelector('.extAgents-note-t')!.firstChild!.textContent).toBe('gui.agent.st_test_bad')
    expect(note()!.querySelector('.extAgents-note-p')!.textContent).toBe(say('gui.agent.said_test', { button: 'gui.agent.connect' }))
    expect(note()!.querySelector('.extAgents-note-said')!.textContent).toBe('it returned nothing')
  })

  it('says to sign in, and offers nothing to run, when no command is known for the agent', async () => {
    install([
      row({
        name: 'opencode',
        preset: 'opencode',
        last_test_ok: false,
        last_test_at_ms: 1,
        last_test_detail: 'it is installed but has no usable credential',
        last_test_remedy: { kind: 'sign_in', command: '' },
      }),
    ])
    await mount()
    await openSheet('opencode')
    expect(title()).toBe(say('gui.agent.bad_sign_in', { agent: 'opencode' }))
    expect(lead()).toBe(say('gui.agent.fix_sign_in_bare', { agent: 'opencode', button: 'gui.agent.test_again' }))
    expect(note()!.querySelector('.extAgents-cmd')).toBeNull()
  })
  it('says a download npx could not make, and gives the command that makes it with no time limit', async () => {
    const r = row({ name: 'Claude Code', preset: 'claude_code', configured: false, enabled: false })
    const command = 'npx -y @agentclientprotocol/claude-agent-acp@0.79.0'
    const said = 'npx could not download it (ECONNREFUSED); check the network, the npm registry or the proxy'
    install([r], {
      act: async (op) => {
        if (op === 'connect') throw { data: { detail: said, remedy: { kind: 'download', command } } }
        return [r]
      },
    })
    await mount()
    await openSheet('Claude Code')
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    expect(title()).toBe(say('gui.agent.bad_download', { agent: 'Claude Code' }))
    expect(lead()).toBe(say('gui.agent.fix_download', { agent: 'Claude Code', button: 'gui.retry' }))
    expect(note()!.querySelector('.extAgents-cmd code')!.textContent).toBe(command)
    expect(raw()!.textContent).toContain(said)
    /* The card keeps its line about the agent and says the rest in a footer:
       what failed, the short reason, and the retry. */
    expect(lineOf('Claude Code')).toBe('gui.agent.short_claude_code')
    expect(footOf('Claude Code')).toEqual({ k: 'gui.agent.st_connect_bad', r: 'gui.agent.why_download' })
  })

  it('offers no command for a download when the row\'s command is its own, not the preset\'s', async () => {
    const r = row({ name: 'my-agent', preset: undefined, configured: true, enabled: false })
    install([r], {
      act: async (op) => {
        if (op === 'toggle') throw { data: { detail: 'npx could not download it (ENOTFOUND)', remedy: { kind: 'download' } } }
        return [r]
      },
    })
    await mount()
    await openSheet('my-agent')
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    expect(lead()).toBe(say('gui.agent.fix_download_bare', { agent: 'my-agent', button: 'gui.retry' }))
    expect(note()!.querySelector('.extAgents-cmd')).toBeNull()
  })

  it.each([
    ['sign_in', 'gui.agent.why_sign_in'],
    ['setup', 'gui.agent.why_setup'],
    ['api_key', 'gui.agent.why_api_key'],
    ['download', 'gui.agent.why_download'],
    ['model', 'gui.agent.why_model'],
    ['billing', 'gui.agent.why_billing'],
    ['quota', 'gui.agent.why_quota'],
    ['network', 'gui.agent.why_network'],
    ['silent', 'gui.agent.why_silent'],
    ['upgrade', 'gui.agent.why_upgrade'],
    ['exited', 'gui.agent.why_exited'],
    /* Sent without its two versions, a runtime fix names no Node.js, and the
       card says what the sheet does: a launch that quit. */
    ['runtime', 'gui.agent.why_exited'],
  ])('puts a %s fix on the card as a line in the reader\'s words', async (kind, key) => {
    const r = row({ name: 'Codex', preset: 'codex', configured: false, enabled: false })
    install([r], {
      act: async (op) => {
        if (op === 'connect') throw { data: { detail: 'the English sentence', remedy: { kind, command: 'x' } } }
        return [r]
      },
    })
    await mount()
    await click(buttonOf('Codex'))
    expect(lineOf('Codex')).toBe('gui.agent.short_codex')
    expect(footOf('Codex')).toEqual({ k: 'gui.agent.st_connect_bad', r: key })
    expect(rowNamed('Codex').textContent).not.toContain('the English sentence')
    expect(controlOf('Codex')).toBe('gui.retry')
  })

  /* Qwen Code's fixes are typed at its own prompt: `qwen` alone leaves the
     reader there with nothing saying what next. So the sheet gives the way in
     and the step as two numbered lines, each copyable -- measured on the
     connect a free model's withdrawal refused. */
  it('gives a fix made inside the agent as two numbered steps, each with its own copy', async () => {
    const r = row({ name: 'Qwen Code', preset: 'qwen_code', configured: false, enabled: false })
    const said =
      "sub-agent 'Qwen Code' did not answer a test message, so it was not added: its model provider does not serve " +
      'the model it is set to use'
    install([r], {
      act: async (op) => {
        if (op === 'connect') throw { data: { detail: said, remedy: { kind: 'model', command: 'qwen', then: '/auth' } } }
        return [r]
      },
    })
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
    await mount()
    await openSheet('Qwen Code')
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    expect(lead()).toBe(say('gui.agent.fix_model', { agent: 'Qwen Code', button: 'gui.retry' }))
    const steps = [...note()!.querySelectorAll('.extAgents-steps li')]
    expect(steps.map((li) => li.firstChild!.textContent)).toEqual(['gui.agent.fix_step_run', 'gui.agent.fix_step_type'])
    expect(steps.map((li) => li.querySelector('.extAgents-cmd code')!.textContent)).toEqual(['qwen', '/auth'])
    await click(steps[1]!.querySelector('.extAgents-cmd button'))
    expect(writeText).toHaveBeenCalledWith('/auth')
    expect(raw()!.textContent).toContain(said)
  })

  it('says an agent with no provider yet is set up at its own prompt, in the same two steps', async () => {
    install([
      row({
        name: 'Qwen Code',
        preset: 'qwen_code',
        last_test_ok: false,
        last_test_at_ms: 1,
        last_test_detail: 'it is installed but has no usable credential',
        last_test_remedy: { kind: 'setup', command: 'qwen', then: '/auth' },
      }),
    ])
    await mount()
    await openSheet('Qwen Code')
    /* The note names the press the action bar offers: a connected row's says
       "again", since its last test is why the note is there. */
    expect(title()).toBe(say('gui.agent.bad_setup', { agent: 'Qwen Code' }))
    expect(lead()).toBe(say('gui.agent.fix_setup_then', { agent: 'Qwen Code', button: 'gui.agent.test_again' }))
    expect([...note()!.querySelectorAll('.extAgents-steps code')].map((c) => c.textContent)).toEqual(['qwen', '/auth'])
  })

  it.each([
    ['network', 'qwen hi', 'gui.agent.fix_network'],
    ['silent', 'qwen hi', 'gui.agent.fix_silent'],
    ['upgrade', 'npm i -g @qwen-code/qwen-code@latest', 'gui.agent.fix_upgrade'],
    ['plan', 'https://www.kimi.com/code/#pricing', 'gui.agent.fix_plan'],
    ['config', 'kimi doctor config', 'gui.agent.fix_config'],
  ])('says a %s refusal and puts its one command on a line of its own', async (kind, command, key) => {
    const r = row({ name: 'Qwen Code', preset: 'qwen_code', configured: false, enabled: false })
    install([r], {
      act: async (op) => {
        if (op === 'connect') throw { data: { detail: 'the English sentence', remedy: { kind, command } } }
        return [r]
      },
    })
    await mount()
    await openSheet('Qwen Code')
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    expect(lead()).toBe(say(key, { agent: 'Qwen Code', button: 'gui.retry' }))
    expect([...note()!.querySelectorAll('.extAgents-cmd code')].map((c) => c.textContent)).toEqual([command])
    expect(note()!.querySelector('.extAgents-steps')).toBeNull()
  })

  it.each([
    ['model', 'gui.agent.fix_model_bare'],
    ['billing', 'gui.agent.fix_billing_bare'],
    ['quota', 'gui.agent.fix_quota_bare'],
    ['network', 'gui.agent.fix_network_bare'],
    ['silent', 'gui.agent.fix_silent_bare'],
    ['upgrade', 'gui.agent.fix_upgrade_bare'],
    ['exited', 'gui.agent.fix_exited'],
    ['plan', 'gui.agent.fix_plan_bare'],
    ['config', 'gui.agent.fix_config_bare'],
  ])('says a %s refusal with no command known in a sentence that ends, offering nothing to run', async (kind, key) => {
    const r = row({ name: 'my-agent', preset: undefined, configured: true, enabled: false })
    install([r], {
      act: async (op) => {
        if (op === 'toggle') throw { data: { detail: 'the English sentence', remedy: { kind, then: '/model' } } }
        return [r]
      },
    })
    await mount()
    await openSheet('my-agent')
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    expect(lead()).toBe(say(key, { agent: 'my-agent', button: 'gui.retry' }))
    expect(note()!.querySelector('.extAgents-cmd')).toBeNull()
    expect(raw()!.textContent).toContain('the English sentence')
  })

  /* Measured on Qwen Code 0.24.4 under Node 18.20.8: it dies at import with a
     missing `node:fs` export, a sentence that names no Node.js. The fix is the
     Node.js, so the sheet says which one ran and which one it needs. */
  it.each([
    ['nvm install 22 && nvm alias default 22', 'gui.agent.fix_runtime'],
    ['', 'gui.agent.fix_runtime_bare'],
  ])('says which Node.js ran and which one is needed, with the upgrade when one is known (%s)', async (command, key) => {
    const r = row({ name: 'Qwen Code', preset: 'qwen_code', configured: false, enabled: false })
    install([r], {
      act: async (op) => {
        if (op === 'connect') throw { data: { detail: 'the English sentence', remedy: { kind: 'runtime', command, needs: '22', found: '18.20.8' } } }
        return [r]
      },
    })
    await mount()
    await openSheet('Qwen Code')
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    expect(title()).toBe(say('gui.agent.bad_runtime', { agent: 'Qwen Code' }))
    expect(lead()).toBe(say(key, { agent: 'Qwen Code', button: 'gui.retry', needs: '22', found: '18.20.8' }))
    expect([...note()!.querySelectorAll('.extAgents-cmd code')].map((c) => c.textContent)).toEqual(command ? [command] : [])
    expect(footOf('Qwen Code')).toEqual({ k: 'gui.agent.st_connect_bad', r: 'gui.agent.why_runtime' })
  })

  it('says only that it quit when the versions did not come with the fix', async () => {
    const r = row({ name: 'Qwen Code', preset: 'qwen_code', configured: false, enabled: false })
    install([r], {
      act: async (op) => {
        if (op === 'connect') throw { data: { detail: 'the English sentence', remedy: { kind: 'runtime' } } }
        return [r]
      },
    })
    await mount()
    await openSheet('Qwen Code')
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    /* The title and the card say the same as the sentence, not a Node.js
       they cannot name. */
    expect(title()).toBe(say('gui.agent.bad_exited', { agent: 'Qwen Code' }))
    expect(lead()).toBe(say('gui.agent.fix_exited', { agent: 'Qwen Code', button: 'gui.retry' }))
    expect(footOf('Qwen Code')).toEqual({ k: 'gui.agent.st_connect_bad', r: 'gui.agent.why_exited' })
  })

  it('says a failure with no fix in the reader\'s words too, and folds the server\'s sentence', async () => {
    const r = row({ name: 'Claude Code', preset: 'claude_code', configured: false, enabled: false })
    const said = 'sub-agent did not answer a test message: it did not answer within 180s'
    install([r], { refuse: (op) => (op === 'connect' ? said : null) })
    await mount()
    await openSheet('Claude Code')
    await click([...sheet()!.querySelectorAll('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    /* No fix named, so the server's sentence is the reason, and it is shown as
       it came rather than folded. */
    expect(title()).toBe(say('gui.agent.bad_connect', { agent: 'Claude Code' }))
    expect(lead()).toBe(say('gui.agent.said_connect', { button: 'gui.retry' }))
    expect(note()!.querySelector('.extAgents-cmd')).toBeNull()
    expect(raw()).toBeNull()
    expect(note()!.querySelector('.extAgents-note-said')!.textContent).toBe(said)
    expect(footOf('Claude Code')).toEqual({ k: 'gui.agent.st_connect_bad', r: 'gui.agent.why_open' })
  })

  it('says a refused disconnect did not disconnect, on the card and in the sheet', async () => {
    const r = row({ name: 'Codex', preset: 'codex', configured: true, enabled: true })
    install([r], { refuse: (op) => (op === 'toggle' ? 'subagent not found: Codex' : null) })
    await mount()
    await openSheet('Codex')
    await click(sheetOut())
    expect(sheet()!.querySelector('.extAgents-stat')).toBeNull()
    expect(title()).toBe(say('gui.agent.bad_disconnect', { agent: 'Codex' }))
    expect(lead()).toBe(say('gui.agent.said_disconnect', { button: 'gui.retry' }))
    /* The note names Retry, and Retry is the press at its foot; the row is
       not shown as connected while the refusal stands, so no second
       Disconnect is offered beside it. */
    expect(sheetActs()).toEqual(['gui.retry'])
    expect(sheetOut()).toBeNull()
    expect(footOf('Codex')).toEqual({ k: 'gui.agent.st_disconnect_bad', r: 'gui.agent.why_open' })
  })

  it('says a refused edit was not saved, rather than that the agent did not connect', async () => {
    const r = row({ name: 'Codex', preset: 'codex' })
    install([r], { refuse: (op) => (op === 'model' ? 'model x is not on the menu' : null) })
    await mount()
    await act(async () => {
      await store.setModel(r, 'x')
    })
    expect(footOf('Codex')).toEqual({ k: 'gui.agent.st_save_bad', r: 'gui.agent.why_open' })
    await openSheet('Codex')
    expect(title()).toBe('gui.agent.bad_save')
    expect(lead()).toBe('gui.agent.said_save')
    expect(note()!.querySelector('.extAgents-note-said')!.textContent).toBe('model x is not on the menu')
  })
})

/* An agent launched through npx is absent for want of Node.js, and its own
   installer is the wrong thing to offer: without Node.js there is no npm to run
   it with, and an agent installed some other way still launches through npx. */
describe('an agent that is missing npx', () => {
  const inst = (): Element | null => sheet()?.querySelector('.extAgents-inst') ?? null

  it('offers Node.js, not the agent\'s own installer', async () => {
    install([
      row({ name: 'Claude Code', preset: 'claude_code', configured: false, enabled: false, probe_status: 'missing', probe_missing: 'npx' }),
    ])
    await mount()
    await openSheet('Claude Code')
    expect(inst()!.querySelector('.extAgents-about')!.textContent).toBe(
      'gui.agent.needs_node ' + JSON.stringify({ agent: 'Claude Code', button: 'gui.agent.recheck' }),
    )
    expect(inst()!.querySelector('.extAgents-site')!.getAttribute('href')).toBe('https://nodejs.org')
    expect(inst()!.querySelector('.extAgents-cmd')).toBeNull()
  })

  it('still offers the agent\'s own installer when the agent is what is missing', async () => {
    install([
      row({ name: 'Claude Code', preset: 'claude_code', configured: false, enabled: false, probe_status: 'missing' }),
    ])
    await mount()
    await openSheet('Claude Code')
    expect(inst()!.querySelector('.extAgents-about')).toBeNull()
    expect(inst()!.querySelector('.extAgents-cmd code')!.textContent).toBe('npm install -g @anthropic-ai/claude-code')
  })
})

/* MiniMax Code's product and its CLI are separate installs, and its credential
   needs the desktop app's data directory when one already exists. The catalogue
   adds a sentence to each of those two fixes; these cases hold that sentence to
   the sheet that draws it. */
describe('the MiniMax Code notes', () => {
  const inst = (): Element | null => sheet()?.querySelector('.extAgents-inst') ?? null
  const note = (): Element | null => sheet()?.querySelector('.extAgents-note') ?? null

  it('tells a reader without the CLI that the desktop app does not ship it', async () => {
    install([
      row({ name: 'MiniMax Code', preset: 'minimax_code', configured: false, enabled: false, probe_status: 'missing' }),
    ])
    await mount()
    await openSheet('MiniMax Code')
    expect(inst()!.querySelector('.extAgents-about')!.textContent).toBe('gui.agent.minimax_cli_note')
    expect(inst()!.querySelector('.extAgents-cmd code')!.textContent).toBe(
      'npm install -g @minimax-ai/code --allow-scripts=@minimax-ai/code,better-sqlite3',
    )
  })

  it('adds the desktop data directory to a sign-in fix', async () => {
    install([
      row({
        name: 'MiniMax Code',
        preset: 'minimax_code',
        last_test_ok: false,
        last_test_at_ms: 1,
        last_test_detail: 'Authentication required',
        last_test_remedy: { kind: 'sign_in', command: 'mcode login' },
      }),
    ])
    await mount()
    await openSheet('MiniMax Code')
    expect(note()!.querySelector('.extAgents-about')!.textContent).toBe('gui.agent.minimax_sign_in_note')
  })

  it('leaves the data-directory sentence off a fix that is not about signing in', async () => {
    install([
      row({
        name: 'MiniMax Code',
        preset: 'minimax_code',
        last_test_ok: false,
        last_test_at_ms: 1,
        last_test_detail: 'connection refused',
        last_test_remedy: { kind: 'network', command: 'curl -v https://api.minimax.io' },
      }),
    ])
    await mount()
    await openSheet('MiniMax Code')
    expect(note()).not.toBeNull()
    expect(note()!.querySelector('.extAgents-about')).toBeNull()
  })
})

describe('the model pill', () => {
  const choices = [
    { value: 'v/opus', name: 'Opus', group: 'Anthropic' },
    { value: 'v/sonnet', name: 'Sonnet', group: 'Anthropic' },
    { value: 'o/gpt', name: 'GPT', group: 'OpenAI' },
  ]
  const builtin = (over: Partial<ExtAgentRow> = {}): ExtAgentRow =>
    row({
      name: 'Raven',
      preset: undefined,
      kind: 'builtin',
      builtin: true,
      configured: false,
      probe_status: 'unknown',
      own: true,
      model_source: 'raven',
      ...over,
    })
  const pill = (): HTMLButtonElement | null => sheet()?.querySelector('.extAgents-pm') ?? null

  /* The write can take a minute now that the server proves a new model, and a
     row reading "Testing" beside the model it is leaving reads as though the
     old one is what is being tested. */
  it('shows the model it is switching to while the write is in flight', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    const r = row({ name: 'Coded', kind: 'acp', model_source: 'agent', model: 'v/opus', model_choices: choices })
    const rows = [r]
    install(rows, {
      act: async (op) => {
        if (op === 'model') await gate
        return rows
      },
    })
    await mount()
    await openSheet('Coded')
    expect(pill()!.textContent).toContain('Opus')

    await click(pill())
    await click(modelButton('Sonnet'))

    expect(pill()!.textContent).toContain('Sonnet')
    await act(async () => {
      release()
      await gate
    })
  })

  it('shows the model cleared while the clear is in flight', async () => {
    let release: () => void = () => {}
    const gate = new Promise<void>((resolve) => {
      release = resolve
    })
    const r = row({ name: 'Coded', kind: 'acp', model_source: 'agent', model: 'v/opus', model_choices: choices })
    const rows = [r]
    install(rows, {
      act: async (op) => {
        if (op === 'model') await gate
        return rows
      },
    })
    await mount()
    await openSheet('Coded')

    await click(pill())
    await click(sheet()!.querySelector('.extAgents-modelrestore'))

    expect(pill()!.textContent).not.toContain('Opus')
    expect(pill()!.textContent).toContain('gui.agent.model_own_default')
    await act(async () => {
      release()
      await gate
    })
  })
  const picker = (): HTMLElement | null => sheet()?.querySelector('.model-picker') ?? null
  const modelButton = (label: string): HTMLButtonElement | undefined =>
    [...(picker()?.querySelectorAll<HTMLButtonElement>('.model-picker-model') ?? [])].find((b) => b.textContent!.includes(label))

  it.each(['claude_code', 'minimax_code', 'openclaw', 'antigravity'])('keeps %s native models beside Raven models and sends the explicit provider reference', async preset => {
    const { acts } = install([row({ name: preset, preset, model_source: 'agent', model_choices: choices,
      raven_model_choices: [{ provider: 'custom', model: 'custom/shared', name: 'Raven shared' }] })])
    await mount()
    await openSheet(preset)
    await click(pill())
    expect(picker()!.querySelectorAll('.model-picker-section h3')).toHaveLength(2)
    expect(modelButton('Sonnet')).toBeDefined()
    expect(modelButton('Raven shared')!.querySelector('.model-picker-detail')!.textContent).toBe('custom')
    await click(modelButton('Raven shared'))
    expect(acts).toEqual([['model', preset, { raven_model: { provider: 'custom', model: 'custom/shared' } }]])
  })

  it('enables a Raven menu when the native agent advertises no models', async () => {
    install([row({ model_source: 'agent', model_choices: [],
      raven_model_choices: [{ provider: 'custom', model: 'custom/model', name: 'Configured model' }] })])
    await mount()
    await openSheet('claude_code')
    expect(pill()!.disabled).toBe(false)
    await click(pill())
    expect(modelButton('Configured model')).toBeDefined()
  })

  it('shows and clears a Raven selection without treating its id as an agent model', async () => {
    const { acts } = install([row({ model_source: 'agent', model: null,
      raven_model: { provider: 'custom', model: 'custom/model' },
      raven_model_choices: [{ provider: 'custom', model: 'custom/model', name: 'Configured model' }] })])
    await mount()
    await openSheet('claude_code')
    expect(pill()!.textContent).toContain('Configured model')
    expect(pill()!.querySelector('.extAgents-modelsource')!.textContent).toBe('Raven')
    expect(pill()!.querySelector('.extAgents-modelsource')!.getAttribute('title')).toBe('Raven · custom')
    expect(sheet()!.querySelector('.extAgents-mhelp')!.textContent).toContain('gui.agent.model_direct')
    expect(sheet()!.querySelector('.extAgents-mnote')).toBeNull()
    await click(pill())
    await click([...sheet()!.querySelectorAll('button')].find(b => b.textContent === 'gui.agent.model_restore_native'))
    expect(acts).toEqual([['model', 'claude_code', { clear_model: true }]])
  })

  it.each(['raven', 'native', 'clear'])('uses the new %s pick after a failed preset connect', async selection => {
    const first = { provider: 'first', model: 'first/claude-sonnet-4-5' }
    const second = { provider: 'second', model: 'second/claude-sonnet-4-5' }
    const preset = row({ configured: false, enabled: false, model_source: 'agent', model_choices: choices,
      raven_model_choices: [{ ...first, name: 'First' }, { ...second, name: 'Second' }] })
    const { acts } = install([preset], { refuse: op => op === 'connect' ? 'wrong key' : null })
    await mount()
    await openSheet(preset.name)
    await click(pill())
    await click(modelButton('First'))
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(sheetActs()).toEqual(['gui.retry'])
    await click(pill())
    await click(selection === 'clear' ? sheet()!.querySelector('.extAgents-modelrestore')
      : modelButton(selection === 'raven' ? 'Second' : 'Sonnet'))
    await click(sheet()!.querySelector('.extAgents-act button'))
    const expected = selection === 'raven' ? { raven_model: second } : selection === 'native' ? { model: 'v/sonnet' } : {}
    expect(acts).toEqual([['connect', preset.name, { raven_model: first }], ['connect', preset.name, expected]])
  })

  it('refreshes the preset menu without committing or losing its Raven draft', async () => {
    const ref = { provider: 'custom', model: 'custom/selected' }
    const models = [{ ...ref, name: 'Selected' }]
    const preset = row({ configured: false, enabled: false, model_source: 'agent', raven_model_choices: models })
    const requests: ExtAgentRow[] = []
    install([preset], { refreshMenus: async (r, force) => {
      if (force) requests.push(r)
      const fresh = { provider: 'custom', model: 'custom/new', name: 'New option' }
      return { ok: true, detail: '', models: [], ravenModels: force ? [...models, fresh] : models, effortChoices: [] }
    } })
    await mount()
    await openSheet(preset.name)
    await click(pill())
    await click(modelButton('Selected'))
    await click(pill())
    await click(sheet()!.querySelector('.extAgents-mrf'))
    expect(modelButton('New option')).toBeDefined()
    expect(requests).toHaveLength(1)
    expect(requests[0]!.raven_model).toBeFalsy()
    expect(store.get().pickedRaven[preset.name]).toEqual(ref)
  })

  it('clears a local Raven draft and hides Raven models when Runs on changes to a machine', async () => {
    const original = row({ configured: false, enabled: false, model_source: 'agent', model_choices: choices,
      raven_model_choices: [{ provider: 'custom', model: 'custom/model', name: 'Configured model' }] })
    const { acts } = install([original], { machines: [mrow({ node_version: '0.2.4', node_current: true, state: 'idle' })] })
    await mount()
    await openSheet(original.name)
    act(() => store.pickRavenModel(original, { provider: 'custom', model: 'custom/model' }))
    const where = sheet()!.querySelector<HTMLSelectElement>('select[aria-label="gui.machine.where"]')!
    await act(async () => {
      where.value = 'box'
      where.dispatchEvent(new Event('change', { bubbles: true }))
    })
    expect(store.get().pickedRaven[original.name]).toBeUndefined()
    expect(pill()).toBeNull()
    expect(modelButton('Configured model')).toBeUndefined()
    await act(async () => store.connectRow(original))
    expect(acts).toEqual([['connect', original.name, { machine: 'box' }]])
  })

  it('syncs the selected device without inference and drops a failed gateway retry on a machine change', async () => {
    const original = row({ name: 'OpenCode', preset: 'opencode', configured: false, enabled: false,
      model_source: 'agent', gateway_choices: [] })
    const route = { provider: 'custom', model: 'custom/sample', agent_protocol: 'chat', upstream_protocol: 'chat',
      key_id: 'demo', key_version: 2, binding_id: 'verified', revision: 4, capabilities: ['tools'] }
    const gatewayMenu = vi.fn(async () => ({ gateway_choices: [route], gateway_status: {
      key_id: '', key_version: null, connection: 'disconnected' as const, upstream: 'unreachable' as const,
      last_sync_ms: 10, revocation: 'pending' as const, issuance_stopped: false, shared_key: true, provider_disabled: false,
    } }))
    const { acts } = install([original], { machines: [mrow()], gatewayMenu, refuse: () => 'unavailable' })
    await mount()
    await openSheet(original.name)
    act(() => store.setWhere(original.name, 'box', ''))
    await click([...sheet()!.querySelectorAll('button')].find(b => b.textContent === 'gui.agent.model_sync'))
    expect(gatewayMenu).toHaveBeenCalledWith('OpenCode', false, 'box')
    expect(sheet()!.textContent).toContain('gui.agent.model_pending')
    expect(sheet()!.textContent).toContain('gui.agent.model_disconnected')
    expect(sheet()!.textContent).toContain('gui.agent.model_unreachable')
    const select = sheet()!.querySelector<HTMLSelectElement>('select[aria-label="gui.agent.model_gateway"]')!
    act(() => {
      select.value = 'verified'
      select.dispatchEvent(new Event('change', { bubbles: true }))
    })
    expect(acts).toEqual([])
    expect(sheet()!.textContent).toContain('gui.agent.model_disconnected')
    expect(sheet()!.textContent).not.toContain('gui.agent.model_pending')
    expect(sheet()!.textContent).not.toContain('gui.agent.model_unreachable')
    await act(async () => store.connectRow(original))
    expect(acts).toEqual([['connect', 'OpenCode', { machine: 'box', raven_model_transport: 'gateway',
      gateway_binding_id: 'verified', raven_model: { model: 'custom/sample', provider: 'custom' } }]])
    expect(store.get().failed.OpenCode).toBeDefined()
    act(() => store.setWhere(original.name, '', ''))
    expect(store.get().pickedRaven.OpenCode).toBeUndefined()
    expect(store.get().failed.OpenCode).toBeUndefined()
    act(() => store.retry(original))
    expect(acts).toHaveLength(1)
  })

  it('discards a delayed gateway menu from another device', async () => {
    const original = row({ name: 'OpenCode', preset: 'opencode', configured: false, enabled: false,
      model_source: 'agent', gateway_choices: [] })
    let finish!: (menu: { gateway_unavailable: string }) => void
    install([original], { machines: [mrow()], gatewayMenu: () => new Promise(resolve => { finish = resolve }) })
    await mount()
    await openSheet(original.name)
    act(() => store.setWhere(original.name, 'box', ''))
    await click([...sheet()!.querySelectorAll('button')].find(b => b.textContent === 'gui.agent.model_sync'))
    act(() => store.setWhere(original.name, '', ''))
    await act(async () => finish({ gateway_unavailable: 'stale remote error' }))
    expect(sheet()!.textContent).not.toContain('stale remote error')
  })

  it('ignores a stale Raven pick after selecting a remote machine and permits it again locally', () => {
    const original = row({ configured: false, enabled: false })
    const reference = { provider: 'custom', model: 'custom/model' }
    store.setWhere(original.name, 'box', '/workspace')
    store.pickRavenModel(original, reference)
    expect(store.get().pickedRaven[original.name]).toBeUndefined()
    store.setWhere(original.name, '', '')
    store.pickRavenModel(original, reference)
    expect(store.get().pickedRaven[original.name]).toEqual(reference)
  })

  it('invalidates an agent-native draft when Runs on changes', () => {
    const original = row({ configured: false, enabled: false })
    store.pickModel(original, 'native-model')
    store.setWhere(original.name, 'box', '/workspace')
    expect(store.get().picked[original.name]).toBeUndefined()
  })

  it.each(['raven', 'native', 'clear'])('discards native refresh errors after a draft %s selection', async selection => {
    const original = row({ configured: false, enabled: false, model_source: 'agent' })
    let finish!: (value: Awaited<ReturnType<ExtAgentsSource['refreshMenus']>>) => void
    install([original], { refreshMenus: () => new Promise(resolve => { finish = resolve }) })
    store.set({ rows: [original] })
    const pending = store.refreshMenus(original)
    if (selection === 'raven') store.pickRavenModel(original, { provider: 'custom', model: 'model' })
    else if (selection === 'native') store.pickModel(original, 'native')
    else store.clearPicked(original.name)
    finish({ ok: false, detail: 'Native login required', models: [], effortChoices: [] })
    await pending
    expect(store.get().menusFailed).toEqual({})
    expect(store.get().menusBusy).toEqual([])
  })

  it.each(['changed', 'native', 'source', 'rejected'])(
    'discards a stale refresh after the model or source is %s', async scenario => {
      const original = row({ model_source: 'agent', raven_model: { provider: 'custom', model: 'old' } })
      let complete!: (value: Awaited<ReturnType<ExtAgentsSource['refreshMenus']>>) => void
      let reject!: (reason: Error) => void
      install([original], { refreshMenus: () => new Promise((yes, no) => { complete = yes; reject = no }) })
      store.set({ rows: [original] })
      const pending = store.refreshMenus(original)
      const changed = { ...original, raven_model: scenario === 'native' ? null : { provider: 'custom', model: 'new' } }
      store.set({ rows: [changed] })
      if (scenario === 'source') install([changed])
      if (scenario === 'rejected') reject(new Error('Old binding failed'))
      else complete({ ok: false, detail: 'Old binding failed', ravenUnavailable: 'Old binding failed',
        ravenModels: [], models: [], effortChoices: [] })
      await pending
      expect(store.get().rows[0]!.raven_model_unavailable).toBeUndefined()
      expect(store.get().menusFailed).toEqual({})
      expect(store.get().menusBusy).toEqual([])
    })

  it('does not let an old refresh clear a new refresh busy state', async () => {
    const original = row({ model_source: 'agent', raven_model: { provider: 'custom', model: 'old' } })
    const finish: Array<(value: Awaited<ReturnType<ExtAgentsSource['refreshMenus']>>) => void> = []
    install([original], { refreshMenus: () => new Promise(resolve => { finish.push(resolve) }) })
    store.set({ rows: [original] })
    const first = store.refreshMenus(original)
    const changed = { ...original, raven_model: { provider: 'custom', model: 'new' } }
    store.set({ rows: [changed] })
    const second = store.refreshMenus(changed)
    finish[0]!({ ok: false, detail: 'Old failure', ravenUnavailable: 'Old failure', models: [], effortChoices: [] })
    await first
    expect(store.get().menusBusy).toEqual([original.name])
    finish[1]!({ ok: true, detail: '', ravenUnavailable: '', models: [], effortChoices: [] })
    await second
    expect(store.get().rows[0]!.raven_model_unavailable).toBe('')
    expect(store.get().menusBusy).toEqual([])
  })

  it('updates the bound-model failure after refresh and clears it after the provider is repaired', async () => {
    let unavailable = 'The model is not configured under the selected Raven provider.'
    const reference = { provider: 'custom', model: 'custom/model' }
    install([row({ model_source: 'agent', raven_model: reference })], {
      refreshMenus: async () => ({ ok: !unavailable, detail: unavailable, ravenUnavailable: unavailable,
        ravenModels: unavailable ? [] : [{ ...reference, name: 'Repaired model' }], models: choices, effortChoices: [] }),
    })
    await mount()
    await openSheet('claude_code')
    await click(pill())
    await click(sheet()!.querySelector('.extAgents-mrf'))
    expect(sheet()!.querySelector('.extAgents-mnote')!.textContent).toContain(unavailable)
    expect(pill()!.textContent).toContain('custom/model')
    unavailable = ''
    await click(sheet()!.querySelector('.extAgents-mrf'))
    expect(sheet()!.querySelector('.extAgents-mnote')).toBeNull()
    expect(pill()!.textContent).toContain('Repaired model')
  })

  it('shows model and source on the existing card without opening the sheet', async () => {
    install([row({ model_source: 'agent', raven_model: { provider: 'custom', model: 'custom/model' },
      raven_model_choices: [{ provider: 'custom', model: 'custom/model', name: 'Configured model' }] })])
    await mount()
    const summary = document.querySelector('.extAgents-cmodel')!
    expect(summary.textContent).toBe('Raven · custom · Configured model')
    expect(summary.getAttribute('title')).toBe(summary.textContent)
  })

  it('is not drawn for a server that has no model field', async () => {
    install([row()])
    await mount()
    await openSheet('claude_code')
    expect(sheet()!.querySelector('.extAgents-pill')).toBeNull()
  })

  it('says a third party runs on its own default, opens the menu it advertised, and sends the pick verbatim', async () => {
    const { acts } = install([row({ model_source: 'agent', model_choices: choices })])
    await mount()
    await openSheet('claude_code')
    expect(pill()!.textContent).toBe('gui.agent.model_own_default')
    expect(pill()!.disabled).toBe(false)
    expect(sheet()!.querySelector('.extAgents-mx')).toBeNull()
    await click(pill())
    expect(modelButton('Sonnet')).toBeDefined()
    expect(modelButton('GPT')).toBeDefined()
    expect(picker()!.closest('.extAgents-fld')).toBeNull()
    expect(picker()!.previousElementSibling!.contains(pill())).toBe(true)
    await click(modelButton('Sonnet'))
    expect(picker()).toBeNull()
    expect(acts).toEqual([['model', 'claude_code', { model: 'v/sonnet' }]])
  })

  /* An acp agent's menu moves without its launch config moving -- Mira adds
     the reader's provider profiles to its catalog -- and the row carries only
     the menu its last handshake measured. Opening the picker is the reader
     looking, so that is when it is read again. */
  it('re-reads the menu when the picker opens, and fills in a group it did not have', async () => {
    const calls: Array<[string, boolean]> = []
    const r = row({ model_source: 'agent', model_choices: choices })
    install([r], {
      refreshMenus: async (row, force) => {
        calls.push([row.name, !!force])
        return {
          ok: true,
          detail: '',
          models: [...choices, { value: 'profile:x', name: 'deepseek-flash', group: 'Own key' }],
          effortChoices: [],
        }
      },
    })
    await mount()
    await openSheet('claude_code')

    await click(pill())
    await act(async () => {})

    expect(calls).toEqual([['claude_code', false]])
    expect(modelButton('Sonnet')).toBeDefined()
    expect(modelButton('deepseek-flash')).toBeDefined()
  })

  it('forces a re-read from the picker footer without selecting a model', async () => {
    const calls: boolean[] = []
    const r = row({ model_source: 'agent', model_choices: choices })
    install([r], {
      refreshMenus: async (_row, force) => {
        calls.push(!!force)
        return {
          ok: true,
          detail: '',
          models: [...choices, { value: 'profile:x', name: 'deepseek-flash', group: 'Own key' }],
          effortChoices: [],
        }
      },
    })
    await mount()
    await openSheet('claude_code')

    await click(pill())
    const refresh = picker()!.querySelector('.model-picker-footer .extAgents-mrf')
    expect(refresh).toBeTruthy()
    expect(sheet()!.querySelector('.extAgents-head .extAgents-mrf')).toBeNull()
    await click(refresh)
    await act(async () => {})

    expect(calls).toEqual([false, true])
    expect(modelButton('deepseek-flash')).toBeDefined()
  })

  it('keeps the recorded menu when the re-read fails, and says why', async () => {
    const r = row({ model_source: 'agent', model_choices: choices })
    install([r], {
      refreshMenus: async () => ({
        ok: false,
        detail: 'the Mira host is down',
        models: choices,
        effortChoices: [],
      }),
    })
    await mount()
    await openSheet('claude_code')

    await click(pill())
    await click(sheet()!.querySelector('.extAgents-mrf'))
    await act(async () => {})

    expect(sheet()!.textContent).toContain(
      'gui.agent.model_refresh_failed ' + JSON.stringify({ detail: 'the Mira host is down' }),
    )
    expect(modelButton('Sonnet')).toBeDefined()
  })

  it('offers the agent\'s reasoning effort as its own field, and writes the pick or the clear', async () => {
    const { acts } = install([
      row({
        model_source: 'agent',
        model_choices: choices,
        effort: 'low',
        effort_choices: [
          { value: 'low', name: 'Low' },
          { value: 'high', name: 'High' },
          { value: 'default', name: 'Default' },
        ],
      }),
    ])
    setTranslator(key => key === 'gui.agent.effort_default_short' ? 'Default' : key === 'gui.agent.model_source_agent' ? 'Agent' : key)
    await mount()
    await openSheet('claude_code')

    expect(sheet()!.querySelector('.extAgents-rungs')).toBeNull()
    const select = sheet()!.querySelector<HTMLSelectElement>('.extAgents-effort')!
    expect(select).toBeTruthy()
    expect(select.value).toBe('low')
    expect([...select.options].map((o) => o.textContent)).toEqual([
      'Default',
      'Low',
      'High',
      'Default · Agent',
    ])

    const pick = async (value: string): Promise<void> => {
      const box = sheet()!.querySelector<HTMLSelectElement>('.extAgents-effort')!
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(box, value)
        box.dispatchEvent(new Event('change', { bubbles: true }))
      })
    }
    await pick('high')
    await pick('default')
    await pick('')
    expect(acts).toEqual([
      ['effort', 'claude_code', { effort: 'high' }],
      ['effort', 'claude_code', { effort: 'default' }],
      ['effort', 'claude_code', { clear_effort: true }],
    ])
  })

  it('keeps a Raven-owned agent short effort ladder and writes the pick or the clear', async () => {
    const { acts } = install([
      row({
        name: 'Raven-Code', preset: undefined, kind: 'acp', own: true,
        model_source: 'agent',
        model_choices: choices,
        effort: 'high',
        effort_choices: [
          { value: 'low', name: 'Low' },
          { value: 'high', name: 'High' },
          { value: 'max', name: 'Max' },
        ],
      }),
    ])
    await mount()
    await openSheet('Raven-Code')
    expect(sheet()!.querySelector('.extAgents-effort')).toBeNull()
    const rungs = (): HTMLButtonElement[] => [...sheet()!.querySelectorAll<HTMLButtonElement>('.extAgents-rungs button')]
    expect(rungs().map((b) => b.textContent)).toEqual(['gui.agent.effort_default_short', 'Low', 'High', 'Max'])
    expect(rungs().map((b) => b.getAttribute('aria-pressed'))).toEqual(['false', 'false', 'true', 'false'])
    expect(rungs()[0]!.title).toBe('gui.agent.effort_default')
    /* The rung already on is no write. */
    await click(rungs()[2])
    await click(rungs()[3])
    await click(rungs()[0])
    expect(acts).toEqual([
      ['effort', 'Raven-Code', { effort: 'max' }],
      ['effort', 'Raven-Code', { clear_effort: true }],
    ])
  })

  /* The cap counts the agent's own rungs; the Default segment rides on top.
     Four offered rungs are the last that fit, and draw as five buttons. */
  it('keeps four offered rungs plus Default for a Raven-owned agent', async () => {
    install([
      row({
        name: 'Raven-Code', preset: undefined, kind: 'acp', own: true,
        model_source: 'agent',
        model_choices: choices,
        effort: 'low',
        effort_choices: ['low', 'medium', 'high', 'max'].map((value) => ({ value, name: value })),
      }),
    ])
    await mount()
    await openSheet('Raven-Code')
    expect(sheet()!.querySelector('.extAgents-effort')).toBeNull()
    const rungs = [...sheet()!.querySelectorAll<HTMLButtonElement>('.extAgents-rungs button')]
    expect(rungs.map((b) => b.textContent)).toEqual([
      'gui.agent.effort_default_short',
      'low',
      'medium',
      'high',
      'max',
    ])
    expect(rungs.map((b) => b.getAttribute('aria-pressed'))).toEqual(['false', 'true', 'false', 'false', 'false'])
  })

  it('keeps the select for a ladder with more rungs than one row holds', async () => {
    install([
      row({
        model_source: 'agent',
        model_choices: choices,
        effort_choices: ['minimal', 'low', 'medium', 'high', 'xhigh'].map((value) => ({ value, name: value })),
      }),
    ])
    await mount()
    await openSheet('claude_code')
    expect(sheet()!.querySelector('.extAgents-rungs')).toBeNull()
    expect([...sheet()!.querySelector<HTMLSelectElement>('.extAgents-effort')!.options].map((o) => o.value)).toEqual([
      '',
      'minimal',
      'low',
      'medium',
      'high',
      'xhigh',
    ])
  })

  it('uses the compact effort select even for a short third-party ladder', async () => {
    install([row({ model_source: 'agent', model_choices: choices,
      effort_choices: [{ value: 'low', name: 'Low' }, { value: 'high', name: 'High' }] })])
    await mount()
    await openSheet('claude_code')
    expect(sheet()!.querySelector('.extAgents-rungs')).toBeNull()
    const select = sheet()!.querySelector<HTMLSelectElement>('.extAgents-effort')!
    expect([...select.options].map(o => o.value)).toEqual(['', 'low', 'high'])
    expect(select.options[0]!.textContent).toBe('gui.agent.effort_default_short')
  })

  it('leaves effort to the row Connect writes, not to the preset', async () => {
    install([
      row({
        configured: false,
        model_source: 'agent',
        model_choices: choices,
        effort_choices: [{ value: 'high', name: 'High' }],
      }),
    ])
    await mount()
    await openSheet('claude_code')
    expect(sheet()!.querySelector('.extAgents-effort')).toBeNull()
  })

  /* A menu can move under a stored pick: the row still sends the rung, and the
     select is controlled by it. With no option carrying that value the browser
     draws blank, which reads as "the agent's own" -- the one thing the row is
     not on. */
  it('draws a stored effort the menu no longer offers, rather than a blank select', async () => {
    install([
      row({
        model_source: 'agent',
        model_choices: choices,
        effort: 'max',
        effort_choices: [{ value: 'low', name: 'Low' }],
      }),
    ])
    await mount()
    await openSheet('claude_code')

    const select = sheet()!.querySelector<HTMLSelectElement>('.extAgents-effort')!
    expect(select.value).toBe('max')
    expect([...select.options].map((o) => o.textContent)).toEqual(['gui.agent.effort_default_short', 'Low', 'max'])
  })

  it('lets a bound row clear a saved effort even when no levels are available', async () => {
    const { acts } = install([row({
      model_source: 'agent', model_choices: choices, effort: 'high', effort_choices: [],
      raven_model: { provider: 'custom', model: 'custom/gpt-4.1' },
    })])
    await mount()
    await openSheet('claude_code')
    const select = sheet()!.querySelector<HTMLSelectElement>('.extAgents-effort')!
    expect([...select.options].map(o => o.value)).toEqual(['', 'high'])
    expect(select.value).toBe('high')
    await act(async () => {
      select.value = ''
      select.dispatchEvent(new Event('change', { bubbles: true }))
    })
    expect(acts).toEqual([['effort', 'claude_code', { clear_effort: true }]])
  })

  it('draws no effort field for an agent that advertises none', async () => {
    install([row({ model_source: 'agent', model_choices: choices })])
    await mount()
    await openSheet('claude_code')
    expect(sheet()!.querySelector('.extAgents-effort')).toBeNull()
  })

  it.each([false, true])('keeps OpenCode effort hidden without advertised levels, with Raven binding %s', async bound => {
    const reference = { provider: 'custom', model: 'custom/gpt-4.1' }
    const models = [{ value: 'native-local/gpt-4.1', name: 'Native GPT-4.1', group: '' }]
    const ravenModels = [{ ...reference, name: 'Raven GPT-4.1' }]
    const { acts } = install([row({ name: 'OpenCode', preset: 'opencode', kind: 'acp', model_source: 'agent',
      model_choices: models, raven_model: bound ? reference : null, raven_model_choices: ravenModels, effort_choices: [] })], {
      refreshMenus: async () => ({ ok: true, detail: '', models, ravenModels, effortChoices: [] }),
    })
    await mount()
    await openSheet('OpenCode')
    expect(sheet()!.textContent).not.toContain('gui.agent.effort_label')
    expect(pill()!.textContent).toContain(bound ? 'Raven GPT-4.1' : 'gui.agent.model_own_default')
    await click(pill())
    expect(modelButton('Native GPT-4.1')).toBeDefined()
    expect(modelButton('Raven GPT-4.1')).toBeDefined()
    expect(sheet()!.textContent).not.toContain('gui.agent.effort_label')
    expect(acts).toEqual([])
  })

  it('a menuless row can still be re-read, and the pill opens once it has a menu', async () => {
    const r = row({ model_source: 'agent', model_choices: [] })
    install([r], {
      refreshMenus: async () => ({ ok: true, detail: '', models: choices, effortChoices: [] }),
    })
    await mount()
    await openSheet('claude_code')
    expect(pill()!.disabled).toBe(true)

    await click(sheet()!.querySelector('.extAgents-mrf'))
    await act(async () => {})

    expect(pill()!.disabled).toBe(false)
    await click(pill())
    expect(modelButton('Sonnet')).toBeDefined()
  })

  it('shows the chosen model by the name the agent gave it, and clears back to the default', async () => {
    const { acts } = install([row({ model_source: 'agent', model_choices: choices, model: 'v/sonnet' })])
    await mount()
    await openSheet('claude_code')
    expect(pill()!.querySelector('.extAgents-mid')!.textContent).toBe('Sonnet')
    expect(pill()!.querySelector('.extAgents-modelsource')!.textContent).toBe('gui.agent.model_source_agent')
    expect(pill()!.querySelector('.extAgents-modelsource')!.getAttribute('title')).toBe('Anthropic')
    await click(pill())
    await click(picker()!.querySelector('.extAgents-modelrestore'))
    expect(acts).toEqual([['model', 'claude_code', { clear_model: true }]])
  })

  /* A preset that is not on the roster has no entry of its own: the server
     answers an update for a name it does not hold with "no configured
     sub-agent named ...", so a pick made on one waits for the add that writes
     the row -- the same way the family drawer's pick waits. */
  it('holds the model picked on a preset that is not on the roster, for its connect to carry', async () => {
    const { acts } = install([
      row({
        name: 'OpenCode',
        preset: 'opencode',
        configured: false,
        enabled: false,
        model_source: 'agent',
        model_choices: choices,
      }),
    ])
    await mount()
    await openSheet('OpenCode')
    await click(pill())
    await click(modelButton('Sonnet'))
    /* No write: there is no row of that name to update yet. */
    expect(acts).toEqual([])
    /* The pill shows the pick, so the reader sees where it went. */
    expect(pill()!.querySelector('.extAgents-mid')!.textContent).toBe('Sonnet')
    /* The connect carries it: one write that lands the agent and its model. */
    const go = [...sheet()!.querySelectorAll<HTMLButtonElement>('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect')!
    await click(go)
    expect(acts).toEqual([['connect', 'OpenCode', { model: 'v/sonnet' }]])
  })

  it("draws the built-in row on raven's own connected providers and sends the provider with the pick", async () => {
    hostModels.providers = [
      { id: 'openrouter', name: 'OpenRouter', models: ['anthropic/claude-sonnet-5'], on: true },
      { id: 'dark', name: 'Not connected', models: ['x'], on: false },
    ]
    const { acts } = install([builtin()])
    await mount()
    await openSheet('Raven')
    expect(pill()!.textContent).toBe('gui.agent.model_follow')
    await click(pill())
    expect(picker()!.textContent).toContain('OpenRouter')
    expect(picker()!.textContent).not.toContain('Not connected')
    await click(modelButton('anthropic/claude-sonnet-5'))
    expect(acts).toEqual([['model', 'Raven', { model: 'anthropic/claude-sonnet-5', provider: 'openrouter' }]])
  })

  it('splits a stored host id into the model and the provider it is stored under', async () => {
    hostModels.providers = [{ id: 'openrouter', name: 'OpenRouter', models: ['anthropic/claude-sonnet-5'], on: true }]
    install([builtin({ model: 'openrouter/anthropic/claude-sonnet-5' })])
    await mount()
    await openSheet('Raven')
    expect(pill()!.querySelector('.extAgents-mid')!.textContent).toBe('anthropic/claude-sonnet-5')
    expect(pill()!.querySelector('.extAgents-mpv')!.textContent).toBe('OpenRouter')
    expect(sheet()!.querySelector('.extAgents-mx')).not.toBeNull()
  })

  it('matches a stored prefix to the host provider it spells with a hyphen', async () => {
    /* `stored_model_id` writes the public spelling (`openai-codex`); `model.options`
       keys the same provider by its config slug (`openai_codex`). */
    hostModels.providers = [{ id: 'openai_codex', name: 'OpenAI Codex', models: ['gpt-5-codex'], on: true }]
    install([builtin({ model: 'openai-codex/gpt-5-codex' })])
    await mount()
    await openSheet('Raven')
    expect(pill()!.querySelector('.extAgents-mid')!.textContent).toBe('gpt-5-codex')
    expect(pill()!.querySelector('.extAgents-mpv')!.textContent).toBe('OpenAI Codex')
    await click(pill())
    const current = picker()!.querySelector('.model-picker-model[aria-pressed="true"]')
    expect(current?.textContent).toContain('gpt-5-codex')
  })

  it('offers no typed id: the write takes the menu exactly, and adds to nothing', async () => {
    install([row({ model_source: 'agent', model_choices: choices })])
    await mount()
    await openSheet('claude_code')
    await click(pill())
    await typeInto(picker()!.querySelector('input'), 'brand-new-model')
    expect(picker()!.querySelector('.model-picker-add')).toBeNull()
  })

  it('asks for the host list once when it has not landed yet', async () => {
    hostModels.providers = []
    hostModels.loads = 0
    install([builtin()])
    await mount()
    await openSheet('Raven')
    await click(pill())
    expect(hostModels.loads).toBe(1)
    expect(picker()!.textContent).toContain('gui.agent.model_no_provider')
  })

  it("wears a disabled pill for a row with no menu and none of raven's to fall back on", async () => {
    install([
      row({ name: 'Coder', preset: undefined, kind: 'cli', model_source: 'fixed' }),
      row({ name: 'codex', preset: 'codex', kind: 'acp', model_source: 'agent', model_choices: [] }),
    ])
    await mount()
    await openSheet('Coder')
    expect(pill()!.textContent).toBe('gui.agent.model_managed')
    expect(pill()!.disabled).toBe(true)
    await openSheet('codex')
    expect(sheetName()).toBe('codex')
    expect(pill()!.textContent).toBe('gui.agent.model_managed')
    expect(pill()!.disabled).toBe(true)
  })

  it("lets one of raven's own rows that advertised no menu pick from raven's providers", async () => {
    /* The server sends `raven` for such a row: it runs on this raven's
       catalogue, so "follows the main Raven" is where it starts, not where it
       is stuck. */
    hostModels.providers = [{ id: 'openrouter', name: 'OpenRouter', models: ['z-ai/glm-5.3-flash'], on: true }]
    const { acts } = install([
      row({ name: 'Raven-Code', preset: undefined, kind: 'acp', own: true, model_source: 'raven', model_choices: [] }),
    ])
    await mount()
    await openSheet('Raven-Code')
    expect(pill()!.textContent).toBe('gui.agent.model_follow')
    expect(pill()!.disabled).toBe(false)
    await click(pill())
    expect(picker()!.textContent).toContain('OpenRouter')
    await click(modelButton('z-ai/glm-5.3-flash'))
    expect(acts).toEqual([['model', 'Raven-Code', { model: 'z-ai/glm-5.3-flash', provider: 'openrouter' }]])
  })

  it("keeps a row's own model in its column when the catalogue no longer lists it", async () => {
    /* The reason the ACP option builder prepends a `Current` group, and the
       reason this picker needs the same: the stored id can leave the catalogue
       -- the provider stopped listing it, a key was removed and re-added with a
       shorter list -- and a picker that dropped it would open with nothing
       marked while the pill beside it still names it. */
    hostModels.providers = [{ id: 'deepseek', name: 'DeepSeek', models: ['deepseek-v4-pro'], configured: ['deepseek-v4-pro'], on: true }]
    install([
      row({
        name: 'Raven-Code',
        preset: undefined,
        kind: 'acp',
        own: true,
        model_source: 'raven',
        model_choices: [],
        model: 'deepseek/retired-v3',
      }),
    ])
    await mount()
    await openSheet('Raven-Code')
    await click(pill())

    expect(modelButton('retired-v3')).toBeDefined()
    expect(modelButton('deepseek-v4-pro')).toBeDefined()
  })

  it("offers one of raven's own the column the composer offers, shortlist and all", async () => {
    /* A connected vendor with nothing added yet: the composer's column falls
       back to the registry's shortlist, and this picker read the added list
       alone -- a vendor with four models on one and none on the other. */
    hostModels.providers = [
      { id: 'gemini', name: 'Gemini', models: ['gemini-2.5-pro', 'gemini-2.5-flash'], configured: [], on: true },
      { id: 'deepseek', name: 'DeepSeek', models: ['deepseek-v4-pro', 'deepseek-v4-flash'], configured: ['deepseek-v4-pro'], on: true },
    ]
    const { acts } = install([
      row({ name: 'Raven-Code', preset: undefined, kind: 'acp', own: true, model_source: 'raven', model_choices: [] }),
    ])
    await mount()
    await openSheet('Raven-Code')
    await click(pill())
    expect(picker()!.textContent).toContain('Gemini')
    expect(modelButton('gemini-2.5-pro')).toBeDefined()
    expect(modelButton('gemini-2.5-flash')).toBeDefined()
    await click([...picker()!.querySelectorAll('.model-picker-prov')].find((b) => b.textContent!.includes('DeepSeek')))
    expect(modelButton('deepseek-v4-pro')).toBeDefined()
    expect(modelButton('deepseek-v4-flash')).toBeUndefined()
    await click(modelButton('deepseek-v4-pro'))
    expect(acts).toEqual([['model', 'Raven-Code', { model: 'deepseek-v4-pro', provider: 'deepseek' }]])
  })

  it("draws a host id one of raven's own kept across a re-measure under the provider it is stored on", async () => {
    /* The pick was made while the row's menu was empty and its rule `raven`;
       the handshake behind the page has given it one since, so it reads under
       `agent` now. The stored value did not move, and it is still what the row
       dispatches with, so neither does the way it is drawn. */
    hostModels.providers = [{ id: 'openrouter', name: 'OpenRouter', models: ['anthropic/claude-opus-5'], on: true }]
    const { acts } = install([
      row({
        name: 'Raven-Code',
        preset: undefined,
        kind: 'acp',
        own: true,
        model_source: 'agent',
        model_choices: choices,
        model: 'openrouter/anthropic/claude-opus-5',
      }),
    ])
    await mount()
    await openSheet('Raven-Code')
    expect(pill()!.querySelector('.extAgents-mid')!.textContent).toBe('anthropic/claude-opus-5')
    expect(pill()!.querySelector('.extAgents-mpv')!.textContent).toBe('OpenRouter')
    await click(sheet()!.querySelector('.extAgents-mx'))
    expect(acts).toEqual([['model', 'Raven-Code', { clear_model: true }]])
  })

  it("says a product on its own key manages its own model, not that it follows", async () => {
    /* One of raven's own, so `own` is set -- but its folder carries the chat
       credential its launcher branches on, which is the one case where an own
       row does not inherit the host's model at all. The server says so with
       `fixed`, and ownership must not draw over it. */
    hostModels.providers = [{ id: 'openrouter', name: 'OpenRouter', models: ['anthropic/claude-opus-5'], on: true }]
    install([
      row({ name: 'Raven-Research', preset: undefined, kind: 'acp', own: true, vendored: true, model_source: 'fixed' }),
    ])
    await mount()
    await openSheet('Raven-Research')
    expect(pill()!.textContent).toBe('gui.agent.model_managed')
    expect(pill()!.disabled).toBe(true)
    expect(sheet()!.querySelector('.extAgents-mx')).toBeNull()
  })

  it("does not show an endpoint's configured model as a pick, and still lets a menuless acp row clear one", async () => {
    const { acts } = install([
      row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', model_source: 'fixed', model: 'miro-1' }),
      row({ name: 'quiet', preset: undefined, kind: 'acp', model_source: 'agent', model_choices: [], model: 'v/old' }),
    ])
    await mount()
    await openSheet('mirothinker')
    expect(pill()!.textContent).toBe('gui.agent.model_managed')
    expect(sheet()!.querySelector('.extAgents-mx')).toBeNull()
    await openSheet('quiet')
    expect(sheetName()).toBe('quiet')
    expect(pill()!.querySelector('.extAgents-mid')!.textContent).toBe('v/old')
    expect(pill()!.disabled).toBe(false)
    await click(pill())
    await click(picker()!.querySelector('.extAgents-modelrestore'))
    expect(acts).toEqual([['model', 'quiet', { clear_model: true }]])
  })

  it('lets a shipped product be tested, under its own source', async () => {
    const { acts } = install([row({ name: 'Raven-Code', preset: undefined, kind: 'acp', vendored: true, configured: false, own: true })])
    await mount()
    await openSheet('Raven-Code')
    expect(sheetActs()).toEqual(['gui.agent.test_label'])
    expect(sheetOut()).not.toBeNull()
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(acts.map((a) => a.slice(0, 2))).toEqual([['test', 'Raven-Code']])
  })

  /* Part of Raven, and still the reader's to take off the roster: a shipped folder
     is switched off by a row the server writes for it, and back on by removing
     that row, exactly as any other agent is switched. Whether it was written
     into config by an installer or found under `agents/` is storage, and the
     verbs do not change with it. Only the built-in loop has no switch. */
  it('disconnects a discovered agent, and connects it back', async () => {
    const { acts } = install([row({ name: 'Raven-Code', preset: undefined, kind: 'acp', vendored: true, configured: false, own: true })])
    await mount()
    await openSheet('Raven-Code')
    await click(sheetOut())
    expect(acts).toEqual([['toggle', 'Raven-Code', { enabled: false }]])
    await click([...sheet()!.querySelectorAll<HTMLElement>('.extAgents-act button')].find((b) => b.textContent === 'gui.agent.connect'))
    expect(acts.at(-1)).toEqual(['toggle', 'Raven-Code', { enabled: true }])
  })
})

describe('the machines module', () => {
  /* The hub's own tab beside the agents: the store switches the page's module,
     the way HubHead's tab does through hub.open('machines'). */
  const openMachines = async (): Promise<void> => {
    await act(async () => {
      store.openMachines()
    })
  }
  const registerButton = (): HTMLButtonElement | null =>
    [...document.querySelectorAll<HTMLButtonElement>('.extAgents-tabs button')].find((b) => b.textContent === 'gui.machine.register') ?? null
  const field = (label: string): HTMLInputElement | HTMLSelectElement | null =>
    sheet()?.querySelector(`[aria-label="${label}"]`) ?? null
  const sheetAct = (label: string): HTMLButtonElement | undefined =>
    [...(sheet()?.querySelectorAll<HTMLButtonElement>('.extAgents-act button') ?? [])].find((b) => b.textContent === label)
  const note = (): { t: string | null; said: string | null } | null => {
    const n = sheet()?.querySelector('.extAgents-note')
    return n ? { t: n.querySelector('.extAgents-note-t')?.textContent ?? null, said: n.querySelector('.extAgents-note-said')?.textContent ?? null } : null
  }
  const settle = async (): Promise<void> => {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 15))
    })
  }
  /* A read-only field of the sheet, by its label; null when the sheet has none. */
  const shown = (k: string): string | null =>
    [...sheet()!.querySelectorAll('.extAgents-fld')]
      .find((f) => f.querySelector('.extAgents-k')?.textContent === k)
      ?.querySelector('.extAgents-ro')?.textContent ?? null
  const sheetAbouts = (): string[] => [...sheet()!.querySelectorAll('.extAgents-about')].map((a) => a.textContent || '')

  it('lists each registered machine with its node and link, then the register card, and counts them', async () => {
    install([row()], {
      machines: [
        mrow({ node_version: '0.2.4', node_current: true, state: 'connected', agents: 2 }),
        mrow({ id: 'old', name: 'Old box', node_version: '0.2.3', state: 'lost', detail: 'the link went' }),
        mrow({ id: 'bare', name: 'Bare box' }),
        mrow({ id: 'here', name: 'This Mac', transport: 'local' }),
        mrow({ id: 'none', name: 'No node', state: 'error', detail: "no Raven node on machine 'No node' (none); install it with `raven ops connection install-node none`" }),
      ],
    })
    await mount()
    expect(tabs().map(tabLabel)).not.toContain('gui.machine.g_machines')
    await openMachines()
    /* No filter pills on this module: the one action, beside the grid. */
    expect(tabs()).toEqual([])
    expect(registerButton()).toBeTruthy()
    expect(rowsOf().map((r) => r.querySelector('.extAgents-t')!.textContent)).toEqual([
      'Lab box', 'Old box', 'Bare box', 'This Mac', 'No node', 'gui.machine.register',
    ])
    expect(lineOf('Lab box')).toBe('boxgui.machine.node_version {"v":"0.2.4"}')
    expect(lineOf('Old box')).toBe('oldgui.machine.node_stale {"v":"0.2.3"}')
    expect(lineOf('Bare box')).toBe('baregui.machine.node_none')
    expect(lineOf('This Mac')).toBe('heregui.machine.node_here')
    expect(footOf('Lab box')!.k).toBeNull()
    expect(rowNamed('Lab box').querySelector('.extAgents-foot-say')!.textContent).toBe('gui.machine.state_connected {"n":"2"}')
    expect(rowNamed('Old box').querySelector('.extAgents-foot-say')!.textContent).toBe('the link went')
    expect(rowNamed('This Mac').querySelector('.extAgents-foot-say')!.textContent).toBe('gui.machine.transport_local')
    /* The one error a reader can act on from here is said with what to do. */
    expect(rowNamed('No node').querySelector('.extAgents-foot-say')!.textContent).toBe(
      'gui.machine.err_no_node {"said":"no Raven node on machine \'No node\' (none); install it with `raven ops connection install-node none`"}',
    )
    expect(ledOf('No node')).toBe('extAgents-led extAgents-led-bad')
    expect(ledOf('Lab box')).toBe('extAgents-led')
    expect(ledOf('Old box')).toBe('extAgents-led extAgents-led-warn')
    expect(ledOf('Bare box')).toBeNull()
    /* The corner offers the one thing to do: a node to install, or to update; nothing for a current node or this computer. */
    expect(controlOf('Lab box')).toBe('')
    expect(buttonOf('Old box')!.textContent).toBe('gui.machine.update')
    expect(buttonOf('Bare box')!.textContent).toBe('gui.machine.install')
    expect(controlOf('This Mac')).toBe('')
  })

  it('says so on an empty registry, and shows a list that could not be read once, on the tab', async () => {
    install([row()], {
      machinesOver: {
        list: async () => {
          throw { data: { detail: 'the registry is not valid JSON' } }
        },
      },
    })
    await mount()
    await openMachines()
    expect(document.querySelector('.extAgents-empty')!.textContent).toBe('gui.machine.none')
    expect(document.querySelector('.extAgents-note-t')!.textContent).toBe('gui.machine.load_bad')
    expect(document.querySelector('.extAgents-note-said')!.textContent).toBe('the registry is not valid JSON')
  })

  it('installs the node from the card or the sheet, says so until the list says it ended, and keeps a failed end on the card', async () => {
    const stored = mrow()
    let listed: MachineRow = stored
    const { mcalls } = install([row()], { machines: [stored], machinesOver: { list: async () => [{ ...listed }] } })
    machines._resetForTests(0)
    await mount()
    await openMachines()
    listed = { ...stored, install: { running: true, ok: null, detail: 'looking at the machine' } }
    await click(buttonOf('Lab box'))
    expect(mcalls.filter((c) => c[0] === 'install')).toEqual([['install', ['box', undefined]]])
    await settle()
    expect(controlOf('Lab box')).toBe(' gui.machine.installing')
    expect(lineOf('Lab box')).toBe('boxgui.machine.installing')
    listed = { ...stored, install: { running: false, ok: false, detail: 'installing the Raven node failed at the packages step: exit 1' } }
    await settle()
    expect(footOf('Lab box')!.k).toBe('gui.machine.install_bad_said {"said":"installing the Raven node failed at the packages step: exit 1"}')
    expect(buttonOf('Lab box')!.textContent).toBe('gui.machine.install')
    /* The sheet says it in a note with what to do, and takes a directory for the next try. */
    await openSheet('Lab box')
    expect(note()).toEqual({ t: 'gui.machine.install_bad', said: 'installing the Raven node failed at the packages step: exit 1' })
    await typeInto(field('gui.machine.f_node_dir'), '/data/raven-node')
    listed = { ...stored, install: { running: true, ok: null, detail: 'looking at the machine' } }
    await click(sheetAct('gui.machine.install'))
    expect(mcalls.filter((c) => c[0] === 'install')[1]).toEqual(['install', ['box', '/data/raven-node']])
    listed = { ...stored, node_version: '0.2.4', node_current: true, state: 'idle', install: { running: false, ok: true, detail: 'Installed the Raven node' } }
    await settle()
    expect(sheetActs()).toEqual([
      'gui.machine.probe',
      'gui.machine.doctor',
      'gui.machine.remove_do',
      'gui.machine.connect_here'
    ])
    expect(controlOf('Lab box')).toBe('')
  })

  it('keeps polling an install the list says still runs past fifteen minutes, and shows how it ended', async () => {
    /* Measured 2026-10-22: a fifteen-minute deadline of the store's own gave up two seconds before the gateway
       recorded that a step had run out of its fifteen minutes, and the card spun from then on. */
    const stored = mrow()
    let listed: MachineRow = stored
    install([row()], { machines: [stored], machinesOver: { list: async () => [{ ...listed }] } })
    machines._resetForTests(0)
    await mount()
    await openMachines()
    listed = { ...stored, install: { running: true, ok: null, detail: 'Install the Raven node' } }
    await click(buttonOf('Lab box'))
    await settle()
    const later = Date.now() + 16 * 60 * 1000
    const clock = vi.spyOn(Date, 'now').mockReturnValue(later)
    try {
      await settle()
      expect(controlOf('Lab box')).toBe(' gui.machine.installing')
      const said = "installing the Raven node on machine 'Lab box' (box) failed at the packages step: it did not finish within 15 minutes"
      listed = { ...stored, install: { running: false, ok: false, detail: said } }
      await settle()
      expect(footOf('Lab box')!.k).toBe(`gui.machine.install_bad_said ${JSON.stringify({ said })}`)
      expect(buttonOf('Lab box')!.textContent).toBe('gui.machine.install')
    } finally {
      clock.mockRestore()
    }
  })

  it('keeps a refused install on the card without polling', async () => {
    install([row()], { machines: [mrow()], machinesOver: { installNode: async () => ({ started: false, detail: 'an install is already running' }) } })
    await mount()
    await openMachines()
    await click(buttonOf('Lab box'))
    expect(footOf('Lab box')!.k).toBe('gui.machine.install_bad_said {"said":"an install is already running"}')
    expect(buttonOf('Lab box')!.textContent).toBe('gui.machine.install')
  })

  it('registers a machine from the form once every field is typed, explains a refusal by its kind, and opens the new sheet', async () => {
    const rows: MachineRow[] = []
    const answers = [
      { ok: false, detail: 'could not reach the machine: Permission denied (publickey).', reason: 'login' as const },
      { ok: true, detail: 'reached', reason: '' as const },
    ]
    const { mcalls } = install([row()], {
      machinesOver: {
        list: async () => rows.map((r) => ({ ...r })),
        add: async (form) => {
          mcalls.push(['add', [form]])
          const answer = answers.shift()!
          if (answer.ok) rows.push(mrow({ id: form.id, name: form.name, paths: form.paths }))
          return answer
        },
      },
    })
    await mount()
    await openMachines()
    await click(rowNamed('gui.machine.register'))
    expect(sheetName()).toBe('gui.machine.register')
    const go = (): HTMLButtonElement => sheet()!.querySelector<HTMLButtonElement>('.extAgents-act button')!
    expect(go().disabled).toBe(true)
    const typed: Array<[string, string]> = [
      ['gui.machine.f_name', 'GPU box 1'],
      ['gui.machine.f_id', 'gpu1'],
      ['gui.machine.f_host', '203.0.113.7'],
      ['gui.machine.f_user', 'alice'],
      ['gui.machine.f_key', '~/.ssh/id_gpu1'],
    ]
    for (const [label, value] of typed) await typeInto(field(label), value)
    await typeInto(sheetTextarea(), '/data/alice/projects\n\n /scratch ')
    expect(go().disabled).toBe(false)
    await click(go())
    /* The kind is said in the head line, which never scrolls away; the server's sentence sits under the form. */
    expect(sheetStatus()).toBe('gui.machine.why_login')
    expect(note()).toEqual({ t: 'gui.machine.add_bad', said: 'could not reach the machine: Permission denied (publickey).' })
    expect(rowsOf().map((r) => r.querySelector('.extAgents-t')!.textContent)).toEqual(['gui.machine.register'])
    await click(go())
    expect(sheetName()).toBe('GPU box 1')
    expect(rowsOf().map((r) => r.querySelector('.extAgents-t')!.textContent)).toEqual(['GPU box 1', 'gui.machine.register'])
    const sent = mcalls.filter((c) => c[0] === 'add').map((c) => c[1][0] as RegisterForm)
    expect(sent.length).toBe(2)
    expect(sent[1]).toEqual({ id: 'gpu1', name: 'GPU box 1', host: '203.0.113.7', port: 0, user: 'alice', auth: 'key', key: '~/.ssh/id_gpu1', password: '', paths: ['/data/alice/projects', '/scratch'] })
  })

  it('names a question the kept password does not answer as its own kind, not as a refused password', async () => {
    const refused = 'could not reach the machine: raven: the password kept for this machine answers its own password prompt only, and this prompt is not one'
    install([row()], { machinesOver: { list: async () => [], add: async () => ({ ok: false, detail: refused, reason: 'prompt' as const }) } })
    await mount()
    await openMachines()
    await click(rowNamed('gui.machine.register'))
    for (const [label, value] of [['gui.machine.f_name', 'GPU box 1'], ['gui.machine.f_id', 'gpu1'], ['gui.machine.f_host', '203.0.113.7'], ['gui.machine.f_user', 'alice'], ['gui.machine.f_key', '~/.ssh/id_gpu1']] as const) await typeInto(field(label), value)
    await click(sheet()!.querySelector<HTMLButtonElement>('.extAgents-act button')!)
    expect(sheetStatus()).toBe('gui.machine.why_prompt')
    expect(note()).toEqual({ t: 'gui.machine.add_bad', said: refused })
  })

  it('registers with a password once the login pick says so, and sends the password in place of a key path', async () => {
    const rows: MachineRow[] = []
    const { mcalls } = install([row()], {
      machinesOver: {
        list: async () => rows.map((r) => ({ ...r })),
        add: async (form) => {
          mcalls.push(['add', [form]])
          /* The server's row says how it logs in; the password is not in it. */
          rows.push(mrow({ id: form.id, name: form.name, auth: form.auth }))
          return { ok: true, detail: 'reached', reason: '' }
        },
      },
    })
    await mount()
    await openMachines()
    await click(rowNamed('gui.machine.register'))
    const go = (): HTMLButtonElement => sheet()!.querySelector<HTMLButtonElement>('.extAgents-act button')!
    const segment = (label: string): HTMLButtonElement | undefined =>
      [...sheet()!.querySelectorAll<HTMLButtonElement>('.extAgents-seg button')].find((b) => b.textContent === label)
    for (const [label, value] of [['gui.machine.f_name', 'GPU box 2'], ['gui.machine.f_id', 'gpu2'], ['gui.machine.f_host', '203.0.113.8'], ['gui.machine.f_user', 'alice']] as const) {
      await typeInto(field(label), value)
    }
    /* With a key picked, the key path is what is missing; picking the
       password empties that and asks for the password instead. */
    expect(go().disabled).toBe(true)
    expect(field('gui.machine.f_password')).toBeNull()
    await click(segment('gui.machine.auth_password'))
    expect(segment('gui.machine.auth_password')!.getAttribute('aria-pressed')).toBe('true')
    expect(field('gui.machine.f_key')).toBeNull()
    expect((field('gui.machine.f_password') as HTMLInputElement).type).toBe('password')
    expect(go().disabled).toBe(true)
    await typeInto(field('gui.machine.f_password'), ' s3cret ')
    expect(go().disabled).toBe(false)
    await click(go())
    expect(sheetName()).toBe('GPU box 2')
    const [sent] = mcalls.filter((c) => c[0] === 'add').map((c) => c[1][0] as RegisterForm)
    expect(sent).toEqual({ id: 'gpu2', name: 'GPU box 2', host: '203.0.113.8', port: 0, user: 'alice', auth: 'password', key: '', password: ' s3cret ', paths: [] })
    /* The new sheet says the login is the password kept here, and what that
       means for the owner; the password itself is nowhere on the page. */
    expect(shown('gui.machine.f_auth')).toBe('gui.machine.auth_stored')
    expect(sheetAbouts()).toContain('gui.machine.auth_note')
    expect(sheet()!.textContent).not.toContain('s3cret')
  })

  it('carries nothing typed for one login into the other when the pick changes', async () => {
    /* Unkeyed, React kept the one <input> across the pick and only patched its
       type, so a password typed under Password went out as a key path -- and
       was written into the registry in the clear (reviewed 2026-10-19). */
    const rows: MachineRow[] = []
    const { mcalls } = install([row()], {
      machinesOver: {
        list: async () => rows.map((r) => ({ ...r })),
        add: async (form) => {
          mcalls.push(['add', [form]])
          rows.push(mrow({ id: form.id, name: form.name, auth: form.auth }))
          return { ok: true, detail: 'reached', reason: '' }
        },
      },
    })
    await mount()
    await openMachines()
    const go = (): HTMLButtonElement => sheet()!.querySelector<HTMLButtonElement>('.extAgents-act button')!
    const segment = (label: string): HTMLButtonElement | undefined =>
      [...sheet()!.querySelectorAll<HTMLButtonElement>('.extAgents-seg button')].find((b) => b.textContent === label)
    const fillIdentity = async (id: string): Promise<void> => {
      for (const [label, value] of [['gui.machine.f_name', `Box ${id}`], ['gui.machine.f_id', id], ['gui.machine.f_host', '203.0.113.9'], ['gui.machine.f_user', 'alice']] as const) {
        await typeInto(field(label), value)
      }
    }
    const sent = (): RegisterForm => mcalls.filter((c) => c[0] === 'add').map((c) => c[1][0] as RegisterForm).at(-1)!

    /* Password typed, then Key picked: a fresh, empty input, the form not ready
       until a path is typed. */
    await click(rowNamed('gui.machine.register'))
    await fillIdentity('gpu3')
    await click(segment('gui.machine.auth_password'))
    const pw = field('gui.machine.f_password') as HTMLInputElement
    await typeInto(pw, 'pw-zq81x7Rk')
    expect(go().disabled).toBe(false)
    await click(segment('gui.machine.auth_key'))
    const keyField = field('gui.machine.f_key') as HTMLInputElement
    expect(keyField).not.toBe(pw)
    expect(keyField.value).toBe('')
    expect(go().disabled).toBe(true)
    await typeInto(keyField, '~/.ssh/id_gpu3')
    await click(go())
    expect(sheetName()).toBe('Box gpu3')
    expect(sent()).toEqual({ id: 'gpu3', name: 'Box gpu3', host: '203.0.113.9', port: 0, user: 'alice', auth: 'key', key: '~/.ssh/id_gpu3', password: '', paths: [] })
    expect(JSON.stringify(sent())).not.toContain('pw-zq81x7Rk')

    /* The other way round: a key path typed, then Password picked. */
    await click(rowNamed('gui.machine.register'))
    await fillIdentity('gpu4')
    const keyFirst = field('gui.machine.f_key') as HTMLInputElement
    await typeInto(keyFirst, '~/.ssh/id_gpu4')
    await click(segment('gui.machine.auth_password'))
    const pwField = field('gui.machine.f_password') as HTMLInputElement
    expect(pwField).not.toBe(keyFirst)
    expect(pwField.value).toBe('')
    expect(go().disabled).toBe(true)
    await typeInto(pwField, 'only-the-password')
    await click(go())
    expect(sheetName()).toBe('Box gpu4')
    expect(sent()).toEqual({ id: 'gpu4', name: 'Box gpu4', host: '203.0.113.9', port: 0, user: 'alice', auth: 'password', key: '', password: 'only-the-password', paths: [] })
    expect(JSON.stringify(sent())).not.toContain('id_gpu4')
  })

  it('says in the sheet how a machine is logged in to, with the alias note only for a password machine', async () => {
    install([row()], { machines: [mrow(), mrow({ id: 'pw', name: 'Pw box', auth: 'password' }), mrow({ id: 'here', name: 'Here', transport: 'local', auth: '' })] })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    expect(shown('gui.machine.f_auth')).toBe('gui.machine.auth_key')
    expect(sheetAbouts()).not.toContain('gui.machine.auth_note')
    await openSheet('Pw box')
    expect(shown('gui.machine.f_auth')).toBe('gui.machine.auth_stored')
    expect(sheetAbouts()).toContain('gui.machine.auth_note')
    await openSheet('Here')
    expect(shown('gui.machine.f_auth')).toBeNull()
  })

  it('removes a machine from its sheet after asking, keeps a refusal on the row, and closes the sheet once it is gone', async () => {
    const rows = [mrow({ node_version: '0.2.4', node_current: true, state: 'idle' })]
    const answers = [
      { removed: false, detail: "1 agent entry names machine 'Lab box' (box) (claude_code@box); disconnect them first", agents: ['claude_code@box'] },
      { removed: true, detail: 'removed', agents: [] },
    ]
    const { confirms, toasts } = install([row()], {
      machinesOver: {
        list: async () => rows.map((r) => ({ ...r })),
        remove: async () => {
          const answer = answers.shift()!
          if (answer.removed) rows.length = 0
          return answer
        },
      },
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    expect(sheetActs()).toEqual([
      'gui.machine.probe',
      'gui.machine.doctor',
      'gui.machine.remove_do',
      'gui.machine.connect_here'
    ])
    await click(sheetAct('gui.machine.remove_do'))
    expect(confirms).toEqual(['gui.machine.remove_do'])
    expect(sheetStatus()).toBe('gui.machine.remove_named {"agents":"claude_code@box"}')
    expect(footOf('Lab box')!.k).toBe('gui.machine.remove_named {"agents":"claude_code@box"}')
    expect(toasts).toEqual([])
    await click(sheetAct('gui.machine.remove_do'))
    expect(toasts).toEqual(['gui.machine.removed {"name":"Lab box"}'])
    expect(rowsOf().map((r) => r.querySelector('.extAgents-t')!.textContent)).toEqual(['gui.machine.register'])
    expect(detail.get().open).toBe(false)
  })

  it('reaches one machine on request, and asks the doctor for the sheet and the file', async () => {
    const { mcalls } = install([row()], {
      machines: [mrow({ problems: ["box: 'key' is missing, so there is no way onto it"] })],
      machinesOver: {
        doctor: async () => [
          { id: '', blocking: false, detail: '1 entry had no id and was skipped.' },
          { id: 'box', blocking: true, detail: "box: 'key' is missing, so there is no way onto it" },
          { id: 'box', blocking: false, detail: "box: 'software' is not set" },
        ],
      },
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    const problems = (): string | null => [...sheet()!.querySelectorAll('.extAgents-fld')].find((f) => f.querySelector('.extAgents-k')!.textContent === 'gui.machine.problems')!.querySelector('.extAgents-ro')!.textContent
    expect(problems()).toBe("box: 'key' is missing, so there is no way onto it")
    await click(sheetAct('gui.machine.probe'))
    expect(mcalls.filter((c) => c[0] === 'list').at(-1)).toEqual(['list', [true, 'box']])
    await click(sheetAct('gui.machine.doctor'))
    expect(problems()).toBe("box: 'key' is missing, so there is no way onto it\nbox: 'software' is not set")
    expect(document.querySelector('#extAgentsBody .extAgents-note-t')!.textContent).toBe('gui.machine.file_problems')
    expect(document.querySelector('#extAgentsBody .extAgents-note-said')!.textContent).toBe('1 entry had no id and was skipped.')
  })

  it("offers a preset the machines with this Raven's node to run on, and connects it there with its directory", async () => {
    const { acts } = install([row({ name: 'codex', preset: 'codex', kind: 'acp', configured: false, enabled: false, probe_status: 'ready' })], {
      machines: [
        mrow({ node_version: '0.2.4', node_current: true }),
        mrow({ id: 'old', name: 'Old box', node_version: '0.2.3' }),
        mrow({ id: 'bare', name: 'Bare box' }),
        mrow({ id: 'here', name: 'This Mac', transport: 'local' }),
      ],
    })
    await mount()
    await openSheet('codex')
    const where = field('gui.machine.where') as HTMLSelectElement
    expect([...where.options].map((o) => [o.value, o.disabled, o.textContent])).toEqual([
      ['', false, 'gui.machine.where_here'],
      ['box', false, 'Lab box (box)'],
      ['old', true, 'Old box (old) - gui.machine.needs_update'],
      ['bare', true, 'Bare box (bare) - gui.machine.needs_node'],
    ])
    expect(field('gui.machine.remote_cwd')).toBeNull()
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(where, 'box')
      where.dispatchEvent(new Event('change', { bubbles: true }))
    })
    await typeInto(field('gui.machine.remote_cwd'), '~/work')
    await click(buttonOf('codex'))
    expect(acts).toEqual([['connect', 'codex', { machine: 'box', remote_cwd: '~/work' }]])
  })

  it('says a preset runs here when no machine is registered, and draws no directory for an endpoint', async () => {
    install([row({ name: 'mirothinker', preset: 'mirothinker', kind: 'openai', configured: false, enabled: false, probe_status: 'ready', has_api_key: true })])
    await mount()
    await openSheet('mirothinker')
    const where = field('gui.machine.where') as HTMLSelectElement
    expect([...where.options].map((o) => o.value)).toEqual([''])
    expect([...sheet()!.querySelectorAll('.extAgents-about')].map((n) => n.textContent)).toContain('gui.machine.where_none')
  })

  /* The card's second line: which connected entries run on the machine. */
  const agentsLineOf = (name: string): string | null =>
    rowNamed(name).querySelectorAll('.extAgents-one')[1]?.textContent ?? null
  const pickOption = async (select: HTMLSelectElement, value: string): Promise<void> => {
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')!.set!.call(select, value)
      select.dispatchEvent(new Event('change', { bubbles: true }))
    })
  }
  const ready = (over: Partial<MachineRow> = {}): MachineRow =>
    mrow({ node_version: '0.2.4', node_current: true, state: 'idle', ...over })

  it('says on the card and in the sheet which agent entries run on the machine, and the next step on a ready one', async () => {
    install([row()], {
      machines: [ready({ agents_here: ['Claude Code@box', 'codex@box'], agents_off_here: ['hermes@box'] }), mrow({ id: 'gpu1', name: 'GPU 1' })]
    })
    await mount()
    await openMachines()
    /* The switched-off entry counts and is marked: it still holds the machine for the add. */
    expect(agentsLineOf('Lab box')).toBe(
      'gui.machine.agents_line {"n":"3","names":"Claude Code@box, codex@box, gui.machine.off_suffix {\\"name\\":\\"hermes@box\\"}"}'
    )
    expect(agentsLineOf('GPU 1')).toBe('gui.machine.agents_line_none')
    expect(rowNamed('Lab box').querySelector('.extAgents-foot-say')!.textContent).toBe('gui.machine.state_idle')
    await openSheet('Lab box')
    expect(sheet()!.querySelector('.extAgents-note-next .extAgents-note-t')!.textContent).toBe('gui.machine.next_title')
    expect(sheetActs()).toContain('gui.machine.connect_here')
    const fields = [...sheet()!.querySelectorAll('.extAgents-fld')].map(f => [
      f.querySelector('.extAgents-k')!.textContent,
      f.querySelector('.extAgents-ro')?.textContent
    ])
    expect(fields).toContainEqual(['gui.machine.agents_here', 'Claude Code@box\ncodex@box\ngui.machine.off_suffix {"name":"hermes@box"}'])
    /* A machine without the node has nothing to connect onto yet: no pointer, no button. */
    await openSheet('GPU 1')
    expect(sheet()!.querySelector('.extAgents-note-next')).toBeNull()
    expect(sheetActs()).not.toContain('gui.machine.connect_here')
    expect(fields.find(([k]) => k === 'gui.machine.agents_here')).toBeDefined()
  })

  it('connects an agent on the machine from its sheet: the presets a node can start, the one here greyed, the add under preset@machine, then back to the sheet', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: ['box'] },
      {
        preset: 'claude_code',
        name: 'Claude Code',
        kind: 'acp',
        description: 'Claude Code CLI',
        connected_here: true,
        off_on_machines: [], on_machines: []
      }
    ]
    const { acts, loads, toasts, mcalls } = install([row()], {
      machines: [ready({ agents_here: ['Codex@box'] })],
      presets: async () => presets
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    expect(sheetName()).toBe('gui.machine.connect_title {"name":"Lab box"}')
    expect(sheetStatus()).toBe('gui.machine.connect_hint')
    const pick = field('gui.machine.f_preset') as HTMLSelectElement
    expect([...pick.options].map(o => [o.value, o.disabled, o.textContent])).toEqual([
      ['codex', true, 'gui.machine.preset_on_machine {"name":"Codex"}'],
      ['claude_code', false, 'gui.machine.preset_connected_here {"name":"Claude Code"}']
    ])
    /* The first pickable one is chosen, with its own description under it. */
    expect(pick.value).toBe('claude_code')
    expect([...sheet()!.querySelectorAll('.extAgents-about')].map(n => n.textContent)).toContain('Claude Code CLI')
    await typeInto(field('gui.machine.remote_cwd'), '/data/w')
    const before = loads.length
    await click(sheetAct('gui.machine.connect_do'))
    expect(acts).toEqual([['connect_on_machine', 'claude_code@box', { machine: 'box', remote_cwd: '/data/w' }]])
    /* The roster again, with the probe, so the new card arrives with its verdict; the machines too, for the card's line. */
    expect(loads.slice(before)).toEqual([true])
    expect(mcalls.filter(c => c[0] === 'list').length).toBeGreaterThan(1)
    expect(toasts).toEqual(['gui.machine.connected_said {"name":"claude_code@box"}'])
    expect(sheetName()).toBe('Lab box')
  })

  it('syncs a gateway preset from Machines without a local Agent row', async () => {
    const preset: PresetChoice = { preset: 'opencode', name: 'OpenCode', kind: 'acp', description: '',
      gateway_menu: true, connected_here: false, on_machines: [], off_on_machines: [] }
    const gatewayMenu = vi.fn(async () => ({ gateway_choices: [{ provider: 'custom', model: 'custom/sample',
      agent_protocol: 'chat', upstream_protocol: 'chat', key_id: 'demo', key_version: 2, binding_id: 'approved',
      revision: 7, capabilities: ['streaming', 'tools'] }] }))
    const connectOnMachine = vi.fn(async () => ({ name: 'opencode@box' }))
    install([], { machines: [ready()], presets: async () => [preset], gatewayMenu, connectOnMachine })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click([...sheet()!.querySelectorAll('button')].find(b => b.textContent === 'gui.agent.model_sync'))
    expect(gatewayMenu).toHaveBeenCalledWith('opencode', false, 'box')
    const control = field('gui.agent.model_gateway') as HTMLSelectElement
    act(() => {
      control.value = 'approved'
      control.dispatchEvent(new Event('change', { bubbles: true }))
    })
    await click(sheetAct('gui.machine.connect_do'))
    expect(connectOnMachine).toHaveBeenCalledWith(preset, 'box', '', {
      provider: 'custom', model: 'custom/sample', gateway_binding_id: 'approved',
    })
  })

  it('keeps the agent s own refusal on the connect form, and says there is nothing to connect when the machine has them all', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const { acts } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      refuse: op => (op === 'connect_on_machine' ? 'it is installed but has no usable credential' : null)
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    expect(acts).toEqual([['connect_on_machine', 'codex@box', { machine: 'box', remote_cwd: '' }]])
    expect(sheetStatus()).toBe('gui.machine.connect_bad')
    expect(note()).toEqual({ t: 'gui.machine.connect_bad', said: 'it is installed but has no usable credential' })
    expect(sheetName()).toBe('gui.machine.connect_title {"name":"Lab box"}')
    /* Every preset already on this machine: the form says so and offers no press. */
    presets[0]!.on_machines = ['box']
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    expect([...sheet()!.querySelectorAll('.extAgents-about')].map(n => n.textContent)).toContain(
      'gui.machine.presets_none'
    )
    expect((sheetAct('gui.machine.connect_do') as HTMLButtonElement).disabled).toBe(true)
  })

  it('offers a preset the machine has switched off back under its entry, and Reconnect switches that entry on', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [{ machine: 'box', name: 'codex@box' }], on_machines: [] },
      { preset: 'hermes', name: 'Hermes', kind: 'acp', description: 'h', connected_here: false, off_on_machines: [], on_machines: ['box'] },
    ]
    const offRow = row({ name: 'codex@box', preset: 'codex', configured: true, enabled: false, machine: 'box' })
    const { acts, toasts, mcalls } = install([row(), offRow], {
      machines: [ready({ agents_here: ['hermes@box'], agents_off_here: ['codex@box'] })],
      presets: async () => presets,
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    const pick = field('gui.machine.f_preset') as HTMLSelectElement
    /* Switched off: a choice of its own, by the entry's name, and no add beside
       it (the server would refuse one); connected: greyed as before. */
    expect([...pick.options].map(o => [o.value, o.disabled, o.textContent])).toEqual([
      ['codex::codex@box', false, 'gui.machine.preset_off_entry {"name":"Codex","entry":"codex@box"}'],
      ['hermes', true, 'gui.machine.preset_on_machine {"name":"Hermes"}'],
    ])
    expect(pick.value).toBe('codex::codex@box')
    expect(sheetStatus()).toBe('gui.machine.reconnect_hint')
    /* The entry keeps the directory it was connected with: no field for one. */
    expect(field('gui.machine.remote_cwd')).toBeNull()
    expect(sheetActs()).toEqual(['gui.machine.reconnect_do'])
    const listsBefore = mcalls.filter(c => c[0] === 'list').length
    await click(sheetAct('gui.machine.reconnect_do'))
    /* The agents page's own switch, on the existing entry -- not a second add. */
    expect(acts).toEqual([['toggle', 'codex@box', { enabled: true }]])
    expect(toasts).toEqual(['gui.machine.reconnected_said {"name":"codex@box"}'])
    expect(mcalls.filter(c => c[0] === 'list').length).toBeGreaterThan(listsBefore)
    expect(sheetName()).toBe('Lab box')
    expect(offRow.enabled).toBe(true)
  })

  it('keeps every switched-off entry of one preset reconnectable, each as a choice of its own', async () => {
    /* Two explicitly named entries of one preset on one machine, both off:
       with one choice per preset, reconnecting the first made the preset read
       as taken and left the second unreachable from here. */
    const presets: PresetChoice[] = [
      {
        preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false,
        off_on_machines: [{ machine: 'box', name: 'codex@box' }, { machine: 'box', name: 'lab-2' }], on_machines: [],
      },
    ]
    const first = row({ name: 'codex@box', preset: 'codex', configured: true, enabled: false, machine: 'box' })
    const second = row({ name: 'lab-2', preset: 'codex', configured: true, enabled: false, machine: 'box' })
    const { acts } = install([row(), first, second], {
      machines: [ready({ agents_off_here: ['codex@box', 'lab-2'] })],
      presets: async () => presets,
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    const options = (): Array<[string, boolean]> =>
      [...(field('gui.machine.f_preset') as HTMLSelectElement).options].map(o => [o.value, o.disabled])
    expect(options()).toEqual([['codex::codex@box', false], ['codex::lab-2', false]])
    await pickOption(field('gui.machine.f_preset') as HTMLSelectElement, 'codex::lab-2')
    await click(sheetAct('gui.machine.reconnect_do'))
    expect(acts).toEqual([['toggle', 'lab-2', { enabled: true }]])
    /* The roster now has one on and one off; the form, opened again, greys the
       preset's add and still offers the other entry. */
    presets[0]!.on_machines = ['box']
    presets[0]!.off_on_machines = [{ machine: 'box', name: 'codex@box' }]
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    expect(options()).toEqual([['codex', true], ['codex::codex@box', false]])
    expect(sheetActs()).toEqual(['gui.machine.reconnect_do'])
    await click(sheetAct('gui.machine.reconnect_do'))
    expect(acts.at(-1)).toEqual(['toggle', 'codex@box', { enabled: true }])
  })

  /* A toggle held in flight: the source answers only when the test releases it. */
  const heldToggle = (rows: ExtAgentRow[]): { act: ExtAgentsSource['act']; writes: string[]; release: () => Promise<void> } => {
    let release: (rows: ExtAgentRow[]) => void = () => {}
    const writes: string[] = []
    return {
      writes,
      act: (op, r) => {
        writes.push(`${op}:${r.name}`)
        return new Promise<ExtAgentRow[]>(res => { release = res })
      },
      release: async () => {
        await act(async () => { release(rows) })
        for (let i = 0; i < 4; i++) await act(async () => { await new Promise(res => setTimeout(res, 0)) })
      },
    }
  }
  const offPresets = (): PresetChoice[] => [
    { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [{ machine: 'box', name: 'codex@box' }], on_machines: [] },
  ]

  it('holds the agents page s own Connect while a Reconnect from the machine runs, so one ping is made', async () => {
    const offRow = row({ name: 'codex@box', preset: 'codex', configured: true, enabled: false, machine: 'box' })
    const rows = [row(), offRow]
    const held = heldToggle(rows)
    const { toasts } = install(rows, { machines: [ready({ agents_off_here: ['codex@box'] })], presets: async () => offPresets(), act: held.act })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.reconnect_do'))
    expect(held.writes).toEqual(['toggle:codex@box'])
    /* The row is joining for the length of the ping: the agents page draws it
       pending and offers no control. */
    expect(store.get().joining['codex@box']).toBeDefined()
    await act(async () => { detail.close() })
    await act(async () => { store.open() })
    expect(buttonOf('codex@box')).toBeNull()
    offRow.enabled = true
    await held.release()
    expect(held.writes).toEqual(['toggle:codex@box'])
    expect(store.get().joining['codex@box']).toBeUndefined()
    expect(toasts).toEqual(['gui.machine.reconnected_said {"name":"codex@box"}'])
  })

  it('greys the entry in the machine form while the agents page s own Connect on it runs, and says so', async () => {
    const offRow = row({ name: 'codex@box', preset: 'codex', configured: true, enabled: false, machine: 'box' })
    const rows = [row(), offRow]
    const held = heldToggle(rows)
    install(rows, { machines: [ready({ agents_off_here: ['codex@box'] })], presets: async () => offPresets(), act: held.act })
    await mount()
    await click(buttonOf('codex@box'))
    expect(held.writes).toEqual(['toggle:codex@box'])
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    expect(field('gui.machine.f_preset')).toBeNull()
    expect([...sheet()!.querySelectorAll('.extAgents-about')].map(n => n.textContent)).toContain('gui.machine.presets_pending')
    expect((sheetAct('gui.machine.connect_do') as HTMLButtonElement).disabled).toBe(true)
    offRow.enabled = true
    await held.release()
    expect(held.writes).toEqual(['toggle:codex@box'])
  })

  it('keeps the refusal of a Reconnect on the form, in the agent s words', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [{ machine: 'box', name: 'codex@box' }], on_machines: [] },
    ]
    const { acts } = install([row(), row({ name: 'codex@box', preset: 'codex', configured: true, enabled: false, machine: 'box' })], {
      machines: [ready({ agents_off_here: ['codex@box'] })],
      presets: async () => presets,
      refuse: op => (op === 'toggle' ? 'it is installed but has no usable credential' : null),
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.reconnect_do'))
    expect(acts).toEqual([['toggle', 'codex@box', { enabled: true }]])
    expect(sheetStatus()).toBe('gui.machine.connect_bad')
    expect(note()).toEqual({ t: 'gui.machine.connect_bad', said: 'it is installed but has no usable credential' })
    expect(sheetName()).toBe('gui.machine.connect_title {"name":"Lab box"}')
  })

  it('fills the key path with a key this computer has, offers the rest, and says when it has none', async () => {
    let reads = 0
    const { mcalls } = install([row()], {
      machinesOver: {
        localKeys: async () => {
          reads += 1
          return ['~/.ssh/id_ed25519', '~/.ssh/id_rsa']
        }
      }
    })
    await mount()
    await openMachines()
    await click(rowNamed('gui.machine.register'))
    await act(async () => {})
    const key = field('gui.machine.f_key') as HTMLInputElement
    expect(key.value).toBe('~/.ssh/id_ed25519')
    expect([...sheet()!.querySelectorAll('datalist option')].map(o => (o as HTMLOptionElement).value)).toEqual([
      '~/.ssh/id_ed25519',
      '~/.ssh/id_rsa'
    ])
    expect([...sheet()!.querySelectorAll('.extAgents-about')].map(n => n.textContent)).toContain(
      'gui.machine.keys_found gui.machine.key_note'
    )
    /* The filled key counts: the form is ready once the other fields are typed. */
    const go = (): HTMLButtonElement => sheet()!.querySelector<HTMLButtonElement>('.extAgents-act button')!
    for (const [label, value] of [
      ['gui.machine.f_name', 'GPU box 1'],
      ['gui.machine.f_id', 'gpu1'],
      ['gui.machine.f_host', '203.0.113.7'],
      ['gui.machine.f_user', 'alice']
    ] as const) {
      await typeInto(field(label), value)
    }
    expect(go().disabled).toBe(false)
    await click(go())
    expect((mcalls.find(c => c[0] === 'add')![1][0] as RegisterForm).key).toBe('~/.ssh/id_ed25519')
    /* Read once per page, not per form. */
    expect(reads).toBe(1)
  })

  it('leaves the key path to the owner when this computer has no key, and points at the password login', async () => {
    install([row()], { machinesOver: { localKeys: async () => [] } })
    await mount()
    await openMachines()
    await click(rowNamed('gui.machine.register'))
    await act(async () => {})
    const key = field('gui.machine.f_key') as HTMLInputElement
    expect(key.value).toBe('')
    expect(key.placeholder).toBe('~/.ssh/id_ed25519')
    expect([...sheet()!.querySelectorAll('.extAgents-about')].map(n => n.textContent)).toContain(
      'gui.machine.keys_none gui.machine.key_note'
    )
  })

  it('connects an agent absent on this computer onto a machine from its own sheet', async () => {
    const { acts } = install(
      [
        row({
          name: 'codex',
          preset: 'codex',
          kind: 'cli',
          configured: false,
          enabled: false,
          probe_status: 'missing',
          probe_missing: 'codex'
        })
      ],
      { machines: [ready()] }
    )
    await mount()
    await openSheet('codex')
    expect([...sheet()!.querySelectorAll('.extAgents-about')].map(n => n.textContent)).toContain(
      'gui.machine.missing_but_machine'
    )
    expect(sheetActs()).toEqual(['gui.agent.recheck'])
    await pickOption(field('gui.machine.where') as HTMLSelectElement, 'box')
    expect(sheetActs()).toEqual(['gui.agent.recheck', 'gui.machine.connect_on {"name":"Lab box"}'])
    await click(sheetAct('gui.machine.connect_on {"name":"Lab box"}'))
    expect(acts).toEqual([['connect', 'codex', { machine: 'box' }]])
  })

  /* A connect whose readiness ping is still running: the source answers only
     when the test releases it, with the add's refusal or null -- or with the
     refusal that says the run was stopped (`cancelled`). */
  type Landed = { name: string } | { refused: string; cancelled?: boolean }
  const heldConnect = (): { connect: () => Promise<Landed>; release: (why: string | null | { cancelled: string }) => Promise<void> } => {
    let release: (why: string | null | { cancelled: string }) => void = () => {}
    /* Releasing answers the source -- the name it landed under, or the refusal;
       the write's own continuation -- the roster read, the toast -- is a few
       more turns of the loop. */
    return {
      connect: () =>
        new Promise<Landed>(res => {
          release = why =>
            res(why === null ? { name: 'codex@box' } : typeof why === 'string' ? { refused: why } : { refused: why.cancelled, cancelled: true })
        }),
      release: async why => {
        await act(async () => {
          release(why)
        })
        for (let i = 0; i < 4; i++) {
          await act(async () => {
            await new Promise(res => setTimeout(res, 0))
          })
        }
      }
    }
  }

  it('leaves the drawer alone when a machine-side connect ends after the reader opened another machine', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    const { toasts, mcalls } = install([row()], {
      machines: [ready(), ready({ id: 'gpu1', name: 'GPU 1' })],
      presets: async () => presets,
      connectOnMachine: () => held.connect()
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    expect(sheetStatus()).toBe('gui.machine.connecting_for {"s":"0"}')
    /* Meanwhile the reader opens the other machine, then its connect form. */
    await openSheet('GPU 1')
    expect(sheetName()).toBe('GPU 1')
    await click(sheetAct('gui.machine.connect_here'))
    expect(sheetName()).toBe('gui.machine.connect_title {"name":"GPU 1"}')
    expect(sheetStatus()).toBe('gui.machine.connect_hint')
    const listsBefore = mcalls.filter(c => c[0] === 'list').length
    /* The first write lands: the add is told, the lists are read again, and
       the drawer the reader is in now is not taken over. */
    await held.release(null)
    expect(sheetName()).toBe('gui.machine.connect_title {"name":"GPU 1"}')
    expect(sheetStatus()).toBe('gui.machine.connect_hint')
    expect(toasts).toEqual(['gui.machine.connected_said {"name":"codex@box"}'])
    expect(mcalls.filter(c => c[0] === 'list').length).toBeGreaterThan(listsBefore)
  })

  it('tells a refusal that arrives after its form was replaced in a line, not on the form that replaced it', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    const { toasts } = install([row()], {
      machines: [ready(), ready({ id: 'gpu1', name: 'GPU 1' })],
      presets: async () => presets,
      connectOnMachine: () => held.connect()
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await openSheet('GPU 1')
    await click(sheetAct('gui.machine.connect_here'))
    await held.release('it is installed but has no usable credential')
    expect(sheetName()).toBe('gui.machine.connect_title {"name":"GPU 1"}')
    expect(sheetStatus()).toBe('gui.machine.connect_hint')
    expect(note()).toBeNull()
    expect((sheetAct('gui.machine.connect_do') as HTMLButtonElement).disabled).toBe(false)
    expect(toasts).toEqual(['gui.machine.connect_bad_named {"name":"codex@box"}'])
  })

  it('does not reopen a drawer the reader closed while a machine-side connect ran, even inside the close fade', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    const { toasts } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: () => held.connect()
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    /* The real close path: the flag flips now, the island drops its card a
       fade later. The write lands inside that fade, while `mconnect` is still
       set -- the window the close has to have made stale already. */
    await act(async () => {
      detail.close()
    })
    expect(store.get().mconnect).toBe('box')
    await held.release(null)
    expect(detail.get().open).toBe(false)
    expect(store.get().msheet).toBeNull()
    expect(toasts).toEqual(['gui.machine.connected_said {"name":"codex@box"}'])
    await act(async () => {
      await new Promise(res => setTimeout(res, 300))
    })
    expect(store.get().mconnect).toBeNull()
    expect(detail.get().open).toBe(false)
    /* Pressed again in a fresh form, the busy mark is the new form's own. */
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    expect(sheetStatus()).toBe('gui.machine.connect_hint')
  })

  it('tells a refusal that lands inside the close fade in a line, and leaves nothing on the next form', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    const { toasts } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: () => held.connect()
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await act(async () => {
      detail.close()
    })
    await held.release('it is installed but has no usable credential')
    expect(detail.get().open).toBe(false)
    expect(store.get().mconnectFailed).toBe('')
    expect(toasts).toEqual(['gui.machine.connect_bad_named {"name":"codex@box"}'])
    await act(async () => {
      await new Promise(res => setTimeout(res, 300))
    })
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    expect(sheetStatus()).toBe('gui.machine.connect_hint')
    expect(note()).toBeNull()
  })

  it('offers a row that exists no machine, even one switched off and missing here: its connect is a toggle', async () => {
    /* The machine field and "Connect on" belonged to the preset stage; a configured row
       connects by `toggle`, which carries no machine, so the button would have done another
       thing than it said. */
    const { acts } = install(
      [
        row({
          name: 'codex',
          preset: 'codex',
          kind: 'cli',
          configured: true,
          enabled: false,
          probe_status: 'missing',
          probe_missing: 'codex'
        })
      ],
      { machines: [ready()] }
    )
    await mount()
    await openSheet('codex')
    expect(field('gui.machine.where')).toBeNull()
    expect([...sheet()!.querySelectorAll('.extAgents-about')].map(n => n.textContent)).not.toContain(
      'gui.machine.missing_but_machine'
    )
    expect(sheetActs()).toEqual(['gui.agent.recheck'])
    expect(acts).toEqual([])
  })

  it('greys a preset whose add on the machine is still running when the form is opened again, instead of adding it twice', async () => {
    /* The first add's readiness ping takes up to a minute and the server writes only after it,
       so a form opened again on the same machine meanwhile sees the preset as free; pressed, that
       was a second ping ending in the duplicate refusal, with a toast saying connected and a form
       saying not. The add in flight is known by its name across openings. */
    /* Once the add lands the server reports the machine among the preset's
       `on_machines`, which is what the form greys on after the re-read. */
    let on: string[] = []
    const presets = async (): Promise<PresetChoice[]> => [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: on },
      { preset: 'opencode', name: 'OpenCode', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    let asked = 0
    const { toasts } = install([row()], {
      machines: [ready()],
      presets,
      connectOnMachine: async () => {
        asked += 1
        const got = await held.connect()
        /* Reported as on this machine from the moment the write lands. */
        on = ['box']
        return got
      }
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    expect(asked).toBe(1)
    await act(async () => {
      detail.close()
    })
    await act(async () => {
      await new Promise(res => setTimeout(res, 300))
    })
    /* The same machine's form again, while the first add still runs. */
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    const options = [...sheet()!.querySelectorAll('option')].map(o => [o.textContent, o.disabled])
    expect(options).toEqual([
      ['gui.machine.preset_connecting {"name":"Codex"}', true],
      ['OpenCode', false]
    ])
    expect((field('gui.machine.f_preset') as HTMLSelectElement).value).toBe('opencode')
    /* The one still free can be pressed; the one in flight cannot be chosen at all. */
    expect(sheetAct('gui.machine.connect_do')!.disabled).toBe(false)
    await held.release(null)
    expect(toasts).toEqual(['gui.machine.connected_said {"name":"codex@box"}'])
    expect(store.get().mconnectPending).toEqual([])
    /* The choices are read again once the write lands, and that read is a turn
       of its own after the toast; the options settle a moment later. */
    await settle()
    /* Read again when the write landed: the preset the server now reports on
       this machine is greyed as taken, not offered once more. */
    const after = [...sheet()!.querySelectorAll('option')].map(o => [o.textContent, o.disabled])
    expect(after[0]).toEqual(['gui.machine.preset_on_machine {"name":"Codex"}', true])
    expect(asked).toBe(1)
  })

  it('keeps a landed preset greyed until the form has read its presets again', async () => {
    /* The add lands and the form opened again while it ran reads its presets again; until that
       read answers, the preset stays greyed as being connected rather than offered for a press the
       server would refuse as a duplicate. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] },
      { preset: 'opencode', name: 'OpenCode', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    let reads = 0
    let answerRead: () => void = () => {}
    const { toasts } = install([row()], {
      machines: [ready()],
      presets: async () => {
        reads += 1
        /* The read the landed add asks for is held, to look at the form while it runs. */
        if (reads === 3) await new Promise<void>(res => (answerRead = res))
        return presets.map(p => ({ ...p }))
      },
      connectOnMachine: async () => {
        const got = await held.connect()
        if ('name' in got) presets[0]!.on_machines = ['box']
        return got
      }
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await act(async () => {
      detail.close()
    })
    await act(async () => {
      await new Promise(res => setTimeout(res, 300))
    })
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await held.release(null)
    expect(reads).toBe(3)
    const during = [...sheet()!.querySelectorAll('option')].map(o => [o.textContent, o.disabled])
    expect(during).toEqual([
      ['gui.machine.preset_connecting {"name":"Codex"}', true],
      ['OpenCode', false]
    ])
    expect(store.get().mconnectPending).toEqual(['codex@box'])
    await act(async () => {
      answerRead()
    })
    await settle()
    expect(toasts).toEqual(['gui.machine.connected_said {"name":"codex@box"}'])
    expect(store.get().mconnectPending).toEqual([])
    const after = [...sheet()!.querySelectorAll('option')].map(o => [o.textContent, o.disabled])
    expect(after).toEqual([
      ['gui.machine.preset_on_machine {"name":"Codex"}', true],
      ['OpenCode', false]
    ])
  })

  it('keeps the presets a landed add read over an older read that answers after it', async () => {
    /* The form opened again while the add ran asks for its presets; that read can answer after
       the one the landed add asks for, with what the server said before the write. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] },
      { preset: 'opencode', name: 'OpenCode', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    let reads = 0
    let answerOpening: () => void = () => {}
    install([row()], {
      machines: [ready()],
      presets: async () => {
        reads += 1
        const said = presets.map(p => ({ ...p }))
        if (reads === 2) await new Promise<void>(res => (answerOpening = res))
        return said
      },
      connectOnMachine: async () => {
        const got = await held.connect()
        if ('name' in got) presets[0]!.on_machines = ['box']
        return got
      }
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await act(async () => {
      detail.close()
    })
    await act(async () => {
      await new Promise(res => setTimeout(res, 300))
    })
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await held.release(null)
    await settle()
    expect(reads).toBe(3)
    const landed = [...sheet()!.querySelectorAll('option')].map(o => [o.textContent, o.disabled])
    expect(landed).toEqual([
      ['gui.machine.preset_on_machine {"name":"Codex"}', true],
      ['OpenCode', false]
    ])
    /* The opening's read answers last, with the machine not yet having the preset. */
    await act(async () => {
      answerOpening()
    })
    await settle()
    const after = [...sheet()!.querySelectorAll('option')].map(o => [o.textContent, o.disabled])
    expect(after).toEqual(landed)
  })

  it('counts the seconds a machine-side connect has waited, and Cancel stops the run and leaves the form usable', async () => {
    /* The wait used to be one static line with one disabled button, for as long as the
       server took -- minutes, legitimately -- or for ever when the socket went quiet
       without saying so. Now the line counts, the hint says what the wait is for and
       its limit, and Cancel stops the run server-side under the name the entry would
       land under; the server's refusal then says it was cancelled, which the form says
       as a cancel, not as the agent failing, and the preset is offered again. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    let asked = 0
    const { acts, toasts } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: async () => {
        asked += 1
        return held.connect()
      }
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    expect(sheetStatus()).toBe('gui.machine.connecting_for {"s":"0"}')
    /* What is being connected, and what the wait is for, in place of fields
       that would show the next free preset. */
    expect([...sheet()!.querySelectorAll('.extAgents-about')].map(n => n.textContent)).toEqual([
      'gui.machine.preset_connecting {"name":"Codex"}',
      'gui.machine.connecting_hint'
    ])
    expect(sheetActs()).toEqual(['gui.cancel', 'gui.machine.connecting'])
    expect(store.get().mconnectPending).toEqual(['codex@box'])
    await click(sheetAct('gui.cancel'))
    /* Stopping: said on the button, pressed once; the run is stopped server-side. */
    expect(sheetActs()).toEqual(['gui.machine.cancelling', 'gui.machine.connecting'])
    expect(sheetAct('gui.machine.cancelling')!.disabled).toBe(true)
    expect(acts.at(-1)).toEqual(['cancel_run', 'codex@box', {}])
    await held.release({ cancelled: "the run of sub-agent 'codex@box' was cancelled before it answered, so it was not added" })
    expect(sheetStatus()).toBe('gui.machine.connect_cancelled_head')
    expect(sheet()!.querySelector('.extAgents-by')!.className).not.toContain('extAgents-by-bad')
    expect(note()).toEqual({ t: 'gui.machine.connect_cancelled_head', said: 'gui.machine.connect_cancelled' })
    expect(sheet()!.querySelector('.extAgents-note')!.className).not.toContain('extAgents-note-warn')
    expect(store.get().mconnectPending).toEqual([])
    expect(store.get().mconnectBusy).toBeNull()
    expect(sheetActs()).toEqual(['gui.machine.connect_do'])
    expect(sheetAct('gui.machine.connect_do')!.disabled).toBe(false)
    expect(toasts).toEqual([])
    expect(asked).toBe(1)
  })

  it('gives up on a machine-side connect that never answers, stops it server-side, and says where to look', async () => {
    /* The ceiling: the server bounds its own wait, so past it there is no answer coming
       on this socket. The run is stopped by name, the form says so with the Agents page
       as the place to look, and a landing that still arrives is told in a toast. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    const { acts, toasts, loads } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: async () => held.connect()
    })
    store._resetForTests({ ceilingMs: 40, graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    expect(acts.filter(a => a[0] === 'cancel_run')).toEqual([])
    await act(async () => {
      await new Promise(res => setTimeout(res, 120))
    })
    expect(acts.at(-1)).toEqual(['cancel_run', 'codex@box', {}])
    expect(sheetStatus()).toBe('gui.machine.connect_timeout_head')
    expect(sheet()!.querySelector('.extAgents-by')!.className).toContain('extAgents-by-bad')
    expect(note()).toEqual({ t: 'gui.machine.connect_timeout_head', said: 'gui.machine.connect_timeout' })
    expect(sheet()!.querySelector('.extAgents-note')!.className).toContain('extAgents-note-warn')
    expect(store.get().mconnectPending).toEqual([])
    expect(sheetActs()).toEqual(['gui.machine.connect_do'])
    expect(toasts).toEqual([])
    /* The answer that comes after all: the add landed, so the roster is read with the
       probe and the toast says, as for a landing the form never saw. */
    const before = loads.length
    await held.release(null)
    expect(toasts).toEqual(['gui.machine.connected_said {"name":"codex@box"}'])
    expect(loads.slice(before)).toEqual([true])
  })

  it('ends the wait inside the grace even when the stop request itself never answers', async () => {
    /* The socket that went silent without closing is the case the ceiling exists for, and
       on that socket the stop request hangs exactly as the connect did: awaited, it would
       have held the form open for ever a second time. The stop is sent and the grace runs
       from that moment, on the ceiling's path and on the Cancel press alike; a Cancel whose
       stop never answered is said as unconfirmed, not as cancelled. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    let stopsAsked = 0
    const { toasts } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      /* Neither the connect nor the stop ever answers. */
      connectOnMachine: () => new Promise(() => {}),
      cancelRun: () => {
        stopsAsked += 1
        return new Promise(() => {})
      }
    })
    store._resetForTests({ ceilingMs: 40, graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    expect(sheetActs()).toEqual(['gui.cancel', 'gui.machine.connecting'])
    await act(async () => {
      await new Promise(res => setTimeout(res, 120))
    })
    expect(stopsAsked).toBe(1)
    expect(sheetStatus()).toBe('gui.machine.connect_timeout_head')
    expect(store.get().mconnectBusy).toBeNull()
    expect(store.get().mconnectPending).toEqual([])
    expect(sheetActs()).toEqual(['gui.machine.connect_do'])
    /* Pressed again and cancelled by hand: the same bound, from the press. */
    await click(sheetAct('gui.machine.connect_do'))
    await click(sheetAct('gui.cancel'))
    expect(stopsAsked).toBe(2)
    expect(sheetActs()).toEqual(['gui.machine.cancelling', 'gui.machine.connecting'])
    await act(async () => {
      await new Promise(res => setTimeout(res, 60))
    })
    expect(sheetStatus()).toBe('gui.machine.connect_unconfirmed_head')
    expect(store.get().mconnectBusy).toBeNull()
    expect(store.get().mconnectCancelling).toBe(false)
    expect(sheetActs()).toEqual(['gui.machine.connect_do'])
    expect(toasts).toEqual([])
  })

  it('says it is too late to cancel when the stop finds nothing running, and waits for the connect s own answer', async () => {
    /* A stop that answers `cancelled: false` found no run under the name: the connect is
       past the point where it can be cancelled -- its run answered and it is writing --
       or had not started yet. Saying "nothing was written" then was the wrong claim: the
       entry landed a moment later. The form says it is too late, offers no Cancel it
       cannot honour, and keeps waiting past the grace for the connect's own answer. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    const { acts, toasts } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: async () => held.connect(),
      cancelRun: async (name) => {
        acts.push(['cancel_run', name, {}])
        return false
      }
    })
    store._resetForTests({ graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await click(sheetAct('gui.cancel'))
    await settle()
    expect(acts.at(-1)).toEqual(['cancel_run', 'codex@box', {}])
    expect(sheetStatus()).toBe('gui.machine.connect_late_for {"s":"0"}')
    expect(sheetAbouts()).toEqual(['gui.machine.preset_connecting {"name":"Codex"}', 'gui.machine.connect_late_hint'])
    expect(sheetActs()).toEqual(['gui.machine.connecting'])
    expect(store.get().mconnectCancelling).toBe(false)
    /* Well past the grace: still waiting, and nothing said about a cancel. */
    await act(async () => {
      await new Promise(res => setTimeout(res, 80))
    })
    expect(store.get().mconnectBusy).not.toBeNull()
    expect(store.get().mconnectStopped).toBe('')
    expect(sheetStatus()).toBe('gui.machine.connect_late_for {"s":"0"}')
    expect(note()).toBeNull()
    /* The connect lands, and is said as a landing. */
    await held.release(null)
    await settle()
    expect(toasts).toEqual(['gui.machine.connected_said {"name":"codex@box"}'])
    expect(store.get().mconnectBusy).toBeNull()
    expect(store.get().mconnectLate).toBe(false)
    expect(store.get().mconnectStopped).toBe('')
    expect(store.get().mconnectPending).toEqual([])
  })

  it('ends a too-late wait that gets no answer as possibly written, never as cancelled', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const { toasts } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: () => new Promise(() => {}),
      cancelRun: async () => false
    })
    store._resetForTests({ ceilingMs: 80, graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await click(sheetAct('gui.cancel'))
    await settle()
    expect(store.get().mconnectLate).toBe(true)
    await act(async () => {
      await new Promise(res => setTimeout(res, 160))
    })
    expect(sheetStatus()).toBe('gui.machine.connect_missed_head')
    expect(sheet()!.querySelector('.extAgents-by')!.className).toContain('extAgents-by-bad')
    expect(note()).toEqual({ t: 'gui.machine.connect_missed_head', said: 'gui.machine.connect_missed' })
    expect(sheet()!.querySelector('.extAgents-note')!.className).toContain('extAgents-note-warn')
    expect(store.get().mconnectBusy).toBeNull()
    expect(store.get().mconnectLate).toBe(false)
    expect(sheetActs()).toEqual(['gui.machine.connect_do'])
    expect(toasts).toEqual([])
  })

  it('takes back an unconfirmed note when the stop answers after the grace that nothing was running, and when the connect lands', async () => {
    /* The stop is sent, not awaited, so the grace can end before it answers and the form
       says the cancel is unconfirmed. A later answer that nothing was running turns that
       into the too-late note; a landing after it takes the note down and is toasted. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    let answerStop: (cancelled: boolean) => void = () => {}
    const { toasts } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: async () => held.connect(),
      cancelRun: () => new Promise<boolean>(res => (answerStop = res))
    })
    store._resetForTests({ graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await click(sheetAct('gui.cancel'))
    await act(async () => {
      await new Promise(res => setTimeout(res, 60))
    })
    expect(sheetStatus()).toBe('gui.machine.connect_unconfirmed_head')
    await act(async () => {
      answerStop(false)
    })
    await settle()
    expect(sheetStatus()).toBe('gui.machine.connect_missed_head')
    expect(note()).toEqual({ t: 'gui.machine.connect_missed_head', said: 'gui.machine.connect_missed' })
    await held.release(null)
    await settle()
    expect(note()).toBeNull()
    expect(store.get().mconnectStopped).toBe('')
    expect(toasts).toEqual(['gui.machine.connected_said {"name":"codex@box"}'])
  })

  it('leaves the note of a later press alone when an earlier press s stop answers late', async () => {
    /* Two presses on one form: the first one's stop answers only after the second press
       has ended in its own cancel. That late answer belongs to the first press, so the
       second's note stands -- the press, not the form, owns the correction. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const answers: Array<(cancelled: boolean) => void> = []
    install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: () => new Promise(() => {}),
      cancelRun: () => new Promise<boolean>(res => answers.push(res))
    })
    store._resetForTests({ graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    for (let press = 0; press < 2; press++) {
      await click(sheetAct('gui.machine.connect_do'))
      await click(sheetAct('gui.cancel'))
      await act(async () => {
        await new Promise(res => setTimeout(res, 60))
      })
      expect(sheetStatus()).toBe('gui.machine.connect_unconfirmed_head')
    }
    expect(answers).toHaveLength(2)
    await act(async () => {
      answers[0]!(false)
    })
    await settle()
    expect(sheetStatus()).toBe('gui.machine.connect_unconfirmed_head')
    /* The second press's own answer still corrects its own note. */
    await act(async () => {
      answers[1]!(false)
    })
    await settle()
    expect(sheetStatus()).toBe('gui.machine.connect_missed_head')
  })

  it('does not put the too-late note back over a connect that already landed', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    let answerStop: (cancelled: boolean) => void = () => {}
    const { toasts } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: async () => held.connect(),
      cancelRun: () => new Promise<boolean>(res => (answerStop = res))
    })
    store._resetForTests({ graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await click(sheetAct('gui.cancel'))
    await act(async () => {
      await new Promise(res => setTimeout(res, 60))
    })
    expect(sheetStatus()).toBe('gui.machine.connect_unconfirmed_head')
    await held.release(null)
    await settle()
    expect(note()).toBeNull()
    expect(toasts).toEqual(['gui.machine.connected_said {"name":"codex@box"}'])
    await act(async () => {
      answerStop(false)
    })
    await settle()
    expect(store.get().mconnectStopped).toBe('')
    expect(note()).toBeNull()
  })

  it('says the cancel once a stop that answers after the grace says it stopped the run', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    let answerStop: (cancelled: boolean) => void = () => {}
    install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: () => new Promise(() => {}),
      cancelRun: () => new Promise<boolean>(res => (answerStop = res))
    })
    store._resetForTests({ graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await click(sheetAct('gui.cancel'))
    await act(async () => {
      await new Promise(res => setTimeout(res, 60))
    })
    expect(store.get().mconnectStopped).toBe('unconfirmed')
    await act(async () => {
      answerStop(true)
    })
    await settle()
    expect(sheetStatus()).toBe('gui.machine.connect_cancelled_head')
    expect(note()).toEqual({ t: 'gui.machine.connect_cancelled_head', said: 'gui.machine.connect_cancelled' })
  })

  it('never says nothing was written when the stop gives no answer, whether it hangs or fails', async () => {
    /* Only the stop's answer says whether the run was stopped. A grace that ends with
       that answer missing, or with the call failing, knows nothing of the kind, so the
       form says the cancel was not confirmed and the entry may still be written. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const stops: Array<() => Promise<boolean>> = [() => new Promise(() => {}), () => Promise.reject(new Error('socket closed'))]
    install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: () => new Promise(() => {}),
      cancelRun: () => stops.shift()!()
    })
    store._resetForTests({ graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    for (let press = 0; press < 2; press++) {
      await click(sheetAct('gui.machine.connect_do'))
      await click(sheetAct('gui.cancel'))
      await act(async () => {
        await new Promise(res => setTimeout(res, 60))
      })
      expect(store.get().mconnectStopped).toBe('unconfirmed')
      expect(sheetStatus()).toBe('gui.machine.connect_unconfirmed_head')
      expect(note()).toEqual({ t: 'gui.machine.connect_unconfirmed_head', said: 'gui.machine.connect_unconfirmed' })
      expect(sheet()!.querySelector('.extAgents-note')!.className).toContain('extAgents-note-warn')
      expect(store.get().mconnectBusy).toBeNull()
      expect(store.get().mconnectCancelling).toBe(false)
      expect(sheetActs()).toEqual(['gui.machine.connect_do'])
    }
  })

  it('says the cancel when the connect itself refuses as cancelled after a stop that failed', async () => {
    /* The connect's own cancelled refusal is the server saying nothing was written, as
       much as the stop's true answer is: arriving after the grace, it corrects the note. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    const held = heldConnect()
    const { toasts } = install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: async () => held.connect(),
      cancelRun: () => Promise.reject(new Error('socket closed'))
    })
    store._resetForTests({ graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await click(sheetAct('gui.cancel'))
    await act(async () => {
      await new Promise(res => setTimeout(res, 60))
    })
    expect(store.get().mconnectStopped).toBe('unconfirmed')
    await held.release({ cancelled: "the run of sub-agent 'codex@box' was cancelled before it answered, so it was not added" })
    await settle()
    expect(store.get().mconnectStopped).toBe('cancelled')
    expect(note()).toEqual({ t: 'gui.machine.connect_cancelled_head', said: 'gui.machine.connect_cancelled' })
    expect(toasts).toEqual([])
  })

  it('says the cancel once the stop answers that it stopped the run, even with no answer from the connect', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [], on_machines: [] }
    ]
    install([row()], {
      machines: [ready()],
      presets: async () => presets,
      connectOnMachine: () => new Promise(() => {})
    })
    store._resetForTests({ graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.connect_do'))
    await click(sheetAct('gui.cancel'))
    await act(async () => {
      await new Promise(res => setTimeout(res, 60))
    })
    expect(store.get().mconnectStopped).toBe('cancelled')
    expect(note()).toEqual({ t: 'gui.machine.connect_cancelled_head', said: 'gui.machine.connect_cancelled' })
    expect(store.get().mconnectBusy).toBeNull()
    expect(store.get().mconnectCancelling).toBe(false)
  })

  it('says it is too late to cancel a Reconnect whose stop finds nothing running, and does not leave the row pending', async () => {
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [{ machine: 'box', name: 'codex@box' }], on_machines: [] },
    ]
    let release: () => void = () => {}
    const off = row({ name: 'codex@box', preset: 'codex', configured: true, enabled: false, machine: 'box' })
    const rows = [row(), off]
    const { acts, toasts } = install(rows, {
      machines: [ready({ agents_off_here: ['codex@box'] })],
      presets: async () => presets,
      act: async (op, r, args) => {
        acts.push([op, r.name, args || {}])
        if (op === 'toggle') {
          await new Promise<void>(res => (release = res))
          r.enabled = true
        }
        return rows
      },
      cancelRun: async () => false
    })
    store._resetForTests({ graceMs: 20 })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.reconnect_do'))
    await click(sheetAct('gui.cancel'))
    await act(async () => {
      await new Promise(res => setTimeout(res, 60))
    })
    expect(sheetStatus()).toBe('gui.machine.connect_late_for {"s":"0"}')
    expect(store.get().mconnectStopped).toBe('')
    await act(async () => {
      release()
    })
    await settle()
    expect(toasts).toEqual(['gui.machine.reconnected_said {"name":"codex@box"}'])
    expect(store.get().joining).toEqual({})
    expect(store.get().mconnectBusy).toBeNull()
    expect(store.get().mconnectStopped).toBe('')
  })

  it('leaves a cancelled Reconnect off the row as a failure, and says the cancel on the form', async () => {
    /* Reconnect is the agents page's own switch, run from the machine's side, so
       its run is the row's: Cancel stops it the same way, the refusal that says
       so is not kept on the row -- nothing was written, nothing failed -- and the
       row's pending mark goes with the wait. */
    const presets: PresetChoice[] = [
      { preset: 'codex', name: 'Codex', kind: 'acp', description: 'd', connected_here: false, off_on_machines: [{ machine: 'box', name: 'codex@box' }], on_machines: [] },
    ]
    let release: () => void = () => {}
    const off = row({ name: 'codex@box', preset: 'codex', configured: true, enabled: false, machine: 'box' })
    const rows = [row(), off]
    const { acts, toasts } = install(rows, {
      machines: [ready({ agents_off_here: ['codex@box'] })],
      presets: async () => presets,
      act: async (op, r, args) => {
        acts.push([op, r.name, args || {}])
        if (op === 'toggle') {
          await new Promise<void>(res => (release = res))
          throw { data: { detail: "the run of sub-agent 'codex@box' was cancelled before it answered, so it was not switched on", cancelled: true } }
        }
        return rows
      },
    })
    await mount()
    await openMachines()
    await openSheet('Lab box')
    await click(sheetAct('gui.machine.connect_here'))
    await click(sheetAct('gui.machine.reconnect_do'))
    expect(acts.at(-1)).toEqual(['toggle', 'codex@box', { enabled: true }])
    expect('codex@box' in store.get().joining).toBe(true)
    expect(sheetStatus()).toBe('gui.machine.connecting_for {"s":"0"}')
    await click(sheetAct('gui.cancel'))
    expect(acts.at(-1)).toEqual(['cancel_run', 'codex@box', {}])
    await act(async () => {
      release()
    })
    await settle()
    expect(sheetStatus()).toBe('gui.machine.connect_cancelled_head')
    expect(store.get().failed).toEqual({})
    expect(store.get().joining).toEqual({})
    expect(store.get().mconnectPending).toEqual([])
    expect(toasts).toEqual([])
  })

  it('offers an absent agent no machine when none is registered', async () => {
    install([
      row({
        name: 'codex',
        preset: 'codex',
        kind: 'cli',
        configured: false,
        enabled: false,
        probe_status: 'missing',
        probe_missing: 'codex'
      })
    ])
    await mount()
    await openSheet('codex')
    expect(field('gui.machine.where')).toBeNull()
    expect(sheetActs()).toEqual(['gui.agent.recheck'])
  })
})

describe('one-click installation', () => {
  const metadata = (state?: 'queued' | 'running' | 'succeeded' | 'failed'): NonNullable<ExtAgentRow['installation']> => ({
    availability: 'auto', reason: '', method: 'npm', candidate_version: '0.30.5', prepared: state === 'succeeded',
    operation: state ? { id: 'install-ui', state, phase: 'install', detail: `Worker ${state}`, retryable: state === 'failed',
      error_code: state === 'failed' ? 'install_failed' : null, started_at_ms: 1,
      finished_at_ms: state === 'succeeded' || state === 'failed' ? 2 : null } : null,
  })

  it.each(['claude_code', 'codex', 'opencode', 'hermes', 'openclaw', 'minimax_code', 'dsh', 'antigravity',
    'github_copilot', 'qwen_code', 'codebuddy', 'qoder', 'grok', 'kimi_code', 'kiro', 'pi'].flatMap(preset =>
    [false, true].map(needs_auth => ({ preset, needs_auth }))))(
    'installs $preset independently of authentication and preserves original connection controls ($needs_auth)', async ({ preset, needs_auth }) => {
    const r = row({ name: preset, preset, configured: false, enabled: false,
      probe_status: 'missing', installation: metadata() })
    const start = vi.fn(async () => ({ started: true, installation: metadata('queued') }))
    const f = install([r], { install: start })
    await mount()
    expect(controlOf(r.name)).toBe('gui.plug.install')
    await click(buttonOf(r.name))
    expect(start).toHaveBeenCalledTimes(1)
    expect(f.acts).toEqual([])
    expect(controlOf(r.name)).toBe('gui.ws.agent_que')
    expect(buttonOf(r.name)?.disabled).toBe(true)
    r.installation = metadata('succeeded')
    r.probe_status = 'attention'
    r.needs_auth = needs_auth
    await act(async () => { await store.resumeInstallations() })
    expect(rowNamed(r.name).textContent).toContain('gui.plug.installed_title')
    expect(f.acts).toEqual([])
    expect(f.confirms).toEqual([])
    if (needs_auth) {
      await act(async () => { await store.load(false) })
      expect(controlOf(r.name)).toBe('gui.agent.unauthorized')
      expect(rowNamed(r.name).textContent).toContain('gui.plug.installed_title')
      await openSheet(r.name)
      expect(sheetActs()).toEqual(['gui.agent.test_label'])
      expect(f.acts).toEqual([])
    } else {
      expect(controlOf(r.name)).toBe('gui.agent.connect')
      expect(buttonOf(r.name)?.className).toBe('extAgents-cbtn')
      await click(buttonOf(r.name))
      expect(f.acts.map(([op]) => op)).toEqual(['connect'])
    }
  })

  it.each(['missing', 'attention'])('connects local OpenCode through the Host installation when native is %s', async probe_status => {
    const choice = { provider: 'custom', model: 'custom/demo', key_id: 'alias', key_version: 1,
      binding_id: 'verified', revision: 1, capabilities: ['tools'], agent_protocol: 'chat', upstream_protocol: 'chat' }
    const r = row({ name: 'OpenCode', preset: 'opencode', configured: false, enabled: false,
      probe_status, installation: metadata(), gateway_choices: [choice], model_source: 'agent' })
    const start = vi.fn()
    const { acts } = install([r], { install: start })
    await mount()
    await openSheet(r.name)
    const picker = sheet()!.querySelector<HTMLSelectElement>('select[aria-label="gui.agent.model_gateway"]')!
    act(() => {
      picker.value = 'verified'
      picker.dispatchEvent(new Event('change', { bubbles: true }))
    })
    expect(sheetActs()).toEqual(['gui.agent.connect'])
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(start).not.toHaveBeenCalled()
    expect(acts).toEqual([['connect', 'OpenCode', { raven_model_transport: 'gateway', gateway_binding_id: 'verified',
      raven_model: { model: 'custom/demo', provider: 'custom' } }]])
  })

  it('keeps the original Qoder login refusal, Retry, Raven handoff and Model after automatic installation', async () => {
    const r = row({ name: 'Qoder', preset: 'qoder', configured: false, enabled: false,
      probe_status: 'missing', model_source: 'agent', installation: metadata() })
    const start = vi.fn(async () => ({ started: true, installation: metadata('queued') }))
    const connectAttempt = vi.fn(async () => { throw { data: {
      detail: 'Authentication is required. (auth methods: qodercli-login)',
      remedy: { kind: 'sign_in', command: 'qodercli' },
    } } })
    install([r], { install: start, act: connectAttempt })
    await mount()
    await click(buttonOf(r.name))
    expect(start).toHaveBeenCalledTimes(1)
    expect(connectAttempt).not.toHaveBeenCalled()
    r.installation = metadata('succeeded')
    r.probe_status = 'attention'
    await act(async () => { await store.resumeInstallations() })
    expect(controlOf(r.name)).toBe('gui.agent.connect')
    expect(connectAttempt).not.toHaveBeenCalled()
    await click(buttonOf(r.name))
    expect(connectAttempt).toHaveBeenCalledTimes(1)
    expect(controlOf(r.name)).toBe('gui.retry')
    expect(footOf(r.name)).toEqual({ k: 'gui.agent.st_connect_bad', r: 'gui.agent.why_sign_in' })
    await openSheet(r.name)
    expect(sheetActs()).toEqual(['gui.retry'])
    expect(sheet()!.querySelector('.extAgents-note-ask')).not.toBeNull()
    expect(sheet()!.querySelector('.extAgents-pm')?.textContent).toBe('gui.agent.model_managed')
    expect(sheet()!.textContent).not.toContain('gui.plug.installed_title')
    expect(store.get().rows[0]!.installation?.operation?.state).toBe('succeeded')
    expect(store.get().rows[0]!.installation?.prepared).toBe(true)
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(connectAttempt).toHaveBeenCalledTimes(2)
    expect(start).toHaveBeenCalledTimes(1)
  })

  it('offers a real Retry from the failed sheet without falling into Connect', async () => {
    const r = row({ name: 'qwen_code', preset: 'qwen_code', configured: false, enabled: false,
      probe_status: 'missing', installation: metadata('failed') })
    const running = metadata('running')
    running.operation!.id = 'install-retry'
    running.operation!.started_at_ms = 3
    const start = vi.fn(async () => ({ started: true, installation: running }))
    const f = install([r], { install: start })
    await mount()
    await openSheet(r.name)
    expect(sheetActs()).toEqual(['gui.retry'])
    expect(sheet()?.textContent).toContain('Worker failed')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(start).toHaveBeenCalledTimes(1)
    expect(sheetActs()).toEqual(['gui.agent.installing'])
    expect(f.acts).toEqual([])
  })

  it.each(['qwen_code', 'codex'].flatMap(preset => ['existing_installation', 'path_unreachable'].map(code => [preset, code])))('returns a %s %s refusal to the original Connect and sign-in flow', async (preset, error_code) => {
    const r = row({ name: preset, preset, configured: false, enabled: false,
      probe_status: 'missing', model_source: 'agent', installation: metadata() })
    const refused = metadata('failed')
    refused.prepared = null
    refused.method = preset === 'codex' ? 'npx' : 'npm'
    refused.operation!.error_code = error_code
    refused.operation!.retryable = false
    const start = vi.fn(async () => {
      r.probe_status = 'attention'
      r.installation = refused
      return { started: true, installation: refused }
    })
    const connectAttempt = vi.fn(async () => { throw { data: {
      detail: 'Authentication is required.', remedy: { kind: 'sign_in', command: preset },
    } } })
    install([r], { install: start, act: connectAttempt })
    await mount()
    await click(buttonOf(r.name))
    await act(async () => { await store.resumeInstallations() })
    expect(start).toHaveBeenCalledTimes(1)
    expect(controlOf(r.name)).toBe('gui.agent.connect')
    expect(rowNamed(r.name).textContent).not.toContain('gui.fail')
    expect(connectAttempt).not.toHaveBeenCalled()
    await click(buttonOf(r.name))
    expect(connectAttempt).toHaveBeenCalledTimes(1)
    expect(controlOf(r.name)).toBe('gui.retry')
    expect(footOf(r.name)).toEqual({ k: 'gui.agent.st_connect_bad', r: 'gui.agent.why_sign_in' })
    await openSheet(r.name)
    expect(sheetActs()).toEqual(['gui.retry'])
    expect(sheet()!.querySelector('.extAgents-note-ask')).not.toBeNull()
    expect(sheet()!.querySelector('.extAgents-pm')?.textContent).toBe('gui.agent.model_managed')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(connectAttempt).toHaveBeenCalledTimes(2)
    expect(start).toHaveBeenCalledTimes(1)
  })

  it.each(['qwen_code', 'codex', 'pi'])('retains the original %s controls across a temporarily busy installation resource', async preset => {
    const r = row({ name: preset, preset, configured: false, enabled: false,
      probe_status: 'attention', model_source: 'agent', installation: metadata('succeeded') })
    r.installation!.method = preset === 'codex' ? 'npx' : 'npm'
    const start = vi.fn()
    const f = install([r], { install: start })
    await mount()
    expect(controlOf(r.name)).toBe('gui.agent.connect')
    r.installation = { ...r.installation!, prepared: null }
    await act(async () => { await store.load(false, true) })
    expect(controlOf(r.name)).toBe('gui.agent.connect')
    await openSheet(r.name)
    expect(sheetActs()).toEqual(['gui.agent.connect'])
    expect(sheet()!.querySelector('.extAgents-pm')?.textContent).toBe('gui.agent.model_managed')
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(f.acts.map(([op]) => op)).toEqual(['connect'])
    expect(start).not.toHaveBeenCalled()
  })

  it.each(['qwen_code', 'codex'])('does not replace configured %s controls while installation verification is unknown', async preset => {
    const r = row({ name: preset, preset, configured: true, enabled: true,
      probe_status: 'ready', model_source: 'agent', installation: metadata('succeeded') })
    r.installation!.method = preset === 'codex' ? 'npx' : 'npm'
    const start = vi.fn()
    install([r], { install: start })
    await mount()
    const originalControl = controlOf(r.name)
    const originalFooter = footOf(r.name)
    r.installation = { ...r.installation!, prepared: null }
    await act(async () => { await store.load(false, true) })
    expect(controlOf(r.name)).toBe(originalControl)
    expect(footOf(r.name)).toEqual(originalFooter)
    await openSheet(r.name)
    expect(sheetActs()).not.toContain('gui.plug.install')
    expect(sheet()!.querySelector('.extAgents-pm')?.textContent).toBe('gui.agent.model_managed')
    expect(start).not.toHaveBeenCalled()
  })

  it('repairs an enabled row while preserving the live form across polling and terminal detection', async () => {
    const r = row({ name: 'qwen_code', preset: 'qwen_code', probe_status: 'missing', installation: metadata() })
    const start = vi.fn(async () => ({ started: true, installation: metadata('running') }))
    const f = install([r], { install: start })
    await mount()
    await openSheet(r.name)
    await typeInto(sheetTextarea(), 'Unsaved input')
    const field = sheetTextarea()!
    const epoch = store.get().epoch
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(start).toHaveBeenCalledTimes(1)
    r.installation = metadata('succeeded')
    r.probe_status = 'attention'
    await act(async () => { await store.resumeInstallations() })
    expect(sheetTextarea()).toBe(field)
    expect(field.value).toBe('Unsaved input')
    expect(store.get().epoch).toBe(epoch)
    expect(store.get().rows[0]).toMatchObject({ configured: true, enabled: true })
    expect(f.acts).toEqual([])
  })

  it('retains manual instructions for blocked platforms without calling the installer', async () => {
    const r = row({ name: 'qwen_code', preset: 'qwen_code', configured: false, enabled: false,
      probe_status: 'missing', installation: { ...metadata(), availability: 'blocked', reason: 'platform_unverified' } })
    const start = vi.fn()
    install([r], { install: start })
    await mount()
    expect(controlOf(r.name)).toBe('gui.agent.go_install')
    await click(buttonOf(r.name))
    expect(sheet()?.querySelector('.extAgents-inst')).not.toBeNull()
    expect(sheetActs()).toEqual(['gui.agent.recheck'])
    expect(start).not.toHaveBeenCalled()
  })

  it.each(['ready', 'attention'])('retains Connect for a pre-existing npm CLI reported as %s', async status => {
    const r = row({ name: 'qwen_code', preset: 'qwen_code', configured: false, enabled: false,
      probe_status: status, installation: { ...metadata(), prepared: null } })
    const start = vi.fn()
    const f = install([r], { install: start })
    await mount()
    expect(controlOf(r.name)).toBe('gui.agent.connect')
    await openSheet(r.name)
    expect(sheetActs()).toEqual(['gui.agent.connect'])
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(f.acts.map(([op]) => op)).toEqual(['connect'])
    expect(start).not.toHaveBeenCalled()
  })

  it.each(['npx', 'repair', 'pi'] as const)('retains Install for %s despite an available executable', async kind => {
    const r = row({ name: kind === 'pi' ? 'pi' : kind === 'npx' ? 'codex' : 'qwen_code', preset: kind === 'pi' ? 'pi' : kind === 'npx' ? 'codex' : 'qwen_code',
      configured: false, enabled: false, probe_status: 'attention',
      installation: { ...metadata(), method: kind === 'npx' ? 'npx' : 'npm', prepared: kind === 'npx' || kind === 'pi' ? null : false } })
    const start = vi.fn(async () => ({ started: true, installation: metadata('running') }))
    const f = install([r], { install: start })
    await mount()
    expect(controlOf(r.name)).toBe('gui.plug.install')
    await openSheet(r.name)
    expect(sheetActs()).toEqual(['gui.plug.install'])
    await click(sheet()!.querySelector('.extAgents-act button'))
    expect(start).toHaveBeenCalledTimes(1)
    expect(f.acts).toEqual([])
  })
})
