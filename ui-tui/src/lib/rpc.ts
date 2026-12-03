import type { CommandDispatchResponse } from '../gatewayTypes.js'

export type RpcResult = Record<string, unknown>

export const asRpcResult = <T extends object = RpcResult>(value: unknown): T | null =>
  !value || typeof value !== 'object' || Array.isArray(value) ? null : (value as T)

export const asCommandDispatch = (value: unknown): CommandDispatchResponse | null => {
  const o = asRpcResult(value)

  if (!o || typeof o.type !== 'string') {
    return null
  }

  const t = o.type

  if (t === 'exec' || t === 'plugin') {
    return { type: t, output: typeof o.output === 'string' ? o.output : undefined }
  }

  if (t === 'alias' && typeof o.target === 'string') {
    return { type: 'alias', target: o.target }
  }

  if (t === 'skill' && typeof o.name === 'string') {
    return { type: 'skill', name: o.name, message: typeof o.message === 'string' ? o.message : undefined }
  }

  if (t === 'send' && typeof o.message === 'string') {
    return {
      type: 'send',
      message: o.message,
      notice: typeof o.notice === 'string' ? o.notice : undefined
    }
  }

  return null
}

const textOf = (data: unknown, key: string): string => {
  if (typeof data !== 'object' || data === null) {
    return ''
  }
  const value = (data as Record<string, unknown>)[key]

  return typeof value === 'string' ? value.trim() : ''
}

/**
 * What a failed call reads as on this screen.
 *
 * A frame carries three things, and only two of them belong to a reader here:
 * `data.detail` is the sentence the failure happened in, and `data.hint` is
 * what the runtime says the reader can do about it, worded for this screen.
 * `data.remedy` is left out on purpose -- it names a terminal command, and
 * nobody in this screen can run one.
 *
 * The frame's own message is a machine code (`[rpc -32008] model_not_available`),
 * so it is the last resort and never the first thing read.
 */
export const rpcErrorMessage = (err: unknown): string => {
  const data = err instanceof Error ? (err as { data?: unknown }).data : undefined
  const detail = textOf(data, 'detail')
  const hint = textOf(data, 'hint')
  const base =
    detail ||
    (err instanceof Error && err.message
      ? err.message
      : typeof err === 'string' && err.trim()
        ? err
        : '')

  if (!base) {
    return 'request failed'
  }

  if (!hint || hint === base) {
    return base
  }

  return `${base}${/[.!?]$/.test(base) ? ' ' : '. '}${hint}`
}
