"""Search tools: grep (content search) and find (file lookup).

Both run host-side and reuse ``_FsTool``'s workspace/allowed_dirs resolution so
they share the exact same path boundary as read_file/write_file/list_dir — never
the SandboxExecutor (avoids shuttling large result sets across a sandbox edge).

``grep`` prefers the ``rg`` binary installed by ripgrep-bin for speed and
.gitignore awareness, then a system rg on PATH. If neither is available, it
falls back to a pure-Python scan and reports when that scan is incomplete.

Every tree walk here goes through ``tree_walk``: noise directories are pruned
as the walk goes, a wall-clock deadline turns a huge tree into a partial
result that says so, and the walk runs in a worker thread so the event loop
keeps serving every other session meanwhile.
"""

import asyncio
import fnmatch
import os
import re
import shutil
import sysconfig
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any

from raven.agent.tools import remote_files, tree_walk
from raven.agent.tools.filesystem import _FsTool

# Pseudo / system filesystem roots that must never be tree-walked. A model that
# runs `grep <pat> /` (or find over /) would otherwise traverse the entire host
# — including slow network mounts under /proc, /sys, or /mnt — and hang the whole
# run indefinitely (observed: a 47-min wedge in disk-sleep on a shared mount).
# Searches must name a real subtree, not a system root.
_DENY_TRAVERSAL_ROOTS = {Path(p) for p in ("/", "/proc", "/sys", "/dev", "/run", "/boot")}


def _resolve_rg() -> str | None:
    """Find the installed binary even when the environment's scripts path is absent."""
    bundled = Path(sysconfig.get_path("scripts")) / ("rg.exe" if os.name == "nt" else "rg")
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return str(bundled)
    return shutil.which("rg")


def _denied_traversal_root(base: Path) -> bool:
    """True if ``base`` resolves to a system root that must not be tree-walked."""
    try:
        resolved = base.resolve()
    except OSError:
        return False
    # Any filesystem/drive root is its own parent — catches POSIX "/" and the
    # Windows drive/UNC roots ("C:\\", "\\\\server\\share") that the POSIX-only
    # _DENY_TRAVERSAL_ROOTS set misses (a search at C:\ would otherwise walk the
    # whole drive).
    if resolved.parent == resolved:
        return True
    return resolved in _DENY_TRAVERSAL_ROOTS


# ---------------------------------------------------------------------------
# grep
# ---------------------------------------------------------------------------

# How rg reports one path it could not read; a bad pattern or glob has no OS error.
_RG_PATH_ERROR = re.compile(r"^rg: (.+): .+ \(os error \d+\)$")


def _unreadable_descendants(stderr: str, base: PurePath) -> list[str] | None:
    """Paths below ``base`` that rg could not read, or None if stderr says more.

    rg also ends config and I/O diagnostics with "(os error N)", and prints a
    parse error for a bad pattern or glob beside them. Only stderr made up
    entirely of path errors strictly under the search root may be downgraded
    to a warning; anything else must stay fatal.
    """
    # splitlines() eats \r\n too: a stray \r would stop the line matching
    lines = [ln for ln in stderr.splitlines() if ln.strip()]
    paths: list[str] = []
    for ln in lines:
        m = _RG_PATH_ERROR.match(ln)
        if not m:
            return None
        path = type(base)(m.group(1))
        if path == base or base not in path.parents:
            return None
        paths.append(m.group(1))
    return paths or None


