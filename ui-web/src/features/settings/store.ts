/* The settings dialog's state and verbs.
 *
 * Page state, outside React on purpose: three of the callers that drive this
 * dialog are not React. The platform's settings shortcut opens it
 * (state/globalListeners.ts), the whole-page language repaint bumps its epoch
 * (state/lang/effects.ts) and the boot repaints it once the gateway answers
 * (app/boot.ts) -- so the state lives in a plain store those three can call,
 * and the component subscribes.
 *
 * The open section is synced from the shared slot (state/settings.ts) on
 * every draw: the chrome jumps the dialog to a section by writing that slot
 * before asking for the repaint.
 */
import { t } from '../../i18n/t'
import { settingsTab } from '../../state/settings'
import * as settingsDialog from '../../state/settings'
import { ds } from '../../state/sources'
import { makeStore } from '../../state/store'
import { show as toast } from '../../state/toast'
import { statedTags } from '../model/types'

import type { Kind } from '../model/types'
import type {
  ArchivedSession, ConnectProbe, KeyCheck, ModelCandidate, SettingsSnapshot, SettingsSource, UsageRange, UsageStats,
} from './types'

export type SectionId =
  | 'general' | 'usage' | 'provider' | 'model'
  | 'cron' | 'archive' | 'about'

/* The nav's order, which is also the reading: what the dialog is about first
   (the page itself, what it cost), then what it is made of (the accounts and
   the models each role takes), then the one surface a reader sets up once and
   leaves alone, then the record and the version. Channels and Skills & Tools
   are module pages on the rail (state/pages.ts). */
export const SECTIONS: SectionId[] = [
  'general', 'usage', 'provider', 'model',
  'cron', 'archive', 'about',
]

/* The section another domain's island fills, as the box it fills.
 *
 * Schedules are a section here. Their island mounts into a box of its own
 * (features/cron/manifest.ts's host, rendered by src/App.tsx inside the
 * dialog), because a React root inside this island's tree would be unmounted
 * the moment the reader picked another section. So this island draws nothing
 * for it -- the pane beside it is the schedules' -- and the stylesheet shows
 * the box while its section is the open one. */
export const HOSTED: Partial<Record<SectionId, string>> = {
  cron: 'cronBody',
}

/* The catalogue column's six. `direct` is the remainder: not a reseller, not an
   OAuth sign-in, not something you run yourself. */
export type ProvFilter = 'all' | 'on' | 'direct' | 'gateway' | 'oauth' | 'local'

/* The vendor-list sheet under a provider's models card: what the vendor
   answered, what is ticked, and the typed filter. Kept here rather than in
   the component because a write can remount the page. */
export interface Sheet {
  slug: string
  q: string
  state: 'loading' | 'ready' | 'failed'
  items: ModelCandidate[]
  /* The kind tab in force, or every kind. */
  kind: 'all' | Kind
  /* Ticked and not yet added, by model id. Kept across a search or a kind
     tab, so narrowing the list to find the next one does not drop the last. */
  picked: string[]
  /* What a typed id would be added as, once the reader has said; null means
     the guess from its name still stands. */
  typed: Kind | null
}

/* A device flow in progress: the code the vendor's page asks for, and when
   it stops being valid. */
export interface Oauth {
  slug: string
  uri: string
  code: string
  until: number
  expired: boolean
  attemptId?: string
  alreadyAuthorized: boolean
}

