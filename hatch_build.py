"""Custom Hatchling build hook: conditionally package the prebuilt TUI bundle,
the served page, and the agents/ product tree.

The TUI ships as a single self-contained esbuild bundle at ``ui-tui/dist/entry.js``.
We want a wheel to carry it so `pip`/`uv tool install` yields a working
`raven tui` with no source checkout. But ``dist/`` is a build artifact and is
NOT committed (see .gitignore), so a clean checkout legitimately lacks it.

A static ``[tool.hatch.build.targets.wheel.force-include]`` entry would make
hatchling hard-fail with "Forced include not found" whenever ``dist/`` is
absent — which would break the ordinary developer flow (`git clone && uv sync`
with no prior `npm run build`). So instead we add the bundle to the wheel's
force-include map *only when it exists*, and emit a warning otherwise.

Release builds run ``npm ci && npm run build`` first (see
.github/workflows/release.yml), so the published wheel always carries the
bundle; dev builds without it simply fall back to the source tree at runtime
(see resolve_dist_entry() in raven/cli/tui_commands.py). That fallback is also
why an editable build carries neither artifact: the checkout it reads is the
one it was built from, so a packaged copy there is dead weight. All three trees
this hook maps are therefore skipped for ``version == "editable"``.

``agents/`` is force-included file by file rather than as one directory,
because a directory entry would ship the working copy rather than the source.
Hatchling applies no ``include`` / ``exclude`` config to a force-included path:
``recurse_forced_files`` drops a hardcoded set of directories (``.venv``,
``.git``, the caches) and nothing else. What sits next to the source in a
working copy is each product's ``.env`` — written by the onboarding wizard and
holding a real provider key. Reading the list from git instead is safe by
construction — the same rule the retired vendored-fork gate applied for the
same reason.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path, PurePosixPath

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

PRODUCTS_ROOT = "agents"

# The Rune web bundle built by ``desktop/rune/web.sh``. Its directory is what
# ``desktop/rune/README.md`` documents as the browser build output, and the
# wheel still installs it at ``raven/ui/dist`` where ``resolve_ui_dist`` looks.
RUNE_WEB_DIST = Path("desktop/rune") / "target" / "web"

# RAVEN_WHEEL_SLIM=1 builds the headless cloud wheel: no agent products and
# no prebuilt UI bundles. The economics that once made this dramatic are gone
# with the vendored forks (the old full wheel was ~106 MiB, ~94% of it fork
# snapshots); what remains is still worth skipping for a provisioner that only
# runs `raven acp` inside a sandbox: the UI bundles and the ~3 MiB product
# tree are assets nothing there ever opens. Products on such installs come
# from a source checkout (or not at all); `raven tui` / `raven serve` fall
# back to their source-checkout resolvers, which headless installs never call.


def _slim_build() -> bool:
    return os.environ.get("RAVEN_WHEEL_SLIM", "") not in ("", "0")


def _is_secret(relative_path: str) -> bool:
    """Whether this path is a filled-in secrets file rather than its template."""
    name = PurePosixPath(relative_path).name
    if not (name == ".env" or name.startswith(".env.")):
        return False
    return not name.endswith((".example", ".sample", ".template"))


class CustomBuildHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict) -> None:
        self._include_prebuilt_assets(build_data, version)
        self._include_agent_products(build_data, version)

    def _include_prebuilt_assets(self, build_data: dict, version: str) -> None:
        """Map the prebuilt TUI bundle and served page into ``raven/``.

        Skipped for an editable build, for the reason the sub-agent tree below
        records: hatchling honours this map for editable builds too, and there
        both resolvers read the checkout's own copy first
        (``resolve_dist_entry`` and ``resolve_ui_dist`` try the packaged path,
        which for an editable install points inside the checkout's ``raven/``
        and does not exist). So every ``uv sync`` was copying 4.6 MB uncompressed
        into a site-packages directory nothing ever opens -- measured by building
        the editable wheel both ways: 4,647,584 B of force-included files before,
        65,052 B after, the remainder being ``bridge`` from pyproject.toml.

        The warnings go with it rather than firing mode-blind: they tell the
        reader what to run *before building a release wheel*, which an editable
        build is not, and a checkout missing an artifact is already told so by
        the command that needs it -- ``raven tui`` names both candidate paths
        and the npm command, ``raven web`` names ``ui-web/build.py``.
        """
        if version == "editable":
            return
        if _slim_build():
            self.app.display_info("RAVEN_WHEEL_SLIM: building without the TUI and web bundles.")
            return

        dist = Path(self.root) / "ui-tui" / "dist"
        if dist.is_dir() and (dist / "entry.js").is_file():
            # Map source -> path inside the wheel's `raven` package.
            build_data.setdefault("force_include", {})[str(dist)] = "raven/ui-tui/dist"
        else:
            self.app.display_warning(
                "ui-tui/dist/entry.js not found — building WITHOUT the bundled TUI. "
                "`raven tui` from this wheel will not work; run "
                "`npm --prefix ui-tui ci && npm --prefix ui-tui run build` before "
                "building a release wheel."
            )

        # The same conditional treatment for the served page. `raven serve` looks
        # for the packaged copy first (resolve_ui_dist), so without this a wheel
        # answers `/` with the placeholder even though the source tree has a page.
        # The Rune bundle is the primary page; the legacy React build stays a
        # fallback for checkouts that only ran `make build-ui`. Both map to the
        # installed layout `raven/ui/dist`, which `_install_guard` reads out of
        # the RECORD and which anything packaging or copying an installed raven
        # may name.
        rune_dist = Path(self.root) / RUNE_WEB_DIST
        if (
            (rune_dist / "index.html").is_file()
            and (rune_dist / "app.js").is_file()
            and (rune_dist / "app_bg.wasm").is_file()
        ):
            build_data.setdefault("force_include", {})[str(rune_dist)] = "raven/ui/dist"
            return

        if (rune_dist / "index.html").is_file():
            self.app.display_warning(
                "desktop/rune/target/web has index.html but is missing app.js or "
                "app_bg.wasm — ignoring the incomplete Rune bundle. Rebuild with "
                "`cd desktop/rune && sh web.sh --out target/web`."
            )

        ui_dist = Path(self.root) / "ui-web" / "dist"
        if ui_dist.is_dir() and (ui_dist / "index.html").is_file():
            build_data.setdefault("force_include", {})[str(ui_dist)] = "raven/ui/dist"
        else:
            self.app.display_warning(
                "desktop/rune/target/web or ui-web/dist/index.html not found — building "
                "WITHOUT the bundled page. `raven serve` from this wheel will answer / "
                "with the placeholder; run `cd desktop/rune && sh web.sh --out target/web` "
                "or `python ui-web/build.py` before building a release wheel."
            )

    def _include_agent_products(self, build_data: dict, version: str) -> None:
        """Map each committed file of ``agents/`` into ``raven/agents``.

        A wheel that carries the tree is what puts the agent products on a
        machine that installed raven from a release: ``agents_root()`` finds
        the packaged copy and ``_install_packaged_tree()`` copies it out to
        the raven home, where an upgrade cannot take a product's ``.env``
        with it. Without it, onboarding step 5 has nothing to offer and the
        products exist only in source checkouts.

        Copies rather than moves, and both copies stay: the one under
        site-packages is what the installer's RECORD owns, and it is the
        fallback ``agents_root`` falls back to when the copy-out fails. The
        tree is a few launchers and their prompt assets, small either way.

        The tree's own ``__init__.py`` is left out: it exists so the repo can
        address the directory as a package, and packaged it would mint an
        importable ``raven.agents`` subpackage nothing imports.

        Skipped for an editable build, which *is* a source checkout -- there
        ``agents_root()`` already reads the tree beside the package. Hatchling
        honours this map for editable builds too (``get_forced_inclusion_map``
        folds ``build_data`` in through ``build_force_include``), so without
        the guard every ``uv sync`` copies the tree into a site-packages
        directory that nothing ever reads.
        """
        if version == "editable":
            return
        if _slim_build():
            self.app.display_info("RAVEN_WHEEL_SLIM: building without the vendored sub-agents.")
            return

        root = Path(self.root)
        if not (root / PRODUCTS_ROOT).is_dir():
            # Loud rather than silent, for the reason the sdist note above the
            # build step in .github/workflows/release.yml already records: a
            # combined `uv build` builds the wheel from a freshly made sdist, and
            # the sdist carries neither this tree nor a .git to read it from.
            self.app.display_warning(
                f"{PRODUCTS_ROOT}/ not found — building WITHOUT the agent products. "
                "Onboarding step 5 will report no products. Build the wheel "
                "directly from a git checkout, not from an sdist."
            )
            return

        tracked = self._committed_paths(PRODUCTS_ROOT)
        if tracked is None:
            self.app.display_warning(
                f"git cannot list {PRODUCTS_ROOT}/ — building WITHOUT the agent products. "
                "The wheel's onboarding step 5 will report no products. Build "
                "from a git checkout to include them."
            )
            return
        if not tracked:
            # Kept apart from the case above: git answered, and what it said is
            # that this tree is not committed. Saying "git cannot list" there
            # would send the reader to look for a broken checkout.
            self.app.display_warning(
                f"git tracks no files under {PRODUCTS_ROOT}/ — building WITHOUT the "
                "agent products. The wheel's onboarding step 5 will report no "
                "products."
            )
            return

        forced = build_data.setdefault("force_include", {})
        for relative_path in tracked:
            if relative_path == f"{PRODUCTS_ROOT}/__init__.py":
                continue
            if _is_secret(relative_path):
                msg = (
                    f"refusing to package {relative_path}: a filled-in secrets file "
                    "must never reach a wheel. Untrack it and rotate the key it holds."
                )
                raise ValueError(msg)
            source = root / relative_path
            # An index entry whose file is gone (a deletion staged but not
            # committed) would make hatchling hard-fail on "Forced include not
            # found" and take the whole build down with it.
            if source.is_file():
                forced[str(source)] = f"raven/{relative_path}"

    def _committed_paths(self, relative_root: str) -> list[str] | None:
        """Paths git tracks under ``relative_root``, or None when git cannot answer."""
        git = shutil.which("git")
        if git is None:
            return None
        try:
            completed = subprocess.run(
                [git, "-C", self.root, "ls-files", "-z", relative_root],
                capture_output=True,
                text=True,
                check=True,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return [path for path in completed.stdout.split("\0") if path]
