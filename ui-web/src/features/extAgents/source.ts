/* -- external agents: the rpc source ---------------------------------
   `subagents.*` is one surface shared with the TUI and the web UI: the rows,
   the install grouping and the write path all live server-side, so this module
   only maps a row into what the page draws and sends the mutation back. The
   extAgents island (ui-web/src/features/extAgents/) owns the renderer and
   every flag it reads. It is the seam's one roster source: a page with no
   gateway behind it reads the same calls off the fixture transport.

   The list is re-fetched after every mutation rather than patched locally: the
   handler recomputes `group`, `enabled` and the probe verdict together, and a
   client that guesses any one of them is how the page starts disagreeing with
   the config on disk. That follow-up call asks for the probe only after a
   write that can have moved the verdict (`remeasures`); a text edit skips the
   availability check, which can cost up to ten seconds per entry. */

import { gone, has, hasBuildFlag, installationSession } from '../../rpc/capabilities'
import { gateway } from '../../rpc/gateway'
import { MIN_FAMILY, familyOf, isOwnRow } from './catalogue'
import { canInstall } from './installation'

import type { ResultOf } from '../../rpc/generated'
import type { ExtAgentActArgs, ExtAgentOp, ExtAgentRow, ExtAgentsSource, MachineRow, MachinesSource, Remedy } from './types'

/** One agent as `subagents.list` sends it. */
export type ExtAgentRowWire = ResultOf<'subagents.list'>['rows'][number]

export const hasInstallationService = (row: ExtAgentRow): boolean =>
  row.installation !== undefined && has('subagents.install')

export function extAgentRowOf(r: ExtAgentRowWire): ExtAgentRow {
  const remedy = remedyOf(r.last_test_remedy)
  return {
    name: r.name,
    preset: r.preset,
    kind: r.kind || (r.builtin ? 'builtin' : 'cli'),
    configured: !!r.configured,
    /* Raven's own agents. On the table whether or not config mentions them, so
       they are `configured: false` yet not something to install -- the page needs
       both facts to avoid offering a Connect button for a loop already running. */
    builtin: !!r.builtin,
    /* The agent products this install shipped, discovered under the
       `agents/` product tree. Same shape of problem as `builtin` and the same
       reason it has to be carried explicitly: `configured: false` with nothing to install, so the
       page needs the flag to keep a Connect button off a row that has no preset
       to connect from. This mapper is a whitelist -- a field it does not name is
       a field the island never sees. */
    vendored: !!r.vendored,
    /* Always false from a current server: the fork-era venv build is gone
       and `subagents.build` answers that there is nothing to build. Carried
       for an older server, where the row was the only place the page learned
       a build was in flight. */
    building: hasBuildFlag(r),
    enabled: !!r.enabled,
    probe_status: r.probe_status || 'unknown',
    upgrade_to: r.upgrade_to || null,
    probe_detail: r.probe_detail || '',
    ...(r.installation ? { installation: r.installation } : {}),
    ...(r.probe_missing ? { probe_missing: r.probe_missing } : {}),
    has_api_key: !!r.has_api_key,
    needs_auth: !!r.needs_auth,
    description: r.description || '',
    last_test_ok: r.last_test_ok ?? null,
    last_test_detail: r.last_test_detail || '',
    ...(remedy ? { last_test_remedy: remedy } : {}),
    last_test_at_ms: r.last_test_at_ms || null,
    test_running: !!r.test_running,
    own: !!r.own,
    model: r.model ?? null,
    raven_model: r.raven_model ?? null,
    raven_model_transport: r.raven_model_transport,
    gateway_choices: r.gateway_choices,
    gateway_status: r.gateway_status,
    gateway_unavailable: r.gateway_unavailable,
    raven_model_choices: r.raven_model_choices || [],
    raven_model_unavailable: r.raven_model_unavailable || '',
    model_choices: (r.model_choices || [])
      .filter((c) => c && c.value)
      .map((c) => ({ value: c.value, name: c.name || '', group: c.group || '' })),
    model_source: r.model_source,
    effort: r.effort ?? null,
    effort_choices: (r.effort_choices || [])
      .filter((c) => c && c.value)
      .map((c) => ({ value: c.value, name: c.name || '' })),
    machine: r.machine || null,
    routes: (r.routes || []).map((route) => ({
      to: route.to,
      image_search_ready: route.image_search_ready ?? null,
    })),
  }
}

