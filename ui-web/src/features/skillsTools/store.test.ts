// @vitest-environment happy-dom
/* State and lifecycle tests for the Skills & Tools domain store. */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { hostPlatform, hostPlatformSet } from '../../lib/platform'
import * as detail from '../../state/detail'
import * as page from '../../state/page'
import { PAGES } from '../../state/pages'
import { resetSources, setSources } from '../../state/sources'
import { pkgList, snap } from '../../test/settingsHarness'
import { globalSkillNames, hubConflict, hubCopies } from './hub'
import * as store from './store'

import type {
  HubItem,
  HubQuery,
  HubSearch,
  ProjectSkillRow,
  ProjectSkillsInfo,
  SettingsSnapshot,
  SkillRow,
  SkillsToolsSource,
} from './types'

const PAGE_SHELL =
  '<div class="app"></div>'
  + PAGES.map((p) => `<section class="page" id="${p.id}" data-open="false"><div class="work"><div class="wrap" id="${p.bodyId}"></div></div></section>`).join('')
  + '<aside class="detail" id="detail" data-open="false"><div class="dpanel"><header><b id="dTitle"></b></header><div class="body" id="dBody"></div></div></aside>'

const hubRow = (id: string, over: Partial<HubItem> = {}): HubItem => ({
  id,
  skill_id: id,
  name: id,
  description: 'A hub entry',
  source: 'skillhub',
  source_url: '',
  category: 'DEV',
  quality_score: 0.8,
  install_count: 10,
  github_star: 2,
  license: 'MIT',
  tags: [],
  installed: false,
  installed_name: '',
  ...over,
})

const hubAnswer = (items: HubItem[], over: Partial<HubSearch> = {}): HubSearch => ({
  items,
  total: items.length,
  page: 1,
  limit: 8,
  base_url: '',
  ...over,
})

const projectRow = (over: Partial<ProjectSkillRow> = {}): ProjectSkillRow => ({
  name: 'Straße',
  description: 'Project copy',
  source: 'project',
  path: '/work/raven/.agents/skills/Straße/SKILL.md',
  always: false,
  hub: true,
  hub_id: 'sh-strasse',
  blocked: false,
  ...over,
})

const skillRow = (name: string, over: Partial<SkillRow> = {}): SkillRow => ({
  name,
  description: 'A global skill',
  source: 'workspace',
  always: false,
  hub: false,
  hub_id: '',
  blocked: false,
  ...over,
})

const withHostPlatform = (platform: string, run: () => void): void => {
  const prior = hostPlatform()
  hostPlatformSet(platform)
  try {
    run()
  } finally {
    hostPlatformSet(prior)
  }
}

const sourceOf = (over: Partial<SkillsToolsSource> = {}): SkillsToolsSource => ({
  load: async () => snap(),
  set: async () => snap(),
  everosSet: async () => snap(),
  addModel: async () => snap(),
  inspectSkill: async (name) => ({ name, description: 'desc', path: `/skills/${name}`, body: '# Hi', files: ['SKILL.md'], always: false, install: null }),
  openSkillFile: async () => {},
  uninstallSkill: async () => snap(),
  blockSkill: async () => snap(),
  serverDetail: async () => ({ known: true, fields: [], tools: [] }),
  toggleServer: async () => snap(),
  retryServer: async () => snap(),
  revokeServer: async () => snap(),
  configureServer: async () => snap(),
  authServer: async () => snap(),
  agentPlugins: async () => pkgList(),
  setPackageMcp: async () => pkgList(),
  hubSearch: async () => ({ items: [], total: 0, page: 1, limit: 8, base_url: '' }),
  hubDetail: async () => { throw new Error('no') },
  hubStats: async () => ({ searched: 0, used: 0 }),
  hubInstall: async () => { throw new Error('no') },
  hubRemove: async () => { throw new Error('no') },
  ...over,
})

