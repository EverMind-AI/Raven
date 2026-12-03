/* The letter figure's engine: a 3D point cloud drawn as typewriter capitals.
 *
 * A figure is a cloud of points that turns slowly (a bust sways instead),
 * with a few letters drifting off and coming back and now and then a small
 * burst of accent letters flying in. Shapes morph into one another. The
 * engine draws nothing and reads no clock: it takes time only from the nowMs
 * argument and answers the letters to paint, far to near, so a component can
 * wrap it in a canvas and tests can drive it deterministically.
 */

import type { MemKind } from './types'

export type FigShape = 'helix' | 'bust' | 'cube' | 'crystal' | 'nebula'

export const KIND_SHAPE: Record<MemKind, FigShape> = {
  episode: 'helix',
  profile: 'bust',
  agent_case: 'cube',
  agent_skill: 'crystal',
}

export const BURST_EVERY_MS = 8000
export const MORPH_MS = 1250
export const SWAY_RAD = 0.52
export const SPIN_RAD_S = 0.22

export interface DrawItem {
  x: number
  y: number
  size: number
  alpha: number
  glyph: string
  tone: 0 | 1 | 2 | 3
}

const TAU = Math.PI * 2
const CAPS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
const BASE_PX = 9

/* The largest a letter is drawn. A scattered letter close to the camera
   would otherwise be projected many times the assembled figure's size; the
   assembled figure itself stays well under this. */
export const MAX_LETTER_PX = BASE_PX * 2.5
const FILL = 0.42
const X_TILT = -0.16
const CAMERA = 3.4
const STILL_ANGLE = 0.42
const STILL_BUST_ANGLE = 0.3
const ACCENT_SHARE = 0.028
const DRIFT_SHARE = 0.07
const SWAP_PROB = 0.0016
const BURST_LETTERS = 14
const MAX_STEP_S = 0.05

type Rand = () => number

function rng(seed: number): Rand {
  let s = seed >>> 0 || 7
  return () => (s = (s * 1664525 + 1013904223) >>> 0) / 4294967296
}

function onSphere(r: Rand): [number, number, number] {
  let x: number, y: number, z: number, d: number
  do {
    x = r() * 2 - 1
    y = r() * 2 - 1
    z = r() * 2 - 1
    d = x * x + y * y + z * z
  } while (d > 1 || d < 1e-4)
  d = Math.sqrt(d)
  return [x / d, y / d, z / d]
}

const smooth = (a: number, b: number, x: number): number => {
  const t = Math.max(0, Math.min(1, (x - a) / (b - a)))
  return t * t * (3 - 2 * t)
}

type Pt = [number, number, number]

const lerpPoint = (V: Pt[], a: number, b: number, t: number): Pt => {
  const p = V[a] ?? [0, 0, 0]
  const q = V[b] ?? [0, 0, 0]
  return [p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t, p[2] + (q[2] - p[2]) * t]
}