/* What connecting this row still has to do. One stage, one write -- the page's
   whole decision, so the row and the card cannot offer different verbs for the
   same state.
 *
 * `install` and `off` both describe a shipped folder that is not on the roster,
 * and they are not the same job: a folder whose venv was never built needs the
 * installer (minutes, hundreds of MB), while one that was switched off needs
 * its manifest flag back. The probe verdict is what separates them. */
export type Stage = 'builtin' | 'building' | 'install' | 'add' | 'key' | 'stale' | 'off' | 'live' | 'unauthorized'

export function stageOf(row: ExtAgentRow): Stage {
  if (row.builtin) return 'builtin'
  if (row.building) return 'building'
  if (row.vendored) {
    if (row.probe_status === 'missing') return 'install'
    return row.enabled ? 'live' : 'off'
  }
  /* Named, not offered: the handshake already refused this agent for want of
     a credential, and the remedy -- signing in -- is outside this page, so a
     Connect here would spend a launch to arrive at the same sentence. Only
     for a row not on the roster: a connected agent keeps Disconnect whatever
     its credential has since done. The way back is the card's Test, which
     re-measures. */
  if (!row.enabled && (row.kind === 'cli' || row.kind === 'acp') && row.needs_auth && !row.raven_model) return 'unauthorized'
  /* Out of service and its preset has moved to another transport. Connecting it
     is a remove plus an add, not a flag, so it is its own stage rather than a
     variant of `off` -- the flag left `upgrade_to` standing and the old command
     line in place, which is an agent the card offered to migrate and never did.
     Off the roster only, so an agent still in service keeps offering the one
     verb its state calls for, which is disconnect; configured, because the
     flag only ever lands on a stored row and a preset must stay an add. After
     `unauthorized`: a refused handshake is settled by signing in, not by a
     migration this row cannot pass either. Before the key stage: the
     migration is written from the preset and needs no key, and a key taken
     here would be stored on, and switch on, the old command line. */
  if (row.configured && !row.enabled && row.upgrade_to) return 'stale'
  /* An HTTP agent cannot answer without its key, so it is not connected by
     writing an entry -- the key is the missing part, whether the entry exists
     yet or not. */
  if (row.kind === 'openai' && !row.has_api_key) return 'key'
  if (!row.configured) return 'add'
  if (row.enabled) return 'live'
  return 'off'
}

/* Which section a row belongs in. Three, and the question each answers is the
   reader's, not the config's: is it working for me now, could I connect it
   from here, or is it not on this machine at all.

   `on` is every row that dispatches today, the built-in loop included.
   `missing` is a command this machine has never had -- and only a command: an
   openai row is an endpoint whose probe says `missing` for "unreachable", a
   network fact with nothing to install behind it, and a shipped product is
   never absent (the server demotes a probe miss on one to `attention`; the
   `vendored` test is belt to that brace). Everything else -- a switch to flip,
   an entry to write, a key to paste, a preset that moved transport, a product
   whose engine wheel is not installed -- is connected from here, and is one
   section. */
export type Section = 'on' | 'avail' | 'missing'

/* Whether this row has an entry of its own to write to. A preset that is not
   on the roster has none: the server answers an update for a name it does not
   hold with "no configured sub-agent named ...", so a model picked on one waits
   for the add that writes it. A folder found on disk and Raven's own loop both
   have somewhere to land -- the server writes the first from its manifest and
   the second from the seed -- so only a preset waits. */
export function hasEntry(row: ExtAgentRow): boolean {
  return row.configured || !!row.builtin || !!row.vendored
}

export function sectionOf(row: ExtAgentRow): Section {
  const stage = stageOf(row)
  if (stage === 'live' || stage === 'builtin') return 'on'
  if ((row.kind === 'cli' || row.kind === 'acp') && row.probe_status === 'missing' && !row.vendored) return 'missing'
  return 'avail'
}

