/* Where "this gateway is older than this page" is decided.
 *
 * Two different questions used to be answered in eleven scattered places.
 *
 *   - A METHOD the gateway does not serve AT ALL. It answers -32601 and the
 *     page must stop asking: `gone()` records the name, `has()` reads it back.
 *     That set used to be private to the browser's own transport code, which
 *     is why three other callers had to go through it to ask about
 *     sub-agents.
 *   - A FIELD an older gateway does not carry. Each is one condition at one
 *     site. Every one of them is named below and moved here unchanged, so the
 *     tolerances read as a list instead of being found by grep.
 *
 * `system.hello` is the third source: `server_capabilities` announces protocol
 * features and optional request modes, plus "trajectory-v1" while the trajectory
 * policy is on, "bugreport-v1" while a receiver is configured, and
 * "folder-dialog-v1" while the gateway's host has a folder dialog to open.
 * `absorb()` records it on every handshake, and `serves()` reads it.
 */

/** Names a call answered -32601 with. Absent, not merely unusable right now. */
const absent = new Set<string>()
let installSession = 0

export const installationSession = (): number => installSession

export function resetInstallationCapability(): void {
  forget('subagents.install')
  installSession++
}

export const TASK_BOARD_DELTA_CAPABILITY = 'task-board-delta-v1'

/** What the last `system.hello` announced. */
let announced: ReadonlySet<string> = new Set()

/** Take the handshake's list. Called again on every reconnect's handshake. */
export function absorb(serverCapabilities: readonly string[] | null | undefined): void {
  announced = new Set(serverCapabilities ?? [])
  resetInstallationCapability()
}

/** Whether the handshake announced a capability by name. */
export function serves(capability: string): boolean {
  return announced.has(capability)
}

/** Older gateways reject the include_providers request field. */
export const supportsModelSelectionOnly = (): boolean => serves('model.options.selection_only')

/**
 * Record a rejection against a name and answer whether that name is now known
 * absent. Only -32601 registers: a call that merely failed says nothing about
 * whether the surface exists, and treating a dropped socket as a missing
 * surface is what repaints a live run as "no delegated work".
 */
export function gone(name: string, err: unknown): boolean {
  if (err !== null && typeof err === 'object' && (err as { code?: unknown }).code === -32601) {
    absent.add(name)
  }
  return absent.has(name)
}

/** Whether the gateway may still be asked for a name. True until it refuses. */
export function has(name: string): boolean {
  return !absent.has(name)
}

/**
 * Take one name back off the absent list. A refusal is remembered for the
 * gateway that gave it, and a reconnect may land on a newer one; the caller
 * that knows the new handshake announced the surface forgets exactly that
 * name, so every other memory stands.
 */
export function forget(name: string): void {
  absent.delete(name)
}

/** Back to the state a fresh page starts in. For tests. */
export function resetCapabilities(): void {
  absent.clear()
  installSession++
  announced = new Set()
}

const field = (holder: unknown, name: string): unknown =>
  holder !== null && typeof holder === 'object' ? (holder as Record<string, unknown>)[name] : undefined

/**
 * The gateway serves the `trajectory.*` methods: it announces them while its
 * trajectory policy is on, which is the default. `trajectory.state` still says
 * whether the view is on, and a refusal still stops the asking.
 */
export const servesTrajectory = (): boolean => serves('trajectory-v1')

/**
 * The gateway has a bug report receiver to upload to: it announces
 * `bugreport-v1` only while the receiver's URL is set and valid, so the page
 * offers "Report a problem" only where a report can go somewhere.
 */
export const servesBugReport = (): boolean => serves('bugreport-v1')

/**
 * The gateway's host has a folder dialog to open: it announces
 * `folder-dialog-v1` only where `fs.pick_dir` finds one, so the
 * working-directory picker offers that dialog only where one can come up
 * (src/state/workdir.ts). An older gateway announces nothing, and the picker
 * walks its folders instead, which works wherever it runs.
 */
export const servesFolderDialog = (): boolean => serves('folder-dialog-v1')

/* ── the eleven version tolerances, each one site's own condition ────── */

/**
 * The runtime timed the turn and sent `duration_ms` on `message.complete`.
 * Site: `duration` in src/state/session/runtime.ts, whose local subtraction is
 * the fallback for a gateway too old to send it (and for a stop, which ends a
 * turn without a `message.complete` at all).
 */
