/* The offline library: one wire answer per method the page asks for.
 *
 * This is what `?stub=1` and a page opened from disk run on. It replaced a
 * second data layer -- twenty fixture sources on the seam, each in its
 * island's own shape -- with responses in the contract's shape behind the one
 * transport, so the offline page and the
 * live page are the same program with a different socket. A field the contract
 * requires and a fixture omits is a compile error here, and a page that draws
 * the wrong thing offline is drawing the wrong thing live.
 *
 * That first claim was false for seven of these responders, which built their
 * answers behind an `as` -- and an assertion switches off the whole check, not
 * the one field it was reached for. They are annotated now, and what an
 * offline answer is held to is `Wire<ResultOf<M>>` (../fixtureTransport.ts):
 * the contract exactly, but with the nulls a gateway really sends where the
 * contract leaves a field optional. The two halves of "optional" that tsc
 * cannot see -- a field the contract declares and nothing here ever sends --
 * are pinned in scripts/gates/fixture-shape.test.mjs.
 *
 * Every time value comes from the injected clock, so two passes over the
 * library answer byte-identically
 * (ui-web/scripts/gates/fixture-now.test.mjs), and the scripted conversations
 * push their frames on the injected timer.
 */

import { createAgentPlugins } from './agentPlugins'
import { createBrowser } from './browser'
import { createBugReport } from './bugreport'
import { createChannels } from './channels'
import { createCron } from './cron'
import { createDeck } from './deck'
import { createExt } from './ext'
import { createFs } from './fs'
import { createHistory } from './history'
import { createImport } from './import'
import { createImported } from './imported'
import { createKnowledge } from './knowledge'
import { createMachines } from './machines'
import { createMemory } from './memory'
import { createModel } from './model'
import { createPlughub } from './plughub'
import { createSessions } from './sessions'
import { createSettings } from './settings'
import { createSkillhub } from './skillhub'
import { createSubagents } from './subagents'
import { createTasks } from './tasks'
import { createTrajectory } from './trajectory'
import { RUNS, createTurn } from './turn'

import type { FixtureEnv, Fixtures } from '../fixtureTransport'

/* Built in dependency order, and only the cross-domain reads are handed over:
   the two hubs and the settings answer share the inventory `ext.list` holds,
   and the turn needs to know which script a conversation is running. */
export function demoFixtures(env: FixtureEnv): Fixtures {
  const ext = createExt(env)
  /* The turn and the session list each need the other -- a resume reads the
     script, a send records which one is playing -- so the turn is reached
     through a getter rather than by construction order. */
  let turn: ReturnType<typeof createTurn> | null = null
  const sessions = createSessions(env, () => turn!)
  turn = createTurn(env, {
    runOf: (id) => {
      const key = sessions.runOf(id)
      return (key ? RUNS[key] : null) ?? null
    },
    setRun: (id, key) => sessions.setRun(id, key),
    finished: (id, preview) => sessions.setPreview(id, preview),
  }, ext.websearchOn)

  const offlineRun = { id: 'offline', chat: { id: 'tui:harness-offline', title: 'Coach' } }
  const physics = { id: 'science_physics', filename: 'multiple_choice.csv', bytes: 43173, development: 14, heldout: 21, ready: false }
  return {
    'harness.list': () => ({
      setup: 'Open the live gateway to generate a harness.', models: [], runs: [],
      available: { train: 0, dev: 0 }, catalog: [{ ...physics }],
    }),
    'harness.dataset.download': () => {
      physics.ready = true
      return { ...physics }
    },
    'harness.install': () => ({ name: 'Rook-offline' }),
    'harness.run.inspect': () => ({
      rounds: [], samples: [], command: 'after_round', stop_after: 1,
      eta: { low: 10, high: 30, basis: 'offline' },
      batch: { name: 'baseline', completed: 1, total: 3, round: 1, updated: 1 },
    }),
    'harness.run.control': p => ({ id: p.id }),
    'harness.goal.preview': p => ({ goal: p.goal || p.task }),
    'harness.sample.start': () => ({ id: 'offline' }),
    'harness.run.fork': () => offlineRun,
    'harness.chat.open': p => ({ id: 'tui:harness-' + p.id, title: 'Coach' }),
    'harness.coach.read': () => ({ messages: [], next_round: 2 }),
    'harness.coach.send': () => ({ messages: [], next_round: 2 }),
    'harness.start': () => offlineRun,
    'harness.try': () => ({ id: 'offline' }),
    ...createSettings(env, ext).fixtures,
    ...createModel(env).fixtures,
    ...sessions.fixtures,
    ...turn.fixtures,
    ...createCron(env).fixtures,
    ...createChannels(env).fixtures,
    ...ext.fixtures,
    ...createSkillhub(env, ext).fixtures,
    ...createPlughub(env, ext).fixtures,
    ...createAgentPlugins().fixtures,
    ...createSubagents(env).fixtures,
    ...createMachines(env).fixtures,
    ...createTasks(env).fixtures,
    ...createMemory(env).fixtures,
    ...createFs(env).fixtures,
    ...createHistory().fixtures,
    ...createDeck(env).fixtures,
    ...createImport(env).fixtures,
    ...createImported(env, sessions).fixtures,
    ...createBrowser(env).fixtures,
    ...createKnowledge(env).fixtures,
    ...createTrajectory(env).fixtures,
    ...createBugReport(env).fixtures,
  }
}

export { deskDemoOverrides } from './subagents'
export { onboardDemoOverrides } from './model'
