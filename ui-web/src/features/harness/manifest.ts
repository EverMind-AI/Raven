/* Register the harness workbench as a Raven module page. */
import { HarnessApp } from './HarnessPage'

import type { DomainManifest } from '../manifests'

export const manifest: DomainManifest = {
  domain: 'harness',
  page: 'harnessPage',
  sources: [],
  root: HarnessApp,
}
