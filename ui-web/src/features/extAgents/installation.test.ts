// @vitest-environment happy-dom
/** Installation lifecycle over a fake source, without Agent or network execution. */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { setTranslator } from '../../i18n/t'
import { absorb, gone, has, resetCapabilities } from '../../rpc/capabilities'
import { FixtureTransport } from '../../rpc/fixtureTransport'
import { setGateway } from '../../rpc/gateway'
import { resetSources, setSources } from '../../state/sources'
import { canInstall, installationView } from './installation'
import { extAgentsSource } from './source'
import * as store from './store'

import type { SubagentInstallation, SubagentInstallOperation } from '../../rpc/generated'
import type { ExtAgentRow, ExtAgentsSource } from './types'

vi.mock('../../state/page', async (original) => ({ ...await original<typeof import('../../state/page')>(), show: vi.fn() }))

function operation(state: SubagentInstallOperation['state'], id = 'one'): SubagentInstallOperation {
  return { id, state, phase: 'install', detail: `Worker ${state}`, error_code: state === 'failed' ? 'install_failed' : null,
    retryable: state === 'failed', started_at_ms: id === 'one' ? 1 : 2,
    finished_at_ms: state === 'failed' || state === 'succeeded' ? 3 : null }
}

function installation(op: SubagentInstallOperation | null = null): SubagentInstallation {
  return { availability: 'auto', reason: '', method: 'npm', candidate_version: '0.30.5',
    prepared: op?.state === 'succeeded', operation: op }
}

it('uses localized installation status and keeps server diagnostics as raw details', () => {
  const item = row({ installation: installation(operation('failed')) })
  const view = installationView(item, store.get())!
  expect(view.label).not.toBe('Worker failed')
  expect(view.detail).toBe('')
  expect(view.raw).toBe('Worker failed')
})

function row(over: Partial<ExtAgentRow> = {}): ExtAgentRow {
  return { name: 'qwen_code', preset: 'qwen_code', kind: 'acp', configured: false, enabled: false,
    probe_status: 'missing', probe_detail: 'qwen absent', description: '', has_api_key: false,
    test_running: false, last_test_ok: null, last_test_detail: '', last_test_at_ms: null,
    installation: installation(), ...over }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((done, fail) => { resolve = done; reject = fail })
  return { promise, resolve, reject }
}

function fixture(initial = row()) {
  let rows = [initial]
  const load = vi.fn(async (_probe?: boolean, _rescan?: boolean) => rows)
  const install = vi.fn(async (_row: ExtAgentRow) => ({ started: true, installation: installation(operation('queued')) }))
  const act = vi.fn(async () => rows)
  const src: ExtAgentsSource = { load, install, act, presets: async () => [],
    connectOnMachine: async () => ({ refused: 'Unused' }), cancelRun: async () => false,
    refreshMenus: async () => ({ ok: true, detail: '', models: [], effortChoices: [] }) }
  setSources({ extAgents: src })
  store.set({ rows })
  return { load, install, act, src, rows: (next: ExtAgentRow[]) => { rows = next } }
}

beforeEach(() => {
  vi.useFakeTimers()
  resetCapabilities()
  store._resetForTests()
  setTranslator(key => key)
})

afterEach(() => {
  store._resetForTests()
  resetSources()
  setGateway(null)
  vi.useRealTimers()
})

