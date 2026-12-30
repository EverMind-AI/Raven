"""Check Rune's i18n catalogue and source usage against React's shared ui copy.

The React client owns the `ui` section of `i18n/messages.json`. Rune keeps
its own phrases under `rune` and falls back to the English text of `ui`
entries (see `desktop/rune/src/i18n.rs`). This check reports:

- drift between the current `ui` section and `origin/main`;
- rune phrases whose English matches a `ui` entry with a different Chinese;
- rune-only keys (expected, listed with --list);
- shared `gui.*` keys used in Rune source but missing from `ui`;
- English literals used in Rune source that resolve to neither table;
- direct `.label`/`.help`/`.placeholder` literals that bypass `localize`;
- rune-only Chinese strings that still use ASCII or doubled ellipses.

Exit status is 0 only when every divergence count is zero.
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SOURCE_DIR = ROOT / "desktop" / "rune" / "src"
STRING_LITERAL = r'"((?:[^"\\]|\\.)*)"'
JSON_LITERALS = {"null", "true", "false"}

CALL_ARGS = {
    "localize": (0,),
    "tr": (0,),
    "fill": (0,),
    "constant": (0,),
    "label": (0,),
    "button": (1,),
    "button_tx": (1,),
    "button_el": (1,),
    "caption_button": (1,),
    "menu_button": (1,),
    "icon_button": (2,),
    "button_with_icon": (2,),
    "rail_nav_button": (2,),
    "rail_nav_button_badge": (2,),
}
ALWAYS_UI_TEXT = {"localize", "tr", "fill", "constant"}
SHARED_CALLS = ("shared", "shared_fill", "shared_word")


def unescape_rust(raw: str) -> str:
    def replace(match: re.Match[str]) -> str:
        if match.group(1):
            return chr(int(match.group(1), 16))
        char = match.group(2)
        return {
            "n": "\n",
            "t": "\t",
            "r": "\r",
            "\\": "\\",
            '"': '"',
            "'": "'",
            "0": "\0",
        }.get(char, char)

    return re.sub(r"\\u\{([0-9a-fA-F]+)\}|\\(.)", replace, raw)


def split_calls(text: str, names: tuple[str, ...]):
    pattern = re.compile(
        r"(?<![A-Za-z0-9_!])(?:[A-Za-z0-9_]+::)*(" + "|".join(re.escape(name) for name in names) + r")\s*\("
    )
    line_starts = [0] + [match.end() for match in re.finditer("\n", text)]
    for match in pattern.finditer(text):
        name = match.group(1)
        index = match.end()
        depth = 1
        args = []
        arg_start = index
        in_string = False
        escape = False
        while index < len(text) and depth:
            char = text[index]
            if in_string:
                if escape:
                    escape = False
                elif char == "\\":
                    escape = True
                elif char == '"':
                    in_string = False
            else:
                if char == '"':
                    in_string = True
                elif char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0:
                        args.append(text[arg_start:index].strip())
                elif char == "," and depth == 1:
                    args.append(text[arg_start:index].strip())
                    arg_start = index + 1
            index += 1
        line = bisect.bisect_right(line_starts, match.start())
        yield name, args, line


def literal_argument(argument: str) -> str | None:
    match = re.fullmatch(
        r'&?\s*"((?:[^"\\]|\\.)*)"(?:\s*\.\s*(?:into|to_owned|to_string)\(\))?',
        argument.strip(),
        re.S,
    )
    if not match:
        return None
    return unescape_rust(match.group(1))


def is_ui_text(text: str, always: bool, known: set[str]) -> bool:
    if not re.search(r"[A-Za-z]", text):
        return False
    if always:
        return True
    if text in JSON_LITERALS:
        return False
    if any(char.isspace() for char in text):
        return True
    if any(char.isupper() for char in text):
        return True
    return text in known


def load_reference(args: argparse.Namespace) -> tuple[dict, str]:
    if args.reference_file:
        path = Path(args.reference_file)
        return json.loads(path.read_text(encoding="utf-8")), str(path)
    git = shutil.which("git")
    if git is None:
        raise SystemExit("git is not on PATH")
    proc = subprocess.run(
        [git, "-C", str(ROOT), "show", f"{args.reference_ref}:i18n/messages.json"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"cannot read i18n/messages.json from {args.reference_ref}: {proc.stderr.strip()}")
    return json.loads(proc.stdout), args.reference_ref


def canonical_ui_zh(ui: dict) -> dict[str, str]:
    canonical: dict[str, str] = {}
    for value in ui.values():
        if not isinstance(value, dict):
            continue
        english = value.get("en")
        chinese = value.get("zh")
        if isinstance(english, str) and isinstance(chinese, str):
            canonical[english] = chinese
    return canonical


def ui_drift(reference_ui: dict, current_ui: dict) -> list[str]:
    problems = []
    for key in sorted(set(reference_ui) | set(current_ui)):
        if key not in current_ui:
            problems.append(f"ui key missing from branch: {key}")
        elif key not in reference_ui:
            problems.append(f"ui key not in reference: {key}")
        elif current_ui[key] != reference_ui[key]:
            problems.append(f"ui key changed: {key}")
    return problems


def scan_source(rune: dict, canonical: dict[str, str], current_ui: dict):
    known = set(rune) | set(canonical)
    missing_texts: dict[tuple[str, str], list[str]] = {}
    missing_shared: dict[str, list[str]] = {}
    missing_prefixes: dict[str, list[str]] = {}
    unlocalized_direct: dict[str, list[str]] = {}

    for path in sorted(SOURCE_DIR.rglob("*.rs")):
        text = path.read_text(encoding="utf-8")
        relative = path.relative_to(ROOT).as_posix()
        for name, args, line in split_calls(text, tuple(CALL_ARGS) + SHARED_CALLS):
            if name in SHARED_CALLS:
                if not args:
                    continue
                literal = literal_argument(args[0])
                if literal is not None:
                    if literal.startswith("gui.") and literal not in current_ui:
                        missing_shared.setdefault(literal, []).append(f"{relative}:{line}")
                    continue
                template = re.search(STRING_LITERAL, args[0])
                if template and "format!" in args[0]:
                    prefix = template.group(1).split("{", 1)[0]
                    if prefix and not any(key.startswith(prefix) for key in current_ui):
                        missing_prefixes.setdefault(prefix, []).append(f"{relative}:{line}")
                continue
            positions = CALL_ARGS[name]
            for position in positions:
                if position >= len(args):
                    continue
                literal = literal_argument(args[position])
                if literal is None or not is_ui_text(literal, name in ALWAYS_UI_TEXT, known):
                    continue
                if literal in rune or literal in canonical:
                    continue
                missing_texts.setdefault((name, literal), []).append(f"{relative}:{line}")
        method_literal = re.compile(r'\.(label|help|placeholder)\(\s*"((?:[^"\\]|\\.)*)"', re.S)
        for match in method_literal.finditer(text):
            literal = unescape_rust(match.group(2))
            if literal not in known:
                continue
            line = text.count("\n", 0, match.start()) + 1
            unlocalized_direct.setdefault(literal, []).append(f"{relative}:{line}")
    return missing_texts, missing_shared, missing_prefixes, unlocalized_direct


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-ref", default="origin/main")
    parser.add_argument("--reference-file")
    parser.add_argument("--catalogue", default=str(ROOT / "i18n" / "messages.json"))
    parser.add_argument("--list", action="store_true", help="list rune-only keys")
    args = parser.parse_args(argv)

    catalogue = json.loads(Path(args.catalogue).read_text(encoding="utf-8"))
    reference, reference_name = load_reference(args)
    current_ui = catalogue.get("ui", {})
    reference_ui = reference.get("ui", {})
    rune = catalogue.get("rune", {})
    canonical = canonical_ui_zh(reference_ui)
    problems = ui_drift(reference_ui, current_ui)

    divergences = [
        (english, chinese, canonical[english])
        for english, chinese in rune.items()
        if isinstance(chinese, str) and english in canonical and chinese != canonical[english]
    ]
    rune_only = [english for english in rune if english not in canonical]
    ellipsis_problems = [
        (english, chinese)
        for english, chinese in rune.items()
        if isinstance(chinese, str) and english not in canonical and ("..." in chinese or "\u2026\u2026" in chinese)
    ]
    missing_texts, missing_shared, missing_prefixes, unlocalized = scan_source(rune, canonical, current_ui)

    print(f"reference: {reference_name}")
    print(f"ui keys: reference {len(reference_ui)}, branch {len(current_ui)}")
    print(f"ui drift: {len(problems)}")
    for problem in problems:
        print(f"  {problem}")
    print(f"same-english-different-chinese: {len(divergences)}")
    for english, chinese, expected in divergences:
        print(f"  {english!r}: branch {chinese!r} != ui {expected!r}")
    print(f"rune-only keys: {len(rune_only)}")
    if args.list:
        for english in sorted(rune_only):
            print(f"  {english}")
    print(f"rune-only ellipsis violations: {len(ellipsis_problems)}")
    for english, chinese in ellipsis_problems:
        print(f"  {english!r}: {chinese!r}")
    print(f"missing source texts: {len(missing_texts)}")
    for (call, literal), sites in sorted(missing_texts.items()):
        print(f"  {call}({literal!r}) at {sites[0]}")
    print(f"missing shared ui keys: {len(missing_shared)}")
    for key, sites in sorted(missing_shared.items()):
        print(f"  {key} at {sites[0]}")
    print(f"missing dynamic shared prefixes: {len(missing_prefixes)}")
    for prefix, sites in sorted(missing_prefixes.items()):
        print(f"  {prefix} at {sites[0]}")
    print(f"direct literals bypassing localize: {len(unlocalized)}")
    for literal, sites in sorted(unlocalized.items()):
        print(f"  {literal!r} at {sites[0]}")

    failures = (
        len(problems)
        + len(divergences)
        + len(ellipsis_problems)
        + len(missing_texts)
        + len(missing_shared)
        + len(missing_prefixes)
        + len(unlocalized)
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