/* ── what the grid draws ─────────────────────────────────────────── */

/* One cell of the grid: a row of its own, or the card standing in for a family
   the reader has not opened yet. */
export type GridEntry =
  | { kind: 'row'; row: ExtAgentRow }
  /* `section` is part of the card's identity, not decoration. The All tab
     concatenates the three sections, each folded on its own, so a family with
     MIN_FAMILY members in two of them yields two cards -- and two cards with
     one React key read as one card that does not respond, because React keeps
     the first and drops the rest. Two populations, two cards: the drawer lists
     the unconfigured members, so a family with a connected member and folded
     ones really does stand for two different things on this tab. */
  | { kind: 'family'; family: string; section: Section; members: ExtAgentRow[] }

/* The rows folded into what the grid actually draws.

   A Mira preset folds into its family's card until it is CONNECTED; a
   configured one never folds, because it is on the roster and its card is
   where it is disconnected from. So the fold lifts on the one event the design
   makes it wait for, and `configured` -- the fact that the add wrote a config
   entry -- is the whole of it: choosing an agent in the picker does not unfold
   anything, it connects that agent, and the card that appears is the evidence.

   One exception, about the card earning its place: a family whose folded
   members are fewer than `MIN_FAMILY` unfolds, because a card standing for one
   agent hides the very thing the reader came for.

   The family takes the position of its first folded member, so the caller's own
   ordering -- `ordered`, which sorts Raven's own first and is otherwise the
   server's -- is what decides where the card lands, exactly as it did for the
   rows it replaced. */
export function gridEntries(rows: ExtAgentRow[], section?: Section): GridEntry[] {
  const folded = new Map<string, ExtAgentRow[]>()
  const foldedNames = new Set<string>()
  for (const row of rows) {
    const family = familyOf(row)
    if (family && !row.configured) {
      folded.set(family, [...(folded.get(family) ?? []), row])
      foldedNames.add(row.name)
    }
  }
  for (const [family, members] of folded) {
    if (members.length >= MIN_FAMILY) continue
    folded.delete(family)
    for (const member of members) foldedNames.delete(member.name)
  }
  const entries: GridEntry[] = []
  const placed = new Set<string>()
  for (const row of rows) {
    /* By NAME, not by family: a member the reader has opened out belongs to a
       family that is still folded, so asking whether the family was placed
       would swallow the very row the press just asked for. */
    if (!foldedNames.has(row.name)) {
      entries.push({ kind: 'row', row })
      continue
    }
    const family = familyOf(row)!
    if (placed.has(family)) continue
    placed.add(family)
    entries.push({ kind: 'family', family, section: section ?? sectionOf(row), members: folded.get(family)! })
  }
  return entries
}

/* The onboarding wizard's agents step draws two of the hub's three sections,
   from the same `sectionOf`, and leaves out the rows that are not a first
   run's decision: the built-in loop (always on, nothing to do), an openai
   endpoint (its connect is a key typed into a sheet the step has not got), a
   command this machine has never had (an install is not a wizard step), and a
   build an older gateway still has in flight -- `sectionOf` files that under
   available, and the row's Connect would flip a switch on an install that is
   not finished. */
export function wizardSection(row: ExtAgentRow): Section | null {
  if (row.builtin || row.kind === 'openai' || row.building) return null
  const section = sectionOf(row)
  return section === 'missing' ? null : section
}

/* The rows the step counts itself against: the external agents this machine
   has, whichever of the two sections each sits in. Raven's own shipped agents
   are drawn -- connected when on, available when off -- but never counted:
   the step is about connecting something external, and the prototype counts
   it done on those alone. Raven's own whichever way this install registered
   it (`isOwnRow`), not only a discovered folder: an install can write one
   of Raven's own agents down as a config row. A connected row counts whatever its
   probe says -- it is on the roster and dispatchable, which is what
   `sectionOf` reads first -- so a verdict that failed to carry over a re-scan
   no longer flips the step back to not done. */
export function isFound(row: ExtAgentRow): boolean {
  return !isOwnRow(row) && wizardSection(row) !== null
}