describe('installation source and availability', () => {
  it('preserves the original Connect control for a configured npx Agent without a known repair', () => {
    const installed = row({ configured: true, enabled: true, probe_status: 'ready',
      installation: { ...installation(), method: 'npx', prepared: null } })
    fixture(installed)
    expect(canInstall(installed)).toBe(false)
    expect(canInstall({ ...installed, installation: { ...installed.installation!, prepared: false } })).toBe(true)
  })
  it('sends only the canonical preset and never connects, lists, authenticates or tests', async () => {
    const transport = new FixtureTransport({})
    const call = vi.fn().mockResolvedValue({ started: true, installation: installation(operation('queued')) })
    transport.call = call
    setGateway(transport)
    await extAgentsSource.install!(row({ name: 'Renamed Qwen' }))
    expect(call.mock.calls).toEqual([['subagents.install', { preset: 'qwen_code' }]])
  })

  it.each([
    { preset: 'mirasim_qwen' }, { preset: 'mirothinker', kind: 'openai' as const },
    { preset: 'custom' }, { preset: undefined }, { builtin: true }, { vendored: true },
    { machine: 'remote' }, { installation: installation(operation('running')) },
    { installation: { ...installation(), availability: 'blocked' as const, reason: 'platform_unverified' } },
    { installation: { ...installation(), availability: 'manual' as const } },
    { installation: { ...installation(), availability: 'excluded' as const } },
    { installation: undefined },
  ])('never invokes installation for excluded or unavailable entry %j', async over => {
    const f = fixture(row(over))
    await store.installAgent(store.get().rows[0]!)
    expect(f.install).not.toHaveBeenCalled()
    expect(f.act).not.toHaveBeenCalled()
  })

  it('forgets only the installation method refusal on a new gateway or handshake', async () => {
    const transport = new FixtureTransport({})
    transport.call = vi.fn().mockRejectedValue({ code: -32601, message: 'Unknown method' })
    setGateway(transport)
    await expect(extAgentsSource.install!(row())).rejects.toMatchObject({ code: -32601 })
    expect(canInstall(row())).toBe(false)
    gone('other.method', { code: -32601 })
    setGateway(transport)
    expect(has('subagents.install')).toBe(false)
    setGateway(new FixtureTransport({}))
    expect(canInstall(row())).toBe(true)
    gone('subagents.install', { code: -32601 })
    absorb([])
    expect(canInstall(row())).toBe(true)
    expect(has('other.method')).toBe(false)
  })

  it('does not cache a transport failure as a missing method', async () => {
    const transport = new FixtureTransport({})
    transport.call = vi.fn().mockRejectedValue(new Error('Disconnected'))
    setGateway(transport)
    await expect(extAgentsSource.install!(row())).rejects.toThrow('Disconnected')
    expect(canInstall(row())).toBe(true)
  })

  it('does not cache an old method refusal after a newer handshake', async () => {
    const reply = deferred<void>()
    const transport = new FixtureTransport({})
    transport.call = vi.fn().mockReturnValue(reply.promise.then(() => { throw { code: -32601 } }))
    setGateway(transport)
    const started = extAgentsSource.install!(row())
    absorb([])
    reply.resolve()
    await expect(started).rejects.toMatchObject({ code: -32601 })
    expect(canInstall(row())).toBe(true)
  })
})

