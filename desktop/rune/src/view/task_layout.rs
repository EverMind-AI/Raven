//! Layered task graph with crossing reduction, median alignment and routed edges.

use super::{
    FORK_GAP_X, FORK_GAP_Y, FORK_NODE_H as H, FORK_NODE_W as W, FORK_PAD as PAD, TaskNode,
};
use std::collections::{BTreeMap, BTreeSet};

const STEP: f32 = H + FORK_GAP_Y;
const EDGE_SEP: f32 = 24.;
const PORT_GAP: f32 = 14.;

pub(super) struct Layout {
    pub positions: Vec<(String, f32, f32)>,
    pub size: [f32; 2],
    pub edges: Vec<Edge>,
}

pub(super) struct Edge {
    pub from: usize,
    pub to: usize,
    pub points: Vec<[f32; 2]>,
}

struct Graph {
    count: usize,
    ranks: Vec<Vec<usize>>,
    before: Vec<Vec<usize>>,
    after: Vec<Vec<usize>>,
    paths: Vec<Vec<usize>>,
}

fn order(ranks: &[Vec<usize>], size: usize) -> Vec<usize> {
    let mut index = vec![0; size];
    for rank in ranks {
        for (i, &v) in rank.iter().enumerate() {
            index[v] = i;
        }
    }
    index
}

impl Graph {
    fn new(nodes: &[TaskNode], depth: &[usize]) -> Self {
        let count = nodes.len();
        let mut g = Self {
            count,
            ranks: vec![vec![]; depth.iter().max().copied().unwrap_or(0) * 2 + 1],
            before: vec![vec![]; count],
            after: vec![vec![]; count],
            paths: vec![],
        };
        let ids = nodes
            .iter()
            .enumerate()
            .map(|(i, n)| (n.node_id.as_str(), i))
            .collect::<BTreeMap<_, _>>();
        let mut rank = depth.iter().map(|d| 2 * d).collect::<Vec<_>>();
        // Half ranks let a fan spread before the first layer it skips.
        for (v, node) in nodes.iter().enumerate() {
            let mut seen = BTreeSet::new();
            for dep in &node.depends_on {
                let Some(&u) = ids.get(dep.as_str()) else {
                    continue;
                };
                if depth[u] >= depth[v] || !seen.insert(u) {
                    continue;
                }
                let mut path = vec![u];
                for layer in rank[u] + 1..rank[v] {
                    path.push(rank.len());
                    rank.push(layer);
                    g.before.push(vec![]);
                    g.after.push(vec![]);
                }
                path.push(v);
                for pair in path.windows(2) {
                    g.after[pair[0]].push(pair[1]);
                    g.before[pair[1]].push(pair[0]);
                }
                g.paths.push(path);
            }
        }
        let mut visited = vec![false; rank.len()];
        let mut stack = (0..count)
            .rev()
            .filter(|&i| depth[i] == 0)
            .collect::<Vec<_>>();
        while let Some(v) = stack.pop() {
            if !visited[v] {
                visited[v] = true;
                g.ranks[rank[v]].push(v);
                stack.extend(g.after[v].iter().rev().copied());
            }
        }
        for (i, seen) in visited.into_iter().enumerate() {
            if !seen {
                g.ranks[rank[i]].push(i);
            }
        }
        g
    }

