/* The skill hub, as much of it as the offline canvas carries.
 *
 * Ten rows behind `skillhub.search` and `skillhub.detail`, which is the market
 * the skills island draws. Installing one grows `ext.list`'s skill array the
 * same way the real hub does, so the installed shelf answers the change.
 */

import type { FixtureEnv, Fixtures, Wire } from '../fixtureTransport'
import type { ResultOf, SkillListRow } from '../generated'
import type { ExtFixture, ExtSkill } from './ext'

type Item = ResultOf<'skillhub.search'>['items'][number]

/* One catalogue row, in the few fields a hub entry is written with; the rest of
   the wire shape is filled in below, since a canned hub has no install counts
   or stars to report. */
interface Entry {
  id: string
  name: string
  category: string
  source: string
  source_url?: string
  quality_score: number
  tags: string[]
  description: string
}

const HUB_FIXTURE: Entry[] = [
  { id: 'sh-code-review', name: '代码审查清单', category: 'DEV', source: 'skillhub',
    quality_score: 0.92, tags: ['review', 'quality'],
    description: '按你团队的规矩审代码，而不是通用建议' },
  { id: 'sh-commit-doctor', name: 'commit-message-doctor', category: 'DEV', source: 'skillhub',
    quality_score: 0.88, tags: ['git', 'conventions'],
    description: '把改动整理成规范的提交信息，附带范围与理由' },
  { id: 'sh-sql-style', name: 'SQL 规范', category: 'DATA', source: 'skillhub',
    quality_score: 0.81, tags: ['sql'],
    description: '命名、缩进、禁用写法按你们的库来' },
  { id: 'sh-meeting-notes', name: '会议纪要格式', category: 'WRITING', source: 'skillhub',
    quality_score: 0.86, tags: ['notes'],
    description: '决议、责任人、截止时间三段式' },
  { id: 'sh-compete', name: '竞品调研方法', category: 'PRODUCTIVITY', source: 'skillhub',
    quality_score: 0.74, tags: ['research'],
    description: '一套做市场调研的步骤与输出格式' },
  { id: 'sh-pdf-extract', name: 'pdf-extractor', category: 'DOC-PROC', source: 'github/acme',
    source_url: 'https://example.com/pdf-extractor', quality_score: 0.79, tags: ['pdf', 'ocr'],
    description: '从 PDF 里抽结构化数据，表格也能对齐' },
  { id: 'sh-a11y-audit', name: 'a11y-audit', category: 'FRONTEND-UI', source: 'skillhub',
    quality_score: 0.83, tags: ['accessibility'],
    description: '按 WCAG 走查页面，输出可执行的修复清单' },
  { id: 'sh-incident-rb', name: 'incident-runbook', category: 'DEVOPS-INFRA', source: 'skillhub',
    quality_score: 0.9, tags: ['oncall'],
    description: '事故响应的分级、通报与复盘模板' },
  { id: 'sh-prompt-eval', name: 'prompt-eval', category: 'AI-ML', source: 'skillhub',
    quality_score: 0.77, tags: ['eval'],
    description: '给提示词跑一组回归用例，报告漂移' },
  { id: 'sh-threat-model', name: 'threat-model', category: 'SECURITY', source: 'skillhub',
    quality_score: 0.85, tags: ['security'],
    description: '按 STRIDE 给新功能画威胁模型' },
];

const DEFAULT_PROJECT_DIR = '/home/me/work/notes'

/* One row of a project pool. The two rows the canvas starts with carry an empty
   dir, which every project answers with, so a directory nobody installed into
   still has a section to draw; a row an install lands carries the directory it
   was asked for. */
interface ProjectSkill {
  dir: string
  name: string
  description: string
  hub: boolean
  hub_id: string
}

const PROJECT_SEED: ProjectSkill[] = [
  { dir: '', name: 'modern-web-guidance', hub: false, hub_id: '',
    description: 'Search modern HTML/CSS and client-side JS best practices before editing web UI.' },
  { dir: '', name: 'repo-release-check', hub: false, hub_id: '',
    description: 'Verify repo lint gates, i18n catalogue sync, and visual snapshots before opening a PR.' },
]

/* The gateway sorts with Python's `sorted`, which compares code points, while
   `<` and the default `sort` compare UTF-16 code units. The two disagree on a
   name holding an astral character beside a BMP one in U+E000..U+FFFF, where
   the high surrogate sorts before that BMP unit but after its code point --
   and the offline answer is meant to be the order a gateway sends. */
