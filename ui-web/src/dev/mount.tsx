/**
 * Mounts the motion tuning panel at the body, in its own root.
 *
 * Its own root rather than a portal from `App`: the panel outlives no page
 * state and belongs to no island, and a root of its own keeps it out of the
 * render tree the product's own reconciler owns. The import that reaches this
 * file is behind `import.meta.env.PROD` in main.tsx, so the shipped page never
 * loads it.
 */
import { createRoot } from 'react-dom/client'

import { MotionPanel } from './MotionPanel'

export function mountMotionPanel(): void {
  const host = document.createElement('div')
  host.id = 'motionPanel'
  document.body.appendChild(host)
  // Tuning an open overlay must not trigger the page's outside-click handlers.
  window.addEventListener('pointerdown', (event) => {
    if (event.target instanceof Node && host.contains(event.target)) event.stopPropagation()
  }, true)
  createRoot(host).render(<MotionPanel />)
}
