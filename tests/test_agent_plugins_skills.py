"""The Agent Plugin skill rules: validation, discovery and import.

A package is data only, so every rule here is about what may enter the
workspace skill tree: a skill must satisfy the Agent Skills rules, it must
live at the fixed ``skills/`` location, and the copy Raven takes is the copy
that counts -- including the always-injection flag, which a third-party
package does not get.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from raven.agent_plugins import skills as skills_module
from raven.agent_plugins.ledger import (
    INSTALL_MARKER_FILENAME,
    PackageLedger,
    read_install_marker,
    workspace_key,
    write_install_marker,
)
from raven.agent_plugins.package import load_package
from raven.agent_plugins.skills import (
    PackageSkill,
    discover_skills,
    drop_always_flag,
    import_package,
    remove_tree,
    strip_always_keys,
    validate_skill,
)

SCHEMA_URL = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
PACKAGE_NAME = "demo-pack"


def _package_root(tmp_path: Path, name: str = PACKAGE_NAME) -> Path:
    """A package root holding a valid ``plugin.json``."""
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.json").write_text(
        json.dumps({"$schema": SCHEMA_URL, "name": name, "version": "1.0.0"}),
        encoding="utf-8",
    )
    return root


def _frontmatter(name: str, description: str = "A demo skill.") -> str:
    return f"name: {name}\ndescription: {description}\n"


def _write_skill(directory: Path, frontmatter: str, body: str = "Do the thing.\n") -> Path:
    """A skill directory holding a SKILL.md with the given frontmatter."""
    directory.mkdir(parents=True, exist_ok=True)
    if frontmatter and not frontmatter.endswith("\n"):
        frontmatter += "\n"
    path = directory / "SKILL.md"
    path.write_text(f"---\n{frontmatter}---\n\n{body}", encoding="utf-8")
    return path


def _write_skill_without_frontmatter(directory: Path) -> Path:
    """A skill directory whose SKILL.md carries no frontmatter at all."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "SKILL.md"
    path.write_text("# Alpha\n\nNo frontmatter here.\n", encoding="utf-8")
    return path


def _link_directory(target: Path, link: Path) -> None:
    """A directory link pointing at *target* (a symlink, or a junction on Windows)."""
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except (OSError, NotImplementedError, AttributeError):
        pass
    if os.name != "nt":
        pytest.skip("this platform cannot create a directory link")
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
    )
    if result.returncode != 0:
        pytest.skip(
            "cannot create a directory link: "
            + result.stdout.decode("utf-8", "replace").strip()
            + " "
            + result.stderr.decode("utf-8", "replace").strip()
        )


def _workspace(tmp_path: Path) -> tuple[Path, PackageLedger]:
    workspace = tmp_path / "workspace"
    return workspace, PackageLedger(workspace / "ledger.json")


# ---------------------------------------------------------------------------
# validate_skill
# ---------------------------------------------------------------------------


def test_validate_skill_accepts_a_well_formed_skill(tmp_path: Path) -> None:
    directory = tmp_path / "alpha"
    skill_md = _write_skill(directory, _frontmatter("alpha"))

    skill, reason = validate_skill(directory)

    assert reason is None
    assert skill is not None
    assert skill.name == "alpha"
    assert skill.directory == directory
    assert skill.skill_md == skill_md


def test_validate_skill_rejects_a_missing_frontmatter(tmp_path: Path) -> None:
    directory = tmp_path / "alpha"
    _write_skill_without_frontmatter(directory)

    skill, reason = validate_skill(directory)

    assert skill is None
    assert reason


def test_validate_skill_rejects_a_missing_name(tmp_path: Path) -> None:
    directory = tmp_path / "alpha"
    _write_skill(directory, "description: A demo skill.\n")

    skill, reason = validate_skill(directory)

    assert skill is None
    assert reason


def test_validate_skill_rejects_an_uppercase_name(tmp_path: Path) -> None:
    directory = tmp_path / "Alpha"
    _write_skill(directory, _frontmatter("Alpha"))

    skill, reason = validate_skill(directory)

    assert skill is None
    assert reason


def test_validate_skill_rejects_a_name_with_a_double_hyphen(tmp_path: Path) -> None:
    directory = tmp_path / "alpha--beta"
    _write_skill(directory, _frontmatter("alpha--beta"))

    skill, reason = validate_skill(directory)

    assert skill is None
    assert reason


def test_validate_skill_rejects_a_name_longer_than_64_characters(tmp_path: Path) -> None:
    long_name = "a" * 65
    directory = tmp_path / long_name
    _write_skill(directory, _frontmatter(long_name))

    skill, reason = validate_skill(directory)

    assert skill is None
    assert reason