describe('completed installation presentation', () => {
  it('shows the npm upgrade requirement before retrying a script install', () => {
    const op = { ...operation('failed'), phase: 'preflight' as const, error_code: 'npm_upgrade_required' }
    const current = row({ preset: 'grok', installation: { ...installation(op), prepared: null } })
    const state = store.get()
    expect(installationView(current, state)).toMatchObject({
      detail: 'gui.agent.npm_upgrade_required', raw: op.detail, failed: true, action: true,
    })
    expect(installationView(current, { ...state, installRequests: [current.name] })?.detail).toBe('')
    expect(installationView(current, { ...state, installErrors: { [current.name]: 'Offline' } })?.detail).toBe('')
  })

  it.each(['existing_installation', 'version_conflict', 'path_unreachable'])('returns an installed refusal %s to Connect', error_code => {
    const current = row({ probe_status: 'attention', installation: {
      ...installation(operation('failed')), prepared: null,
      operation: { ...operation('failed'), error_code, retryable: false },
    } })
    fixture(current)
    expect(canInstall(current)).toBe(false)
    expect(installationView(current, store.get())?.label).toBe('')
    expect(installationView(current, store.get())?.action).toBe(false)
    expect(canInstall({ ...current, probe_status: 'missing' })).toBe(true)
  })

  it.each(['codex', 'pi'])('keeps an installed %s connectable while completion is temporarily unknown', preset => {
    const current = row({ name: preset, preset, configured: false, enabled: false, probe_status: 'attention',
      installation: { ...installation(operation('succeeded')), method: preset === 'codex' ? 'npx' : 'npm', prepared: null } })
    fixture(current)
    expect(canInstall(current)).toBe(false)
    expect(installationView(current, store.get())).toMatchObject({ action: false, failed: false })
    expect(canInstall({ ...current, installation: { ...current.installation!, prepared: false } })).toBe(true)
    expect(canInstall({ ...current, probe_status: 'missing' })).toBe(true)
    expect(canInstall({ ...current, installation: { ...current.installation!, operation: null } })).toBe(true)
    const running = { ...current, installation: { ...current.installation!, operation: operation('running') } }
    expect(installationView(running, store.get())).toMatchObject({ busy: true, action: true })
  })

  it('keeps a genuine managed repair failure visible even with an older connection result', () => {
    const current = row({ configured: true, last_test_ok: false, last_test_at_ms: 1,
      installation: installation(operation('failed')), probe_status: 'attention' })
    fixture(current)
    expect(canInstall(current)).toBe(true)
    expect(installationView(current, store.get())).toMatchObject({ action: true, failed: true, label: 'gui.fail' })
  })

  it('keeps a later connection refusal visible after an installation failure no longer owns an action', () => {
    const current = row({ configured: true, probe_status: 'attention', last_test_ok: false, last_test_at_ms: 5,
      installation: { ...installation(operation('failed')), prepared: true } })
    fixture(current)
    expect(canInstall(current)).toBe(false)
    expect(installationView(current, store.get())?.label).toBe('')
  })

  it.each([
    { configured: true }, { enabled: true }, { test_running: true }, { last_test_ok: false }, { last_test_ok: true },
  ])('preserves original connection and test state %j', over => {
    const current = row({ ...over, installation: installation(operation('succeeded')), probe_status: 'attention' })
    fixture(current)
    expect(installationView(current, store.get())?.label).toBe('')
    expect(current.installation?.prepared).toBe(true)
  })

  it.each(['connecting', 'failed', 'testing'])('lets original %s state take precedence over installation success', state => {
    const current = row({ installation: installation(operation('succeeded')), probe_status: 'attention' })
    fixture(current)
    if (state === 'connecting') store.set({ joining: { qwen_code: { op: 'connect', args: {} } } })
    if (state === 'failed') store.set({ failed: { qwen_code: { op: 'connect', args: {}, detail: 'Needs sign-in' } } })
    if (state === 'testing') store.set({ testing: ['qwen_code'] })
    expect(installationView(current, store.get())?.label).toBe('')
    expect(current.installation?.operation?.state).toBe('succeeded')
  })
})