/* What the last fetch reported, kept here rather than read back off the page:
   the carry-over below is a fact about this transport (a probe-less list says
   "unknown" for every row), so the source answers it from its own memory
   instead of reaching into the array the page is rendering. */
let extAgentsSeen = new Map<string, ExtAgentRow>()

export async function extAgentsFetch(probe: boolean, rescan = false): Promise<ExtAgentRow[]> {
  const res = await gateway().call('subagents.list', { probe: !!probe, ...(rescan ? { refresh_login_env: true } : {}) })
  /* A probe-less list reports every row as "unknown", which would blank the
     health line of a row that was ready a second ago -- editing a description
     would look like it broke the agent. Only a read that asked for no probe
     carries the last verdict over: a write that can move the verdict asks for
     the probe (`remeasures`), and a probing answer is the newer evidence even
     when it says "unknown". Carried with what it found absent, or a missing
     row's install falls back to the agent's own. */
  const rows = (res.rows || []).map((r) => {
    const row = extAgentRowOf(r)
    const prev = extAgentsSeen.get(row.name)
    if (!probe && prev?.machine === row.machine && prev?.preset === row.preset && row.probe_status === 'unknown' && prev && prev.probe_status !== 'unknown') {
      row.probe_status = prev.probe_status
      row.probe_detail = prev.probe_detail
      if (prev.probe_missing) row.probe_missing = prev.probe_missing
    }
    return row
  })
  extAgentsSeen = new Map(rows.map((r) => [r.name, r]))
  return rows
}

/** Back to a fresh page's memory of the probe verdicts. For tests. */
export function resetExtAgentsSeen(): void {
  extAgentsSeen = new Map()
}

/* Whether the server may answer this write by running the agent. The enable
   gate sends one real prompt through the agent's own backend and waits up to
   60s for the reply, so the reader is waiting on a test rather than on a
   connection being opened, and the row should say so (store.ts `probes`).

   `may`, not `will`: the server also asks whether the row is on and whether the
   value actually moved, and neither fact travels with the write -- the page
   posts what is in the field, and only the stored row knows what was there
   before. Mirroring that here would put the same condition in two layers with
   nothing holding them together. The two wrong answers do not cost the same:
   answering yes for a write the server settles without asking puts a word on
   something that returns in milliseconds, while answering no for one it does
   ask leaves "connecting" on the row for the length of a real ping. So this
   errs towards yes.

   `migrate` counts because it is a remove plus an add from the preset, so it
   goes through the same gate any other add does. A credential and a model are
   the two fields an update can change that the agent has never been asked
   about; a rename or a description cannot change what it answers. */
export const runsAgent = (op: ExtAgentOp, args: ExtAgentActArgs): boolean =>
  op === 'connect' ||
  op === 'migrate' ||
  op === 'model' ||
  (op === 'toggle' && args.enabled === true) ||
  (op === 'update' && !!args.api_key)

/* Whether the read that ends this write has to probe. A write the gate answers
   by running the agent leaves a verdict the last probe never saw -- an acp
   connect records the capability snapshot the probe reads -- and an acp test
   writes its own; carrying the pre-write verdict over either kept the "not verified"
   dot on a row that had just connected, until a reload. A rename is here for
   the memory's sake: it is keyed by name, so the renamed row would otherwise
   read "unknown" and drop the caveat it had. A description edit is the one
   write a reader repeats, and it stays on the cheap list. */
export const remeasures = (op: ExtAgentOp, row: ExtAgentRow, args: ExtAgentActArgs): boolean =>
  runsAgent(op, args) || op === 'test' || (!!args.new_name && args.new_name !== row.name)