class GrepTool(_FsTool):
    """Search file contents by regex, ripgrep-backed with a pure-Python fallback."""

    _MAX_CHARS = 30_000
    _DEFAULT_LIMIT = 100
    _RG_TIMEOUT = 30
    _MAX_SKIPPED = 5

    @property
    def name(self) -> str:
        return "grep"

    @property
    def description(self) -> str:
        return (
            "Search file contents by regular expression. Prefer this over running "
            "grep/rg through exec — results are paginated, capped, and .gitignore-aware. "
            "output_mode 'content' returns matching lines with path:line numbers, "
            "'files_with_matches' lists only file paths, 'count' shows match counts per file. "
            "Use glob to restrict to file types (e.g. '*.py')."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regular expression to search for"},
                "path": {
                    "type": "string",
                    "description": "File or directory to search in (default: workspace root)",
                },
                "glob": {
                    "type": "string",
                    "description": "Only search files matching this glob (e.g. '*.py', '*.{ts,tsx}')",
                },
                "output_mode": {
                    "type": "string",
                    "enum": ["content", "files_with_matches", "count"],
                    "description": "Output format (default: content)",
                },
                "case_insensitive": {
                    "type": "boolean",
                    "description": "Case-insensitive matching (default false)",
                },
                "context": {
                    "type": "integer",
                    "description": "Lines of context before and after each match, content mode only (default 0)",
                    "minimum": 0,
                    "maximum": 20,
                },
                "limit": {
                    "type": "integer",
                    "description": "Max matching lines (content) or files (other modes) to return (default 100)",
                    "minimum": 1,
                },
            },
            "required": ["pattern"],
        }

    async def execute(
        self,
        pattern: str,
        path: str = ".",
        glob: str | None = None,
        output_mode: str = "content",
        case_insensitive: bool = False,
        context: int = 0,
        limit: int | None = None,
        **kwargs: Any,
    ) -> str:
        params = {
            "pattern": pattern,
            "glob": glob,
            "output_mode": output_mode,
            "case_insensitive": case_insensitive,
            "context": context,
            "limit": limit,
        }
        if (remote := await remote_files.answer("grep", path, params)) is not None:
            return str(remote)
        cap = limit or self._DEFAULT_LIMIT
        try:
            re.compile(pattern)
        except re.error as e:
            return f"Error: invalid regular expression: {e}"
        try:
            base = self._resolve(path)
        except PermissionError as e:
            return f"Error: {e}"
        if not base.exists():
            return f"Error: path not found: {path}"
        if base.is_dir() and _denied_traversal_root(base):
            return (
                f"Error: refusing to search '{path}' — it resolves to a system root "
                f"({base.resolve()}). Searching the whole filesystem hangs the agent. "
                "Specify a narrower directory (e.g. the workspace or a project subtree)."
            )

        rg = _resolve_rg()
        try:
            if rg:
                return await self._run_rg(rg, pattern, base, glob, output_mode, case_insensitive, context, cap)
            return await asyncio.to_thread(
                self._run_python, pattern, base, glob, output_mode, case_insensitive, context, cap
            )
        except Exception as e:
            return f"Error running grep: {e}"

    # ── ripgrep backend ─────────────────────────────────────────────────

    async def _run_rg(
        self,
        rg: str,
        pattern: str,
        base: Path,
        glob: str | None,
        output_mode: str,
        case_insensitive: bool,
        context: int,
        cap: int,
    ) -> str:
        args = [rg, "--color=never"]
        if case_insensitive:
            args.append("-i")
        if glob:
            args += ["-g", glob]
        # rg only skips noise dirs when a .gitignore says so; add explicit excludes
        # so it matches the pure-Python fallback regardless of repo state. These come
        # after any user glob so the excludes win on last-match-wins ordering.
        for d in sorted(tree_walk.IGNORE_DIRS):
            args += ["-g", f"!{d}"]

        if output_mode == "files_with_matches":
            args.append("-l")
        elif output_mode == "count":
            args.append("-c")
        else:
            args += ["--line-number", "--no-heading", "--with-filename"]
            if context:
                args += ["-C", str(context)]
        # Force forward-slash separators in rg's output paths on every platform
        # so results read the same on Windows as POSIX (only affects path fields,
        # not matched content).
        args += ["--path-separator", "/"]
        args += ["-e", pattern, "--", str(base)]

        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=self._RG_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            return f"Error: grep timed out after {self._RG_TIMEOUT}s"

        # rg exits 1 when there are no matches — that is a normal empty result.
        # It exits 2 on any error, including one unreadable path in a tree it
        # otherwise searched in full.
        skipped: list[str] = []
        if proc.returncode not in (0, 1):
            message = err.decode("utf-8", "replace").strip()
            skipped = (_unreadable_descendants(message, base) if proc.returncode == 2 else None) or []
            if not skipped:
                return f"Error running rg: {message}"

        text = out.decode("utf-8", "replace")
        # Make paths relative to the search root for compact, readable output.
        # rg emits forward-slash paths (--path-separator above); match that when
        # stripping the search-root prefix so the strip works on Windows too.
        base_str = str(base).replace(os.sep, "/")
        text = text.replace(base_str + "/", "").replace(base_str, base.name or ".")
        lines = [ln for ln in text.splitlines() if ln]
        unit = "matching lines" if output_mode == "content" else "files"
        result = self._format_lines(lines, cap, unit) if lines else "No matches found."
        if skipped:
            return f"{self._skipped_warning(skipped, base)}\n\n{result}"
        return result

    def _skipped_warning(self, skipped: list[str], base: Path) -> str:
        names = ", ".join(self._relpath(Path(p), base) for p in skipped[: self._MAX_SKIPPED])
        if len(skipped) > self._MAX_SKIPPED:
            names += f" and {len(skipped) - self._MAX_SKIPPED} more"
        return f"Warning: search incomplete; these paths could not be read and were skipped: {names}"

    # ── pure-Python fallback ────────────────────────────────────────────

    def _run_python(
        self,
        pattern: str,
        base: Path,
        glob: str | None,
        output_mode: str,
        case_insensitive: bool,
        context: int,
        cap: int,
    ) -> str:
        flags = re.IGNORECASE if case_insensitive else 0
        rx = re.compile(pattern, flags)
        files = self._iter_files(base, glob)

        content_lines: list[str] = []
        match_files: list[str] = []
        counts: list[tuple[str, int]] = []

        incomplete = False
        try:
            for fp in files:
                rel = self._relpath(fp, base)
                try:
                    raw = fp.read_bytes()
                except OSError:
                    continue
                if b"\x00" in raw[:8192]:  # skip binary files
                    continue
                text_lines = raw.decode("utf-8", "replace").splitlines()

                hits = [i for i, line in enumerate(text_lines) if rx.search(line)]
                if not hits:
                    continue

                if output_mode == "files_with_matches":
                    match_files.append(rel)
                elif output_mode == "count":
                    counts.append((rel, len(hits)))
                else:
                    self._collect_content(content_lines, rel, text_lines, hits, context)
        except TimeoutError:
            incomplete = True

        if output_mode == "files_with_matches":
            lines, unit = match_files, "files"
        elif output_mode == "count":
            lines, unit = [f"{rel}:{n}" for rel, n in counts], "files"
        else:
            lines, unit = content_lines, "matching lines"
        result = self._format_lines(lines, cap, unit) if lines else ""
        if incomplete:
            warning = (
                f"Warning: search incomplete; the Python fallback exceeded its {tree_walk.WALK_DEADLINE_S:g}s "
                "traversal budget. Results and counts may be partial; absence of a match is not conclusive. "
                "Narrow the search path or glob and try again."
            )
            return f"{warning}\n\n{result}" if result else warning
        return result or "No matches found."

    @staticmethod
    def _collect_content(
        out: list[str],
        rel: str,
        text_lines: list[str],
        hits: list[int],
        context: int,
    ) -> None:
        emitted: set[int] = set()
        for h in hits:
            lo = max(0, h - context)
            hi = min(len(text_lines), h + context + 1)
            for i in range(lo, hi):
                if i in emitted:
                    continue
                emitted.add(i)
                sep = ":" if i == h or context == 0 else "-"
                out.append(f"{rel}{sep}{i + 1}{sep}{text_lines[i]}")

    def _iter_files(self, base: Path, glob: str | None):
        if base.is_file():
            yield base
            return
        for root, name, is_dir in tree_walk.walk(base):
            if is_dir or (glob and not fnmatch.fnmatch(name, glob)):
                continue
            yield Path(root) / name

    @staticmethod
    def _relpath(fp: Path, base: Path) -> str:
        try:
            return fp.relative_to(base if base.is_dir() else base.parent).as_posix()
        except ValueError:
            return fp.as_posix()

    def _format_lines(self, lines: list[str], cap: int, unit: str) -> str:
        total = len(lines)
        shown = lines[:cap]
        result = "\n".join(shown)
        notes = []
        if total > cap:
            notes.append(
                f"showing first {cap} of {total} {unit} — {total - cap} more not shown; "
                "this is a PARTIAL result, do not treat it as the complete set or count "
                "from it. Use output_mode='count' for exact totals, or a narrower pattern/glob."
            )
        if len(result) > self._MAX_CHARS:
            result = result[: self._MAX_CHARS]
            notes.append(
                f"output truncated to {self._MAX_CHARS} chars — narrow the pattern/glob or "
                "use output_mode='count' to get exact totals instead of eyeballing this view"
            )
        if notes:
            result += f"\n\n(⚠️ {'; '.join(notes)})"
        return result


