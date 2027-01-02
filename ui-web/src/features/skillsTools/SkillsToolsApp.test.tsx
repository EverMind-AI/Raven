// @vitest-environment happy-dom
/* Component and modal interaction tests for the Skills & Tools module page. */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { createElement } from 'react'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import { setTranslator } from '../../i18n/t'
import * as confirm from '../../state/confirm'
import * as detail from '../../state/detail'
import { installEscapeOrder } from '../../state/globalListeners'
import * as page from '../../state/page'
import { PAGES } from '../../state/pages'
import { resetSources, setSources } from '../../state/sources'
import { pkgList, snap } from '../../test/settingsHarness'
import { ModelApp } from '../model/ModelPicker'
import * as modelStore from '../model/store'
import { SkillsToolsApp } from './SkillsToolsApp'
import * as store from './store'

import type { ModelSource, Provider } from '../model/types'
import type { HubItem, HubQuery, HubSearch, SettingsSnapshot, SkillsToolsSource } from './types'

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const toastCalls: string[] = []
vi.mock('../../state/toast', () => ({
  show: (msg: string) => { toastCalls.push(msg) },
  subscribe: () => () => {},
  get: () => [],
}))

type Call = [string, unknown]

const hubItem = (over: Partial<HubItem> = {}): HubItem => ({
  id: 'sh-code-review',
  skill_id: 'sh-code-review',
  name: 'code-review',
  description: 'Review code by your own rules',
  source: 'skillhub',
  source_url: '',
  category: 'DEV',
  quality_score: 0.9,
  install_count: 1200,
  github_star: 300,
  license: 'MIT',
  tags: ['review'],
  installed: false,
  installed_name: '',
  ...over,
})

const HUB_ROWS: HubItem[] = [
  hubItem(),
  hubItem({ id: 'sh-sql-style', skill_id: 'sh-sql-style', name: 'sql-style', quality_score: 0.8, installed: true, installed_name: 'sql-style' }),
]

const hubPage = (items: HubItem[]): HubSearch => ({
  items,
  total: items.length,
  page: 1,
  limit: 8,
  base_url: 'https://example.invalid/skills',
})

const openDialog = (): HTMLElement => document.querySelector<HTMLElement>('dialog[open]')!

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
    hubSearch: async (query) => {
      calls.push(['hubSearch', query])
      const q = (query.query || '').toLowerCase()
      return hubPage(HUB_ROWS.filter((x) => (!query.category || x.category === query.category)
        && (!q || (x.name + ' ' + x.description).toLowerCase().includes(q))))
    },
    hubDetail: async (id) => {
      calls.push(['hubDetail', id])
      const row = HUB_ROWS.find((x) => x.id === id) ?? HUB_ROWS[0]!
      return {
        ...row,
        files: ['SKILL.md'],
        skill_md: '# ' + row.name + '\n\n' + row.description,
        body_tokens: 900,
        subscores: { utility: 8, robustness: 7, safety: 9, flags: [] },
      }
    },
    hubStats: async () => { calls.push(['hubStats', null]); return { searched: 12, used: 3 } },
    hubInstall: async (ask) => {
      calls.push(['hubInstall', ask])
      const row = HUB_ROWS.find((x) => x.id === ask.id) ?? HUB_ROWS[0]!
      return {
        name: row.name,
        path: ask.scope === 'project'
          ? (ask.projectDir || '') + '/.agents/skills/' + row.name
          : '~/.raven/workspace/skills/' + row.name,
        files: ['SKILL.md'],
        skipped: [],
        replaced: false,
        size_bytes: 2048,
        install_count: 0,
        scope: ask.scope,
      }
    },
    hubRemove: async (ask) => { calls.push(['hubRemove', ask]); return { removed: true, name: ask.name, scope: ask.scope } },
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

