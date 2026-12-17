/* The names the memory page puts on what it reads: the four memory kinds and
 * the available backends, each with the catalogue keys it is shown by. The
 * banner's counts, the list column and the source switch all read these, so a
 * kind or a backend is named the same way wherever it appears.
 */

import type { MemKind, MemStats } from './types'

type Count = 'episodes' | 'profiles' | 'agent_cases' | 'agent_skills'

export const MEM_KINDS: Array<{ kind: MemKind; tab: string; hint: string; stat: Count & keyof MemStats }> = [
  { kind: 'episode', tab: 'gui.mem.tab_episode', hint: 'gui.mem.hint_episode', stat: 'episodes' },
  { kind: 'profile', tab: 'gui.mem.tab_profile', hint: 'gui.mem.hint_profile', stat: 'profiles' },
  { kind: 'agent_case', tab: 'gui.mem.tab_case', hint: 'gui.mem.hint_case', stat: 'agent_cases' },
  { kind: 'agent_skill', tab: 'gui.mem.tab_skill', hint: 'gui.mem.hint_skill', stat: 'agent_skills' },
]

/* A missing plugin keeps its segment so the reader can find out how to install it. */
export const BACKENDS: Array<{ name: string; label: string }> = [
  { name: 'everos', label: 'gui.mem.src_local' },
  { name: 'everos-cloud', label: 'gui.mem.src_cloud' },
  { name: 'everme', label: 'gui.mem.src_everme' },
]
