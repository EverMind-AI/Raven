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
    os.name == "nt", reason="Native publication is POSIX-only; Windows stays blocked"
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


def test_native_windows_publication_is_rejected_before_side_effects(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(native, "os", SimpleNamespace(name="nt"))
    root, alias = paths(tmp_path)
    with pytest.raises(ValueError, match="platform_unverified"):
        native.install(asset(b"inert"), root, alias, opener=lambda _: pytest.fail("no network"))
    assert not root.exists() and not alias.exists()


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
    with pytest.raises(ValueError, match="unreviewed"):
        native_asset("hermes", "linux", "x64", "glibc", (2, 39))
    with pytest.raises(ValueError, match="unverified"):
        native_asset("kiro", "win32", "x64", "")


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