const SHAPES: Record<FigShape, (n: number, r: Rand) => Pt[]> = {
  bust(n, r) {
    const out: Pt[] = []
    while (out.length < n) {
      const u = r()
      if (u < 0.3) {
        const [x, y, z] = onSphere(r)
        out.push([x * 0.27, -0.42 + y * 0.34, z * 0.29])
      } else if (u < 0.47) {
        const [x, y, z] = onSphere(r)
        if (y > 0.1 && z < 0.15) continue
        const k = 1.08 + r() * 0.16
        out.push([x * 0.28 * k, -0.47 + y * 0.35 * k, z * 0.31 * k + 0.03])
      } else if (u < 0.52) {
        const a = r() * TAU
        out.push([Math.cos(a) * 0.11, -0.12 + r() * 0.3, Math.sin(a) * 0.11])
      } else if (u < 0.91) {
        const y = 0.16 + r() * 0.68
        const t = (y - 0.16) / 0.68
        const w = 0.15 + 0.63 * smooth(0, 0.38, t)
        const d = 0.11 + 0.17 * smooth(0, 0.38, t)
        const a = r() * TAU
        out.push([Math.cos(a) * w, y, Math.sin(a) * d])
      } else {
        const row = Math.floor(r() * 4)
        out.push([(r() * 2 - 1) * 0.78, 0.845 + row * 0.03, (r() * 2 - 1) * 0.1])
      }
    }
    return out
  },
  helix(n, r) {
    const out: Pt[] = []
    for (let i = 0; i < n; i++) {
      const t = r()
      const strand = r() < 0.5 ? 0 : Math.PI
      const a = t * TAU * 2.2 + strand
      const rad = 0.52 + (r() - 0.5) * 0.07
      if (r() < 0.16) {
        const tb = Math.round(t * 14) / 14
        const ab = tb * TAU * 2.2
        const s = r() * 2 - 1
        out.push([Math.cos(ab) * rad * s, -0.92 + tb * 1.84 + (r() - 0.5) * 0.02, Math.sin(ab) * rad * s])
      } else {
        out.push([Math.cos(a) * rad, -0.92 + t * 1.84 + (r() - 0.5) * 0.06, Math.sin(a) * rad])
      }
    }
    return out
  },
  cube(n, r) {
    const out: Pt[] = []
    const h = 0.56
    for (let i = 0; i < n; i++) {
      const u = r()
      const pt: Pt = [(r() * 2 - 1) * h, (r() * 2 - 1) * h, (r() * 2 - 1) * h]
      const axis = Math.floor(r() * 3)
      if (u < 0.45) {
        pt[(axis + 1) % 3] = r() < 0.5 ? -h : h
        pt[(axis + 2) % 3] = r() < 0.5 ? -h : h
      } else {
        pt[axis] = r() < 0.5 ? -h : h
      }
      out.push(pt)
    }
    return out
  },
  crystal(n, r) {
    const V: Pt[] = [[0, -0.95, 0], [0, 0.95, 0], [0.62, 0, 0], [-0.62, 0, 0], [0, 0, 0.62], [0, 0, -0.62]]
    const F = [[0, 2, 4], [0, 4, 3], [0, 3, 5], [0, 5, 2], [1, 4, 2], [1, 3, 4], [1, 5, 3], [1, 2, 5]]
    const E = [[0, 2], [0, 3], [0, 4], [0, 5], [1, 2], [1, 3], [1, 4], [1, 5], [2, 4], [4, 3], [3, 5], [5, 2]]
    const out: Pt[] = []
    for (let i = 0; i < n; i++) {
      if (r() < 0.42) {
        const [a = 0, b = 0] = E[Math.floor(r() * E.length)] ?? []
        const t = r()
        out.push(lerpPoint(V, a, b, t))
      } else {
        const [a = 0, b = 0, c = 0] = F[Math.floor(r() * F.length)] ?? []
        let s = r()
        let t = r()
        if (s + t > 1) {
          s = 1 - s
          t = 1 - t
        }
        const p = lerpPoint(V, a, b, s)
        const q = lerpPoint(V, a, c, t)
        const o = V[a] ?? [0, 0, 0]
        out.push([p[0] + q[0] - o[0], p[1] + q[1] - o[1], p[2] + q[2] - o[2]])
      }
    }
    return out
  },
  nebula(n, r) {
    const out: Pt[] = []
    for (let i = 0; i < n; i++) {
      const u = r()
      const [x, y, z] = onSphere(r)
      const rad = u < 0.55 ? 0.78 + (r() - 0.5) * 0.08 : u < 0.85 ? 0.48 + (r() - 0.5) * 0.08 : r() * 0.3
      out.push([x * rad, y * rad * 0.92, z * rad])
    }
    return out
  },
}

/* `n` points of a shape, flat as x, y, z triples in about [-1, 1], y down. */
export function shapePoints(shape: FigShape, n: number, seed: number): Float32Array {
  const out = new Float32Array(n * 3)
  SHAPES[shape](n, rng(seed)).forEach((p, i) => out.set(p, i * 3))
  return out
}

const at = (a: ArrayLike<number>, i: number): number => a[i] ?? 0
const letter = (r: Rand): string => CAPS.charAt(Math.floor(r() * 26))

const ease = (t: number): number => (t < 0 ? 0 : t > 1 ? 1 : 1 - Math.pow(1 - t, 3))

export interface FigureOpts {
  count: number
  seed: number
  shape: FigShape
  still: boolean
}

export class FigureEngine {
  private readonly n: number
  private readonly seed: number
  private readonly r: Rand
  private readonly swapRand: Rand
  private shape: FigShape
  private still: boolean
  private from: Float32Array
  private to: Float32Array
  private readonly pos: Float32Array
  private readonly delay: Float32Array
  private readonly hot: Float32Array
  private readonly acc: Uint8Array
  private readonly glyph: string[]
  private readonly driftOn: Uint8Array
  private readonly driftVec: Float32Array
  private readonly driftPhase: Float32Array
  private t0: number | null = null
  private morphAt = 0
  private lastBurst = 0
  private prev: number | null = null
  private base = STILL_ANGLE
  private tilt = 0
  private pointer = 0
  private lastAngle = STILL_ANGLE
  private swayFrom: { angle: number; at: number } | null = null