export interface SettingsState {
  tab: SectionId
  snap: SettingsSnapshot
  loaded: boolean
  /* Remounts the page subtree on every draw, so uncontrolled inputs restart
     from the freshly loaded values. */
  epoch: number
  /* The page-side refusal under the current page, or ''. */
  err: string
  /* Writes in flight, by a key the row chooses; drawn as "connecting". */
  busy: string[]
  pendingProviderBases: Record<string, string>
  /* A model write said the gateway has to restart before it can chat on it:
     it started with no model to build a loop from. Set once and kept -- the
     restart that clears it reloads the page. The onboarding wizard reads it
     to say so before the reader goes to chat. */
  needsRestart: boolean
  range: UsageRange & { kind: string }
  /* undefined = never answered (drawn as loading), null = the counter did not
     answer. */
  usage: UsageStats | null | undefined
  /* The provider whose detail pane is drawn, or null for the page's own
     default (the one serving the chat model). */
  provider: string | null
  /* The catalogue column's search term and filter. */
  provQ: string
  provFilt: ProvFilter
  /* The slug picked in the add-provider block, or null when it is closed. */
  provAdd: string | null
  /* The last credential check per provider, this session only: what a
     connect or a "check again" heard back. A provider with none was connected
     before this page loaded, and says nothing it has not asked. */
  probes: Record<string, ConnectProbe>
  sheet: Sheet | null
  hdrAdd: string | null
  /* Which provider has its advanced fold open. One at a time, and closed by
     default: the overrides behind it are not what a reader opened the page for. */
  adv: string | null
  ovlAdd: string | null
  chatCfg: boolean
  oauth: Oauth | null
  /* The provider whose model list is shown in full rather than folded. Here,
     not in the list's own state: a removal redraws the page from a new
     snapshot, and a fold kept in the component snapped shut on every one. */
  modelsAll: string | null
  archived: ArchivedSession[] | null
}

const emptySnap = (): SettingsSnapshot => ({
  raw: {}, configPath: '~/.raven/config.json', skillHub: { on: false },
  pictureSearch: { vendor: '', ready: false, fallback: false }, contextWindowTokens: null,
  everos: null, everosCloud: null, providers: [],
  curProvider: '', model: '', tools: [], skills: [], mcp: [],
})

const initial = (): SettingsState => ({
  tab: 'general',
  snap: emptySnap(),
  loaded: false,
  epoch: 0,
  err: '',
  busy: [],
  pendingProviderBases: {},
  needsRestart: false,
  range: { kind: '30', ...lastDays(30) },
  usage: undefined,
  provider: null,
  provQ: '',
  provFilt: 'all',
  provAdd: null,
  probes: {},
  sheet: null,
  hdrAdd: null,
  adv: null,
  ovlAdd: null,
  chatCfg: false,
  oauth: null,
  modelsAll: null,
  archived: null,
})

const store = makeStore<SettingsState>(initial())
let lazy = false
let oauthTimer: ReturnType<typeof setInterval> | null = null

export const { get, subscribe } = store

/** A patch, merged into the page's state. */
export function set(patch: Partial<SettingsState>): void {
  store.set((prev) => ({ ...prev, ...patch }))
}

export const source = (): SettingsSource => ds('settings')

/* ISO day, local time: the range the usage page asks for is the reader's
   calendar, and the server reads the same wall clock. */