# ---------------------------------------------------------------------------
# find
# ---------------------------------------------------------------------------

# ``Path.glob`` folds case on Windows only; ``fnmatch`` decides the same way.
_CASE_FLAGS = 0 if os.path.normcase("Aa") == "Aa" else re.IGNORECASE
# A component with any of these is a matcher; one without is a literal name
# the walk can start at instead of searching for.
_MAGIC = re.compile(r"[*?\[]")


@dataclass(frozen=True)
class _Pattern:
    """A find pattern, compiled: where to start and what to match from there.

    ``prefix`` is the run of leading components with no wildcard in them,
    ``segments`` the matchers for what follows (``None`` stands for ``**``),
    and ``dirs_only`` whether the pattern ended in a slash. ``src/**/*.py``
    compiles to prefix ``('src',)`` and segments ``(**, *.py)``: the walk
    starts inside ``src`` and never spends its budget in a sibling tree the
    pattern could not match anything in.
    """

    prefix: tuple[str, ...]
    segments: tuple[re.Pattern[str] | None, ...]
    dirs_only: bool


def _compile_pattern(pattern: str) -> _Pattern:
    """One matcher per path component of ``pattern``; ``None`` stands for ``**``.

    Follows what ``Path.glob`` accepted, which is what ``find`` used to call:
    a component is an ``fnmatch`` pattern that cannot cross a slash, and a
    component that is exactly ``**`` spans any number of components including
    none, so ``**/x`` also matches a top-level ``x`` and ``src/**`` matches
    ``src`` itself and everything beneath it; a trailing slash keeps its
    directory-only meaning. ``..`` is refused rather than followed, since a
    pattern must not reach outside the directory the fence resolved.
    """
    if pattern.startswith("/"):
        raise ValueError("pattern must be relative to path")
    segments = [s for s in pattern.split("/") if s not in ("", ".")]
    if not segments:
        raise ValueError("empty pattern")
    if ".." in segments:
        raise ValueError("pattern must not contain '..'")
    prefix: list[str] = []
    compiled: list[re.Pattern[str] | None] = []
    for segment in segments:
        if segment == "**":
            if not compiled or compiled[-1] is not None:
                compiled.append(None)
        elif "**" in segment:
            raise ValueError("'**' can only be an entire path component")
        elif not compiled and not _MAGIC.search(segment):
            prefix.append(segment)
        else:
            compiled.append(re.compile(fnmatch.translate(segment), _CASE_FLAGS))
    return _Pattern(tuple(prefix), tuple(compiled), pattern.endswith("/"))