export const extAgentsSource: ExtAgentsSource = {
  installationSession,
  load: (probe, rescan) => extAgentsFetch(!!probe, !!rescan),
  install: async (row) => {
    if (!canInstall(row)) throw new Error('Automatic installation is unavailable for this entry')
    const transport = gateway()
    const session = installationSession()
    try {
      return await transport.call('subagents.install', { preset: row.preset! })
    } catch (err) {
      if (transport === gateway() && session === installationSession()) gone('subagents.install', err)
      throw err
    }
  },
  act: async (op, row, args) => {
    const a = args || {}
    if (op === 'connect') {
      /* Only name / description / key / model travel: every execution field
         comes from the preset server-side. A client that could post a command
         line would make "which agent is this" unanswerable.

         `model` is the one execution field that is the reader's: the add stores
         it verbatim, so choosing an agent and its model is ONE write rather
         than an add followed by an update that can fail in between. */
      await gateway().call('subagents.add', {
        preset: row.preset || row.name,
        name: a.new_name || undefined,
        description: a.description || undefined,
        api_key: a.api_key || undefined,
        machine: a.machine || undefined,
        remote_cwd: a.machine && a.remote_cwd ? a.remote_cwd : undefined,
        model: a.model || undefined,
        raven_model: a.raven_model,
        raven_model_transport: a.raven_model_transport,
        gateway_binding_id: a.gateway_binding_id,
      })
    } else if (op === 'update') {
      await gateway().call('subagents.update', {
        name: row.name,
        new_name: a.new_name && a.new_name !== row.name ? a.new_name : undefined,
        description: a.description,
        api_key: a.api_key || undefined,
      })
    } else if (op === 'model') {
      /* The row's own model, set or cleared. `clear_model` wins over `model`
         server-side, so the two never travel together from here. The built-in
         row's pick names its provider, which the server spells into the
         stored id; an acp row's value is the agent's own and goes verbatim. */
      await gateway().call(
        'subagents.update',
        a.clear_model ? { name: row.name, clear_model: true } : a.raven_model ? { name: row.name, raven_model: a.raven_model, raven_model_transport: a.raven_model_transport, gateway_binding_id: a.gateway_binding_id } : { name: row.name, model: a.model, provider: a.provider || undefined },
      )
    } else if (op === 'effort') {
      /* The row's reasoning effort, set or cleared. Like the model, the value
         is the agent's own from its thought_level menu; the server judges it
         against the recorded menu. */
      await gateway().call(
        'subagents.update',
        a.clear_effort ? { name: row.name, clear_effort: true } : { name: row.name, effort: a.effort },
      )
    } else if (op === 'toggle') {
      /* One switch for every kind of row. A discovered folder has no config
         entry, so the server writes one from the folder's own manifest and puts
         the flag on it -- which is why connecting one back on is this same call
         and not a second mechanism. */
      await gateway().call('subagents.toggle', { name: row.name, enabled: !!a.enabled })
    } else if (op === 'migrate') {
      /* A stale transport is the one connect that cannot be a flag. There is no
         "change the transport" write -- `subagents.update` touches name,
         description and key only, on purpose -- so it is a remove plus an add
         from the preset, which is also what makes it visible in config as one
         entry replaced rather than an entry mutated underneath its session
         handles. Toggling `enabled` would have left `upgrade_to` standing and
         the old command line in place. */
      await gateway().call('subagents.remove', { name: row.name })
      await gateway().call('subagents.add', {
        preset: row.preset || row.name,
        name: row.name,
        description: row.description || undefined,
      })
    } else if (op === 'test') {
      /* The one call here that spends the agent's own quota: it dispatches the
         real backend once. That is why nothing runs it on page load -- the free
         `probe` is what fills the rows -- and why it is only reached from the
         card, by a click.

         The verdict is recorded server-side and comes back on the refetched
         rows (`last_test_ok` / `last_test_at_ms` / `last_test_detail`), so
         nothing here has to hold it. */
      await gateway().call('subagents.test', {
        name: row.name,
        source: row.vendored ? 'vendored' : row.configured ? 'config' : 'preset',
      })
    } else if (op === 'test_cancel') {
      /* Cancels the test server-side, where the interrupted measurement reaps
         its own child -- a process-group kill for a cli agent, a connection
         close for an acp one. The test's own call is still open on another
         connection and answers `cancelled: true` from there, so this one has
         nothing to report and only has to arrive. */
      await gateway().call('subagents.test_cancel', { name: row.name })
    } else if (op === 'build') {
      /* Returns as soon as the build is under way, not when it is done: it is a
         few hundred MB of downloads. The row's `building` flag is what says it is
         still going, and the store polls the list while any row carries it. */
      await gateway().call('subagents.build', { name: row.name })
    }
    return extAgentsFetch(remeasures(op, row, a))
  },
  presets: async () => {
    const got = await gateway().call('subagents.presets', {})
    return got.presets.map((p) => ({
      preset: p.preset,
      name: p.name,
      kind: p.kind === 'cli' ? 'cli' : 'acp',
      description: p.description || '',
      gateway_menu: p.gateway_menu,
      connected_here: !!p.connected_here,
      on_machines: Array.isArray(p.on_machines) ? p.on_machines.map(String) : [],
      off_on_machines: Array.isArray(p.off_on_machines)
        ? p.off_on_machines.map((e) => ({ machine: String(e.machine), name: String(e.name) }))
        : [],
    }))
  },
  /* The same add a preset's sheet makes, from the machine's side, under the
     server's own default name (`<preset>@<machine>`): one preset once per
     machine is the server's rule, kept whichever way the add arrives -- a
     preset the machine already has is refused, naming the entry it has -- and
     a preset this computer also runs lands as a second row of its own name.
     The server starts it on the machine once first, and a refusal is its own
     sentence -- the agent's words when it did not answer. */
  connectOnMachine: async (choice, machine, remoteCwd, model) => {
    try {
      const got = await gateway().call('subagents.add', {
        preset: choice.preset,
        machine,
        remote_cwd: remoteCwd || undefined,
        ...(model ? {
          raven_model: { provider: model.provider, model: model.model },
          raven_model_transport: 'gateway' as const,
          gateway_binding_id: model.gateway_binding_id,
        } : {}),
      })
      return { name: got.name || `${choice.preset}@${machine}` }
    } catch (e) {
      const err = e as { message?: string; data?: { detail?: string; cancelled?: boolean } } | null
      const refused = (err && ((err.data && err.data.detail) || err.message)) || String(e)
      return err?.data?.cancelled ? { refused, cancelled: true } : { refused }
    }
  },
  /* The run server-side is the agent's one real prompt, held under the name
     the way a test's is; stopping it ends the agent's process there and the
     connect's own call answers with the refusal that says so. */
  cancelRun: async (name) => {
    const got = await gateway().call('subagents.test_cancel', { name })
    return !!got.cancelled
  },
  /* The agent's own handshake, with no prompt in it: the server opens a
     throwaway session, records the menu it advertised, and answers with it.
     A failed read keeps the recorded menu, which is why the answer's `models`
     is drawable beside `ok: false`. The source is the row's provenance, the
     same one a test sends. */
  gatewayMenu: async (name, configured, machine) => {
    const result = await gateway().call('subagents.refresh_models', {
      name, source: configured ? 'config' : 'preset', gateway_only: true,
      ...(!configured && machine ? { machine } : {}),
    })
    return {
      gateway_choices: result.gateway_choices ?? [],
      gateway_status: result.gateway_status,
      gateway_unavailable: result.gateway_unavailable || result.detail,
    }
  },
  refreshMenus: async (row, force = false) => {
    const got = await gateway().call('subagents.refresh_models', {
      name: row.name,
      source: row.vendored ? 'vendored' : row.configured ? 'config' : 'preset',
      force,
    })
    return {
      ok: !!got.ok,
      detail: got.detail || '',
      ...(row.raven_model ? { ravenUnavailable: got.ok ? '' : got.detail || '' } : {}),
      ...(got.raven_model_choices ? { ravenModels: got.raven_model_choices } : {}),
      models: (got.models || [])
        .filter((c) => c && c.value)
        .map((c) => ({ value: c.value, name: c.name || '', group: c.group || '' })),
      effortChoices: (got.effort_choices || [])
        .filter((c) => c && c.value)
        .map((c) => ({ value: c.value, name: c.name || '' })),
    }
  },
}