export function isoDay(d: Date): string {
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${d.getFullYear()}-${m}-${day}`
}

/** Today and the n-1 days before it. */
export function lastDays(n: number): UsageRange {
  const to = new Date()
  const from = new Date(to)
  from.setDate(to.getDate() - (n - 1))
  return { from: isoDay(from), to: isoDay(to) }
}

const curTab = (): SectionId => {
  const id = settingsTab.id ?? get().tab
  return (SECTIONS as string[]).includes(id) ? (id as SectionId) : 'general'
}

/* A reload coalesced over a burst of pushes -- an MCP sync reports one status
   per server -- and skipped while the dialog is down: nothing is looking. */
let refreshTimer: ReturnType<typeof setTimeout> | null = null
export const REFRESH_SOON_MS = 300
export function refreshSoon(): void {
  if (!settingsDialog.isOpen() || !get().loaded) return
  if (refreshTimer) clearTimeout(refreshTimer)
  refreshTimer = setTimeout(() => { refreshTimer = null; void refresh() }, REFRESH_SOON_MS)
}

/* A write another page makes -- the memory page's source switch -- asks for
   this reload, because the Model settings section draws its EverOS role rows
   from the `settings.everos` answer cached here. The memory island spends the
   verb; this domain owns what it does with it. */
settingsDialog.onRefresh(refreshSoon)

/* One load at a time: the dialog opens before its values are in, so the open
   and the deferred first draw can both ask, and `model.options` is seconds of
   work on a home with many providers. */
let loading: Promise<void> | null = null
let writeRevision = 0

/* Whether a reload brought anything new. The epoch remounts the whole page,
   and a reopen draws the values it already has and reloads behind them: a
   reload that answered the same values still remounted everything about half
   a second in, so a click landing then pressed on one button and released on
   its replacement, and the browser fired no click at all -- the first pick of
   a language after opening the dialog did nothing. A background reload (an
   MCP push, the open) now remounts only when there is something new to seed
   the inputs from. Serialised rather than walked: the snapshot is plain JSON
   off the wire, and a key order that differs only costs the old remount. */
const sameSnap = (a: SettingsSnapshot, b: SettingsSnapshot): boolean => {
  try {
    return JSON.stringify(a) === JSON.stringify(b)
  } catch {
    return false
  }
}

export async function refresh(): Promise<void> {
  if (loading) return loading
  const revision = writeRevision
  loading = (async () => {
    try {
      const snap = await source().load()
      if (revision !== writeRevision) return
      /* The cloud probe lands after the snapshot; patch it in so the card leaves
         its checking state without a second open of the dialog. */
      void source().everosCloud?.().then((everosCloud) => {
        const now = get()
        if (now.snap.everosCloud !== everosCloud) set({ snap: { ...now.snap, everosCloud } })
      })
      const cur = get()
      if (cur.loaded && sameSnap(cur.snap, snap)) return
      set({ snap, loaded: true, epoch: cur.epoch + 1 })
    } catch (e) {
      /* Loaded stays what it was: a failed load leaves the pages on the last
         values rather than on a shell that says nothing -- and leaves them
         mounted, so a reader mid-way through a field keeps what they typed. */
      toast(t('gui.op.load_failed', { detail: (e as Error).message || String(e) }))
    } finally {
      loading = null
    }
  })()
  return loading
}

/* Where the boot's own draw step and the language repaint land (app/boot.ts,
   state/lang/effects.ts). The first draw schedules the load on a task boundary
   rather than inline: the boot list draws before every source is on the seam,
   and the deferral lets the real one win it before anything is fetched. */
export function redraw(): void {
  set({ tab: curTab(), epoch: get().epoch + 1 })
  if (!lazy) {
    lazy = true
    setTimeout(() => {
      if (!get().loaded) void refresh()
    }, 0)
  }
}

/* The veil first, the values after: `settings.get` is quick but the model
   catalogue is not -- on a home with many providers `model.options` spends
   seconds, and awaiting it here left the click with nothing on screen for that
   whole time. The dialog goes up on the section it opens, showing the loading
   line until the snapshot lands (SettingsApp reads `loaded` for that), and a
   reopen shows the values it already has while the reload runs. */
export async function open(trigger?: HTMLElement): Promise<void> {
  redraw()
  /* What the pages fetch for themselves is not in the snapshot, so the
     reload below cannot freshen it: a dialog opened once held its archive
     list and its usage totals for the life of the page, and a session archived
     from the rail in between never showed up. Dropping them here is what makes
     each page ask again -- their own lazy loads already key off these. */
  set({ usage: undefined, archived: null })
  settingsDialog.open(trigger)
  await refresh()
}

/* "Nothing is connected, go and connect something" and "this provider has no
   model added, go and add one" both land on Model providers: since the split
   that is where a key is entered and a model list is built, and the Model
   settings page these used to open holds only the roles card. */
export async function openModels(): Promise<void> {
  settingsTab.id = 'provider'
  await open()
}

export async function openProviderModels(slug: string): Promise<void> {
  settingsTab.id = 'provider'
  set({ provider: slug })
  await open()
}

/* A section pick closes every drawer of the section it leaves -- this island's
   own below, and the two a hosted section raises over the dialog through the
   slots state/settings.ts holds for them. */
export function setTab(id: string): void {
  const moved = settingsTab.id !== id
  if (moved) settingsDialog.leaveSection()
  settingsTab.id = id
  set({
    tab: curTab(), err: '', provider: null, provQ: '', provFilt: 'all', provAdd: null, sheet: null, hdrAdd: null, ovlAdd: null, adv: null,
    modelsAll: null,
  })
  if (moved) settingsDialog.enterSection(id)
}

/* Every write the pages make: the row's key is busy while it runs, a fresh
   snapshot lands when it resolves, and a refusal the source already toasted
   (its { handled } tag) only redraws. Resolves to whether it went through.

   `remount: false` leaves the page standing. The epoch remounts it so the
   fields re-seed from the fresh snapshot; a switch has no field, and the
   remount replaces the button as well -- so the knob would appear at its new
   place rather than slide there, and its transition never got to run. */
export async function run(key: string, work: () => Promise<SettingsSnapshot | void>, opts?: { remount?: boolean }): Promise<boolean> {
  set({ busy: [...get().busy, key], err: '' })
  try {
    const snap = await work()
    if (snap) {
      writeRevision += 1
      set({ snap, epoch: opts?.remount === false ? get().epoch : get().epoch + 1 })
    }
    return true
  } catch (e) {
    if (!(e as { handled?: boolean }).handled) {
      toast(t('gui.plug.op_failed', { err: (e as Error).message || String(e) }))
    }
    return false
  } finally {
    set({ busy: get().busy.filter((k) => k !== key) })
  }
}

export const write = (key: string, value: unknown, opts?: { remount?: boolean }): Promise<boolean> =>
  run(`set:${key}`, () => source().set(key, value), opts)

export const isBusy = (key: string): boolean => get().busy.includes(key)

/* A settings refresh can remount the connection form before its write settles. */
export async function withPendingProviderBase(slug: string, base: string, save: () => Promise<boolean>): Promise<boolean> {
  set({ pendingProviderBases: { ...get().pendingProviderBases, [slug]: base } })
  try {
    return await save()
  } finally {
    const pendingProviderBases = { ...get().pendingProviderBases }
    delete pendingProviderBases[slug]
    set({ pendingProviderBases })
  }
}

/* A page-side refusal: nothing is written, the page says why. */
export function refuse(msg: string): void {
  set({ err: msg })
}

export async function usageLoad(range: UsageRange & { kind: string }): Promise<void> {
  set({ range, usage: undefined })
  let u: UsageStats | null = null
  try {
    u = await source().usage(range)
  } catch (e) {
    toast(t('gui.op.load_failed', { detail: (e as Error).message || String(e) }))
  }
  if (get().range === range) set({ usage: u })
}

export async function archivedLoad(): Promise<void> {
  try {
    set({ archived: await source().archived() })
  } catch (e) {
    toast(t('gui.op.load_failed', { detail: (e as Error).message || String(e) }))
    set({ archived: [] })
  }
}

const setProbe = (slug: string, probe: ConnectProbe | null): void => {
  const probes = { ...get().probes }
  if (probe) probes[slug] = probe
  else delete probes[slug]
  set({ probes })
}

/* The fields a check is asked about: the key and the address the form sends,
   and nothing it did not. */
const keyParams = (params: Record<string, unknown>): { api_key?: string; api_base?: string } => ({
  ...(typeof params.api_key === 'string' && params.api_key ? { api_key: params.api_key } : {}),
  ...(typeof params.api_base === 'string' && params.api_base ? { api_base: params.api_base } : {}),
})

/* Ask the vendor about the credential, then store it. One answer holds the key
   back: the vendor's own refusal (`refused` -- a 401 to this key, or the key
   named invalid). A key the vendor has never issued cannot work, and storing it
   only moved the failure to the first message while the row read "Connected"
   beside "the provider rejects the saved key". Every other answer stores the
   key and says what is still worth knowing: a check can be wrong -- a public
   catalogue, a proxy, a vendor that is down -- and none of that is the key's
   fault. A check that cannot run at all does not hold the key back either: the
   key is stored and tested on the side, as before. */
export async function connect(key: string, slug: string, params: Record<string, unknown>): Promise<boolean> {
  /* A header carries ASCII only: a key with anything else in it is text pasted
     from the wrong place and could never be sent, so it is refused here rather
     than stored for the test to trip over. */
  if (typeof params.api_key === 'string' && /[^\x20-\x7e]/.test(params.api_key)) {
    refuse(t('gui.settings.providers.key_not_ascii'))
    return false
  }
  /* Held in an object rather than a `let`: an assignment inside the closure is
     not one the type narrowing after `run` sees. */
  const seen: { verdict: KeyCheck | null } = { verdict: null }
  const stored = await run(key, async () => {
    try {
      seen.verdict = await source().checkKey(slug, keyParams(params))
    } catch {
      seen.verdict = null
    }
    if (seen.verdict?.refused) {
      const vendor = get().snap.providers.find((p) => p.id === slug)?.name ?? slug
      refuse(t('gui.settings.providers.key_refused', { vendor }))
      throw { handled: true }
    }
    return source().provider('save_key', params)
  })
  if (!stored) return false
  const verdict = seen.verdict
  if (verdict) {
    setProbe(slug, { ok: verdict.ok, status: verdict.status, models_count: verdict.models_count ?? null, error: verdict.error ?? null, refused: verdict.refused })
    if (verdict.status === 'valid') reloadOffer()
  } else {
    void recheck(slug)
  }
  return true
}

/* A live read that succeeded wrote what the vendor serves to the server's
   cache, which the offer every picker draws from unions in; reloaded so the
   role slots and the composer's picker list it without a page reload. */
const reloadOffer = (): void => {
  void source().reloadProviders().then(
    (snap) => set({ snap, epoch: get().epoch + 1 }),
    () => { /* the pickers keep the list they have */ },
  )
}

export const dropProbe = (slug: string): void => { if (get().probes[slug]) setProbe(slug, null) }

/* Ask a connected provider again, through the same read the model sheet
   makes; "ok" there is the vendor answering the stored credential. */
export async function recheck(slug: string): Promise<void> {
  await run(`probe:${slug}`, async () => {
    const r = await source().fetchModels(slug, true)
    setProbe(slug, r.status === 'ok'
      ? { ok: true, status: 'valid', models_count: (r.models || []).filter((m) => m.source === 'live').length, refused: false }
      : { ok: false, status: r.status, error: r.error ?? null, refused: r.refused ?? false })
    if (r.status === 'ok') reloadOffer()
  })
}

/* Open the vendor-list sheet for a provider and ask what it serves. A vendor
   with no list endpoint answers a status other than ok, and the sheet then
   takes a typed id alone. */
export async function sheetOpen(slug: string): Promise<void> {
  set({ sheet: { slug, q: '', state: 'loading', items: [], kind: 'all', picked: [], typed: null } })
  let items: ModelCandidate[] = []
  let ok = false
  try {
    const r = await source().fetchModels(slug)
    items = r.models || []
    ok = r.status === 'ok'
  } catch {
    ok = false
  }
  const sheet = get().sheet
  if (sheet && sheet.slug === slug) set({ sheet: { ...sheet, state: ok ? 'ready' : 'failed', items } })
  if (ok) reloadOffer()
}

/* One row, one write. `add_model` states the kind for a typed id the
   catalogues cannot describe; a listed row states nothing, because the reply
   that listed it already carried one.
   The "a role runs on this model" refusal belongs to the caller, not here: the
   roles table lives in a component that reads this store, so reaching it from
   this side closes a cycle -- and hiding that behind a dynamic import only
   hides it from the gate that checks for one. The tag list beside the popover
   refuses the same way, in the same place. */
export async function sheetToggleModel(slug: string, id: string, listed: boolean, kind?: Kind): Promise<void> {
  const src = source()
  if (listed) {
    await run(`prov:${slug}`, () => src.provider('remove_model', { slug, model: id }))
    return
  }
  const stated = kind ? statedTags(kind) : {}
  await run(`prov:${slug}`, () => src.provider('add_model', { slug, model: id, ...stated }))
}

export function sheetPatch(patch: Partial<Sheet>): void {
  const sheet = get().sheet
  if (sheet) set({ sheet: { ...sheet, ...patch } })
}

/* Poll model.options for the flow that issued this code. An existing
   credential also reads as authorized during re-authorization. An old gateway
   sends no attempt id, so its fallback is decided here by this pre-request
   snapshot, not by a later read. */
export async function oauthStart(slug: string): Promise<void> {
  const alreadyAuthorized = get().snap.providers.some((p) => p.id === slug && p.on)
  const restarting = get().oauth !== null
  let r
  try {
    r = await source().oauthLogin(slug)
  } catch {
    /* A code already out stays watched: it is still on screen, and still the
       one the reader will type. */
    return
  }
  oauthStop()
  /* `expires_in` is the time the code has left, and a second start can be
     answered with seconds: watching any longer draws a dead code as live. */
  const until = Date.now() + r.expires_in * 1000
  set({ oauth: { slug, uri: r.verification_uri, code: r.user_code, until, expired: false, attemptId: r.attempt_id ?? undefined, alreadyAuthorized } })
  oauthTimer = setInterval(() => { void oauthPoll() }, OAUTH_POLL_MS)
  /* A second start can be answered with less time than the first interval
     waits, so the code would die before its first read. */
  if (restarting && r.expires_in * 1000 <= OAUTH_POLL_MS) void oauthPoll()
}

export const OAUTH_POLL_MS = 3000

async function oauthPoll(): Promise<void> {
  const o = get().oauth
  if (!o) { oauthStop(); return }
  /* A completion another reload already read into the snapshot outranks the
     clock at the tick boundary. */
  if (oauthSettle(o)) return
  /* A read from an earlier tick was started while the code was live and may
     carry this attempt's completion. Do not start another; if the clock has
     run out, draw the dead code at once and withdraw the poll, then let that
     read clear the verdict when it returns. */
  const read = loading
  if (read) {
    if (oauthExpire(o)) watchSettle(o, read)
    return
  }
  if (oauthExpire(o)) {
    /* The clock ran out with no read outstanding: one read after the deadline
       can still find a completion that landed since the previous tick. */
    settleOn(o, refresh())
    return
  }
  await refresh()
  const cur = get().oauth
  if (!cur) return
  if (cur !== o) {
    /* Another tick drew this attempt expired while the read was out; the read
       may still carry its completion. */
    if (cur.expired && sameAttempt(cur, o)) oauthSettle(cur)
    return
  }
  if (oauthSettle(o)) return
  if (oauthExpire(o)) settleOn(o, refresh())
}

/* Close the prompt on this attempt's own completion. The row must be on and
   carry this attempt: a credential that was already present reads as `on`
   from the first read on, and is not a completion of this flow. */
function oauthSettle(o: Oauth): boolean {
  const p = get().snap.providers.find((x) => x.id === o.slug)
  const landed = o.attemptId ? o.attemptId === p?.oauthCompletedAttempt : !o.alreadyAuthorized
  if (!(p?.on && landed)) return false
  oauthStop()
  /* The add form that started this flow is done with it: left pointing at a
     slug that is now connected, it silently redrew itself for the next
     unconnected vendor. */
  set({ oauth: null, provAdd: get().provAdd === o.slug ? null : get().provAdd })
  /* The one provider write that does not go through this store, so no
     write's reload carries it to the pickers: onboarding's role slots read
     the provider as signed out and said it had no model added. */
  reloadOffer()
  return true
}

/* The expiry copy `oauthExpire` writes keeps the attempt's own identity, so a
   read that returns later can tell it from a newer flow on the same vendor. */
const sameAttempt = (a: Oauth, b: Oauth): boolean =>
  a.slug === b.slug && a.until === b.until && a.attemptId === b.attemptId

/* A read that outlived the code may still carry its completion: clear the
   expiry verdict and close the prompt when it does. A read that answered from
   a snapshot built before the completion landed closes nothing, so one read
   after the deadline follows it. */
function watchSettle(o: Oauth, read: Promise<void>): void {
  void read.then(() => {
    const cur = get().oauth
    if (!cur?.expired || !sameAttempt(cur, o)) return
    if (oauthSettle(cur)) return
    settleOn(cur, refresh())
  })
}

/* One read past the deadline, for a completion the read before it could not
   have seen. */
function settleOn(o: Oauth, read: Promise<void>): void {
  void read.then(() => {
    const cur = get().oauth
    if (cur?.expired && sameAttempt(cur, o)) oauthSettle(cur)
  })
}

function oauthExpire(o: Oauth): boolean {
  if (Date.now() <= o.until) return false
  oauthStop()
  set({ oauth: { ...o, expired: true } })
  return true
}

function oauthStop(): void {
  if (oauthTimer) clearInterval(oauthTimer)
  oauthTimer = null
}

export function _resetForTests(): void {
  oauthStop()
  if (refreshTimer) clearTimeout(refreshTimer)
  refreshTimer = null
  /* A case that mounts the dialog on a load it never resolves leaves this
     holding that promise, and `refresh` hands the same one to every later
     caller -- so one failed assertion turned the four cases after it into
     timeouts inside `open()`. */
  loading = null
  store._resetForTests()
  store.set(initial())
  lazy = false
}
