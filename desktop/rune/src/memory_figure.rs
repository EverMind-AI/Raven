//! The memory page's letter figure: the point-cloud shapes the web client's
//! canvas draws, projected to letters the Rune view paints in place.

use std::sync::OnceLock;

#[derive(Clone, Copy, Debug)]
pub struct FigureLetter {
    pub x: f32,
    pub y: f32,
    pub size: f32,
    pub alpha: f32,
    pub glyph: char,
    pub tone: u8,
}

pub const FIGURE_WIDTH: f32 = 300.0;
pub const FIGURE_HEIGHT: f32 = 200.0;

const LETTERS: usize = 140;
const SEED: u32 = 7;
const CAPS: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ";
const BASE_PX: f32 = 9.0;
const MAX_LETTER_PX: f32 = BASE_PX * 2.5;
const FILL: f32 = 0.42;
const X_TILT: f32 = -0.16;
const CAMERA: f32 = 3.4;
const STILL_ANGLE: f32 = 0.42;
const STILL_BUST_ANGLE: f32 = 0.3;
const ACCENT_SHARE: f32 = 0.028;
const DRIFT_SHARE: f32 = 0.07;
const SWAP_PROB: f32 = 0.0016;
const BURST_LETTERS: usize = 14;
const MAX_STEP_S: f64 = 0.05;
const BURST_EVERY_MS: f64 = 8000.0;
const MORPH_MS: f32 = 1250.0;
const SWAY_RAD: f32 = 0.52;
const SPIN_RAD_S: f32 = 0.22;
const TAU: f32 = std::f32::consts::TAU;

type Point = [f32; 3];

/// The figure a kind of memory takes in the banner.
pub fn kind_shape(kind: &str) -> &'static str {
    match kind {
        "profile" => "bust",
        "agent_case" => "cube",
        "agent_skill" => "crystal",
        _ => "helix",
    }
}

fn canonical_shape(shape: &str) -> &'static str {
    match shape {
        "bust" => "bust",
        "cube" => "cube",
        "crystal" => "crystal",
        "nebula" => "nebula",
        _ => "helix",
    }
}

struct Rng {
    state: u32,
}

impl Rng {
    fn new(seed: u32) -> Self {
        Self {
            state: if seed == 0 { 7 } else { seed },
        }
    }

    fn next(&mut self) -> f32 {
        self.state = self
            .state
            .wrapping_mul(1_664_525)
            .wrapping_add(1_013_904_223);
        self.state as f32 / 4_294_967_296.0
    }

    fn glyph(&mut self) -> char {
        let index = (self.next() * 26.0).floor() as usize;
        CAPS[index.min(CAPS.len() - 1)] as char
    }
}

fn on_sphere(r: &mut Rng) -> Point {
    loop {
        let x = r.next() * 2.0 - 1.0;
        let y = r.next() * 2.0 - 1.0;
        let z = r.next() * 2.0 - 1.0;
        let d = x * x + y * y + z * z;
        if d <= 1.0 && d >= 1e-4 {
            let d = d.sqrt();
            return [x / d, y / d, z / d];
        }
    }
}

fn smooth(a: f32, b: f32, x: f32) -> f32 {
    let t = ((x - a) / (b - a)).clamp(0.0, 1.0);
    t * t * (3.0 - 2.0 * t)
}

fn lerp_point(v: &[Point], a: usize, b: usize, t: f32) -> Point {
    let p = v[a];
    let q = v[b];
    [
        p[0] + (q[0] - p[0]) * t,
        p[1] + (q[1] - p[1]) * t,
        p[2] + (q[2] - p[2]) * t,
    ]
}

fn bust(n: usize, r: &mut Rng) -> Vec<Point> {
    let mut out = Vec::with_capacity(n);
    while out.len() < n {
        let u = r.next();
        if u < 0.3 {
            let [x, y, z] = on_sphere(r);
            out.push([x * 0.27, -0.42 + y * 0.34, z * 0.29]);
        } else if u < 0.47 {
            let [x, y, z] = on_sphere(r);
            if y > 0.1 && z < 0.15 {
                continue;
            }
            let k = 1.08 + r.next() * 0.16;
            out.push([x * 0.28 * k, -0.47 + y * 0.35 * k, z * 0.31 * k + 0.03]);
        } else if u < 0.52 {
            let a = r.next() * TAU;
            out.push([a.cos() * 0.11, -0.12 + r.next() * 0.3, a.sin() * 0.11]);
        } else if u < 0.91 {
            let y = 0.16 + r.next() * 0.68;
            let t = (y - 0.16) / 0.68;
            let w = 0.15 + 0.63 * smooth(0.0, 0.38, t);
            let d = 0.11 + 0.17 * smooth(0.0, 0.38, t);
            let a = r.next() * TAU;
            out.push([a.cos() * w, y, a.sin() * d]);
        } else {
            let row = (r.next() * 4.0).floor();
            out.push([
                (r.next() * 2.0 - 1.0) * 0.78,
                0.845 + row * 0.03,
                (r.next() * 2.0 - 1.0) * 0.1,
            ]);
        }
    }
    out
}

