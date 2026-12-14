"""Shared ownership marker for SkillHub client staging trees.

The client writes ``STAGING_MARKER`` at the root of every ``STAGING_PREFIX``
directory before extracting, so the stale-tree sweep and the skill registry
recognise only the client's scratch trees and never a user's own
``.staging-*`` directory.
"""

from __future__ import annotations

from pathlib import Path

STAGING_PREFIX = ".staging-"
STAGING_MARKER = ".skillhub-staging"


def is_hub_staging_path(path: Path, hub_cache: Path) -> bool:
    """Whether ``path`` is inside a ``SkillHubClient`` staging tree.

    The marker file at the staging root is the ownership evidence, so a
    marked tree is recognised even before its ``bundle`` exists and a tree
    without the marker is never treated as staging. Published names carry
    ``@`` and are not staging trees.
    """
    try:
        cache = hub_cache.resolve(strict=False)
        rel = path.resolve(strict=False).relative_to(cache)
    except (OSError, ValueError):
        return False
    if not rel.parts:
        return False
    top = rel.parts[0]
    if not top.startswith(STAGING_PREFIX) or "@" in top:
        return False
    try:
        return (cache / top / STAGING_MARKER).is_file()
    except OSError:
        return False
