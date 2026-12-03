/* The memory page's letter figure: a canvas that paints the figure engine's
 * letters. It animates only while the memory page is open, the settings
 * dialog is not over it and the tab is visible; it holds one still frame when
 * motion is off, by the page's setting or the system's, and re-reads its
 * colours from the page's tokens when the theme changes.
 */

import { useEffect, useRef } from 'react'

import { motionAllowed } from '../../lib/featherFall'
import * as page from '../../state/page'
import * as settingsDialog from '../../state/settings'
import { FigureEngine } from './figure'

import type { PageId } from '../../state/page'
import type { DrawItem, FigShape } from './figure'

const LETTERS = 1800
const PAGE_ID: PageId = 'memoryPage'
const FONT_FAMILY = '"Courier New", Courier, monospace'
const FALLBACK = ['#FCF8EB', '#FFE9A6', '#A8E6CF', '#F4C4CE']
const TOKENS = ['--memfig-ink', '--memfig-acc-1', '--memfig-acc-2', '--memfig-acc-3']

const memoryOpen = (): boolean => page.get() === PAGE_ID

export function MemoryFigure({ shape }: { shape: FigShape }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const engineRef = useRef<FigureEngine | null>(null)
  const shapeRef = useRef(shape)
  const redrawRef = useRef<() => void>(() => {})
  const animationNowRef = useRef<() => number>(() => performance.now())

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const engine = new FigureEngine({ count: LETTERS, seed: 7, shape: shapeRef.current, still: false })
    engineRef.current = engine
    const ctx = canvas.getContext('2d')
    const root = document.documentElement
    const calmQ = window.matchMedia('(prefers-reduced-motion: reduce)')
    let colours = FALLBACK
    let width = 0
    let height = 0
    let dpr = 1
    let frameId = 0
    let wasOpen = false
    let clockSkew = 0
    let pausedAt: number | null = null
    /* Whether the canvas has a box to draw in. Set by the resize observer
       only: a layout that drops the figure's column leaves it with none, and
       nobody can see a figure drawn there. */
    let boxed = true

    const readColours = () => {
      const style = getComputedStyle(canvas)
      colours = TOKENS.map((token, i) => style.getPropertyValue(token).trim() || FALLBACK[i]!)
    }

    const size = () => {
      width = canvas.clientWidth
      height = canvas.clientHeight
      dpr = window.devicePixelRatio || 1
      canvas.width = Math.round(width * dpr)
      canvas.height = Math.round(height * dpr)
    }

    const paint = (items: DrawItem[]) => {
      if (!ctx) return
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      ctx.clearRect(0, 0, width, height)
      ctx.textBaseline = 'middle'
      ctx.textAlign = 'center'
      const byFont = new Map<string, DrawItem[]>()
      for (const item of items) {
        const font = `500 ${Math.round(item.size * 2) / 2}px ${FONT_FAMILY}`
        const group = byFont.get(font)
        if (group) group.push(item)
        else byFont.set(font, [item])
      }
      for (const [font, group] of byFont) {
        ctx.font = font
        for (const item of group) {
          ctx.globalAlpha = item.alpha
          ctx.fillStyle = colours[item.tone]!
          ctx.fillText(item.glyph, item.x, item.y)
        }
      }
      ctx.globalAlpha = 1
    }

    /* The engine sees no time pass while it has no visible moving frame, so a
       pause resumes the same pose instead of jumping to wall-clock progress. */
    const animationNow = (nowMs = performance.now()): number => (pausedAt ?? nowMs) - clockSkew

    const syncClock = (nowMs: number, running: boolean): number => {
      if (running) {
        if (pausedAt !== null) {
          clockSkew += nowMs - pausedAt
          pausedAt = null
        }
      } else if (pausedAt === null) {
        pausedAt = nowMs
      }
      return animationNow(nowMs)
    }

    const draw = (nowMs: number) => paint(engine.frame(nowMs, width, height))

    const tick = (nowMs: number) => {
      draw(animationNow(nowMs))
      frameId = requestAnimationFrame(tick)
    }

    const stop = () => {
      if (frameId) cancelAnimationFrame(frameId)
      frameId = 0
    }

    /* Whether a frame drawn now could be seen at all. The settings dialog
       layers over the page without changing which page is open, so it is
       asked here rather than read off `page`; the animation clock pauses
       whenever this is false, so closing the dialog resumes from the same
       pose. The entry itself replays on a page open only. */
    const shown = (): boolean =>
      boxed && memoryOpen() && !settingsDialog.isOpen() && !document.hidden

    const sync = () => {
      const now = performance.now()
      const open = memoryOpen()
      const moving = motionAllowed(root, calmQ.matches)
      const visible = shown()
      const nowMs = syncClock(now, visible && moving)
      engine.setStill(!moving, nowMs)
      if (open && !wasOpen) engine.enter(nowMs)
      wasOpen = open
      if (visible && moving) {
        if (!frameId) frameId = requestAnimationFrame(tick)
        return
      }
      stop()
      if (visible) draw(nowMs)
    }

    const redraw = () => {
      if (!frameId && shown()) draw(animationNow())
    }
    redrawRef.current = redraw
    animationNowRef.current = animationNow

    const onResize = () => {
      size()
      const next = width > 0 && height > 0
      if (next === boxed) {
        redraw()
        return
      }
      boxed = next
      sync()
    }
    const onAttributes = () => {
      readColours()
      sync()
    }
    const onPointer = (e: PointerEvent) => {
      const rect = canvas.parentElement?.getBoundingClientRect()
      if (!rect || rect.width <= 0) return
      engine.setPointer(((e.clientX - rect.left) / rect.width) * 2 - 1)
    }
    const onLeave = () => engine.setPointer(0)

    readColours()
    size()
    sync()

    const unsubscribe = page.subscribe(sync)
    const unsubscribeDialog = settingsDialog.onToggle(sync)
    calmQ.addEventListener('change', sync)
    document.addEventListener('visibilitychange', sync)
    const mutations = new MutationObserver(onAttributes)
    mutations.observe(root, { attributes: true, attributeFilter: ['data-motion', 'data-theme'] })
    const resizes = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(onResize)
    resizes?.observe(canvas)
    const host = canvas.parentElement
    host?.addEventListener('pointermove', onPointer)
    host?.addEventListener('pointerleave', onLeave)

    return () => {
      stop()
      unsubscribe()
      unsubscribeDialog()
      calmQ.removeEventListener('change', sync)
      document.removeEventListener('visibilitychange', sync)
      mutations.disconnect()
      resizes?.disconnect()
      host?.removeEventListener('pointermove', onPointer)
      host?.removeEventListener('pointerleave', onLeave)
      redrawRef.current = () => {}
      animationNowRef.current = () => performance.now()
      engineRef.current = null
    }
  }, [])

  useEffect(() => {
    if (shapeRef.current === shape) return
    shapeRef.current = shape
    engineRef.current?.morph(shape, animationNowRef.current())
    redrawRef.current()
  }, [shape])

  return <canvas ref={canvasRef} className="memfig" aria-hidden="true" />
}
