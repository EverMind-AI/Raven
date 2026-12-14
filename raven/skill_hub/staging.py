"""Shared ownership marker for SkillHub client staging trees.

The client writes ``STAGING_MARKER`` at the root of every ``STAGING_PREFIX``
directory before extracting, so the stale-tree sweep and the skill registry
recognise only the client's scratch trees and never a user's own
``.staging-*`` directory. Removal deletes the marker last so a partially
removed tree stays recognisable and reclaimable.
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

# The prefix has no "@": ``<slug>@<version>`` names are read as skills.
STAGING_PREFIX = ".staging-"
STAGING_MARKER = ".skillhub-staging"
STAGING_MARKER_CONTENT = "skillhub-staging\n"


def _staging_root(path: Path, hub_cache: Path) -> Path | None:
    try:
        cache = hub_cache.resolve(strict=False)
        rel = path.resolve(strict=False).relative_to(cache)
    except (OSError, ValueError):
        return None
    if not rel.parts:
        return None
    top = rel.parts[0]
    if not top.startswith(STAGING_PREFIX) or "@" in top:
        return None
    return cache / top


def _marker_state(root: Path) -> bool | None:
    """Whether the marker is a file; ``None`` when the probe itself failed."""
    try:
        return (root / STAGING_MARKER).is_file()
    except OSError:
        return None


def is_hub_staging_path(path: Path, hub_cache: Path) -> bool:
    """Whether ``path`` is inside a ``SkillHubClient`` staging tree.

    The marker file at the staging root is the ownership evidence, so a
    marked tree is recognised even before its ``bundle`` exists and a tree
    without the marker is never treated as staging. Published names carry
    ``@`` and are not staging trees. A failed marker probe hides the
    ``.staging-*`` tree conservatively instead of exposing unfinished
    content as a skill.
    """
    root = _staging_root(path, hub_cache)
    if root is None:
        return False
    return _marker_state(root) is not False


def is_owned_staging_tree(path: Path, hub_cache: Path) -> bool:
    """Whether ``path`` is a staging tree whose marker was confirmed present.

    The sweep uses this stricter test so an inconclusive marker probe never
    makes it delete a tree whose ownership is unknown.
    """
    root = _staging_root(path, hub_cache)
    if root is None:
        return False
    return _marker_state(root) is True


def remove_staging_tree(root: Path) -> None:
    """Remove a staging tree, deleting its ownership marker last.

    Children that cannot be removed stay in place and keep the marker, so the
    residual tree is still recognised by the sweep and hidden by the
    registry. If removing the empty directory fails after the marker was
    unlinked, the marker is restored.
    """
    try:
        if root.is_symlink() or not root.is_dir():
            return
    except OSError:
        return
    marker = root / STAGING_MARKER
    try:
        children = list(root.iterdir())
    except OSError:
        return
    for child in children:
        if child == marker:
            continue
        try:
            child_is_dir = not child.is_symlink() and child.is_dir()
        except OSError:
            continue
        if not child_is_dir:
            with contextlib.suppress(OSError):
                child.unlink()
        else:
            shutil.rmtree(child, ignore_errors=True)
    try:
        remaining = [child for child in root.iterdir() if child != marker]
    except OSError:
        return
    if remaining:
        return
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        return
    try:
        root.rmdir()
    except OSError:
        with contextlib.suppress(OSError):
            marker.write_text(STAGING_MARKER_CONTENT, encoding="utf-8")


@contextlib.contextmanager
def staged_directory(parent: Path) -> Iterator[Path]:
    """Create a marked staging tree under ``parent`` and remove it on exit.

    The marker is written before yielding so any failure inside the block is
    still owned by the client. Cleanup errors are ignored and leave the
    marked tree for a later sweep instead of replacing an error in flight.
    """
    root = Path(tempfile.mkdtemp(prefix=STAGING_PREFIX, dir=parent))
    try:
        (root / STAGING_MARKER).write_text(STAGING_MARKER_CONTENT, encoding="utf-8")
    except OSError:
        with contextlib.suppress(OSError):
            remove_staging_tree(root)
        raise
    try:
        yield root
    finally:
        with contextlib.suppress(OSError):
            remove_staging_tree(root)
