// SPDX-License-Identifier: MIT
// Portions Copyright (c) 2025 Nous Research (hermes-agent, MIT).
// Modifications Copyright (c) 2026 EverMind.
// See NOTICES.md and LICENSES/MIT-hermes-agent.txt.

import { beforeEach, describe, expect, it, vi } from 'vitest'

import { createSlashHandler } from '../app/createSlashHandler.js'
import { directKey, enterDirect, getDirectTranscript, resetDirectChat } from '../app/directChatStore.js'
import { getOverlayState, resetOverlayState } from '../app/overlayStore.js'
import { getUiState, patchUiState, resetUiState } from '../app/uiStore.js'

describe('createSlashHandler', () => {
  beforeEach(() => {
    resetOverlayState()
    resetUiState()
    resetDirectChat()
  })

  it('delivers a slow reply to the chat it was typed in, not the one on screen', async () => {
    // The dispatcher captures the direct-chat target once, beside `sid`. An
    // RPC-backed command answers long after it was typed, and the user is free
    // to walk to another instance meanwhile -- routing on the live store then
    // files an answer that names h1 under h2, and leaves h1 on a bare echo.
    patchUiState({ sid: 'sid-abc' })

    let settle: (r: unknown) => void = () => {}
    const rpc = vi.fn(() => new Promise(res => (settle = res)))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    enterDirect('Researcher', 'h1')
    expect(createSlashHandler(ctx)('/mode deep')).toBe(true)

    enterDirect('Researcher', 'h2')
    settle({ availableModes: [{ id: 'deep' }], mode: 'deep' })

    await vi.waitFor(() => {
      expect(getDirectTranscript(directKey('Researcher', 'h1')).length).toBeGreaterThan(0)
    })
    expect(
      getDirectTranscript(directKey('Researcher', 'h1'))
        .map(m => m.text)
        .join('\n')
    ).toContain('Researcher/h1 is now on deep')
    expect(getDirectTranscript(directKey('Researcher', 'h2'))).toEqual([])
    expect(ctx.transcript.sys).not.toHaveBeenCalled()
  })

  it('opens the resume picker locally', () => {
    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/resume')).toBe(true)
    expect(getOverlayState().picker).toBe(true)
  })

  it('handles /redraw locally without slash worker fallback', () => {
    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/redraw')).toBe(true)
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
    expect(ctx.transcript.sys).toHaveBeenCalledWith('ui redrawn')
  })

  it('exits locally for /quit', () => {
    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/quit')).toBe(true)
    expect(ctx.session.die).toHaveBeenCalledTimes(1)
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
  })

  it('routes /status to live session.status instead of slash worker', async () => {
    patchUiState({ sid: 'sid-abc' })
    const rpc = vi.fn(() => Promise.resolve({ output: 'Raven TUI Status' }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/status')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('session.status', { session_id: 'sid-abc' }, { quiet: true })
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
    await vi.waitFor(() => {
      expect(ctx.transcript.page).toHaveBeenCalledWith('Raven TUI Status', 'Status')
    })
  })

  it('refuses a model id with no provider, and says how to name one', async () => {
    // An id alone does not name a credential: `openrouter` serving
    // `anthropic/claude-haiku-4-5` and `anthropic` serving `claude-haiku-4-5`
    // are both real and cost different money. Guessing is what this removes.
    patchUiState({ sid: 'sid-abc' })

    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/model x-model')).toBe(true)
    expect(ctx.gateway.rpc).not.toHaveBeenCalled()
    expect(ctx.transcript.sys).toHaveBeenCalledWith(
      '/model needs a provider. Run /model to pick one, or: /model <provider> x-model'
    )
  })

  it('refuses a prefixed id too: a prefix is routing syntax, not a credential', async () => {
    patchUiState({ sid: 'sid-abc' })

    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/model openrouter/anthropic/claude-opus-4-5')).toBe(true)
    expect(ctx.gateway.rpc).not.toHaveBeenCalled()
  })

  it('takes the two-word form as provider then model', async () => {
    patchUiState({ sid: 'sid-abc' })

    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() => Promise.resolve({ applied: true, previous: null, value: 'x-model' }))
      }
    })

    expect(createSlashHandler(ctx)('/model openrouter x-model')).toBe(true)
    expect(ctx.gateway.rpc).toHaveBeenCalledWith('config.set', {
      key: 'model',
      provider: 'openrouter',
      session_id: 'sid-abc',
      scope: 'session',
      value: 'x-model'
    })
  })

  it('applies the same rule to --default', async () => {
    patchUiState({ sid: 'sid-abc' })

    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/model some-model --default')).toBe(true)
    expect(ctx.gateway.rpc).not.toHaveBeenCalled()
    // Both spellings keep the flag: this assertion used to pin the version that
    // dropped it, so following our own advice quietly downgraded the scope.
    expect(ctx.transcript.sys).toHaveBeenCalledWith(
      '/model needs a provider. Run /model --default to pick one, or: /model <provider> some-model --default'
    )
  })

  it('sends scope default and leaves the status bar alone when the session kept its own model', async () => {
    patchUiState({ sid: 'sid-abc', info: { model: 'session-model', skills: {}, tools: {} } })

    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() =>
          Promise.resolve({
            applied: true,
            previous: null,
            value: 'new-default',
            scope: 'default',
            applies_to_session: false
          })
        )
      }
    })

    expect(createSlashHandler(ctx)('/model openrouter new-default --default')).toBe(true)
    expect(ctx.gateway.rpc).toHaveBeenCalledWith('config.set', {
      key: 'model',
      provider: 'openrouter',
      session_id: 'sid-abc',
      scope: 'default',
      value: 'new-default'
    })
    await Promise.resolve()
    await Promise.resolve()
    // This conversation chose its own model, so painting the new default into
    // the status bar would show a model it is not on.
    expect(getUiState().info?.model).toBe('session-model')
  })

  it('updates the status bar for /model --default when the session was following the default', async () => {
    // The common case: a fresh conversation that never switched reads the
    // default, so a default-scoped switch moves it immediately. Leaving the bar
    // alone here showed the old model for the life of the session, because the
    // bar is only refreshed on session.create / session.resume.
    patchUiState({ sid: 'sid-abc', info: { model: 'old-default', skills: {}, tools: {} } })

    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() =>
          Promise.resolve({
            applied: true,
            previous: null,
            value: 'new-default',
            scope: 'default',
            applies_to_session: true
          })
        )
      }
    })

    expect(createSlashHandler(ctx)('/model openrouter new-default --default')).toBe(true)
    await Promise.resolve()
    await Promise.resolve()
    expect(getUiState().info?.model).toBe('new-default')
  })

  it('reports an unapplied switch as an error and leaves the status bar alone', async () => {
    patchUiState({ sid: 'sid-abc', info: { model: 'session-model', skills: {}, tools: {} } })

    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() => Promise.resolve({ applied: false, previous: null, value: 'x-model' }))
      }
    })

    expect(createSlashHandler(ctx)('/model openrouter x-model')).toBe(true)
    await Promise.resolve()
    await Promise.resolve()
    expect(ctx.transcript.sys).toHaveBeenCalledWith('error: model switch was not applied: x-model')
    expect(getUiState().info?.model).toBe('session-model')
  })

  it('strips --default from any position and opens the picker when nothing is left', async () => {
    patchUiState({ sid: 'sid-abc' })

    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() => Promise.resolve({ applied: true, previous: null, value: 'leading' }))
      }
    })

    expect(createSlashHandler(ctx)('/model --default openrouter leading')).toBe(true)
    expect(ctx.gateway.rpc).toHaveBeenCalledWith(
      'config.set',
      expect.objectContaining({ value: 'leading', scope: 'default' })
    )

    const picker = buildCtx({ gateway: { ...buildGateway(), rpc: vi.fn() } })
    expect(createSlashHandler(picker)('/model --default')).toBe(true)
    expect(picker.gateway.rpc).not.toHaveBeenCalled()
  })

  it('carries --default into the picker it opens', () => {
    // Dropped here, the picker's selection was a session-scoped switch while
    // looking like it had changed the default. `useMainApp.onModelSelect` reads
    // this value back to append the flag.
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc: vi.fn() } })

    expect(createSlashHandler(ctx)('/model --default')).toBe(true)
    expect(getOverlayState().modelPicker).toBe('default')

    resetOverlayState()
    expect(createSlashHandler(ctx)('/model')).toBe(true)
    expect(getOverlayState().modelPicker).toBe(true)
  })

  it('keeps --default in the refusal it tells the user to follow', () => {
    // The refusal is advice, and advice that silently downgrades the scope is
    // worse than no advice: the user follows it and is told the switch worked.
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc: vi.fn() } })

    expect(createSlashHandler(ctx)('/model gpt-4.1 --default')).toBe(true)
    expect(ctx.gateway.rpc).not.toHaveBeenCalled()

    const said = (ctx.transcript.sys as ReturnType<typeof vi.fn>).mock.calls.at(-1)?.[0] as string
    expect(said).toContain('/model <provider> gpt-4.1 --default')

    const plain = buildCtx({ gateway: { ...buildGateway(), rpc: vi.fn() } })
    expect(createSlashHandler(plain)('/model gpt-4.1')).toBe(true)
    const plainSaid = (plain.transcript.sys as ReturnType<typeof vi.fn>).mock.calls.at(-1)?.[0] as string
    expect(plainSaid).not.toContain('--default')
  })

  it('parses a --provider suffix into a structured provider param', async () => {
    patchUiState({ sid: 'sid-abc' })

    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() => Promise.resolve({ applied: true, previous: null, value: 'claude-sonnet-4.6' }))
      }
    })

    expect(createSlashHandler(ctx)('/model claude-sonnet-4.6 --provider openrouter')).toBe(true)
    expect(ctx.gateway.rpc).toHaveBeenCalledWith('config.set', {
      key: 'model',
      provider: 'openrouter',
      session_id: 'sid-abc',
      scope: 'session',
      value: 'claude-sonnet-4.6'
    })
  })

  it('applies /reasoning hide to the thinking section immediately', async () => {
    patchUiState({ sections: { thinking: 'expanded' }, showReasoning: true, sid: 'sid-abc' })

    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() => Promise.resolve({ value: 'hide' }))
      }
    })

    expect(createSlashHandler(ctx)('/reasoning hide')).toBe(true)

    await vi.waitFor(() => {
      expect(getUiState().showReasoning).toBe(false)
      expect(getUiState().sections.thinking).toBe('hidden')
    })
    expect(ctx.gateway.rpc).toHaveBeenCalledWith('config.set', {
      key: 'reasoning',
      session_id: 'sid-abc',
      value: 'hide'
    })
  })

  it('applies /reasoning show to the thinking section immediately', async () => {
    patchUiState({ sections: { thinking: 'hidden' }, showReasoning: false, sid: 'sid-abc' })

    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() => Promise.resolve({ value: 'show' }))
      }
    })

    expect(createSlashHandler(ctx)('/reasoning show')).toBe(true)

    await vi.waitFor(() => {
      expect(getUiState().showReasoning).toBe(true)
      expect(getUiState().sections.thinking).toBe('expanded')
    })
  })

  it('opens the skills hub locally for bare /skills', () => {
    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/skills')).toBe(true)
    expect(getOverlayState().skillsHub).toBe(true)
    expect(ctx.gateway.rpc).not.toHaveBeenCalled()
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
  })

  it('routes /skills install <name> to skills.manage without opening overlay', () => {
    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/skills install foo')).toBe(true)
    expect(getOverlayState().skillsHub).toBe(false)
    expect(ctx.gateway.rpc).toHaveBeenCalledWith('skills.manage', { action: 'install', query: 'foo' }, { quiet: true })
  })

  it('routes /skills inspect <name> to skills.manage', () => {
    const ctx = buildCtx()

    createSlashHandler(ctx)('/skills inspect my-skill')
    expect(ctx.gateway.rpc).toHaveBeenCalledWith('skills.manage', {
      action: 'inspect',
      query: 'my-skill'
    })
  })

  it('routes /skills search <query> to skills.manage', () => {
    const ctx = buildCtx()

    createSlashHandler(ctx)('/skills search vibe')
    expect(ctx.gateway.rpc).toHaveBeenCalledWith('skills.manage', {
      action: 'search',
      query: 'vibe'
    })
  })

  it('routes /skills browse [page] to skills.manage with a numeric page', () => {
    const ctx = buildCtx()

    createSlashHandler(ctx)('/skills browse 3')
    expect(ctx.gateway.rpc).toHaveBeenCalledWith('skills.manage', {
      action: 'browse',
      page: 3
    })
  })

  it('routes /skills list to skills.manage with the row opt-in', () => {
    const ctx = buildCtx()

    createSlashHandler(ctx)('/skills list')
    expect(ctx.gateway.rpc).toHaveBeenCalledWith('skills.manage', {
      action: 'list',
      include_rows: true
    })
  })

  it('renders blocked skill rows without hiding them in /skills list', async () => {
    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() =>
          Promise.resolve({
            skills: { workspace: ['active', 'paused'] },
            rows: {
              workspace: [
                { name: 'active', source: 'workspace', blocked: false },
                { name: 'paused', source: 'workspace', blocked: true }
              ]
            }
          })
        )
      }
    })

    createSlashHandler(ctx)('/skills list')

    await vi.waitFor(() => {
      expect(ctx.transcript.panel).toHaveBeenCalledWith('Skills', [
        { items: ['active', '[blocked] paused'], title: 'workspace' }
      ])
    })
  })

  it('keeps a source group named __proto__ in /skills list', async () => {
    // A nested skill's group is its first directory segment, and a directory
    // may legally be called `__proto__`. Reading the shared row map by plain
    // assignment drops that group, so its skills would never be listed.
    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() =>
          Promise.resolve({
            rows: { ['__proto__']: [{ blocked: false, name: 'nested', source: '__proto__' }] },
            skills: { ['__proto__']: ['nested'] }
          })
        )
      }
    })

    createSlashHandler(ctx)('/skills list')

    await vi.waitFor(() => {
      expect(ctx.transcript.panel).toHaveBeenCalledWith('Skills', [{ items: ['nested'], title: '__proto__' }])
    })
  })

  it('reads a bare-name skill list from an older server without inventing fields', async () => {
    // A server that predates the row shape sends the names alone. Read as a
    // row, every field of a bare name is undefined, and the panel draws
    // "undefined" for a skill that is really there.
    const ctx = buildCtx({
      gateway: {
        ...buildGateway(),
        rpc: vi.fn(() => Promise.resolve({ skills: { workspace: ['active', 'paused'] } }))
      }
    })

    createSlashHandler(ctx)('/skills list')

    await vi.waitFor(() => {
      expect(ctx.transcript.panel).toHaveBeenCalledWith('Skills', [{ items: ['active', 'paused'], title: 'workspace' }])
    })
  })

  it('delegates non-native /skills subcommands to slash.exec', () => {
    const ctx = buildCtx()

    createSlashHandler(ctx)('/skills check')
    expect(ctx.gateway.rpc).not.toHaveBeenCalled()
    expect(ctx.gateway.gw.request).toHaveBeenCalledWith('slash.exec', {
      command: 'skills check',
      session_id: null
    })
  })

  it('opens the subagents overlay with no argument', () => {
    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/subagents')).toBe(true)
    expect(getOverlayState().subagentsHub).toBe(true)
  })

  it('routes /subagents add <preset> [name] to subagents.add', () => {
    const rpc = vi.fn(() => Promise.resolve({ added: true, name: 'Builder' }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/subagents add opencode Builder')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('subagents.add', { preset: 'opencode', name: 'Builder' }, { quiet: true })
    expect(getOverlayState().subagentsHub).toBe(false)
  })

  it('routes /subagents on <name> to subagents.toggle', () => {
    const rpc = vi.fn(() => Promise.resolve({ enabled: true }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/subagents on Coder')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('subagents.toggle', { enabled: true, name: 'Coder' }, { quiet: true })
  })

  it('routes /subagents off <name> to subagents.toggle with enabled false', () => {
    const rpc = vi.fn(() => Promise.resolve({ enabled: false }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/subagents off Coder')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('subagents.toggle', { enabled: false, name: 'Coder' }, { quiet: true })
  })

  it('routes /subagents test <name> to subagents.test', () => {
    const rpc = vi.fn(() => Promise.resolve({ cancelled: false, detail: 'ok', elapsed_ms: 1, ok: true }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/subagents test Coder')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('subagents.test', { name: 'Coder', source: 'config' }, { quiet: true })
  })

  it('supports a multi-word agent name after on/off/test', () => {
    // Agent names may contain spaces ("General Agent"); only the first token is
    // the subcommand, the rest is the name.
    const rpc = vi.fn(() => Promise.resolve({ enabled: false }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/subagents off General Agent')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('subagents.toggle', { enabled: false, name: 'General Agent' }, { quiet: true })
  })

  it('matches the subcommand case-insensitively while leaving the name untouched', () => {
    const rpc = vi.fn(() => Promise.resolve({ added: true, name: 'opencode' }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/subagents ADD opencode')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('subagents.add', { preset: 'opencode' }, { quiet: true })
  })

  it('prints a usage line for an unrecognized subcommand without opening the overlay or calling the gateway', () => {
    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/subagents bogus')).toBe(true)
    expect(getOverlayState().subagentsHub).toBe(false)
    expect(ctx.gateway.rpc).not.toHaveBeenCalled()
    expect(ctx.transcript.sys).toHaveBeenCalledWith(
      'usage: /subagents [add <preset> [name] | on <name> | off <name> | test <name>]'
    )
  })

  it('passes /new <title> through to the session lifecycle', () => {
    const ctx = buildCtx()

    createSlashHandler(ctx)('/new sprint planning')
    getOverlayState().confirm?.onConfirm()

    expect(ctx.session.newSession).toHaveBeenCalledWith('New session started', 'sprint planning')
    expect(ctx.gateway.rpc).not.toHaveBeenCalled()
  })

  it('reloads skills in the live gateway and refreshes the catalog', async () => {
    const rpc = vi.fn((method: string) => {
      if (method === 'skills.reload') {
        return Promise.resolve({ output: '42 skill(s) available' })
      }

      if (method === 'commands.catalog') {
        return Promise.resolve({ canon: { '/new-skill': '/new-skill' }, pairs: [['/new-skill', 'demo']] })
      }

      return Promise.resolve({})
    })

    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    createSlashHandler(ctx)('/reload-skills')

    expect(rpc).toHaveBeenCalledWith('skills.reload', {})
    await vi.waitFor(() => {
      expect(ctx.transcript.page).toHaveBeenCalledWith('42 skill(s) available', 'Reload Skills')
      expect(ctx.local.setCatalog).toHaveBeenCalledWith(
        expect.objectContaining({ canon: { '/new-skill': '/new-skill' }, pairs: [['/new-skill', 'demo']] })
      )
    })
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
  })

  // /voice output and frontend binding state must both track the
  // gateway's fresh ``record_key`` on every response, or a config edit
  // shows the new shortcut in text while push-to-talk still fires the
  // old one until the next mtime poll (~5s).
  it('/voice status renders the gateway record_key and pushes it into frontend state', async () => {
    const rpc = vi.fn(() => Promise.resolve({ enabled: true, record_key: 'ctrl+space', tts: false }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/voice status')).toBe(true)
    await vi.waitFor(() => {
      expect(ctx.transcript.sys).toHaveBeenCalledWith('  Record key: Ctrl+Space')
    })
    expect(ctx.voice.setVoiceRecordKey).toHaveBeenCalledWith(
      expect.objectContaining({ ch: 'space', mod: 'ctrl', named: 'space' })
    )
  })

  it('/voice on renders the configured binding for the start/stop hint', async () => {
    const rpc = vi.fn(() => Promise.resolve({ enabled: true, record_key: 'alt+r', tts: false }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/voice on')).toBe(true)
    await vi.waitFor(() => {
      expect(ctx.transcript.sys).toHaveBeenCalledWith('Voice mode enabled')
      expect(ctx.transcript.sys).toHaveBeenCalledWith('  Alt+R to start/stop recording')
    })
    expect(ctx.voice.setVoiceRecordKey).toHaveBeenCalledWith(expect.objectContaining({ ch: 'r', mod: 'alt' }))
  })

  it('/voice falls back to Ctrl+B when the gateway response omits record_key', async () => {
    const rpc = vi.fn(() => Promise.resolve({ enabled: false, tts: false }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/voice status')).toBe(true)
    await vi.waitFor(() => {
      expect(ctx.transcript.sys).toHaveBeenCalledWith('  Record key: Ctrl+B')
    })
  })

  // A response missing ``record_key`` (e.g. the old tts branch, or any
  // future branch that forgets to include it) MUST NOT clobber the
  // user's cached binding back to Ctrl+B. The label still renders the
  // default for display; the frontend state keeps whatever was last
  // authoritatively set.
  it('/voice tts without record_key does not clobber cached frontend binding', async () => {
    const rpc = vi.fn(() => Promise.resolve({ enabled: true, tts: true }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/voice tts')).toBe(true)
    await vi.waitFor(() => {
      expect(ctx.transcript.sys).toHaveBeenCalledWith('Voice TTS enabled.')
    })
    expect(ctx.voice.setVoiceRecordKey).not.toHaveBeenCalled()
  })

  it('cycles details mode and persists it', async () => {
    const ctx = buildCtx()

    expect(getUiState().detailsMode).toBe('collapsed')
    expect(createSlashHandler(ctx)('/details toggle')).toBe(true)
    expect(getUiState().detailsMode).toBe('expanded')
    expect(getUiState().detailsModeCommandOverride).toBe(true)
    expect(getUiState().sections).toEqual({
      thinking: 'expanded',
      tools: 'expanded',
      subagents: 'expanded',
      activity: 'expanded'
    })
    expect(ctx.gateway.rpc).toHaveBeenCalledWith(
      'config.set',
      { key: 'details_mode', value: 'expanded' },
      { quiet: true }
    )
    expect(ctx.transcript.sys).toHaveBeenCalledWith('details: expanded')
  })

  it('sets a per-section override and persists it under details_mode.<section>', () => {
    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/details activity hidden')).toBe(true)
    expect(getUiState().sections.activity).toBe('hidden')
    expect(ctx.gateway.rpc).toHaveBeenCalledWith(
      'config.set',
      { key: 'details_mode.activity', value: 'hidden' },
      { quiet: true }
    )
    expect(ctx.transcript.sys).toHaveBeenCalledWith('details activity: hidden')
  })

  it('clears a per-section override on /details <section> reset', () => {
    const ctx = buildCtx()
    createSlashHandler(ctx)('/details tools expanded')
    expect(getUiState().sections.tools).toBe('expanded')

    createSlashHandler(ctx)('/details tools reset')
    expect(getUiState().sections.tools).toBeUndefined()
    expect(ctx.gateway.rpc).toHaveBeenLastCalledWith(
      'config.set',
      { key: 'details_mode.tools', value: '' },
      { quiet: true }
    )
    expect(ctx.transcript.sys).toHaveBeenCalledWith('details tools: reset')
  })

  it('rejects unknown section modes with a usage hint', () => {
    const ctx = buildCtx()
    createSlashHandler(ctx)('/details tools blink')
    expect(getUiState().sections.tools).toBeUndefined()
    expect(ctx.transcript.sys).toHaveBeenCalledWith('usage: /details <section> [hidden|collapsed|expanded|reset]')
  })

  it('shows tool enable usage when names are missing', () => {
    const ctx = buildCtx()

    expect(createSlashHandler(ctx)('/tools enable')).toBe(true)
    expect(ctx.transcript.sys).toHaveBeenNthCalledWith(1, 'usage: /tools enable <name> [name ...]')
    expect(ctx.transcript.sys).toHaveBeenNthCalledWith(2, 'built-in toolset: /tools enable web')
    expect(ctx.transcript.sys).toHaveBeenNthCalledWith(3, 'MCP tool: /tools enable github:create_issue')
  })

  // The fourth column is the rpc-helper option bag. A command that installs
  // its own `.catch` must pass `{quiet: true}`, or the helper reports the
  // failure into the transcript itself and that handler never runs.
  it.each([
    ['/browser status', 'browser.manage', { action: 'status', session_id: null }, undefined],
    [
      '/browser connect',
      'browser.manage',
      { action: 'connect', session_id: null, url: 'http://127.0.0.1:9222' },
      undefined
    ],
    ['/reload-mcp', 'reload.mcp', { session_id: null }, undefined],
    ['/reload', 'reload.env', {}, { quiet: true }],
    ['/stop', 'process.stop', {}, { quiet: true }],
    ['/fast status', 'config.get', { key: 'fast', session_id: null }, { quiet: true }],
    ['/busy status', 'config.get', { key: 'busy' }, { quiet: true }],
    ['/indicator', 'config.get', { key: 'indicator' }, undefined]
  ])('routes %s through native RPC (no slash worker)', (command, method, params, opts) => {
    const rpc = vi.fn(() => Promise.resolve({}))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)(command)).toBe(true)
    expect(rpc).toHaveBeenCalledWith(method, params, ...(opts ? [opts] : []))
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
  })

  it('renders browser connect progress messages from the gateway', async () => {
    const rpc = vi.fn(() =>
      Promise.resolve({
        connected: false,
        messages: [
          "Chrome isn't running with remote debugging — attempting to launch...",
          'Browser not connected — start Chrome with remote debugging and retry /browser connect'
        ],
        url: 'http://127.0.0.1:9222'
      })
    )

    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/browser connect')).toBe(true)
    expect(ctx.transcript.sys).toHaveBeenCalledWith('checking Chrome remote debugging at http://127.0.0.1:9222...')

    await vi.waitFor(() => {
      expect(ctx.transcript.sys).toHaveBeenCalledWith(
        "Chrome isn't running with remote debugging — attempting to launch..."
      )
      expect(ctx.transcript.sys).toHaveBeenCalledWith(
        'Browser not connected — start Chrome with remote debugging and retry /browser connect'
      )
      expect(ctx.transcript.sys).not.toHaveBeenCalledWith('browser connect failed')
    })
  })

  it('routes /rollback through native RPC when a session is active', () => {
    patchUiState({ sid: 'sid-abc' })
    const rpc = vi.fn(() => Promise.resolve({}))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/rollback')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('rollback.list', { session_id: 'sid-abc' })
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
  })

  it('hot-swaps the live indicator when /indicator <style> succeeds', async () => {
    const rpc = vi.fn(() => Promise.resolve({ value: 'emoji' }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/indicator emoji')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('config.set', { key: 'indicator', value: 'emoji' })
    await vi.waitFor(() => expect(getUiState().indicatorStyle).toBe('emoji'))
  })

  it('rejects unknown indicator styles before hitting the gateway', () => {
    const rpc = vi.fn(() => Promise.resolve({}))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/indicator sparkle')).toBe(true)
    expect(rpc).not.toHaveBeenCalled()
    expect(ctx.transcript.sys).toHaveBeenCalledWith('usage: /indicator [ascii|emoji|kaomoji|unicode]')
  })

  it('pages the runtime log tail /logs fetched over rpc', async () => {
    const rpc = vi.fn(() => Promise.resolve({ path: '/home/u/.raven/logs/tui.log', text: 'line-a\nline-b' }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/logs')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('system.logs', { lines: 20 }, { quiet: true })
    await vi.waitFor(() => expect(ctx.transcript.page).toHaveBeenCalledWith('line-a\nline-b', 'Logs'))
  })

  it('honors the /logs line-count argument within its clamp', async () => {
    const rpc = vi.fn(() => Promise.resolve({ path: '/x/tui.log', text: '' }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/logs 40')).toBe(true)
    expect(rpc).toHaveBeenCalledWith('system.logs', { lines: 40 }, { quiet: true })
    expect(createSlashHandler(ctx)('/logs 500')).toBe(true)
    expect(rpc).toHaveBeenLastCalledWith('system.logs', { lines: 80 }, { quiet: true })
  })

  it('says no gateway logs when the tail is empty', async () => {
    const rpc = vi.fn(() => Promise.resolve({ path: '/x/tui.log', text: '' }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    expect(createSlashHandler(ctx)('/logs')).toBe(true)
    await vi.waitFor(() => expect(ctx.transcript.sys).toHaveBeenCalledWith('no gateway logs'))
  })

  it('drops stale slash.exec output after a newer slash', async () => {
    let resolveLate: (v: { output?: string }) => void
    let slashExecCalls = 0

    const ctx = buildCtx({
      gateway: {
        gw: {
          request: vi.fn((method: string) => {
            if (method === 'slash.exec') {
              slashExecCalls += 1

              if (slashExecCalls === 1) {
                return new Promise<{ output?: string }>(res => {
                  resolveLate = res
                })
              }

              return Promise.resolve({ output: 'fresh' })
            }

            return Promise.resolve({})
          })
        },
        rpc: vi.fn(() => Promise.resolve({}))
      }
    })

    const h = createSlashHandler(ctx)
    expect(h('/slow')).toBe(true)
    expect(h('/later')).toBe(true)
    resolveLate!({ output: 'too late' })
    await vi.waitFor(() => {
      expect(ctx.transcript.sys).toHaveBeenCalled()
    })

    expect(ctx.transcript.sys).not.toHaveBeenCalledWith('too late')
  })

  it('dispatches command.dispatch with typed alias', async () => {
    const ctx = buildCtx({
      gateway: {
        gw: {
          request: vi.fn((method: string) => {
            if (method === 'slash.exec') {
              return Promise.reject(new Error('no'))
            }

            if (method === 'command.dispatch') {
              return Promise.resolve({ type: 'alias', target: 'help' })
            }

            return Promise.resolve({})
          })
        },
        rpc: vi.fn(() => Promise.resolve({}))
      }
    })

    const h = createSlashHandler(ctx)
    expect(h('/zzz')).toBe(true)
    await vi.waitFor(() => {
      expect(ctx.transcript.panel).toHaveBeenCalledWith(expect.any(String), expect.any(Array))
    })
  })

  it('resolves unique local aliases through the catalog', () => {
    const ctx = buildCtx({
      local: {
        catalog: {
          canon: {
            '/h': '/help',
            '/help': '/help'
          }
        }
      }
    })

    expect(createSlashHandler(ctx)('/h')).toBe(true)
    expect(ctx.transcript.panel).toHaveBeenCalledWith(expect.any(String), expect.any(Array))
  })

  it('lets exact catalog commands win over longer prefix matches', async () => {
    const ctx = buildCtx({
      local: {
        catalog: {
          canon: {
            '/profile': '/profile',
            '/plugins': '/plugins'
          }
        }
      }
    })

    expect(createSlashHandler(ctx)('/profile')).toBe(true)
    await vi.waitFor(() => {
      expect(ctx.gateway.gw.request).toHaveBeenCalledWith('slash.exec', {
        command: 'profile',
        session_id: null
      })
    })
    expect(ctx.transcript.sys).not.toHaveBeenCalledWith(expect.stringContaining('ambiguous command'))
  })

  it('keeps ambiguous prefix handling when there is no exact catalog match', () => {
    const ctx = buildCtx({
      local: {
        catalog: {
          canon: {
            '/status': '/status',
            '/statusbar': '/statusbar'
          }
        }
      }
    })

    expect(createSlashHandler(ctx)('/stat')).toBe(true)
    expect(ctx.transcript.sys).toHaveBeenCalledWith('ambiguous command: /status, /statusbar')
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
  })

  it('falls through to command.dispatch for skill commands and sends the message', async () => {
    const skillMessage = 'Use this skill to do X.\n\n## Steps\n1. First step'

    const ctx = buildCtx({
      gateway: {
        gw: {
          request: vi.fn((method: string) => {
            if (method === 'slash.exec') {
              return Promise.reject(new Error('skill command: use command.dispatch'))
            }

            if (method === 'command.dispatch') {
              return Promise.resolve({ type: 'skill', message: skillMessage, name: 'raven-agent-dev' })
            }

            return Promise.resolve({})
          })
        },
        rpc: vi.fn(() => Promise.resolve({}))
      }
    })

    const h = createSlashHandler(ctx)
    expect(h('/raven-agent-dev')).toBe(true)
    await vi.waitFor(() => {
      expect(ctx.transcript.sys).toHaveBeenCalledWith('⚡ loading skill: raven-agent-dev')
    })
    expect(ctx.transcript.send).toHaveBeenCalledWith(skillMessage)
  })

  it('/history pages the current TUI transcript (user + assistant)', () => {
    const ctx = buildCtx({
      local: {
        ...buildLocal(),
        getHistoryItems: vi.fn(() => [
          { role: 'user', text: 'hello' },
          { role: 'system', text: 'ignore me' },
          { role: 'assistant', text: 'hi there' },
          { role: 'user', text: 'test' }
        ])
      }
    })

    createSlashHandler(ctx)('/history')
    expect(ctx.transcript.page).toHaveBeenCalledTimes(1)

    const [body, title] = ctx.transcript.page.mock.calls[0]!

    expect(title).toBe('History')
    expect(body).toContain('[You #1]')
    expect(body).toContain('hello')
    expect(body).toContain('[Raven #2]')
    expect(body).toContain('hi there')
    expect(body).toContain('[You #3]')
    expect(body).not.toContain('ignore me')
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
  })

  it('/history reports empty state without paging', () => {
    const ctx = buildCtx()

    createSlashHandler(ctx)('/history')
    expect(ctx.transcript.page).not.toHaveBeenCalled()
    expect(ctx.transcript.sys).toHaveBeenCalledWith('no conversation yet')
  })

  it('/save forwards to session.save RPC and reports the returned file', async () => {
    patchUiState({ sid: 'sid-abc' })

    const rpc = vi.fn(() => Promise.resolve({ file: '/tmp/raven_conversation_test.json' }))

    const ctx = buildCtx({
      gateway: { ...buildGateway(), rpc },
      local: {
        ...buildLocal(),
        getHistoryItems: vi.fn(() => [
          { role: 'system', text: 'intro' },
          { role: 'user', text: 'hello' },
          { role: 'assistant', text: 'hi there' }
        ])
      }
    })

    createSlashHandler(ctx)('/save')

    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
    expect(rpc).toHaveBeenCalledWith('session.save', { session_id: 'sid-abc' })

    await vi.waitFor(() => {
      expect(ctx.transcript.sys).toHaveBeenCalledWith('session saved to: /tmp/raven_conversation_test.json')
    })
  })

  it('/save reports empty state without calling the RPC or slash worker', () => {
    const rpc = vi.fn(() => Promise.resolve({}))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    createSlashHandler(ctx)('/save')

    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
    expect(rpc).not.toHaveBeenCalled()
    expect(ctx.transcript.sys).toHaveBeenCalledWith('no conversation yet')
  })

  it('/save without an active session tells the user instead of hitting the RPC', () => {
    // sid stays null (default) but there IS visible conversation
    const rpc = vi.fn(() => Promise.resolve({}))

    const ctx = buildCtx({
      gateway: { ...buildGateway(), rpc },
      local: {
        ...buildLocal(),
        getHistoryItems: vi.fn(() => [{ role: 'user', text: 'hello' }])
      }
    })

    createSlashHandler(ctx)('/save')

    expect(rpc).not.toHaveBeenCalled()
    expect(ctx.transcript.sys).toHaveBeenCalledWith('no active session — nothing to save')
  })

  it('/rollback without an active session tells the user instead of hitting the RPC', () => {
    const rpc = vi.fn(() => Promise.resolve({}))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    createSlashHandler(ctx)('/rollback')

    expect(rpc).not.toHaveBeenCalled()
    expect(ctx.transcript.sys).toHaveBeenCalledWith('no active session — nothing to rollback')
  })

  it('/title <name> uses session.title RPC and bypasses slash.exec', async () => {
    patchUiState({ sid: 'sid-abc' })
    const rpc = vi.fn(() => Promise.resolve({ pending: false, title: 'my title' }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    createSlashHandler(ctx)('/title my title')

    expect(rpc).toHaveBeenCalledWith('session.title', { session_id: 'sid-abc', title: 'my title' }, { quiet: true })
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
    await vi.waitFor(() => {
      expect(ctx.transcript.sys).toHaveBeenCalledWith('session title set: my title')
    })
  })

  it('/title with no args fetches and displays the current title', async () => {
    patchUiState({ sid: 'sid-abc' })
    const rpc = vi.fn(() => Promise.resolve({ title: 'demo title' }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    createSlashHandler(ctx)('/title')

    expect(rpc).toHaveBeenCalledWith('session.title', { session_id: 'sid-abc' }, { quiet: true })
    expect(ctx.gateway.gw.request).not.toHaveBeenCalled()
    await vi.waitFor(() => {
      expect(ctx.transcript.sys).toHaveBeenCalledWith('title: demo title')
    })
  })

  it('/fork keeps the transcript and appends a lineage confirmation with both bare ids', async () => {
    patchUiState({ sid: 'tui:20260616_074815_3d2dca' })
    const rpc = vi.fn(() =>
      Promise.resolve({
        session_id: 'tui:20260616_075351_e17cd7',
        title: 'Greeting (fork)',
        message_count: 3
      })
    )
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    createSlashHandler(ctx)('/fork')

    expect(rpc).toHaveBeenCalledWith('session.branch', {
      name: '',
      session_id: 'tui:20260616_074815_3d2dca'
    })
    await vi.waitFor(() => {
      // transcript is NOT cleared (history preserved)
      expect(ctx.transcript.setHistoryItems).not.toHaveBeenCalled()
      const lines = (ctx.transcript.sys as ReturnType<typeof vi.fn>).mock.calls.map(c => String(c[0])).join('\n')
      expect(lines).toContain('Forked')
      expect(lines).toContain('Greeting (fork)')
      expect(lines).toContain('3 messages carried')
      // both bare ids present, channel prefix stripped
      expect(lines).toContain('20260616_074815_3d2dca')
      expect(lines).toContain('20260616_075351_e17cd7')
      expect(lines).not.toContain('tui:')
    })
  })

  it('/fork singularizes the carried-message count', async () => {
    patchUiState({ sid: 'tui:20260616_074815_3d2dca' })
    const rpc = vi.fn(() => Promise.resolve({ session_id: 'tui:child', title: 't (fork)', message_count: 1 }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    createSlashHandler(ctx)('/fork')

    await vi.waitFor(() => {
      const lines = (ctx.transcript.sys as ReturnType<typeof vi.fn>).mock.calls.map(c => String(c[0])).join('\n')
      expect(lines).toContain('1 message carried')
      expect(lines).not.toContain('1 messages carried')
    })
  })

  it('/fork shows a (none) placeholder when the parent id is empty', async () => {
    // Guards the defensive prevSid-empty branch: the backend never returns a
    // truthy session_id for an empty source, so this co-occurrence is
    // unreachable in production, but the renderer must not print a blank parent.
    const rpc = vi.fn(() => Promise.resolve({ session_id: 'tui:child', title: 't (fork)', message_count: 0 }))
    const ctx = buildCtx({ gateway: { ...buildGateway(), rpc } })

    createSlashHandler(ctx)('/fork')

    await vi.waitFor(() => {
      const lines = (ctx.transcript.sys as ReturnType<typeof vi.fn>).mock.calls.map(c => String(c[0])).join('\n')
      expect(lines).toContain('parent  (none)')
    })
  })
})

const buildCtx = (overrides: Partial<Ctx> = {}): Ctx => ({
  ...overrides,
  slashFlightRef: overrides.slashFlightRef ?? { current: 0 },
  composer: { ...buildComposer(), ...overrides.composer },
  gateway: { ...buildGateway(), ...overrides.gateway },
  local: { ...buildLocal(), ...overrides.local },
  session: { ...buildSession(), ...overrides.session },
  transcript: { ...buildTranscript(), ...overrides.transcript },
  voice: { ...buildVoice(), ...overrides.voice }
})

const buildComposer = () => ({
  enqueue: vi.fn(),
  hasSelection: false,
  paste: vi.fn(),
  queueRef: { current: [] as string[] },
  selection: { copySelection: vi.fn(async () => '') },
  setInput: vi.fn()
})

const buildGateway = () => ({
  gw: {
    request: vi.fn(() => Promise.resolve({}))
  },
  rpc: vi.fn(() => Promise.resolve({}))
})

const buildLocal = () => ({
  catalog: null,
  getHistoryItems: vi.fn(() => []),
  getLastUserMsg: vi.fn(() => ''),
  maybeWarn: vi.fn(),
  setCatalog: vi.fn()
})

const buildSession = () => ({
  closeSession: vi.fn(() => Promise.resolve(null)),
  deleteSessionWithFallback: vi.fn(() => Promise.resolve(true)),
  die: vi.fn(),
  guardBusySessionSwitch: vi.fn(() => false),
  newSession: vi.fn(),
  resetVisibleHistory: vi.fn(),
  resumeById: vi.fn(),
  setSessionStartedAt: vi.fn()
})

const buildTranscript = () => ({
  page: vi.fn(),
  panel: vi.fn(),
  send: vi.fn(),
  setHistoryItems: vi.fn(),
  sys: vi.fn(),
  trimLastExchange: vi.fn(items => items)
})

const buildVoice = () => ({
  setVoiceEnabled: vi.fn(),
  setVoiceRecordKey: vi.fn()
})

interface Ctx {
  slashFlightRef: { current: number }
  composer: ReturnType<typeof buildComposer>
  gateway: ReturnType<typeof buildGateway>
  local: ReturnType<typeof buildLocal>
  session: ReturnType<typeof buildSession>
  transcript: ReturnType<typeof buildTranscript>
  voice: ReturnType<typeof buildVoice>
}