    fn reorder(&mut self) {
        let mut ranks = self.ranks.clone();
        let mut pos = order(&ranks, self.before.len());
        let mut best = usize::MAX;
        let mut stale = 0;
        for pass in 0..16 {
            let up = pass % 2 == 0;
            let mut reverse = true;
            let neighbours = if up { &self.after } else { &self.before };
            for d in 1..ranks.len() {
                let index = if up { ranks.len() - 1 - d } else { d };
                let rank = &mut ranks[index];
                rank.sort_unstable();
                let mut movable = rank
                    .iter()
                    .copied()
                    .filter(|&v| !neighbours[v].is_empty())
                    .map(|v| {
                        let adj = &neighbours[v];
                        let score =
                            adj.iter().map(|&w| pos[w]).sum::<usize>() as f64 / adj.len() as f64;
                        (v, score)
                    })
                    .collect::<Vec<_>>();
                let mut used = false;
                movable.sort_by(|&(a, x), &(b, y)| {
                    x.total_cmp(&y).then_with(|| {
                        used |= x != 0.;
                        if reverse { b.cmp(&a) } else { a.cmp(&b) }
                    })
                });
                if used && pass % 4 >= 2 {
                    reverse = !reverse;
                }
                for (v, (new, _)) in rank
                    .iter_mut()
                    .filter(|v| !neighbours[**v].is_empty())
                    .zip(movable)
                {
                    *v = new;
                }
                for (i, &v) in rank.iter().enumerate() {
                    pos[v] = i;
                }
            }
            let mut crossings = 0;
            for rank in &ranks {
                let mut earlier = Vec::new();
                for &v in rank {
                    for &w in &self.after[v] {
                        crossings += earlier.iter().filter(|&&x| x > pos[w]).count();
                    }
                    earlier.extend(self.after[v].iter().map(|&w| pos[w]));
                }
            }
            if crossings <= best {
                self.ranks.clone_from(&ranks);
                if crossings < best {
                    stale = 0;
                }
                best = crossings;
            }
            stale += 1;
            if stale == 4 {
                break;
            }
        }
    }

    fn extent(&self, v: usize) -> f32 {
        if v < self.count {
            (W + FORK_GAP_X) / 2.
        } else {
            EDGE_SEP / 2.
        }
    }

    // Brandes-Kopf alignment in one of the four sweep directions. An inner
    // segment has priority over any crossing edge that touches a real box.
    fn sweep(&self, up: bool, right: bool) -> Vec<f32> {
        let mut ranks = self.ranks.clone();
        if up {
            ranks.reverse();
        }
        if right {
            for rank in &mut ranks {
                rank.reverse();
            }
        }
        let size = self.before.len();
        let pos = order(&ranks, size);
        let mut root = (0..size).collect::<Vec<_>>();
        let adjacent = if up { &self.after } else { &self.before };
        for rank in &ranks {
            let inner = rank
                .iter()
                .copied()
                .filter(|&v| v >= self.count)
                .filter_map(|v| {
                    let &u = adjacent[v].first()?;
                    (u >= self.count).then_some((pos[u], pos[v]))
                })
                .collect::<Vec<_>>();
            let mut floor = 0;
            for &v in rank {
                let mut neighbors = adjacent[v].clone();
                if neighbors.is_empty() {
                    continue;
                }
                neighbors.sort_by_key(|&u| pos[u]);
                for &u in &neighbors[(neighbors.len() - 1) / 2..=neighbors.len() / 2] {
                    if pos[u] < floor
                        || (u < self.count || v < self.count)
                            && inner.iter().any(|&(a, b)| {
                                (pos[u] < a && pos[v] > b) || (pos[u] > a && pos[v] < b)
                            })
                    {
                        continue;
                    }
                    root[v] = root[u];
                    floor = pos[u] + 1;
                    break;
                }
            }
        }
        let mut next = vec![Vec::new(); size];
        let mut degree = vec![0usize; size];
        for rank in &ranks {
            for pair in rank.windows(2) {
                let a = root[pair[0]];
                let b = root[pair[1]];
                next[a].push((b, self.extent(pair[0]) + self.extent(pair[1])));
                degree[b] += 1;
            }
        }
        let mut x = vec![0f32; size];
        let mut ready = (0..size)
            .filter(|&i| root[i] == i && degree[i] == 0)
            .collect::<Vec<_>>();
        let mut sorted = Vec::new();
        while let Some(a) = ready.pop() {
            sorted.push(a);
            for &(b, sep) in &next[a] {
                x[b] = x[b].max(x[a] + sep);
                degree[b] -= 1;
                if degree[b] == 0 {
                    ready.push(b);
                }
            }
        }
        for a in sorted.into_iter().rev() {
            if let Some(limit) = next[a].iter().map(|&(b, sep)| x[b] - sep).reduce(f32::min) {
                x[a] = x[a].max(limit);
            }
        }
        root.into_iter()
            .map(|i| if right { -x[i] } else { x[i] })
            .collect()
    }

