// SPDX-License-Identifier: MIT
// Copyright (c) 2026 EverMind.
// See NOTICES.md.
//
// Keeping the instance on screen up to date while it works.
//
// Its own hook rather than two effects inside `useMainApp` so that it can be
// mounted on its own in a test. This is the half of the live view that no unit
// test could reach while it lived there -- the reader and the folding were
// covered, and whether anything ever *called* them was not.

import { useCallback, useEffect, useRef, useState } from 'react'

import type { DirectTargetRef } from './directChatStore.js'

import { DIRECT_FOLLOW_MAX_UNANSWERED_READS, DIRECT_STEP_POLL_MS } from '../config/limits.js'
import { directKey } from './directChatStore.js'
import { fetchDirectHistory } from './directChatSync.js'

/** Structurally `GatewayRpc`, restated so a test can pass a plain function. */
type Rpc = <T extends object>(
  method: string,
  params?: Record<string, unknown>,
  opts?: { quiet?: boolean }
) => Promise<null | T>

/**
 * Re-read the instance on screen while it has a turn in flight.
 *
 * The steps and the text of a running turn live only in the activity the runtime
 * is collecting -- nothing of them reaches disk until the turn lands -- and the
 * event stream tags an instance on the four events of a *direct* turn, so a
 * `spawn` or a DAG node reaches this view through no other route.
 *
 * Polled rather than pushed on purpose: the snapshot is folded by the same code
 * that folds the settled record, which is what keeps a turn from re-rendering
 * into a different shape the moment it finishes.
 *
 * Only the view on screen is read. A turn the user is not looking at is caught
 * by the settled read when it ends.
 *
 * Returns the sink for a read the caller makes on its own -- the one a view makes
 * on arrival. A read that finds the turn running there means the run outlived
 * the registry row the view reads as `working` from, so the return value must be
 * handed back here; otherwise the pane would paint one snapshot and stop, and
 * an answer that lands later would never reach it. A read that never happened --
 * no session, or the enter guard skipping a transcript that already holds rows --
 * carries no such news and arms nothing.
 */
