// @vitest-environment happy-dom
import { act, cleanup, render } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { resetTranslator, setTranslator } from '../../i18n/t'
import * as confirmStore from '../../state/confirm'
import * as pageStore from '../../state/page'
import { resetSources, setSources } from '../../state/sources'
import { mountPageRoot } from '../../test/pageRoot'
import { InstanceModel } from './InstanceModel'
import * as store from './store'

import type { InstanceRow, SubagentsSource } from './types'

/* The chip's menu rows render from src/App.tsx into the shared #menu host, so
   the page's own root has to be standing for them to appear. */
mountPageRoot()

/* The host's own provider list, which an agent of raven's own picks from. Mocked
   the way the agents page's test mocks it: the list is the model island's, and
   what is under test here is which of the two lists this chip draws. */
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

/* Every wiring carries a roster, because the chip needs one to know which
   vocabulary its agent takes and draws nothing until it has an answer. The
   default says `hermes` is a third party, which is what the rest of this file
   is about; a test with something else to say passes its own. */
function wire(over: Partial<SubagentsSource> = {}): void {
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  vi.spyOn(pageStore, 'show').mockImplementation(() => {})
  vi.spyOn(confirmStore, 'ask').mockImplementation(() => {})
  setSources({
    subagents: {
      list: async () => [],
      roster: async () => [{ name: 'hermes', model_source: 'agent' }] as never,
      ...over,
    } as SubagentsSource,
  })
  document.body.innerHTML = '<div id="menu" data-open="false"></div><div id="toast"></div>'
}

const row = (agent = 'hermes'): InstanceRow =>
  ({ sessionKey: 's1', agent, handle: 'one', kind: 'acp' }) as InstanceRow

/* One roster row, which is where the chip reads the agent's model rule from --
   the same `model_source` the agents page reads, so the two cannot disagree.
   Loaded through the source, the way the panel loads it, rather than written
   into the store: the read under test is of whatever a real load left there. */
function roster(name: string, source: string, over: Partial<SubagentsSource> = {}): void {
  wire({ ...over, roster: async () => [{ name, model_source: source }] as never } as Partial<SubagentsSource>)
}

const chip = (): HTMLButtonElement | null => document.querySelector('.pane-imodel')
const menuRows = (): string[] =>
  [...document.querySelectorAll('#menu button')].map((b) => b.textContent || '')

async function mount(agent = 'hermes') {
  const view = render(<InstanceModel row={row(agent)} />)
  /* Two flushes: the roster the control asks for on mount, then the read its
     answer sets off. */
  await act(async () => { await Promise.resolve() })
  await act(async () => { await Promise.resolve() })
  return view
}

const OFFERED = [
  { value: 'hosted_vllm/hosted-vllm/qwen3.6-35B-A3B', name: 'qwen3.6-35B-A3B', group: 'Current' },
  { value: 'openrouter/openrouter/anthropic/claude-opus-5', name: 'claude-opus-5', group: 'OpenRouter' },
  { value: 'openrouter/openrouter/anthropic/claude-sonnet-5', name: 'claude-sonnet-5', group: 'OpenRouter' },
]

beforeEach(() => {
  store._resetForTests()
  hostModels.providers = []
  hostModels.loads = 0
})