    fn align(&self) -> Vec<f32> {
        let mut sets = [
            self.sweep(false, false),
            self.sweep(false, true),
            self.sweep(true, false),
            self.sweep(true, true),
        ];
        let (left, right) = sets
            .iter()
            .map(|s| {
                let mut low = f32::INFINITY;
                let mut high = f32::NEG_INFINITY;
                for (i, &x) in s.iter().enumerate() {
                    let half = if i < self.count { W / 2. } else { 0. };
                    low = low.min(x - half);
                    high = high.max(x + half);
                }
                (
                    low,
                    high,
                    s.iter().copied().reduce(f32::min).unwrap(),
                    s.iter().copied().reduce(f32::max).unwrap(),
                )
            })
            .min_by(|a, b| (a.1 - a.0).total_cmp(&(b.1 - b.0)))
            .map(|v| (v.2, v.3))
            .unwrap();
        for (i, set) in sets.iter_mut().enumerate() {
            let delta = if i % 2 == 0 {
                left - set.iter().copied().reduce(f32::min).unwrap()
            } else {
                right - set.iter().copied().reduce(f32::max).unwrap()
            };
            for x in set {
                *x += delta;
            }
        }
        (0..self.before.len())
            .map(|i| {
                let mut points = sets.each_ref().map(|s| s[i]);
                points.sort_by(f32::total_cmp);
                (points[1] + points[2]) / 2.
            })
            .collect()
    }
}

fn ports(edges: &mut [Edge], outgoing: bool) {
    let mut groups = BTreeMap::<usize, Vec<usize>>::new();
    for (i, e) in edges.iter().enumerate() {
        groups
            .entry(if outgoing { e.from } else { e.to })
            .or_default()
            .push(i);
    }
    for list in groups.values_mut() {
        if list.len() < 2 {
            continue;
        }
        let heading = |i: usize| {
            let p = &edges[i].points;
            p[if outgoing { 1 } else { p.len() - 2 }][0]
        };
        list.sort_by(|&a, &b| heading(a).total_cmp(&heading(b)));
        let gaps = (list.len() - 1) as f32;
        let span = (gaps * PORT_GAP).min(W * 0.6);
        for (i, &idx) in list.iter().enumerate() {
            let pts = &mut edges[idx].points;
            let at = if outgoing { 0 } else { pts.len() - 1 };
            pts[at][0] += span * (i as f32 / gaps - 0.5);
        }
    }
}

