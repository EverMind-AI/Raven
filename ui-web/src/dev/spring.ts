/**
 * Springs sampled into CSS `linear()`, so a tuned spring still runs on the
 * compositor rather than in a per-frame script.
 *
 * The unit step response of an underdamped spring (mass 1) is
 *   x(t) = 1 - e^(-z*w0*t) * (cos(wd*t) + (z*w0/wd) * sin(wd*t))
 * with w0 = sqrt(stiffness), z = damping / (2*w0), wd = w0*sqrt(1 - z^2).
 * Sampled over the settling time and handed to `linear()`, this is what
 * `--spring-panel`, `--spring-window` and `--spring-toast` hold in page.css.
 *
 * Dev-only: nothing in the shipped page imports this file.
 */

/** The share of the end value the curve reaches at its peak, as a percentage. */
export function overshootPercent(stiffness: number, damping: number): number {
  const w0 = Math.sqrt(stiffness)
  const z = damping / (2 * w0)
  if (z >= 1) return 0
  return Math.exp((-z * Math.PI) / Math.sqrt(1 - z * z)) * 100
}

/** Seconds until the response is within 1% of the end value and stays there. */
export function settleSeconds(stiffness: number, damping: number): number {
  const w0 = Math.sqrt(stiffness)
  const z = damping / (2 * w0)
  if (z >= 1) return 4.6 / (z * w0)
  return -Math.log(0.01) / (z * w0)
}

/**
 * The sampled curve, as a `linear()` timing function.
 *
 * `points` is how many samples to take over `duration`; the first and last are
 * pinned to 0 and 1 so the animation starts and ends exactly on its keyframes.
 */
export function sampleSpring(stiffness: number, damping: number, duration: number, points = 18): string {
  const w0 = Math.sqrt(stiffness)
  const z = damping / (2 * w0)
  const wd = w0 * Math.sqrt(Math.max(1e-9, 1 - z * z))
  const at = (t: number): number => {
    if (z >= 1) return 1 - Math.exp(-w0 * t) * (1 + w0 * t)
    return 1 - Math.exp(-z * w0 * t) * (Math.cos(wd * t) + ((z * w0) / wd) * Math.sin(wd * t))
  }
  const out: string[] = []
  for (let i = 0; i <= points; i++) {
    const raw = i === 0 ? 0 : i === points ? 1 : at((duration * i) / points)
    /* Three decimals: the curve is sampled at ~20 points, and a finer grid
       costs bytes in every rule that reads the token for no visible gain. */
    out.push(String(Math.round(raw * 1000) / 1000))
  }
  return `linear(${out.join(', ')})`
}

/** A bezier of the same shape, for an engine that takes no `linear()`. */
export function fallbackBezier(stiffness: number, damping: number): string {
  const over = overshootPercent(stiffness, damping) / 100
  return `cubic-bezier(.2, .9, .3, ${(1 + over).toFixed(2)})`
}
