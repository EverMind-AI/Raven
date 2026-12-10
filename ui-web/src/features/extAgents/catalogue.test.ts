/* The agent catalogue: what the page says about a row beyond the wire -- the
   one-liner, who makes it, where an absent one is installed from -- keyed by
   preset first and by name second, and the ownership rule that puts the
   wire's own flag ahead of both. */
import { beforeEach, describe, expect, it } from 'vitest'

import { setTranslator } from '../../i18n/t'
import { byOf, installOf, isOwnRow, shortOf, signInNoteOf } from './catalogue'

import type { ExtAgentRow } from './types'

function row(over: Partial<ExtAgentRow> = {}): ExtAgentRow {
  return {
    name: 'claude_code',
    preset: 'claude_code',
    kind: 'acp',
    configured: false,
    enabled: false,
    probe_status: 'ready',
    probe_detail: '',
    has_api_key: false,
    description: '',
    test_running: false,
    last_test_ok: null,
    last_test_at_ms: null,
    last_test_detail: '',
    ...over,
  }
}

beforeEach(() => {
  setTranslator((key) => key)
})

describe('the agent catalogue', () => {
  it('labels installed Rooks by origin even after a rename', () => {
    const r = row({ name: 'my inventory', preset: undefined, kind: 'cli', rook: true })
    expect(shortOf(r)).toBe('gui.harness.rook_origin')
    expect(byOf(r)).toBe('gui.harness.title')
    expect(shortOf({ ...r, name: 'appworld-example', rook: false })).toBe('')
  })

  it('answers a preset by its preset, whatever the row is called', () => {
    const r = row({ name: 'my coder', preset: 'claude_code' })
    expect(shortOf(r)).toBe('gui.agent.short_claude_code')
    expect(byOf(r)).toBe('Anthropic')
    expect(installOf(r).cmd).toContain('@anthropic-ai/claude-code')
    expect(isOwnRow(r)).toBe(false)
  })

  it("answers one of Raven's own by name, even when this install registered it as a config row", () => {
    const r = row({ name: 'Raven-Code', preset: undefined, kind: 'acp', configured: true, enabled: true })
    expect(isOwnRow(r)).toBe(true)
    expect(shortOf(r)).toBe('gui.agent.short_raven_code')
    expect(byOf(r)).toBe('gui.agent.by_raven')
    expect(installOf(r)).toEqual({ site: undefined, cmd: undefined })
  })

  it("trusts the wire's own flag for a Raven row this catalogue does not know", () => {
    /* A configured acp row whose handshake named Raven, renamed by its owner:
       the server says it is Raven's, and the page must not sort it with the
       third parties or word its unset model as the agent's own default. */
    const r = row({ name: 'my research helper', preset: undefined, kind: 'acp', own: true, configured: true })
    expect(isOwnRow(r)).toBe(true)
    expect(byOf(r)).toBe('gui.agent.by_raven')
    expect(shortOf(r)).toBe('')
  })

  it('translates a vendor whose name is in the catalogue and prints an ASCII brand verbatim', () => {
    expect(byOf(row({ preset: 'qwen_code' }))).toBe('gui.agent.by_qwen_code')
    expect(byOf(row({ preset: 'grok' }))).toBe('xAI')
  })

  it("credits a Mirasim row to its agent's maker and sends an absent one to Mirasim", () => {
    const r = row({ name: 'Claude Code-Mirasim', preset: 'mirasim_claude' })
    expect(shortOf(r)).toBe('gui.agent.short_mirasim')
    expect(byOf(r)).toBe('Anthropic')
    expect(installOf(r)).toEqual({ site: 'mirasim.ai/download', cmd: undefined })
    expect(byOf(row({ name: 'DSH-Mirasim', preset: 'mirasim_dsh' }))).toBe('DeepSeek')
  })

  it('credits DSH to DeepSeek, who publish it, on its own row and through Mirasim alike', () => {
    expect(byOf(row({ name: 'DSH', preset: 'dsh' }))).toBe('DeepSeek')
    expect(byOf(row({ name: 'DSH-Mirasim', preset: 'mirasim_dsh' }))).toBe(byOf(row({ name: 'DSH', preset: 'dsh' })))
  })

  it('tells a desktop-app reader that the CLI is a separate install', () => {
    const r = row({ preset: 'minimax_code' })
    expect(installOf(r).note).toBe('gui.agent.minimax_cli_note')
    expect(signInNoteOf(r)).toBe('gui.agent.minimax_sign_in_note')
  })

  it('says nothing about a row nobody catalogued', () => {
    const r = row({ name: 'my-agent', preset: undefined })
    expect(shortOf(r)).toBe('')
    expect(byOf(r)).toBe('')
    expect(installOf(r)).toEqual({})
    expect(isOwnRow(r)).toBe(false)
  })

  it('knows the built-in row is Raven whatever the wire calls it', () => {
    const r = row({ name: 'raven', preset: undefined, kind: 'builtin', builtin: true })
    expect(isOwnRow(r)).toBe(true)
    expect(shortOf(r)).toBe('gui.agent.short_raven')
    expect(byOf(r)).toBe('gui.agent.by_raven')
    expect(installOf(r)).toEqual({ site: undefined, cmd: undefined })
  })
})