fn helix(n: usize, r: &mut Rng) -> Vec<Point> {
    let mut out = Vec::with_capacity(n);
    for _ in 0..n {
        let t = r.next();
        let strand = if r.next() < 0.5 {
            0.0
        } else {
            std::f32::consts::PI
        };
        let a = t * TAU * 2.2 + strand;
        let rad = 0.52 + (r.next() - 0.5) * 0.07;
        if r.next() < 0.16 {
            let tb = (t * 14.0).round() / 14.0;
            let ab = tb * TAU * 2.2;
            let s = r.next() * 2.0 - 1.0;
            out.push([
                ab.cos() * rad * s,
                -0.92 + tb * 1.84 + (r.next() - 0.5) * 0.02,
                ab.sin() * rad * s,
            ]);
        } else {
            out.push([
                a.cos() * rad,
                -0.92 + t * 1.84 + (r.next() - 0.5) * 0.06,
                a.sin() * rad,
            ]);
        }
    }
    out
}

fn cube(n: usize, r: &mut Rng) -> Vec<Point> {
    let mut out = Vec::with_capacity(n);
    let h = 0.56;
    for _ in 0..n {
        let u = r.next();
        let mut pt = [
            (r.next() * 2.0 - 1.0) * h,
            (r.next() * 2.0 - 1.0) * h,
            (r.next() * 2.0 - 1.0) * h,
        ];
        let axis = (r.next() * 3.0).floor() as usize % 3;
        if u < 0.45 {
            pt[(axis + 1) % 3] = if r.next() < 0.5 { -h } else { h };
            pt[(axis + 2) % 3] = if r.next() < 0.5 { -h } else { h };
        } else {
            pt[axis] = if r.next() < 0.5 { -h } else { h };
        }
        out.push(pt);
    }
    out
}

fn crystal(n: usize, r: &mut Rng) -> Vec<Point> {
    const V: [Point; 6] = [
        [0.0, -0.95, 0.0],
        [0.0, 0.95, 0.0],
        [0.62, 0.0, 0.0],
        [-0.62, 0.0, 0.0],
        [0.0, 0.0, 0.62],
        [0.0, 0.0, -0.62],
    ];
    const F: [[usize; 3]; 8] = [
        [0, 2, 4],
        [0, 4, 3],
        [0, 3, 5],
        [0, 5, 2],
        [1, 4, 2],
        [1, 3, 4],
        [1, 5, 3],
        [1, 2, 5],
    ];
    const E: [[usize; 2]; 12] = [
        [0, 2],
        [0, 3],
        [0, 4],
        [0, 5],
        [1, 2],
        [1, 3],
        [1, 4],
        [1, 5],
        [2, 4],
        [4, 3],
        [3, 5],
        [5, 2],
    ];
    let mut out = Vec::with_capacity(n);
    for _ in 0..n {
        if r.next() < 0.42 {
            let edge = E[((r.next() * E.len() as f32).floor() as usize).min(E.len() - 1)];
            let t = r.next();
            out.push(lerp_point(&V, edge[0], edge[1], t));
        } else {
            let face = F[((r.next() * F.len() as f32).floor() as usize).min(F.len() - 1)];
            let mut s = r.next();
            let mut t = r.next();
            if s + t > 1.0 {
                s = 1.0 - s;
                t = 1.0 - t;
            }
            let p = lerp_point(&V, face[0], face[1], s);
            let q = lerp_point(&V, face[0], face[2], t);
            let o = V[face[0]];
            out.push([p[0] + q[0] - o[0], p[1] + q[1] - o[1], p[2] + q[2] - o[2]]);
        }
    }
    out
}