describe('installation lifecycle', () => {
  it('deduplicates clicks and accepts started=false with the same running operation', async () => {
    const f = fixture()
    const pending = deferred<{ started: boolean; installation: SubagentInstallation }>()
    f.install.mockReturnValue(pending.promise)
    const started = store.installAgent(store.get().rows[0]!)
    await store.installAgent(store.get().rows[0]!)
    expect(f.install).toHaveBeenCalledTimes(1)
    expect(store.get().installRequests).toEqual(['qwen_code'])
    pending.resolve({ started: false, installation: installation(operation('running')) })
    await started
    expect(store.get().rows[0]!.installation?.operation?.state).toBe('running')
    expect(store.get().installErrors).toEqual({})
    f.rows([row({ installation: installation(operation('running')), probe_status: 'ready', description: 'Stale form' })])
    store.set({ drafts: { qwen_code: 'My draft' }, epoch: 12 })
    await vi.advanceTimersByTimeAsync(1500)
    expect(store.get().rows[0]!.probe_status).toBe('missing')
    expect(store.get().rows[0]!.description).toBe('')
    expect(store.get().epoch).toBe(12)
    expect(store.get().drafts.qwen_code).toBe('My draft')
    expect(f.act).not.toHaveBeenCalled()
  })

  it('rechecks each terminal operation once and keeps configuration, health and form state separate', async () => {
    const initial = row({ configured: true, enabled: true })
    const f = fixture(initial)
    await store.installAgent(initial)
    f.rows([row({ installation: installation(operation('succeeded')), probe_status: 'attention',
      probe_detail: 'Sign in separately', configured: false, enabled: false, description: 'Overwritten' })])
    store.set({ epoch: 9, drafts: { qwen_code: 'Keep' }, picked: { qwen_code: 'Keep model' } })
    await vi.advanceTimersByTimeAsync(1500)
    expect(f.load.mock.calls).toEqual([[false], [true, true]])
    expect(store.get().rows[0]!).toMatchObject({ configured: true, enabled: true, description: '',
      probe_status: 'attention', probe_detail: 'Sign in separately' })
    expect(store.get().epoch).toBe(9)
    expect(store.get().drafts.qwen_code).toBe('Keep')
    expect(store.get().picked.qwen_code).toBe('Keep model')
    await store.resumeInstallations()
    await vi.advanceTimersByTimeAsync(9000)
    expect(f.load.mock.calls.filter(([, rescan]) => rescan)).toHaveLength(1)
    expect(f.act).not.toHaveBeenCalled()
  })

  it('keeps a Raven model draft through installation and sends it only on Connect', async () => {
    const initial = row()
    const f = fixture(initial)
    const reference = { provider: 'custom', model: 'custom/gpt-4.1' }
    store.pickRavenModel(initial, reference)
    await store.installAgent(initial)
    expect(f.act).not.toHaveBeenCalled()
    f.rows([row({ installation: installation(operation('succeeded')), probe_status: 'ready' })])
    await vi.advanceTimersByTimeAsync(1500)
    expect(store.get().pickedRaven[initial.name]).toEqual(reference)
    await store.connectRow(store.get().rows[0]!)
    expect(f.act).toHaveBeenCalledWith('connect', expect.objectContaining({ name: initial.name }), expect.objectContaining({ raven_model: reference }))
  })

  it('shows failure and retries as a new operation without changing enable or connecting', async () => {
    const f = fixture(row({ configured: true, enabled: true }))
    await store.installAgent(store.get().rows[0]!)
    f.rows([row({ installation: installation(operation('failed')) })])
    await vi.advanceTimersByTimeAsync(1500)
    expect(installationView(store.get().rows[0]!, store.get())?.failed).toBe(true)
    f.install.mockResolvedValue({ started: true, installation: installation(operation('running', 'two')) })
    await store.installAgent(store.get().rows[0]!)
    expect(f.install).toHaveBeenCalledTimes(2)
    expect(store.get().rows[0]!).toMatchObject({ configured: true, enabled: true })
    expect(store.get().rows[0]!.installation?.operation?.id).toBe('two')
    expect(f.act).not.toHaveBeenCalled()
  })

  it('recovers a lost start reply and polling disconnection without inventing a failed worker', async () => {
    const f = fixture()
    f.install.mockRejectedValue(new Error('Socket closed'))
    f.rows([row({ installation: installation(operation('running')) })])
    await store.installAgent(store.get().rows[0]!)
    await vi.advanceTimersByTimeAsync(0)
    expect(store.get().installErrors).toEqual({})
    expect(store.get().installRequests).toEqual([])
    f.load.mockRejectedValueOnce(new Error('Offline'))
    await vi.advanceTimersByTimeAsync(1500)
    expect(store.get().rows[0]!.installation?.operation?.state).toBe('running')
    await store.resumeInstallations()
    expect(store.get().rows[0]!.installation?.operation?.state).toBe('running')
  })

  it('backs off persistent installation read errors and resets after recovery', async () => {
    const f = fixture(row({ installation: installation(operation('running')) }))
    await store.resumeInstallations()
    f.load.mockClear()
    f.load.mockRejectedValue(new Error('Offline'))
    await vi.advanceTimersByTimeAsync(1500)
    expect(f.load).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1500)
    expect(f.load).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1500)
    expect(f.load).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(5999)
    expect(f.load).toHaveBeenCalledTimes(2)
    f.load.mockResolvedValue([row({ installation: installation(operation('running')) })])
    await vi.advanceTimersByTimeAsync(1)
    expect(f.load).toHaveBeenCalledTimes(3)
    await vi.advanceTimersByTimeAsync(1500)
    expect(f.load).toHaveBeenCalledTimes(4)
  })

  it('does not let a stale rejected poll change the recovered session backoff', async () => {
    const f = fixture(row({ installation: installation(operation('running')) }))
    await store.resumeInstallations()
    const stale = deferred<ExtAgentRow[]>()
    f.load.mockReturnValueOnce(stale.promise)
    vi.advanceTimersByTime(1500)
    await Promise.resolve()
    await store.resumeInstallations()
    f.load.mockClear()
    stale.reject(new Error('Old session went away'))
    await vi.advanceTimersByTimeAsync(0)
    f.load.mockRejectedValueOnce(new Error('Current read failed'))
    await vi.advanceTimersByTimeAsync(1500)
    expect(f.load).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(2999)
    expect(f.load).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(f.load).toHaveBeenCalledTimes(2)
  })

  it('discovers a running operation on reopen and ignores stale polling after recovery', async () => {
    const f = fixture(row({ installation: installation(operation('running')) }))
    await store.load(false)
    store.close()
    const stale = deferred<ExtAgentRow[]>()
    f.load.mockReturnValueOnce(stale.promise)
    vi.advanceTimersByTime(1500)
    await Promise.resolve()
    f.rows([row({ installation: installation(operation('succeeded')), probe_status: 'ready' })])
    await store.resumeInstallations()
    stale.resolve([row({ installation: installation(operation('running')) })])
    await vi.advanceTimersByTimeAsync(0)
    expect(store.get().rows[0]!.installation?.operation?.state).toBe('succeeded')
    await store.load(false)
    await vi.advanceTimersByTimeAsync(3000)
    expect(f.load.mock.calls.filter(([, rescan]) => rescan)).toHaveLength(1)
  })

  it('does not let an earlier list replace an installation started while it was in flight', async () => {
    const f = fixture(row({ installation: installation(operation('running')) }))
    await store.load(false)
    const stale = deferred<ExtAgentRow[]>()
    f.load.mockReturnValueOnce(stale.promise)
    vi.advanceTimersByTime(1500)
    await Promise.resolve()
    store.set({ rows: [row()] })
    f.install.mockResolvedValue({ started: true, installation: installation(operation('running', 'two')) })
    await store.installAgent(store.get().rows[0]!)
    stale.resolve([row({ installation: installation(operation('succeeded')) })])
    await vi.advanceTimersByTimeAsync(0)
    expect(store.get().rows[0]!.installation?.operation?.id).toBe('two')
  })

  it('does not install locally when the sheet targets a remote machine', async () => {
    const f = fixture()
    store.set({ wheres: { qwen_code: { machine: 'box', remote_cwd: '' } } })
    await store.installAgent(store.get().rows[0]!)
    expect(f.install).not.toHaveBeenCalled()
  })

  it('keeps another pending installation when one start reply is lost', async () => {
    const first = row()
    const second = row({ name: 'qoder', preset: 'qoder' })
    const f = fixture(first)
    store.set({ rows: [first, second] })
    f.rows([row({ installation: installation(operation('running')) }), second])
    const pending = deferred<{ started: boolean; installation: SubagentInstallation }>()
    f.install.mockImplementation(async r => {
      if (r.name === second.name) return pending.promise
      throw new Error('Lost first reply')
    })
    const other = store.installAgent(second)
    await store.installAgent(first)
    await vi.advanceTimersByTimeAsync(0)
    expect(store.get().installRequests).toEqual(['qoder'])
    pending.resolve({ started: true, installation: installation(operation('running', 'two')) })
    await other
    expect(store.get().rows.find(r => r.name === 'qoder')?.installation?.operation?.id).toBe('two')
    expect(store.get().installRequests).toEqual([])
  })

  it('does not let a general list started before Install erase the new operation', async () => {
    const f = fixture()
    const pending = deferred<ExtAgentRow[]>()
    f.load.mockReturnValueOnce(pending.promise)
    const read = store.load(false)
    await store.installAgent(store.get().rows[0]!)
    pending.resolve([row()])
    await read
    expect(store.get().rows[0]!.installation?.operation?.state).toBe('queued')
  })

  it('keeps a newer user probe when the automatic terminal probe answers later', async () => {
    const f = fixture(row({ installation: installation(operation('running')) }))
    await store.load(false)
    const terminal = row({ installation: installation(operation('succeeded')), probe_status: 'attention' })
    const pending = deferred<ExtAgentRow[]>()
    f.load.mockImplementation(async (probe, rescan) => {
      if (rescan) return pending.promise
      return [{ ...terminal, probe_status: probe ? 'ready' : 'unknown', probe_detail: 'New user probe' }]
    })
    vi.advanceTimersByTime(1500)
    await Promise.resolve()
    await Promise.resolve()
    await store.load(true)
    pending.resolve([terminal])
    await vi.advanceTimersByTimeAsync(0)
    expect(store.get().rows[0]!.probe_status).toBe('ready')
    expect(store.get().rows[0]!.probe_detail).toBe('New user probe')
    expect(f.load.mock.calls.filter(([, rescan]) => rescan)).toHaveLength(1)
  })
})