def _advance(
    components: list[str], segments: tuple[re.Pattern[str] | None, ...], links: frozenset[int] = frozenset()
) -> set[int]:
    """The segment positions reachable once ``components`` are consumed.

    A position indexes ``segments``; ``len(segments)`` means the whole pattern
    is satisfied. ``**`` spans any run of components except one whose index is
    in ``links``, the components that are symbolic links to directories: that
    is how ``Path.glob`` read a pattern -- a link is entered for the single
    component that names or matches it and never swept by ``**`` -- and it is
    also what makes a walk through a link cycle finite, since each entry into
    the cycle costs one component of the pattern.
    """

    def close(positions: set[int]) -> set[int]:
        out: set[int] = set()
        pending = list(positions)
        while pending:
            j = pending.pop()
            if j in out:
                continue
            out.add(j)
            if j < len(segments) and segments[j] is None:
                pending.append(j + 1)
        return out

    live = close({0})
    for i, component in enumerate(components):
        step: set[int] = set()
        for j in live:
            if j >= len(segments):
                continue
            segment = segments[j]
            if segment is None:
                if i not in links:
                    step.add(j)
            elif segment.match(component):
                step.add(j + 1)
        live = close(step)
    return live


def _matches(
    components: list[str], segments: tuple[re.Pattern[str] | None, ...], links: frozenset[int] = frozenset()
) -> bool:
    """Whether the path ``components`` satisfy the compiled ``segments``."""
    return len(segments) in _advance(components, segments, links)


def _enters(
    components: list[str], segments: tuple[re.Pattern[str] | None, ...], links: frozenset[int] = frozenset()
) -> bool:
    """Whether the walk enters the symbolic link that is the last of ``components``.

    Yes when a single component consumes the link and the pattern still has a
    component to spend beneath it; a link that ends the pattern (``**/vendor``)
    is a match, not a place to look.
    """
    after = _advance(components, segments, links | {len(components) - 1})
    return any(j < len(segments) for j in after)


def _partial_clause() -> str:
    return (
        f"PARTIAL result: the search hit its {tree_walk.WALK_DEADLINE_S:g}s traversal budget "
        "before finishing, so absence of a match is not conclusive -- narrow the path or pattern"
    )