fn nebula(n: usize, r: &mut Rng) -> Vec<Point> {
    let mut out = Vec::with_capacity(n);
    for _ in 0..n {
        let u = r.next();
        let [x, y, z] = on_sphere(r);
        let rad = if u < 0.55 {
            0.78 + (r.next() - 0.5) * 0.08
        } else if u < 0.85 {
            0.48 + (r.next() - 0.5) * 0.08
        } else {
            r.next() * 0.3
        };
        out.push([x * rad, y * rad * 0.92, z * rad]);
    }
    out
}

fn shape_points(shape: &str, n: usize, seed: u32) -> Vec<Point> {
    let mut r = Rng::new(seed);
    match shape {
        "bust" => bust(n, &mut r),
        "cube" => cube(n, &mut r),
        "crystal" => crystal(n, &mut r),
        "nebula" => nebula(n, &mut r),
        _ => helix(n, &mut r),
    }
}

fn target_points(shape: &str) -> &'static [Point] {
    static BUST: OnceLock<Vec<Point>> = OnceLock::new();
    static HELIX: OnceLock<Vec<Point>> = OnceLock::new();
    static CUBE: OnceLock<Vec<Point>> = OnceLock::new();
    static CRYSTAL: OnceLock<Vec<Point>> = OnceLock::new();
    static NEBULA: OnceLock<Vec<Point>> = OnceLock::new();
    match canonical_shape(shape) {
        "bust" => BUST
            .get_or_init(|| shape_points("bust", LETTERS, SEED.wrapping_add("bust".len() as u32))),
        "cube" => CUBE
            .get_or_init(|| shape_points("cube", LETTERS, SEED.wrapping_add("cube".len() as u32))),
        "crystal" => CRYSTAL.get_or_init(|| {
            shape_points(
                "crystal",
                LETTERS,
                SEED.wrapping_add("crystal".len() as u32),
            )
        }),
        "nebula" => NEBULA.get_or_init(|| {
            shape_points("nebula", LETTERS, SEED.wrapping_add("nebula".len() as u32))
        }),
        _ => HELIX.get_or_init(|| {
            shape_points("helix", LETTERS, SEED.wrapping_add("helix".len() as u32))
        }),
    }
}

/// The letters of a still frame of `shape`, positioned in a `width` by
/// `height` box and ordered far to near so later letters paint on top.
pub fn letters(shape: &str, width: f32, height: f32) -> Vec<FigureLetter> {
    let n = LETTERS;
    let points = target_points(shape);
    let mut rng = Rng::new(SEED);
    let mut glyphs = Vec::with_capacity(n);
    let mut accents = Vec::with_capacity(n);
    for _ in 0..n {
        glyphs.push(rng.glyph());
        accents.push(if rng.next() < ACCENT_SHARE {
            1 + (rng.next() * 3.0).floor() as u8
        } else {
            0
        });
    }
    let angle = if shape == "bust" {
        STILL_BUST_ANGLE
    } else {
        STILL_ANGLE
    };
    let (ca, sa) = (angle.cos(), angle.sin());
    let (cx, sx) = (X_TILT.cos(), X_TILT.sin());
    let scale = width.min(height) * FILL;
    let (ox, oy) = (width / 2.0, height / 2.0);
    let mut projected = Vec::with_capacity(n);
    for (i, [x, y, z]) in points.iter().copied().enumerate() {
        let x1 = x * ca + z * sa;
        let z1 = -x * sa + z * ca;
        let y2 = y * cx - z1 * sx;
        let z2 = y * sx + z1 * cx;
        let f = CAMERA / (CAMERA + z2).max(0.3);
        projected.push((
            (ox + x1 * scale * f).clamp(4.0, width - 4.0),
            (oy + y2 * scale * f).clamp(4.0, height - 4.0),
            z2,
            f,
            i,
        ));
    }
    projected.sort_by(|a, b| b.2.total_cmp(&a.2));
    projected
        .into_iter()
        .map(|(x, y, z, f, i)| {
            let front = ((0.9 - z) / 1.8).clamp(0.0, 1.0);
            let base = 0.14 + 0.78 * front * front;
            let accent = accents[i];
            let tone = accent;
            let alpha = if accent != 0 {
                (base + 0.15).min(1.0)
            } else {
                base
            };
            let size = ((MAX_LETTER_PX.min(BASE_PX * (0.72 + 0.5 * front) * f) * 2.0).round()
                / 2.0)
                .clamp(6.0, MAX_LETTER_PX);
            FigureLetter {
                x,
                y,
                size,
                alpha,
                glyph: glyphs[i],
                tone,
            }
        })
        .collect()
}