function reviewRow(state: 'running' | 'failed', id: string, started: number): ExtAgentRow {
  return {
    name: 'qwen_code', preset: 'qwen_code', kind: 'acp', configured: false, enabled: false,
    probe_status: 'missing', probe_detail: 'entry absent', description: '', has_api_key: false,
    test_running: false, last_test_ok: null, last_test_detail: '', last_test_at_ms: null,
    installation: { availability: 'auto', reason: '', method: 'npm', candidate_version: '0.30.5',
      prepared: false, operation: { id, state, phase: 'install', detail: state,
        error_code: state === 'failed' ? 'install_failed' : null, retryable: state === 'failed',
        started_at_ms: started, finished_at_ms: state === 'failed' ? started + 1 : null } },
  }
}

function reviewSource(load: ExtAgentsSource['load'], session?: () => number): ExtAgentsSource {
  return { load, installationSession: session, act: async () => [], presets: async () => [],
    connectOnMachine: async () => ({ refused: 'unused' }), cancelRun: async () => false,
    refreshMenus: async () => ({ ok: true, detail: '', models: [], effortChoices: [] }) }
}

it('keeps observing a retry from another tab discovered by the terminal recheck', async () => {
  const first = reviewRow('running', 'old', 1)
  const failed = reviewRow('failed', 'old', 1)
  const retry = reviewRow('running', 'other-tab-retry', 2)
  let initial = true
  const load = vi.fn(async (probe?: boolean) => {
    if (initial) { initial = false; return [first] }
    return [probe ? retry : failed]
  })
  setSources({ extAgents: reviewSource(load) })
  store.set({ rows: [first] })
  await store.load(false)
  await vi.advanceTimersByTimeAsync(1500)
  expect(store.get().rows[0]!.installation?.operation?.id).toBe('other-tab-retry')
  expect(store.get().rows[0]!.probe_detail).toBe('entry absent')
  const count = load.mock.calls.length
  await vi.advanceTimersByTimeAsync(1500)
  expect(load.mock.calls.length).toBeGreaterThan(count)
})

