// @vitest-environment happy-dom
/* The onboarding wizard's agents step: the hub's rows in the two sections a
 * first run decides on, the writes a row's one control makes, and what the
 * step counts as done.
 */

import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { setTranslator } from '../../i18n/t'
import * as confirmStore from '../../state/confirm'
import { resetSources, setSources } from '../../state/sources'
import { AgentsStepBody } from './AgentsBody'
import * as store from './store'

import type { ExtAgentActArgs, ExtAgentRow, ExtAgentsSource } from './types'

/* The two source verbs the machine sheet's form uses; nothing here opens that form. */
const offMachine = {
  presets: async () => [],
  connectOnMachine: async () => ({ refused: 'no machine form in this test' }),
  cancelRun: async () => false,
  refreshMenus: async (r: ExtAgentRow) => ({
    ok: true,
    detail: '',
    models: r.model_choices || [],
    effortChoices: r.effort_choices || [],
  }),
}

/* React refuses act() outside a test runner it recognizes unless told. */
;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const toastWriter = vi.hoisted(() => ({ items: [] as string[] }))
vi.mock('../../state/toast', () => ({
  show: (text: string) => {
    toastWriter.items.push(text)
  },
}))

function row(over: Partial<ExtAgentRow> = {}): ExtAgentRow {
  return {
    name: 'claude_code',
    preset: 'claude_code',
    kind: 'acp',
    configured: false,
    enabled: false,
    probe_status: 'ready',
    probe_detail: '',
    has_api_key: false,
    description: '',
    test_running: false,
    last_test_ok: null,
    last_test_at_ms: null,
    last_test_detail: '',
    ...over,
  }
}

/* Same seam production wires: a stand-in translator on setTranslator (it
   returns its key, so tests assert catalogue keys, not translations) and a
   fixture source on sources.extAgents. `refuse` names rows whose write the
   source rejects with that sentence. */
function install(rows: ExtAgentRow[], refuse: Record<string, string> = {}) {
  const acts: Array<[string, string, ExtAgentActArgs]> = []
  const loads: boolean[] = []
  const source: ExtAgentsSource = {
    ...offMachine,
    load: async (probe) => {
      loads.push(!!probe)
      return rows
    },
    act: async (op, r, args) => {
      acts.push([op, r.name, args || {}])
      if (refuse[r.name]) throw { data: { detail: refuse[r.name] } }
      if (op === 'toggle') r.enabled = !!(args as { enabled?: boolean } | undefined)?.enabled
      if (op === 'connect') { r.configured = true; r.enabled = true }
      return rows
    },
  }
  toastWriter.items = []
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  setSources({ extAgents: source })
  return { source, acts, loads }
}

const rowsOf = (): HTMLElement[] => [...document.querySelectorAll<HTMLElement>('.extAgents-row')]
const rowNamed = (name: string): HTMLElement => rowsOf().find((r) => r.querySelector('.extAgents-t')!.textContent === name)!
const control = (name: string): HTMLElement => rowNamed(name).querySelector('.extAgents-ctl')!.firstElementChild as HTMLElement
const sectionOf = (name: string): string => rowNamed(name).closest('.extAgents-sec')!.querySelector('.extAgents-hd b')!.textContent!
const sectionNamed = (label: string): HTMLElement | null =>
  [...document.querySelectorAll<HTMLElement>('.extAgents-sec')].find((g) => g.querySelector('.extAgents-hd b')!.textContent === label) ?? null
const sectionCount = (label: string): string | null => sectionNamed(label)?.querySelector('.extAgents-n')?.textContent ?? null

const mounted = async (rows: ExtAgentRow[], refuse: Record<string, string> = {}) => {
  const h = install(rows, refuse)
  render(<AgentsStepBody />)
  await act(async () => {
    await store.load(true)
  })
  return h
}

afterEach(() => {
  cleanup()
  resetSources()
  store._resetForTests()
  confirmStore._resetForTests()
})