afterEach(() => {
  cleanup()
  store._resetForTests()
  resetTranslator()
  resetSources()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('the model chip on an instance pane', () => {
  it('draws nothing until the roster says which vocabulary the agent takes', async () => {
    /* A pane can be open before anything has asked for a roster: desk
       restoration opens panes straight off the instance list, and the agents
       list is the only thing in the product that fetches one. Reading a missing
       roster as "third party" is how the capture gets drawn for one of raven's
       own, so the control sits the moment out and comes back when the answer
       does. */
    hostModels.providers = [{ id: 'deepseek', name: 'DeepSeek', models: ['deepseek-v4-pro'], configured: ['deepseek-v4-pro'], on: true }]
    let answer: (rows: never) => void = () => {}
    const held = new Promise<never>((resolve) => { answer = resolve })
    wire({
      instanceModel: async () => ({ model: null, availableModels: OFFERED }),
      roster: (() => held) as never,
    })
    await mount('ours')

    expect(chip()).toBeNull()

    await act(async () => {
      answer([{ name: 'ours', model_source: 'raven' }] as never)
      await Promise.resolve()
    })
    await act(async () => { await Promise.resolve() })

    expect(chip()).not.toBeNull()
    await act(async () => { chip()!.click() })
    const rows = menuRows()
    expect(rows.some((r) => r.includes('deepseek-v4-pro'))).toBe(true)
    expect(rows.some((r) => r.includes('claude-opus-5'))).toBe(false)
  })

  it("keeps a held model in view when the catalogue no longer lists it", async () => {
    /* The reason the ACP option builder prepends a `Current` group: a picker
       whose value is absent renders with nothing marked. The value goes absent
       for ordinary reasons -- the provider stopped listing it, someone typed
       it -- so it is put back rather than hidden. */
    hostModels.providers = [{ id: 'deepseek', name: 'DeepSeek', models: ['deepseek-v4-pro'], configured: ['deepseek-v4-pro'], on: true }]
    roster('ours', 'raven', { instanceModel: async () => ({ model: 'deepseek/retired-v3', availableModels: [] }) })
    await mount('ours')

    await act(async () => { chip()!.click() })

    const rows = menuRows()
    expect(rows.some((r) => r.includes('retired-v3'))).toBe(true)
    expect(rows.filter((r) => r.includes('retired-v3')).length).toBe(1)
  })

  it("draws one of raven's own from the host catalogue, not from its handshake", async () => {
    /* For an agent of raven's own the menu it advertised IS this host's
       catalogue, captured on a probe session and capped at forty per provider.
       The agents page stopped drawing that capture; drawing it here would put
       two menus on one catalogue. So the chip reads the live list, through the
       composer's own rule -- which is why the provider with nothing added shows
       its shortlist rather than nothing. */
    hostModels.providers = [
      { id: 'deepseek', name: 'DeepSeek', models: ['deepseek-v4-pro', 'deepseek-v4-flash'], configured: ['deepseek-v4-pro'], on: true },
      { id: 'off', name: 'Off', models: ['never'], configured: ['never'], on: false },
    ]
    roster('ours', 'raven', { instanceModel: async () => ({ model: null, availableModels: OFFERED }) })
    await mount('ours')

    await act(async () => { chip()!.click() })

    const rows = menuRows()
    expect(rows.some((r) => r.includes('deepseek-v4-pro'))).toBe(true)
    /* The handshake's own ids are gone, and so is the `Current` group the ACP
       option builder adds when a session sits on a model its list lacks. */
    expect(rows.some((r) => r.includes('claude-opus-5'))).toBe(false)
    expect(rows.some((r) => r.includes('qwen3.6-35B-A3B'))).toBe(false)
    /* A provider the reader has not connected is not a column to pick from. */
    expect(rows.some((r) => r.includes('never'))).toBe(false)
  })

  it('leaves a third party on the menu its own handshake advertised', async () => {
    /* Its credentials decide what it can run, and raven's ids would be refused
       by the agent itself. */
    hostModels.providers = [{ id: 'deepseek', name: 'DeepSeek', models: ['deepseek-v4-pro'], configured: ['deepseek-v4-pro'], on: true }]
    roster('hermes', 'agent', { instanceModel: async () => ({ model: null, availableModels: OFFERED }) })
    await mount()

    await act(async () => { chip()!.click() })

    const rows = menuRows()
    expect(rows.some((r) => r.includes('claude-opus-5'))).toBe(true)
    expect(rows.some((r) => r.includes('deepseek-v4-pro'))).toBe(false)
  })

  it('draws no chip for a product whose model its own folder manages', async () => {
    /* The agents page draws such a row as managed by itself; a chip offering a
       pick would be the page saying two things about one agent. */
    hostModels.providers = [{ id: 'deepseek', name: 'DeepSeek', models: ['deepseek-v4-pro'], configured: ['deepseek-v4-pro'], on: true }]
    roster('ownkey', 'fixed', { instanceModel: async () => ({ model: null, availableModels: OFFERED }) })
    await mount('ownkey')

    expect(chip()).toBeNull()
  })

  it('draws nothing for an agent that offers no menu', async () => {
    /* A cli agent has no such option, and neither does an acp agent that
       advertises none. For a reader those are the same fact: nothing to pick. */
    wire({ instanceModel: async () => ({ model: null, availableModels: [] }) })
    await mount()
    expect(chip()).toBeNull()
  })

  it('draws nothing when the source cannot answer', async () => {
    wire({ instanceModel: async () => { throw new Error('no') } })
    await mount()
    expect(chip()).toBeNull()
  })

  it('says the agent owns the choice rather than naming a model it did not pick', async () => {
    /* `model: null` is "whatever the agent chose", which this host cannot see --
       the probe's `currentValue` belongs to a throwaway session. Drawing that
       here would name a model this instance may never have run on. */
    wire({ instanceModel: async () => ({ model: null, availableModels: OFFERED }) })
    await mount()
    expect(chip()!.textContent).toBe('gui.imodel.agent')
    expect(chip()!.className).toContain('auto')
    expect(chip()!.dataset.tip).toBe('gui.imodel.agent_tip')
    expect(chip()!.hasAttribute('data-tip-wrap')).toBe(true)
    expect(chip()!.getAttribute('aria-description')).toBe('gui.imodel.agent_tip')
  })

  it('shows the short name of an override, not the id that was sent', async () => {
    wire({
      instanceModel: async () => ({
        model: 'openrouter/openrouter/anthropic/claude-opus-5',
        availableModels: OFFERED,
      }),
    })
    await mount()
    expect(chip()!.textContent).toBe('claude-opus-5')
    expect(chip()!.className).not.toContain('auto')
    expect(chip()!.dataset.tip).toBe('gui.imodel.set_tip')
  })

  it('falls back to the id when the agent named no short form', async () => {
    /* Honest last resort: long and provider-qualified, but it is what was
       offered. A prettier invented spelling would name a model under a name the
       agent never gave it. */
    wire({
      instanceModel: async () => ({
        model: 'some/opaque/id',
        availableModels: [{ value: 'some/opaque/id', name: '', group: '' }],
      }),
    })
    await mount()
    expect(chip()!.textContent).toBe('some/opaque/id')
  })

  it('sends the value and not the label when one is picked', async () => {
    const sent: Array<string | null> = []
    wire({
      instanceModel: async () => ({ model: null, availableModels: OFFERED }),
      instanceSetModel: async (_agent, _handle, model) => {
        sent.push(model)
        return { model, availableModels: OFFERED }
      },
    })
    await mount()
    act(() => { chip()!.click() })
    const opus = [...document.querySelectorAll<HTMLButtonElement>('#menu button')]
      .find((b) => (b.textContent || '').startsWith('claude-opus-5'))!
    await act(async () => { opus.click() })
    expect(sent).toEqual(['openrouter/openrouter/anthropic/claude-opus-5'])
    /* And the chip moved to what was actually applied, from the reply. */
    expect(chip()!.textContent).toBe('claude-opus-5')
  })

  it('offers the way back to the agent, always and first', async () => {
    const sent: Array<string | null> = []
    wire({
      instanceModel: async () => ({
        model: 'openrouter/openrouter/anthropic/claude-opus-5',
        availableModels: OFFERED,
      }),
      instanceSetModel: async (_agent, _handle, model) => {
        sent.push(model)
        return { model, availableModels: OFFERED }
      },
    })
    await mount()
    act(() => { chip()!.click() })
    expect(menuRows()[0]).toBe('gui.imodel.agent')
    await act(async () => { document.querySelector<HTMLButtonElement>('#menu button')!.click() })
    /* `null` clears, which is the only way back and must not be a sentinel id --
       an agent is free to offer a model called anything at all. */
    expect(sent).toEqual([null])
    expect(chip()!.textContent).toBe('gui.imodel.agent')
  })

  it('ticks the one in force, and only that one', async () => {
    wire({
      instanceModel: async () => ({
        model: 'openrouter/openrouter/anthropic/claude-opus-5',
        availableModels: OFFERED,
      }),
    })
    await mount()
    act(() => { chip()!.click() })
    const ticked = menuRows().filter((r) => r.includes('✓'))
    expect(ticked).toEqual(['claude-opus-5 ✓'])
  })

  it('breaks the list where the agent bucketed it', async () => {
    /* Forty ids in one unbroken run is not a menu anyone reads. The writer draws
       a flat list, so the agent's grouping survives as a separator. */
    wire({ instanceModel: async () => ({ model: null, availableModels: OFFERED }) })
    await mount()
    act(() => { chip()!.click() })
    const kinds = [...document.querySelectorAll('#menu > *')].map((n) => n.tagName)
    /* agent-own, rule, Current, rule, then the two OpenRouter rows together. */
    expect(kinds).toEqual(['BUTTON', 'HR', 'BUTTON', 'HR', 'BUTTON', 'BUTTON'])
  })

  it('keeps the chip where it was when the switch is refused', async () => {
    /* The manager refuses a value the agent does not advertise and the agent
       refuses one it will not write. Either way the chip must not move to a
       model the next turn will not run on. */
    wire({
      instanceModel: async () => ({
        model: 'openrouter/openrouter/anthropic/claude-opus-5',
        availableModels: OFFERED,
      }),
      instanceSetModel: async () => { throw { data: { detail: 'that one is not available' } } },
    })
    await mount()
    act(() => { chip()!.click() })
    const other = [...document.querySelectorAll<HTMLButtonElement>('#menu button')]
      .find((b) => (b.textContent || '').startsWith('claude-sonnet-5'))!
    await act(async () => { other.click() })
    expect(chip()!.textContent).toBe('claude-opus-5')
  })
})