it('accepts authoritative operation state from a new gateway session with an older wall clock', async () => {
  const old = reviewRow('running', 'old-gateway', 100)
  const replacement = reviewRow('running', 'new-gateway', 1)
  let generation = 1
  let rows = [old]
  setSources({ extAgents: reviewSource(async () => rows, () => generation) })
  store.set({ rows })
  await store.load(false)
  generation++
  rows = [replacement]
  await store.resumeInstallations()
  expect(store.get().rows[0]!.installation?.operation?.id).toBe('new-gateway')
})

it.each(['ready', 'attention'] as const)('keeps Connect available for a pre-existing npm CLI reported as %s', status => {
  const installed = reviewRow('running', 'unused', 1)
  installed.probe_status = status
  installed.probe_detail = 'qwen is installed in the user-selected executable directory'
  installed.installation = { ...installed.installation!, prepared: null, operation: null }
  expect(canInstall(installed)).toBe(false)
})

it('does not let an older manual probe overwrite a newer terminal detection', async () => {
  const initial = reviewRow('running', 'same-op', 1)
  const terminal: ExtAgentRow = { ...initial, probe_status: 'attention', probe_detail: 'new terminal detection',
    installation: { ...initial.installation!, prepared: true,
      operation: { ...initial.installation!.operation!, state: 'succeeded', finished_at_ms: 3 } } }
  let resolve!: (rows: ExtAgentRow[]) => void
  const pending = new Promise<ExtAgentRow[]>(done => { resolve = done })
  let load: ExtAgentsSource['load'] = async () => [initial]
  setSources({ extAgents: reviewSource((probe, rescan) => load(probe, rescan)) })
  store.set({ rows: [initial] })
  await store.load(false)
  load = async (probe, rescan) => probe && !rescan ? pending : [terminal]
  const oldProbe = store.load(true)
  await vi.advanceTimersByTimeAsync(1500)
  expect(store.get().rows[0]!.probe_detail).toBe('new terminal detection')
  resolve([{ ...terminal, probe_status: 'missing', probe_detail: 'old manual detection' }])
  await oldProbe
  expect(store.get().rows[0]!.probe_status).toBe('attention')
  expect(store.get().rows[0]!.probe_detail).toBe('new terminal detection')
})

