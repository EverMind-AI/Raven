# /// script
# requires-python = ">=3.11"
# dependencies = ["cairosvg==2.8.2", "pillow==12.2.0"]
# ///

"""Render the Flat agent avatar CSS animations into animated WebP files.

The Flat drawings under assets/avatars/*.svg carry their motion as CSS
keyframes, which the Rune renderer does not execute. This script samples the
keyframes on a fixed timeline, applies the resulting transforms to the SVG
groups, rasterizes each frame with CairoSVG and writes an animated WebP next
to the source as <name>-flat.webp.

Regenerate only when the source artwork changes. With system Cairo installed,
run the following command from desktop/rune.
    uv run --no-project scripts/gen_flat_avatars.py
"""

from __future__ import annotations

import io
import re
import sys
from pathlib import Path

import cairosvg
from PIL import Image

FPS = 20
SIZE = 192
QUALITY = 82


def cubic_bezier(x1: float, y1: float, x2: float, y2: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lo, hi = 0.0, 1.0
    t = x
    for _ in range(24):
        mt = 1.0 - t
        bx = 3.0 * mt * mt * t * x1 + 3.0 * mt * t * t * x2 + t * t * t
        if bx < x:
            lo = t
        else:
            hi = t
        t = (lo + hi) / 2.0
    mt = 1.0 - t
    return 3.0 * mt * mt * t * y1 + 3.0 * mt * t * t * y2 + t * t * t


def ease_in_out(x: float) -> float:
    return cubic_bezier(0.42, 0.0, 0.58, 1.0, x)


def parse_keyframes(css: str, name: str) -> list[tuple[float, dict[str, float]]]:
    match = re.search(r"@keyframes\s+" + name + r"\s*\{(.*?\})\s*\}", css, re.S)
    if not match:
        raise ValueError(f"keyframes {name} not found")
    body = match.group(1)
    stops: list[tuple[float, dict[str, float]]] = []
    for stop in re.finditer(r"([^{}]+)\{([^{}]*)\}", body, re.S):
        positions = [part.strip() for part in stop.group(1).split(",") if part.strip()]
        transform = stop.group(2)
        values: dict[str, float] = {}
        for fn in re.finditer(r"(\w+)\(([^)]*)\)", transform):
            kind = fn.group(1)
            nums = [float(v) for v in re.findall(r"-?\d*\.?\d+", fn.group(2))]
            if kind == "translateY":
                values["ty"] = nums[0]
            elif kind == "translate":
                values["tx"] = nums[0]
                values["ty"] = nums[1] if len(nums) > 1 else 0.0
            elif kind == "rotate":
                values["rot"] = nums[0]
            elif kind == "scaleY":
                values["sy"] = nums[0]
        for position in positions:
            pct = 0.0 if position == "from" else 100.0 if position == "to" else float(position.rstrip("%"))
            stops.append((pct / 100.0, values))
    stops.sort(key=lambda entry: entry[0])
    return stops


def sample(stops: list[tuple[float, dict[str, float]]], keys: list[str], t: float) -> dict[str, float]:
    t = t % 1.0
    for index in range(len(stops) - 1):
        start_t, start_v = stops[index]
        end_t, end_v = stops[index + 1]
        if start_t <= t <= end_t:
            local = 0.0 if end_t == start_t else (t - start_t) / (end_t - start_t)
            eased = ease_in_out(local)
            return {key: start_v.get(key, 0.0) + (end_v.get(key, 0.0) - start_v.get(key, 0.0)) * eased for key in keys}
    last = stops[-1][1]
    return {key: last.get(key, 0.0) for key in keys}


def parse_duration(css: str) -> float:
    match = re.search(r"\.head\{[^}]*animation:float\s+([\d.]+)s", css)
    if not match:
        raise ValueError("head animation duration not found")
    return float(match.group(1))


def frame_svg(svg: str, float_stops, blink_stops, look_stops, t: float) -> bytes:
    head = sample(float_stops, ["ty", "rot"], t)
    blink = sample(blink_stops, ["sy"], t)
    look = sample(look_stops, ["tx", "ty"], t)
    head_tf = f"translate(50 55) translate(0 {head['ty']:.4f}) rotate({head['rot']:.4f}) translate(-50 -55)"
    face_tf = f"translate({look['tx']:.4f} {look['ty']:.4f})"
    eyes_tf = f"translate(50 51) scale(1 {blink['sy']:.4f}) translate(-50 -51)"
    out = re.sub(
        r'<g class="head">',
        f'<g class="head" transform="{head_tf}">',
        svg,
        count=1,
    )
    out = re.sub(
        r'<g class="face">',
        f'<g class="face" transform="{face_tf}">',
        out,
        count=1,
    )
    out = re.sub(
        r'<g class="eyes" fill="white">',
        f'<g class="eyes" fill="white" transform="{eyes_tf}">',
        out,
        count=1,
    )
    return out.encode("utf-8")


def render(source: Path, target: Path) -> None:
    raw = source.read_text(encoding="utf-8")
    css_match = re.search(r"<style>(.*?)</style>", raw, re.S)
    if not css_match:
        raise ValueError(f"{source}: no style block")
    css = css_match.group(1)
    svg = re.sub(r"<style>.*?</style>", "", raw, flags=re.S)
    duration = parse_duration(css)
    float_stops = parse_keyframes(css, "float")
    blink_stops = parse_keyframes(css, "blink")
    look_stops = parse_keyframes(css, "look")
    count = max(1, round(duration * FPS))
    frames = []
    for index in range(count):
        t = index / count
        payload = frame_svg(svg, float_stops, blink_stops, look_stops, t)
        png = cairosvg.svg2png(bytestring=payload, output_width=SIZE, output_height=SIZE)
        frames.append(Image.open(io.BytesIO(png)).convert("RGBA"))
    duration_ms = round(1000 / FPS)
    frames[0].save(
        target,
        save_all=True,
        append_images=frames[1:],
        duration=duration_ms,
        loop=0,
        quality=QUALITY,
        method=6,
    )
    print(f"{source.name} -> {target.name} ({count} frames, {target.stat().st_size} bytes)")


def main() -> int:
    root = Path(__file__).resolve().parent.parent / "assets" / "avatars"
    names = ["raven", "raven-code", "raven-design", "raven-oncall", "raven-research"]
    for name in names:
        source = root / f"{name}.svg"
        target = root / f"{name}-flat.webp"
        if not source.exists():
            print(f"missing {source}", file=sys.stderr)
            return 1
        render(source, target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
