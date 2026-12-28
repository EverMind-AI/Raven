//! The memory page's letter figure: the point-cloud shapes the web client's
//! canvas draws, projected to letters the Rune view paints in place.

pub struct FigureLetter {
    pub x: f32,
    pub y: f32,
    pub size: f32,
    pub alpha: f32,
    pub glyph: char,
    pub tone: u8,
}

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

/// The letters of a still frame of `shape`, positioned in a `width` by
/// `height` box and ordered far to near so later letters paint on top.
pub fn letters(shape: &str, width: f32, height: f32) -> Vec<FigureLetter> {
    let n = LETTERS;
    let points = shape_points(shape, n, SEED.wrapping_add(shape.len() as u32));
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
    for (i, [x, y, z]) in points.into_iter().enumerate() {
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

#[cfg(test)]
mod tests {
    use super::{LETTERS, kind_shape, letters};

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
}
