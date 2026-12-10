import type { HarnessRun } from './types'

const terminal = new Set(['done', 'failed', 'paused', 'stopped'])

export const statusKey = (run: HarnessRun) => run.error === 'Stopped at user request' ? 'stopped'
  : run.phase === 'done' && run.error && run.progress?.stage === 'trying' ? 'replay_failed' : run.phase

export const isRunning = (run: HarnessRun) => !terminal.has(run.phase) && statusKey(run) !== 'stopped'

export function lastWorkingStage(run: HarnessRun) {
  const saved = run.progress?.stage
  if (saved && !terminal.has(saved)) return saved
  return run.timeline?.slice().reverse().find(event => !terminal.has(event.phase))?.phase
}
