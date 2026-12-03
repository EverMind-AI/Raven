import { describe, expect, it } from 'vitest'

import { asRpcResult, rpcErrorMessage } from '../lib/rpc.js'
import { RpcError } from '../rpc/errors.js'

describe('asRpcResult', () => {
  it('keeps plain object payloads', () => {
    expect(asRpcResult({ ok: true, value: 'x' })).toEqual({ ok: true, value: 'x' })
  })

  it('rejects missing or non-object payloads', () => {
    expect(asRpcResult(undefined)).toBeNull()
    expect(asRpcResult(null)).toBeNull()
    expect(asRpcResult('oops')).toBeNull()
    expect(asRpcResult(['bad'])).toBeNull()
  })
})

describe('rpcErrorMessage', () => {
  it('prefers Error messages', () => {
    expect(rpcErrorMessage(new Error('boom'))).toBe('boom')
  })

  it('prefers the sentence the server sent with the failure', () => {
    // A typed RPC error carries the reason in data.detail. The code and the
    // message say what kind of failure it was, not what went wrong.
    const err = Object.assign(new Error('[rpc -32011] config_validation_error'), {
      data: { detail: "skill 'canary' is on the operator blocklist (skillForge.blocklist) and cannot be installed." }
    })

    expect(rpcErrorMessage(err)).toBe(
      "skill 'canary' is on the operator blocklist (skillForge.blocklist) and cannot be installed."
    )
  })

  it('falls back for unknown errors', () => {
    expect(rpcErrorMessage('broken')).toBe('broken')
    expect(rpcErrorMessage({ code: 500 })).toBe('request failed')
  })

  it('reads the sentence the frame carries, not its code', () => {
    const err = new RpcError({
      code: -32008,
      message: 'model_not_available',
      data: { detail: 'vendor needs an API key' }
    })

    expect(rpcErrorMessage(err)).toBe('vendor needs an API key')
  })

  it('keeps the frame code when the frame carries no sentence', () => {
    const err = new RpcError({ code: -32008, message: 'model_not_available' })

    expect(rpcErrorMessage(err)).toBe('[rpc -32008] model_not_available')
  })

  it('adds the guidance the runtime sends and leaves the terminal remedy out', () => {
    const err = new RpcError({
      code: -32008,
      message: 'model_not_available',
      data: {
        detail: 'vendor needs an API key',
        remedy: 'Run: raven provider set <name> --api-key <key>',
        hint: 'Run /model to check the provider key (disconnect first if it is already saved).'
      }
    })

    expect(rpcErrorMessage(err)).toBe(
      'vendor needs an API key. Run /model to check the provider key (disconnect first if it is already saved).'
    )
    expect(rpcErrorMessage(err)).not.toContain('raven provider set')
  })

  it('does not fall back to the terminal remedy when the frame carries no hint', () => {
    const err = new RpcError({
      code: -32008,
      message: 'model_not_available',
      data: {
        detail: 'vendor needs an API key',
        remedy: 'Run: raven provider set <name> --api-key <key>'
      }
    })

    expect(rpcErrorMessage(err)).toBe('vendor needs an API key')
    expect(rpcErrorMessage(err)).not.toContain('raven provider set')
  })

  it('keeps one space when the sentence already ends in punctuation', () => {
    const err = new RpcError({
      code: -32008,
      message: 'model_not_available',
      data: {
        detail: 'vendor needs an API key.',
        hint: 'Run /model to check the provider key (disconnect first if it is already saved).'
      }
    })

    expect(rpcErrorMessage(err)).toBe(
      'vendor needs an API key. Run /model to check the provider key (disconnect first if it is already saved).'
    )
  })
})
