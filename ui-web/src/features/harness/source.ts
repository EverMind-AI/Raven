/* Typed gateway operations used by the workbench. */
import { setLinkedRun } from '../../lib/harnessRecovery'
import { gateway } from '../../rpc/gateway'

import type { HarnessRunControlParams, HarnessStartResult } from '../../rpc/generated'
import type { HarnessStartParams } from './types'

export const history = () => gateway().call('harness.list', {})
export const downloadDataset = (id: string) => gateway().call('harness.dataset.download', { id })
export const generate = (params: HarnessStartParams) => gateway().call('harness.start', params)
export const installAgent = (id: string) => gateway().call('harness.install', { id })
export const tryPackage = (id: string) => gateway().call('harness.try', { id })

export async function uploadDataset(files: File[]): Promise<string[]> {
  const paths: string[] = []
  for (const file of files) {
    const encoded = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result).slice(String(reader.result).indexOf(',') + 1))
      reader.onerror = () => reject(new Error(file.name))
      reader.readAsDataURL(file)
    })
    const upload = await gateway().call('fs.upload', { name: file.name, content_b64: encoded })
    paths.push(upload.path)
  }
  return paths
}

export const readCoach = (id: string) => gateway().call('harness.coach.read', { id })

export async function openRunChat(job: string | HarnessStartResult) {
  const id = typeof job === 'string' ? job : job.id
  setLinkedRun(id)
  const row = (typeof job !== 'string' && job.chat) || await gateway().call('harness.chat.open', { id })
  const rail = await import('../rail/store')
  const source = rail.source()
  const { rows } = source.snapshot()
  if (!rows.some(r => r.id === row.id)) source.replace([{ ...row, persisted: true }, ...rows])
  rail.draw()
  await rail.openSession(row)
  setLinkedRun(null)
}

export const inspectRun = (id: string) => gateway().call('harness.run.inspect', { id })
export const controlRun = (id: string, action: HarnessRunControlParams['action']) =>
  gateway().call('harness.run.control', { id, action })
export const forkRun = (id: string, round_index: number, max_rounds: number, optimization_goal: string) =>
  gateway().call('harness.run.fork', { id, round_index, max_rounds, optimization_goal })

export const changeGoal = (id: string, text: string, expected_round: number) =>
  gateway().call('harness.coach.send', { id, kind: 'goal', text, expected_round, request_id: crypto.randomUUID() })

export const startSample = (id: string, round_index: number, task: string, files: string[], compare: boolean, request_id: string) =>
  gateway().call('harness.sample.start', { id, round_index, task, files, compare, request_id })

export const previewGoal = (model: string, task: string, goal: string, files: string[]) =>
  gateway().call('harness.goal.preview', { model, task, goal, files })
