// @vitest-environment happy-dom
/* Component and modal interaction tests for the Skills & Tools module page. */
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { createElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { setTranslator } from '../../i18n/t'
import * as confirm from '../../state/confirm'
import * as detail from '../../state/detail'
import * as page from '../../state/page'
import { PAGES } from '../../state/pages'
import { resetSources, setSources } from '../../state/sources'
import { pkgList, snap } from '../../test/settingsHarness'
import { ModelApp } from '../model/ModelPicker'
import * as modelStore from '../model/store'
import { SkillsToolsApp } from './SkillsToolsApp'
import * as store from './store'

import type { ModelSource, Provider } from '../model/types'
import type { SettingsSnapshot, SkillsToolsSource } from './types'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const toastCalls: string[] = []
vi.mock('../../state/toast', () => ({
  show: (msg: string) => { toastCalls.push(msg) },
  subscribe: () => () => {},
  get: () => [],
}))

type Call = [string, unknown]

function setup(data: SettingsSnapshot = snap(), over: Partial<SkillsToolsSource> = {}): { calls: Call[] } {
  const calls: Call[] = []
  const rec = (name: string, args: unknown): SettingsSnapshot => { calls.push([name, args]); return data }
  const src: SkillsToolsSource = {
    load: async () => data,
    set: async (key, value) => rec('set', { key, value }),
    everosSet: async (section, model, provider, protocol) =>
      rec('everosSet', { section, model, provider, ...(protocol ? { protocol } : {}) }),
    addModel: async (slug, model, tags) => rec('addModel', { slug, model, tags }),
    inspectSkill: async (name, projectDir) => {
      calls.push(['inspectSkill', projectDir ? { name, projectDir } : name])
      return {
        name,
        description: 'Skill details',
        path: projectDir ? `${projectDir}/.agents/skills/${name}/SKILL.md` : `/skills/${name}`,
        body: '---\nname: test\n---\n# Heading\n\nBody text',
        files: ['SKILL.md', 'notes.md'],
        always: false,
        install: null,
      }
    },
    openSkillFile: async (name, file, projectDir) => {
      calls.push(['openSkillFile', projectDir ? { name, file, projectDir } : { name, file }])
    },
    projectSkills: async (projectDir) => {
      calls.push(['projectSkills', projectDir])
      return {
        projectDir,
        enabled: true,
        skills: [
          {
            name: 'proj-lint',
            description: 'Repository lint skill',
            source: 'project',
            path: `${projectDir}/.agents/skills/proj-lint/SKILL.md`,
            always: false,
            hub: false,
            hub_id: '',
            blocked: false,
          },
        ],
      }
    },
    listDirs: async (path) => ({
      path: path || '/work/raven',
      parent: '/work',
      home: '/home/me',
      ok: true,
      entries: [{ name: 'raven', path: '/work/raven', ok: true }],
    }),
    pickDir: async () => ({ path: '/work/raven', ok: true }),
    uninstallSkill: async (name) => rec('uninstallSkill', name),
    blockSkill: async (name, blocked) => rec('blockSkill', { name, blocked }),
    serverDetail: async (name) => {
      calls.push(['serverDetail', name])
      return {
        known: true,
        fields: [{ key: 'token', label: 'Token', help_url: 'https://github.com/settings/tokens' }],
        address: 'https://api.githubcopilot.com/mcp',
        tools: ['list_issues', 'get_pr'],
      }
    },
    toggleServer: async (name, on) => rec('toggleServer', { name, on }),
    retryServer: async (name) => rec('retryServer', name),
    revokeServer: async (name) => rec('revokeServer', name),
    configureServer: async (name, form) => rec('configureServer', { name, form }),
    authServer: async (name) => rec('authServer', name),
    agentPlugins: async () => pkgList(),
    setPackageMcp: async (name, on) => { calls.push(['setPackageMcp', { name, on }]); return pkgList() },
    ...over,
  }
  const modelProviders: Provider[] = data.providers.map((p) => ({
    id: p.id, name: p.name, models: p.models, configured: p.configured,
    on: p.on, kind: p.kind, labels: p.labels, gateway: p.gateway, imageApi: p.imageApi, videoApi: p.videoApi,
    current: p.id === 'anthropic',
  }))
  const modelSrc: ModelSource = {
    providers: () => modelProviders,
    persist: async (model, provider, scope) => { calls.push(['persist', { model, provider, scope }]) },
    addModel: async (model, provider, kind) => { calls.push(['addModel', { model, provider, kind }]) },
    openSettings: () => { calls.push(['openSettings', null]) },
  }
  setTranslator((key, vars) => (vars ? `${key} ${JSON.stringify(vars)}` : key))
  setSources({ skillsTools: src, model: modelSrc })
  document.body.innerHTML =
    '<div class="app"></div>'
    + PAGES.map((p) => `<section class="page" id="${p.id}" data-open="false"><div class="work"><div class="wrap" id="${p.bodyId}"></div></div></section>`).join('')
    + '<aside class="detail" id="detail" data-open="false"><div class="dpanel"><header><b id="dTitle"></b></header><div class="body" id="dBody"></div></div></aside>'
  return { calls }
}

async function mountPage(tab: 'skills' | 'tools' | 'mcp' | 'plugins' = 'skills'): Promise<void> {
  render(createElement(SkillsToolsApp), { container: document.getElementById('skillsToolsBody')! })
  render(createElement(ModelApp), { container: document.body.appendChild(document.createElement('div')) })
  await act(async () => { await store.open(tab) })
}

beforeEach(() => {
  toastCalls.length = 0
})

afterEach(() => {
  cleanup()
  store._resetForTests()
  modelStore._resetForTests()
  detail._resetForTests()
  page._resetForTests()
  resetSources()
  document.body.innerHTML = ''
  vi.restoreAllMocks()
})

describe('SkillsToolsApp', () => {
  it('loads plugin packages once on page open and announces their attention', async () => {
    const data = pkgList()
    data.packages[0]!.problems = ['Package is broken.']
    const agentPlugins = vi.fn(async () => data)
    setup(snap(), { agentPlugins })

    await mountPage('skills')
    await waitFor(() => { expect(agentPlugins).toHaveBeenCalledTimes(1) })

    const plugins = document.getElementById('skillsTools-tab-plugins')!
    expect(plugins.querySelector('.skillsTools-tab-dot')?.getAttribute('data-attention')).toBe('true')
    expect(plugins.getAttribute('aria-label')).toContain('gui.skillsTools.tabs.attention')

    await act(async () => { fireEvent.click(plugins) })
    expect(agentPlugins).toHaveBeenCalledTimes(1)
  })

  it('renders header tabs with keyboard switching across all four sections', async () => {
    setup()
    await mountPage('skills')

    const tabs = screen.getAllByRole('tab')
    expect(tabs).toHaveLength(4)
    expect(tabs[0]!.getAttribute('aria-selected')).toBe('true')

    await act(async () => { fireEvent.keyDown(tabs[0]!, { key: 'ArrowRight' }) })
    expect(store.get().tab).toBe('tools')
    expect(tabs[1]!.getAttribute('aria-selected')).toBe('true')

    await act(async () => { fireEvent.keyDown(tabs[1]!, { key: 'End' }) })
    expect(store.get().tab).toBe('plugins')
  })

  it('toggles Skill Hub, filters skills, opens centered skill modal, and handles uninstall', async () => {
    const { calls } = setup()
    const askMock = vi.fn()
    store.lendAskInChat(askMock)
    vi.spyOn(confirm, 'ask').mockImplementation((_t, _b, _l, onYes) => { onYes() })
    await mountPage('skills')

    const hubSwitch = document.querySelector<HTMLButtonElement>('.skillsTools-hub-bento .skillsTools-swi')!
    await act(async () => { fireEvent.click(hubSwitch) })
    expect(calls).toContainEqual(['set', { key: 'skillForge.router.hub.enabled', value: true }])

    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.add')) })
    expect(askMock).toHaveBeenCalledWith('gui.skillsTools.skills.add_prompt')

    await act(async () => { fireEvent.click(screen.getByText('sql-style')) })
    expect(detail.get().owner).toBe('skillsTools')
    expect(document.querySelector('#dBody .skillsTools-sheet')).toBeTruthy()
    expect(calls).toContainEqual(['inspectSkill', 'sql-style'])

    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.uninstall')) })
    expect(calls).toContainEqual(['uninstallSkill', 'sql-style'])
  })

  it('opens centered ToolModal for configurable tools, saves keys, and explains locked builtin switches', async () => {
    const { calls } = setup()
    await mountPage('tools')

    expect(screen.getByText('gui.skillsTools.tools.featured_title')).toBeTruthy()
    expect(screen.getByText('gui.skillsTools.tools.matrix_title')).toBeTruthy()

    const featuredCard = document.querySelector<HTMLElement>('.skillsTools-cfg-card')!
    await act(async () => { fireEvent.click(featuredCard) })
    expect(detail.get().owner).toBe('skillsTools')
    expect(document.querySelector('#dBody .skillsTools-sheet')).toBeTruthy()
    expect(screen.getByRole('combobox', { name: 'gui.skillsTools.tools.search_vendor, Serper' })).toBeTruthy()

    const input = document.querySelector<HTMLInputElement>('#dBody .keyfield input')!
    fireEvent.change(input, { target: { value: 'sk-test-key' } })
    const saveBtn = document.querySelector<HTMLButtonElement>('#dBody .skillsTools-dinput-row .skillsTools-btn')!
    await act(async () => { fireEvent.click(saveBtn) })
    expect(calls).toContainEqual(['set', { key: 'tools.web.providers.serper.apiKey', value: 'sk-test-key' }])

    const fixedSwitch = document.querySelector<HTMLButtonElement>('.skillsTools-swi-fixed')!
    fireEvent.click(fixedSwitch)
    expect(toastCalls).toContain('gui.skillsTools.tools.builtin_locked')
  })

  it('opens centered McpModal for failed servers with retry and credential fields', async () => {
    const { calls } = setup()
    await mountPage('mcp')

    await act(async () => { fireEvent.click(screen.getByText('github')) })
    expect(detail.get().owner).toBe('skillsTools')
    expect(calls).toContainEqual(['serverDetail', 'github'])

    const retryBtn = document.querySelector<HTMLButtonElement>('#dBody .skillsTools-failbox .skillsTools-btn')!
    await act(async () => { fireEvent.click(retryBtn) })
    expect(calls).toContainEqual(['retryServer', 'github'])
  })

  it('renders Agent Plugin packages with inline MCP switch and detail modal', async () => {
    const { calls } = setup()
    await mountPage('plugins')

    expect(screen.getByText('docs-kit')).toBeTruthy()
    expect(screen.getByText('fresh-pkg')).toBeTruthy()

    const switches = document.querySelectorAll<HTMLButtonElement>('.skillsTools-pkg-grid .skillsTools-tray-card .skillsTools-swi')
    expect(switches).toHaveLength(2)
    await act(async () => { fireEvent.click(switches[1]!) })
    expect(calls).toContainEqual(['setPackageMcp', { name: 'fresh-pkg', on: true }])

    await act(async () => { fireEvent.click(screen.getByText('docs-kit')) })
    expect(detail.get().owner).toBe('skillsTools')
    expect(document.querySelector('#dBody .skillsTools-sheet')).toBeTruthy()
  })

  it('categorizes skills into Built-in, Global, and Project with project directory selection', async () => {
    const { calls } = setup()
    await mountPage('skills')

    const filterBtns = document.querySelectorAll<HTMLButtonElement>('.skillsTools-filter-pill')
    expect(filterBtns).toHaveLength(4)
    expect(screen.getByText('gui.skillsTools.skills.builtin_sub')).toBeTruthy()
    expect(screen.getByText('gui.skillsTools.skills.global_sub')).toBeTruthy()
    expect(screen.getByText('gui.skillsTools.skills.project_sub')).toBeTruthy()
    expect(screen.getByText('gui.skillsTools.skills.project_empty_title')).toBeTruthy()

    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.project_choose')) })
    expect(document.querySelector('.skillsTools-proj-pop')).toBeTruthy()
    await act(async () => { fireEvent.mouseDown(document.querySelector('.skillsTools-proj-pop')!) })
    expect(document.querySelector('.skillsTools-proj-pop')).toBeTruthy()
    await act(async () => { fireEvent.mouseDown(document.body) })
    expect(document.querySelector('.skillsTools-proj-pop')).toBeNull()

    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.project_choose')) })
    expect(document.querySelector('.skillsTools-proj-brow')?.getAttribute('aria-description')).toBe('/work/raven')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.dir_use')) })

    expect(calls).toContainEqual(['projectSkills', '/work/raven'])
    expect(screen.getByText('proj-lint')).toBeTruthy()

    const changeBtn = document.querySelector<HTMLButtonElement>('.skillsTools-proj-picker > .skillsTools-btn')!
    await act(async () => { fireEvent.click(changeBtn) })
    expect(document.querySelector('.skillsTools-proj-pop')).toBeTruthy()
    await act(async () => { fireEvent.mouseDown(document.querySelector('.skillsTools-proj-name')!) })
    expect(document.querySelector('.skillsTools-proj-pop')).toBeNull()

    const projToggle = document.querySelector<HTMLButtonElement>('.skillsTools-proj-toggle .skillsTools-swi')!
    await act(async () => { fireEvent.click(projToggle) })
    expect(calls).toContainEqual(['set', { key: 'skillForge.projectSkills.enabled', value: false }])

    await act(async () => { fireEvent.click(screen.getByText('proj-lint')) })
    expect(calls).toContainEqual(['inspectSkill', { name: 'proj-lint', projectDir: '/work/raven' }])
    expect(document.querySelector('.skillsTools-proj-path')?.getAttribute('aria-description')).toBe('/work/raven')
    expect(screen.queryByText('gui.skillsTools.skills.uninstall')).toBeNull()
    expect(screen.getByText('gui.skillsTools.skills.project_foot_note')).toBeTruthy()

    const openBtn = document.querySelector<HTMLButtonElement>('#dBody .skillsTools-fbtn')!
    await act(async () => { fireEvent.click(openBtn) })
    expect(calls).toContainEqual(['openSkillFile', { name: 'proj-lint', file: 'SKILL.md', projectDir: '/work/raven' }])
  })

  it('says the project master switch and a project card switch reach every project', async () => {
    setup()
    await mountPage('skills')
    await act(async () => { await store.selectProjectDir('/work/raven') })

    const master = document.querySelector<HTMLButtonElement>('.skillsTools-proj-toggle .skillsTools-swi')!
    expect(master.getAttribute('aria-label'))
      .toBe('gui.skillsTools.skills.project_switch: gui.skillsTools.skills.project_switch_scope')
    expect(master.getAttribute('data-tip')).toBe('gui.skillsTools.skills.project_switch_scope')
    expect(screen.getByText('gui.skillsTools.skills.project_switch_scope')).toBeTruthy()

    const cardSwitch = screen.getByRole('switch', { name: /proj-lint/ })
    expect(cardSwitch.getAttribute('aria-label'))
      .toBe('proj-lint: gui.skillsTools.skills.block_scope_hint')
    expect(cardSwitch.getAttribute('data-tip')).toBe('gui.skillsTools.skills.block_scope_hint')

    const builtinSwitch = screen.getByRole('switch', { name: 'sql-style' })
    expect(builtinSwitch.getAttribute('data-tip')).toBeNull()
  })

  it('counts no project skill as active while the project master switch is off', async () => {
    setup(snap(), {
      projectSkills: async (projectDir) => ({
        projectDir,
        enabled: false,
        skills: [{
          name: 'proj-lint',
          description: 'Repository lint skill',
          source: 'project',
          path: `${projectDir}/.agents/skills/proj-lint/SKILL.md`,
          always: false,
          hub: false,
          hub_id: '',
          blocked: false,
        }],
      }),
    })
    await mountPage('skills')
    const ratio = (): string => document.querySelector('.skillsTools-summary-ratio')?.textContent || ''
    expect(ratio()).toBe('2 / 3')

    await act(async () => { await store.selectProjectDir('/work/raven') })
    expect(ratio()).toBe('2 / 4')

    await act(async () => {
      store.set({ projectInfo: { ...store.get().projectInfo!, enabled: true } })
    })
    expect(ratio()).toBe('3 / 4')
  })

  it('keeps the folder rows operable and moves focus into the picker', async () => {
    setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.project_choose')) })

    const pop = document.querySelector('.skillsTools-proj-pop')!
    expect(pop.getAttribute('role')).toBe('dialog')
    expect(pop.contains(document.activeElement)).toBe(true)

    const rows = document.querySelectorAll('.skillsTools-proj-brows > li')
    expect(rows.length).toBeGreaterThan(0)
    for (const li of Array.from(rows)) {
      const btn = li.querySelector('button')!
      expect(btn.getAttribute('role')).toBeNull()
      expect(btn.tagName).toBe('BUTTON')
      expect(li.tagName).toBe('LI')
    }
    expect(screen.getAllByRole('listitem').every((el) => el.tagName === 'LI')).toBe(true)
    expect(screen.getByRole('button', { name: 'raven' })).toBeTruthy()
    expect(document.querySelector('.skillsTools-proj-brow')?.getAttribute('aria-description')).toBe('/work/raven')
    expect(document.querySelector('.skillsTools-proj-bfoot .skillsTools-btn-primary')?.getAttribute('aria-description')).toBe('/work/raven')
  })

  it('explains a blocked project folder and its disabled use button to assistive technology', async () => {
    setup(snap(), {
      listDirs: async () => ({
        path: '/srv',
        parent: '/',
        home: '/home/me',
        ok: false,
        entries: [{ name: 'raven-home', path: '/srv/raven-home', ok: false }],
      }),
    })
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.project_choose')) })
    const row = screen.getByRole('button', { name: 'raven-home' })
    expect(row.getAttribute('data-tip')).toBe('gui.skillsTools.skills.dir_blocked')
    expect(row.getAttribute('aria-description')).toBe('gui.skillsTools.skills.dir_blocked')
    const use = document.querySelector<HTMLButtonElement>('.skillsTools-proj-bfoot .skillsTools-btn-primary')!
    expect(use.disabled).toBe(true)
    expect(use.getAttribute('aria-description')).toBe('gui.skillsTools.skills.dir_blocked')
  })

  it('describes the recent folder chip with its full path', async () => {
    vi.spyOn(store, 'recentProjectFolders').mockReturnValue([{ path: '/work/raven', name: 'raven', current: true }])
    setup()
    await mountPage('skills')
    const chip = document.querySelector<HTMLButtonElement>('.skillsTools-proj-chip')!
    expect(chip.dataset.tip).toBe('/work/raven')
    expect(chip.getAttribute('aria-description')).toBe('/work/raven')
  })

  it('leaves Escape aimed at a clipped tooltip to the tooltip, not the picker', async () => {
    setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.project_choose')) })
    const tip = document.createElement('div')
    tip.className = 'tipp'
    tip.dataset.on = 'true'
    tip.dataset.scroll = 'true'
    tip.tabIndex = 0
    document.body.appendChild(tip)
    tip.focus()
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    await act(async () => { tip.dispatchEvent(esc) })
    expect(esc.defaultPrevented).toBe(false)
    expect(document.querySelector('.skillsTools-proj-pop')).not.toBeNull()
    tip.remove()
    await act(async () => { fireEvent.keyDown(document, { key: 'Escape' }) })
    expect(document.querySelector('.skillsTools-proj-pop')).toBeNull()
  })

  it('keeps the project picker open for a press or scroll on a clipped tooltip', async () => {
    setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.project_choose')) })
    const tip = document.createElement('div')
    tip.className = 'tipp'
    tip.dataset.on = 'true'
    tip.dataset.scroll = 'true'
    const line = document.createElement('span')
    tip.appendChild(line)
    document.body.appendChild(tip)
    await act(async () => { fireEvent.mouseDown(line) })
    expect(document.querySelector('.skillsTools-proj-pop')).not.toBeNull()
    await act(async () => { tip.dispatchEvent(new Event('scroll')) })
    expect(document.querySelector('.skillsTools-proj-pop')).not.toBeNull()
    await act(async () => { fireEvent.mouseDown(document.body) })
    expect(document.querySelector('.skillsTools-proj-pop')).toBeNull()
    tip.remove()
  })

  it('closes the project picker on Escape from a focused closed outline summary', async () => {
    setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.project_choose')) })
    const details = document.createElement('details')
    details.className = 'workspace-md-menu'
    const summary = document.createElement('summary')
    details.appendChild(summary)
    document.body.appendChild(details)
    summary.focus()
    const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    await act(async () => { summary.dispatchEvent(esc) })
    expect(document.querySelector('.skillsTools-proj-pop')).toBeNull()
    details.remove()
  })

  it('closes the project picker when a shortcut opens search or settings', async () => {
    setup()
    await mountPage('skills')
    for (const init of [
      { key: 'k', ctrlKey: true },
      { key: 'f', metaKey: true },
      { key: ',', metaKey: true },
    ]) {
      await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.project_choose')) })
      expect(document.querySelector('.skillsTools-proj-pop')).toBeTruthy()
      await act(async () => { fireEvent.keyDown(document, init) })
      expect(document.querySelector('.skillsTools-proj-pop')).toBeNull()
    }
  })

  it('caps the project picker to a short window and scrolls its rows', async () => {
    setup()
    await mountPage('skills')
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get: () => 300 })
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 1000 })
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 200 })
    try {
      await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.project_choose')) })
      const pop = document.querySelector<HTMLElement>('.skillsTools-proj-pop')!
      expect(pop.style.maxHeight).toBe('168px')
      expect(pop.style.overflowY).toBe('auto')
      expect(pop.style.top).toBe('16px')
    } finally {
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', saved)
      else Reflect.deleteProperty(HTMLElement.prototype, 'offsetHeight')
      Reflect.deleteProperty(document.documentElement, 'clientWidth')
      Reflect.deleteProperty(document.documentElement, 'clientHeight')
    }
  })

  it('caps the project picker to the space on the side it opens on', async () => {
    setup()
    await mountPage('skills')
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get: () => 320 })
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 1000 })
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 400 })
    try {
      const trigger = document.querySelector<HTMLButtonElement>('.skillsTools-proj-empty-act > button')!
      trigger.getBoundingClientRect = () => new DOMRect(100, 300, 120, 30)
      await act(async () => { fireEvent.click(trigger) })
      const pop = document.querySelector<HTMLElement>('.skillsTools-proj-pop')!
      /* The trigger ends at 330 inside the 16px..384px room, leaving 48px
         below and 278px above; the taller list flips above and is capped to
         that 278px. */
      expect(pop.style.top).toBe('16px')
      expect(pop.style.maxHeight).toBe('278px')
    } finally {
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', saved)
      else Reflect.deleteProperty(HTMLElement.prototype, 'offsetHeight')
      Reflect.deleteProperty(document.documentElement, 'clientWidth')
      Reflect.deleteProperty(document.documentElement, 'clientHeight')
    }
  })

  it('mounts the project picker on the body and keeps the trigger as its anchor', async () => {
    setup()
    await mountPage('skills')
    await act(async () => { await store.selectProjectDir('/work/raven') })
    const savedW = Object.getOwnPropertyDescriptor(document.documentElement, 'clientWidth')
    const savedH = Object.getOwnPropertyDescriptor(document.documentElement, 'clientHeight')
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 1000 })
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 400 })
    try {
      const trigger = document.querySelector<HTMLButtonElement>('.skillsTools-proj-picker > .skillsTools-btn')!
      trigger.getBoundingClientRect = () => new DOMRect(100, 120, 420, 30)
      await act(async () => { fireEvent.click(trigger) })
      const pop = document.querySelector<HTMLElement>('.skillsTools-proj-pop')!
      expect(pop.parentElement).toBe(document.body)
      expect(pop.closest('.skillsTools-panel')).toBeNull()
      expect(pop.style.position).toBe('fixed')
      expect(pop.style.top).toBe('156px')
      expect(pop.style.left).toBe('200px')

      /* A press on the trigger is inside the picker, so the click that follows
         closes it rather than reopening it. */
      await act(async () => { fireEvent.mouseDown(trigger) })
      expect(document.querySelector('.skillsTools-proj-pop')).toBeTruthy()
      await act(async () => { fireEvent.click(trigger) })
      expect(document.querySelector('.skillsTools-proj-pop')).toBeNull()
    } finally {
      if (savedW) Object.defineProperty(document.documentElement, 'clientWidth', savedW)
      else Reflect.deleteProperty(document.documentElement, 'clientWidth')
      if (savedH) Object.defineProperty(document.documentElement, 'clientHeight', savedH)
      else Reflect.deleteProperty(document.documentElement, 'clientHeight')
    }
  })

  it('re-measures the project picker when a loading or error row changes its height', async () => {
    setup()
    await mountPage('skills')
    let height = 140
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get: () => height })
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 1000 })
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 400 })
    try {
      const trigger = document.querySelector<HTMLButtonElement>('.skillsTools-proj-empty-act > button')!
      trigger.getBoundingClientRect = () => new DOMRect(100, 200, 120, 30)
      await act(async () => { fireEvent.click(trigger) })
      const pop = document.querySelector<HTMLElement>('.skillsTools-proj-pop')!
      /* The trigger ends at 230; 148px below and 178px above it inside the
         room. A 140px list fits below. */
      expect(pop.style.top).toBe('236px')
      expect(pop.style.maxHeight).toBe('148px')
      height = 300
      await act(async () => { store.set({ pickerLoading: true }) })
      expect(pop.style.top).toBe('16px')
      expect(pop.style.maxHeight).toBe('178px')
      await act(async () => { store.set({ pickerLoading: false }) })
      expect(pop.style.top).toBe('16px')
      expect(pop.style.maxHeight).toBe('178px')
      height = 120
      await act(async () => { store.set({ pickerErr: 'gui.skillsTools.skills.dir_blocked' }) })
      expect(pop.style.top).toBe('236px')
      expect(pop.style.maxHeight).toBe('148px')
    } finally {
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', saved)
      else Reflect.deleteProperty(HTMLElement.prototype, 'offsetHeight')
      Reflect.deleteProperty(document.documentElement, 'clientWidth')
      Reflect.deleteProperty(document.documentElement, 'clientHeight')
    }
  })

  it('re-places the project picker on a window resize instead of closing it', async () => {
    setup()
    await mountPage('skills')
    const saved = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight')
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', { configurable: true, get: () => 140 })
    Object.defineProperty(document.documentElement, 'clientWidth', { configurable: true, value: 1000 })
    Object.defineProperty(document.documentElement, 'clientHeight', { configurable: true, value: 400 })
    try {
      const trigger = document.querySelector<HTMLButtonElement>('.skillsTools-proj-empty-act > button')!
      let left = 300
      let top = 200
      trigger.getBoundingClientRect = () => new DOMRect(left, top, 120, 30)
      await act(async () => { fireEvent.click(trigger) })
      const pop = document.querySelector<HTMLElement>('.skillsTools-proj-pop')!
      expect(pop.style.top).toBe('236px')
      expect(pop.style.left).toBe('100px')
      left = 500
      top = 120
      await act(async () => { window.dispatchEvent(new Event('resize')) })
      expect(document.querySelector('.skillsTools-proj-pop')).toBe(pop)
      expect(pop.style.top).toBe('156px')
      expect(pop.style.left).toBe('300px')
    } finally {
      if (saved) Object.defineProperty(HTMLElement.prototype, 'offsetHeight', saved)
      else Reflect.deleteProperty(HTMLElement.prototype, 'offsetHeight')
      Reflect.deleteProperty(document.documentElement, 'clientWidth')
      Reflect.deleteProperty(document.documentElement, 'clientHeight')
    }
  })

  it('hides the project section when the gateway does not know project_list', async () => {
    const unknown = 'unknown skills action: project_list'
    setup(snap(), {
      projectSkills: async () => {
        throw Object.assign(new Error(unknown), { data: { detail: unknown } })
      },
    })
    await mountPage('skills')
    await act(async () => { await store.selectProjectDir('/work/raven') })

    expect(store.get().projectUnsupported).toBe(true)
    expect(document.querySelector('.skillsTools-proj-empty')).toBeNull()
    expect(document.querySelector('.skillsTools-proj-bar')).toBeNull()
    expect(document.querySelectorAll('.skillsTools-filter-pill')).toHaveLength(3)
    expect(screen.queryByText(unknown)).toBeNull()
  })
})