  constructor(opts: FigureOpts) {
    this.n = opts.count
    this.seed = opts.seed
    this.r = rng(opts.seed)
    this.swapRand = rng(opts.seed ^ 0x9e3779b9)
    this.shape = opts.shape
    this.still = opts.still
    const n = this.n
    this.to = shapePoints(opts.shape, n, this.targetSeed(opts.shape))
    this.from = new Float32Array(n * 3)
    this.pos = new Float32Array(n * 3)
    this.delay = new Float32Array(n)
    this.hot = new Float32Array(n)
    this.acc = new Uint8Array(n)
    this.glyph = new Array<string>(n)
    this.driftOn = new Uint8Array(n)
    this.driftVec = new Float32Array(n * 3)
    this.driftPhase = new Float32Array(n)
    for (let i = 0; i < n; i++) {
      this.glyph[i] = letter(this.r)
      this.acc[i] = this.r() < ACCENT_SHARE ? 1 + Math.floor(this.r() * 3) : 0
      this.delay[i] = this.r() * 0.7
      if (this.r() < DRIFT_SHARE) {
        this.driftOn[i] = 1
        this.driftVec.set(onSphere(this.r), i * 3)
        this.driftPhase[i] = this.r()
      }
    }
    this.scatter()
    this.pos.set(this.from)
    this.syncStill()
  }

  morph(shape: FigShape, nowMs: number): void {
    if (shape === this.shape) return
    this.stamp(nowMs)
    const modeChange = (shape === 'bust') !== (this.shape === 'bust')
    if (!this.still && modeChange) this.swayFrom = { angle: this.lastAngle, at: nowMs }
    this.shape = shape
    this.to = shapePoints(shape, this.n, this.targetSeed(shape))
    this.from.set(this.pos)
    for (let i = 0; i < this.n; i++) {
      this.delay[i] = this.r() * 0.35
      this.hot[i] = 1
    }
    this.morphAt = nowMs
    if (modeChange || !this.swayFrom) this.base = this.lastAngle - this.tilt
    this.syncStill()
  }

  enter(nowMs: number): void {
    this.stamp(nowMs)
    this.scatter()
    for (let i = 0; i < this.n; i++) {
      this.delay[i] = this.r() * 0.7
      this.hot[i] = 0
    }
    this.morphAt = nowMs
    this.lastBurst = nowMs
    this.pos.set(this.from)
    this.syncStill()
  }

  /* Entering still freezes on the canonical angle; leaving it starts moving
     from that angle so reduced-motion changes do not snap the figure. */
  setStill(still: boolean, nowMs = this.prev ?? this.morphAt): void {
    if (this.still === still) return
    this.still = still
    if (still) {
      this.syncStill()
      return
    }
    if (this.shape === 'bust') this.swayFrom = { angle: this.lastAngle, at: nowMs }
    else this.base = this.lastAngle - this.tilt
  }

  /* dx is the pointer's horizontal place over the figure, -1 (left) to 1. */
  setPointer(dx: number): void {
    this.pointer = Math.max(-1, Math.min(1, dx))
  }

