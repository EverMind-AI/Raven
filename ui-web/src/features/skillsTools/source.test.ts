// @vitest-environment happy-dom
/* The Skills & Tools source's project seam: `project_list` rows keep the hub
   ownership the server answers, so a hub copy in a project is recognised as
   installed rather than drawn as a name clash. */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { fakeGateway, loadPart } from '../../../scripts/module-harness.mjs'
import { hubCopies } from './hub'

import type { HubItem } from './types'

type SourceModule = typeof import('./source')

const ITEM: HubItem = {
  id: 'sh-sql-style',
  skill_id: 'sh-sql-style',
  name: 'sql-style',
  description: 'Format SQL',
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
}

async function loadProjectAnswer(answer: unknown): Promise<SourceModule> {
  const mod = await loadPart(() => import('./source')) as SourceModule
  await fakeGateway(async (method: string) => {
    if (method === 'skills.manage') return answer
    return {}
  })
  return mod
}

afterEach(() => { vi.restoreAllMocks() })

describe('skillsTools source', () => {
  it('keeps hub ownership on project rows so the shelf sees a project copy as installed', async () => {
    const mod = await loadProjectAnswer({
      project_dir: '/work/raven',
      project_skills_enabled: true,
      project_skills: [{
        name: 'sql-style',
        description: 'Format SQL',
        source: 'project',
        path: '/work/raven/.agents/skills/sql-style/SKILL.md',
        always: false,
        hub: true,
        hub_id: 'sh-sql-style',
        blocked: false,
      }],
    })

    const info = await mod.skillsToolsSource.projectSkills!('/work/raven')

    expect(info.skills[0]).toMatchObject({ hub: true, hub_id: 'sh-sql-style' })
    expect(hubCopies(ITEM, info.skills, '/work/raven')).toEqual({
      global: false,
      project: true,
      projectName: 'sql-style',
      projectConflict: false,
    })
  })

  it('treats a row without hub fields as hand-written', async () => {
    const mod = await loadProjectAnswer({
      project_dir: '/work/raven',
      project_skills_enabled: true,
      project_skills: [{
        name: 'sql-style',
        description: 'Hand-written copy',
        path: '/work/raven/.agents/skills/sql-style/SKILL.md',
      }],
    })

    const info = await mod.skillsToolsSource.projectSkills!('/work/raven')

    expect(info.skills[0]).toMatchObject({ hub: false, hub_id: '' })
    expect(hubCopies(ITEM, info.skills, '/work/raven')).toEqual({
      global: false,
      project: false,
      projectName: '',
      projectConflict: true,
    })
  })
})