describe('the onboarding wizard\'s agents step', () => {
  it('shows a scanning placeholder before the first answer lands', async () => {
    let resolveLoad: (rows: ExtAgentRow[]) => void = () => {}
    install([])
    setSources({ extAgents: { ...offMachine, load: () => new Promise((res) => (resolveLoad = res)), act: async () => [] } })
    render(<AgentsStepBody />)
    await act(async () => {
      void store.load(true)
    })
    expect(screen.getByText('gui.agent.setup_scanning')).toBeTruthy()
    expect(sectionCount('gui.agent.g_avail')).toBe('0')

    await act(async () => {
      resolveLoad([])
    })
    expect(screen.queryByText('gui.agent.setup_scanning')).toBeNull()
  })

  it('draws available and connected, then Raven\'s shipped specialists as a group of their own', async () => {
    await mounted([
      row({ name: 'preset_a', configured: false, enabled: false }),
      row({ name: 'switched_on', configured: true, enabled: true }),
      row({ name: 'shipped', vendored: true, configured: false, enabled: true }),
    ])
    const labels = [...document.querySelectorAll('.extAgents-sec .extAgents-hd b')].map((b) => b.textContent)
    expect(labels).toEqual(['gui.agent.g_avail', 'gui.agent.g_on', 'gui.agent.g_shipped {"n":1}'])
    expect(sectionCount('gui.agent.g_avail')).toBe('1')
    expect(sectionCount('gui.agent.g_on')).toBe('1')
    /* The heading says how many already. */
    expect(sectionCount('gui.agent.g_shipped {"n":1}')).toBeNull()
    expect(sectionOf('shipped')).toBe('gui.agent.g_shipped {"n":1}')
    expect(control('preset_a').textContent).toBe('gui.agent.connect')
    expect(control('switched_on').textContent).toBe('gui.agent.disconnect')
    /* Part of Raven, and still the reader's to take off the roster: the server
       switches a shipped folder off with a row of its own, the way it switches
       any other. Grouped apart, offered the same verb. */
    expect(control('shipped').textContent).toBe('gui.agent.disconnect')
    expect(rowsOf().map((r) => r.querySelector('.extAgents-t')!.textContent)).toEqual(['preset_a', 'switched_on', 'shipped'])
  })

  it('leaves out the built-in loop, an openai endpoint and a command this machine has not got', async () => {
    await mounted([
      row({ name: 'Raven', kind: 'builtin', builtin: true, enabled: true }),
      row({ name: 'miro', kind: 'openai', configured: true, enabled: true, has_api_key: true }),
      row({ name: 'gone', kind: 'cli', configured: false, enabled: false, probe_status: 'missing' }),
    ])
    expect(rowsOf()).toEqual([])
    expect(sectionNamed('gui.agent.g_on')).toBeNull()
  })

  it('opens on what Raven does with the agents it connects, before the roster', async () => {
    await mounted([row({ name: 'Codex', kind: 'acp', configured: false, enabled: false, probe_status: 'ready' })])
    const lede = document.querySelector('.extAgents-lede')!
    expect(lede.textContent).toBe('gui.page.agents_sub')
    expect(lede.compareDocumentPosition(document.querySelector('.extAgents-sec')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('says which registered machine a row runs on, after its name, and nothing on a row that runs here', async () => {
    await mounted([row({ name: 'claude_code' }), row({ name: 'claude_code@ravenx2', machine: 'ravenx2' })])
    expect(rowNamed('claude_code').querySelector('.extAgents-mc')).toBeNull()
    const chip = rowNamed('claude_code@ravenx2').querySelector('.extAgents-nm .extAgents-mc')!
    expect(chip.textContent).toBe('ravenx2')
    expect(chip.getAttribute('data-tip')).toBe('gui.agent.on_machine {"id":"ravenx2"}')
    expect(chip.getAttribute('aria-description')).toBe('gui.agent.on_machine {"id":"ravenx2"}')
  })

  it('says so when this machine has no agent of its own to connect', async () => {
    await mounted([row({ name: 'raven_coder', vendored: true, configured: true, enabled: true })])
    expect(sectionNamed('gui.agent.g_avail')!.querySelector('.extAgents-empty')!.textContent).toBe('gui.agent.setup_none')
    expect(sectionOf('raven_coder')).toBe('gui.agent.g_shipped {"n":1}')
  })

  it('shows no empty note once an agent of the reader\'s own is found', async () => {
    await mounted([row({ name: 'preset_a' })])
    expect(document.querySelector('.extAgents-empty')).toBeNull()
  })

  it('names a refused row instead of offering to connect it', async () => {
    const { acts } = await mounted([row({ name: 'refused', kind: 'acp', probe_status: 'attention', needs_auth: true })])
    expect(sectionCount('gui.agent.g_avail')).toBe('1')
    const btn = control('refused') as HTMLButtonElement
    expect(btn.textContent).toBe('gui.agent.unauthorized')
    expect(btn.disabled).toBe(true)
    await act(async () => {
      fireEvent.click(btn)
    })
    expect(acts).toEqual([])
  })

  it('a row is a plain row: nothing to press but its one control, and no sheet opens', async () => {
    await mounted([row({ name: 'preset_a' })])
    const r = rowNamed('preset_a')
    expect(r.getAttribute('role')).toBeNull()
    expect(r.getAttribute('tabindex')).toBeNull()
    await act(async () => {
      fireEvent.click(r)
    })
    expect(store.get().sheet).toBeNull()
  })

  it('connects a preset through act(connect) and a switched-off configured row through act(toggle)', async () => {
    const { acts } = await mounted([
      row({ name: 'preset_a', configured: false, enabled: false }),
      row({ name: 'off_one', configured: true, enabled: false }),
    ])
    await act(async () => {
      fireEvent.click(control('preset_a'))
    })
    await act(async () => {
      fireEvent.click(control('off_one'))
    })
    expect(acts).toEqual([
      ['connect', 'preset_a', {}],
      ['toggle', 'off_one', { enabled: true }],
    ])
    expect(sectionOf('preset_a')).toBe('gui.agent.g_on')
    expect(sectionOf('off_one')).toBe('gui.agent.g_on')
  })

  it('connects a stale row through act(migrate) only after the hub\'s confirm is answered', async () => {
    /* A flag would have left `upgrade_to` standing and the old command line
       in place; the remove plus add drops the handles of runs in flight,
       hence the question -- the same one the hub asks. */
    const { acts } = await mounted([row({ name: 'pi', configured: true, enabled: false, upgrade_to: 'acp' })])
    expect(rowNamed('pi').querySelector('.extAgents-one')!.textContent).toContain('gui.agent.tag_stale')

    await act(async () => {
      fireEvent.click(control('pi'))
    })
    expect(confirmStore.get().open).toBe(true)
    expect(confirmStore.get().title).toBe('gui.agent.migrate_do')
    expect(acts).toEqual([])

    await act(async () => {
      confirmStore.answer(true)
    })
    expect(acts).toEqual([['migrate', 'pi', {}]])
  })

  it('offers a shipped agent switched off, and switches it back on', async () => {
    await mounted([row({ name: 'raven_coder', vendored: true, configured: false, enabled: false })])
    expect(sectionOf('raven_coder')).toBe('gui.agent.g_shipped {"n":1}')
    expect(store.stepDone()).toBe(false)
    await act(async () => {
      fireEvent.click(control('raven_coder'))
    })
    expect(sectionOf('raven_coder')).toBe('gui.agent.g_shipped {"n":1}')
    /* Back on, it offers the way off again, as any connected agent does. */
    expect(control('raven_coder').textContent).toBe('gui.agent.disconnect')
    /* Drawn as connected, still not counted: the step is about an external agent. */
    expect(store.stepDone()).toBe(false)
  })

  it('says connecting on the row while the write is in flight', async () => {
    let release: (rows: ExtAgentRow[]) => void = () => {}
    const rows = [row({ name: 'preset_a' })]
    install(rows)
    setSources({
      extAgents: {
        ...offMachine,
        load: async () => rows,
        act: () => new Promise<ExtAgentRow[]>((res) => (release = res)),
      },
    })
    render(<AgentsStepBody />)
    await act(async () => {
      await store.load(true)
    })
    await act(async () => {
      fireEvent.click(control('preset_a'))
    })
    expect(control('preset_a').tagName).toBe('SPAN')
    expect(control('preset_a').textContent).toBe('gui.agent.testing')
    expect(rowNamed('preset_a').querySelector('.extAgents-one-work')).not.toBeNull()

    await act(async () => {
      release([row({ name: 'preset_a', configured: true, enabled: true })])
    })
    expect(control('preset_a').textContent).toBe('gui.agent.disconnect')
  })

  it('keeps a refused connect on the row in red with Retry, and Retry sends it again', async () => {
    /* The hub's rule, not the toast the old step used: a refusal is a state
       the row is in, so the reason is still there when the reader looks. */
    const refuse: Record<string, string> = { preset_a: 'did not answer a test message' }
    const { acts } = await mounted([row({ name: 'preset_a' })], refuse)
    await act(async () => {
      fireEvent.click(control('preset_a'))
    })
    /* In the reader's words, with the step the row itself has to carry: the
       wizard opens no sheet, so there is nowhere else for it to be. The
       server's English sentence is not the line any more. */
    expect(rowNamed('preset_a').querySelector('.extAgents-foot-k')!.textContent).toBe('gui.agent.st_connect_bad')
    expect(rowNamed('preset_a').querySelector('.extAgents-foot-r')!.textContent).toBe('gui.agent.why_hover')
    /* ...and the sentence is kept on hover: with no sheet to fold it into, it
       is the only reason this row has. */
    const row2 = rowNamed('preset_a').querySelector('.extAgents-row2')!
    expect(row2.getAttribute('data-tip')).toBe('did not answer a test message')
    expect(row2.hasAttribute('data-tip-wrap')).toBe(true)
    expect(row2.getAttribute('aria-description')).toBe('did not answer a test message')
    expect(control('preset_a').textContent).toBe('gui.retry')
    expect(toastWriter.items).toEqual([])

    delete refuse.preset_a
    await act(async () => {
      fireEvent.click(control('preset_a'))
    })
    expect(acts).toEqual([
      ['connect', 'preset_a', {}],
      ['connect', 'preset_a', {}],
    ])
    expect(rowNamed('preset_a').querySelector('.extAgents-row2')).toBeNull()
    expect(control('preset_a').textContent).toBe('gui.agent.disconnect')
  })

  it('puts the command on the row itself, since the wizard opens no sheet to hold it', async () => {
    const rows = [row({ name: 'Codex', preset: 'codex' })]
    install(rows)
    setSources({
      extAgents: {
        ...offMachine,
        load: async () => rows,
        act: async () => {
          throw { data: { detail: 'English', remedy: { kind: 'sign_in', command: 'codex login' } } }
        },
      },
    })
    render(<AgentsStepBody />)
    await act(async () => {
      await store.load(true)
    })
    await act(async () => {
      fireEvent.click(control('Codex'))
    })
    /* The command is a piece of code inside the sentence, not part of it. */
    expect(rowNamed('Codex').querySelector('.extAgents-foot-k')!.textContent).toBe('gui.agent.st_connect_bad')
    expect(rowNamed('Codex').querySelector('.extAgents-foot-r')!.textContent).toBe(
      `gui.agent.row_run ${JSON.stringify({ why: 'gui.agent.why_sign_in', command: 'codex login', button: 'gui.retry' })}`,
    )
    expect(rowNamed('Codex').querySelector('.extAgents-foot-r code')!.textContent).toBe('codex login')
  })

  it.each([
    [{ kind: 'setup', command: 'qwen', then: '/auth' }, 'gui.agent.why_setup', 'gui.agent.row_run_then'],
    [{ kind: 'silent', command: 'qwen hi' }, 'gui.agent.why_silent', 'gui.agent.row_run_diagnose'],
  ])('puts a fix typed inside the agent, or a command that only says why, on the row as that (%o)', async (remedy, why, line) => {
    const rows = [row({ name: 'Qwen Code', preset: 'qwen_code' })]
    install(rows)
    setSources({
      extAgents: {
        ...offMachine,
        load: async () => rows,
        act: async () => {
          throw { data: { detail: 'English', remedy } }
        },
      },
    })
    render(<AgentsStepBody />)
    await act(async () => {
      await store.load(true)
    })
    await act(async () => {
      fireEvent.click(control('Qwen Code'))
    })
    const vars = 'then' in remedy ? { why, command: remedy.command, then: remedy.then, button: 'gui.retry' } : { why, command: remedy.command, button: 'gui.retry' }
    const r = rowNamed('Qwen Code')
    expect(r.querySelector('.extAgents-foot-k')!.textContent).toBe('gui.agent.st_connect_bad')
    expect(r.querySelector('.extAgents-foot-r')!.textContent).toBe(`${line} ${JSON.stringify(vars)}`)
    /* Each command is a piece of code inside the sentence, the step after it too. */
    const codes = [...r.querySelectorAll('.extAgents-foot-r code')].map((c) => c.textContent)
    expect(codes).toEqual('then' in remedy ? [remedy.command, remedy.then] : [remedy.command])
  })

  /* A plan's `command` is the page that sells one: a row that told the reader
     to "run" a URL in a terminal would be telling them to do the wrong thing
     with the right address, so the row says to open it; without one there is
     only the reason. A config's check is a command that says where the file is
     wrong, as the sheet puts it, so the row names it as that. */
  it.each([
    [{ kind: 'plan', command: 'https://www.kimi.com/code/#pricing' }, 'gui.agent.why_plan', 'gui.agent.row_open'],
    [{ kind: 'plan', command: '' }, 'gui.agent.why_plan', ''],
    [{ kind: 'config', command: 'kimi doctor config' }, 'gui.agent.why_config', 'gui.agent.row_run_diagnose'],
  ])('puts an account or config fix on the row as what it is (%o)', async (remedy, why, line) => {
    const rows = [row({ name: 'Kimi Code', preset: 'kimi_code' })]
    install(rows)
    setSources({
      extAgents: {
        ...offMachine,
        load: async () => rows,
        act: async () => {
          throw { data: { detail: 'English', remedy } }
        },
      },
    })
    render(<AgentsStepBody />)
    await act(async () => {
      await store.load(true)
    })
    await act(async () => {
      fireEvent.click(control('Kimi Code'))
    })
    const r = rowNamed('Kimi Code')
    expect(r.querySelector('.extAgents-foot-k')!.textContent).toBe('gui.agent.st_connect_bad')
    const said = r.querySelector('.extAgents-foot-r')!.textContent
    expect(said).toBe(line ? `${line} ${JSON.stringify({ why, command: remedy.command, button: 'gui.retry' })}` : why)
    expect([...r.querySelectorAll('.extAgents-foot-r code')].map((c) => c.textContent)).toEqual(remedy.command ? [remedy.command] : [])
  })

  it('says where to look for a download, rather than the adapter\'s long command', async () => {
    const rows = [row({ name: 'Claude Code', preset: 'claude_code' })]
    install(rows)
    setSources({
      extAgents: {
        ...offMachine,
        load: async () => rows,
        act: async () => {
          throw { data: { detail: 'English', remedy: { kind: 'download', command: 'npx -y @agentclientprotocol/claude-agent-acp@0.79.0' } } }
        },
      },
    })
    render(<AgentsStepBody />)
    await act(async () => {
      await store.load(true)
    })
    await act(async () => {
      fireEvent.click(control('Claude Code'))
    })
    expect(rowNamed('Claude Code').querySelector('.extAgents-foot-k')!.textContent).toBe('gui.agent.st_connect_bad')
    expect(rowNamed('Claude Code').querySelector('.extAgents-foot-r')!.textContent).toBe(
      `gui.agent.row_download ${JSON.stringify({ button: 'gui.retry' })}`,
    )
    expect(rowNamed('Claude Code').querySelector('.extAgents-foot-r code')).toBeNull()
  })

  it('keeps the install control label on the wrapper around its button', async () => {
    const r = row({ name: 'preset_a', configured: false, enabled: false, installation: {
      availability: 'auto', reason: '', method: 'npm', candidate_version: '0.30.5', prepared: false, operation: null,
    } })
    await mounted([r])
    const holder = control(r.name)
    const button = holder.querySelector('button')!
    expect(holder.className).toBe('tip-wrap')
    expect(holder.dataset.tip).toBe('gui.plug.install')
    expect(holder.hasAttribute('disabled')).toBe(false)
    expect(button.className).toBe('mini go')
    expect(button.getAttribute('aria-label')).toBe('gui.plug.install')
    expect(button.getAttribute('aria-description')).toBe('gui.plug.install')
    expect(button.hasAttribute('title')).toBe(false)
    expect(button.hasAttribute('data-tip')).toBe(false)
  })

  it('disconnects a connected row through act(toggle, {enabled: false})', async () => {
    const { acts } = await mounted([row({ name: 'switched_on', configured: true, enabled: true })])
    await act(async () => {
      fireEvent.click(control('switched_on'))
    })
    expect(acts).toEqual([['toggle', 'switched_on', { enabled: false }]])
    expect(sectionOf('switched_on')).toBe('gui.agent.g_avail')
  })

  it('is done once an external agent is connected, whatever the shipped ones do', async () => {
    await mounted([
      row({ name: 'shipped', vendored: true, configured: false, enabled: true }),
      row({ name: 'preset_a', configured: false, enabled: false }),
    ])
    expect(store.stepDone()).toBe(false)
    await act(async () => {
      fireEvent.click(control('preset_a'))
    })
    expect(store.stepDone()).toBe(true)
    expect(store.found().map((r) => r.name)).toEqual(['preset_a'])
  })

  /* An install can register one of Raven's own agents as a config row, which
     says it is Raven's either through the wire's `own` or only by a name
     `catalogue.ts` lists as Raven's. */
  it("files Raven's own config rows with the shipped ones, and never counts them", async () => {
    await mounted([
      row({ name: 'Raven-Design', preset: undefined, configured: true, enabled: true, own: true }),
      row({ name: 'Raven-Oncall', preset: undefined, configured: true, enabled: false }),
      row({ name: 'preset_a', configured: false, enabled: false }),
    ])
    expect(sectionOf('Raven-Design')).toBe('gui.agent.g_shipped {"n":2}')
    expect(sectionOf('Raven-Oncall')).toBe('gui.agent.g_shipped {"n":2}')
    expect(store.stepDone()).toBe(false)
    expect(store.found().map((r) => r.name)).toEqual(['preset_a'])
  })
})