export const byCodePoint = (a: string, b: string): number => {
  const left = Array.from(a, (ch) => ch.codePointAt(0) ?? 0)
  const right = Array.from(b, (ch) => ch.codePointAt(0) ?? 0)
  const shared = Math.min(left.length, right.length)
  for (let i = 0; i < shared; i += 1) {
    const l = left[i] ?? 0
    const r = right[i] ?? 0
    if (l !== r) {
      return l - r
    }
  }
  return left.length - right.length
}

export interface SkillhubFixture {
  fixtures: Fixtures
}

export function createSkillhub(env: FixtureEnv, ext: ExtFixture): SkillhubFixture {
  /* The settings page's switch list. Both sides hold the fixture's own names,
     so an exact lookup is the whole match here; the live gateway trims and
     casefolds, which this library has no reason to reproduce. */
  const blocklist = ext.skills.filter((s) => s.blocked).map((s) => s.name)
  const projectRows: ProjectSkill[] = PROJECT_SEED.map((row) => ({ ...row }))
  /* What the cumulative counts answer: the hub entries a search has surfaced.
     Nothing on this canvas runs an agent, so no skill is ever used. */
  const searched = new Set<string>()

  const inProject = (row: ProjectSkill, dir: string): boolean => !row.dir || row.dir === dir
  const target = (scope: 'global' | 'project', dir: string, name: string) => {
    const rows: Array<ExtSkill | ProjectSkill> = scope === 'project' ? projectRows : ext.skills
    const at = rows.findIndex((row) => row.name === name
      && ('dir' in row ? inProject(row, dir) : row.source === 'workspace'))
    return { rows, at, held: rows[at] }
  }

  /* Whether a row at the target is this entry's own copy. Anything else there
     -- a hand-written skill, or another hub entry under the same name -- is
     replaced only when the caller asked for it. */
  const owns = (row: ExtSkill | ProjectSkill, id: string): boolean => row.hub && row.hub_id === id

  const item = (e: Entry): Item => {
    const installed = ext.skills.find((s) => owns(s, e.id))
    return {
      id: e.id, skill_id: e.id, name: e.name, description: e.description,
      source: e.source, source_url: e.source_url || '', category: e.category,
      quality_score: e.quality_score, install_count: 0, github_star: 0,
      license: 'MIT', tags: e.tags, installed: !!installed,
      installed_name: installed ? installed.name : '',
    }
  }

  return {
    fixtures: {
      /* The registry's own view of an installed skill, for the settings
         detail: a body made of the row's own words, one file, and an install
         stamp on the hub-installed ones. */
      'skills.manage': (p): Wire<ResultOf<'skills.manage'>> => {
        /* The settings page's switch, which the live gateway answers through
           `set_skill_blocked`. The row it draws comes from `ext.list`, so the
           write has to land on the inventory this fixture shares, or the
           switch would snap back on the offline canvas. */
        if (p.action === 'block' || p.action === 'unblock') {
          const name = p.query || ''
          const blocked = p.action === 'block'
          const at = blocklist.indexOf(name)
          if (blocked && at < 0) blocklist.push(name)
          if (!blocked && at >= 0) blocklist.splice(at, 1)
          for (const s of ext.skills) if (s.name === name) s.blocked = blocked
          return { name, blocked, blocklist: [...blocklist] }
        }
        if (p.action === 'project_list') {
          const dir = p.project_dir || DEFAULT_PROJECT_DIR
          return {
            project_dir: dir,
            project_skills_enabled: true,
            project_skills: projectRows.filter((row) => inProject(row, dir)).map((row) => ({
              name: row.name,
              description: row.description,
              source: 'project',
              path: dir + '/.agents/skills/' + row.name + '/SKILL.md',
              always: false,
              hub: row.hub,
              hub_id: row.hub_id,
              blocked: blocklist.includes(row.name),
            })),
          }
        }
        if (p.action === 'open') return { opened: true }
        if (p.action === 'inspect') {
          if (p.project_dir) {
            return {
              info: {
                name: p.query || 'modern-web-guidance',
                description: 'Project-scoped skill loaded from .agents/skills.',
                category: 'project',
                path: `${p.project_dir}/.agents/skills/${p.query || 'modern-web-guidance'}/SKILL.md`,
                body: `# ${p.query || 'modern-web-guidance'}\n\nProject-scoped skill loaded from \`.agents/skills\`.\n`,
                files: ['SKILL.md'],
                always: false,
                hub: false,
                hub_id: '',
                install: null,
              },
            }
          }
          const s = ext.skills.find((x) => x.name === p.query)
          if (!s) return { info: {} }
          return {
            info: {
              name: s.name, description: s.description, path: `~/.raven/workspace/skills/${s.name}`,
              body: `# ${s.name}\n\n${s.description}\n`, files: ['SKILL.md'], source: s.source, always: s.always,
              hub: s.hub, hub_id: s.hub_id,
              install: s.hub
                ? { installed_at: new Date(env.now()).toISOString(), version: 'v1', trigger: 'use_skill', source: 'skillhub', score_safety: 0.9 }
                : null,
            },
          }
        }
        /* One registry pass feeds both views: a skill lands in the bucket its
           own `source` names -- the way the live listing pairs bucket and row
           -- and both levels are sorted. `rows` rides only behind the
           `include_rows` opt-in, as the contract's default answer keeps the
           bare-name shape alone. `__proto__` is a legal directory name, so a
           bucket cannot be a plain object; a Map keeps every name an ordinary
           key, and `Object.fromEntries` below writes it as data. */
        const listed = [...ext.skills].sort((a, b) => byCodePoint(a.name, b.name))
        const skills = new Map<string, string[]>()
        const rows = new Map<string, SkillListRow[]>()
        for (const s of listed) {
          const names = skills.get(s.source) ?? []
          names.push(s.name)
          skills.set(s.source, names)
          const skillRows = rows.get(s.source) ?? []
          skillRows.push({ blocked: s.blocked, name: s.name, source: s.source })
          rows.set(s.source, skillRows)
        }
        const sources = [...skills.keys()].sort(byCodePoint)
        const ordered = <T>(map: Map<string, T[]>): Record<string, T[]> =>
          Object.fromEntries(sources.map((source) => [source, map.get(source) ?? []]))
        const answer: ResultOf<'skills.manage'> = { skills: ordered(skills) }
        if (p.include_rows) {
          answer.rows = ordered(rows)
        }
        return answer
      },
      'skillhub.search': (p) => {
        const q = (p.query || '').toLowerCase()
        const rows = HUB_FIXTURE.filter((x) => (!p.category || x.category === p.category)
          && (!q || (x.name + ' ' + x.description).toLowerCase().includes(q)))
        const limit = p.limit || 24
        const page = p.page || 1
        const from = (page - 1) * limit
        const items = rows.slice(from, from + limit).map(item)
        for (const row of items) searched.add(row.id)
        return {
          items,
          total: rows.length, page, limit, base_url: 'https://example.invalid/skills',
        }
      },
      'skillhub.detail': (p) => {
        const e = HUB_FIXTURE.find((h) => h.id === p.id)
        if (!e) throw new Error('no skill ' + p.id)
        return {
          ...item(e),
          files: ['SKILL.md'], skill_md: '# ' + e.name + '\n\n' + e.description,
          body_tokens: 1200, subscores: { utility: 8, robustness: 7, safety: 9, flags: [] },
        }
      },
      'skillhub.install': (p) => {
        const e = HUB_FIXTURE.find((h) => h.id === p.id)
        if (!e) throw new Error('no skill ' + p.id)
        const scope = p.scope === 'project' ? 'project' : 'global'
        const dir = p.project_dir || DEFAULT_PROJECT_DIR
        const { at, held } = target(scope, dir, e.name)
        if (held && !owns(held, e.id) && !p.overwrite) {
          throw new Error('a skill named ' + e.name + ' already exists in ' + scope + '; enable overwrite to replace it')
        }
        if (held) {
          held.description = e.description
          held.hub = true
          held.hub_id = e.id
        } else if (scope === 'project') {
          projectRows.push({ dir, name: e.name, description: e.description, hub: true, hub_id: e.id })
        } else {
          ext.skills.push({ name: e.name, description: e.description, source: 'workspace',
            always: false, hub: true, hub_id: e.id, blocked: false })
        }
        return {
          name: e.name,
          skill_name: e.name,
          path: scope === 'project'
            ? dir + '/.agents/skills/' + e.name
            : '~/.raven/workspace/skills/' + e.name,
          files: ['SKILL.md'],
          skipped: [], replaced: at >= 0, size_bytes: 1200, install_count: 0, scope,
        }
      },
      'skillhub.remove': (p) => {
        const scope = p.scope === 'project' ? 'project' : 'global'
        const dir = p.project_dir || DEFAULT_PROJECT_DIR
        const { rows, at, held } = target(scope, dir, p.name)
        if (!held) throw new Error('no such installed skill: ' + p.name)
        if (!held.hub) throw new Error('that skill was not installed from the hub, so it is not removed here')
        rows.splice(at, 1)
        return { removed: true, name: p.name, scope }
      },
      'skillhub.stats': () => ({ searched: searched.size, used: 0 }),
    },
  }
}