export const useDirectStepPoll = (
  rpc: Rpc,
  getSessionKey: () => null | string,
  target: DirectTargetRef | null,
  working: boolean
): ((hasLive: boolean | null | undefined) => void) => {
  const viewKey = target === null ? '' : directKey(target.agent, target.handle)
  // `target` is the dependency rather than its key: the store hands out the same
  // object until the view actually changes, so this arms the interval once per
  // view. Keying on a value rebuilt each render would clear and recreate the
  // interval every time and it would never reach a tick.
  //
  // Per view, so switching between two instances cannot make one's transition
  // look like the other's.
  const wasWorking = useRef<Map<string, boolean>>(new Map())
  // A settled read can still find the turn running: the addressed instance may
  // leave the registry before its run ends, so the view stops reading as
  // working while the run is still live. Follow that read until one reports no
  // running turn left; that read is when the record holds the whole turn.
  const [follow, setFollow] = useState<{ key: string; live: boolean } | null>(null)
  const following = follow !== null && follow.key === viewKey && follow.live
  // Read by the end-of-turn effect, which must not spend a settled read the
  // armed continuation is already making.
  const followingRef = useRef(following)
  followingRef.current = following

  // What a read the caller made says about the continuation. Decided here so
  // every read site agrees: one that still carries the running turn keeps the
  // poll alive even though the view no longer reads as working, and one that
  // could not answer arms the same continuation -- an entry read is the only
  // one an idle view gets, so a dropped call there is not the turn ending.
  // `false` (no running turn) and `undefined` (no read happened: no session, or
  // the enter guard skipped a transcript that already holds rows) both leave it
  // alone, and the end-of-turn read below is the one that owns clearing it.
  const noteHistoryRead = useCallback(
    (hasLive: boolean | null | undefined) => {
      if (hasLive === true || hasLive === null) {
        setFollow({ key: viewKey, live: true })
      }
    },
    [viewKey]
  )

  // A continuation belongs to the instance it was read for.
  useEffect(() => {
    setFollow(null)
  }, [viewKey])

  useEffect(() => {
    if ((!working && !following) || target === null) {
      return
    }

    let cancelled = false
    let stopped = false
    // Consecutive reads that could not answer, reset by any answer. A dropped
    // call is not the turn ending; a record that never answers again is not a
    // turn either, and polling it forever keeps a pane on a snapshot nothing
    // will replace.
    let unanswered = 0
    // The continuation's own settled read, counted apart from the live reads
    // above: between two of them sits a live read that answered, and the reset
    // that read earns would otherwise let an alternating transport retry for
    // ever. Bounded by the same limit.
    let unansweredSettles = 0

    // `fromLanding` is true when a read has already reported no running turn:
    // that read is the one that owns the end of the turn, so this settled read
    // failing cannot be read as the end of anything. Called after the cap
    // instead, no read has answered, and the last one failing ends the follow.
    const settle = async (fromLanding: boolean) => {
      stopped = true
      const stillLive = await fetchDirectHistory(rpc, getSessionKey(), target, 'settled')

      if (cancelled) {
        return
      }

      // A settled read that answers and still reports a running turn is not a
      // dead record: keep the continuation armed and reset the counts that would
      // otherwise stop it.
      if (stillLive === true) {
        unanswered = 0
        unansweredSettles = 0
        stopped = false
        return
      }

      // An unanswerable settled read right after the landing read kept the turn
      // on screen and nothing else can replace it: keep following so the next
      // read that reports no running turn lands the turn. The count stops a
      // record that never answers again.
      if (stillLive === null && fromLanding && unansweredSettles < DIRECT_FOLLOW_MAX_UNANSWERED_READS) {
        unansweredSettles += 1
        stopped = false
        return
      }

      setFollow(null)
    }

    const read = async () => {
      // Checked before the call as well as after it: a tick that lands between
      // a stop and the effect's cleanup must not spend a read the continuation
      // has already finished with.
      if (cancelled || stopped) {
        return
      }

      const hasLive = await fetchDirectHistory(rpc, getSessionKey(), target, 'live')

      if (cancelled || stopped) {
        return
      }

      // A live read is never skipped by the enter guard, so no attempt behind
      // it means there is no session: nothing to read now or on a later tick.
      if (hasLive === undefined) {
        stopped = true
        setFollow(null)
        return
      }

      if (hasLive === null) {
        unanswered += 1

        // While the view still reads as working this is the live read of a turn
        // the view knows about, and a transport that keeps failing is worth
        // retrying until the turn itself ends.
        if (working || unanswered < DIRECT_FOLLOW_MAX_UNANSWERED_READS) {
          return
        }

        await settle(false)
        return
      }

      unanswered = 0

      // A `false` while the view still reads as working is the ordinary
      // end-of-turn path below; the settled read owed by this continuation is
      // only for when nothing else remains to replace the last live snapshot.
      if (hasLive || working || !following) {
        return
      }

      await settle(true)
    }

    // At once as well as on the interval: a view switched into mid-turn would
    // otherwise show nothing until the first tick.
    void read()

    const id = setInterval(() => {
      void read()
    }, DIRECT_STEP_POLL_MS)

    return () => {
      cancelled = true
      clearInterval(id)
    }
  }, [following, getSessionKey, rpc, target, working])

  useEffect(() => {
    const was = wasWorking.current.get(viewKey) ?? false
    wasWorking.current.set(viewKey, working)

    // One read after the work stops. The poll is gone by then, and for a spawn
    // or a DAG node there is no `message.complete` addressed to this instance
    // either -- so without this the last thing on screen stays the final live
    // snapshot, whose rows the record has since replaced.
    //
    // While the continuation is armed it already owns the landing: its settled
    // read is the one that replaces the transcript, and this one would ask the
    // same question again.
    if (target === null || !was || working || followingRef.current) {
      return
    }

    let cancelled = false

    void fetchDirectHistory(rpc, getSessionKey(), target, 'settled').then(hasLive => {
      if (cancelled) {
        return
      }

      // The run outlived the registry row: keep reading until it lands.
      if (hasLive === true) {
        setFollow({ key: viewKey, live: true })
        return
      }

      // A read that could not answer is the last one this pane will get: the
      // poll stopped with the work, and neither a spawn nor a DAG node brings a
      // `message.complete` addressed here. Ending on it left the last live
      // snapshot on screen for good, so it arms the continuation instead --
      // which reads again, lands the turn when a read answers, and stops after
      // its bound when the record never answers.
      if (hasLive === null) {
        setFollow({ key: viewKey, live: true })
        return
      }

      setFollow(null)
    })

    return () => {
      cancelled = true
    }
  }, [getSessionKey, rpc, target, viewKey, working])

  return noteHistoryRead
}