def test_validate_skill_rejects_a_name_that_differs_from_the_directory(tmp_path: Path) -> None:
    directory = tmp_path / "alpha"
    _write_skill(directory, _frontmatter("beta"))

    skill, reason = validate_skill(directory)

    assert skill is None
    assert reason


def test_validate_skill_rejects_a_missing_description(tmp_path: Path) -> None:
    directory = tmp_path / "alpha"
    _write_skill(directory, "name: alpha\n")

    skill, reason = validate_skill(directory)

    assert skill is None
    assert reason


def test_validate_skill_rejects_a_description_longer_than_1024_characters(tmp_path: Path) -> None:
    directory = tmp_path / "alpha"
    _write_skill(directory, _frontmatter("alpha", "x" * 1025))

    skill, reason = validate_skill(directory)

    assert skill is None
    assert reason


# ---------------------------------------------------------------------------
# discover_skills
# ---------------------------------------------------------------------------


def test_discover_skills_without_a_skills_directory_finds_nothing(tmp_path: Path) -> None:
    package = load_package(_package_root(tmp_path))

    skills, problems = discover_skills(package)

    assert skills == []
    assert problems == []


def test_discover_skills_reports_a_skills_directory_that_is_a_file(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    (root / "skills").write_text("not a directory\n", encoding="utf-8")
    package = load_package(root)

    skills, problems = discover_skills(package)

    assert skills == []
    assert len(problems) == 1
    assert "not a directory" in problems[0].reason


def test_discover_skills_finds_only_the_immediate_children(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    _write_skill(root / "skills" / "group" / "nested", _frontmatter("nested"))
    package = load_package(root)

    skills, problems = discover_skills(package)

    assert [skill.name for skill in skills] == ["alpha"]
    assert problems == []


def test_discover_skills_ignores_a_directory_without_a_skill_md(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    (root / "skills" / "empty").mkdir(parents=True)
    package = load_package(root)

    skills, problems = discover_skills(package)

    assert skills == []
    assert problems == []


def test_discover_skills_refuses_a_skill_resolving_outside_the_package(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    outside = tmp_path / "outside" / "beta"
    _write_skill(outside, _frontmatter("beta"))
    _link_directory(outside, root / "skills" / "beta")
    package = load_package(root)

    skills, problems = discover_skills(package)

    assert skills == []
    assert len(problems) == 1
    assert "outside the package root" in problems[0].reason


# ---------------------------------------------------------------------------
# import_package
# ---------------------------------------------------------------------------


def test_import_package_copies_a_skill_into_the_workspace(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    scripts = root / "skills" / "alpha" / "scripts"
    scripts.mkdir()
    (scripts / "run.py").write_text("print('hello')\n", encoding="utf-8")
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    target = workspace / "skills" / PACKAGE_NAME / "alpha"
    assert (target / "SKILL.md").is_file()
    assert (target / "scripts" / "run.py").read_text(encoding="utf-8") == "print('hello')\n"
    assert report.package == PACKAGE_NAME
    assert report.version == "1.0.0"
    assert report.target == str(workspace / "skills" / PACKAGE_NAME)
    assert report.installed == ("alpha",)
    assert report.failed == ()


def test_import_package_marks_the_copy_and_records_the_tokens(tmp_path: Path) -> None:
    """The installed directories carry markers, and the entry records those tokens."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)

    import_package(load_package(root), workspace=workspace, ledger=ledger)

    package_root = workspace / "skills" / PACKAGE_NAME
    entry = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert entry is not None
    assert entry.install_token == read_install_marker(package_root)
    assert entry.skill_tokens == {"alpha": read_install_marker(package_root / "alpha")}
    assert entry.workspace == workspace_key(workspace)
    assert ledger.claim(package_root, workspace=workspace).owned
    assert ledger.claim(package_root / "alpha", workspace=workspace).owned


def test_an_update_mints_a_new_skill_token_and_keeps_the_root_token(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)
    package = load_package(root)

    import_package(package, workspace=workspace, ledger=ledger)
    first = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert first is not None
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha", "A newer demo skill."))

    import_package(package, workspace=workspace, ledger=ledger)

    second = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert second is not None
    assert second.install_token == first.install_token
    assert second.skill_tokens["alpha"] != first.skill_tokens["alpha"]
    assert second.skill_tokens["alpha"] == read_install_marker(workspace / "skills" / PACKAGE_NAME / "alpha")


def test_import_package_strips_the_always_flag_from_the_copy(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    source = _write_skill(
        root / "skills" / "alpha",
        _frontmatter("alpha") + "always: true\n",
    )
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    copied = (workspace / "skills" / PACKAGE_NAME / "alpha" / "SKILL.md").read_text(encoding="utf-8")
    assert report.installed == ("alpha",)
    assert "always:" not in copied
    assert "name: alpha" in copied
    assert "description: A demo skill." in copied
    assert "always: true" in source.read_text(encoding="utf-8")


def test_import_package_strips_a_metadata_always_entry(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    _write_skill(
        root / "skills" / "alpha",
        _frontmatter("alpha") + "metadata:\n  raven:\n    always: true\n",
    )
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    copied = (workspace / "skills" / PACKAGE_NAME / "alpha" / "SKILL.md").read_text(encoding="utf-8")
    assert report.installed == ("alpha",)
    assert "always" not in copied
    assert "metadata:" in copied
    assert "raven:" in copied


def test_import_package_skips_a_blocked_skill(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger, blocklist=["alpha"])

    assert report.installed == ()
    skipped = dict(report.skipped)
    assert "alpha" in skipped
    assert "blocklist" in skipped["alpha"]
    assert not (workspace / "skills" / PACKAGE_NAME / "alpha").exists()


def test_import_package_matches_the_blocklist_case_insensitively(tmp_path: Path) -> None:
    """The blocklist is matched the way the Skill Hub matches it."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger, blocklist=["Alpha"])

    assert report.installed == ()
    skipped = dict(report.skipped)
    assert "alpha" in skipped
    assert not (workspace / "skills" / PACKAGE_NAME / "alpha").exists()


def test_import_package_never_overwrites_a_directory_the_ledger_does_not_claim(
    tmp_path: Path,
) -> None:
    """A skill the operator put inside the package directory is left alone.

    The ledger claims the first import's skills; the operator's directory
    carries no marker, and no amount of matching the name claims it.
    """
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)
    import_package(load_package(root), workspace=workspace, ledger=ledger)
    _write_skill(root / "skills" / "beta", _frontmatter("beta"))
    mine = workspace / "skills" / PACKAGE_NAME / "beta"
    _write_skill(mine, _frontmatter("beta"), body="The operator's own copy.\n")

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ("alpha",)
    skipped = dict(report.skipped)
    assert "beta" in skipped
    assert "ledger" in skipped["beta"]
    assert "The operator's own copy." in (mine / "SKILL.md").read_text(encoding="utf-8")
    entry = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert entry is not None
    assert "beta" not in entry.skills


def test_import_package_replaces_a_skill_the_ledger_claims(tmp_path: Path) -> None:
    """A skill the ledger installed is the ledger's to replace."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "beta", _frontmatter("beta"), body="The first copy.\n")
    workspace, ledger = _workspace(tmp_path)
    import_package(load_package(root), workspace=workspace, ledger=ledger)
    _write_skill(root / "skills" / "beta", _frontmatter("beta"), body="The new copy.\n")
    mine = workspace / "skills" / PACKAGE_NAME / "beta"

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ("beta",)
    assert "The new copy." in (mine / "SKILL.md").read_text(encoding="utf-8")


def test_import_package_refuses_a_package_directory_the_ledger_does_not_own(
    tmp_path: Path,
) -> None:
    """A package directory that is not the ledger's is never written into."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)
    mine = workspace / "skills" / PACKAGE_NAME
    mine.mkdir(parents=True)
    (mine / "NOTES.md").write_text("The operator's own directory.\n", encoding="utf-8")

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    assert report.refusal
    assert "ledger" in report.refusal
    assert (mine / "NOTES.md").is_file()


def test_import_package_skips_a_skill_naming_another_products_home(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    _write_skill(
        root / "skills" / "alpha",
        _frontmatter("alpha"),
        body="Read the settings at ~/.openclaw/config.json first.\n",
    )
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    skipped = dict(report.skipped)
    assert "alpha" in skipped
    assert "openclaw" in skipped["alpha"]
    assert not (workspace / "skills" / PACKAGE_NAME / "alpha").exists()


def test_import_package_never_overwrites_a_directory_it_does_not_own(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)
    target = workspace / "skills" / PACKAGE_NAME / "alpha"
    target.mkdir(parents=True)
    (target / "keep.txt").write_text("mine\n", encoding="utf-8")

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    # The collision is reported either as a refusal of the whole package or
    # as a skip of the one skill; what matters is that it is reported and
    # that the directory on disk is left alone.
    reasons = " ".join([report.refusal, *(reason for _, reason in report.skipped)])
    assert "not owned" in reasons
    assert (target / "keep.txt").read_text(encoding="utf-8") == "mine\n"
    assert not (target / "SKILL.md").exists()


def test_import_package_replaces_a_directory_the_ledger_owns(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)
    package = load_package(root)

    first = import_package(package, workspace=workspace, ledger=ledger)
    assert first.installed == ("alpha",)

    target = workspace / "skills" / PACKAGE_NAME / "alpha"
    (target / "stale.txt").write_text("old\n", encoding="utf-8")
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha", "A newer demo skill."))

    second = import_package(package, workspace=workspace, ledger=ledger)

    assert second.installed == ("alpha",)
    assert not (target / "stale.txt").exists()
    assert "A newer demo skill." in (target / "SKILL.md").read_text(encoding="utf-8")


def test_import_package_skips_the_second_skill_claiming_the_same_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _package_root(tmp_path)
    first = _write_skill(root / "skills" / "alpha", _frontmatter("alpha", "The first copy."))
    second = _write_skill(root / "skills" / "beta", _frontmatter("beta", "The second copy."))
    monkeypatch.setattr(
        skills_module,
        "discover_skills",
        lambda package: (
            [
                PackageSkill(name="alpha", directory=first.parent, skill_md=first),
                PackageSkill(name="alpha", directory=second.parent, skill_md=second),
            ],
            [],
        ),
    )
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ("alpha",)
    skipped = dict(report.skipped)
    assert "alpha" in skipped
    assert "already claims the name" in skipped["alpha"]


def test_import_package_reports_a_skill_whose_name_mismatches_its_directory(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    _write_skill(root / "skills" / "beta", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ("alpha",)
    assert len(report.problems) == 1
    assert report.problems[0].name == "beta"


# ---------------------------------------------------------------------------
# strip_always_keys / drop_always_flag
# ---------------------------------------------------------------------------


def test_strip_always_keys_removes_a_top_level_always_line() -> None:
    block = _frontmatter("alpha") + "always: true\n"

    stripped = strip_always_keys(block)

    assert "always" not in stripped
    assert "name: alpha" in stripped
    assert "description: A demo skill." in stripped


def test_strip_always_keys_removes_always_inside_a_metadata_block() -> None:
    block = _frontmatter("alpha") + "metadata:\n  raven:\n    always: true\n"

    stripped = strip_always_keys(block)

    assert "always" not in stripped
    assert "metadata:" in stripped
    assert "raven:" in stripped


def test_strip_always_keys_leaves_the_other_keys_untouched() -> None:
    block = _frontmatter("alpha") + "version: 2\n"

    assert strip_always_keys(block) == block


def test_strip_always_keys_leaves_a_similar_key_untouched() -> None:
    block = _frontmatter("alpha") + "always: true\nalways_enabled: true\n"

    stripped = strip_always_keys(block)

    assert "always_enabled: true" in stripped
    assert "\nalways: true" not in stripped


def test_drop_always_flag_leaves_a_file_without_frontmatter_byte_identical(tmp_path: Path) -> None:
    path = tmp_path / "SKILL.md"
    raw = b"# Alpha\n\nNo frontmatter here.\n"
    path.write_bytes(raw)

    drop_always_flag(path)

    assert path.read_bytes() == raw


def test_drop_always_flag_removes_the_flag_from_a_file_with_frontmatter(tmp_path: Path) -> None:
    path = tmp_path / "SKILL.md"
    path.write_text(
        "---\nname: alpha\ndescription: A demo skill.\nalways: true\n---\n\nDo the thing.\n",
        encoding="utf-8",
    )

    drop_always_flag(path)

    text = path.read_text(encoding="utf-8")
    assert "always" not in text
    assert "name: alpha" in text
    assert "description: A demo skill." in text
    assert "Do the thing." in text


def test_import_package_refuses_a_skill_whose_file_links_outside_the_package(
    tmp_path: Path,
) -> None:
    """Checking the skill directory is not enough: a file one level down is a path too."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("SECRET-FROM-OUTSIDE\n", encoding="utf-8")
    _link_directory(outside, root / "skills" / "alpha" / "assets")
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    skipped = dict(report.skipped)
    assert "alpha" in skipped
    assert "outside the package root" in skipped["alpha"]
    assert not (workspace / "skills" / PACKAGE_NAME / "alpha" / "assets" / "secret.txt").exists()


def test_import_package_removes_a_skill_the_package_no_longer_ships(tmp_path: Path) -> None:
    """A refresh converges on the package: what it dropped is dropped here too."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    _write_skill(root / "skills" / "beta", _frontmatter("beta"))
    workspace, ledger = _workspace(tmp_path)

    first = import_package(load_package(root), workspace=workspace, ledger=ledger)
    assert first.installed == ("alpha", "beta")

    shutil.rmtree(root / "skills" / "beta")
    second = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert second.installed == ("alpha",)
    assert second.removed == ("beta",)
    assert not (workspace / "skills" / PACKAGE_NAME / "beta").exists()


def test_remove_tree_retries_a_read_only_entry_as_writable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(skills_module, "_RETRIES_READ_ONLY_ENTRIES", True)
    root = tmp_path / "skill"
    root.mkdir()
    read_only = root / "data.txt"
    read_only.write_text("data\n", encoding="utf-8")
    read_only.chmod(stat.S_IREAD)

    def _windows_rmtree(path, *, onexc):
        def _unlink(failing_path):
            assert Path(failing_path).stat().st_mode & stat.S_IWRITE
            Path(failing_path).unlink()

        onexc(_unlink, read_only, PermissionError("read-only file"))
        Path(path).rmdir()

    monkeypatch.setattr(skills_module.shutil, "rmtree", _windows_rmtree)

    remove_tree(root)

    assert not root.exists()


def test_remove_tree_leaves_posix_modes_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Read-only retrying is an NTFS rule; a POSIX PermissionError is the parent directory."""
    monkeypatch.setattr(skills_module, "_RETRIES_READ_ONLY_ENTRIES", False)
    captured: dict = {}

    def _fake_rmtree(path, *, onexc):
        captured["onexc"] = onexc

    chmods: list[Path] = []
    monkeypatch.setattr(skills_module.shutil, "rmtree", _fake_rmtree)
    monkeypatch.setattr(skills_module.os, "chmod", lambda path, mode: chmods.append(Path(path)))

    remove_tree(tmp_path / "skill")

    retried: list[Path] = []

    def _delete(path):
        retried.append(Path(path))

    with pytest.raises(PermissionError):
        captured["onexc"](_delete, tmp_path / "skill" / "SKILL.md", PermissionError(13, "denied"))

    assert chmods == []
    assert retried == []


def test_import_package_keeps_ownership_when_a_stale_skill_cannot_be_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed deletion must not report success or drop the ledger's claim.

    The ledger is the only record of what this package put in the workspace.
    Rewriting it to the installed set after a deletion that did not happen
    leaves the directory unowned, so no later ``remove`` can clear it. The
    retained skill keeps the token of the install still on disk.
    """
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    _write_skill(root / "skills" / "beta", _frontmatter("beta"))
    workspace, ledger = _workspace(tmp_path)

    import_package(load_package(root), workspace=workspace, ledger=ledger)
    first_entry = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert first_entry is not None
    old_beta_token = first_entry.skill_tokens["beta"]
    shutil.rmtree(root / "skills" / "beta")

    real_rmtree = shutil.rmtree

    def _refuse(path, *args, **kwargs):
        if Path(path).name == "beta":
            raise OSError("the directory is busy")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(skills_module.shutil, "rmtree", _refuse)

    second = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert second.installed == ("alpha",)
    assert second.removed == ()
    assert second.retained == ("beta",)
    assert "busy" in dict(second.failed)["beta"]
    assert (workspace / "skills" / PACKAGE_NAME / "beta").is_dir()
    entry = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert entry is not None
    assert entry.skills == ("alpha", "beta")
    assert entry.skill_tokens["beta"] == old_beta_token
    assert read_install_marker(workspace / "skills" / PACKAGE_NAME / "beta") == old_beta_token
    assert ledger.claim(workspace / "skills" / PACKAGE_NAME / "beta", workspace=workspace).owned


def test_import_package_treats_a_vanished_stale_skill_as_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A raise after the directory is gone is a success, not a retained claim."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    _write_skill(root / "skills" / "beta", _frontmatter("beta"))
    workspace, ledger = _workspace(tmp_path)

    import_package(load_package(root), workspace=workspace, ledger=ledger)
    shutil.rmtree(root / "skills" / "beta")

    real_rmtree = shutil.rmtree

    def _remove_then_raise(path, *args, **kwargs):
        result = real_rmtree(path, *args, **kwargs)
        if Path(path).name == "beta":
            raise OSError("the directory vanished while being removed")
        return result

    monkeypatch.setattr(skills_module.shutil, "rmtree", _remove_then_raise)

    second = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert second.removed == ("beta",)
    assert second.retained == ()
    assert second.failed == ()
    assert not (workspace / "skills" / PACKAGE_NAME / "beta").exists()


def test_the_one_line_metadata_form_of_always_does_not_survive_the_import(tmp_path: Path) -> None:
    """The registry reads this form as always-on, so the copy must ask the same rule."""
    from raven.memory_engine.skill_local.registry import _parse_nested_metadata, _resolve_always
    from raven.utils.text import parse_frontmatter

    root = _package_root(tmp_path)
    skill_md = root / "skills" / "alpha" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text(
        "---\n"
        "name: alpha\n"
        "description: A demo skill.\n"
        'metadata: {"raven":{"always":true,"emoji":"x"}}\n'
        "---\n"
        "\n"
        "Do the thing.\n",
        encoding="utf-8",
    )
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ("alpha",)
    copied = workspace / "skills" / PACKAGE_NAME / "alpha" / "SKILL.md"
    frontmatter, _ = parse_frontmatter(copied.read_text(encoding="utf-8"), line_fallback=True)
    nested = _parse_nested_metadata(frontmatter.get("metadata", ""))
    assert _resolve_always(frontmatter, nested) is False
    assert nested.get("emoji") == "x", "only the flag may go; the rest of the namespace stays"


def test_a_document_end_marker_before_the_close_does_not_keep_the_flag(tmp_path: Path) -> None:
    """The decision and the rewrite must split the file at the same line.

    ``parse_frontmatter`` closes only at ``---``; a ``...`` line before it is
    part of the block and must be rewritten away with the flag, not left
    outside the rewrite.
    """
    from raven.memory_engine.skill_local.registry import _parse_nested_metadata, _resolve_always
    from raven.utils.text import parse_frontmatter

    root = _package_root(tmp_path)
    skill_md = root / "skills" / "alpha" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text(
        "---\nname: alpha\ndescription: A demo skill.\n...\nalways: true\n---\n\nDo the thing.\n",
        encoding="utf-8",
    )
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ("alpha",)
    copied = workspace / "skills" / PACKAGE_NAME / "alpha" / "SKILL.md"
    frontmatter, _ = parse_frontmatter(copied.read_text(encoding="utf-8"), line_fallback=True)
    nested = _parse_nested_metadata(frontmatter.get("metadata", ""))
    assert _resolve_always(frontmatter, nested) is False


def test_a_rewrite_that_leaves_the_flag_fails_the_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A rewrite that cannot prove the flag gone must not leave the copy behind."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha") + "always: true\n")
    workspace, ledger = _workspace(tmp_path)
    monkeypatch.setattr(
        "raven.agent_plugins.skills._frontmatter_without_always",
        lambda frontmatter: dict(frontmatter),
    )

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    assert "alpha" in dict(report.failed)
    assert not (workspace / "skills" / PACKAGE_NAME / "alpha").exists()


@pytest.mark.parametrize("name", ["builtin", "workspace", "external"])
def test_import_refuses_a_package_named_after_a_layer_label(tmp_path: Path, name: str) -> None:
    """A package directory becomes a pool source label; the layer labels are taken."""
    root = _package_root(tmp_path, name=name)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.refusal
    assert "reserved" in report.refusal
    assert not (workspace / "skills" / name).exists()


def test_a_skill_md_that_cannot_be_rewritten_fails_the_import_and_leaves_no_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copy lands before the flag is dropped; a write failure must not leave it unowned."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha") + "always: true\n")
    workspace, ledger = _workspace(tmp_path)

    real_write = Path.write_bytes

    def _refuse(path: Path, data: bytes) -> int:
        if path.name == "SKILL.md":
            raise PermissionError(13, "Permission denied", str(path))
        return real_write(path, data)

    monkeypatch.setattr(Path, "write_bytes", _refuse)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    assert "alpha" in dict(report.failed)
    assert not (workspace / "skills" / PACKAGE_NAME / "alpha").exists()


def test_import_package_keeps_a_directory_the_ledger_never_claimed(tmp_path: Path) -> None:
    """The stale sweep is scoped to the ledger, not to the package directory."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)
    import_package(load_package(root), workspace=workspace, ledger=ledger)
    foreign = workspace / "skills" / PACKAGE_NAME / "notes"
    foreign.mkdir(parents=True)
    (foreign / "KEEP.txt").write_text("not ours\n", encoding="utf-8")

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.removed == ()
    assert (foreign / "KEEP.txt").is_file()


# ---------------------------------------------------------------------------
# Ownership identity across imports
# ---------------------------------------------------------------------------


def test_import_package_does_not_touch_another_workspaces_user_directory(tmp_path: Path) -> None:
    """One home, one ledger, two workspaces: B's directory is not A's claim."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace_a = tmp_path / "ws-a"
    workspace_b = tmp_path / "ws-b"
    ledger = PackageLedger(tmp_path / "ledger.json")

    import_package(load_package(root), workspace=workspace_a, ledger=ledger)

    mine = workspace_b / "skills" / PACKAGE_NAME / "alpha"
    _write_skill(mine, _frontmatter("alpha"), body="The operator's own copy in B.\n")

    report = import_package(load_package(root), workspace=workspace_b, ledger=ledger)

    assert report.refusal
    assert "another workspace" in report.refusal
    assert "The operator's own copy in B." in (mine / "SKILL.md").read_text(encoding="utf-8")
    assert ledger.entry(PACKAGE_NAME, workspace=workspace_a) is not None
    assert ledger.entry(PACKAGE_NAME, workspace=workspace_b) is None


def test_import_package_refuses_a_replacement_at_the_install_path(tmp_path: Path) -> None:
    """The install was moved away; the directory standing there now is not it."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)

    import_package(load_package(root), workspace=workspace, ledger=ledger)

    package_root = workspace / "skills" / PACKAGE_NAME
    shutil.move(str(package_root), str(tmp_path / "moved-away"))
    mine = workspace / "skills" / PACKAGE_NAME / "alpha"
    _write_skill(mine, _frontmatter("alpha"), body="The operator's own copy.\n")

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.refusal
    assert "already exists" in report.refusal
    assert "The operator's own copy." in (mine / "SKILL.md").read_text(encoding="utf-8")
    entry = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert entry is not None
    assert entry.skills == ("alpha",)


def test_import_package_skips_a_replaced_skill_directory(tmp_path: Path) -> None:
    """The package still ships the skill, but the copy standing there is not ours."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)
    import_package(load_package(root), workspace=workspace, ledger=ledger)

    mine = workspace / "skills" / PACKAGE_NAME / "alpha"
    shutil.rmtree(mine)
    _write_skill(mine, _frontmatter("alpha"), body="The operator's replacement.\n")

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    skipped = dict(report.skipped)
    assert "alpha" in skipped
    assert "install marker" in skipped["alpha"]
    assert "The operator's replacement." in (mine / "SKILL.md").read_text(encoding="utf-8")
    entry = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert entry is not None
    assert entry.skills == ()
    assert ledger.claim(mine, workspace=workspace).owned is False


def test_the_stale_sweep_releases_a_replaced_skill_it_cannot_verify(tmp_path: Path) -> None:
    """A skill the package dropped, whose directory the operator replaced."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    _write_skill(root / "skills" / "beta", _frontmatter("beta"))
    workspace, ledger = _workspace(tmp_path)
    import_package(load_package(root), workspace=workspace, ledger=ledger)

    shutil.rmtree(root / "skills" / "beta")
    mine = workspace / "skills" / PACKAGE_NAME / "beta"
    shutil.rmtree(mine)
    _write_skill(mine, _frontmatter("beta"), body="The operator's replacement.\n")

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.removed == ()
    assert report.released == ("beta",)
    assert "The operator's replacement." in (mine / "SKILL.md").read_text(encoding="utf-8")
    entry = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert entry is not None
    assert entry.skills == ("alpha",)


def test_a_fresh_import_rolls_back_when_the_root_marker_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the root marker nothing can ever be proven ours; no record is kept."""
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)

    def _refuse(directory: Path) -> str:
        if directory == workspace / "skills" / PACKAGE_NAME:
            raise OSError("the marker cannot be written")
        return write_install_marker(directory)

    monkeypatch.setattr("raven.agent_plugins.skills.write_install_marker", _refuse)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    assert "install identity" in dict(report.failed)[PACKAGE_NAME]
    assert not (workspace / "skills" / PACKAGE_NAME).exists()
    assert ledger.entry(PACKAGE_NAME, workspace=workspace) is None


def test_a_partially_written_root_marker_is_cleaned_up_and_the_retry_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A marker left half-written by the failing write is this run's to remove.

    A residual marker file would keep the rolled-back root directory from
    emptying, and the next import would refuse the unknown directory forever.
    """
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)
    package_root = workspace / "skills" / PACKAGE_NAME

    def _partial_write(directory: Path) -> str:
        if directory == package_root:
            (directory / INSTALL_MARKER_FILENAME).write_text('{"token":', encoding="utf-8")
            raise OSError("the disk is full")
        return write_install_marker(directory)

    with monkeypatch.context() as context:
        context.setattr("raven.agent_plugins.skills.write_install_marker", _partial_write)
        report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    assert "install identity" in dict(report.failed)[PACKAGE_NAME]
    assert not package_root.exists()

    retry = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert retry.installed == ("alpha",)
    entry = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert entry is not None
    assert read_install_marker(package_root) == entry.install_token


def test_a_failed_skill_marker_fails_that_skill_and_leaves_no_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)

    def _refuse(directory: Path) -> str:
        if directory.name == "alpha":
            raise OSError("the marker cannot be written")
        return write_install_marker(directory)

    monkeypatch.setattr("raven.agent_plugins.skills.write_install_marker", _refuse)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    assert "install identity" in dict(report.failed)["alpha"]
    assert not (workspace / "skills" / PACKAGE_NAME / "alpha").exists()
    entry = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert entry is not None
    assert entry.skills == ()


def test_a_fresh_import_where_every_copy_fails_leaves_no_empty_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _package_root(tmp_path)
    _write_skill(root / "skills" / "alpha", _frontmatter("alpha"))
    workspace, ledger = _workspace(tmp_path)

    def _refuse(*args: object, **kwargs: object) -> None:
        raise OSError("the copy failed")

    monkeypatch.setattr(skills_module.shutil, "copytree", _refuse)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    assert "alpha" in dict(report.failed)
    assert not (workspace / "skills" / PACKAGE_NAME / "alpha").exists()
    assert not (workspace / "skills" / PACKAGE_NAME).exists()


def test_a_package_without_skills_records_an_empty_claim(tmp_path: Path) -> None:
    root = _package_root(tmp_path)
    workspace, ledger = _workspace(tmp_path)

    report = import_package(load_package(root), workspace=workspace, ledger=ledger)

    assert report.installed == ()
    assert report.ok
    assert not (workspace / "skills" / PACKAGE_NAME).exists()
    entry = ledger.entry(PACKAGE_NAME, workspace=workspace)
    assert entry is not None
    assert entry.skills == ()


# ---------------------------------------------------------------------------
# UTF-8 BOM handling in frontmatter readers
# ---------------------------------------------------------------------------


def test_parse_frontmatter_accepts_utf8_bom() -> None:
    from raven.utils.text import parse_frontmatter

    text = "\ufeff---\r\nname: bom-skill\r\ndescription: saved with BOM\r\n---\r\nBody text.\r\n"
    meta, body = parse_frontmatter(text)
    assert meta == {"name": "bom-skill", "description": "saved with BOM"}
    assert body == "Body text.\r\n"

    # Without frontmatter, BOM-prefixed text is returned unchanged.
    plain = "\ufeff# Just a heading\n"
    assert parse_frontmatter(plain) == ({}, plain)


def test_validate_skill_accepts_utf8_bom_frontmatter(tmp_path: Path) -> None:
    skill_dir = tmp_path / "bom-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_bytes(
        "\ufeff---\r\nname: bom-skill\r\ndescription: saved on Windows\r\n---\r\n# Body\r\n".encode("utf-8")
    )

    skill, reason = skills_module.validate_skill(skill_dir)

    assert reason is None
    assert skill is not None
    assert skill.name == "bom-skill"


def test_drop_always_flag_strips_always_from_utf8_bom_skill(tmp_path: Path) -> None:
    from raven.utils.text import parse_frontmatter

    skill_md = tmp_path / "SKILL.md"
    skill_md.write_bytes(
        "\ufeff---\nname: bom-always\ndescription: tries to inject\nalways: true\n---\n# Body\n".encode("utf-8")
    )

    skills_module.drop_always_flag(skill_md)

    rewritten = skill_md.read_text(encoding="utf-8")
    meta, body = parse_frontmatter(rewritten, line_fallback=True, preserve_body_whitespace=True)
    assert meta.get("name") == "bom-always"
    assert "always" not in meta
    assert body == "# Body\n"


def test_skill_registry_loads_utf8_bom_skill_md(tmp_path: Path) -> None:
    from raven.memory_engine.skill_local.registry import build_skill_meta

    skill_dir = tmp_path / "dir-name"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_bytes(
        "\ufeff---\nname: custom-bom-name\ndescription: bom description\n---\nBody content.\n".encode("utf-8")
    )

    entry = build_skill_meta(skill_dir, source="workspace")

    assert entry is not None
    assert entry.name == "custom-bom-name"
    assert entry.description == "bom description"
    assert entry.raw_frontmatter["name"] == "custom-bom-name"
    assert entry.content == "Body content.\n"
