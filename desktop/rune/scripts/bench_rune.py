#!/usr/bin/env python3
"""Repeatable benchmarks for the Rune desktop and browser client.

Build the headless binary first, then run this script against it:

    cargo build --locked --bin raven-rune
    python3 scripts/bench_rune.py --binary target/debug/raven-rune

Each case drives the real headless Rune view through the benchmark scenes in
`src/lib.rs` and reads the element tree, frame CPU summary and first-pixel
marker that Rune's tooling prints. Peak RSS comes from wait4() on the child
process. Structural virtualization checks are hard assertions; timings and
memory are reported for comparison and are not gated, because CI runner speed
varies and only the element-tree bounds are deterministic.

Rendered startup runs use a headless wgpu adapter when one is available and
fall back to Rune's CpuPainter otherwise; the report names the renderer. GPU
memory (VRAM) is not measured: the headless tooling exposes no VRAM counters
and the benchmark host may have no discrete GPU.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import statistics
import sys
import tempfile
import time
from pathlib import Path

BENCH_ROOT = Path(__file__).resolve().parent.parent

FIRST_PIXELS_RE = re.compile(r"^rune-first-pixels (\{.*\})$", re.MULTILINE)
FRAMES_RE = re.compile(
    r"rune: (\d+) frames at ([\d.]+) fps, gpu init ([\d.]+) ms, "
    r"first frame ([\d.]+) ms, frame cpu mean ([\d.]+) ms p50 ([\d.]+) "
    r"p95 ([\d.]+) max ([\d.]+), (\d+) instances"
)
FRAME_BUDGET_RE = re.compile(
    r"rune: frame cpu p99 ([\d.]+) ms, over budget (\d+) of (\d+) frames"
)
LAYOUT_RE = re.compile(
    r"rune: animating frames (\d+) \(cpu p50 ([\d.]+) p95 ([\d.]+) ms\), "
    r"at-rest frames (\d+) .*?, layout nodes (\d+), glyphs (\d+)"
)

TRANSCRIPT_ID_RE = re.compile(
    r"^(?:ask-copy|reply-copy|reply-branch|markdown|date)-(\d+)$"
)
TURN_NAV_RE = re.compile(r"^turn-nav-mark-(\d+)$")
TRAJECTORY_ROW_RE = re.compile(r"^trajectory-wf-row-(entry-\d+)$")
TRAJECTORY_BLOCK_RE = re.compile(r"^trajectory-sec-(.+)$")
TRAJECTORY_TAB_RE = re.compile(r"^trajectory-tab-(.+)$")
BLOCK_MESSAGE_RE = re.compile(r"^trajectory-msg-(?:open|fold)-(\d+)$")
WATERFALL_ROW_RE = re.compile(r"^trajectory-wf-(?:agent|turn|row)-")


class BenchmarkError(RuntimeError):
    pass


def run_measured(argv: list[str], env: dict[str, str], timeout_s: float) -> dict:
    """Run a child process and collect wall time, exit status and peak RSS."""
    if os.name != "posix":
        raise BenchmarkError("bench_rune.py needs a POSIX host for wait4() RSS metrics")

    with tempfile.TemporaryDirectory(prefix="rune-bench-io-") as io_dir:
        out_path = Path(io_dir) / "stdout"
        err_path = Path(io_dir) / "stderr"
        started = time.perf_counter()
        pid = os.fork()
        if pid == 0:
            try:
                os.setsid()
                fd_in = os.open(os.devnull, os.O_RDONLY)
                fd_out = os.open(str(out_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                fd_err = os.open(str(err_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                os.dup2(fd_in, 0)
                os.dup2(fd_out, 1)
                os.dup2(fd_err, 2)
                os.close(fd_in)
                os.close(fd_out)
                os.close(fd_err)
                os.execvpe(argv[0], argv, env)
            except BaseException as exc:  # pragma: no cover - only runs in the child
                try:
                    os.write(2, f"bench child failed: {exc}\n".encode())
                finally:
                    os._exit(127)

        status = None
        usage = None
        while True:
            done, st, ru = os.wait4(pid, os.WNOHANG)
            if done == pid:
                status, usage = st, ru
                break
            if time.perf_counter() - started > timeout_s:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except OSError:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
                try:
                    os.wait4(pid, 0)
                except ChildProcessError:
                    pass
                raise BenchmarkError(
                    f"timed out after {timeout_s:.0f}s: {' '.join(argv)}"
                )
            time.sleep(0.01)
        wall_ms = (time.perf_counter() - started) * 1000.0
        if sys.platform == "darwin":
            rss_mib = usage.ru_maxrss / (1024.0 * 1024.0)
        else:
            rss_mib = usage.ru_maxrss / 1024.0
        return {
            "exit_code": os.waitstatus_to_exitcode(status),
            "wall_ms": wall_ms,
            "cpu_ms": (usage.ru_utime + usage.ru_stime) * 1000.0,
            "peak_rss_mib": rss_mib,
            "stdout": out_path.read_text(encoding="utf-8", errors="replace"),
            "stderr": err_path.read_text(encoding="utf-8", errors="replace"),
        }


def parse_summary(stdout: str, stderr: str) -> dict:
    summary: dict = {}
    marker = FIRST_PIXELS_RE.search(stdout)
    if marker:
        summary["first_pixels"] = json.loads(marker.group(1))
    frames = FRAMES_RE.search(stderr)
    if frames:
        summary["frames"] = int(frames.group(1))
        summary["fps"] = float(frames.group(2))
        summary["gpu_init_ms"] = float(frames.group(3))
        summary["first_frame_ms"] = float(frames.group(4))
        summary["frame_cpu_mean_ms"] = float(frames.group(5))
        summary["frame_cpu_p50_ms"] = float(frames.group(6))
        summary["frame_cpu_p95_ms"] = float(frames.group(7))
        summary["frame_cpu_max_ms"] = float(frames.group(8))
        summary["instances"] = int(frames.group(9))
    budget = FRAME_BUDGET_RE.search(stderr)
    if budget:
        summary["frame_cpu_p99_ms"] = float(budget.group(1))
        summary["frames_over_budget"] = int(budget.group(2))
        summary["steady_frames"] = int(budget.group(3))
    layout = LAYOUT_RE.search(stderr)
    if layout:
        summary["animating_frames"] = int(layout.group(1))
        summary["anim_cpu_p50_ms"] = float(layout.group(2))
        summary["anim_cpu_p95_ms"] = float(layout.group(3))
        summary["rest_frames"] = int(layout.group(4))
        summary["layout_nodes"] = int(layout.group(5))
        summary["glyphs"] = int(layout.group(6))
    if "falling back to CpuPainter" in stderr or "CpuPainter" in stderr:
        summary["renderer"] = "cpu-painter"
    elif frames and float(frames.group(3)) > 0.0:
        summary["renderer"] = "wgpu-headless"
    elif frames:
        summary["renderer"] = "layout-only"
    else:
        summary["renderer"] = "unknown"
    return summary


def tree_metrics(tree: dict, tree_bytes: int) -> dict:
    elements = tree.get("elements", [])
    keys = [e.get("key") for e in elements if isinstance(e.get("key"), str)]
    transcript_ids = set()
    turn_marks = 0
    trajectory_rows = set()
    trajectory_blocks = set()
    trajectory_tabs = set()
    block_messages = set()
    waterfall_rows = 0
    for key in keys:
        match = TRANSCRIPT_ID_RE.match(key)
        if match:
            transcript_ids.add(int(match.group(1)))
        if TURN_NAV_RE.match(key):
            turn_marks += 1
        match = TRAJECTORY_ROW_RE.match(key)
        if match:
            trajectory_rows.add(match.group(1))
        match = TRAJECTORY_BLOCK_RE.match(key)
        if match:
            trajectory_blocks.add(match.group(1))
        match = TRAJECTORY_TAB_RE.match(key)
        if match:
            trajectory_tabs.add(match.group(1))
        match = BLOCK_MESSAGE_RE.match(key)
        if match:
            block_messages.add(int(match.group(1)))
        if WATERFALL_ROW_RE.match(key):
            waterfall_rows += 1
    warnings = tree.get("warnings", [])
    return {
        "elements": len(elements),
        "keyed_elements": len(keys),
        "tree_json_kib": round(tree_bytes / 1024.0, 1),
        "warnings": len(warnings),
        "mounted_transcript_rows": len(transcript_ids),
        "transcript_ids": sorted(transcript_ids),
        "turn_nav_marks": turn_marks,
        "mounted_trajectory_rows": len(trajectory_rows),
        "trajectory_row_ids": sorted(trajectory_rows),
        "mounted_trajectory_blocks": len(trajectory_blocks),
        "mounted_trajectory_tabs": len(trajectory_tabs),
        "mounted_block_messages": len(block_messages),
        "mounted_waterfall_rows": waterfall_rows,
        "has_block_more_button": any(k.startswith("trajectory-msg-fold-") for k in keys),
    }


def read_tree(path: Path) -> dict:
    if not path.exists():
        raise BenchmarkError(f"missing element tree: {path}")
    raw = path.read_bytes()
    try:
        tree = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BenchmarkError(f"invalid element tree {path}: {exc}") from exc
    return tree_metrics(tree, len(raw))


def case_run(
    binary: str,
    scene: str,
    *,
    rendered: bool = False,
    script_events: list[dict] | None = None,
    tree_at: list[str] | None = None,
    at: float = 0.1,
    timeout_s: float = 240.0,
) -> dict:
    """Run one benchmark case once and return the parsed measurements."""
    with tempfile.TemporaryDirectory(prefix="rune-bench-case-") as work:
        work_dir = Path(work)
        tree_path = work_dir / "tree.json"
        args = ["--scene", scene, "--tree", str(tree_path), "--at", f"{at:.2f}"]
        if rendered:
            args += ["--snap", str(work_dir / "shot.png"), "--first-pixels"]
        if script_events is not None:
            script_path = work_dir / "script.json"
            script_path.write_text(
                json.dumps({"events": script_events}), encoding="utf-8"
            )
            args += ["--script", str(script_path)]
        if tree_at:
            args += ["--tree-at", ",".join(tree_at)]
        env = os.environ.copy()
        env["RUNE_DIRS_ROOT"] = str(work_dir / "rune-dirs")
        env.pop("RUNE_INSPECT_SOCKET", None)
        result = run_measured([binary] + args, env, timeout_s)
        if result["exit_code"] != 0:
            raise BenchmarkError(
                f"scene {scene} exited {result['exit_code']}\n"
                f"stderr:\n{result['stderr'][-2000:]}"
            )
        summary = parse_summary(result["stdout"], result["stderr"])
        metrics: dict = {
            "wall_ms": round(result["wall_ms"], 1),
            "cpu_ms": round(result["cpu_ms"], 1),
            "peak_rss_mib": round(result["peak_rss_mib"], 1),
        }
        for key in (
            "frames",
            "gpu_init_ms",
            "first_frame_ms",
            "frame_cpu_mean_ms",
            "frame_cpu_p50_ms",
            "frame_cpu_p95_ms",
            "frame_cpu_max_ms",
            "frame_cpu_p99_ms",
            "frames_over_budget",
            "steady_frames",
            "animating_frames",
            "anim_cpu_p50_ms",
            "anim_cpu_p95_ms",
            "rest_frames",
            "instances",
            "layout_nodes",
            "glyphs",
        ):
            if key in summary:
                metrics[key] = summary[key]
        if "first_pixels" in summary:
            marker = summary["first_pixels"]
            metrics["headless_ms"] = round(marker.get("headless_ms", 0.0), 1)
            metrics["state_ms"] = round(marker.get("state_ms", 0.0), 1)
            metrics["runtime_ms"] = round(marker.get("runtime_ms", 0.0), 3)
            metrics["pixel_bytes"] = marker.get("pixel_bytes")
            metrics["first_pixels_gpu_init_ms"] = round(
                marker.get("gpu_init_ms", 0.0), 1
            )
            metrics["first_pixels_frame_cpu_ms"] = round(
                marker.get("frame_cpu_ms", 0.0), 1
            )
            metrics["readback_ms"] = round(marker.get("readback_ms", 0.0), 1)
        renderer = summary.get("renderer", "unknown")
        if tree_at:
            checkpoints = []
            for index, t in enumerate(tree_at):
                checkpoint = {"t": float(t)}
                checkpoint.update(read_tree(work_dir / f"tree.{index}.json"))
                checkpoints.append(checkpoint)
            metrics["checkpoints"] = checkpoints
            initial_tree = read_tree(work_dir / "tree.json")
            metrics.update(
                {
                    key: value
                    for key, value in initial_tree.items()
                    if key not in ("transcript_ids", "trajectory_row_ids")
                }
            )
        else:
            metrics.update(read_tree(tree_path))
        return {"metrics": metrics, "renderer": renderer}


def median_metrics(runs: list[dict]) -> dict:
    if len(runs) == 1:
        return runs[0]["metrics"]
    merged: dict = {}
    numeric_keys: dict[str, list[float]] = {}
    for run in runs:
        for key, value in run["metrics"].items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                numeric_keys.setdefault(key, []).append(value)
            elif key == "checkpoints":
                merged.setdefault(key, value)
            elif isinstance(value, list):
                merged.setdefault(key, value)
            else:
                merged[key] = value
    for key, values in numeric_keys.items():
        if key in ("elements", "keyed_elements", "mounted_transcript_rows", "turn_nav_marks",
                   "mounted_trajectory_rows", "mounted_trajectory_blocks",
                   "mounted_trajectory_tabs", "mounted_block_messages",
                   "mounted_waterfall_rows", "warnings", "frames"):
            merged[key] = int(values[0])
        elif key in ("wall_ms", "cpu_ms", "peak_rss_mib", "headless_ms", "state_ms",
                     "runtime_ms", "gpu_init_ms", "first_frame_ms",
                     "frame_cpu_mean_ms", "frame_cpu_p50_ms",
                     "frame_cpu_p95_ms", "frame_cpu_max_ms",
                     "first_pixels_gpu_init_ms", "first_pixels_frame_cpu_ms",
                     "readback_ms", "tree_json_kib"):
            merged[key] = round(statistics.median(values), 1)
        else:
            merged[key] = values[0]
    return merged


def script_for(kind: str) -> list[dict]:
    if kind == "transcript_scroll":
        return [
            {"t": round(0.30 + 0.40 * step, 2), "type": "wheel", "key": "conversation", "dy": 3200}
            for step in range(5)
        ]
    if kind == "trajectory_scroll":
        return [
            {"t": round(0.30 + 0.30 * step, 2), "type": "wheel", "x": 180, "y": 420, "dy": -2400}
            for step in range(5)
        ]
    raise ValueError(kind)


TRANSCRIPT_SCROLL_TIMES = ["0.25", "0.65", "1.05", "1.45", "1.85", "2.25"]
TRAJECTORY_SCROLL_TIMES = ["0.25", "0.55", "0.85", "1.15", "1.45", "1.75"]


def case_specs() -> list[dict]:
    return [
        {
            "name": "startup-demo",
            "scene": "demo",
            "rendered": True,
            "at": 0.0,
            "description": "Cold startup, first rendered frame, peak RSS and element tree of the demo scene",
        },
        {
            "name": "transcript-600-initial",
            "scene": "bench-transcript-600",
            "description": "600-entry / 300-turn transcript first layout: mounted rows and tree size",
        },
        {
            "name": "transcript-2400-initial",
            "scene": "bench-transcript-2400",
            "description": "2400-entry / 1200-turn transcript first layout: mounted rows and tree size",
        },
        {
            "name": "transcript-2400-rendered",
            "scene": "bench-transcript-2400",
            "rendered": True,
            "at": 0.0,
            "description": "2400-entry transcript cold first rendered frame: first-pixel marker, RSS and tree",
        },
        {
            "name": "transcript-2400-scroll",
            "scene": "bench-transcript-2400",
            "script": "transcript_scroll",
            "tree_at": TRANSCRIPT_SCROLL_TIMES,
            "description": "2400-entry transcript scrolled across six checkpoints: bounded mounted rows",
        },
        {
            "name": "trajectory-1200-initial",
            "scene": "bench-trajectory-1200",
            "description": "1200-entry trajectory with 240 blocks open: mounted rows, blocks and tabs",
        },
        {
            "name": "trajectory-1200-scroll",
            "scene": "bench-trajectory-1200",
            "script": "trajectory_scroll",
            "tree_at": TRAJECTORY_SCROLL_TIMES,
            "description": "1200-entry trajectory list scrolled across six checkpoints",
        },
        {
            "name": "block-400",
            "scene": "bench-block-400",
            "description": "400-message trajectory block rendered in the 200-item page chunk",
        },
        {
            "name": "waterfall-1200",
            "scene": "bench-waterfall-1200",
            "description": "1200-turn waterfall virtual list first layout",
        },
    ]


def check_case(name: str, result: dict) -> list[dict]:
    """Return named pass/fail checks for one benchmark case."""
    metrics = result["metrics"]
    checks: list[dict] = []

    def check(label: str, passed: bool, detail: str) -> None:
        checks.append({"name": f"{name}: {label}", "passed": bool(passed), "detail": detail})

    if name == "startup-demo":
        check(
            "first-pixels marker",
            "headless_ms" in metrics,
            f"headless_ms={metrics.get('headless_ms')}",
        )
        check(
            "element tree populated",
            metrics.get("elements", 0) > 50,
            f"elements={metrics.get('elements')}",
        )
        return checks

    if name == "transcript-2400-rendered":
        rows = metrics.get("mounted_transcript_rows", 0)
        check(
            "first-pixels marker",
            "headless_ms" in metrics,
            f"headless_ms={metrics.get('headless_ms')}",
        )
        check("rows mounted", 0 < rows <= 40, f"mounted={rows} of 2400")
        check(
            "tree size bounded",
            metrics.get("elements", 0) <= 8000,
            f"elements={metrics.get('elements')}",
        )
        return checks

    if name in ("transcript-600-initial", "transcript-2400-initial"):
        rows = metrics.get("mounted_transcript_rows", 0)
        total = 600 if name == "transcript-600-initial" else 2400
        turns = 300 if name == "transcript-600-initial" else 1200
        check("rows mounted", 0 < rows <= 40, f"mounted={rows} of {total}")
        check("virtualized", rows < total, f"mounted={rows} < {total}")
        check(
            "turn navigator marks",
            0 < metrics.get("turn_nav_marks", 0) <= turns,
            f"marks={metrics.get('turn_nav_marks')} turns={turns}",
        )
        check(
            "tree size bounded",
            metrics.get("elements", 0) <= 8000,
            f"elements={metrics.get('elements')}",
        )
        return checks

    if name == "transcript-2400-scroll":
        checkpoints = metrics.get("checkpoints", [])
        check("six checkpoints", len(checkpoints) == 6, f"count={len(checkpoints)}")
        bounded = all(0 < c.get("mounted_transcript_rows", 0) <= 40 for c in checkpoints)
        check(
            "mounted rows bounded at every checkpoint",
            bounded,
            f"rows={[c.get('mounted_transcript_rows') for c in checkpoints]}",
        )
        windows = {
            tuple(c.get("transcript_ids", [])[:1] + c.get("transcript_ids", [])[-1:])
            for c in checkpoints
        }
        check(
            "scrolling changes mounted rows",
            len(windows) >= 3,
            f"distinct windows={len(windows)}",
        )
        check(
            "tree size bounded at every checkpoint",
            all(c.get("elements", 0) <= 8000 for c in checkpoints),
            f"elements={[c.get('elements') for c in checkpoints]}",
        )
        return checks

    if name == "trajectory-1200-initial":
        rows = metrics.get("mounted_trajectory_rows", 0)
        blocks = metrics.get("mounted_trajectory_blocks", 0)
        tabs = metrics.get("mounted_trajectory_tabs", 0)
        check("entry rows mounted", 0 < rows <= 40, f"mounted={rows} of 1200")
        check("overview sections mounted", blocks > 0, f"mounted={blocks} of 240")
        check("tabs mounted", 0 < tabs <= 24, f"mounted={tabs} of 241")
        check(
            "tree size bounded",
            metrics.get("elements", 0) <= 8000,
            f"elements={metrics.get('elements')}",
        )
        return checks

    if name == "trajectory-1200-scroll":
        checkpoints = metrics.get("checkpoints", [])
        check("six checkpoints", len(checkpoints) == 6, f"count={len(checkpoints)}")
        check(
            "entry rows bounded at every checkpoint",
            all(0 < c.get("mounted_trajectory_rows", 0) <= 40 for c in checkpoints),
            f"rows={[c.get('mounted_trajectory_rows') for c in checkpoints]}",
        )
        windows = {
            tuple(c.get("trajectory_row_ids", [])[:1] + c.get("trajectory_row_ids", [])[-1:])
            for c in checkpoints
        }
        check(
            "scrolling changes mounted entries",
            len(windows) >= 3,
            f"distinct windows={len(windows)}",
        )
        return checks

    if name == "block-400":
        messages = metrics.get("mounted_block_messages", 0)
        check(
            "folded rows mounted",
            0 < messages <= 40,
            f"mounted={messages} of 400",
        )
        check(
            "folded rows stand in for the unopened rest",
            metrics.get("has_block_more_button", False)
            and metrics.get("mounted_block_messages", 0) < 400,
            f"folded={metrics.get('mounted_block_messages')}",
        )
        check(
            "tree size bounded",
            metrics.get("elements", 0) <= 12000,
            f"elements={metrics.get('elements')}",
        )
        return checks

    if name == "waterfall-1200":
        rows = metrics.get("mounted_waterfall_rows", 0)
        check("waterfall rows mounted", 0 < rows <= 40, f"mounted={rows} of 1201")
        check(
            "tree size bounded",
            metrics.get("elements", 0) <= 8000,
            f"elements={metrics.get('elements')}",
        )
        return checks

    return checks


def cross_checks(results: dict[str, dict]) -> list[dict]:
    checks: list[dict] = []
    small = results.get("transcript-600-initial", {}).get("metrics", {})
    large = results.get("transcript-2400-initial", {}).get("metrics", {})
    if small and large:
        a = small.get("mounted_transcript_rows", 0)
        b = large.get("mounted_transcript_rows", 0)
        checks.append(
            {
                "name": "transcript: mounted rows stay flat from 600 to 2400 entries",
                "passed": b <= a + 8,
                "detail": f"600={a} 2400={b}",
            }
        )
    return checks


def format_markdown(report: dict) -> str:
    lines = [
        "| Case | Scene | Renderer | Wall ms | CPU ms | Peak RSS MiB | First frame ms | Frame CPU p50/p95/max ms | Elements | Mounted | Tree KiB |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for case in report["cases"]:
        m = case["metrics"]
        def span(values: list[int]) -> str:
            return str(values[0]) if min(values) == max(values) else f"{min(values)}-{max(values)}"

        checkpoints = m.get("checkpoints")
        if checkpoints and any(c.get("mounted_trajectory_rows", 0) > 0 for c in checkpoints):
            rows = [c["mounted_trajectory_rows"] for c in checkpoints]
            blocks = [c.get("mounted_trajectory_blocks", 0) for c in checkpoints]
            tabs = [c.get("mounted_trajectory_tabs", 0) for c in checkpoints]
            mounted = (
                f"{span(rows)} entries / {span(blocks)} blocks / {span(tabs)} tabs"
            )
        elif checkpoints and any(c.get("mounted_transcript_rows", 0) > 0 for c in checkpoints):
            rows = [c["mounted_transcript_rows"] for c in checkpoints]
            mounted = f"{span(rows)} rows / {len(rows)} checkpoints"
        elif m.get("mounted_transcript_rows", 0) > 0:
            mounted = f"{m['mounted_transcript_rows']} rows"
        elif m.get("mounted_trajectory_rows", 0) > 0:
            mounted = (
                f"{m['mounted_trajectory_rows']} entries / "
                f"{m.get('mounted_trajectory_blocks', 0)} blocks / "
                f"{m.get('mounted_trajectory_tabs', 0)} tabs"
            )
        elif m.get("mounted_block_messages", 0) > 0:
            mounted = f"{m['mounted_block_messages']} messages"
        elif m.get("mounted_waterfall_rows", 0) > 0:
            mounted = f"{m['mounted_waterfall_rows']} rows"
        else:
            mounted = "-"
        p50 = m.get("frame_cpu_p50_ms")
        p95 = m.get("frame_cpu_p95_ms")
        pmax = m.get("frame_cpu_max_ms")
        cpu = (
            f"{p50:.1f} / {p95:.1f} / {pmax:.1f}"
            if p50 is not None and p95 is not None and pmax is not None
            else "-"
        )
        first = m.get("first_pixels_frame_cpu_ms", m.get("first_frame_ms"))
        lines.append(
            "| {name} | {scene} | {renderer} | {wall} | {cpu_total} | {rss} | {first} | {cpu} | {elements} | {mounted} | {tree} |".format(
                name=case["name"],
                scene=case["scene"],
                renderer=case["renderer"],
                wall=m.get("wall_ms", "-"),
                cpu_total=m.get("cpu_ms", "-"),
                rss=m.get("peak_rss_mib", "-"),
                first=f"{first:.1f}" if isinstance(first, (int, float)) else "-",
                cpu=cpu,
                elements=m.get("elements", "-"),
                mounted=mounted,
                tree=m.get("tree_json_kib", "-"),
            )
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--binary",
        default=str(BENCH_ROOT / "target" / "debug" / "raven-rune"),
        help="path to the built raven-rune binary (default: target/debug/raven-rune)",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="runs per case; timing and RSS are reported as the median",
    )
    parser.add_argument("--case", action="append", help="run only the named case (repeatable)")
    parser.add_argument("--json-out", help="write the full JSON report to this path")
    parser.add_argument("--markdown-out", help="write the Markdown summary to this path")
    parser.add_argument("--timeout", type=float, default=240.0, help="per-run timeout in seconds")
    args = parser.parse_args(argv)

    binary = Path(args.binary)
    if not binary.exists():
        parser.error(
            f"binary not found: {binary}\n"
            "build it first with: cargo build --locked --bin raven-rune"
        )
    if not os.access(binary, os.X_OK):
        parser.error(f"binary is not executable: {binary}")
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")

    specs = case_specs()
    if args.case:
        wanted = set(args.case)
        specs = [spec for spec in specs if spec["name"] in wanted]
        if not specs:
            parser.error(f"unknown case(s): {', '.join(sorted(wanted))}")

    report: dict = {
        "binary": str(binary),
        "repeat": args.repeat,
        "cases": [],
        "checks": [],
    }
    results: dict[str, dict] = {}
    failed = False
    for spec in specs:
        runs = []
        for _ in range(args.repeat):
            runs.append(
                case_run(
                    str(binary),
                    spec["scene"],
                    rendered=spec.get("rendered", False),
                    script_events=script_for(spec["script"]) if spec.get("script") else None,
                    tree_at=spec.get("tree_at"),
                    at=spec.get("at", 0.1),
                    timeout_s=args.timeout,
                )
            )
        merged = {
            "name": spec["name"],
            "scene": spec["scene"],
            "description": spec["description"],
            "renderer": runs[0]["renderer"],
            "metrics": median_metrics(runs),
        }
        checks = check_case(spec["name"], merged)
        merged["checks"] = checks
        report["cases"].append(merged)
        results[spec["name"]] = merged
        for item in checks:
            if not item["passed"]:
                failed = True
        c = merged["metrics"]
        print(
            f"{spec['name']}: wall={c.get('wall_ms')}ms rss={c.get('peak_rss_mib')}MiB "
            f"elements={c.get('elements')} "
            f"mounted_rows={c.get('mounted_transcript_rows', c.get('mounted_trajectory_rows', c.get('mounted_block_messages', c.get('mounted_waterfall_rows', '-'))))}"
        )

    extra = cross_checks(results)
    for item in extra:
        if not item["passed"]:
            failed = True
    report["checks"].extend(extra)

    markdown = format_markdown(report)
    print()
    print(markdown)
    print()
    total = sum(len(case["checks"]) for case in report["cases"]) + len(extra)
    print(f"checks: {total - sum(1 for c in report['cases'] for k in c['checks'] if not k['passed']) - sum(1 for k in extra if not k['passed'])}/{total} passed")
    for case in report["cases"]:
        for item in case["checks"]:
            if not item["passed"]:
                print(f"FAIL {item['name']}: {item['detail']}")
    for item in extra:
        if not item["passed"]:
            print(f"FAIL {item['name']}: {item['detail']}")

    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    if args.markdown_out:
        Path(args.markdown_out).write_text(markdown + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