it('observes the replacement operation through its own terminal recheck', async () => {
  const first = reviewRow('running', 'first', 1)
  const failed = reviewRow('failed', 'first', 1)
  const next = reviewRow('running', 'replacement', 2)
  const done = { ...next, probe_status: 'attention', probe_detail: 'Replacement needs sign in',
    installation: installation({ ...next.installation!.operation!, state: 'succeeded' }) }
  const f = fixture(first)
  await store.load(false)
  f.load.mockResolvedValueOnce([failed]).mockResolvedValueOnce([{ ...next, probe_status: 'ready', probe_detail: 'Old probe' }])
  await vi.advanceTimersByTimeAsync(1500)
  expect(store.get().rows[0]!.probe_status).toBe('missing')
  expect(store.get().rows[0]!.installation?.operation?.id).toBe('replacement')
  f.rows([done])
  await vi.advanceTimersByTimeAsync(1500)
  expect(store.get().rows[0]!.probe_detail).toBe('Replacement needs sign in')
  expect(store.get().rows[0]!.installation?.operation?.state).toBe('succeeded')
  expect(f.load.mock.calls.filter(([, rescan]) => rescan)).toHaveLength(2)
  await vi.advanceTimersByTimeAsync(6000)
  expect(f.load.mock.calls.filter(([, rescan]) => rescan)).toHaveLength(2)
})

it('scopes terminal deduplication to the session while retaining it on a same-session resume', async () => {
  let session = 1
  const terminal = row({ installation: installation(operation('succeeded')) })
  const f = fixture(terminal)
  f.src.installationSession = () => session
  await store.load(false)
  await vi.advanceTimersByTimeAsync(1500)
  await store.resumeInstallations()
  expect(f.load.mock.calls.filter(([, rescan]) => rescan)).toHaveLength(1)
  session++
  const earlier = { ...terminal, installation: installation({ ...operation('succeeded'), started_at_ms: 0 }) }
  f.rows([earlier])
  await store.resumeInstallations()
  expect(store.get().rows[0]!.installation?.operation?.started_at_ms).toBe(0)
  expect(f.load.mock.calls.filter(([, rescan]) => rescan)).toHaveLength(2)
  await store.resumeInstallations()
  expect(f.load.mock.calls.filter(([, rescan]) => rescan)).toHaveLength(2)
})

it('accepts a new-session general list and rejects the old-session recheck arriving later', async () => {
  let session = 1
  const initial = reviewRow('running', 'old', 100)
  const f = fixture(initial)
  f.src.installationSession = () => session
  await store.load(false)
  const pending = deferred<ExtAgentRow[]>()
  f.load.mockResolvedValueOnce([reviewRow('failed', 'old', 100)]).mockReturnValueOnce(pending.promise)
  vi.advanceTimersByTime(1500)
  await Promise.resolve()
  await Promise.resolve()
  session++
  const replacement = reviewRow('running', 'new', 1)
  f.rows([replacement])
  await store.load(false)
  pending.resolve([reviewRow('failed', 'old', 100)])
  await vi.advanceTimersByTimeAsync(0)
  expect(store.get().rows[0]!.installation?.operation?.id).toBe('new')
  const calls = f.load.mock.calls.length
  await vi.advanceTimersByTimeAsync(1500)
  expect(f.load.mock.calls.length).toBeGreaterThan(calls)
})

