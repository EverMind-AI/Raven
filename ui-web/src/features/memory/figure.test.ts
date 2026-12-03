/* The letter figure's engine, driven without a canvas or a clock: the shapes'
   points, where the letters are after an entry or a morph, how the figure
   turns, how often a burst arrives, and the size and order each frame answers. */
import { describe, expect, it } from 'vitest'

import {
  BURST_EVERY_MS,
  FigureEngine,
  KIND_SHAPE,
  MAX_LETTER_PX,
  MORPH_MS,
  SWAY_RAD,
  shapePoints,
  type DrawItem,
  type FigShape,
} from './figure'

const W = 400
const H = 228
const SHAPES: FigShape[] = ['helix', 'bust', 'cube', 'crystal', 'nebula']

const meanDist = (items: DrawItem[]): number =>
  items.reduce((a, it) => a + Math.hypot(it.x - W / 2, it.y - H / 2), 0) / items.length

const moving = (shape: FigShape = 'cube') => new FigureEngine({ count: 300, seed: 1, shape, still: false })

describe('shapePoints', () => {
  it('is deterministic and bounded', () => {
    for (const shape of SHAPES) {
      const a = shapePoints(shape, 500, 7)
      const b = shapePoints(shape, 500, 7)
      expect(a).toEqual(b)
      expect(a.length).toBe(1500)
      for (const v of a) expect(Math.abs(v)).toBeLessThanOrEqual(1.05)
    }
  })

  it('differs between seeds', () => {
    expect(shapePoints('nebula', 50, 1)).not.toEqual(shapePoints('nebula', 50, 2))
  })
})

describe('KIND_SHAPE', () => {
  it('maps the four kinds', () => {
    expect(KIND_SHAPE).toEqual({ episode: 'helix', profile: 'bust', agent_case: 'cube', agent_skill: 'crystal' })
  })
})

