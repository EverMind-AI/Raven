/**
 * The entrance tuning panel: one tab per preset the product uses, one row per
 * value, every row a slider that moves the motion tokens the components read.
 *
 * Dev-only. `main.tsx` reaches it through a dynamic import guarded by
 * `import.meta.env.PROD`, so the production bundle carries none of it.
 *
 * What it writes is CSS custom properties on the root element -- the same
 * tokens page.css declares -- so a slider moves the real components on the
 * page rather than a copy of them. Copy puts the tuned values back in page.css
 * token syntax.
 */
import { useEffect, useRef, useState } from 'react'

import { fallbackBezier, overshootPercent, sampleSpring, settleSeconds } from './spring'

import type { JSX } from 'react'

interface Row {
  /** The token this row writes. */
  readonly token: string
  readonly label: string
  /** What the value means, shown beside the number. */
  readonly unit?: string
  readonly min: number
  readonly max: number
  readonly step: number
  readonly value: number
  /** Rendered into the token; a number needs its unit appended. */
  readonly render: (v: number) => string
  /** A duration keeps its `calc(... * var(--speed, 1))` wrapper, so the panel's
   *  slow-motion factor still scales a row the user has moved. */
  readonly timed?: boolean
  /** Shown as the number, when it differs from the stored value. */
  readonly show?: (v: number) => string
}

interface Tab {
  readonly id: string
  readonly label: string
  readonly note: string
  readonly rows: readonly Row[]
}

const ms = (v: number): string => `${Math.round(v)}ms`
const px = (v: number): string => `${Number(v.toFixed(1))}px`
const ratio = (v: number): string => String(Number(v.toFixed(2)))
/* What a duration token holds: the page's own `calc()` shape, so `--speed`
   keeps working on a row this panel has written. */
const timed = (v: number): string => `calc(${ms(v)} * var(--speed, 1))`

/* A spring row writes a whole timing function, so its sliders are stiffness
   and damping and the token is derived from them. */
interface SpringRow {
  readonly token: string
  readonly label: string
  readonly stiffness: number
  readonly damping: number
  /** The scale the element starts from, which is what makes the overshoot the
   *  reader sees a share of the end size rather than of the travel. */
  readonly startScale: number
}

const SPRINGS: readonly SpringRow[] = [
  { token: '--spring-panel', label: 'Panel', stiffness: 1028, damping: 43.6, startScale: 0.94 },
  { token: '--spring-window', label: 'Window', stiffness: 600, damping: 26, startScale: 0.78 },
  { token: '--spring-toast', label: 'Toast', stiffness: 600, damping: 30, startScale: 0.96 },
]

const TABS: readonly Tab[] = [
  {
    id: 'overlay',
    label: 'Overlays',
    note: 'Menus, popovers, tooltips: a small surface opened from a trigger.',
    rows: [
      { token: '--squash', label: 'Squash', min: 0.7, max: 1, step: 0.01, value: 0.86, render: ratio, show: ratio },
      { token: '--squash-across', label: 'Squash across', min: 0.85, max: 1, step: 0.01, value: 0.96, render: ratio, show: ratio },
      { token: '--offset', label: 'Offset', unit: 'px', min: 0, max: 16, step: 0.5, value: 6, render: px, show: px },
      { token: '--enter-slow', label: 'Duration', unit: 'ms', min: 120, max: 600, step: 10, value: 360, render: ms, timed: true, show: ms },
      { token: '--enter-fade', label: 'Opacity', unit: 'ms', min: 60, max: 360, step: 10, value: 170, render: ms, timed: true, show: ms },
      { token: '--exit', label: 'Exit', unit: 'ms', min: 80, max: 300, step: 10, value: 150, render: ms, timed: true, show: ms },
      { token: '--enter-fast', label: 'Tooltip', unit: 'ms', min: 80, max: 300, step: 10, value: 140, render: ms, timed: true, show: ms },
      { token: '--enter-fade-fast', label: 'Tooltip opacity', unit: 'ms', min: 40, max: 240, step: 10, value: 100, render: ms, timed: true, show: ms },
    ],
  },
  {
    id: 'submenu',
    label: 'Submenus',
    note: 'A menu opening to one side of the row that raised it.',
    rows: [
      { token: '--squash-sub', label: 'Squash', min: 0.7, max: 1, step: 0.01, value: 0.88, render: ratio, show: ratio },
      { token: '--squash-sub-across', label: 'Squash across', min: 0.85, max: 1, step: 0.01, value: 0.98, render: ratio, show: ratio },
      { token: '--offset-sub', label: 'Offset', unit: 'px', min: 0, max: 16, step: 0.5, value: 8, render: px, show: px },
    ],
  },
  {
    id: 'panel',
    label: 'Panels',
    note: 'Dialogs, drawers, tab panels, toasts: a surface that carries content.',
    rows: [
      { token: '--enter', label: 'Duration', unit: 'ms', min: 100, max: 500, step: 10, value: 240, render: ms, timed: true, show: ms },
      { token: '--expand', label: 'Height', unit: 'ms', min: 120, max: 600, step: 10, value: 280, render: ms, timed: true, show: ms },
      { token: '--stagger', label: 'Stagger', unit: 'ms', min: 0, max: 80, step: 5, value: 30, render: ms, timed: true, show: ms },
    ],
  },
]