it('merges the late manual list configuration and menus without replacing fresh detection or the form epoch', async () => {
  const initial = reviewRow('running', 'same', 1)
  const terminal = { ...initial, probe_status: 'attention', probe_detail: 'New detection',
    installation: installation({ ...initial.installation!.operation!, state: 'succeeded' }) }
  const f = fixture(initial)
  await store.load(false)
  const pending = deferred<ExtAgentRow[]>()
  f.load.mockReturnValueOnce(pending.promise)
  const manual = store.load(true)
  store.set({ epoch: 21, drafts: { qwen_code: 'Unsubmitted draft' } })
  f.rows([terminal])
  await vi.advanceTimersByTimeAsync(1500)
  pending.resolve([{ ...terminal, probe_status: 'missing', probe_detail: 'Old detection',
    description: 'Server configuration', model_choices: [{ value: 'fixture', name: 'Fixture', group: '' }] }])
  await manual
  expect(store.get().rows[0]).toMatchObject({ probe_status: 'attention', probe_detail: 'New detection',
    description: 'Server configuration', model_choices: [{ value: 'fixture', name: 'Fixture', group: '' }] })
  expect(store.get().epoch).toBe(21)
  expect(store.get().drafts.qwen_code).toBe('Unsubmitted draft')
})

it.each(['update', 'test'] as const)('keeps fresh installation detection when an earlier %s returns a full roster', async op => {
  const initial = reviewRow('running', 'same', 1)
  const other = row({ name: 'qoder', preset: 'qoder', installation: undefined })
  const terminal = { ...initial, probe_status: 'attention', probe_detail: 'New terminal detection',
    installation: installation({ ...initial.installation!.operation!, state: 'succeeded' }) }
  const f = fixture(initial)
  f.rows([initial, other])
  await store.load(false)
  const pending = deferred<ExtAgentRow[]>()
  f.act.mockReturnValueOnce(pending.promise)
  const mutation = store.run(op, other, op === 'update' ? { description: 'Edited description' } : {})
  f.rows([terminal, other])
  await vi.advanceTimersByTimeAsync(1500)
  pending.resolve([{ ...terminal, probe_status: 'missing', probe_detail: 'Older write listing' },
    { ...other, description: 'Edited description' }])
  await mutation
  expect(store.get().rows[0]!.probe_detail).toBe('New terminal detection')
  expect(store.get().rows[1]!.description).toBe('Edited description')
})

it('allows a later user test listing to publish newer detection', async () => {
  const initial = reviewRow('running', 'same', 1)
  const terminal = { ...initial, probe_status: 'attention', probe_detail: 'Automatic detection',
    installation: installation({ ...initial.installation!.operation!, state: 'succeeded' }) }
  const f = fixture(initial)
  await store.load(false)
  f.rows([terminal])
  await vi.advanceTimersByTimeAsync(1500)
  f.act.mockResolvedValueOnce([{ ...terminal, probe_status: 'ready', probe_detail: 'New user test detection' }])
  await store.run('test', terminal)
  expect(store.get().rows[0]!.probe_status).toBe('ready')
  expect(store.get().rows[0]!.probe_detail).toBe('New user test detection')
})

it('reconciles configuration from the current session after an earlier Connect reply', async () => {
  let session = 1
  const initial = row({ installation: undefined })
  const f = fixture(initial)
  f.src.installationSession = () => session
  await store.load(false)
  const pending = deferred<ExtAgentRow[]>()
  f.act.mockReturnValueOnce(pending.promise)
  const connected = store.run('connect', initial)
  session++
  f.rows([row({ configured: true, enabled: false, installation: undefined })])
  pending.resolve([row({ configured: true, enabled: true, installation: undefined })])
  await connected
  expect(store.get().rows[0]).toMatchObject({ configured: true, enabled: false })
  expect(f.load.mock.calls).toEqual([[false, false], [false, false]])
})
