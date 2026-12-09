/* Typed gateway operations used by the workbench. */
import { gateway } from '../../rpc/gateway'
import type { HarnessStartParams } from './types'

export const history = () => gateway().call('harness.list', {})
export const generate = (params: HarnessStartParams) => gateway().call('harness.start', params)
export const tryPackage = (id: string) => gateway().call('harness.try', { id })
