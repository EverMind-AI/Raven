/* A hover label around a control that can be disabled.
 *
 * Browsers may drop pointer events aimed at disabled form controls, so the
 * shared hover pill ([data-tip]) has nothing to follow there. The label sits
 * on this enabled wrapper instead, which covers the control and takes the
 * pointer in its place. The control keeps its own classes, roles and
 * accessible name.
 */
import type { JSX, ReactNode } from 'react'

export function TipWrap({ tip, wrap = false, children }: {
  tip?: string
  wrap?: boolean
  children: ReactNode
}): JSX.Element {
  return (
    <span
      className="tip-wrap"
      data-tip={tip || undefined}
      data-tip-wrap={wrap ? '' : undefined}
      /* A press that lands on this box came through a disabled child. It stops
         here, as it did on the disabled control, rather than reaching a
         clickable row behind the wrapper. */
      onClick={(e) => {
        if (e.target === e.currentTarget) e.stopPropagation()
      }}
      onDoubleClick={(e) => {
        if (e.target === e.currentTarget) e.stopPropagation()
      }}
    >
      {children}
    </span>
  )
}