describe('FigureEngine', () => {
  it('a still engine is assembled at once', () => {
    const e = new FigureEngine({ count: 300, seed: 1, shape: 'cube', still: true })
    const a = e.frame(0, W, H)
    const b = e.frame(5000, W, H)
    expect(a).toHaveLength(300)
    expect(b.map((i) => [i.x, i.y])).toEqual(a.map((i) => [i.x, i.y]))
  })

  it('a still engine tints only its fixed accent letters', () => {
    const e = new FigureEngine({ count: 300, seed: 1, shape: 'cube', still: true })
    const tinted = (t: number) => e.frame(t, W, H).filter((i) => i.tone > 0).length
    const base = tinted(0)
    for (let t = 1000; t <= 30000; t += 1000) expect(tinted(t)).toBe(base)
  })

  it('items come back far to near', () => {
    const e = moving()
    for (const t of [0, 500, 2000, 9000]) {
      const sizes = e.frame(t, W, H).map((i) => i.size)
      for (let k = 1; k < sizes.length; k++) expect(sizes[k]).toBeGreaterThanOrEqual(sizes[k - 1] ?? 0)
    }
  })

  it('no letter is drawn larger than the cap, the scattered entry included', () => {
    const e = moving()
    let largest = 0
    for (let t = 0; t <= 3000; t += 16) {
      for (const item of e.frame(t, W, H)) largest = Math.max(largest, item.size)
    }
    expect(largest).toBeLessThanOrEqual(MAX_LETTER_PX)
  })

  it('entry converges', () => {
    const e = moving()
    const first = meanDist(e.frame(0, W, H))
    const last = meanDist(e.frame(3000, W, H))
    expect(first).toBeGreaterThan(last)
  })

  it('enter replays the entry', () => {
    const e = moving()
    const first = meanDist(e.frame(0, W, H))
    e.frame(3000, W, H)
    e.enter(10000)
    expect(meanDist(e.frame(10000, W, H))).toBeGreaterThan(first * 0.8)
    expect(meanDist(e.frame(13000, W, H))).toBeLessThan(first * 0.5)
  })

  it('a morph ends on the new shape', () => {
    const e = moving('cube')
    e.frame(0, W, H)
    e.morph('crystal', 1000)
    const settled = 1000 + MORPH_MS + 800
    expect(settled).toBeLessThan(BURST_EVERY_MS)
    e.frame(settled, W, H)
    const fresh = new FigureEngine({ count: 300, seed: 1, shape: 'crystal', still: true })
    expect(e._targets()).toEqual(fresh._targets())
    const pos = e._pos()
    const targets = e._targets()
    expect(pos).toHaveLength(targets.length)
    for (let k = 0; k < pos.length; k++) expect(Math.abs((pos[k] ?? 0) - (targets[k] ?? 0))).toBeLessThan(1e-6)
  })

  it('a morph mid-flight restarts from where the letters are', () => {
    const e = moving('bust')
    e.frame(0, W, H)
    e.morph('cube', 0)
    for (let t = 16; t <= 399; t += 16) e.frame(t, W, H)
    e.frame(399, W, H)
    const before = e._pos()
    const oldTargets = e._targets()
    expect(Math.max(...before.map((v, k) => Math.abs(v - (oldTargets[k] ?? 0))))).toBeGreaterThan(0.2)
    e.morph('helix', 400)
    e.frame(400, W, H)
    const after = e._pos()
    expect(after).toHaveLength(before.length)
    for (let k = 0; k < before.length; k++) expect(Math.abs((after[k] ?? 0) - (before[k] ?? 0))).toBeLessThan(0.01)
  })

  it('the bust sways and the others turn', () => {
    const bust = moving('bust')
    for (let t = 0; t <= 20000; t += 100) {
      bust.frame(t, W, H)
      expect(Math.abs(bust._angle())).toBeLessThanOrEqual(SWAY_RAD + 0.5)
    }
    const helix = moving('helix')
    let last = -Infinity
    for (let t = 0; t <= 20000; t += 100) {
      helix.frame(t, W, H)
      expect(helix._angle()).toBeGreaterThan(last)
      last = helix._angle()
    }
  })

  it('the angle stays continuous through a morph to and from the bust', () => {
    const e = moving('helix')
    let last = Number.NaN
    let worst = 0
    for (let t = 0; t <= 16000; t += 16) {
      if (t === 5008) e.morph('bust', t)
      if (t === 10000) e.morph('helix', t)
      e.frame(t, W, H)
      if (!Number.isNaN(last)) worst = Math.max(worst, Math.abs(e._angle() - last))
      last = e._angle()
    }
    expect(worst).toBeLessThan(0.05)
  })

  it('resumes from a still frame without snapping the angle', () => {
    for (const shape of ['helix', 'bust'] as const) {
      const e = moving(shape)
      for (let t = 0; t <= 4000; t += 16) e.frame(t, W, H)
      e.setStill(true, 4000)
      e.frame(4000, W, H)
      const still = e._angle()
      e.setStill(false, 20000)
      e.frame(20016, W, H)
      expect(Math.abs(e._angle() - still), shape).toBeLessThan(0.05)
    }
  })

  it('bursts are rare and absent when still', () => {
    const count = (e: FigureEngine): number => {
      const base = e.frame(0, W, H).filter((i) => i.tone > 0).length
      let bursts = 0
      let inBurst = false
      for (let t = 16; t <= 30000; t += 1000 / 60) {
        const over = e.frame(t, W, H).filter((i) => i.tone > 0).length > base
        if (over && !inBurst) bursts++
        inBurst = over
      }
      return bursts
    }
    const n = count(moving())
    expect(n).toBeGreaterThanOrEqual(3)
    expect(n).toBeLessThanOrEqual(4)
    expect(count(new FigureEngine({ count: 300, seed: 1, shape: 'cube', still: true }))).toBe(0)
  })
})