pub(super) fn layout(nodes: &[TaskNode]) -> Layout {
    if nodes.is_empty() {
        return Layout {
            positions: Vec::new(),
            edges: Vec::new(),
            size: [PAD * 2.; 2],
        };
    }
    let depth = crate::app::task_layers(nodes)
        .into_iter()
        .map(|p| p.layer)
        .collect::<Vec<_>>();
    let mut g = Graph::new(nodes, &depth);
    g.reorder();
    let mut x = g.align();
    let left = x[..nodes.len()].iter().copied().reduce(f32::min).unwrap();
    let right = x[..nodes.len()].iter().copied().reduce(f32::max).unwrap();
    let right = right.max(-W / 2.);
    let width = right - left + W + 2. * PAD;
    let mut agree = 0i64;
    for (i, &d) in depth.iter().enumerate() {
        for j in 0..i {
            if depth[j] == d {
                agree += (x[i] - x[j]).signum() as i64;
            }
        }
    }
    for v in &mut x {
        *v += PAD + W / 2. - left;
        if agree < 0 {
            *v = width - *v;
        }
    }
    let y = |i: usize| PAD + depth[i] as f32 * STEP;
    let positions = nodes
        .iter()
        .enumerate()
        .map(|(i, node)| (node.node_id.clone(), x[i] - W / 2., y(i)))
        .collect();
    let mut edges = Vec::new();
    for path in &g.paths {
        let from = path[0];
        let to = *path.last().unwrap();
        let mut points = vec![[x[from], y(from) + H]];
        for (i, &dummy) in path
            .iter()
            .enumerate()
            .take(path.len() - 1)
            .skip(2)
            .step_by(2)
        {
            let top = y(from) + (i / 2) as f32 * STEP;
            points.extend([[x[dummy], top], [x[dummy], top + H]]);
        }
        points.push([x[to], y(to)]);
        edges.push(Edge { from, to, points });
    }
    ports(&mut edges, true);
    ports(&mut edges, false);
    Layout {
        positions,
        edges,
        size: [
            width,
            2. * PAD + H + *depth.iter().max().unwrap() as f32 * STEP,
        ],
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn graph(deps: &[&str]) -> Layout {
        layout(
            &deps
                .iter()
                .enumerate()
                .map(|(i, deps)| TaskNode {
                    node_id: char::from(b'a' + i as u8).to_string(),
                    depends_on: deps.chars().map(|c| c.to_string()).collect(),
                    ..Default::default()
                })
                .collect::<Vec<_>>(),
        )
    }

    fn check_paths(g: &Layout) {
        for e in &g.edges {
            for hop in e.points.windows(2) {
                let [x, y] = hop[0];
                let [end, bottom] = hop[1];
                assert!(bottom > y);
                for (_, left, top) in &g.positions {
                    assert!(
                        x.max(end) <= *left
                            || x.min(end) >= left + W
                            || bottom <= *top
                            || y >= top + H
                    );
                }
            }
        }
    }

    #[test]
    fn skipping_the_outline_routes_each_research_step_to_a_distinct_build_port() {
        let g = graph(&["", "", "", "abc", "dabc"]);
        assert_eq!(g.size, [652., 346.]);
        assert_eq!(
            g.positions.iter().map(|p| p.1).collect::<Vec<_>>(),
            [12., 234., 444., 175.5, 234.]
        );
        assert_eq!(g.edges.len(), 7);
        assert_eq!(
            g.edges
                .iter()
                .filter(|e| e.points.len() > 2)
                .map(|e| e.points[1][0])
                .collect::<Vec<_>>(),
            [156.5, 425., 554.]
        );
        let mut ports = g
            .edges
            .iter()
            .filter(|e| e.to == 4)
            .map(|e| e.points.last().unwrap()[0])
            .collect::<Vec<_>>();
        ports.sort_by(f32::total_cmp);
        assert_eq!(ports, [311., 325., 339., 353.]);
        check_paths(&g);
    }

    #[test]
    fn mixed_fan_in_and_fan_out_route_past_two_layers() {
        let g = graph(&["", "", "a", "ab", "cda", "eb"]);
        assert_eq!(g.size, [512.5, 468.]);
        assert_eq!(
            g.positions.iter().map(|p| p.1).collect::<Vec<_>>(),
            [36., 304.5, 12., 246., 129., 246.]
        );
        assert_eq!(
            g.edges.last().unwrap().points[1..5],
            [[461., 134.], [461., 212.], [461., 256.], [461., 334.]]
        );
        check_paths(&g);
    }

    #[test]
    fn mirroring_preserves_fan_order_and_reduces_crossings() {
        let g = graph(&["", "a", "a", "bc"]);
        assert_eq!(g.positions[1].1, 12.);
        assert_eq!(g.positions[2].1, 222.);
        let g = graph(&["", "", "b", "a"]);
        assert_eq!(g.positions[0].1, g.positions[3].1);
        assert_eq!(g.positions[1].1, g.positions[2].1);
        assert_eq!(graph(&["a", "aabz"]).edges.len(), 1);
        assert_eq!(graph(&["b", "a"]).positions.len(), 2);
        assert_eq!(graph(&[]).size, [24., 24.]);
    }
}
