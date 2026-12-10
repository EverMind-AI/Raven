import type { HarnessStartParams } from './types'

export type Evaluation = NonNullable<HarnessStartParams['evaluation']>

export const defaultEvaluation: Evaluation = {
  concurrency: 3,
  task_timeout_s: 400,
  repair_targets_per_round: 3,
  retest_interval: 5,
  retest_trials: 3,
}

export const evaluationFields: { key: keyof Evaluation; max: number }[] = [
  { key: 'concurrency', max: 16 },
  { key: 'task_timeout_s', max: 3600 },
  { key: 'repair_targets_per_round', max: 8 },
  { key: 'retest_interval', max: 50 },
  { key: 'retest_trials', max: 10 },
]

export function retestRounds(rounds: number, interval: number): number[] {
  if (!Number.isInteger(rounds) || rounds < 1 || rounds > 50 || !Number.isInteger(interval) || interval < 1 || interval > 50) return []
  return Array.from({ length: rounds }, (_, i) => i + 1).filter(round => round % interval === 0 || round === rounds)
}