class FindTool(_FsTool):
    """Find files by glob pattern, sorted by recency, over the shared bounded walk."""

    _DEFAULT_LIMIT = 1000

    @property
    def name(self) -> str:
        return "find"

    @property
    def description(self) -> str:
        return (
            "Find files by glob pattern (e.g. '*.py', 'src/**/*.ts'). Prefer this over "
            "running find/ls through exec. Returns paths relative to the search root, "
            "most-recently-modified first. Noise directories (.git, node_modules, etc.) are "
            "skipped below the pattern's literal path prefix; one named inside that prefix, as in "
            "'src/node_modules/*.js', is entered."
        )

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Glob pattern, e.g. '*.py' or 'src/**/*.ts'",
                },
                "path": {
                    "type": "string",
                    "description": "Directory to search in (default: workspace root)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum results to return (default 1000)",
                    "minimum": 1,
                },
            },
            "required": ["pattern"],
        }

    async def execute(
        self,
        pattern: str,
        path: str = ".",
        limit: int | None = None,
        **kwargs: Any,
    ) -> str:
        if (remote := await remote_files.answer("find", path, {"pattern": pattern, "limit": limit})) is not None:
            return str(remote)
        cap = limit or self._DEFAULT_LIMIT
        try:
            base = self._resolve(path)
        except PermissionError as e:
            return f"Error: {e}"
        if not base.exists():
            return f"Error: path not found: {path}"
        if not base.is_dir():
            return f"Error: not a directory: {path}"
        if _denied_traversal_root(base):
            return (
                f"Error: refusing to search '{path}' — it resolves to a system root "
                f"({base.resolve()}). Specify a narrower directory."
            )

        # A path-bearing pattern globs literally; a bare pattern matches basenames
        # recursively (fd-style), so 'foo.py' finds it at any depth.
        glob_expr = f"**/{pattern}" if pattern and "/" not in pattern else pattern
        try:
            compiled = _compile_pattern(glob_expr)
        except (ValueError, re.error) as e:
            return f"Error running find: {e}"
        matches, incomplete = await asyncio.to_thread(self._search, base, compiled)
        if not matches and not incomplete:
            return "No files found matching pattern."

        matches.sort(key=lambda m: m[0], reverse=True)
        total = len(matches)
        shown = matches[:cap]
        result = "\n".join(rel for _, rel in shown) or "No files found matching pattern."
        notes = []
        if total > cap:
            notes.append(f"showing first {cap} of {total} results")
        if incomplete:
            notes.append(_partial_clause())
        if notes:
            result += f"\n\n({'; '.join(notes)})"
        return result

    def _search(self, base: Path, compiled: _Pattern) -> tuple[list[tuple[float, str]], bool]:
        """Collect ``(mtime, display path)`` for every entry under ``base`` the pattern matches.

        Runs in a worker thread. The walk starts at the pattern's literal
        prefix -- ``base/src`` for ``src/**/*.py`` -- and an entry is matched
        on its path components from there; a matched directory is shown with
        a trailing slash. The prefix itself is a match when the rest of the
        pattern can match nothing at all (``src/**``, or a pattern that is all
        literal), which is also how a pattern naming one file finds it without
        a walk. A symbolic link to a directory is entered where a single
        component consumes it (``*/util/helper.py`` reaches through a linked
        ``vendor``) and never under ``**``, as ``Path.glob`` read it; the link
        components of a path are handed to the matcher so that ``**`` cannot
        claim them. The second value says whether the walk hit its deadline,
        in which case the list is what was found before it did.
        """
        matches: list[tuple[float, str]] = []
        start = base.joinpath(*compiled.prefix)
        shown_prefix = "/".join(compiled.prefix)
        if compiled.prefix:
            if not start.exists():
                return matches, False
            if _matches([], compiled.segments) and (start.is_dir() or not compiled.dirs_only):
                matches.append((self._mtime(start), f"{shown_prefix}{'/' if start.is_dir() else ''}"))
            # A pattern that is all literal names exactly one path, file or
            # directory; what lies beneath a named directory is not asked for,
            # so there is nothing to walk and no budget to run out of.
            if not start.is_dir() or not compiled.segments:
                return matches, False
        start_parts = len(start.parts)

        def links_of(parents: list[str]) -> frozenset[int]:
            return frozenset(i for i in range(len(parents)) if os.path.islink(os.path.join(start, *parents[: i + 1])))

        def follow(root: str, name: str) -> bool:
            parents = list(Path(root).parts[start_parts:])
            return _enters([*parents, name], compiled.segments, links_of(parents))

        last_root: str | None = None
        parents: list[str] = []
        links: frozenset[int] = frozenset()
        try:
            for root, name, is_dir in tree_walk.walk(start, follow=follow):
                if root != last_root:
                    last_root = root
                    parents = list(Path(root).parts[start_parts:])
                    links = links_of(parents)
                if compiled.dirs_only and not is_dir:
                    continue
                if _matches([*parents, name], compiled.segments, links):
                    rel = "/".join([*compiled.prefix, *parents, name])
                    matches.append((self._mtime(Path(root, name)), f"{rel}{'/' if is_dir else ''}"))
        except TimeoutError:
            return matches, True
        return matches, False

    @staticmethod
    def _mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0