export const hasTurnDuration = (durationMs: unknown): boolean => durationMs != null

/**
 * A `tool.complete` frame carries the emit site's own verdict. Site: the
 * `tool.complete` stage in src/state/session/stages.ts, where the text
 * heuristic `okOf` survives only as the backstop for a gateway that omits the
 * field.
 */
export const hasToolOk = (ok: unknown): boolean => typeof ok === 'boolean'

/**
 * The gateway still sends `subagent.delivered`.
 *
 * Site: the `subagent.delivered` stage in src/state/session/stages.ts, which
 * is a deliberate no-op -- the row it would draw belongs to the `turn.started`
 * that follows. There is no condition at that site to move here: the page
 * accepts the frame from every gateway, and it always will while the stage does
 * nothing. Named so the tolerance is on this list and so the stage has one
 * place to ask. Always true today, because a notification never produces the
 * -32601 that `gone()` records.
 */
export const hasSubagentDelivered = (): boolean => has('subagent.delivered')

/**
 * The gateway sends `session.naming_ended`, so a quiet ending settles as fast
 * as a title does.
 *
 * Site: the 12s naming backstop in src/state/session/runtime.ts. The timer arms
 * for every gateway today and must go on doing so -- it covers a connection
 * that drops mid-turn as well as a gateway too old to send the event, and only
 * the first half of that is a version question -- so nothing consults this
 * yet. Narrowing the timer is a behaviour change, not a cleanup.
 */
export const hasNamingEnded = (): boolean => has('session.naming_ended')

/**
 * A `turn.send` answer carries the `naming` verdict at all. `=== false` is the
 * verdict and stays at the site: a gateway too old to carry the field says
 * nothing, and reading that as "declined" tears down a placeholder while a
 * title really is on its way. Sites: `dispatchSend` and the draft path of
 * `send` in src/state/session/runtime.ts.
 */
export const hasNamingFlag = (answer: unknown): boolean => field(answer, 'naming') !== undefined

/**
 * A `session.delete` answer carries `still_on_disk` at all. Whether it says
 * the file survived stays at the site, for the same reason as `naming`:
 * "nothing at all" is not "nothing was there", and reading it as the second
 * drops a row whose file may still exist. Sites: `removeSession` and
 * `deleteAllSessions` in src/features/rail/wire.ts, which must not disagree
 * about one answer.
 */
export const hasStillOnDisk = (answer: unknown): boolean => field(answer, 'still_on_disk') !== undefined

/**
 * A `system.version` answer says a newer build exists. Absent until the
 * gateway carries the field, and the notice row simply stays hidden -- an
 * older gateway degrades to no notice rather than to a broken one. Sites: the
 * boot check and its unawaited re-check in src/app/boot.ts, and the
 * settings page's own check button (src/features/settings/wire.ts).
 */
export const hasUpdateFlag = (version: unknown): boolean => !!field(version, 'update_available')

/**
 * The gateway has the `browser.frame` surface.
 *
 * Site: src/app/install.ts registers BOTH frame paths -- the
 * binary `RVF1` sink and the base64 `browser.frame` notify an older gateway
 * pushes instead -- because a page cannot know which one it will be sent until
 * a frame arrives. So the registration is unconditional today and nothing
 * consults this yet.
 */
export const hasBinaryFrames = (): boolean => has('browser.frame')

/**
 * A `subagents.list` row carries `building`. Always false from a current
 * gateway (the fork-era venv build is gone); carried for an older one, where
 * the row was the only place the page learned a build was in flight. Site:
 * `extAgentRowOf` in src/features/extAgents/source.ts.
 */
export const hasBuildFlag = (row: unknown): boolean => !!field(row, 'building')

/**
 * A `subagents.instance.history` answer carries its turns. An older gateway
 * answers with nothing at all, which is why `InstanceChat.turns` is optional.
 * Site: `toInstanceCtx` in src/features/subagents/history.ts.
 */
export function hasInstanceTurns<T>(turns: T[] | null | undefined): turns is T[] {
  return !!turns
}

/**
 * The gateway speaks `channels.*`. Site: the QR read in
 * src/features/connections/source.ts, which answers null when it does not, and
 * the island shows the same waiting frame the old panel kept.
 */
export const servesChannels = (): boolean => has('channels')
