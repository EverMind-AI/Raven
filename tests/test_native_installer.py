"""Pinned native download, extraction and publication using inert local bytes only."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import stat
import struct
import tarfile
import zipfile

import pytest

from raven.utils import native_install as native

posix_publication = pytest.mark.skipif(
    os.name == "nt", reason="POSIX symlink publication needs POSIX filesystem semantics"
)


@pytest.fixture
def symlink_support(tmp_path):
    link = tmp_path / "symlink-check"
    try:
        link.symlink_to("target")
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows account has no symbolic-link privilege")
        raise
    link.unlink()


class Response(io.BytesIO):
    def __init__(self, data, url, declared=None):
        super().__init__(data)
        self.url = url
        self.headers = {"Content-Length": str(len(data) if declared is None else declared)}
        self.reads = []

    def geturl(self):
        return self.url

    def read(self, size=-1):
        assert 0 <= size <= 65536
        self.reads.append(size)
        return super().read(size)


def archive(kind, rows):
    output = io.BytesIO()
    if kind == "zip":
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
            for name, body, mode in rows:
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = mode << 16
                zipped.writestr(info, body)
    elif kind == "tar.gz":
        with tarfile.open(fileobj=output, mode="w:gz", format=tarfile.USTAR_FORMAT) as tar:
            for name, body, mode in rows:
                row = tarfile.TarInfo(name)
                row.size = len(body)
                row.mode = mode
                tar.addfile(row, io.BytesIO(body))
    return output.getvalue()


def asset(data, kind="zip", entry="antigravity", **overrides):
    return {
        "preset": "antigravity",
        "version": "1.5.32",
        "system": "linux",
        "arch": "x64",
        "libc": "glibc",
        "url": "https://native.example.test/pinned/1.5.32/asset",
        "algorithm": "sha256",
        "digest": hashlib.sha256(data).hexdigest(),
        "format": kind,
        "entry": entry,
        "size": len(data),
        "max_download": len(data) + 1024,
        "max_expanded": 1024 * 1024,
        "strip_prefix": "",
        "links": False,
        "required": [],
        **overrides,
    }


def paths(tmp_path):
    base = tmp_path / "native"
    return base / "antigravity", base / "bin/agy"


def test_unreviewed_windows_publication_is_rejected_before_side_effects(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(native, "os", SimpleNamespace(name="nt", path=os.path))
    root, alias = paths(tmp_path)
    with pytest.raises(ValueError, match="unreviewed"):
        native.install(asset(b"inert"), root, alias, opener=lambda _: pytest.fail("no network"))
    assert not root.exists() and not alias.exists()


@pytest.fixture
def windows_publication(tmp_path):
    from types import SimpleNamespace

    data = b"inert raw Windows payload"
    pin = asset(data, "raw", "agy.exe", system="win32", libc="", version="1.6.1")
    root = tmp_path / "home/tools/native/antigravity"
    alias = tmp_path / "home/tools/npm/agy.exe"
    calls = []

    def open_payload(url):
        calls.append(url)
        return Response(data, url)

    def publish(source, destination):
        if os.name == "nt":
            native._publish_windows_alias(source, destination)
        else:
            os.link(source, destination)
            source.unlink()

    def install():
        native._install_windows(pin, root, alias, opener=open_payload, publisher=publish)

    return SimpleNamespace(
        pin=pin,
        root=root,
        alias=alias,
        data=data,
        calls=calls,
        install=install,
        open_payload=open_payload,
        publish=publish,
    )


def test_windows_raw_publication_uses_independent_single_link_files_and_truthful_receipts(windows_publication):
    env = windows_publication
    env.install()
    record = json.loads((env.root / "install.json").read_text())
    source = env.root / "generations" / record["generation"] / "agy.exe"
    assert env.alias.read_bytes() == source.read_bytes() == env.data
    assert not env.alias.is_symlink() and not source.samefile(env.alias)
    assert source.stat().st_nlink == env.alias.stat().st_nlink == 1
    assert native.ready(env.root, env.pin, env.alias)
    assert not (env.root / "current").exists() and not (env.root / ".publication.json").exists()
    identity = env.alias.stat().st_ino
    env.install()
    assert len(env.calls) == 1 and env.alias.stat().st_ino == identity


def test_windows_parent_segments_publish_and_recheck_the_same_owned_paths(windows_publication):
    env = windows_publication
    home = env.root.parents[2]
    (home / "segment").mkdir(parents=True)
    raw_home = home / "segment/.."
    raw_root, raw_alias = raw_home / "tools/native/antigravity", raw_home / "tools/npm/agy.exe"
    native._install_windows(env.pin, raw_root, raw_alias, opener=env.open_payload, publisher=env.publish)
    assert native.ready(raw_root, env.pin, env.alias)
    assert native.ready(env.root, env.pin, raw_alias)
    assert not native.entry_changed(raw_root, env.pin)
    assert json.loads(native._windows_receipt(env.alias).read_text())["executable"] == str(env.alias)
    identity = env.alias.stat().st_ino
    native._install_windows(env.pin, raw_root, raw_alias, opener=env.open_payload, publisher=env.publish)
    assert len(env.calls) == 1 and env.alias.stat().st_ino == identity


@pytest.mark.parametrize("spelling", ["parent", "case", "other_owner"])
def test_windows_path_receipts_compare_equivalent_spellings_without_accepting_another_owner(
    windows_publication, spelling
):
    env = windows_publication
    env.install()
    receipt = native._windows_receipt(env.alias)
    data = json.loads(receipt.read_text())
    if spelling == "parent":
        data["executable"] = str(env.alias.parent / "segment/../agy.exe")
    elif spelling == "case":
        data["executable"] = str(env.alias).swapcase()
    else:
        data["executable"] = str(env.alias.parent / "another.exe")
    receipt.write_text(json.dumps(data))
    if spelling == "other_owner":
        retained = receipt.read_bytes()
        assert not native.ready(env.root, env.pin, env.alias)
        with pytest.raises(ValueError, match="existing_installation"):
            env.install()
        assert receipt.read_bytes() == retained
    else:
        assert native.ready(env.root, env.pin, env.alias)
        env.install()
        assert native.ready(env.root, env.pin, env.alias)
        assert len(env.calls) == 1


@pytest.mark.parametrize("missing", ["receipt", "alias", "generation"])
def test_windows_same_pin_repair_recovers_only_missing_owned_state(windows_publication, missing):
    env = windows_publication
    env.install()
    record = json.loads((env.root / "install.json").read_text())
    identity = env.alias.stat().st_ino
    if missing == "receipt":
        native._windows_receipt(env.alias).rename(env.alias.parent / "retained-receipt")
    elif missing == "alias":
        env.alias.rename(env.alias.parent / "retained-alias")
    else:
        (env.root / "generations" / record["generation"] / "agy.exe").rename(env.root / "retained-payload")
    assert not native.ready(env.root, env.pin, env.alias)
    env.install()
    assert native.ready(env.root, env.pin, env.alias)
    assert len(env.calls) == (2 if missing == "generation" else 1)
    if missing != "alias":
        assert env.alias.stat().st_ino == identity


@pytest.mark.parametrize("step", ["authority", "receipt"])
def test_windows_published_alias_is_recovered_after_interrupted_state_publication(
    windows_publication, monkeypatch, step
):
    env = windows_publication
    original = native._atomic_json
    interrupted = env.root / "install.json" if step == "authority" else native._windows_receipt(env.alias)

    def fail(path, record):
        if path == interrupted:
            raise PermissionError("controlled publication interruption")
        original(path, record)

    monkeypatch.setattr(native, "_atomic_json", fail)
    with pytest.raises(PermissionError):
        env.install()
    assert env.alias.read_bytes() == env.data
    assert not native.ready(env.root, env.pin, env.alias)
    assert native.recoverable(env.root, env.pin, env.alias)
    monkeypatch.setattr(native, "_atomic_json", original)
    env.install()
    assert native.ready(env.root, env.pin, env.alias) and len(env.calls) == 1


def test_windows_missing_alias_journal_takes_precedence_over_stale_authority(windows_publication, monkeypatch):
    env = windows_publication
    env.install()
    env.alias.rename(env.alias.parent / "retained-original")
    original = native._atomic_json

    def fail(path, record):
        if path == env.root / "install.json":
            raise OSError("controlled authority interruption")
        original(path, record)

    monkeypatch.setattr(native, "_atomic_json", fail)
    with pytest.raises(OSError):
        env.install()
    assert native.recoverable(env.root, env.pin, env.alias)
    assert not native.entry_changed(env.root, env.pin)
    from types import SimpleNamespace

    from raven.agent.subagent import installer
    from raven.agent.subagent.backends import env as backend_env

    monkeypatch.setenv("RAVEN_HOME", str(env.root.parent.parent.parent))
    monkeypatch.setattr(installer, "_native_candidate", lambda _: SimpleNamespace(**env.pin))
    monkeypatch.setattr(backend_env, "_LOGIN_ENV", {"PATH": str(env.alias.parent)})
    service = installer.InstallationService(accepted_targets=frozenset({installer._acceptance_key("antigravity")}))
    service.attempts[service._key("antigravity")] = installer._Attempt(
        {"id": "retained", "state": "succeeded", "phase": "detect", "detail": "fixture"},
        prepared=True,
        entry=str(env.alias),
        targets=[
            {
                "native": env.pin,
                "native_root": str(env.root),
                "executable": str(env.alias),
                "resource": str(env.alias.parent / ".installation.lock"),
            }
        ],
    )
    status = service.status("antigravity")
    assert status["availability"] == "auto" and status["reason"] != "native_entry_changed"
    monkeypatch.setattr(native, "_atomic_json", original)
    env.install()
    assert native.ready(env.root, env.pin, env.alias) and len(env.calls) == 1


def test_windows_incomplete_journal_cannot_override_the_committed_alias_identity(windows_publication, monkeypatch):
    env = windows_publication
    env.install()
    env.alias.rename(env.alias.parent / "retained-first-alias")
    original = native._atomic_json

    def fail(path, record):
        if path == env.root / "install.json":
            raise OSError("controlled authority interruption")
        original(path, record)

    with monkeypatch.context() as patch:
        patch.setattr(native, "_atomic_json", fail)
        with pytest.raises(OSError):
            env.install()
    journal = json.loads((env.root / ".publication.json").read_text())
    marker = env.root / "generations" / journal["generation"] / ".raven-native.json"
    marker.rename(env.root / "retained-marker")
    before = env.alias.read_bytes()
    assert not native.recoverable(env.root, env.pin, env.alias)
    assert native.entry_changed(env.root, env.pin)
    with pytest.raises(ValueError, match="existing_installation"):
        env.install()
    assert env.alias.read_bytes() == before and len(env.calls) == 1


@pytest.mark.parametrize("change", ["unknown_alias", "updated_alias", "updated_payload", "different_pin"])
def test_windows_native_publication_never_replaces_unknown_or_changed_owners(windows_publication, change):
    env = windows_publication
    if change == "unknown_alias":
        env.alias.parent.mkdir(parents=True)
        env.alias.write_bytes(b"retained unknown owner")
    else:
        env.install()
        if change == "updated_alias":
            env.alias.write_bytes(b"retained newer executable")
        elif change == "updated_payload":
            record = json.loads((env.root / "install.json").read_text())
            (env.root / "generations" / record["generation"] / "agy.exe").write_bytes(b"retained changed generation")
        else:
            env.pin = {**env.pin, "version": "1.6.2"}
    before = env.alias.read_bytes()
    with pytest.raises(ValueError, match="conflict|existing_installation"):
        native._install_windows(env.pin, env.root, env.alias, opener=lambda _: pytest.fail("no download"))
    assert env.alias.read_bytes() == before


def test_windows_publication_refuses_a_contender_without_replacing_its_file(windows_publication):
    env = windows_publication

    def contender(source, destination):
        destination.write_bytes(b"retained contender")
        raise FileExistsError("controlled first-publication collision")

    with pytest.raises(FileExistsError):
        native._install_windows(
            env.pin, env.root, env.alias, opener=lambda url: Response(env.data, url), publisher=contender
        )
    assert env.alias.read_bytes() == b"retained contender"
    assert not native.recoverable(env.root, env.pin, env.alias)


def test_windows_alias_publication_failure_retries_from_the_same_verified_generation(windows_publication):
    env = windows_publication

    def fail(source, alias):
        raise PermissionError("controlled publication refusal")

    with pytest.raises(PermissionError):
        native._install_windows(
            env.pin, env.root, env.alias, opener=lambda url: Response(env.data, url), publisher=fail
        )
    generation = json.loads((env.root / ".publication.json").read_text())["generation"]
    env.install()
    assert native.ready(env.root, env.pin, env.alias) and not env.calls
    assert json.loads((env.root / "install.json").read_text())["generation"] == generation


@pytest.mark.parametrize("changed", ["journal", "marker", "generation", "alias"])
def test_windows_recovery_requires_the_complete_unchanged_ownership_chain(windows_publication, monkeypatch, changed):
    env = windows_publication
    original = native._atomic_json

    def fail(path, value):
        if path == env.root / "install.json":
            raise OSError("controlled authority interruption")
        original(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(native, "_atomic_json", fail)
        with pytest.raises(OSError):
            env.install()
    assert native.recoverable(env.root, env.pin, env.alias)
    journal = env.root / ".publication.json"
    record = json.loads(journal.read_text())
    generation = env.root / "generations" / record["generation"]
    path = {
        "journal": journal,
        "marker": generation / ".raven-native.json",
        "generation": generation / "agy.exe",
        "alias": env.alias,
    }[changed]
    path.write_bytes(b"retained changed fixture")
    assert not native.recoverable(env.root, env.pin, env.alias)
    assert not native.ready(env.root, env.pin, env.alias)


def test_windows_path_receipt_is_derived_and_cannot_replace_a_foreign_record(windows_publication):
    env = windows_publication
    env.install()
    receipt = native._windows_receipt(env.alias)
    original = receipt.read_bytes()
    receipt.write_text('{"kind":"retained-other-owner"}')
    retained = receipt.read_bytes()
    assert not native.ready(env.root, env.pin, env.alias)
    with pytest.raises(ValueError, match="existing_installation"):
        env.install()
    assert receipt.read_bytes() == retained
    receipt.write_bytes(original)
    env.install()
    assert native.ready(env.root, env.pin, env.alias)


def test_windows_foreign_receipt_refuses_before_payload_or_authority_publication(windows_publication):
    env = windows_publication
    receipt = native._windows_receipt(env.alias)
    receipt.parent.mkdir(parents=True)
    receipt.write_text('{"kind":"retained-other-owner"}')
    before = receipt.read_bytes()
    with pytest.raises(ValueError, match="existing_installation"):
        env.install()
    assert not env.root.exists() and not env.alias.exists() and not env.calls
    assert receipt.read_bytes() == before


def test_windows_unexpected_journal_cannot_make_a_generic_warm_target_complete(windows_publication):
    from raven.utils.install_process import target_complete

    env = windows_publication
    env.install()
    (env.root / ".publication.json").write_text('{"retained":"different transaction"}')
    target = {"native": env.pin, "native_root": str(env.root), "executable": str(env.alias)}
    assert not native.ready(env.root, env.pin, env.alias)
    assert not target_complete(target)
    assert native.entry_changed(env.root, env.pin)
    assert env.alias.read_bytes() == env.data


@pytest.mark.parametrize("record", ["journal_json", "authority_schema"])
def test_windows_unknown_control_records_refuse_without_touching_a_healthy_alias(windows_publication, record):
    env = windows_publication
    env.install()
    path = env.root / (".publication.json" if record == "journal_json" else "install.json")
    path.write_text("invalid fixture" if record == "journal_json" else '{"native":null}')
    before = env.alias.read_bytes()
    count = len(env.calls)
    assert native.entry_changed(env.root, env.pin)
    with pytest.raises(ValueError, match="existing_installation|version_conflict"):
        env.install()
    assert env.alias.read_bytes() == before and len(env.calls) == count


@pytest.mark.parametrize("failures", [0, 1, 9, 10])
def test_windows_state_publication_retries_only_bounded_transient_reader_conflicts(tmp_path, monkeypatch, failures):
    target = tmp_path / "state.json"
    target.write_text('{"retained":true}')
    original = native.os.replace
    calls = []

    def replace(source, destination):
        calls.append(destination)
        if len(calls) <= failures:
            raise PermissionError("controlled reader conflict")
        original(source, destination)

    monkeypatch.setattr(native.os, "replace", replace)
    monkeypatch.setattr(native.time, "sleep", lambda _: None)
    if failures == 10:
        with pytest.raises(PermissionError):
            native._atomic_json(target, {"new": True})
        assert json.loads(target.read_text()) == {"retained": True}
    else:
        native._atomic_json(target, {"new": True})
        assert json.loads(target.read_text()) == {"new": True}
    assert len(calls) == min(failures + 1, 10)


@pytest.mark.parametrize("kind", ["zip", "tar.gz", "raw"])
@posix_publication
def test_verified_payload_is_published_without_executing_any_installer(tmp_path, kind, monkeypatch):
    marker = tmp_path / "vendor-ran"
    rows = [
        ("antigravity", b"#!/bin/sh\nexit 97\n", 0o100644),
        ("install.sh", f"#!/bin/sh\ntouch {marker}\n".encode(), 0o100755),
    ]
    data = rows[0][1] if kind == "raw" else archive(kind, rows)
    pin = asset(data, kind)
    root, alias = paths(tmp_path)
    calls = []

    def opened(url):
        calls.append(url)
        return Response(data, url)

    native.install(pin, root, alias, opener=opened)
    assert native.ready(root, pin, alias)
    assert alias.resolve().read_bytes() == rows[0][1]
    assert not marker.exists()
    generation = (root / "current").resolve()
    native.install(pin, root, alias, opener=opened)
    assert len(calls) == 1
    assert (root / "current").resolve() == generation


@posix_publication
def test_streamed_digest_rejects_corruption_before_publication(tmp_path):
    data = archive("zip", [("antigravity", b"inert fixture", 0o100755)])
    pin = asset(data, digest="f" * 64)
    root, alias = paths(tmp_path)
    with pytest.raises(ValueError, match="checksum_mismatch"):
        native.install(pin, root, alias, opener=lambda url: Response(data, url))
    assert not os.path.lexists(alias)
    assert not (root / "install.json").exists()
    assert not list(root.glob(".native-stage-*"))


@pytest.mark.parametrize("kind", ["length", "truncated", "too_large"])
def test_download_limits_are_enforced_without_unbounded_reads(tmp_path, kind):
    data = b"payload" * 20000
    pin = asset(data, "raw")
    declared = len(data) + 1 if kind == "length" else len(data)
    if kind == "too_large":
        pin["max_download"] = 4
    response = Response(data[:-1] if kind == "truncated" else data, pin["url"], declared)
    with pytest.raises(ValueError, match="download_"):
        native.download(pin, tmp_path / "body", opener=lambda _: response)


@pytest.mark.parametrize(
    "change,error",
    [
        ({"url": "http://native.example.test/asset"}, "download_source"),
        ({"algorithm": "unknown"}, "download_digest"),
        ({"digest": "not-a-digest"}, "download_digest"),
        ({"max_download": 0}, "download_limit"),
    ],
)
def test_incomplete_pins_are_refused_before_opening_a_connection(tmp_path, change, error):
    pin = asset(b"inert", "raw", **change)
    with pytest.raises(ValueError, match=error):
        native.download(pin, tmp_path / "body", opener=lambda _: pytest.fail("must not fetch an invalid pin"))
    assert not (tmp_path / "body").exists()


def test_an_unexpected_final_origin_cannot_publish_downloaded_bytes(tmp_path):
    data = b"inert fixture"
    with pytest.raises(ValueError, match="download_source"):
        native.download(
            asset(data, "raw"), tmp_path / "body", opener=lambda _: Response(data, "https://other.example.test/asset")
        )
    assert (tmp_path / "body").read_bytes() == b""


@pytest.mark.parametrize("content", [b"[]", b" " * (1024 * 1024 + 1)], ids=["non_object", "oversized"])
def test_native_manifests_require_a_bounded_object(tmp_path, content):
    path = tmp_path / "manifest.json"
    path.write_bytes(content)
    with pytest.raises(ValueError, match="native_manifest_invalid"):
        native._json(path)


@pytest.mark.parametrize("failure", [None, ValueError, OSError])
def test_native_worker_entrypoint_preserves_success_and_failure(tmp_path, monkeypatch, capsys, failure):
    pin = asset(b"inert", "raw")
    root, alias = paths(tmp_path)
    monkeypatch.setattr(
        native.sys, "argv", ["native_install.py", json.dumps({"asset": pin, "root": str(root), "alias": str(alias)})]
    )
    calls = []

    def install(selected, directory, entry):
        calls.append((selected, directory, entry))
        if failure is not None:
            raise failure("local publication error")

    monkeypatch.setattr(native, "install", install)
    assert native.main() == (0 if failure is None else 1)
    assert calls == [(pin, root, alias)]
    assert capsys.readouterr().err == ("" if failure is None else "local publication error")


def test_default_download_transport_is_bounded_without_opening_the_network(monkeypatch):
    from types import SimpleNamespace

    calls = []
    response = object()

    def opened(request, *, timeout):
        calls.append((request.full_url, timeout))
        return response

    monkeypatch.setattr(native.urllib.request, "build_opener", lambda handler: SimpleNamespace(open=opened))
    assert native._open("https://native.example.test/pinned/asset") is response
    assert calls == [("https://native.example.test/pinned/asset", 30)]


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/drive", "a\\..\\escape", "a/../../escape"])
@pytest.mark.parametrize("kind", ["zip", "tar.gz"])
def test_unsafe_paths_cannot_write_outside_the_staging_directory(tmp_path, name, kind):
    data = archive(kind, [(name, b"inert", 0o100755)])
    pin = asset(data, kind)
    file = tmp_path / "payload"
    file.write_bytes(data)
    with pytest.raises(ValueError, match="unsafe_archive"):
        native.extract(pin, file, tmp_path / "unpack")
    assert not (tmp_path / "escape").exists()


def test_expanded_limit_precedes_member_copy(tmp_path):
    data = archive("zip", [("antigravity", b"0" * 10000, 0o100755)])
    file = tmp_path / "payload"
    file.write_bytes(data)
    with pytest.raises(ValueError, match="resource limit"):
        native.extract(asset(data, max_expanded=4), file, tmp_path / "unpack")
    assert not (tmp_path / "unpack/antigravity").exists()


def test_zip_directory_count_is_checked_before_zipfile_allocation(tmp_path):
    data = bytearray(archive("zip", [("antigravity", b"inert", 0o100755)]))
    index = data.rfind(b"PK\x05\x06")
    struct.pack_into("<H", data, index + 10, 0)
    file = tmp_path / "bad.zip"
    file.write_bytes(data)
    with pytest.raises(ValueError, match="count mismatch"):
        native.extract(asset(bytes(data)), file, tmp_path / "unpack")


@pytest.mark.parametrize("kind", [tarfile.XHDTYPE, tarfile.GNUTYPE_LONGNAME, tarfile.LNKTYPE, tarfile.CHRTYPE])
def test_extended_tar_headers_and_special_members_are_rejected_before_body_read(tmp_path, kind):
    row = tarfile.TarInfo("unexpected")
    row.type = kind
    row.size = 1000000000 if kind in (tarfile.XHDTYPE, tarfile.GNUTYPE_LONGNAME) else 0
    data = gzip.compress(row.tobuf(format=tarfile.GNU_FORMAT) + bytes(1024))
    file = tmp_path / "bad.tar.gz"
    file.write_bytes(data)
    with pytest.raises(ValueError, match="unsafe_archive: extended"):
        native.extract(asset(data, "tar.gz"), file, tmp_path / "unpack")


def test_internal_symlinks_are_allowed_only_for_reviewed_payloads(tmp_path, symlink_support):
    rows = [("bin/entry", b"fixture", 0o100755), ("bin/link", b"entry", stat.S_IFLNK | 0o777)]
    data = archive("zip", rows)
    file = tmp_path / "payload"
    file.write_bytes(data)
    with pytest.raises(ValueError, match="links are not permitted"):
        native.extract(asset(data), file, tmp_path / "blocked")
    native.extract(asset(data, links=True), file, tmp_path / "allowed")
    assert (tmp_path / "allowed/bin/link").read_bytes() == b"fixture"


def test_internal_directory_links_preserve_their_target_kind(tmp_path, symlink_support):
    data = archive("zip", [("lib/payload", b"inert", 0o100644), ("linked", b"lib", stat.S_IFLNK | 0o777)])
    file = tmp_path / "payload.zip"
    file.write_bytes(data)
    native.extract(asset(data, links=True), file, tmp_path / "unpack")
    assert (tmp_path / "unpack/linked").is_symlink()
    assert (tmp_path / "unpack/linked/payload").read_bytes() == b"inert"


def test_a_link_parent_must_be_a_directory(tmp_path):
    data = archive("zip", [("occupied", b"inert", 0o100644), ("occupied/link", b"entry", stat.S_IFLNK | 0o777)])
    file = tmp_path / "payload.zip"
    file.write_bytes(data)
    with pytest.raises(ValueError, match="symbolic-link chain"):
        native.extract(asset(data, links=True), file, tmp_path / "unpack")
    assert (tmp_path / "unpack/occupied").read_bytes() == b"inert"


def test_symbolic_link_parent_chains_cannot_create_an_external_link(tmp_path, symlink_support):
    rows = [
        ("antigravity", b"fixture", 0o100755),
        ("a", b".", stat.S_IFLNK | 0o777),
        ("a/b", b"../outside", stat.S_IFLNK | 0o777),
        ("a/b/link", b"entry", stat.S_IFLNK | 0o777),
    ]
    (tmp_path / "outside").mkdir()
    data = archive("zip", rows)
    file = tmp_path / "payload"
    file.write_bytes(data)
    with pytest.raises(ValueError, match="symbolic-link chain"):
        native.extract(asset(data, links=True), file, tmp_path / "unpack")
    assert not os.path.lexists(tmp_path / "outside/link")


@posix_publication
def test_unowned_alias_and_version_are_preserved_before_network_access(tmp_path):
    data = archive("zip", [("antigravity", b"fixture", 0o100755)])
    pin = asset(data)
    root, alias = paths(tmp_path)
    alias.parent.mkdir(parents=True)
    alias.write_text("user owned executable")

    def forbidden(_):
        raise AssertionError("must not fetch before resolving ownership")

    with pytest.raises(ValueError, match="existing_installation"):
        native.install(pin, root, alias, opener=forbidden)
    assert alias.read_text() == "user owned executable"
    alias.unlink()
    native.install(pin, root, alias, opener=lambda url: Response(data, url))
    with pytest.raises(ValueError, match="version_conflict"):
        native.install({**pin, "version": "different"}, root, alias, opener=forbidden)
    assert native.ready(root, pin, alias)


@posix_publication
def test_interrupted_stream_can_retry_without_partial_activation(tmp_path):
    data = b"fixture" * 30000
    pin = asset(data, "raw")
    root, alias = paths(tmp_path)

    class Interrupted(Response):
        def read(self, size=-1):
            if self.tell():
                raise ConnectionResetError("local interruption")
            return super().read(size)

    with pytest.raises(ConnectionResetError):
        native.install(pin, root, alias, opener=lambda url: Interrupted(data, url))
    assert not os.path.lexists(alias)
    native.install(pin, root, alias, opener=lambda url: Response(data, url))
    assert native.ready(root, pin, alias)


@posix_publication
def test_damaged_entry_is_repaired_in_a_new_generation_while_old_generation_is_retained(tmp_path):
    data = archive("zip", [("antigravity", b"fixture", 0o100755)])
    pin = asset(data)
    root, alias = paths(tmp_path)
    native.install(pin, root, alias, opener=lambda url: Response(data, url))
    old = (root / "current").resolve()
    alias.resolve().unlink()
    assert not native.ready(root, pin, alias)
    native.install(pin, root, alias, opener=lambda url: Response(data, url))
    assert native.ready(root, pin, alias)
    assert old.exists() and (root / "current").resolve() != old


@posix_publication
def test_missing_alias_is_recovered_without_a_second_download(tmp_path):
    data = archive("zip", [("antigravity", b"fixture", 0o100755)])
    pin = asset(data)
    root, alias = paths(tmp_path)
    native.install(pin, root, alias, opener=lambda url: Response(data, url))
    alias.unlink()

    def forbidden(_):
        raise AssertionError("must reuse the validated generation")

    native.install(pin, root, alias, opener=forbidden)
    assert native.ready(root, pin, alias)


@posix_publication
def test_a_foreign_or_dangling_current_link_is_not_overwritten(tmp_path):
    data = archive("zip", [("antigravity", b"fixture", 0o100755)])
    root, alias = paths(tmp_path)
    root.mkdir(parents=True)
    (root / "current").symlink_to(tmp_path / "user-directory")
    with pytest.raises(ValueError, match="native_conflict"):
        native.install(asset(data), root, alias, opener=lambda _: pytest.fail("no download"))
    assert os.readlink(root / "current") == str(tmp_path / "user-directory")


@pytest.mark.parametrize("key", ["path", "linkpath"])
def test_pax_overrides_cannot_escape_the_payload(tmp_path, key):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
        row = tarfile.TarInfo("antigravity")
        row.mode = 0o755
        row.size = 1
        if key == "linkpath":
            row.type = tarfile.SYMTYPE
            row.size = 0
        row.pax_headers = {key: "../../escape"}
        tar.addfile(row, io.BytesIO(b"x") if row.size else None)
    data = output.getvalue()
    file = tmp_path / "payload"
    file.write_bytes(data)
    with pytest.raises(ValueError, match="unsafe_archive"):
        native.extract(asset(data, "tar.gz", links=True), file, tmp_path / "unpack")
    assert not (tmp_path / "escape").exists()


def test_bounded_pax_file_names_are_preserved(tmp_path):
    name = "folder/" + "long-name-" * 15
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
        row = tarfile.TarInfo(name)
        row.size = 4
        tar.addfile(row, io.BytesIO(b"data"))
    data = output.getvalue()
    file = tmp_path / "payload"
    file.write_bytes(data)
    native.extract(asset(data, "tar.gz"), file, tmp_path / "unpack")
    assert (tmp_path / "unpack" / name).read_bytes() == b"data"


def test_zip64_directory_is_bounded_and_supported_for_large_payload_inventories(tmp_path):
    file = tmp_path / "zip64"
    with zipfile.ZipFile(file, "w", allowZip64=True) as zipped:
        for number in range(65536):
            zipped.writestr(f"f{number}", b"")
    with file.open("rb") as stream:
        native._zip_limits(stream)


@pytest.mark.parametrize("consumer_location", ["classic", "zip64"])
def test_zip64_preflight_accepts_both_stdlib_end_location_conventions(tmp_path, monkeypatch, consumer_location):
    monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 0)
    file = tmp_path / "payload.zip"
    with zipfile.ZipFile(file, "w") as zipped:
        zipped.writestr("antigravity", b"inert fixture")
        zipped.comment = b"publisher archive"
    original = zipfile._EndRecData

    def parsed(stream):
        result = original(stream)
        classic = file.stat().st_size - 22 - result[7]
        result[9] = classic if consumer_location == "classic" else classic - 76
        return result

    monkeypatch.setattr(zipfile, "_EndRecData", parsed)
    with file.open("rb") as stream:
        native._zip_limits(stream)


@pytest.mark.parametrize("use_zip64", [False, True])
@pytest.mark.parametrize("comment", [b"", b"publisher archive"])
def test_zip_preflight_and_extraction_share_the_selected_directory(tmp_path, monkeypatch, use_zip64, comment):
    if use_zip64:
        monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 0)
    file = tmp_path / "payload.zip"
    with zipfile.ZipFile(file, "w") as zipped:
        zipped.writestr("antigravity", b"inert fixture")
        zipped.comment = comment
    selected, streams = [], []
    original = zipfile._EndRecData

    def parsed(stream):
        result = original(stream)
        streams.append(stream)
        selected.append(result.copy())
        return result

    monkeypatch.setattr(zipfile, "_EndRecData", parsed)
    monkeypatch.setattr(native, "_MEMBERS", 1)
    native.extract(asset(file.read_bytes()), file, tmp_path / "unpack")
    assert (tmp_path / "unpack/antigravity").read_bytes() == b"inert fixture"
    assert len(selected) == 2 and selected[0] == selected[1]
    assert streams[0] is streams[1]
    assert selected[0][0] == (b"PK\x06\x06" if use_zip64 else b"PK\x05\x06")


@pytest.mark.parametrize("field", ["count", "size", "offset", "actual_count"])
def test_zip_limits_validate_the_consumer_descriptor_before_allocation(tmp_path, monkeypatch, field):
    rows = [("antigravity", b"inert", 0o100644)]
    if field == "actual_count":
        rows.append(("other", b"inert", 0o100644))
    data = archive("zip", rows)
    file = tmp_path / "payload.zip"
    file.write_bytes(data)
    original = zipfile._EndRecData

    def selected(stream):
        result = original(stream)
        if field == "count":
            result[3] = result[4] = 2
        elif field == "size":
            result[5] = 64 * 1024**2 + 1
        elif field == "offset":
            result[6] += 1
        else:
            result[3] = result[4] = 1
        return result

    monkeypatch.setattr(zipfile, "_EndRecData", selected)
    monkeypatch.setattr(zipfile, "ZipFile", lambda *_: pytest.fail("directory objects must not be allocated"))
    monkeypatch.setattr(native, "_MEMBERS", 1)
    with pytest.raises(ValueError, match="unsafe_archive:.*(limit|range)"):
        native.extract(asset(data), file, tmp_path / "unpack")
    assert not list((tmp_path / "unpack").iterdir())


@pytest.mark.parametrize("field", ["record_size", "locator_offset", "disks", "record_disk"])
def test_zip64_unsupported_layouts_fail_before_allocation(tmp_path, monkeypatch, field):
    monkeypatch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 0)
    file = tmp_path / "payload.zip"
    with zipfile.ZipFile(file, "w") as zipped:
        zipped.writestr("antigravity", b"inert fixture")
    data = bytearray(file.read_bytes())
    end_at = data.rfind(b"PK\x05\x06")
    if field == "record_size":
        struct.pack_into("<Q", data, end_at - 76 + 4, 45)
    elif field == "locator_offset":
        struct.pack_into("<Q", data, end_at - 20 + 8, 0)
    elif field == "disks":
        struct.pack_into("<L", data, end_at - 20 + 16, 2)
    else:
        struct.pack_into("<L", data, end_at - 76 + 16, 1)
    file.write_bytes(data)
    monkeypatch.setattr(zipfile, "ZipFile", lambda *_: pytest.fail("directory objects must not be allocated"))
    with pytest.raises(ValueError, match="unsafe_archive"):
        native.extract(asset(bytes(data)), file, tmp_path / "unpack")
    assert not list((tmp_path / "unpack").iterdir())


@pytest.mark.parametrize("location", ["http://native.example.test/asset", "https://different.example.test/asset"])
def test_redirects_cannot_leave_the_pinned_https_origin(location):
    import urllib.request

    request = urllib.request.Request("https://native.example.test/pinned/asset")
    with pytest.raises(ValueError, match="download_source"):
        native._Redirect().redirect_request(request, None, 302, "found", {}, location)


@posix_publication
def test_hermes_payload_contract_includes_its_interpreter_and_acp_extra(tmp_path):
    prefix = "Hermes Agent.app/Contents/Resources/agent-payload/"
    manifest = {
        "target": "darwin-arm64",
        "runtime": {
            "commands": {"hermes": "bin/hermes"},
            "storePython": "tools/python/bin/python3.14",
            "sitePackages": "venv/lib/python3.14/site-packages",
        },
    }
    entries = [
        ("bin/hermes", b"#!/bin/sh\nexit 97\n", 0o100755),
        ("tools/python/bin/python3.14", b"inert interpreter", 0o100755),
        ("venv/lib/python3.14/site-packages/acp/__init__.py", b"inert SDK", 0o100644),
        ("hermes-agent/pyproject.toml", b"[project]", 0o100644),
        ("hermes-agent/acp_adapter/entry.py", b"inert adapter", 0o100644),
        ("manifest.json", json.dumps(manifest).encode(), 0o100644),
    ]
    data = archive("zip", [(prefix + name, body, mode) for name, body, mode in entries])
    pin = asset(
        data,
        entry="bin/hermes",
        preset="hermes",
        system="darwin",
        arch="arm64",
        strip_prefix=prefix,
        links=True,
        required=["manifest.json", "hermes-agent/pyproject.toml", "hermes-agent/acp_adapter/entry.py"],
    )
    root = tmp_path / "native/hermes"
    alias = tmp_path / "native/bin/hermes"
    native.install(pin, root, alias, opener=lambda url: Response(data, url))
    assert native.ready(root, pin, alias)
    sdk = root / "current/venv/lib/python3.14/site-packages/acp/__init__.py"
    sdk.unlink()
    assert not native.ready(root, pin, alias)


@posix_publication
def test_space_preflight_does_not_attempt_a_download(tmp_path, monkeypatch):
    from collections import namedtuple

    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(native.shutil, "disk_usage", lambda _: usage(100, 99, 1))
    data = archive("zip", [("antigravity", b"inert", 0o100755)])
    root, alias = paths(tmp_path)
    with pytest.raises(ValueError, match="disk_full"):
        native.install(asset(data), root, alias, opener=lambda _: pytest.fail("no network"))


def test_native_candidates_are_pinned_and_never_resolve_latest_during_installation():
    from raven.agent.subagent.native_assets import NATIVE_ASSETS, native_asset

    assert {row.preset for row in NATIVE_ASSETS} == {"hermes", "antigravity", "kiro"}
    for row in NATIVE_ASSETS:
        assert row.version and row.url.startswith("https://") and "/latest/" not in row.url
        assert len(row.digest) == (64 if row.algorithm == "sha256" else 128)
    assert native_asset("hermes", "darwin", "arm64", "").entry == "bin/hermes"
    assert native_asset("kiro", "linux", "arm64", "glibc", (2, 38)).libc == "musl"
    assert native_asset("kiro", "linux", "arm64", "glibc", (2, 39)).libc == "glibc"
    assert native_asset("antigravity", "win32", "x64", "").version == "1.6.1"
    assert native_asset("antigravity", "linux", "x64", "glibc", (2, 39)).version == "1.5.32"
    with pytest.raises(ValueError, match="unreviewed"):
        native_asset("hermes", "linux", "x64", "musl", (1, 2))
    with pytest.raises(ValueError, match="unverified"):
        native_asset("kiro", "win32", "arm64", "")
    assert native_asset("kiro", "win32", "x64", "").format == "msi"
    assert native_asset("hermes", "win32", "x64", "").format == "msix"
    for arch in ("arm64", "x64"):
        assert native_asset("hermes", "linux", arch, "glibc", (2, 39)).format == "appimage"


@posix_publication
def test_self_updated_native_entry_is_preserved_without_a_downgrade(tmp_path):
    data = archive("zip", [("antigravity", b"fixture", 0o100755)])
    pin = asset(data)
    root, alias = paths(tmp_path)
    native.install(pin, root, alias, opener=lambda url: Response(data, url))
    alias.resolve().write_text("a newer user/self-updated executable fixture")
    assert native.entry_changed(root, pin)
    with pytest.raises(ValueError, match="will not be downgraded"):
        native.install(pin, root, alias, opener=lambda _: pytest.fail("no download"))
    assert alias.read_text() == "a newer user/self-updated executable fixture"


@posix_publication
def test_archive_cannot_redirect_the_generated_ownership_record_into_an_entry(tmp_path):
    data = archive(
        "zip", [("antigravity", b"fixture", 0o100755), (".raven-native.json", b"antigravity", stat.S_IFLNK | 0o777)]
    )
    pin = asset(data, links=True)
    root, alias = paths(tmp_path)
    with pytest.raises(ValueError, match="reserved ownership record"):
        native.install(pin, root, alias, opener=lambda url: Response(data, url))
    assert not os.path.lexists(alias)
    assert not (root / "install.json").exists()


@posix_publication
def test_redirected_generation_storage_is_preserved_before_network_access(tmp_path):
    data = archive("zip", [("antigravity", b"fixture", 0o100755)])
    root, alias = paths(tmp_path)
    root.mkdir(parents=True)
    user = tmp_path / "user-data"
    user.mkdir()
    (root / "generations").symlink_to(user, target_is_directory=True)
    with pytest.raises(ValueError, match="generation storage is redirected"):
        native.install(asset(data), root, alias, opener=lambda _: pytest.fail("no download"))
    assert not list(user.iterdir())


@pytest.mark.parametrize(
    "name", ["%2E%2E/bin", "a%2Fb", "a%5Cb", "C%3Afile", "CON", "nul.txt", "dir./bin", "bin/a%00b"]
)
def test_msix_names_cannot_introduce_windows_aliases(name):
    with pytest.raises(ValueError, match="unsafe_archive"):
        native._msix_name(name)


def test_windows_payload_publication_preserves_launcher_relative_python(tmp_path, monkeypatch):
    from raven.agent.subagent.backends import env

    prefix = "app/resources/agent-payload/"
    manifest = {
        "target": "win32-x64",
        "runtime": {
            "commands": {"hermes": "bin/hermes.exe"},
            "storePython": "tools/python+build/python.exe",
            "sitePackages": "venv/Lib/site-packages",
        },
    }
    entries = [
        ("bin/hermes.exe", b"inert launcher", 0o100644),
        ("tools/python%2Bbuild/python.exe", b"inert interpreter", 0o100644),
        ("venv/Lib/site-packages/acp/__init__.py", b"inert", 0o100644),
        ("manifest.json", json.dumps(manifest).encode(), 0o100644),
    ]
    data = archive(
        "zip",
        [(prefix + name, body, mode) for name, body, mode in entries] + [("app/desktop.exe", b"skipped", 0o100644)],
    )
    pin = asset(data, "msix", "bin/hermes.exe", system="win32", preset="hermes", strip_prefix=prefix)
    root = tmp_path / "tools/native/hermes"
    alias = root / "current/bin/hermes.exe"
    calls = []

    def fetch(url):
        calls.append(url)
        return Response(data, url)

    with pytest.raises(ValueError, match="checksum_mismatch"):
        native._install_package(pin, root, alias, fetch)
    assert not alias.exists()
    monkeypatch.setitem(
        native._WINDOWS_PACKAGES, "hermes", ("msix", "bin/hermes.exe", hashlib.sha256(b"inert launcher").hexdigest())
    )
    native._install_package(pin, root, alias, fetch)
    assert native.ready(root, pin, alias)
    assert (root / "current/tools/python+build/python.exe").is_file()
    assert not (root / "current/app/desktop.exe").exists()
    assert not native.entry_changed(root, pin)
    monkeypatch.setattr(env, "_on_windows", lambda: True)
    monkeypatch.setattr(env, "managed_agent_prefix", lambda: tmp_path / "tools/npm")
    monkeypatch.setattr(env, "managed_native_bin", lambda: tmp_path / "tools/native/bin")
    assert not list(env._installed_bins())
    from raven.agent.subagent import native_assets

    monkeypatch.setattr(native_assets, "native_asset", lambda *_: native_assets.NativeAsset(**pin))
    assert list(env._installed_bins()) == [alias.parent]
    (root / "install.json").unlink()
    assert native.recoverable(root, pin, alias)
    native._install_package(pin, root, alias, fetch)
    assert native.ready(root, pin, alias) and len(calls) == 2
    (root / "install.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="version_conflict"):
        native._install_package(pin, root, alias, fetch)
    alias.write_bytes(b"another owner")
    assert native.entry_changed(root, pin)
    assert not native.recoverable(root, pin, alias)
    with pytest.raises(ValueError, match="version_conflict"):
        native._install_package(pin, root, alias, fetch)
    assert alias.read_bytes() == b"another owner"
    with pytest.raises(ValueError, match="unreviewed"):
        native._install_package(pin, root, root / "bin/hermes.exe", fetch)


def test_kiro_cabinet_refuses_an_incomplete_stream(tmp_path):
    source = tmp_path / "fixture.msi"
    source.write_bytes(b"x" * (32 * 4096))
    with pytest.raises(ValueError, match="truncated"):
        native._kiro_cabinet(source, tmp_path / "bad.cab")


@pytest.mark.parametrize("case", ["exact", "renamed", "empty", "multiple", "short", "directory", "linked"])
def test_kiro_extracts_only_the_measured_member_and_never_executes_setup(tmp_path, monkeypatch, case):
    from pathlib import Path
    from unittest.mock import Mock

    def expand(argv, **kwargs):
        assert Path(argv[0]) == tmp_path / "System32/expand.exe"
        output = Path(argv[3])
        assert output.is_dir() and not list(output.iterdir())
        assert Path(argv[1]).parent != output
        assert argv[2] == "-F:*"
        if case == "empty":
            return
        entry = output / ("kiro.bin" if case == "renamed" else "KiroCliExe")
        if case == "directory":
            entry.mkdir()
            return
        entry.write_bytes(b"short" if case == "short" else b"fixture")
        if case == "multiple":
            (output / "second").write_bytes(b"extra")
        if case == "linked":
            os.link(entry, tmp_path / "foreign")

    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(native, "_KIRO_ENTRY_BYTES", 7)
    monkeypatch.setattr(native, "_kiro_cabinet", Mock())
    monkeypatch.setattr(native.subprocess, "run", expand)
    output = tmp_path / "dest"
    pin = asset(b"x", "msi", "bin/kiro-cli.exe")
    if case in ("exact", "renamed"):
        native.extract(pin, tmp_path / "fixture.msi", output)
        assert (output / "bin/kiro-cli.exe").read_bytes() == b"fixture"
    else:
        with pytest.raises(ValueError, match="unsafe_archive"):
            native.extract(pin, tmp_path / "fixture.msi", output)
        assert not (output / "bin").exists()


@pytest.mark.skipif(os.name != "nt", reason="Exercise the native Windows LZX cabinet reader")
def test_kiro_uses_windows_expand_for_an_extensionless_cabinet_member(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path

    member = tmp_path / "KiroCliExe"
    member.write_bytes(b"inert payload" * 1024)
    monkeypatch.setattr(native, "_KIRO_ENTRY_BYTES", member.stat().st_size)

    def create_cabinet(archive, cabinet):
        subprocess.run(
            [
                str(Path(os.environ["SystemRoot"]) / "System32/makecab.exe"),
                "/D",
                "CompressionType=LZX",
                "/D",
                "CompressionMemory=18",
                member.name,
                str(cabinet),
            ],
            cwd=tmp_path,
            check=True,
        )

    monkeypatch.setattr(native, "_kiro_cabinet", create_cabinet)
    output = tmp_path / "private payload"
    native.extract(asset(b"x", "msi", "bin/kiro-cli.exe"), tmp_path / "fixture.msi", output)
    assert (output / "bin/kiro-cli.exe").read_bytes() == member.read_bytes()


@posix_publication
@pytest.mark.parametrize("case", ["ok", "missing", "oversize", "special", "escape"])
def test_appimage_reads_only_the_payload_and_checks_links(tmp_path, monkeypatch, case):
    from pathlib import Path

    pin = asset(b"x", "appimage", "bin/hermes", preset="hermes", max_expanded=16)

    def read(argv, **kwargs):
        assert argv[0] == "/fixture/unsquashfs" and argv[-1] == "resources/agent-payload"
        if "-lln" in argv:
            kwargs["stdout"].write(
                {"oversize": b"-rw-r--r-- 0/0 17 date time file\n", "special": b"crw-r--r-- 0/0 1 date time dev\n"}.get(
                    case, b"-rwxr-xr-x 0/0 1 date time file\n"
                )
            )
            return
        payload = Path(argv[argv.index("-dest") + 1]) / argv[-1]
        payload.mkdir(parents=True)
        (payload / "tool").write_bytes(b"x")
        (payload / "alias").symlink_to("/" if case == "escape" else "tool")

    monkeypatch.setattr(native.shutil, "which", lambda _: None if case == "missing" else "/fixture/unsquashfs")
    monkeypatch.setattr(native.subprocess, "run", read)
    dest = tmp_path / "out"
    if case == "ok":
        native.extract(pin, tmp_path / "app", dest)
        assert (dest / "alias").read_bytes() == b"x"
    else:
        with pytest.raises(ValueError, match="dependency_missing|unsafe_archive"):
            native.extract(pin, tmp_path / "app", dest)
        assert not dest.exists()