afterEach(() => {
  store._resetForTests()
  detail._resetForTests()
  page._resetForTests()
  resetSources()
  document.body.innerHTML = ''
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('skillsTools store', () => {
  it('opens the module page, loads snapshot, and switches tabs', async () => {
    document.body.innerHTML = PAGE_SHELL
    setSources({ skillsTools: sourceOf() })

    await store.open('tools')
    expect(page.get()).toBe('skillsToolsPage')
    expect(store.get().tab).toBe('tools')
    expect(store.get().loaded).toBe(true)

    store.setTab('mcp')
    expect(store.get().tab).toBe('mcp')
  })

  it('leaves the page standing when the config has not moved', async () => {
    const first = snap()
    setSources({ skillsTools: sourceOf({ load: async () => first }) })
    await store.refresh()
    const epoch0 = store.get().epoch

    /* The same config read again: the page does not remount, because a
       remount would drop what the reader had typed into a field. */
    await store.refresh()
    expect(store.get().epoch).toBe(epoch0)

    const next: SettingsSnapshot = snap({ model: 'claude-sonnet-4-5' })
    setSources({ skillsTools: sourceOf({ load: async () => next }) })
    await store.refresh()
    expect(store.get().epoch).toBe(epoch0 + 1)
    expect(store.get().snap.model).toBe('claude-sonnet-4-5')
  })

  it('coalesces refreshSoon bursts only while the Skills & Tools page is open', async () => {
    vi.useFakeTimers()
    document.body.innerHTML = PAGE_SHELL
    let loads = 0
    setSources({
      skillsTools: sourceOf({
        load: async () => {
          loads += 1
          return snap({ model: `m-${loads}` })
        },
      }),
    })

    store.set({ loaded: true })
    store.refreshSoon()
    await vi.advanceTimersByTimeAsync(store.REFRESH_SOON_MS + 50)
    expect(loads).toBe(0)

    page.show('skillsToolsPage')
    store.refreshSoon()
    store.refreshSoon()
    store.refreshSoon()
    await vi.advanceTimersByTimeAsync(store.REFRESH_SOON_MS + 50)
    expect(loads).toBe(1)
    expect(store.get().snap.model).toBe('m-1')
  })

  it('opens a centered detail modal and clears target after fade when closed', async () => {
    vi.useFakeTimers()
    document.body.innerHTML = PAGE_SHELL
    setSources({ skillsTools: sourceOf() })

    store.openTool('web_search')
    expect(detail.get().owner).toBe('skillsTools')
    expect(detail.get().open).toBe(true)
    expect(store.get().modal).toEqual({ kind: 'tool', id: 'web_search' })

    detail.close()
    expect(detail.get().open).toBe(false)
    expect(store.get().modal).toEqual({ kind: 'tool', id: 'web_search' })

    await vi.advanceTimersByTimeAsync(300)
    expect(store.get().modal).toBeNull()
  })

  it('loads skill detail when opening a skill modal', async () => {
    document.body.innerHTML = PAGE_SHELL
    setSources({ skillsTools: sourceOf() })

    await store.openSkill('git-flow')
    expect(detail.get().owner).toBe('skillsTools')
    expect(detail.get().fill).toBe(true)
    expect(store.get().skillDetail?.name).toBe('git-flow')
  })

  it('opens an MCP modal in the settled detail fill while its body loads', async () => {
    document.body.innerHTML = PAGE_SHELL
    setSources({ skillsTools: sourceOf() })

    await store.openMcp('github')

    expect(detail.get().owner).toBe('skillsTools')
    expect(detail.get().fill).toBe(true)
    expect(store.get().mcpDetail).not.toBeNull()
  })

  it('coalesces package loads and ignores one superseded by a package write', async () => {
    document.body.innerHTML = PAGE_SHELL
    let finish!: (value: ReturnType<typeof pkgList>) => void
    const agentPlugins = vi.fn(() => new Promise<ReturnType<typeof pkgList>>((resolve) => { finish = resolve }))
    setSources({ skillsTools: sourceOf({ agentPlugins }) })

    const first = store.pkgsLoad()
    const second = store.pkgsLoad()
    expect(agentPlugins).toHaveBeenCalledTimes(1)

    const fresh = pkgList({ packages: [] })
    store.syncPkgs(fresh)
    finish(pkgList())
    await Promise.all([first, second])

    expect(store.get().pkgs).toBe(fresh)
  })
})

/* The many spellings a blocklist entry can be written in are one entry to the
 * server: `raven.config.update.set_skill_blocked` trims and casefolds, and
 * `skills.manage project_list` answers `blocked` from that same match. Python's
 * casefold is not JS `toLowerCase` -- `STRASSE` and `Straße` are the same skill
 * there while `"Straße".toLowerCase()` is still `straße` -- so the page cannot
 * decide the row's state itself and has to read the server's answer back. */
const projectInfo = (blocked: boolean): ProjectSkillsInfo => ({
  projectDir: '/work/raven',
  enabled: true,
  skills: [{
    name: 'Straße',
    description: 'Street helper',
    source: 'project',
    path: '/work/raven/.agents/skills/Straße/SKILL.md',
    always: false,
    hub: false,
    hub_id: '',
    blocked,
  }],
})

describe('blocking a project skill', () => {
  it('re-reads the rows instead of folding the name in the page', async () => {
    document.body.innerHTML = PAGE_SHELL
    const calls: string[] = []
    /* Stands in for the gateway. The real match is Python's casefold, proved
       against the handler itself in tests/test_rpc_skills.py
       (test_project_list_reports_a_block_written_with_another_spelling); the
       fixture only needs the pair that differs from toLowerCase here. */
    const casefold = (name: string): string => name.replace(/ß/g, 'ss').toLowerCase()
    let blocklist: string[] = []
    const projectSkills = vi.fn(async (dir: string) => {
      calls.push(`list:${dir}`)
      return projectInfo(blocklist.includes(casefold('Straße')))
    })
    const blockSkill = vi.fn(async (name: string, blocked: boolean) => {
      calls.push(`block:${name}:${blocked}`)
      const folded = casefold(name)
      blocklist = blocked ? [...blocklist, folded] : blocklist.filter((n) => n !== folded)
      return snap()
    })
    setSources({ skillsTools: sourceOf({ blockSkill, projectSkills }) })

    await store.loadProjectSkills('/work/raven')
    expect(store.get().projectInfo?.skills[0]?.blocked).toBe(false)

    await store.toggleSkillBlocked('Straße', true)

    /* The page sent the spelling it draws, and then asked the server what the
       rows say -- the fold that turns STRASSE into Straße happened there. */
    expect(calls.filter((call) => call.startsWith('block:'))).toEqual(['block:Straße:true'])
    expect(projectSkills).toHaveBeenCalledTimes(2)
    expect(store.get().projectInfo?.skills[0]).toMatchObject({ name: 'Straße', blocked: true })
  })

  it('drops a project-list answer that belongs to an older flip', async () => {
    document.body.innerHTML = PAGE_SHELL
    const answers: Array<(info: ProjectSkillsInfo) => void> = []
    const projectSkills = vi.fn(() => new Promise<ProjectSkillsInfo>((resolve) => { answers.push(resolve) }))
    setSources({ skillsTools: sourceOf({ blockSkill: async () => snap(), projectSkills }) })

    const answer = (index: number, info: ProjectSkillsInfo): void => {
      const resolve = answers[index]
      if (!resolve) throw new Error(`no pending project_list read #${index}`)
      resolve(info)
    }

    const seeded = store.loadProjectSkills('/work/raven')
    answer(0, projectInfo(false))
    await seeded

    const firstFlip = store.toggleSkillBlocked('Straße', true)
    const secondFlip = store.toggleSkillBlocked('other-skill', false)
    await vi.waitFor(() => expect(answers.length).toBe(3))

    /* The newer flip's answer lands first; the older one arrives after it and
       must not put the rows it read back. */
    answer(2, projectInfo(true))
    answer(1, projectInfo(false))
    await Promise.all([firstFlip, secondFlip])

    expect(store.get().projectInfo?.skills[0]?.blocked).toBe(true)
  })

  it('re-reads the rows only for a write that landed while a project is open', async () => {
    document.body.innerHTML = PAGE_SHELL
    const projectSkills = vi.fn(async () => projectInfo(false))
    /* The write is what a page cannot fake: `run` swallows the error and
       answers false, and a failed write leaves the rows as they were. */
    let refuse = false
    const blockSkill = vi.fn(async () => {
      if (refuse) throw new Error('write refused')
      return snap()
    })
    setSources({ skillsTools: sourceOf({ blockSkill, projectSkills }) })

    await store.loadProjectSkills('/work/raven')
    projectSkills.mockClear()

    refuse = true
    expect(await store.toggleSkillBlocked('Straße', true)).toBe(false)
    expect(projectSkills).not.toHaveBeenCalled()

    refuse = false
    expect(await store.toggleSkillBlocked('Straße', true)).toBe(true)
    expect(projectSkills).toHaveBeenCalledWith('/work/raven')

    await store.selectProjectDir(null)
    projectSkills.mockClear()
    expect(await store.toggleSkillBlocked('Straße', false)).toBe(true)
    expect(projectSkills).not.toHaveBeenCalled()
  })
})

describe('project picker ownership', () => {
  it('switches the open picker to the panel or dialog that asked for it', () => {
    store.togglePicker('all')
    expect(store.get()).toMatchObject({ pickerOpen: true, pickerOwner: 'all' })
    store.togglePicker('install')
    expect(store.get()).toMatchObject({ pickerOpen: true, pickerOwner: 'install' })
    store.togglePicker('install')
    expect(store.get()).toMatchObject({ pickerOpen: false, pickerOwner: null })
  })
})

describe('the Skillhub shelf', () => {
  it('discards a search started before an uninstall in All', async () => {
    const installed = hubRow('tool', { installed: true, installed_name: 'tool' })
    let release!: (answer: HubSearch) => void
    const hubSearch = vi.fn(async () => hubAnswer([hubRow('tool')]))
      .mockImplementationOnce(() => new Promise<HubSearch>((resolve) => { release = resolve }))
    setSources({ skillsTools: sourceOf({ hubSearch }) })

    const pending = store.hubLoad()
    await store.uninstallSkill('tool')
    release(hubAnswer([installed]))
    await pending
    expect(store.get().hubLoaded).toBe(false)
    store.setView('hub')
    await vi.waitFor(() => expect(store.get().hubItems[0]?.installed).toBe(false))
    expect(hubSearch).toHaveBeenCalledTimes(2)
  })

  it('does not claim a removal when reloading the shelf fails', async () => {
    const item = hubRow('tool', { installed: true, installed_name: 'tool' })
    const hubSearch = vi.fn<SkillsToolsSource['hubSearch']>()
      .mockResolvedValueOnce(hubAnswer([item]))
      .mockRejectedValueOnce(new Error('offline'))
    const hubRemove = async () => ({ removed: true, name: 'tool', scope: 'global' as const })
    setSources({ skillsTools: sourceOf({ hubSearch, hubRemove }) })

    await store.hubLoad()
    expect(await store.removeHubSkill(item, hubCopies(item, [], null))).toBe(false)
    expect(store.get().hubItems).toEqual([])
    expect(store.get().hubErr).toBe('offline')
  })

  it('reads back which of two same-named entries survived global removal', async () => {
    const market = hubRow('market', { name: 'tool', installed: true, installed_name: 'tool' })
    const bundle = hubRow('bundle', { name: 'tool', installed: true, installed_name: 'tool' })
    const hubSearch = vi.fn(async () => hubAnswer([market, hubRow('bundle', { name: 'tool' })]))
      .mockResolvedValueOnce(hubAnswer([market, bundle]))
    const hubRemove = vi.fn(async () => ({ removed: true, name: 'tool', scope: 'global' as const }))
    setSources({ skillsTools: sourceOf({ hubSearch, hubRemove }) })

    await store.hubLoad()
    await store.removeHubSkill(market, hubCopies(market, [], null))
    expect(hubRemove).toHaveBeenCalledWith({ name: 'tool', scope: 'global' })
    expect(hubSearch).toHaveBeenCalledTimes(2)
    expect(store.get().hubItems).toMatchObject([
      { id: 'market', installed: true, installed_name: 'tool' },
      { id: 'bundle', installed: false, installed_name: '' },
    ])
  })

  it('debounces a typed query into one search', async () => {
    vi.useFakeTimers()
    const hubSearch = vi.fn(async (query: HubQuery) => hubAnswer([hubRow('a')], { page: query.page ?? 1, limit: query.limit ?? 8 }))
    setSources({ skillsTools: sourceOf({ hubSearch }) })

    store.hubQuery('re')
    store.hubQuery('rev')
    store.hubQuery('review')
    expect(hubSearch).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(store.HUB_QUERY_DELAY_MS + 10)
    expect(hubSearch).toHaveBeenCalledTimes(1)
    expect(hubSearch).toHaveBeenCalledWith({ query: 'review', category: '', page: 1, limit: store.HUB_PAGE })
  })

  it('does not read the searched count before the first shelf search lands', async () => {
    let searched = 0
    let release!: (answer: HubSearch) => void
    const hubSearch = vi.fn(() => new Promise<HubSearch>((resolve) => { release = resolve }))
    const hubStats = vi.fn(async () => ({ searched, used: 0 }))
    setSources({ skillsTools: sourceOf({ hubSearch, hubStats }) })

    store.setView('hub')
    expect(hubSearch).toHaveBeenCalledTimes(1)
    expect(hubStats).not.toHaveBeenCalled()

    searched = 2
    release(hubAnswer([hubRow('a'), hubRow('b')]))
    await vi.waitFor(() => expect(store.get().hubStats).toEqual({ searched: 2, used: 0 }))
    expect(hubStats).toHaveBeenCalledTimes(1)
  })

  it('refreshes the searched count after search, category, refresh, and pagination', async () => {
    const searched = new Set<string>()
    const batches = [
      [hubRow('a'), hubRow('b')],
      [hubRow('c')],
      [hubRow('d')],
      [hubRow('e')],
      [hubRow('f')],
    ]
    let request = 0
    const hubSearch = vi.fn(async () => {
      const rows = batches[request] ?? []
      request += 1
      for (const row of rows) searched.add(row.id)
      return hubAnswer(rows, { total: 99 })
    })
    const hubStats = vi.fn(async () => ({ searched: searched.size, used: 0 }))
    setSources({ skillsTools: sourceOf({ hubSearch, hubStats }) })

    await store.hubLoad()
    expect(store.get().hubStats).toEqual({ searched: 2, used: 0 })

    store.hubCategory('SECURITY')
    await vi.waitFor(() => expect(store.get().hubStats).toEqual({ searched: 3, used: 0 }))

    store.hubReset()
    await vi.waitFor(() => expect(store.get().hubStats).toEqual({ searched: 4, used: 0 }))

    await store.hubLoad()
    expect(store.get().hubStats).toEqual({ searched: 5, used: 0 })

    await store.hubLoad(true)
    expect(store.get().hubStats).toEqual({ searched: 6, used: 0 })
  })

  it('appends the next page to the rows the first one answered', async () => {
    const hubSearch = vi.fn(async (query: HubQuery) => hubAnswer(
      query.page === 1 ? [hubRow('a')] : [hubRow('b')],
      { total: 2, page: query.page ?? 1, limit: query.limit ?? 8 },
    ))
    setSources({ skillsTools: sourceOf({ hubSearch }) })

    await store.hubLoad()
    expect(store.get().hubItems.map((i) => i.id)).toEqual(['a'])
    expect(store.get().hubMore).toBe(true)

    await store.hubLoad(true)
    expect(store.get().hubItems.map((i) => i.id)).toEqual(['a', 'b'])
    expect(store.get().hubMore).toBe(false)
  })

  it('drops an answer that belongs to a search it has superseded', async () => {
    const answers: Array<(answer: HubSearch) => void> = []
    const hubSearch = vi.fn(() => new Promise<HubSearch>((resolve) => { answers.push(resolve) }))
    setSources({ skillsTools: sourceOf({ hubSearch }) })

    const first = store.hubLoad()
    store.set({ hubCat: 'DEV' })
    const second = store.hubLoad()
    expect(hubSearch).toHaveBeenCalledTimes(2)

    answers[1]!(hubAnswer([hubRow('b')]))
    answers[0]!(hubAnswer([hubRow('a')]))
    await Promise.all([first, second])

    expect(store.get().hubItems.map((i) => i.id)).toEqual(['b'])
  })

  it('patches the row a write changed instead of refetching the page', async () => {
    const hubInstall = vi.fn(async (ask: { id: string; scope: 'global' | 'project' }) => ({
      name: 'code-review',
      path: '~/.raven/workspace/skills/code-review',
      files: ['SKILL.md'],
      skipped: [],
      replaced: false,
      size_bytes: 2048,
      install_count: 0,
      scope: ask.scope,
    }))
    const hubSearch = vi.fn(async () => hubAnswer([hubRow('sh-code-review', { name: 'code-review' })]))
    setSources({ skillsTools: sourceOf({ hubSearch, hubInstall }) })

    await store.hubLoad()
    store.openHubInstall('sh-code-review')
    expect(await store.installHubSkill(true)).toBe(true)

    expect(hubInstall).toHaveBeenCalledWith({ id: 'sh-code-review', scope: 'global' })
    expect(store.get().hubItems[0]).toMatchObject({ installed: true, installed_name: 'code-review' })
    expect(hubSearch).toHaveBeenCalledTimes(1)
    expect(store.get().hubInstallId).toBe('')
  })

  it('keeps a failed install error on the dialog and clears it when closed', async () => {
    const hubInstall = vi.fn(async () => { throw new Error('disk full') })
    const hubSearch = vi.fn(async () => hubAnswer([hubRow('sh-code-review', { name: 'code-review' })]))
    setSources({ skillsTools: sourceOf({ hubSearch, hubInstall }) })

    await store.hubLoad()
    store.openHubInstall('sh-code-review')
    expect(await store.installHubSkill(true)).toBe(false)

    expect(store.get().hubInstallId).toBe('sh-code-review')
    expect(store.get().hubInstallErr).toContain('disk full')

    store.closeHubInstall()
    expect(store.get().hubInstallErr).toBe('')
  })

  /* `project_list` names a skill's SKILL.md, so the directory a removal has to
     name is that file's parent -- not the file. */
  it('names a project copy by the directory its SKILL.md sits in', async () => {
    document.body.innerHTML = PAGE_SHELL
    const hubRemove = vi.fn(async () => ({ removed: true, name: 'Straße', scope: 'project' as const }))
    const projectSkills = vi.fn(async () => ({ ...projectInfo(false), skills: [projectRow()] }))
    setSources({ skillsTools: sourceOf({ hubRemove, projectSkills }) })

    await store.loadProjectSkills('/work/raven')
    const item = hubRow('sh-strasse', { name: 'Straße' })
    const copies = hubCopies(item, store.get().projectInfo?.skills ?? [], '/work/raven')

    expect(copies).toEqual({ global: false, project: true, projectName: 'Straße', projectConflict: false })
    expect(await store.removeHubSkill(item, copies)).toBe(true)
    expect(hubRemove).toHaveBeenCalledWith({ name: 'Straße', scope: 'project', projectDir: '/work/raven' })
  })

  it('does not claim a hand-written or differently-owned project skill as this entry', () => {
    const item = hubRow('sh-strasse', { name: 'Straße' })
    const handWritten = projectRow({ hub: false, hub_id: '' })
    const otherHub = projectRow({ hub_id: 'sh-other' })

    expect(hubCopies(item, [handWritten], '/work/raven')).toEqual({
      global: false,
      project: false,
      projectName: '',
      projectConflict: true,
    })
    expect(hubCopies(item, [otherHub], '/work/raven')).toEqual({
      global: false,
      project: false,
      projectName: '',
      projectConflict: true,
    })
    expect(hubConflict(item, 'project', hubCopies(item, [handWritten], '/work/raven'), new Set())).toBe(true)
    expect(hubConflict(item, 'project', hubCopies(item, [projectRow()], '/work/raven'), new Set())).toBe(false)
  })

  it('ignores a project skill found in an ancestor .agents/skills directory', () => {
    const item = hubRow('sh-strasse', { name: 'Straße' })
    const ancestor = projectRow({ path: '/work/repo/.agents/skills/Straße/SKILL.md' })

    expect(hubCopies(item, [ancestor], '/work/repo/packages/app')).toEqual({
      global: false,
      project: false,
      projectName: '',
      projectConflict: false,
    })
  })

  it('maps the sanitised project directory back to the hub entry', () => {
    const item = hubRow('sh-my-skill', { name: 'My Skill!' })
    const row = projectRow({
      name: 'my-skill',
      hub_id: 'sh-my-skill',
      path: '/work/raven/.agents/skills/MySkill/SKILL.md',
    })

    expect(hubCopies(item, [row], '/work/raven')).toEqual({
      global: false,
      project: true,
      projectName: 'MySkill',
      projectConflict: false,
    })
  })

  it('only flags workspace skills as global directory conflicts', () => {
    const item = hubRow('sh-weather', { name: 'weather' })
    const copies = hubCopies(item, [], null)
    const other = ['builtin', 'localDirs', 'hub', 'my-package'].map((source) => skillRow('weather', { source }))
    expect(hubConflict(item, 'global', copies, globalSkillNames(other))).toBe(false)
    expect(hubConflict(item, 'global', copies, globalSkillNames([...other, skillRow('weather')]))).toBe(true)
  })

  it('checks the global conflict at the sanitised install directory', () => {
    const item = hubRow('sh-my-skill', { name: 'My Skill!' })
    const names = globalSkillNames([skillRow('MySkill')])

    expect(hubConflict(item, 'global', hubCopies(item, [], null), names)).toBe(true)
  })

  it('treats differently cased project paths and skill directories as the same target on Windows', () => {
    withHostPlatform('windows', () => {
      const item = hubRow('sh-demo', { name: 'demo-skill' })
      const owned = projectRow({
        name: 'Demo-Skill',
        hub_id: 'sh-demo',
        path: 'C:\\repo\\.agents\\skills\\Demo-Skill\\SKILL.md',
      })
      const handmade = projectRow({
        name: 'Demo-Skill',
        hub: false,
        hub_id: '',
        path: 'c:\\repo\\.agents\\skills\\Demo-Skill\\SKILL.md',
      })

      expect(hubCopies(item, [owned], 'c:\\repo')).toEqual({
        global: false,
        project: true,
        projectName: 'Demo-Skill',
        projectConflict: false,
      })
      const clash = hubCopies(item, [handmade], 'c:\\repo')
      expect(clash).toEqual({
        global: false,
        project: false,
        projectName: '',
        projectConflict: true,
      })
      expect(hubConflict(item, 'project', clash, new Set())).toBe(true)
      const names = globalSkillNames([skillRow('Demo-Skill')])
      expect(hubConflict(item, 'global', hubCopies(item, [], 'c:\\repo'), names)).toBe(true)
    })
  })

  it('keeps differently cased project paths and skill directories distinct on POSIX hosts', () => {
    withHostPlatform('linux', () => {
      const item = hubRow('sh-demo', { name: 'demo-skill' })
      const owned = projectRow({
        name: 'Demo-Skill',
        hub_id: 'sh-demo',
        path: 'C:\\repo\\.agents\\skills\\Demo-Skill\\SKILL.md',
      })
      const handmade = projectRow({
        name: 'Demo-Skill',
        hub: false,
        hub_id: '',
        path: 'c:\\repo\\.agents\\skills\\Demo-Skill\\SKILL.md',
      })

      expect(hubCopies(item, [owned], 'c:\\repo')).toEqual({
        global: false,
        project: false,
        projectName: '',
        projectConflict: false,
      })
      expect(hubCopies(item, [handmade], 'c:\\repo')).toEqual({
        global: false,
        project: false,
        projectName: '',
        projectConflict: false,
      })
      const names = globalSkillNames([skillRow('Demo-Skill')])
      expect(hubConflict(item, 'global', hubCopies(item, [], 'c:\\repo'), names)).toBe(false)
    })
  })

  it('clears another same-named entry when an install overwrites its directory', async () => {
    const hubInstall = vi.fn(async (ask: { id: string; scope: 'global'; overwrite?: boolean }) => ({
      name: 'shared-skill',
      path: '~/.raven/workspace/skills/shared-skill',
      files: ['SKILL.md'],
      skipped: [],
      replaced: true,
      size_bytes: 2048,
      install_count: 0,
      scope: ask.scope,
    }))
    const rows = [
      hubRow('sh-old', { name: 'shared-skill', installed: true, installed_name: 'shared-skill' }),
      hubRow('sh-new', { name: 'shared-skill' }),
    ]
    setSources({ skillsTools: sourceOf({ hubSearch: async () => hubAnswer(rows, { total: 2 }), hubInstall }) })

    await store.hubLoad()
    store.openHubInstall('sh-new')
    store.setHubOverwrite(true)
    expect(await store.installHubSkill(true)).toBe(true)

    expect(store.get().hubItems.find((i) => i.id === 'sh-old')).toMatchObject({ installed: false, installed_name: '' })
    expect(store.get().hubItems.find((i) => i.id === 'sh-new')).toMatchObject({
      installed: true,
      installed_name: 'shared-skill',
    })
  })

  it('turns a server-side directory conflict into an overwrite choice', async () => {
    const hubInstall = vi.fn(async (ask: { id: string; scope: 'global' | 'project'; overwrite?: boolean }) => {
      if (!ask.overwrite) {
        throw Object.assign(new Error('a local skill named MySkill already exists; enable overwrite to replace it'), {
          data: { detail: 'a local skill named MySkill already exists; enable overwrite to replace it', conflict: true },
        })
      }
      return {
        name: 'MySkill',
        skill_name: 'my-skill',
        path: '~/.raven/workspace/skills/MySkill',
        files: ['SKILL.md'],
        skipped: [],
        replaced: true,
        size_bytes: 2048,
        install_count: 0,
        scope: ask.scope,
      }
    })
    const hubSearch = vi.fn(async () => hubAnswer([hubRow('sh-my-skill', { name: 'My Skill!' })]))
    setSources({ skillsTools: sourceOf({ hubSearch, hubInstall }) })

    await store.hubLoad()
    store.openHubInstall('sh-my-skill')
    expect(await store.installHubSkill(true)).toBe(false)
    expect(store.get().hubInstallId).toBe('sh-my-skill')
    expect(store.get().hubInstallConflict).toBe(true)

    store.setHubOverwrite(true)
    expect(await store.installHubSkill(true)).toBe(true)
    expect(hubInstall).toHaveBeenLastCalledWith({ id: 'sh-my-skill', scope: 'global', overwrite: true })
    expect(store.get().hubInstallConflict).toBe(false)
  })

  it('blocks the installed skill by the frontmatter name the registry uses', async () => {
    const blockSkill = vi.fn(async () => snap())
    const hubInstall = vi.fn(async (ask: { id: string; scope: 'global' | 'project' }) => ({
      name: 'MySkill',
      skill_name: 'my-skill',
      path: '~/.raven/workspace/skills/MySkill',
      files: ['SKILL.md'],
      skipped: [],
      replaced: false,
      size_bytes: 2048,
      install_count: 0,
      scope: ask.scope,
    }))
    const hubSearch = vi.fn(async () => hubAnswer([hubRow('sh-my-skill', { name: 'My Skill!' })]))
    setSources({ skillsTools: sourceOf({ blockSkill, hubInstall, hubSearch }) })

    await store.hubLoad()
    store.openHubInstall('sh-my-skill')
    expect(await store.installHubSkill(false)).toBe(true)
    expect(blockSkill).toHaveBeenCalledWith('my-skill', true)
  })

  it('resolves the blocklist name from the refreshed rows when an install omits it', async () => {
    const blockSkill = vi.fn(async () => snap())
    let installed = false
    const load = vi.fn(async () => {
      const base = snap()
      return installed
        ? { ...base, skills: [...base.skills, skillRow('my-skill', { hub: true, hub_id: 'sh-my-skill' })] }
        : base
    })
    const hubInstall = vi.fn(async (ask: { id: string; scope: 'global' | 'project' }) => {
      installed = true
      return {
        name: 'MySkill',
        path: '~/.raven/workspace/skills/MySkill',
        files: ['SKILL.md'],
        skipped: [],
        replaced: false,
        size_bytes: 2048,
        install_count: 0,
        scope: ask.scope,
      }
    })
    const hubSearch = vi.fn(async () => hubAnswer([hubRow('sh-my-skill', { name: 'My Skill!' })]))
    setSources({ skillsTools: sourceOf({ blockSkill, hubInstall, hubSearch, load }) })

    await store.hubLoad()
    store.openHubInstall('sh-my-skill')
    expect(await store.installHubSkill(false)).toBe(true)
    expect(blockSkill).toHaveBeenCalledWith('my-skill', true)
  })
})
