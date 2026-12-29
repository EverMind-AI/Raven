// @vitest-environment happy-dom
/* The whitelist that turns one `subagents.list` row into what the page draws,
 * and the memory that keeps a probe-less refetch from blanking a health line
 * the reader just saw.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

import { gone, resetCapabilities } from '../../rpc/capabilities'
import { FixtureTransport } from '../../rpc/fixtureTransport'
import { setGateway } from '../../rpc/gateway'
import { resetExtAgentsSeen, extAgentsFetch, extAgentRowOf, extAgentsSource, hasInstallationService, isFound, remeasures, sectionOf, stageOf, wizardSection } from './source'

import type { ExtAgentRowWire, Section } from './source'
import type { ExtAgentRow } from './types'

const wire = (over: Partial<ExtAgentRowWire>): ExtAgentRowWire => ({ name: 'codex', ...over } as ExtAgentRowWire)

/* A row with every field `ExtAgentRow` requires, for the classifier table
   below -- unlike `card()`, which only fills what one write-test call reads. */
function fullRow(over: Partial<ExtAgentRow> = {}): ExtAgentRow {
  return {
    name: 'agent',
    kind: 'cli',
    configured: false,
    enabled: false,
    probe_status: 'unknown',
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

/* A transport whose `subagents.list` answers from a queue, so a test can play
   a probing read and the probe-less read that follows it. */
function listing(...answers: ExtAgentRowWire[][]): { probes: boolean[]; sent: Array<Record<string, unknown>> } {
  const probes: boolean[] = []
  const sent: Array<Record<string, unknown>> = []
  const transport = new FixtureTransport({})
  transport.call = (async (method: string, params: { probe?: boolean }) => {
    expect(method).toBe('subagents.list')
    probes.push(!!params.probe)
    sent.push({ ...params })
    return { rows: answers.shift() ?? [] }
  }) as typeof transport.call
  setGateway(transport)
  return { probes, sent }
}

beforeEach(() => {
  resetExtAgentsSeen()
  resetCapabilities()
  vi.restoreAllMocks()
})

describe('installation contract compatibility', () => {
  const installation = {
    availability: 'blocked',
    reason: 'execution_unavailable',
    method: 'npm',
    candidate_version: '0.30.5',
    prepared: null,
    operation: null,
  } as const

  it('keeps installation preparation independent of the availability verdict', () => {
    const row = extAgentRowOf(wire({ installation, probe_status: 'attention' }))
    expect(row.installation).toEqual(installation)
    expect(row.probe_status).toBe('attention')
    expect(hasInstallationService(row)).toBe(true)
  })

  it('leaves older gateways without an installation field on the manual path', () => {
    for (const response of [wire({}), wire({ installation: null })]) {
      const row = extAgentRowOf(response)
      expect(row.installation).toBeUndefined()
      expect(hasInstallationService(row)).toBe(false)
    }
  })

  it('falls back after method-not-found but not after a connection failure', () => {
    const row = extAgentRowOf(wire({ installation }))
    gone('subagents.install', { code: -1 })
    expect(hasInstallationService(row)).toBe(true)
    gone('subagents.install', { code: -32601 })
    expect(hasInstallationService(row)).toBe(false)
  })
})

describe('one agent row', () => {
  /* A remedy is data the sheet renders, so only a well-formed one is kept: a
     kind the sheet has no words for would draw an empty fix where the server's
     sentence used to be. */
  it('reads the fix a failed test named, and drops anything that is not one', () => {
    const fixed = extAgentRowOf(wire({ last_test_remedy: { kind: 'setup', command: 'hermes model' } }))
    expect(fixed.last_test_remedy).toEqual({ kind: 'setup', command: 'hermes model' })
    const keyOnly = extAgentRowOf(wire({ last_test_remedy: { kind: 'api_key' } }))
    expect(keyOnly.last_test_remedy).toEqual({ kind: 'api_key', command: '' })
    expect('last_test_remedy' in extAgentRowOf(wire({}))).toBe(false)
    const junk = wire({ last_test_remedy: { kind: 'reboot' } as unknown as ExtAgentRowWire['last_test_remedy'] })
    expect('last_test_remedy' in extAgentRowOf(junk)).toBe(false)
    const fetch = extAgentRowOf(wire({ last_test_remedy: { kind: 'download', command: 'npx -y a@1' } }))
    expect(fetch.last_test_remedy).toEqual({ kind: 'download', command: 'npx -y a@1' })
  })

  /* The provider's refusals and the failures to answer are fixes too, and a
     step to type travels only beside the command that opens where to type it:
     alone it would tell the reader to type into nothing. */
  it('carries the reasoning effort and the agent menu that offers it', () => {
    const row = extAgentRowOf(
      wire({
        effort: 'high',
        effort_choices: [
          { value: 'low', name: 'Low' },
          { value: 'high', name: 'High' },
          { value: '', name: 'dropped' },
        ],
      }),
    )
    expect(row.effort).toBe('high')
    expect(row.effort_choices).toEqual([
      { value: 'low', name: 'Low' },
      { value: 'high', name: 'High' },
    ])
    expect(extAgentRowOf(wire({})).effort_choices).toEqual([])
  })

  it('reads the kinds past a credential, and keeps a step only beside its command', () => {
    const inAgent = extAgentRowOf(wire({ last_test_remedy: { kind: 'model', command: 'qwen', then: '/model' } }))
    expect(inAgent.last_test_remedy).toEqual({ kind: 'model', command: 'qwen', then: '/model' })
    const quit = extAgentRowOf(wire({ last_test_remedy: { kind: 'exited' } }))
    expect(quit.last_test_remedy).toEqual({ kind: 'exited', command: '' })
    const stray = extAgentRowOf(wire({ last_test_remedy: { kind: 'setup', then: '/auth' } }))
    expect(stray.last_test_remedy).toEqual({ kind: 'setup', command: '' })
    expect('then' in stray.last_test_remedy!).toBe(false)
    const oldNode = extAgentRowOf(wire({ last_test_remedy: { kind: 'runtime', needs: '22', found: '18.20.8' } }))
    expect(oldNode.last_test_remedy).toEqual({ kind: 'runtime', command: '', needs: '22', found: '18.20.8' })
  })

  /* The two about the agent's own account and files: a plan carries the page
     that sells one where a command would go, a broken config the command that
     says where it is wrong. */
  it('reads an account whose plan does not include the agent, and a config it cannot read', () => {
    const plan = extAgentRowOf(wire({ last_test_remedy: { kind: 'plan', command: 'https://www.kimi.com/code/#pricing' } }))
    expect(plan.last_test_remedy).toEqual({ kind: 'plan', command: 'https://www.kimi.com/code/#pricing' })
    const config = extAgentRowOf(wire({ last_test_remedy: { kind: 'config', command: 'kimi doctor config' } }))
    expect(config.last_test_remedy).toEqual({ kind: 'config', command: 'kimi doctor config' })
  })

  /* What to install, as the executable the probe did not find. Absent unless
     sent, so a server that predates it reads as "nothing named". */
  it('carries the executable a missing row lacks', () => {
    expect(extAgentRowOf(wire({ probe_status: 'missing', probe_missing: 'npx' })).probe_missing).toBe('npx')
    expect('probe_missing' in extAgentRowOf(wire({}))).toBe(false)
    /* The server sends null on every row that is not missing. */
    const unnamed = wire({ probe_missing: null as unknown as string })
    expect('probe_missing' in extAgentRowOf(unnamed)).toBe(false)
  })

  it('names its kind from the flag when the server sends none', () => {
    expect(extAgentRowOf(wire({ builtin: true })).kind).toBe('builtin')
    expect(extAgentRowOf(wire({})).kind).toBe('cli')
    expect(extAgentRowOf(wire({ kind: 'acp' })).kind).toBe('acp')
  })

  /* Three facts kept apart: knowing about it, being allowed to dispatch to it,
     and being able to run it. */
  it('keeps configured, enabled and the probe verdict apart', () => {
    const row = extAgentRowOf(wire({ configured: false, enabled: true, probe_status: 'ready' }))
    expect(row).toMatchObject({ configured: false, enabled: true, probe_status: 'ready' })
  })

  it('calls a verdict it was not given unknown', () => {
    expect(extAgentRowOf(wire({})).probe_status).toBe('unknown')
  })

  /* A field this mapper does not name is a field the island never sees. */
  it('carries the registered machine a row runs on, and null for one that runs here or a server that predates the field', () => {
    expect(extAgentRowOf(wire({ machine: 'ravenx2' })).machine).toBe('ravenx2')
    expect(extAgentRowOf(wire({})).machine).toBeNull()
    expect(extAgentRowOf(wire({ machine: '' })).machine).toBeNull()
  })

  it('is a whitelist, so an unnamed field does not reach the page', () => {
    const row = extAgentRowOf(wire({ command: ['codex', '--json'] } as Partial<ExtAgentRowWire>))
    expect(row).not.toHaveProperty('command')
  })

  it('reads a missing test verdict as no verdict rather than as a failure', () => {
    expect(extAgentRowOf(wire({})).last_test_ok).toBe(null)
    expect(extAgentRowOf(wire({ last_test_ok: false })).last_test_ok).toBe(false)
  })
})

describe('refetching the list', () => {
  /* A probe-less list reports every row as "unknown", which would blank the
     health line of a row that was ready a second ago -- connecting an agent
     would look like it broke it. */
  it('carries the last known verdict over a probe-less answer', async () => {
    const { probes } = listing(
      [wire({ probe_status: 'ready', probe_detail: 'v2 on PATH' })],
      [wire({})],
    )
    await extAgentsFetch(true)
    const [row] = await extAgentsFetch(false)
    expect(probes).toEqual([true, false])
    expect(row).toMatchObject({ probe_status: 'ready', probe_detail: 'v2 on PATH' })
  })

  /* With what it found absent: dropped, a missing npx row's sheet went back to
     offering the agent's own installer after any write. */
  it('carries what a missing row lacks along with its verdict', async () => {
    listing([wire({ probe_status: 'missing', probe_missing: 'npx' })], [wire({})])
    await extAgentsFetch(true)
    const [row] = await extAgentsFetch(false)
    expect(row).toMatchObject({ probe_status: 'missing', probe_missing: 'npx' })
  })

  /* Only a re-check asks the server to read the login shell again, and it asks
     by name: the capture runs the user's shell, which a plain listing on every
     page open must not pay for. */
  it('asks for a fresh login-shell capture only when told to', async () => {
    const { sent } = listing([], [], [])
    await extAgentsFetch(true, true)
    await extAgentsFetch(true)
    /* And through the source the store actually calls, which is where a
       re-check's second argument has to survive the hop. */
    await extAgentsSource.load(true, true)
    expect(sent).toEqual([
      { probe: true, refresh_login_env: true },
      { probe: true },
      { probe: true, refresh_login_env: true },
    ])
  })

  it('lets a probing answer overwrite what it remembered', async () => {
    listing(
      [wire({ probe_status: 'ready', probe_detail: 'v2 on PATH' })],
      [wire({ probe_status: 'missing', probe_detail: 'not on PATH' })],
    )
    await extAgentsFetch(true)
    const [row] = await extAgentsFetch(true)
    expect(row).toMatchObject({ probe_status: 'missing', probe_detail: 'not on PATH' })
  })

  /* Once a write's own re-read probes, a genuine "unknown" -- an empty or
     unparseable command -- is the newer evidence, not a blank to fill in. */
  it('does not carry a stale verdict onto a probing answer', async () => {
    listing(
      [wire({ probe_status: 'attention', probe_detail: 'not verified' })],
      [wire({ probe_status: 'unknown', probe_detail: 'command is empty' })],
    )
    await extAgentsFetch(true)
    const [row] = await extAgentsFetch(true)
    expect(row).toMatchObject({ probe_status: 'unknown', probe_detail: 'command is empty' })
  })

  it('remembers nothing about an agent it has not seen', async () => {
    listing([wire({ name: 'claude', probe_status: 'ready' })], [wire({ name: 'codex' })])
    await extAgentsFetch(true)
    const [row] = await extAgentsFetch(false)
    expect(row).toMatchObject({ name: 'codex', probe_status: 'unknown' })
  })

  it('forgets an agent that has left the list', async () => {
    listing(
      [wire({ probe_status: 'ready' })],
      [],
      [wire({})],
    )
    await extAgentsFetch(true)
    await extAgentsFetch(false)
    const [row] = await extAgentsFetch(false)
    expect(row?.probe_status).toBe('unknown')
  })
})

/* Every write the cards can make, and the re-read each one ends with: the list
   is refetched after a write rather than patched locally, so a row the server
   shaped differently than the page expected cannot drift. */
function writes(): { asked: Array<[string, Record<string, unknown>]> } {
  const asked: Array<[string, Record<string, unknown>]> = []
  const transport = new FixtureTransport({})
  transport.call = (async (method: string, params: Record<string, unknown>) => {
    asked.push([method, params])
    return { rows: [] }
  }) as typeof transport.call
  setGateway(transport)
  return { asked }
}

const card = (over: Partial<ExtAgentRow> = {}): ExtAgentRow =>
  ({ name: 'codex', preset: 'codex-cli', description: 'the cli one', configured: true, ...over } as ExtAgentRow)

describe('the seven writes a card can make', () => {
  it('sends a Raven model as a reference, without adding a provider key', async () => {
    const { asked } = writes()
    await extAgentsSource.act('model', card(), { raven_model: { provider: 'custom', model: 'custom/gpt-4.1' } })
    expect(asked[0]).toEqual(['subagents.update', { name: 'codex', raven_model: { provider: 'custom', model: 'custom/gpt-4.1' } }])
  })

  it('sends only the reference and verified route for a managed remote connection', async () => {
    const { asked } = writes()
    await extAgentsSource.connectOnMachine({ preset: 'opencode', kind: 'acp', name: 'OpenCode', description: '',
      connected_here: false, on_machines: [], off_on_machines: [] }, 'lab', '', {
      provider: 'custom', model: 'custom/sample', gateway_binding_id: 'verified',
    })
    expect(asked[0]).toEqual(['subagents.add', {
      preset: 'opencode', machine: 'lab', gateway_binding_id: 'verified', raven_model_transport: 'gateway',
      raven_model: { provider: 'custom', model: 'custom/sample' },
    }])
  })

  it('connects with the preset and the three fields a person can type', async () => {
    /* Only name / description / key travel: every execution field comes from
       the preset server-side, because a page that could post a command line
       would make "which agent is this" unanswerable. */
    const { asked } = writes()

    await extAgentsSource.act('connect', card({ preset: 'codex-cli' }), { new_name: 'mine', description: 'd', api_key: 'k' })

    expect(asked).toEqual([
      ['subagents.add', { preset: 'codex-cli', name: 'mine', description: 'd', api_key: 'k' }],
      ['subagents.list', { probe: true }],
    ])
  })

  it('updates without renaming when the name did not change', async () => {
    const { asked } = writes()

    await extAgentsSource.act('update', card(), { new_name: 'codex', description: 'a new line' })

    expect(asked[0]).toEqual(['subagents.update', {
      name: 'codex', new_name: undefined, description: 'a new line', api_key: undefined,
    }])
  })

  it('sets and clears the reasoning effort as its own update', async () => {
    const { asked } = writes()

    await extAgentsSource.act('effort', card(), { effort: 'high' })
    await extAgentsSource.act('effort', card(), { clear_effort: true })

    expect(asked.filter(([method]) => method === 'subagents.update')).toEqual([
      ['subagents.update', { name: 'codex', effort: 'high' }],
      ['subagents.update', { name: 'codex', clear_effort: true }],
    ])
  })

  it('toggles one switch for every kind of row', async () => {
    const { asked } = writes()

    await extAgentsSource.act('toggle', card(), { enabled: true })

    expect(asked[0]).toEqual(['subagents.toggle', { name: 'codex', enabled: true }])
  })

  it('migrates as a remove and an add, in that order', async () => {
    /* A stale transport is the one connect that cannot be a flag: there is no
       "change the transport" write, so it is an entry replaced rather than an
       entry mutated underneath its session handles. */
    const { asked } = writes()

    await extAgentsSource.act('migrate', card())

    expect(asked.map(([method]) => method))
      .toEqual(['subagents.remove', 'subagents.add', 'subagents.list'])
    expect(asked[1]).toEqual(['subagents.add', {
      preset: 'codex-cli', name: 'codex', description: 'the cli one',
    }])
  })

  it('tests a configured row against its config, and an unconfigured one against its preset', async () => {
    /* The one call here that spends the agent's own quota, which is why nothing
       runs it on page load. */
    const { asked } = writes()

    await extAgentsSource.act('test', card({ configured: true }))
    await extAgentsSource.act('test', card({ configured: false }))

    expect(asked.filter(([m]) => m === 'subagents.test').map(([, p]) => p.source))
      .toEqual(['config', 'preset'])
  })

  it('cancels a test by name alone', async () => {
    const { asked } = writes()

    await extAgentsSource.act('test_cancel', card())

    expect(asked[0]).toEqual(['subagents.test_cancel', { name: 'codex' }])
  })

  it('starts a build by name alone', async () => {
    const { asked } = writes()

    await extAgentsSource.act('build', card())

    expect(asked[0]).toEqual(['subagents.build', { name: 'codex' }])
  })
})

/* The menu read is not a write: it answers the menu now in force, and the same
   row rules decide which source a test would use. */
describe('the model menu re-read', () => {
  function menus(answer: Record<string, unknown>): Array<[string, Record<string, unknown>]> {
    const asked: Array<[string, Record<string, unknown>]> = []
    const transport = new FixtureTransport({})
    transport.call = (async (method: string, params: Record<string, unknown>) => {
      asked.push([method, params])
      return answer
    }) as typeof transport.call
    setGateway(transport)
    return asked
  }

  it('sends a configured row as config, with the force the caller gave', async () => {
    const asked = menus({
      ok: true,
      detail: 'connected; models: 2',
      models: [{ value: 'm1', name: 'One', group: 'Own key' }, { value: '', name: 'dropped' }],
      effort_choices: [{ value: 'high', name: 'High' }, { value: '', name: 'dropped' }],
    })

    const out = await extAgentsSource.refreshMenus(card({ configured: true }), true)

    expect(asked).toEqual([
      ['subagents.refresh_models', { name: 'codex', source: 'config', force: true }],
    ])
    expect(out).toEqual({
      ok: true,
      detail: 'connected; models: 2',
      models: [{ value: 'm1', name: 'One', group: 'Own key' }],
      effortChoices: [{ value: 'high', name: 'High' }],
    })
  })

  it('sends a preset row as preset, and keeps a failed read drawable', async () => {
    const asked = menus({
      ok: false,
      detail: 'the host is down',
      models: [{ value: 'old' }],
      effort_choices: [{ value: 'low' }],
    })

    const out = await extAgentsSource.refreshMenus(card({ configured: false }))

    expect(asked[0]).toEqual([
      'subagents.refresh_models',
      { name: 'codex', source: 'preset', force: false },
    ])
    expect(out).toEqual({
      ok: false,
      detail: 'the host is down',
      models: [{ value: 'old', name: '', group: '' }],
      effortChoices: [{ value: 'low', name: '' }],
    })
  })
})

/* A transport for a write and the re-read that ends it: `subagents.list`
   answers from one queue when asked to probe and from another when not, and
   every other method is acknowledged and forgotten. */
function roster(probed: ExtAgentRowWire[][], unprobed: ExtAgentRowWire[][] = []): { probes: boolean[] } {
  const probes: boolean[] = []
  const transport = new FixtureTransport({})
  transport.call = (async (method: string, params: { probe?: boolean }) => {
    if (method !== 'subagents.list') return {}
    probes.push(!!params.probe)
    return { rows: (params.probe ? probed : unprobed).shift() ?? [] }
  }) as typeof transport.call
  setGateway(transport)
  return { probes }
}

/* The read that ends a write asks for the probe when the write can have moved
   the verdict, and not otherwise. Read back off the source's own memory, the
   pre-connect "not verified" stayed on a row that had just connected until a
   reload -- the connect's own ping had recorded the verdict the last probe
   never saw. */
describe('the read that ends a write', () => {
  const unverified = wire({ probe_status: 'attention', probe_detail: 'capabilities not recorded yet -- run a test' })
  const verified = wire({ probe_status: 'ready', probe_detail: 'connected over ACP v1' })

  it('re-measures after a connect, so the pre-connect verdict is not read back off its own memory', async () => {
    const { probes } = roster([[unverified], [verified]])
    await extAgentsFetch(true)
    const [row] = await extAgentsSource.act('connect', card({ configured: false }))
    expect(probes).toEqual([true, true])
    expect(row).toMatchObject({ probe_status: 'ready', probe_detail: 'connected over ACP v1' })
  })

  it('re-measures after a test, so a test can clear a caveat instead of restating it', async () => {
    const { probes } = roster([[unverified], [verified]])
    await extAgentsFetch(true)
    const [row] = await extAgentsSource.act('test', card())
    expect(probes).toEqual([true, true])
    expect(row?.probe_status).toBe('ready')
  })

  /* Through the write itself, not only the predicate: `act` decides on its own
     whether a name is a rename, and the two must not drift apart. */
  it('re-measures after a rename, whose new name the memory has nothing under', async () => {
    const { probes } = roster([[unverified], [wire({ name: 'mine', probe_status: 'ready' })]])
    await extAgentsFetch(true)
    const [row] = await extAgentsSource.act('update', card(), { new_name: 'mine' })
    expect(probes).toEqual([true, true])
    expect(row).toMatchObject({ name: 'mine', probe_status: 'ready' })
  })

  /* The write a reader repeats, and one of the writes the machine is not
     re-measured for: the verdict it remembered stands. */
  it('keeps a description edit on the cheap list, with the verdict it remembered', async () => {
    const { probes } = roster([[unverified]], [[wire({})]])
    await extAgentsFetch(true)
    const [row] = await extAgentsSource.act('update', card(), { description: 'a new line' })
    expect(probes).toEqual([true, false])
    expect(row).toMatchObject({ probe_status: 'attention', probe_detail: 'capabilities not recorded yet -- run a test' })
  })

  it('asks for the probe after exactly the writes that can move the verdict', () => {
    const on = card()
    expect(remeasures('connect', on, {})).toBe(true)
    expect(remeasures('migrate', on, {})).toBe(true)
    expect(remeasures('model', on, { model: 'v/m2' })).toBe(true)
    expect(remeasures('model', on, { clear_model: true })).toBe(true)
    expect(remeasures('toggle', on, { enabled: true })).toBe(true)
    expect(remeasures('update', on, { api_key: 'sk-new' })).toBe(true)
    expect(remeasures('test', on, {})).toBe(true)
    /* The memory is keyed by name: without the probe a renamed row would read
       "unknown" and drop the caveat it had. A name written back unchanged is
       not a rename. */
    expect(remeasures('update', on, { new_name: 'mine' })).toBe(true)
    expect(remeasures('update', on, { new_name: on.name })).toBe(false)
    expect(remeasures('update', on, { description: 'new words' })).toBe(false)
    expect(remeasures('toggle', on, { enabled: false })).toBe(false)
    expect(remeasures('test_cancel', on, {})).toBe(false)
    expect(remeasures('build', on, {})).toBe(false)
  })
})

/* The onboarding wizard's two buckets, over the same row the settings page's
   `stageOf`/`sectionOf` reads -- moved here from ExtAgentsPage.tsx so
   both live beside the row shape they classify. */
describe('the wizard step sections', () => {
  const cases: Array<[string, Partial<ExtAgentRow>, Section, 'on' | 'avail' | null, boolean]> = [
    // label, row, sectionOf (the hub's), wizardSection, isFound
    ['the built-in agent', { builtin: true, enabled: true, probe_status: 'unknown' }, 'on', null, false],
    ['a vendored agent switched on', { vendored: true, enabled: true, probe_status: 'ready' }, 'on', 'on', false],
    /* Drawn as available -- the connected section switched it off and it needs
       somewhere to come back from -- but never counted: the step is about
       connecting something external. */
    ['a vendored agent switched off', { vendored: true, enabled: false, probe_status: 'attention' }, 'avail', 'avail', false],
    ['a preset this machine has, unverified', { configured: false, enabled: false, probe_status: 'attention' }, 'avail', 'avail', true],
    ['a preset never probed', { configured: false, enabled: false, probe_status: 'unknown' }, 'avail', 'avail', true],
    /* The hub's third section, not a first run's decision: an install is not a
       wizard step. */
    ['a preset this machine has never had', { kind: 'cli', configured: false, enabled: false, probe_status: 'missing' }, 'missing', null, false],
    /* An older server's build-in-flight flag: the hub files it under
       available; the step offers nothing, since its Connect would toggle an
       install that is not finished. */
    ['a preset mid-build on an older server', { configured: false, enabled: false, building: true, probe_status: 'ready' }, 'avail', null, false],
    ['a configured agent switched on', { configured: true, enabled: true, probe_status: 'ready' }, 'on', 'on', true],
    ['a configured agent switched off', { configured: true, enabled: false, probe_status: 'ready' }, 'avail', 'avail', true],
    ["a config row of Raven's own", { configured: true, enabled: true, own: true, probe_status: 'ready' }, 'on', 'on', false],
    [
      "one of Raven's own agents registered as a config row, known by its name",
      { name: 'Raven-Oncall', configured: true, enabled: false, probe_status: 'ready' },
      'avail',
      'avail',
      false,
    ],
    [
      'a configured agent off with its preset moved to another transport',
      { configured: true, enabled: false, probe_status: 'ready', upgrade_to: 'acp' },
      'avail',
      'avail',
      true,
    ],
    /* An endpoint, not a command on the machine: its connect is a key typed
       into the hub's sheet, which the step has not got. */
    ['an openai row with no key', { kind: 'openai', configured: false, enabled: false, has_api_key: false, probe_status: 'ready' }, 'avail', null, false],
    ['an openai row with a key, switched on', { kind: 'openai', configured: true, enabled: true, has_api_key: true, probe_status: 'ready' }, 'on', null, false],
  ]

  it.each(cases)('%s', (_label, over, hub, section, found) => {
    const row = fullRow(over)
    expect(sectionOf(row)).toBe(hub)
    expect(wizardSection(row)).toBe(section)
    expect(isFound(row)).toBe(found)
  })
})

/* A refusal the handshake already measured is named on the row instead of
   offered as a Connect that would spend a launch to be refused again. */
describe('a credential refusal the handshake measured', () => {
  it('rides the wire as needs_auth, and reads false from a server that predates it', () => {
    expect(extAgentRowOf(wire({ needs_auth: true })).needs_auth).toBe(true)
    expect(extAgentRowOf(wire({})).needs_auth).toBe(false)
  })

  it('names the row unauthorized only while it is off the roster', () => {
    const refused: Partial<ExtAgentRow> = {
      kind: 'acp',
      configured: false,
      enabled: false,
      probe_status: 'attention',
      needs_auth: true,
    }
    expect(stageOf(fullRow(refused))).toBe('unauthorized')
    expect(sectionOf(fullRow(refused))).toBe('avail')
    /* Connected: Disconnect stays whatever the credential has since done. */
    expect(stageOf(fullRow({ ...refused, configured: true, enabled: true }))).toBe('live')
    /* An endpoint's credential is the key field, settled by its own probe. */
    expect(stageOf(fullRow({ ...refused, kind: 'openai' }))).toBe('key')
    /* Off the roster with a preset that moved transport: stale before keyless,
       since the migration is written from the preset and needs no key -- but
       not before a refused handshake, which only a sign-in settles. */
    expect(stageOf(fullRow({ kind: 'openai', configured: true, enabled: false, has_api_key: false, upgrade_to: 'acp' }))).toBe('stale')
    expect(stageOf(fullRow({ ...refused, configured: true, enabled: false, upgrade_to: 'cli' }))).toBe('unauthorized')
    /* The flag only ever lands on a stored row, so a preset carrying one is
       still an add, not a migration of a row that does not exist. */
    expect(stageOf(fullRow({ kind: 'cli', configured: false, enabled: false, upgrade_to: 'acp' }))).toBe('add')
    /* The same row without the refusal is a preset to add. */
    expect(stageOf(fullRow({ ...refused, needs_auth: false }))).toBe('add')
  })
})