fn ease(t: f32) -> f32 {
    if t <= 0.0 {
        0.0
    } else if t >= 1.0 {
        1.0
    } else {
        1.0 - (1.0 - t).powi(3)
    }
}

#[derive(Clone, Copy)]
struct Projected {
    i: usize,
    x: f32,
    y: f32,
    z: f32,
    f: f32,
    fade: f32,
}

/// The moving figure behind the banner: the web client's engine, driven by
/// explicit milliseconds and returning the letters to paint far to near.
pub struct FigureEngine {
    shape: &'static str,
    still: bool,
    from: Vec<Point>,
    to: &'static [Point],
    pos: Vec<Point>,
    delay: Vec<f32>,
    hot: Vec<f32>,
    acc: Vec<u8>,
    glyph: Vec<char>,
    drift_on: Vec<u8>,
    drift_vec: Vec<Point>,
    drift_phase: Vec<f32>,
    t0: Option<f64>,
    morph_at: f64,
    last_burst: f64,
    prev: Option<f64>,
    base: f32,
    tilt: f32,
    pointer: f32,
    last_angle: f32,
    sway_from: Option<(f32, f64)>,
    rng: Rng,
    swap_rng: Rng,
    order: Vec<Projected>,
    letters: Vec<FigureLetter>,
    last_frame_ms: Option<f64>,
}

impl FigureEngine {
    pub fn new(shape: &str, still: bool) -> Self {
        let n = LETTERS;
        let shape = canonical_shape(shape);
        let mut glyph_rng = Rng::new(SEED);
        let mut rng = Rng::new(SEED);
        let mut glyph = Vec::with_capacity(n);
        let mut acc = Vec::with_capacity(n);
        let mut delay = Vec::with_capacity(n);
        let hot = vec![0.0; n];
        let mut drift_on = vec![0u8; n];
        let mut drift_vec = vec![[0.0; 3]; n];
        let mut drift_phase = vec![0.0; n];
        for i in 0..n {
            glyph.push(glyph_rng.glyph());
            acc.push(if glyph_rng.next() < ACCENT_SHARE {
                1 + (glyph_rng.next() * 3.0).floor() as u8
            } else {
                0
            });
            delay.push(rng.next() * 0.7);
            if rng.next() < DRIFT_SHARE {
                drift_on[i] = 1;
                drift_vec[i] = on_sphere(&mut rng);
                drift_phase[i] = rng.next();
            }
        }
        let mut engine = Self {
            shape,
            still,
            from: vec![[0.0; 3]; n],
            to: target_points(shape),
            pos: vec![[0.0; 3]; n],
            delay,
            hot,
            acc,
            glyph,
            drift_on,
            drift_vec,
            drift_phase,
            t0: None,
            morph_at: 0.0,
            last_burst: 0.0,
            prev: None,
            base: STILL_ANGLE,
            tilt: 0.0,
            pointer: 0.0,
            last_angle: STILL_ANGLE,
            sway_from: None,
            rng,
            swap_rng: Rng::new(SEED ^ 0x9e37_79b9),
            order: Vec::with_capacity(n),
            letters: Vec::with_capacity(n),
            last_frame_ms: None,
        };
        engine.scatter();
        engine.pos = engine.from.clone();
        engine.sync_still();
        engine
    }