/* Test seam only: the rows carried across a refetch are the module's. */
export function _resetForTests(): void {
  extAgentsSeen = new Map()
}

const REMEDY_KINDS: ReadonlySet<string> = new Set<Remedy['kind']>([
  'sign_in',
  'setup',
  'api_key',
  'download',
  'model',
  'billing',
  'quota',
  'network',
  'silent',
  'upgrade',
  'exited',
  'runtime',
  'plan',
  'config',
])

/* A remedy off the wire, or null for anything that is not one. Read from a row
   and from a refused call's `data` alike, so both land in the one shape. A step
   to type is kept only beside the command that opens the place to type it. */
export function remedyOf(raw: unknown): Remedy | null {
  const r = raw as { kind?: unknown; command?: unknown; then?: unknown; needs?: unknown; found?: unknown } | null | undefined
  if (!r || typeof r.kind !== 'string' || !REMEDY_KINDS.has(r.kind)) return null
  const command = typeof r.command === 'string' ? r.command : ''
  const then = command && typeof r.then === 'string' ? r.then : ''
  const needs = typeof r.needs === 'string' ? r.needs : ''
  const found = typeof r.found === 'string' ? r.found : ''
  return {
    kind: r.kind as Remedy['kind'],
    command,
    ...(then ? { then } : {}),
    ...(needs ? { needs } : {}),
    ...(found ? { found } : {}),
  }
}

