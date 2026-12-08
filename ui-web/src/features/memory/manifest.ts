/* The memory domain, as the page registers it.
 *
 * One declaration per domain, read by src/main.tsx (which mounts the roots) and
 * by the two gates that hold the page's tables complete
 * (scripts/gates/domain-shape.test.mjs, domain-registration.test.mjs).
 */
import { MemoryApp } from './MemoryPage'

import type { DomainManifest } from '../manifests'

export const manifest: DomainManifest = {
  domain: 'memory',
  /* `mem*` on every class this domain alone names, but the unprefixed few
     scripts/check-class-namespace.mjs pins in LEGACY_LOCAL. */
  cssPrefix: 'mem',
  /* A module page (state/pages.ts): src/main.tsx mounts this island into the
     page's body box, #memoryBody. */
  page: 'memoryPage',
  sources: ['memory'],
  root: MemoryApp,
}