  frame(nowMs: number, w: number, h: number): DrawItem[] {
    this.stamp(nowMs)
    const t0 = this.t0 as number
    const T = (nowMs - t0) / 1000
    const since = (nowMs - this.morphAt) / 1000
    const dt = this.prev === null ? 0 : Math.min(MAX_STEP_S, Math.max(0, (nowMs - this.prev) / 1000))
    this.prev = nowMs
    const still = this.still

    if (!still && nowMs - this.lastBurst >= BURST_EVERY_MS && since > 2) {
      this.lastBurst = nowMs
      this.burst(since)
    }

    this.tilt += (this.pointer * 0.5 - this.tilt) * Math.min(1, dt * 3.6)
    const sway = this.shape === 'bust'
    if (still) {
      this.lastAngle = sway ? STILL_BUST_ANGLE : STILL_ANGLE
    } else {
      this.base += dt * SPIN_RAD_S
      this.lastAngle = sway ? Math.sin(T * 0.45) * SWAY_RAD + this.tilt : this.base + this.tilt
      this.lastAngle = this.blendAngle(this.lastAngle, nowMs)
    }
    const ca = Math.cos(this.lastAngle)
    const sa = Math.sin(this.lastAngle)
    const cx = Math.cos(X_TILT)
    const sx = Math.sin(X_TILT)
    const scale = Math.min(w, h) * FILL
    const ox = w / 2
    const oy = h / 2
    const hotStep = dt * 0.72

    const order: { i: number; x: number; y: number; z: number; f: number; fade: number }[] = []
    for (let i = 0; i < this.n; i++) {
      const k = i * 3
      const e = still ? 1 : ease((since - at(this.delay, i)) / (MORPH_MS / 1000))
      for (let c = 0; c < 3; c++) this.pos[k + c] = at(this.from, k + c) + (at(this.to, k + c) - at(this.from, k + c)) * e
      if (e >= 1 && at(this.hot, i) > 0) this.hot[i] = Math.max(0, at(this.hot, i) - hotStep)
      let x = at(this.pos, k)
      let y = at(this.pos, k + 1)
      let z = at(this.pos, k + 2)
      let fade = 1
      if (this.driftOn[i] && !still) {
        const ph = (T * 0.11 + at(this.driftPhase, i)) % 1
        const d = ph * 0.9
        x += at(this.driftVec, k) * d
        y += at(this.driftVec, k + 1) * d * 0.6
        z += at(this.driftVec, k + 2) * d
        fade = 1 - ph
      }
      if (!still && this.swapRand() < SWAP_PROB) this.glyph[i] = letter(this.swapRand)
      const x1 = x * ca + z * sa
      const z1 = -x * sa + z * ca
      const y2 = y * cx - z1 * sx
      const z2 = y * sx + z1 * cx
      const f = CAMERA / Math.max(0.3, CAMERA + z2)
      order.push({ i, x: ox + x1 * scale * f, y: oy + y2 * scale * f, z: z2, f, fade })
    }
    order.sort((a, b) => b.z - a.z)

    return order.map((s) => {
      const front = Math.max(0, Math.min(1, (0.9 - s.z) / 1.8))
      const a = (0.14 + 0.78 * front * front) * s.fade
      const acc = at(this.acc, s.i)
      const tone = (acc || (at(this.hot, s.i) > 0.72 ? 1 : 0)) as 0 | 1 | 2 | 3
      return {
        x: s.x,
        y: s.y,
        size: Math.round(Math.min(MAX_LETTER_PX, BASE_PX * (0.72 + 0.5 * front) * s.f) * 2) / 2,
        alpha: acc ? Math.min(1, a + 0.15) : a,
        glyph: this.glyph[s.i] ?? 'A',
        tone,
      }
    })
  }

  /* Test seams: the target cloud, the letters' model-space positions by index, and the last frame's angle. */
  _targets(): Float32Array {
    return this.to
  }

  _pos(): Float32Array {
    return this.pos.slice()
  }

  _angle(): number {
    return this.lastAngle
  }

  /* Sway and spin are different clocks, so a morph across them eases from the
     old angle to the new mode's, along the shorter way round, to avoid a snap. */
  private blendAngle(target: number, nowMs: number): number {
    const b = this.swayFrom
    if (!b) return target
    const t = (nowMs - b.at) / MORPH_MS
    if (t >= 1) {
      this.swayFrom = null
      return target
    }
    const gap = ((((b.angle - target) % TAU) + TAU + Math.PI) % TAU) - Math.PI
    return target + gap * (1 - t * t * (3 - 2 * t))
  }

  private targetSeed(shape: FigShape): number {
    return this.seed + shape.length
  }

  /* The first time the engine is given is its origin for sway and drift. */
  private stamp(nowMs: number): void {
    if (this.t0 === null) {
      this.t0 = nowMs
      this.morphAt = nowMs
      this.lastBurst = nowMs
    }
  }

  private syncStill(): void {
    if (!this.still) return
    this.pos.set(this.to)
    this.from.set(this.to)
    this.hot.fill(0)
  }

  private scatter(): void {
    for (let i = 0; i < this.n; i++) {
      const [x, y, z] = onSphere(this.r)
      const far = 2.2 + this.r() * 1.6
      this.from.set([x * far, y * far, z * far], i * 3)
    }
  }

  private burst(since: number): void {
    const side = this.r() < 0.5 ? -1 : 1
    for (let j = 0; j < BURST_LETTERS; j++) {
      const i = Math.floor(this.r() * this.n)
      this.from.set([side * (2.4 + this.r()), -0.9 + this.r() * 0.6, (this.r() - 0.5) * 1.2], i * 3)
      this.delay[i] = since + j * 0.05
      this.hot[i] = 1
      this.glyph[i] = letter(this.r)
    }
  }
}