/* -- machines: the rpc source ------------------------------------------------
   `machines.*` is the machine registry behind a page: the same rows `raven ops
   connection` keeps, with the state of each one's link and node, and none of
   the way onto it. Mapped through a whitelist like the agent rows above, so a
   field the contract grows is a field the island does not see until it asks. */

/** One machine as `machines.list` sends it. */
export type MachineRowWire = ResultOf<'machines.list'>['rows'][number]

export function machineRowOf(r: MachineRowWire): MachineRow {
  return {
    id: r.id,
    name: r.name || r.id,
    transport: r.transport === 'local' ? 'local' : 'ssh',
    state: r.state,
    detail: r.detail || '',
    agents: r.agents || 0,
    node_version: r.node_version || '',
    node_current: !!r.node_current,
    auth: r.auth === 'password' ? 'password' : r.auth === 'key' ? 'key' : '',
    install: { running: !!r.install?.running, ok: r.install?.ok ?? null, detail: r.install?.detail || '' },
    paths: Array.isArray(r.paths) ? r.paths.map(String) : [],
    problems: Array.isArray(r.problems) ? r.problems.map(String) : [],
    agents_here: Array.isArray(r.agents_here) ? r.agents_here.map(String) : [],
    agents_off_here: Array.isArray(r.agents_off_here) ? r.agents_off_here.map(String) : [],
  }
}

export const machinesSource: MachinesSource = {
  list: async (refresh, id) => {
    const got = await gateway().call('machines.list', refresh ? { refresh: true, ...(id ? { id } : {}) } : {})
    return got.rows.map(machineRowOf)
  },
  add: async (form) => {
    const got = await gateway().call('machines.add', {
      id: form.id,
      name: form.name,
      host: form.host,
      port: form.port || undefined,
      user: form.user,
      auth: form.auth,
      ...(form.auth === 'password' ? { password: form.password } : { key: form.key }),
      paths: form.paths.length ? form.paths : undefined,
    })
    return { ok: !!got.ok, detail: got.detail || '', reason: got.reason }
  },
  installNode: async (id, nodeDir) => {
    const got = await gateway().call('machines.install_node', nodeDir ? { id, node_dir: nodeDir } : { id })
    return { started: !!got.started, detail: got.detail || '' }
  },
  doctor: async () => {
    const got = await gateway().call('machines.doctor', {})
    return got.problems.map((p) => ({ id: p.id || '', blocking: !!p.blocking, detail: p.detail || '' }))
  },
  remove: async (id) => {
    const got = await gateway().call('machines.remove', { id })
    return { removed: !!got.removed, detail: got.detail || '', agents: Array.isArray(got.agents) ? got.agents.map(String) : [] }
  },
  localKeys: async () => {
    const got = await gateway().call('machines.local_keys', {})
    return Array.isArray(got.keys) ? got.keys.map(String) : []
  },
}