    pub fn shape(&self) -> &'static str {
        self.shape
    }

    pub fn is_still(&self) -> bool {
        self.still
    }

    pub fn letters(&self) -> &[FigureLetter] {
        &self.letters
    }

    pub fn morph(&mut self, shape: &str, now_ms: f64) {
        let shape = canonical_shape(shape);
        if shape == self.shape {
            return;
        }
        self.stamp(now_ms);
        let mode_change = (shape == "bust") != (self.shape == "bust");
        if !self.still && mode_change {
            self.sway_from = Some((self.last_angle, now_ms));
        }
        self.shape = shape;
        self.to = target_points(shape);
        self.from = self.pos.clone();
        for i in 0..LETTERS {
            self.delay[i] = self.rng.next() * 0.35;
            self.hot[i] = 1.0;
        }
        self.morph_at = now_ms;
        if mode_change || self.sway_from.is_none() {
            self.base = self.last_angle - self.tilt;
        }
        self.sync_still();
        self.last_frame_ms = None;
    }

    pub fn enter(&mut self, now_ms: f64) {
        self.stamp(now_ms);
        self.scatter();
        for i in 0..LETTERS {
            self.delay[i] = self.rng.next() * 0.7;
            self.hot[i] = 0.0;
        }
        self.morph_at = now_ms;
        self.last_burst = now_ms;
        self.pos = self.from.clone();
        self.sync_still();
        self.last_frame_ms = None;
    }

    pub fn set_still(&mut self, still: bool, now_ms: f64) {
        if self.still == still {
            return;
        }
        self.still = still;
        self.last_frame_ms = None;
        if still {
            self.sync_still();
            return;
        }
        if self.shape == "bust" {
            self.sway_from = Some((self.last_angle, now_ms));
        } else {
            self.base = self.last_angle - self.tilt;
        }
    }

    pub fn set_pointer(&mut self, dx: f32) {
        self.pointer = dx.clamp(-1.0, 1.0);
    }

    pub fn frame(&mut self, now_ms: f64, width: f32, height: f32) {
        if self.last_frame_ms == Some(now_ms) && self.letters.len() == LETTERS {
            return;
        }
        self.last_frame_ms = Some(now_ms);
        self.stamp(now_ms);
        let t0 = self.t0.unwrap_or(now_ms);
        let t = ((now_ms - t0) / 1000.0) as f32;
        let since = ((now_ms - self.morph_at) / 1000.0) as f32;
        let dt = match self.prev {
            None => 0.0,
            Some(prev) => (((now_ms - prev) / 1000.0).clamp(0.0, MAX_STEP_S)) as f32,
        };
        self.prev = Some(now_ms);
        let still = self.still;
        if !still && now_ms - self.last_burst >= BURST_EVERY_MS && since > 2.0 {
            self.last_burst = now_ms;
            self.burst(since);
        }
        self.tilt += (self.pointer * 0.5 - self.tilt) * (dt * 3.6).min(1.0);
        let sway = self.shape == "bust";
        if still {
            self.last_angle = if sway { STILL_BUST_ANGLE } else { STILL_ANGLE };
        } else {
            self.base += dt * SPIN_RAD_S;
            let target = if sway {
                (t * 0.45).sin() * SWAY_RAD + self.tilt
            } else {
                self.base + self.tilt
            };
            self.last_angle = self.blend_angle(target, now_ms);
        }
        let ca = self.last_angle.cos();
        let sa = self.last_angle.sin();
        let cx = X_TILT.cos();
        let sx = X_TILT.sin();
        let scale = width.min(height) * FILL;
        let ox = width / 2.0;
        let oy = height / 2.0;
        let hot_step = dt * 0.72;
        self.order.clear();
        for i in 0..LETTERS {
            let e = if still {
                1.0
            } else {
                ease((since - self.delay[i]) / (MORPH_MS / 1000.0))
            };
            let frm = self.from[i];
            let tgt = self.to[i];
            let mut p = [
                frm[0] + (tgt[0] - frm[0]) * e,
                frm[1] + (tgt[1] - frm[1]) * e,
                frm[2] + (tgt[2] - frm[2]) * e,
            ];
            self.pos[i] = p;
            if e >= 1.0 && self.hot[i] > 0.0 {
                self.hot[i] = (self.hot[i] - hot_step).max(0.0);
            }
            let mut fade = 1.0;
            if self.drift_on[i] != 0 && !still {
                let ph = (t * 0.11 + self.drift_phase[i]).rem_euclid(1.0);
                let d = ph * 0.9;
                let v = self.drift_vec[i];
                p[0] += v[0] * d;
                p[1] += v[1] * d * 0.6;
                p[2] += v[2] * d;
                fade = 1.0 - ph;
            }
            if !still && self.swap_rng.next() < SWAP_PROB {
                self.glyph[i] = self.swap_rng.glyph();
            }
            let x = p[0];
            let y = p[1];
            let z = p[2];
            let x1 = x * ca + z * sa;
            let z1 = -x * sa + z * ca;
            let y2 = y * cx - z1 * sx;
            let z2 = y * sx + z1 * cx;
            let f = CAMERA / (CAMERA + z2).max(0.3);
            self.order.push(Projected {
                i,
                x: ox + x1 * scale * f,
                y: oy + y2 * scale * f,
                z: z2,
                f,
                fade,
            });
        }
        self.order.sort_by(|a, b| b.z.total_cmp(&a.z));
        self.letters.clear();
        for k in 0..self.order.len() {
            let p = self.order[k];
            let front = ((0.9 - p.z) / 1.8).clamp(0.0, 1.0);
            let base = (0.14 + 0.78 * front * front) * p.fade;
            let acc = self.acc[p.i];
            let hot = self.hot[p.i];
            let tone = if acc != 0 {
                acc
            } else if hot > 0.72 {
                1
            } else {
                0
            };
            let alpha = if acc != 0 {
                (base + 0.15).min(1.0)
            } else {
                base
            };
            let size = ((MAX_LETTER_PX.min(BASE_PX * (0.72 + 0.5 * front) * p.f) * 2.0).round()
                / 2.0)
                .clamp(6.0, MAX_LETTER_PX);
            self.letters.push(FigureLetter {
                x: p.x,
                y: p.y,
                size,
                alpha,
                glyph: self.glyph[p.i],
                tone,
            });
        }
    }

    fn blend_angle(&mut self, target: f32, now_ms: f64) -> f32 {
        let Some((angle, at)) = self.sway_from else {
            return target;
        };
        let t = ((now_ms - at) / MORPH_MS as f64) as f32;
        if t >= 1.0 {
            self.sway_from = None;
            return target;
        }
        let gap =
            ((((angle - target) % TAU) + TAU + std::f32::consts::PI) % TAU) - std::f32::consts::PI;
        target + gap * (1.0 - t * t * (3.0 - 2.0 * t))
    }

    fn stamp(&mut self, now_ms: f64) {
        if self.t0.is_none() {
            self.t0 = Some(now_ms);
            self.morph_at = now_ms;
            self.last_burst = now_ms;
        }
    }

    fn sync_still(&mut self) {
        if !self.still {
            return;
        }
        let to = self.to;
        self.pos.copy_from_slice(to);
        self.from.copy_from_slice(to);
        self.hot.fill(0.0);
    }

    fn scatter(&mut self) {
        for i in 0..LETTERS {
            let [x, y, z] = on_sphere(&mut self.rng);
            let far = 2.2 + self.rng.next() * 1.6;
            self.from[i] = [x * far, y * far, z * far];
        }
    }

    fn burst(&mut self, since: f32) {
        let side = if self.rng.next() < 0.5 { -1.0 } else { 1.0 };
        for j in 0..BURST_LETTERS {
            let i = (self.rng.next() * LETTERS as f32).floor() as usize % LETTERS;
            let x = side * (2.4 + self.rng.next());
            let y = -0.9 + self.rng.next() * 0.6;
            let z = (self.rng.next() - 0.5) * 1.2;
            self.from[i] = [x, y, z];
            self.delay[i] = since + j as f32 * 0.05;
            self.hot[i] = 1.0;
            self.glyph[i] = self.rng.glyph();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{
        BURST_EVERY_MS, FigureEngine, LETTERS, MAX_LETTER_PX, MORPH_MS, SWAY_RAD, kind_shape,
        letters, target_points,
    };

    const W: f32 = 400.0;
    const H: f32 = 228.0;
    const SHAPES: [&str; 5] = ["helix", "bust", "cube", "crystal", "nebula"];

    fn moving(shape: &str) -> FigureEngine {
        FigureEngine::new(shape, false)
    }

    fn still(shape: &str) -> FigureEngine {
        FigureEngine::new(shape, true)
    }

    fn mean_dist(items: &[super::FigureLetter]) -> f32 {
        items
            .iter()
            .map(|item| ((item.x - W / 2.0).powi(2) + (item.y - H / 2.0).powi(2)).sqrt())
            .sum::<f32>()
            / items.len() as f32
    }

    fn tinted_count(items: &[super::FigureLetter]) -> usize {
        items.iter().filter(|item| item.tone > 0).count()
    }

    #[test]
    fn every_shape_projects_its_letters_inside_the_box() {
        for shape in ["helix", "bust", "cube", "crystal", "nebula"] {
            let letters = letters(shape, 300.0, 176.0);
            assert_eq!(letters.len(), LETTERS);
            for letter in &letters {
                assert!(letter.x.is_finite() && letter.y.is_finite());
                assert!(letter.x >= 0.0 && letter.x <= 300.0, "{shape}");
                assert!(letter.y >= 0.0 && letter.y <= 176.0, "{shape}");
                assert!(letter.size >= 6.0 && letter.size <= 22.5);
                assert!(letter.alpha > 0.0 && letter.alpha <= 1.0);
                assert!(letter.tone <= 3);
                assert!(letter.glyph.is_ascii_uppercase());
            }
        }
    }

    #[test]
    fn a_shape_holds_still_between_reads_and_kinds_keep_their_shape() {
        let first = letters("helix", 300.0, 176.0);
        let second = letters("helix", 300.0, 176.0);
        assert!(
            first
                .iter()
                .zip(second.iter())
                .all(|(a, b)| a.glyph == b.glyph && a.x == b.x && a.y == b.y)
        );
        assert!(first[0].x != letters("cube", 300.0, 176.0)[0].x);
        assert_eq!(kind_shape("profile"), "bust");
        assert_eq!(kind_shape("agent_case"), "cube");
        assert_eq!(kind_shape("agent_skill"), "crystal");
        assert_eq!(kind_shape("episode"), "helix");
    }

    #[test]
    fn targets_are_deterministic_and_bounded() {
        for shape in SHAPES {
            let a = target_points(shape);
            let b = target_points(shape);
            assert_eq!(a.len(), LETTERS);
            assert!(std::ptr::eq(a, b));
            for point in a {
                for value in point {
                    assert!(value.abs() <= 1.05, "{shape}: {value}");
                }
            }
        }
        assert_ne!(target_points("nebula"), target_points("cube"));
    }

    #[test]
    fn a_still_engine_matches_the_static_frame() {
        for shape in SHAPES {
            let mut engine = still(shape);
            engine.frame(0.0, W, H);
            let live = engine.letters();
            let fixed = letters(shape, W, H);
            assert_eq!(live.len(), fixed.len());
            for (a, b) in live.iter().zip(fixed.iter()) {
                assert_eq!(a.glyph, b.glyph, "{shape}");
                assert_eq!(a.tone, b.tone, "{shape}");
                assert!((a.x - b.x).abs() < 1e-3, "{shape}");
                assert!((a.y - b.y).abs() < 1e-3, "{shape}");
                assert!((a.size - b.size).abs() < 1e-3, "{shape}");
                assert!((a.alpha - b.alpha).abs() < 1e-3, "{shape}");
            }
        }
    }

    #[test]
    fn a_still_engine_is_assembled_at_once_and_keeps_its_tints() {
        let mut engine = still("cube");
        engine.frame(0.0, W, H);
        let first: Vec<(f32, f32)> = engine.letters().iter().map(|l| (l.x, l.y)).collect();
        let base = tinted_count(engine.letters());
        for t in (1000..=30000).step_by(1000) {
            engine.frame(t as f64, W, H);
            let now: Vec<(f32, f32)> = engine.letters().iter().map(|l| (l.x, l.y)).collect();
            assert_eq!(now, first);
            assert_eq!(tinted_count(engine.letters()), base);
        }
    }

    #[test]
    fn items_come_back_far_to_near() {
        let mut engine = moving("cube");
        for t in [0.0, 500.0, 2000.0, 9000.0] {
            engine.frame(t, W, H);
            let sizes: Vec<f32> = engine.letters().iter().map(|l| l.size).collect();
            for pair in sizes.windows(2) {
                assert!(pair[1] >= pair[0], "{t}: {pair:?}");
            }
        }
    }

    #[test]
    fn no_letter_is_drawn_larger_than_the_cap() {
        let mut engine = moving("cube");
        let mut largest = 0.0f32;
        for step in 0..=(3000 / 16) {
            engine.frame((step * 16) as f64, W, H);
            for item in engine.letters() {
                largest = largest.max(item.size);
            }
        }
        assert!(largest <= MAX_LETTER_PX, "{largest}");
    }

    #[test]
    fn entry_converges_and_enter_replays_it() {
        let mut engine = moving("cube");
        engine.frame(0.0, W, H);
        let first = mean_dist(engine.letters());
        engine.frame(3000.0, W, H);
        let last = mean_dist(engine.letters());
        assert!(first > last);
        engine.enter(10000.0);
        engine.frame(10000.0, W, H);
        let entered = mean_dist(engine.letters());
        assert!(entered > first * 0.8, "{entered} {first}");
        engine.frame(13000.0, W, H);
        assert!(mean_dist(engine.letters()) < first * 0.5);
    }

    #[test]
    fn a_morph_ends_on_the_new_shape() {
        let mut engine = moving("cube");
        engine.frame(0.0, W, H);
        engine.morph("crystal", 1000.0);
        let settled = 1000.0 + MORPH_MS as f64 + 800.0;
        assert!(settled < BURST_EVERY_MS);
        engine.frame(settled, W, H);
        for k in 0..LETTERS {
            for c in 0..3 {
                assert!((engine.pos[k][c] - engine.to[k][c]).abs() < 1e-6);
            }
        }
        assert_eq!(engine.shape(), "crystal");
    }

    #[test]
    fn a_morph_mid_flight_restarts_from_where_the_letters_are() {
        let mut engine = moving("bust");
        engine.frame(0.0, W, H);
        engine.morph("cube", 0.0);
        let mut t = 16;
        while t <= 399 {
            engine.frame(t as f64, W, H);
            t += 16;
        }
        engine.frame(399.0, W, H);
        let before = engine.pos.clone();
        let old_to = engine.to;
        let gap = before
            .iter()
            .zip(old_to.iter())
            .map(|(a, b)| (0..3).map(|c| (a[c] - b[c]).abs()).fold(0.0f32, f32::max))
            .fold(0.0f32, f32::max);
        assert!(gap > 0.2, "{gap}");
        engine.morph("helix", 400.0);
        engine.frame(400.0, W, H);
        for k in 0..LETTERS {
            for c in 0..3 {
                assert!((engine.pos[k][c] - before[k][c]).abs() < 0.01);
            }
        }
    }

    #[test]
    fn the_bust_sways_and_the_others_turn() {
        let mut bust = moving("bust");
        let mut t = 0;
        while t <= 20000 {
            bust.frame(t as f64, W, H);
            assert!(bust.last_angle.abs() <= SWAY_RAD + 0.5, "{t}");
            t += 100;
        }
        let mut helix = moving("helix");
        let mut last = f32::NEG_INFINITY;
        let mut t = 0;
        while t <= 20000 {
            helix.frame(t as f64, W, H);
            assert!(helix.last_angle > last, "{t}");
            last = helix.last_angle;
            t += 100;
        }
    }

    #[test]
    fn the_angle_stays_continuous_through_a_morph_to_and_from_the_bust() {
        let mut engine = moving("helix");
        let mut last: Option<f32> = None;
        let mut worst = 0.0f32;
        let mut t = 0;
        while t <= 16000 {
            if t == 5008 {
                engine.morph("bust", t as f64);
            }
            if t == 10000 {
                engine.morph("helix", t as f64);
            }
            engine.frame(t as f64, W, H);
            if let Some(previous) = last {
                worst = worst.max((engine.last_angle - previous).abs());
            }
            last = Some(engine.last_angle);
            t += 16;
        }
        assert!(worst < 0.05, "{worst}");
    }

    #[test]
    fn resumes_from_a_still_frame_without_snapping_the_angle() {
        for shape in ["helix", "bust"] {
            let mut engine = moving(shape);
            let mut t = 0;
            while t <= 4000 {
                engine.frame(t as f64, W, H);
                t += 16;
            }
            engine.set_still(true, 4000.0);
            engine.frame(4000.0, W, H);
            let held = engine.last_angle;
            engine.set_still(false, 20000.0);
            engine.frame(20016.0, W, H);
            assert!(
                (engine.last_angle - held).abs() < 0.05,
                "{shape}: {} vs {held}",
                engine.last_angle
            );
        }
    }

    #[test]
    fn bursts_are_rare_and_absent_when_still() {
        fn count(engine: &mut FigureEngine) -> usize {
            engine.frame(0.0, W, H);
            let base = tinted_count(engine.letters());
            let mut bursts = 0;
            let mut in_burst = false;
            let mut step = 1;
            while (step as f64) * 1000.0 / 60.0 <= 30000.0 {
                let t = (step as f64) * 1000.0 / 60.0;
                engine.frame(t, W, H);
                let over = tinted_count(engine.letters()) > base;
                if over && !in_burst {
                    bursts += 1;
                }
                in_burst = over;
                step += 1;
            }
            bursts
        }
        let n = count(&mut moving("cube"));
        assert!((3..=4).contains(&n), "{n}");
        assert_eq!(count(&mut still("cube")), 0);
    }

    #[test]
    fn the_pointer_tilts_the_figure_and_clamps() {
        let mut left = moving("helix");
        let mut right = moving("helix");
        left.set_pointer(-2.0);
        right.set_pointer(2.0);
        assert_eq!(left.pointer, -1.0);
        assert_eq!(right.pointer, 1.0);
        for step in 0..=120 {
            let t = (step * 16) as f64;
            left.frame(t, W, H);
            right.frame(t, W, H);
        }
        assert!(right.last_angle - left.last_angle > 0.5);
    }
}