const SPEED_KEY = 'raven.dev.motion.speed'

function readSpeed(): number {
  try {
    const v = Number(localStorage.getItem(SPEED_KEY))
    return v === 0.25 ? 0.25 : 1
  } catch {
    return 1
  }
}

function restart(element: HTMLElement, start: Record<string, string>): void {
  const style = element.style
  const previous = Object.keys(start).map((key) => [key, style.getPropertyValue(key), style.getPropertyPriority(key)] as const)
  for (const [key, value] of Object.entries(start)) style.setProperty(key, value, 'important')
  // Commit the starting frame before restoring the component's own motion.
  void element.offsetWidth
  for (const [key, value, priority] of previous) style.setProperty(key, value, priority)
}

export function MotionPanel(): JSX.Element {
  const [open, setOpen] = useState(false)
  const [tab, setTab] = useState(TABS[0]!.id)
  const [speed, setSpeed] = useState(readSpeed)
  const [values, setValues] = useState<Record<string, number>>({})
  const [springs, setSprings] = useState<Record<string, { k: number; c: number }>>({})
  const [copied, setCopied] = useState(false)
  const root = useRef<HTMLElement | null>(null)

  /* Every token this panel writes, in page.css's order, for Reset and Copy. */
  const allRows = TABS.flatMap((t) => t.rows)

  const write = (token: string, text: string): void => {
    ;(root.current ?? document.documentElement).style.setProperty(token, text)
  }
  /** A duration goes out wrapped, so `--speed` still scales it. */
  const writeRow = (row: Row, v: number): void => write(row.token, row.timed ? timed(v) : row.render(v))

  const applySpeed = (next: number): void => {
    setSpeed(next)
    /* A playback speed of 0.25x takes four times as long. */
    write('--speed', String(1 / next))
    try {
      localStorage.setItem(SPEED_KEY, String(next))
    } catch {
      /* Private mode: the factor lasts for this session only. */
    }
  }

  useEffect(() => {
    root.current = document.documentElement
    write('--speed', String(1 / speed))
    /* The panel is the last thing at the body and the page's own overlays are
       filed by state/portals.ts; nothing here takes a z step from them. */
    return () => {
      document.documentElement.style.removeProperty('--speed')
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const reset = (): void => {
    setValues({})
    setSprings({})
    const style = document.documentElement.style
    for (const { token } of [...allRows, ...SPRINGS]) style.removeProperty(token)
  }

  const tokenText = (): string => {
    const lines: string[] = []
    for (const row of allRows) {
      const v = values[row.token] ?? row.value
      lines.push(`  ${row.token}: ${row.timed ? timed(v) : row.render(v)};`)
    }
    for (const s of SPRINGS) {
      const value = getComputedStyle(document.documentElement).getPropertyValue(s.token).trim()
      lines.push(`  ${s.token}: ${value};`)
    }
    return lines.join('\n')
  }

  const copy = async (): Promise<void> => {
    try {
      await navigator.clipboard.writeText(`:root {\n${tokenText()}\n}`)
      setCopied(true)
      setTimeout(() => setCopied(false), 1400)
    } catch {
      /* Clipboard refused: the values are still on screen to read off. */
    }
  }

  /* Letting go of a slider replays what it moved: a value only reads as motion
     while something is moving, and dragging shows the end state. */
  const replay = (): void => {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches || document.documentElement.dataset.motion === 'off') return
    const overlays = ':is(.menu, .pop, .mpick, .chrome-navfly)[data-open="true"], .tipp[data-on="true"]'
    for (const el of document.querySelectorAll<HTMLElement>(overlays)) {
      const from = getComputedStyle(el).getPropertyValue('--enter-from').trim()
      if (from) restart(el, { transition: 'none', opacity: '0', transform: from })
    }
    const keyframes = '.lightbox, .lightbox img, .knowledge-scrim, .knowledge-sheet, .toast, .atile, .settings-panel, .skillsTools-panel, .extAgents-grid, .extAgents-empty'
    for (const el of document.querySelectorAll<HTMLElement>(keyframes)) {
      if (el.getClientRects().length && getComputedStyle(el).visibility === 'visible') restart(el, { animation: 'none' })
    }
  }

  if (!open) {
    return (
      <button className="mtune-fab" onClick={() => setOpen(true)} aria-label="Open the motion tuning panel">
        motion
      </button>
    )
  }

  const active = TABS.find((t) => t.id === tab) ?? TABS[0]!

  return (
    <aside className="mtune" aria-label="Motion tuning">
      <header className="mtune-hd">
        <b>Motion</b>
        <div className="mtune-speed" role="group" aria-label="Speed">
          <button aria-pressed={speed === 1} onClick={() => applySpeed(1)}>1x</button>
          <button aria-pressed={speed === 0.25} onClick={() => applySpeed(0.25)}>0.25x</button>
        </div>
        <button className="mtune-x" onClick={() => setOpen(false)} aria-label="Close">×</button>
      </header>

      <nav className="mtune-tabs" role="tablist">
        {TABS.map((t) => (
          <button key={t.id} role="tab" aria-selected={t.id === tab} onClick={() => setTab(t.id)}>{t.label}</button>
        ))}
        <button role="tab" aria-selected={tab === 'springs'} onClick={() => setTab('springs')}>Springs</button>
      </nav>

      <p className="mtune-note">{tab === 'springs' ? 'Stiffness and damping; the curve is sampled from them.' : active.note}</p>

      {tab === 'springs' ? (
        <div className="mtune-rows">
          {SPRINGS.map((s) => {
            const cur = springs[s.token] ?? { k: s.stiffness, c: s.damping }
            const set = (k: number, c: number): void => {
              setSprings((prev) => ({ ...prev, [s.token]: { k, c } }))
              write(s.token, springText(k, c))
            }
            return (
              <div className="mtune-spring" key={s.token}>
                <div className="mtune-spring-hd">
                  <span>{s.label}</span>
                  <code>{s.token}</code>
                  <b>{sizeOvershoot(cur.k, cur.c, s.startScale).toFixed(1)}% past</b>
                </div>
                <label className="mtune-row">
                  <span>Stiffness</span>
                  <input type="range" min={100} max={1600} step={10} value={cur.k}
                    onChange={(e) => set(Number(e.currentTarget.value), cur.c)} onPointerUp={replay} />
                  <output>{cur.k}</output>
                </label>
                <label className="mtune-row">
                  <span>Damping</span>
                  <input type="range" min={8} max={90} step={0.5} value={cur.c}
                    onChange={(e) => set(cur.k, Number(e.currentTarget.value))} onPointerUp={replay} />
                  <output>{cur.c}</output>
                </label>
                <p className="mtune-settle">lands in {Math.round(settleSeconds(cur.k, cur.c) * 1000)}ms</p>
              </div>
            )
          })}
        </div>
      ) : (
        <div className="mtune-rows">
          {active.rows.map((row) => {
            const v = values[row.token] ?? row.value
            const changed = Math.abs(v - row.value) > 1e-9
            return (
              <label className="mtune-row" key={row.token}>
                <span>{row.label}</span>
                <input type="range" min={row.min} max={row.max} step={row.step} value={v}
                  onChange={(e) => {
                    const next = Number(e.currentTarget.value)
                    setValues((prev) => ({ ...prev, [row.token]: next }))
                    writeRow(row, next)
                  }}
                  onPointerUp={replay} />
                <output className={changed ? 'mtune-changed' : undefined}>{row.show ? row.show(v) : String(v)}</output>
                {changed ? <i className="mtune-def" data-tip={`default ${row.show ? row.show(row.value) : row.value}`} /> : null}
              </label>
            )
          })}
        </div>
      )}

      <footer className="mtune-ft">
        <button onClick={replay}>Replay</button>
        <button onClick={reset}>Reset</button>
        <button onClick={() => void copy()}>{copied ? 'Copied' : 'Copy'}</button>
      </footer>
    </aside>
  )
}

/**
 * How far past its end size the element goes, as a percentage of that size.
 *
 * The curve's own overshoot is a share of the travel from the start scale to 1;
 * what a reader sees is the element larger than it ends up, which is that share
 * scaled by how far it had to travel. A window starting from .78 on a curve
 * peaking at 1.138 overshoots its size by about 3%, not by 14%.
 */
function sizeOvershoot(stiffness: number, damping: number, startScale: number): number {
  return overshootPercent(stiffness, damping) * (1 - startScale)
}

function springText(stiffness: number, damping: number): string {
  const secs = Math.max(0.08, Math.min(1.2, settleSeconds(stiffness, damping)))
  const sampled = sampleSpring(stiffness, damping, secs)
  return CSS.supports('animation-timing-function', 'linear(0, 1)')
    ? sampled
    : fallbackBezier(stiffness, damping)
}