beforeAll(() => {
  installEscapeOrder()
})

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

    /* The page's own four, read inside its strip: the Skills tab carries a
       second tablist of its own for its two views. */
    const tabs = [...document.querySelectorAll<HTMLButtonElement>('.skillsTools-segtabs [role="tab"]')]
    expect(tabs).toHaveLength(4)
    expect(tabs[0]!.getAttribute('aria-selected')).toBe('true')

    await act(async () => { fireEvent.keyDown(tabs[0]!, { key: 'ArrowRight' }) })
    expect(store.get().tab).toBe('tools')
    expect(tabs[1]!.getAttribute('aria-selected')).toBe('true')

    await act(async () => { fireEvent.keyDown(tabs[1]!, { key: 'End' }) })
    expect(store.get().tab).toBe('plugins')
  })

  it('toggles Skill Hub, filters skills, opens centered skill modal, and handles uninstall', async () => {
    const sql = HUB_ROWS[1]!
    const hubSearch = vi.fn(async () => hubPage([{ ...sql, installed: false, installed_name: '' }]))
      .mockResolvedValueOnce(hubPage([sql]))
    const { calls } = setup(snap(), { hubSearch })
    const askMock = vi.fn()
    store.lendAskInChat(askMock)
    vi.spyOn(confirm, 'ask').mockImplementation((_t, _b, _l, onYes) => { onYes() })
    await mountPage('skills')

    /* The switch moved into the Skillhub view, beside the shelf it routes to. */
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    const hubSwitch = document.querySelector<HTMLButtonElement>('#skillsTools-view-panel-hub .skillsTools-hub-bento .skillsTools-swi')!
    await act(async () => { fireEvent.click(hubSwitch) })
    expect(calls).toContainEqual(['set', { key: 'skillForge.router.hub.enabled', value: true }])
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.all')) })

    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.add')) })
    expect(askMock).toHaveBeenCalledWith('gui.skillsTools.skills.add_prompt')

    /* The hub view carries a row of the same name, so the installed card is
       read inside the view it belongs to. */
    const installed = within(document.getElementById('skillsTools-view-panel-all')!)
    await act(async () => { fireEvent.click(installed.getByText('sql-style')) })
    expect(detail.get().owner).toBe('skillsTools')
    expect(document.querySelector('#dBody .skillsTools-sheet')).toBeTruthy()
    expect(calls).toContainEqual(['inspectSkill', 'sql-style'])

    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.uninstall')) })
    expect(calls).toContainEqual(['uninstallSkill', 'sql-style'])
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    expect(hubSearch).toHaveBeenCalledTimes(2)
    expect(screen.getByText('gui.skillsTools.hub.install')).toBeTruthy()
    expect(screen.queryByText('gui.skillsTools.hub.remove')).toBeNull()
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

  it('keeps the Skillhub shelf in its own view and loads it on the first open', async () => {
    const { calls } = setup()
    await mountPage('skills')

    expect(document.querySelectorAll('.skillsTools-subtab')).toHaveLength(2)
    expect(document.getElementById('skillsTools-view-panel-hub')!.hasAttribute('hidden')).toBe(true)
    expect(calls.some(([name]) => name === 'hubSearch')).toBe(false)

    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })

    expect(store.get().view).toBe('hub')
    expect(document.getElementById('skillsTools-view-panel-hub')!.hasAttribute('hidden')).toBe(false)
    expect(document.getElementById('skillsTools-view-panel-all')!.hasAttribute('hidden')).toBe(true)
    expect(calls).toContainEqual(['hubSearch', { query: '', category: '', page: 1, limit: 8 }])
    expect(calls).toContainEqual(['hubStats', null])
    expect(screen.getByText('code-review')).toBeTruthy()
    expect(document.querySelector('.skillsTools-hub-card')!.getAttribute('data-installed')).toBe('false')
  })

  it('puts the searched count the first search recorded on the routing box', async () => {
    const order: string[] = []
    let searched = 0
    setup(snap(), {
      hubSearch: async () => {
        order.push('search')
        searched = HUB_ROWS.length
        return hubPage(HUB_ROWS)
      },
      hubStats: async () => {
        order.push('stats')
        return { searched, used: 3 }
      },
    })
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })

    await waitFor(() => {
      expect([...document.querySelectorAll('.skillsTools-hub-stat-n')].map((el) => el.textContent))
        .toEqual([String(HUB_ROWS.length), '3'])
    })
    expect(order[0]).toBe('search')
  })

  it('offers every category before the first page contains it', async () => {
    const categories = [
      'AI-ML',
      'AUTH',
      'COMMS',
      'DATA',
      'DEV',
      'DEVOPS-INFRA',
      'DOC-PROC',
      'FRONTEND-UI',
      'META',
      'MULTIMEDIA',
      'OTHER',
      'PRODUCTIVITY',
      'SECURITY',
      'TESTING',
      'WORKFLOW',
      'WRITING',
    ]
    const labels = ['gui.skillsTools.hub.categories_all', ...categories]
    const hubSearch = vi.fn(async (query: HubQuery): Promise<HubSearch> => {
      if (query.category === 'SECURITY') {
        return hubPage([hubItem({
          id: 'sh-threat-model',
          skill_id: 'sh-threat-model',
          name: 'threat-model',
          category: 'SECURITY',
        })])
      }
      return hubPage([hubItem()])
    })
    setup(snap(), { hubSearch })
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })

    const group = screen.getByRole('group', { name: 'gui.skillsTools.hub.categories' })
    const chipLabels = (): Array<string | null> =>
      within(group).getAllByRole('button').map((button) => button.textContent)
    expect(chipLabels()).toEqual(labels)

    await act(async () => { fireEvent.click(within(group).getByRole('button', { name: 'SECURITY' })) })

    expect(hubSearch).toHaveBeenLastCalledWith({ query: '', category: 'SECURITY', page: 1, limit: 8 })
    expect(store.get().hubItems.map((item) => item.id)).toEqual(['sh-threat-model'])
    expect(chipLabels()).toEqual(labels)
    expect(within(group).getByRole('button', { name: 'SECURITY' }).getAttribute('aria-pressed')).toBe('true')
  })

  it('moves between the two views with the keyboard', async () => {
    setup()
    await mountPage('skills')
    const tabs = [...document.querySelectorAll<HTMLButtonElement>('.skillsTools-subtabs [role="tab"]')]
    expect(tabs.map((tab) => tab.getAttribute('aria-selected'))).toEqual(['true', 'false'])

    await act(async () => { fireEvent.keyDown(tabs[0]!, { key: 'ArrowRight' }) })
    expect(store.get().view).toBe('hub')
    expect(tabs[1]!.getAttribute('aria-selected')).toBe('true')

    await act(async () => { fireEvent.keyDown(tabs[1]!, { key: 'Home' }) })
    expect(store.get().view).toBe('all')
  })

  it('installs a hub skill into the scope the dialog chose', async () => {
    const { calls } = setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })

    expect(store.get().hubInstallId).toBe('sh-code-review')
    /* No project directory is chosen, so the Project side cannot be picked. */
    expect(openDialog().querySelector<HTMLInputElement>('input[value="project"]')!.disabled).toBe(true)

    await act(async () => { fireEvent.click(openDialog().querySelector<HTMLButtonElement>('.skillsTools-dlg-foot .skillsTools-btn-primary')!) })

    expect(calls).toContainEqual(['hubInstall', { id: 'sh-code-review', scope: 'global' }])
    expect(toastCalls.some((msg) => msg.includes('gui.skillsTools.hub.toast_installed'))).toBe(true)
    expect(store.get().hubInstallId).toBe('')
    /* The row is patched to what the write said, so the card reads as installed
       without the shelf being refetched. */
    expect(store.get().hubItems[0]!.installed).toBe(true)
  })

  it('shows a failed install inline inside the open dialog and clears it when reopened', async () => {
    setup(snap(), {
      hubInstall: async () => { throw new Error('disk full') },
    })
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })

    const dialog = openDialog()
    await act(async () => {
      fireEvent.click(dialog.querySelector<HTMLButtonElement>('.skillsTools-dlg-foot .skillsTools-btn-primary')!)
    })

    await waitFor(() => {
      expect(dialog.querySelector<HTMLElement>('.skillsTools-err[role="alert"]')?.textContent)
        .toContain('disk full')
    })
    expect(store.get().hubInstallId).toBe('sh-code-review')
    expect(toastCalls.some((msg) => msg.includes('disk full'))).toBe(false)

    await act(async () => {
      fireEvent.click(dialog.querySelector<HTMLButtonElement>('.skillsTools-dlg-foot .skillsTools-btn')!)
    })
    expect(store.get().hubInstallId).toBe('')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })
    expect(openDialog().querySelector('.skillsTools-err')).toBeNull()
  })

  it('refuses a name clash until overwrite is asked for', async () => {
    const { calls } = setup(snap(), {
      hubSearch: async () => hubPage([hubItem({ id: 'sh-notes', skill_id: 'sh-notes', name: 'notes' })]),
    })
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })

    /* notes is a hand-written skill in the workspace pool, so the target
       already holds a directory this entry does not own. */
    expect(openDialog().querySelector('.skillsTools-callout[data-tone="bad"]')).toBeTruthy()
    const go = openDialog().querySelector<HTMLButtonElement>('.skillsTools-dlg-foot .skillsTools-btn-primary')!
    expect(go.disabled).toBe(true)

    await act(async () => { fireEvent.click(openDialog().querySelector<HTMLInputElement>('.skillsTools-check input')!) })
    expect(go.disabled).toBe(false)
    await act(async () => { fireEvent.click(go) })

    expect(calls).toContainEqual(['hubInstall', { id: 'sh-notes', scope: 'global', overwrite: true }])
  })

  it('opens a hub entry detail and installs from it', async () => {
    const { calls } = setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })

    await act(async () => { fireEvent.click(document.querySelector<HTMLButtonElement>('.skillsTools-hub-card .skillsTools-cname')!) })
    expect(calls).toContainEqual(['hubDetail', 'sh-code-review'])
    expect(store.get().hubDetail?.name).toBe('code-review')

    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install_ellipsis')) })
    /* The install dialog reads the entry the detail was opened from, which is
       no longer the open detail. */
    expect(store.get().hubInstallId).toBe('sh-code-review')
    expect(store.get().hubDetailId).toBe('')
    expect(openDialog().querySelector('.skillsTools-choices')).toBeTruthy()

    await act(async () => { fireEvent.click(openDialog().querySelector<HTMLButtonElement>('.skillsTools-dlg-foot .skillsTools-btn-primary')!) })
    expect(calls).toContainEqual(['hubInstall', { id: 'sh-code-review', scope: 'global' }])
  })

  it('offers a retry when the hub cannot be reached', async () => {
    let attempts = 0
    setup(snap(), {
      hubSearch: async () => {
        attempts += 1
        if (attempts === 1) throw new Error('hub down')
        return hubPage([hubItem()])
      },
    })
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })

    expect(screen.getByText('gui.skillsTools.hub.error_title')).toBeTruthy()
    expect(screen.getByText('hub down')).toBeTruthy()
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.retry')) })

    expect(attempts).toBe(2)
    expect(screen.getByText('code-review')).toBeTruthy()
  })

  it('asks before uninstalling a shelf skill, then removes it', async () => {
    const sql = HUB_ROWS[1]!
    const hubSearch = vi.fn(async () => hubPage([{ ...sql, installed: false, installed_name: '' }]))
      .mockResolvedValueOnce(hubPage([sql]))
    const { calls } = setup(snap(), { hubSearch })
    const ask = vi.spyOn(confirm, 'ask').mockImplementation(() => {})
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })

    const card = [...document.querySelectorAll<HTMLElement>('.skillsTools-hub-card')]
      .find((el) => el.textContent?.includes('sql-style'))!
    await act(async () => { fireEvent.click(within(card).getByText('gui.skillsTools.hub.remove')) })

    expect(ask).toHaveBeenCalledTimes(1)
    expect(ask.mock.calls[0]![0]).toContain('gui.skillsTools.skills.uninstall_title')
    expect(ask.mock.calls[0]![1]).toContain('gui.skillsTools.hub.remove_body_one')
    expect(calls.some(([name]) => name === 'hubRemove')).toBe(false)

    const yes = ask.mock.calls[0]![3] as () => void
    await act(async () => { yes() })
    await waitFor(() => expect(calls).toContainEqual(['hubRemove', { name: 'sql-style', scope: 'global' }]))
    expect(screen.getByText('gui.skillsTools.hub.install')).toBeTruthy()
    expect(toastCalls.some((msg) => msg.includes('gui.skillsTools.hub.toast_removed'))).toBe(true)
  })

  it('does not announce removal of a market entry when only its same-named bundle disappeared', async () => {
    const market = HUB_ROWS[1]!
    const bundle = { ...market, id: 'bundle', skill_id: 'bundle' }
    const hubSearch = vi.fn(async () => hubPage([market, { ...bundle, installed: false, installed_name: '' }]))
      .mockResolvedValueOnce(hubPage([market, bundle]))
    setup(snap(), { hubSearch })
    vi.spyOn(confirm, 'ask').mockImplementation((_t, _b, _l, onYes) => { onYes() })
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getAllByText('gui.skillsTools.hub.remove')[0]!) })

    expect(toastCalls.some((msg) => msg.includes('gui.skillsTools.hub.toast_removed'))).toBe(false)
    expect(screen.getAllByText('gui.skillsTools.hub.remove')).toHaveLength(1)
    expect(screen.getAllByText('gui.skillsTools.hub.install')).toHaveLength(1)
  })

  it('names both copies in the confirmation when global and project both hold the skill', async () => {
    const { calls } = setup(snap(), {
      projectSkills: async (projectDir) => ({
        projectDir,
        enabled: true,
        skills: [{
          name: 'sql-style',
          description: 'Project copy',
          source: 'project',
          path: `${projectDir}/.agents/skills/sql-style/SKILL.md`,
          always: false,
          hub: true,
          hub_id: 'sh-sql-style',
          blocked: false,
        }],
      }),
    })
    const ask = vi.spyOn(confirm, 'ask').mockImplementation((_t, _b, _l, onYes) => { onYes() })
    await mountPage('skills')
    await act(async () => { await store.selectProjectDir('/work/raven') })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })

    const card = [...document.querySelectorAll<HTMLElement>('.skillsTools-hub-card')]
      .find((el) => el.textContent?.includes('sql-style'))!
    await act(async () => { fireEvent.click(within(card).getByText('gui.skillsTools.hub.remove')) })

    expect(ask.mock.calls[0]![1]).toBe('gui.skillsTools.hub.remove_body_both')
    await waitFor(() => {
      expect(calls).toContainEqual(['hubRemove', { name: 'sql-style', scope: 'global' }])
      expect(calls).toContainEqual(['hubRemove', { name: 'sql-style', scope: 'project', projectDir: '/work/raven' }])
    })
  })

  it('keeps only the install dialog picker mounted while the All tabpanel is hidden', async () => {
    const { calls } = setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })

    const dialog = openDialog()
    const pickerBtn = dialog.querySelector<HTMLButtonElement>('.skillsTools-proj-picker > .skillsTools-btn')!
    await act(async () => { fireEvent.click(pickerBtn) })

    const pops = document.querySelectorAll('.skillsTools-proj-pop')
    expect(pops).toHaveLength(1)
    expect(pops[0]).toBe(dialog.querySelector('.skillsTools-proj-pop'))
    expect(pickerBtn.getAttribute('aria-expanded')).toBe('true')

    const choose = dialog.querySelector<HTMLButtonElement>('.skillsTools-proj-choose')!
    await act(async () => { fireEvent.mouseDown(choose) })
    expect(dialog.querySelector('.skillsTools-proj-pop')).toBeTruthy()
    await act(async () => { fireEvent.click(choose) })

    const useDir = dialog.querySelector<HTMLButtonElement>('.skillsTools-proj-bfoot .skillsTools-btn-primary')!
    expect(useDir).toBeTruthy()
    await act(async () => { fireEvent.click(useDir) })
    expect(calls).toContainEqual(['projectSkills', '/work/raven'])
    expect(store.get().pickerOpen).toBe(false)
    expect(store.get().pickerOwner).toBeNull()
  })

  it('closes the install dialog on Escape without closing the page behind it', async () => {
    expect(typeof HTMLDialogElement.prototype.showModal).toBe('function')
    setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })

    const dialog = openDialog()
    expect(store.get().hubInstallId).toBe('sh-code-review')
    await act(async () => { fireEvent.keyDown(dialog, { key: 'Escape' }) })

    expect(store.get().hubInstallId).toBe('')
    expect(page.get()).toBe('skillsToolsPage')
    expect(document.getElementById('skillsToolsPage')!.dataset.open).toBe('true')
    expect(document.querySelector('dialog[open]')).toBeNull()
  })

  it('closes the detail dialog on Escape without closing the page behind it', async () => {
    setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(document.querySelector<HTMLButtonElement>('.skillsTools-hub-card .skillsTools-cname')!) })

    const dialog = openDialog()
    await act(async () => { fireEvent.keyDown(dialog, { key: 'Escape' }) })

    expect(store.get().hubDetailId).toBe('')
    expect(page.get()).toBe('skillsToolsPage')
    expect(document.getElementById('skillsToolsPage')!.dataset.open).toBe('true')
    expect(document.querySelector('dialog[open]')).toBeNull()
  })

  it('closes the install dialog picker on Escape before the dialog itself', async () => {
    setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })

    const dialog = openDialog()
    await act(async () => { fireEvent.click(dialog.querySelector<HTMLButtonElement>('.skillsTools-proj-picker > .skillsTools-btn')!) })
    expect(store.get().pickerOpen).toBe(true)

    const escape = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    await act(async () => { dialog.querySelector('.skillsTools-proj-pop')!.dispatchEvent(escape) })
    expect(escape.defaultPrevented).toBe(true)
    expect(store.get().pickerOpen).toBe(false)
    expect(store.get().hubInstallId).toBe('sh-code-review')
    expect(page.get()).toBe('skillsToolsPage')
  })

  it('resets the enable choice whenever the install dialog opens again', async () => {
    setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })

    const enableSwitch = (): HTMLElement =>
      within(openDialog()).getByRole('switch', { name: 'gui.skillsTools.hub.enable_label' })
    expect(enableSwitch().getAttribute('aria-checked')).toBe('true')
    await act(async () => { fireEvent.click(enableSwitch()) })
    expect(enableSwitch().getAttribute('aria-checked')).toBe('false')
    await act(async () => { fireEvent.click(openDialog().querySelector<HTMLButtonElement>('.skillsTools-dlg-foot .skillsTools-btn')!) })
    expect(store.get().hubInstallId).toBe('')

    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })
    expect(enableSwitch().getAttribute('aria-checked')).toBe('true')
  })

  it('unblocks a blocklisted name when enable after install is left on', async () => {
    const { calls } = setup(snap({ raw: { skillForge: { blocklist: ['code-review'] } } }))
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })
    await act(async () => { fireEvent.click(openDialog().querySelector<HTMLButtonElement>('.skillsTools-dlg-foot .skillsTools-btn-primary')!) })

    await waitFor(() => {
      expect(calls).toContainEqual(['hubInstall', { id: 'sh-code-review', scope: 'global' }])
      expect(calls).toContainEqual(['blockSkill', { name: 'code-review', blocked: false }])
    })
  })

  it('blocks a hub skill when enable after install is switched off', async () => {
    const { calls } = setup()
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })
    await act(async () => {
      fireEvent.click(within(openDialog()).getByRole('switch', { name: 'gui.skillsTools.hub.enable_label' }))
    })
    await act(async () => { fireEvent.click(openDialog().querySelector<HTMLButtonElement>('.skillsTools-dlg-foot .skillsTools-btn-primary')!) })

    await waitFor(() => {
      expect(calls).toContainEqual(['blockSkill', { name: 'code-review', blocked: true }])
    })
  })

  it('links the detail source only for http(s) URLs', async () => {
    const unsafe = hubItem({
      id: 'sh-unsafe-source',
      skill_id: 'sh-unsafe-source',
      name: 'unsafe-source',
      source: 'caller',
      source_url: 'javascript:alert(1)',
    })
    const safe = hubItem({
      id: 'sh-safe-source',
      skill_id: 'sh-safe-source',
      name: 'safe-source',
      source: 'website',
      source_url: 'https://example.com/skill',
    })
    setup(snap(), {
      hubSearch: async () => hubPage([unsafe, safe]),
      hubDetail: async (id) => {
        const row = id === unsafe.id ? unsafe : safe
        return {
          ...row,
          files: ['SKILL.md'],
          skill_md: '# ' + row.name,
          body_tokens: 10,
          subscores: { utility: 1, robustness: 1, safety: 1, flags: [] },
        }
      },
    })
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })

    await act(async () => { fireEvent.click(screen.getByText('unsafe-source')) })
    await waitFor(() => expect(store.get().hubDetail?.name).toBe('unsafe-source'))
    let dialog = openDialog()
    expect(dialog.querySelector('a.skillsTools-link')).toBeNull()
    expect(within(dialog).getByText('caller')).toBeTruthy()
    await act(async () => { fireEvent.keyDown(dialog, { key: 'Escape' }) })

    await act(async () => { fireEvent.click(screen.getByText('safe-source')) })
    await waitFor(() => expect(store.get().hubDetail?.name).toBe('safe-source'))
    dialog = openDialog()
    expect(dialog.querySelector<HTMLAnchorElement>('a.skillsTools-link')?.getAttribute('href'))
      .toBe('https://example.com/skill')
  })

  it('previews the sanitised install directory and matches the conflict target', async () => {
    const raw = hubItem({ id: 'sh-my-skill', skill_id: 'sh-my-skill', name: 'My Skill!' })
    const base = snap()
    const data = {
      ...base,
      skills: [
        ...base.skills,
        {
          name: 'MySkill',
          description: 'Existing workspace copy',
          source: 'workspace',
          always: false,
          hub: false,
          hub_id: '',
          blocked: false,
        },
      ],
    }
    setup(data, { hubSearch: async () => hubPage([raw]) })
    await mountPage('skills')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.hub.install')) })

    const dialog = openDialog()
    expect(dialog.textContent).toContain('~/.raven/workspace/skills/MySkill')
    expect(dialog.textContent).not.toContain('skills/My Skill!')
    expect(dialog.querySelector('.skillsTools-callout[data-tone="bad"]')).toBeTruthy()
    const go = dialog.querySelector<HTMLButtonElement>('.skillsTools-dlg-foot .skillsTools-btn-primary')!
    expect(go.disabled).toBe(true)
    await act(async () => { fireEvent.click(dialog.querySelector<HTMLInputElement>('.skillsTools-check input')!) })
    expect(go.disabled).toBe(false)

    await act(async () => { await store.selectProjectDir('/work/raven') })
    await act(async () => { fireEvent.click(dialog.querySelector<HTMLInputElement>('input[value="project"]')!) })
    expect(dialog.textContent).toContain('gui.skillsTools.hub.project_path {"dir":"/work/raven","name":"MySkill"}')
  })

  it('uninstalls an installed skill by its directory name rather than its declared name', async () => {
    const { calls } = setup(snap(), {
      inspectSkill: async (name) => ({
        name,
        description: 'Skill details',
        path: '/skills/MySkill/SKILL.md',
        body: '# Hi',
        files: ['SKILL.md'],
        always: false,
        install: null,
      }),
    })
    vi.spyOn(confirm, 'ask').mockImplementation((_t, _b, _l, onYes) => { onYes() })
    await mountPage('skills')
    const installed = within(document.getElementById('skillsTools-view-panel-all')!)
    await act(async () => { fireEvent.click(installed.getByText('sql-style')) })
    await waitFor(() => expect(store.get().skillDetail?.path).toBe('/skills/MySkill/SKILL.md'))

    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.skills.uninstall')) })

    expect(calls).toContainEqual(['uninstallSkill', 'MySkill'])
    expect(calls).not.toContainEqual(['uninstallSkill', 'sql-style'])
  })

  it('gives both skill search boxes an accessible name', async () => {
    setup()
    await mountPage('skills')
    expect(document.querySelector<HTMLInputElement>('#skillsTools-skq')!.getAttribute('aria-label'))
      .toBe('gui.skillsTools.skills.search')
    await act(async () => { fireEvent.click(screen.getByText('gui.skillsTools.view.hub')) })
    expect(document.querySelector<HTMLInputElement>('#skillsTools-hubq')!.getAttribute('aria-label'))
      .toBe('gui.skillsTools.hub.search')
  })
})
