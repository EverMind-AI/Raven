"""Install pinned native payloads without executing vendor installers or Agent code."""

from __future__ import annotations

import gzip
import hashlib
import json
import ntpath
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, BinaryIO

_CHUNK = 65536
_MEMBERS = 200000


def _json(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("native_manifest_invalid: oversized manifest")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("native_manifest_invalid: expected an object")
    return value


def _identity(path: Path) -> list[int]:
    value = path.stat()
    return [value.st_dev, value.st_ino, value.st_mtime_ns, value.st_size]


def _relative(name: str) -> str:
    if not name or "\x00" in name or "\\" in name or ":" in name or name.startswith("/"):
        raise ValueError("unsafe_archive: absolute or ambiguous member path")
    parts = PurePosixPath(name).parts
    if ".." in parts or len(name) > 4096 or any(len(part) > 255 for part in parts):
        raise ValueError("unsafe_archive: member path escapes or exceeds limits")
    return "/".join(parts)


def _inside(root: Path, relative: str) -> Path:
    path = root / _relative(relative)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("unsafe_archive: path leaves the payload")
    return path


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        before, after = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (
            after.username
            or after.password
            or (after.scheme, after.hostname, after.port or 443) != (before.scheme, before.hostname, before.port or 443)
        ):
            raise ValueError("download_source: redirect leaves the pinned HTTPS origin")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str):
    return urllib.request.build_opener(_Redirect()).open(
        urllib.request.Request(url, headers={"User-Agent": "Raven-native-installer"}), timeout=30
    )


def download(asset: dict[str, Any], destination: Path, *, opener=None) -> None:
    """Stream bounded bytes and verify the fixed publisher digest before extraction."""
    url = urllib.parse.urlsplit(asset["url"])
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("download_source: a pinned public HTTPS URL is required")
    algorithm = asset["algorithm"]
    length = {"sha256": 64, "sha512": 128}.get(algorithm)
    if length is None or not re.fullmatch(f"[0-9a-f]{{{length}}}", asset["digest"]):
        raise ValueError("download_digest: invalid pinned digest")
    maximum = asset["max_download"]
    if not isinstance(maximum, int) or not 0 < maximum <= 2 * 1024**3:
        raise ValueError("download_limit: invalid archive size limit")
    digest, total = hashlib.new(algorithm), 0
    with (opener or _open)(asset["url"]) as response, destination.open("xb") as output:
        final = urllib.parse.urlsplit(response.geturl())
        if (
            final.scheme != "https"
            or final.hostname != url.hostname
            or (final.port or 443) != (url.port or 443)
            or final.username
            or final.password
        ):
            raise ValueError("download_source: unexpected final origin")
        declared = response.headers.get("Content-Length")
        if declared is not None and (not declared.isdigit() or int(declared) > maximum):
            raise ValueError("download_limit: declared body exceeds the limit")
        while chunk := response.read(_CHUNK):
            total += len(chunk)
            if total > maximum:
                raise ValueError("download_limit: body exceeds the limit")
            output.write(chunk)
            digest.update(chunk)
        output.flush()
        os.fsync(output.fileno())
    if (
        not total
        or (asset.get("size") is not None and total != asset["size"])
        or (declared is not None and total != int(declared))
    ):
        raise ValueError("download_size: truncated or unexpected body")
    if digest.hexdigest() != asset["digest"]:
        raise ValueError("checksum_mismatch: payload does not match its publisher pin")


def _zip_limits(stream: BinaryIO) -> None:
    # Share the consumer's end-record selection before it allocates ZipInfo objects.
    try:
        end = zipfile._EndRecData(stream)
    except (OSError, struct.error, zipfile.BadZipFile) as exc:
        raise ValueError("unsafe_archive: invalid ZIP end record") from exc
    if end is None:
        raise ValueError("unsafe_archive: missing ZIP directory")
    (
        signature,
        disk,
        start_disk,
        disk_count,
        count,
        directory_size,
        central_offset,
        comment_size,
        comment,
        selected_end_at,
    ) = end
    stream.seek(0, 2)
    end_at = stream.tell() - 22 - comment_size
    if end_at < 0 or len(comment) != comment_size or disk or start_disk:
        raise ValueError("unsafe_archive: unsupported ZIP disk or trailer layout")
    stream.seek(end_at)
    trailer = stream.read(22)
    if len(trailer) != 22 or trailer[:4] != b"PK\x05\x06" or struct.unpack_from("<H", trailer, 20)[0] != comment_size:
        raise ValueError("unsafe_archive: unsupported ZIP end record")
    if disk_count != count:
        raise ValueError("unsafe_archive: ZIP directory count mismatch")
    directory_end = end_at
    stream.seek(max(0, end_at - 20))
    locator = stream.read(20)
    if locator[:4] == b"PK\x06\x07":
        _, locator_disk, record_at, disks = struct.unpack("<4sLQL", locator)
        directory_end -= 76
        if signature != b"PK\x06\x06" or locator_disk or disks != 1 or record_at != directory_end or directory_end < 0:
            raise ValueError("unsafe_archive: unsupported ZIP64 locator")
        stream.seek(record_at)
        record = stream.read(56)
        if len(record) != 56 or record[:4] != b"PK\x06\x06" or struct.unpack_from("<Q", record, 4)[0] != 44:
            raise ValueError("unsafe_archive: unsupported ZIP64 extensions")
        # Older zipfile versions return the classic EOCD location; newer ones return ZIP64's.
        if selected_end_at not in (end_at, directory_end):
            raise ValueError("unsafe_archive: ZIP64 consumer directory mismatch")
    elif signature == b"PK\x06\x06":
        raise ValueError("unsafe_archive: missing ZIP64 locator")
    elif selected_end_at != end_at:
        raise ValueError("unsafe_archive: ZIP consumer directory mismatch")
    if count > _MEMBERS or directory_size > 64 * 1024**2:
        raise ValueError("unsafe_archive: ZIP directory exceeds limits")
    if central_offset < 0 or central_offset + directory_size != directory_end:
        raise ValueError("unsafe_archive: unsupported ZIP directory range")
    stream.seek(central_offset)
    remaining, actual = directory_size, 0
    while remaining:
        header = stream.read(46)
        if len(header) != 46 or header[:4] != b"PK\x01\x02":
            raise ValueError("unsafe_archive: malformed ZIP directory")
        name, extra, comment = struct.unpack_from("<HHH", header, 28)
        amount = 46 + name + extra + comment
        actual += 1
        if amount > remaining or actual > _MEMBERS or name > 4096:
            raise ValueError("unsafe_archive: ZIP directory member limit")
        stream.seek(name + extra + comment, 1)
        remaining -= amount
    if actual != count:
        raise ValueError("unsafe_archive: ZIP directory count mismatch")


def _pax(body: bytes) -> dict[str, str]:
    values = {}
    while body:
        split = body.find(b" ")
        if split < 1 or split > 6 or not body[:split].isdigit():
            raise ValueError("unsafe_archive: malformed extended tar record")
        size = int(body[:split])
        if not split + 3 < size <= len(body) or body[size - 1 : size] != b"\n":
            raise ValueError("unsafe_archive: invalid extended record length")
        text = body[split + 1 : size - 1].decode("utf-8")
        if "=" not in text:
            raise ValueError("unsafe_archive: invalid extended property")
        key, value = text.split("=", 1)
        if "sparse" in key.lower():
            raise ValueError("unsafe_archive: sparse entries are not supported")
        if key in ("path", "linkpath", "size"):
            if len(value) > 4096:
                raise ValueError("unsafe_archive: extended property exceeds limits")
            values[key] = value
        body = body[size:]
    return values


class _Section:
    def __init__(self, stream, size: int):
        self.stream, self.remaining = stream, size

    def read(self, size: int) -> bytes:
        chunk = self.stream.read(min(size, self.remaining))
        self.remaining -= len(chunk)
        return chunk


def _unpack_appimage(asset: dict[str, Any], archive: Path, destination: Path) -> None:
    reader = shutil.which("unsquashfs")
    if not reader:
        raise ValueError("dependency_missing: Hermes requires unsquashfs")
    offset = {"x64": 944632, "arm64": 936456}[asset["arch"]]
    prefix = "resources/agent-payload"
    args = [reader, "-processors", "2", "-offset", str(offset)]
    with tempfile.TemporaryFile() as listing:
        subprocess.run([*args, "-lln", str(archive), prefix], stdout=listing, check=True)
        listing.seek(0)
        size = 0
        for number, row in enumerate(listing, 1):
            columns = row.split(None, 5)
            if number > _MEMBERS or len(columns) != 6 or row[:1] not in (b"d", b"-", b"l"):
                raise ValueError("unsafe_archive: unexpected SquashFS member")
            if row.startswith(b"-"):
                size += int(columns[2])
                if size > asset["max_expanded"]:
                    raise ValueError("unsafe_archive: SquashFS exceeds its payload budget")
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        tree = Path(temporary) / "tree"
        subprocess.run(
            [*args, "-no-xattrs", "-no-progress", "-strict-errors", "-dest", str(tree), str(archive), prefix],
            stdout=subprocess.DEVNULL,
            check=True,
        )
        payload = tree / prefix
        if payload.is_symlink() or not payload.resolve().is_relative_to(tree.resolve()):
            raise ValueError("unsafe_archive: redirected SquashFS payload")
        for folder, directories, files in os.walk(payload):
            for name in (*directories, *files):
                path = Path(folder) / name
                if path.is_symlink() and (
                    os.path.isabs(os.readlink(path)) or not path.resolve(strict=True).is_relative_to(payload)
                ):
                    raise ValueError("unsafe_archive: SquashFS link leaves the payload")
        payload.rename(destination)


_KIRO_ENTRY_BYTES = 518536376


def _kiro_cabinet(archive: Path, cabinet: Path) -> None:
    # The pinned 3.11.1 MSI stores its sole cabinet in 4 KiB sectors. The first
    # two are reversed, then each 1024-sector group begins with a FAT sector.
    remaining = 394985507
    digest = hashlib.sha256()
    with archive.open("rb") as source, cabinet.open("xb") as out:
        sector = 29
        while remaining:
            if sector % 1024 == 0:
                sector += 1
            physical = {29: 30, 30: 29}.get(sector, sector)
            source.seek((physical + 1) * 4096)
            data = source.read(min(4096, remaining))
            if not data:
                raise ValueError("unsafe_archive: truncated Kiro cabinet")
            out.write(data)
            digest.update(data)
            remaining -= len(data)
            sector += 1
    if digest.hexdigest() != "72848fc571c5a09355559605c2df7dd5734fcc0046496397563fc97672426551":
        raise ValueError("checksum_mismatch: unexpected Kiro cabinet")


def _unpack_kiro(archive: Path, destination: Path) -> None:
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        cabinet = Path(temporary) / "kiro.cab"
        _kiro_cabinet(archive, cabinet)
        expand = Path(os.environ["SystemRoot"]) / "System32/expand.exe"
        # The verified cabinet contains one file. Identify it by its bytes
        # even when expand does not preserve the extensionless member name.
        output = Path(temporary) / "expanded"
        output.mkdir()
        subprocess.run([str(expand), str(cabinet), "-F:*", str(output)], check=True, stdout=subprocess.DEVNULL)
        entries = list(output.iterdir())
        if len(entries) != 1:
            raise ValueError(f"unsafe_archive: Kiro expansion produced {len(entries)} entries, expected one")
        entry = entries[0]
        info = entry.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or entry.is_junction():
            raise ValueError("unsafe_archive: Kiro expansion produced a linked or non-regular entry")
        if info.st_size != _KIRO_ENTRY_BYTES:
            raise ValueError(f"unsafe_archive: Kiro executable has {info.st_size} bytes, expected {_KIRO_ENTRY_BYTES}")
        (destination / "bin").mkdir()
        entry.chmod(0o755)
        entry.rename(destination / "bin/kiro-cli.exe")


def _msix_name(name: str) -> str:
    decoded = urllib.parse.unquote(name, errors="strict")
    if any(
        not part
        or part in (".", "..")
        or part.endswith((".", " "))
        or PureWindowsPath(part).is_reserved()
        or re.search(r'[<>:"|?*\\\x00-\x1f]', part)
        for part in decoded.rstrip("/").split("/")
    ) or decoded.count("/") != name.count("/"):
        raise ValueError("unsafe_archive: ambiguous MSIX path")
    return decoded


def extract(asset: dict[str, Any], archive: Path, destination: Path) -> None:
    """Extract regular files and explicitly permitted internal links into a private tree."""
    prefix = asset.get("strip_prefix", "")
    prefix = _relative(prefix).rstrip("/") + "/" if prefix else ""
    maximum = asset["max_expanded"]
    if not isinstance(maximum, int) or not 0 < maximum <= 4 * 1024**3:
        raise ValueError("unsafe_archive: invalid expanded size limit")
    if asset["format"] == "appimage":
        _unpack_appimage(asset, archive, destination)
        return
    destination.mkdir()
    seen, links = set(), []
    expanded = count = 0

    def member(name, kind, size, mode, source=None, link=None):
        nonlocal expanded, count
        normalized = _relative(name)
        if not normalized:
            return
        count += 1
        expanded += size
        if count > _MEMBERS or expanded > maximum or size < 0 or normalized in seen:
            raise ValueError("unsafe_archive: duplicate member or resource limit")
        seen.add(normalized)
        if kind not in ("file", "dir", "link"):
            raise ValueError("unsafe_archive: unsupported member type")
        if prefix and not normalized.startswith(prefix):
            return
        relative = normalized[len(prefix) :] if prefix else normalized
        if not relative:
            return
        output = _inside(destination, relative)
        if kind == "dir":
            output.mkdir(parents=True, exist_ok=True)
            return
        if kind == "link":
            if not asset.get("links") or size > 4096:
                raise ValueError("unsafe_archive: links are not permitted")
            target = link if link is not None else source.read(4097).decode("utf-8")
            if not target or target.startswith("/") or "\\" in target or ":" in target or "\x00" in target:
                raise ValueError("unsafe_archive: invalid symbolic link")
            parts = list(PurePosixPath(relative).parent.parts)
            for piece in PurePosixPath(target).parts:
                if piece == "..":
                    if not parts:
                        raise ValueError("unsafe_archive: symbolic link escapes payload")
                    parts.pop()
                elif piece != ".":
                    parts.append(piece)
            links.append((output, target))
            return
        output.parent.mkdir(parents=True, exist_ok=True)
        copied = 0
        with output.open("xb") as stream:
            while chunk := source.read(_CHUNK):
                copied += len(chunk)
                if copied > size:
                    raise ValueError("unsafe_archive: member exceeds its declared size")
                stream.write(chunk)
        if copied != size:
            raise ValueError("unsafe_archive: truncated member")
        output.chmod(0o755 if mode & 0o111 else 0o644)

    if asset["format"] == "raw":
        with archive.open("rb") as source:
            member(asset["entry"], "file", archive.stat().st_size, 0o755, source)
    elif asset["format"] == "msi":
        _unpack_kiro(archive, destination)
    elif asset["format"] in ("zip", "msix"):
        with archive.open("rb") as stream:
            _zip_limits(stream)
            with zipfile.ZipFile(stream) as zipped:
                for row in zipped.infolist():
                    name = row.filename
                    if asset["format"] == "msix":
                        if not name.startswith(prefix):
                            continue
                        name = _msix_name(name)
                    mode = row.external_attr >> 16
                    if asset["format"] == "msix" and name.lower().endswith(".exe"):
                        mode |= 0o111
                    kind = "dir" if row.is_dir() else "link" if stat.S_ISLNK(mode) else "file"
                    if row.flag_bits & 1 or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK)):
                        raise ValueError("unsafe_archive: encrypted or special ZIP member")
                    with zipped.open(row) as source:
                        member(name, kind, row.file_size, mode, source)
    elif asset["format"] == "tar.gz":
        _untar(archive, member, maximum)
    else:
        raise ValueError("unsafe_archive: unsupported distribution format")
    for output, target in links:
        if not output.parent.resolve().is_relative_to(destination.resolve()) or not (
            output.parent / target
        ).resolve().is_relative_to(destination.resolve()):
            raise ValueError("unsafe_archive: symbolic-link chain leaves payload")
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
        except FileExistsError as exc:
            raise ValueError("unsafe_archive: symbolic-link chain has a non-directory parent") from exc
        output.symlink_to(target, target_is_directory=(output.parent / target).is_dir())
    for output, _ in links:
        if not output.resolve().is_relative_to(destination.resolve()):
            raise ValueError("unsafe_archive: symbolic link leaves payload")


def _untar(archive: Path, member, maximum: int) -> None:
    with gzip.open(archive, "rb") as tar:
        pax, headers, metadata_size = {}, 0, 0
        while True:
            header = tar.read(512)
            if not header:
                raise ValueError("unsafe_archive: truncated tar terminator")
            if header == bytes(512):
                padding = 0
                while trailing := tar.read(_CHUNK):
                    padding += len(trailing)
                    if trailing.strip(b"\0") or padding > 1024 * 1024:
                        raise ValueError("unsafe_archive: invalid tar trailer")
                break
            if len(header) != 512:
                raise ValueError("unsafe_archive: truncated tar header")
            row = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
            headers += 1
            if headers > _MEMBERS:
                raise ValueError("unsafe_archive: tar header limit")
            if row.type in (tarfile.XHDTYPE, tarfile.XGLTYPE):
                if not 0 <= row.size <= 65536:
                    raise ValueError("unsafe_archive: extended tar metadata exceeds limits")
                metadata_size += row.size
                if metadata_size > min(maximum, 64 * 1024**2):
                    raise ValueError("unsafe_archive: extended metadata total exceeds limits")
                body = tar.read(row.size)
                if len(body) != row.size or len(tar.read((-row.size) % 512)) != (-row.size) % 512:
                    raise ValueError("unsafe_archive: truncated extended tar metadata")
                values = _pax(body)
                if row.type == tarfile.XGLTYPE and any(key in values for key in ("path", "linkpath", "size")):
                    raise ValueError("unsafe_archive: global path overrides are not allowed")
                if row.type == tarfile.XHDTYPE:
                    pax.update(values)
                continue
            if "path" in pax:
                row.name = pax["path"]
            if "linkpath" in pax:
                row.linkname = pax["linkpath"]
            if "size" in pax:
                if not pax["size"].isdigit():
                    raise ValueError("unsafe_archive: invalid extended size")
                row.size = int(pax["size"])
            pax = {}
            if row.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE, tarfile.SYMTYPE):
                raise ValueError("unsafe_archive: extended or special tar member is not permitted")
            if not row.isfile() and row.size:
                raise ValueError("unsafe_archive: non-file tar member has a body")
            section = _Section(tar, row.size)
            member(
                row.name,
                "file" if row.isfile() else "dir" if row.isdir() else "link",
                row.size,
                row.mode,
                section,
                row.linkname,
            )
            while section.remaining:
                if not section.read(_CHUNK):
                    raise ValueError("unsafe_archive: truncated skipped tar member")
            if len(tar.read((-row.size) % 512)) != (-row.size) % 512:
                raise ValueError("unsafe_archive: truncated tar padding")


def _critical(asset: dict[str, Any], generation: Path) -> Path:
    entry = _inside(generation, asset["entry"])
    for name in (asset["entry"], *asset.get("required", [])):
        path = _inside(generation, name)
        if not path.is_file() or not path.stat().st_size:
            raise ValueError("native_entry_missing: required payload file is absent")
    if not os.access(entry, os.X_OK):
        raise ValueError("native_permission: entry is not executable")
    if asset["preset"] == "hermes":
        manifest = _json(generation / "manifest.json")
        runtime = manifest["runtime"]
        target = f"{asset['system']}-{asset['arch']}"
        if runtime["commands"]["hermes"] != asset["entry"] or manifest["target"] != target:
            raise ValueError("native_manifest_invalid: unexpected Hermes runtime contract")
        python = _inside(generation, runtime["storePython"])
        if (
            not python.is_file()
            or not os.access(python, os.X_OK)
            or not _inside(generation, runtime["sitePackages"]).is_dir()
        ):
            raise ValueError("native_entry_missing: Hermes interpreter/dependencies are incomplete")
        if not _inside(generation, runtime["sitePackages"] + "/acp/__init__.py").is_file():
            raise ValueError("native_entry_missing: Hermes ACP extra is absent from the payload")
    return entry


_WINDOWS_PACKAGES = {
    "hermes": ("msix", "bin/hermes.exe", "db2dd3b53dd8d6ecf90c7b0dd4d80059b91ca958167bafeaee543a2d599136f3"),
    "kiro": ("msi", "bin/kiro-cli.exe", "1fd62e8ab5674544b26cfe6792ed1296a4358edff447969de7ad9e1c5baafa43"),
}


def _package_layout(root: Path, asset: dict, alias: Path) -> None:
    expected = _WINDOWS_PACKAGES.get(root.name)
    if (
        not expected
        or root.parent.name != "native"
        or root.parent.parent.name != "tools"
        or (asset["preset"], asset["system"], asset["arch"], asset["format"], asset["entry"])
        != (root.name, "win32", "x64", *expected[:2])
        or _windows_path_key(alias) != _windows_path_key(root / "current" / asset["entry"])
    ):
        raise ValueError("native_asset_unreviewed: unsupported package layout")
    for path in (
        alias,
        root / "install.json",
        root / "current/.raven-native.json",
        *(root / "current" / name for name in asset.get("required", ())),
    ):
        _windows_control(path, root.parent.parent.parent)


def _package_record(root: Path, asset: dict, alias: Path) -> dict:
    _package_layout(root, asset, alias)
    tree = root / "current"
    marker = _json(tree / ".raven-native.json")
    if marker != {
        "name": root.name,
        "version": asset["version"],
        "native": asset,
        "identity": _identity(_critical(asset, tree)),
    }:
        raise ValueError("version_conflict: existing native package has changed")
    return marker


def _install_package(asset: dict, root: Path, alias: Path, opener) -> None:
    # Hermes resolves its interpreter relative to the launcher. Publish the
    # complete directory in one non-replacing Windows rename.
    _package_layout(root, asset, alias)
    current, index = root / "current", root / "install.json"
    if current.exists():
        record = _package_record(root, asset, alias)
        if index.exists() and _json(index) != record:
            raise ValueError("version_conflict: Windows package owner changed")
    else:
        if index.exists():
            raise ValueError("existing_installation: orphaned Windows package receipt")
        root.mkdir(parents=True, exist_ok=True)
        extra = asset["size"] if asset["format"] == "msi" else 0
        if shutil.disk_usage(root).free < asset["max_download"] + asset["max_expanded"] + extra:
            raise ValueError("disk_full: insufficient space for the native package")
        with tempfile.TemporaryDirectory(dir=root) as temporary:
            archive, tree = Path(temporary) / "download", Path(temporary) / "payload"
            download(asset, archive, opener=opener)
            extract(asset, archive, tree)
            entry = _critical(asset, tree)
            if _raw_digest(entry, asset) != _WINDOWS_PACKAGES[root.name][2]:
                raise ValueError("checksum_mismatch: unexpected Windows package launcher")
            record = {"name": root.name, "version": asset["version"], "native": asset, "identity": _identity(entry)}
            with (tree / ".raven-native.json").open("x", encoding="utf-8") as f:
                json.dump(record, f)
            tree.rename(current)
    _atomic_json(index, record)
    if not ready(root, asset, alias):
        raise ValueError("native_entry_missing: Windows package did not publish")


def ready(root: Path, asset: dict[str, Any], alias: Path) -> bool:
    """Inspect a published generation and its actual launch link without executing it."""
    try:
        if asset.get("system") == "win32":
            if asset.get("format") in ("msi", "msix"):
                return _package_record(root, asset, alias) == _json(root / "install.json")
            _windows_layout(root, asset, alias)
            record = _json(root / "install.json")
            if (root / ".publication.json").exists() and _json(root / ".publication.json") != record:
                return False
            receipt = _json(_windows_receipt(alias))
            expected = _path_receipt(record, alias)
            if not isinstance(receipt.get("executable"), str):
                return False
            receipt = {**receipt, "executable": _windows_path_key(receipt["executable"])}
            expected["executable"] = _windows_path_key(expected["executable"])
            return _windows_authority(root, asset, alias, record) and receipt == expected
        record = _json(root / "install.json")
        if record["name"] != asset["preset"] or record["version"] != asset["version"] or record["native"] != asset:
            return False
        if not re.fullmatch(r"g-[a-f0-9]{32}", record["generation"]):
            return False
        generation = _inside(root, "generations/" + record["generation"])
        if (root / "current").resolve() != generation.resolve():
            return False
        entry = _critical(asset, generation)
        if _json(generation / ".raven-native.json") != record:
            return False
        return alias.is_symlink() and alias.resolve() == entry.resolve() and _identity(entry) == record["identity"]
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False


def entry_changed(root: Path, asset: dict[str, Any]) -> bool:
    """Do not mistake a changed/self-updated native entry for permission to downgrade."""
    if asset.get("system") == "win32":
        try:
            if asset.get("format") in ("msi", "msix"):
                return (root / "current").exists() and not ready(root, asset, root / "current" / asset["entry"])
            alias = root.parent.parent / "npm/agy.exe"
            _windows_layout(root, asset, alias)
            records = [_json(path) for path in (root / "install.json", root / ".publication.json") if path.exists()]
            if not records:
                return alias.exists()
            if any(
                record.get("native") != asset
                or record.get("name") != asset["preset"]
                or record.get("version") != asset["version"]
                for record in records
            ):
                return True
            record = records[-1]
            generation = _windows_generation(root, asset, record)
            if (root / ".publication.json").exists() and generation is None:
                return True
            return alias.exists() and (not alias.is_file() or _identity(alias) != record["alias_identity"])
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            return True
    try:
        record = _json(root / "install.json")
        if (
            record.get("native") != asset
            or not isinstance(record.get("generation"), str)
            or not re.fullmatch(r"g-[a-f0-9]{32}", record["generation"])
        ):
            return False
        entry = _inside(root, "generations/" + record["generation"] + "/" + asset["entry"])
        return entry.is_file() and _identity(entry) != record["identity"]
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False


def install(asset: dict[str, Any], root: Path, alias: Path, *, opener=None) -> None:
    """Publish only validated immutable generations; never invoke a vendor script."""
    if os.name == "nt":
        if asset.get("format") in ("msi", "msix"):
            _install_package(asset, root, alias, opener)
            return
        _install_windows(asset, root, alias, opener=opener)
        return
    if asset.get("system") == "win32":
        raise ValueError("platform_unverified: Windows publication requires Windows")
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink() or alias.parent.is_symlink():
        raise ValueError("native_conflict: managed directories must not be redirected")
    expected = root / "current" / asset["entry"]
    if os.path.lexists(alias) and (
        not alias.is_symlink() or os.path.abspath(os.path.join(alias.parent, os.readlink(alias))) != str(expected)
    ):
        raise ValueError("existing_installation: managed entry is owned by another installation")
    index = root / "install.json"
    if index.exists():
        record = _json(index)
        if (
            record.get("name") != asset["preset"]
            or record.get("version") != asset["version"]
            or record.get("native") != asset
        ):
            raise ValueError("version_conflict: existing native installation will not be replaced")
    if entry_changed(root, asset):
        raise ValueError("version_conflict: native entry changed after installation; it will not be downgraded")
    current = root / "current"
    generations = root / "generations"
    if os.path.lexists(generations) and (generations.is_symlink() or not generations.is_dir()):
        raise ValueError("native_conflict: generation storage is redirected")
    if os.path.lexists(current):
        if not current.is_symlink() or not current.resolve().is_relative_to(generations.resolve()):
            raise ValueError("native_conflict: current generation is not managed")
        try:
            prior = _json(current / ".raven-native.json")
        except (OSError, ValueError) as exc:
            raise ValueError("native_conflict: current generation has no ownership record") from exc
        if prior.get("native") != asset:
            raise ValueError("version_conflict: current generation belongs to different pinned bytes")
        try:
            intact = _identity(_critical(asset, current.resolve())) == prior.get("identity")
        except (OSError, ValueError, KeyError, RuntimeError):
            intact = False
        if intact:
            pending = root / (".receipt-" + uuid.uuid4().hex)
            pending.write_text(json.dumps(prior), encoding="utf-8")
            os.replace(pending, index)
            alias.parent.mkdir(parents=True, exist_ok=True)
            if not os.path.lexists(alias):
                alias.symlink_to(expected)
            if ready(root, asset, alias):
                return
    needed = asset["max_download"] + asset["max_expanded"]
    if shutil.disk_usage(root).free < needed:
        raise ValueError("disk_full: insufficient space for the bounded native transaction")
    generations = root / "generations"
    generations.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".native-stage-", dir=root) as temporary:
        stage = Path(temporary)
        archive, payload = stage / "download", stage / "payload"
        download(asset, archive, opener=opener)
        extract(asset, archive, payload)
        selected = _inside(payload, asset["entry"])
        if selected.is_file():
            selected.chmod(0o755)
        entry = _critical(asset, payload)
        record = {
            "name": asset["preset"],
            "version": asset["version"],
            "native": asset,
            "generation": "g-" + uuid.uuid4().hex,
            "identity": _identity(entry),
        }
        if os.path.lexists(root / "current") and (
            not (root / "current").is_symlink()
            or not (root / "current").resolve().is_relative_to(generations.resolve())
        ):
            raise ValueError("native_conflict: current generation is not managed")
        if os.path.lexists(payload / ".raven-native.json"):
            raise ValueError("unsafe_archive: payload contains a reserved ownership record")
        (payload / ".raven-native.json").write_text(json.dumps(record), encoding="utf-8")
        payload.rename(generations / record["generation"])
        link = stage / "current"
        link.symlink_to("generations/" + record["generation"])
        os.replace(link, root / "current")
        pending = stage / "install.json"
        pending.write_text(json.dumps(record), encoding="utf-8")
        os.replace(pending, index)
        alias.parent.mkdir(parents=True, exist_ok=True)
        if not os.path.lexists(alias):
            alias.symlink_to(expected)
    if not ready(root, asset, alias):
        raise ValueError("native_entry_missing: published entry failed verification")


_WINDOWS_MARKER = ("name", "version", "native", "generation", "identity")


def _windows_receipt(alias: Path) -> Path:
    return alias.parent / ".receipts/native-antigravity.json"


def _windows_path_key(path: str | Path) -> str:
    return ntpath.normcase(ntpath.normpath(str(path)))


def _windows_control(path: Path, home: Path) -> None:
    path, home = Path(os.path.normpath(path)), Path(os.path.normpath(home))
    if not path.is_absolute() or not path.resolve().is_relative_to(home.resolve()):
        raise ValueError("native_conflict: Windows state leaves its private home")
    current = home
    for part in path.relative_to(home).parts:
        current /= part
        if current.is_symlink() or current.is_junction() or (current.is_file() and current.stat().st_nlink != 1):
            raise ValueError("native_conflict: Windows state is redirected or shared")


def _windows_layout(root: Path, asset: dict[str, Any], alias: Path) -> None:
    if (
        (asset.get("preset"), asset.get("system"), asset.get("arch"), asset.get("format"), asset.get("entry"))
        != ("antigravity", "win32", "x64", "raw", "agy.exe")
        or root.name != "antigravity"
        or root.parent.name != "native"
        or root.parent.parent.name != "tools"
        or _windows_path_key(alias) != _windows_path_key(root.parent.parent / "npm/agy.exe")
    ):
        raise ValueError("native_asset_unreviewed: no reviewed Windows publication layout")
    home = root.parent.parent.parent
    for path in (
        root / "install.json",
        root / ".publication.json",
        root / "generations",
        alias,
        _windows_receipt(alias),
    ):
        _windows_control(path, home)


def _windows_generation(root: Path, asset: dict[str, Any], record: dict[str, Any]) -> Path | None:
    if (
        record.get("name") != asset["preset"]
        or record.get("version") != asset["version"]
        or record.get("native") != asset
    ):
        raise ValueError("version_conflict: existing Windows native bytes have another owner")
    if not isinstance(record.get("generation"), str) or not re.fullmatch(r"g-[a-f0-9]{32}", record["generation"]):
        raise ValueError("native_conflict: invalid Windows generation ownership")
    if any(
        not isinstance(record.get(key), list)
        or len(record[key]) != 4
        or not all(isinstance(value, int) for value in record[key])
        for key in ("identity", "alias_identity")
    ):
        raise ValueError("native_conflict: invalid Windows file ownership identity")
    generation = root / "generations" / record["generation"]
    entry = generation / asset["entry"]
    _windows_control(generation / ".raven-native.json", root.parent.parent.parent)
    _windows_control(entry, root.parent.parent.parent)
    if entry.is_file() and _identity(entry) != record.get("identity"):
        raise ValueError("version_conflict: native generation changed after publication")
    if not (generation / ".raven-native.json").exists():
        return None
    if _json(generation / ".raven-native.json") != {key: record[key] for key in _WINDOWS_MARKER}:
        raise ValueError("native_conflict: Windows generation marker disagrees with its authority")
    return generation if entry.is_file() and _critical(asset, generation) == entry else None


def _windows_authority(root: Path, asset: dict[str, Any], alias: Path, record: dict[str, Any]) -> bool:
    return (
        bool(_windows_generation(root, asset, record))
        and alias.is_file()
        and _identity(alias) == record.get("alias_identity")
    )


def recoverable(root: Path, asset: dict[str, Any], alias: Path) -> bool:
    """Prove a missing-authority alias before the locked worker permits native reconciliation."""
    try:
        if asset.get("format") in ("msi", "msix"):
            return bool(_package_record(root, asset, alias))
        _windows_layout(root, asset, alias)
        return _windows_authority(root, asset, alias, _json(root / ".publication.json"))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False


def _path_receipt(record: dict[str, Any], alias: Path) -> dict[str, Any]:
    return {
        "kind": "native-path",
        "name": record["name"],
        "version": record["version"],
        "native": record["native"],
        "generation": record["generation"],
        "executable": os.path.normpath(alias),
    }


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".native-state-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(10):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.02)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _check_path_receipt(asset: dict[str, Any], alias: Path) -> None:
    path = _windows_receipt(alias)
    if path.exists():
        previous = _json(path)
        if (
            previous.get("kind") != "native-path"
            or previous.get("native") != asset
            or previous.get("name") != asset["preset"]
            or previous.get("version") != asset["version"]
            or not isinstance(previous.get("executable"), str)
            or _windows_path_key(previous["executable"]) != _windows_path_key(alias)
        ):
            raise ValueError("existing_installation: native PATH receipt has another owner")


def _write_path_receipt(record: dict[str, Any], alias: Path) -> None:
    _check_path_receipt(record["native"], alias)
    _atomic_json(_windows_receipt(alias), _path_receipt(record, alias))


def _publish_windows_alias(source: Path, alias: Path) -> None:
    if os.name != "nt":
        raise ValueError("platform_unverified: Windows publication needs Windows rename semantics")
    try:
        os.rename(source, alias)
    except FileExistsError as exc:
        raise ValueError("existing_installation: another owner published the native entry") from exc


def _raw_digest(path: Path, asset: dict[str, Any]) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, asset["algorithm"]).hexdigest()


def _install_windows(asset: dict[str, Any], root: Path, alias: Path, *, opener=None, publisher=None) -> None:
    """Reconcile only the raw Windows route while the caller owns the npm-prefix resource."""
    root, alias = Path(os.path.normpath(root)), Path(os.path.normpath(alias))
    try:
        _windows_layout(root, asset, alias)
    except ValueError as exc:
        if str(exc).startswith("native_asset_unreviewed:"):
            raise
        raise ValueError("existing_installation: Windows native control paths have another owner") from exc
    index, journal = root / "install.json", root / ".publication.json"
    try:
        _check_path_receipt(asset, alias)
        records = [_json(path) for path in (index, journal) if path.exists()]
        for record in records:
            if (
                record.get("name") != asset["preset"]
                or record.get("version") != asset["version"]
                or record.get("native") != asset
            ):
                raise ValueError("version_conflict: existing Windows native bytes have another owner")
        record = records[-1] if records else None
        generation = _windows_generation(root, asset, record) if record else None
        if journal.exists() and generation is None:
            raise ValueError("existing_installation: incomplete native journal cannot prove alias ownership")
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        if str(exc).startswith(("version_conflict:", "existing_installation:")):
            raise
        raise ValueError("existing_installation: Windows native records cannot prove ownership") from exc
    if alias.exists() and (
        record is None
        or _identity(alias) != record.get("alias_identity")
        or _raw_digest(alias, asset) != asset["digest"]
    ):
        raise ValueError("version_conflict: existing native entry will not be replaced or downgraded")
    root.mkdir(parents=True, exist_ok=True)
    needed = (asset["max_download"] + asset["max_expanded"] if generation is None else 0) + (
        asset["max_expanded"] if not alias.exists() else 0
    )
    if shutil.disk_usage(root).free < needed:
        raise ValueError("disk_full: insufficient space for the bounded Windows transaction")
    with tempfile.TemporaryDirectory(prefix=".native-stage-", dir=root) as temporary:
        stage = Path(temporary)
        if generation is None:
            archive, payload = stage / "download", stage / "payload"
            download(asset, archive, opener=opener)
            extract(asset, archive, payload)
            _inside(payload, asset["entry"]).chmod(0o755)
            entry = _critical(asset, payload)
            fixed = {
                "name": asset["preset"],
                "version": asset["version"],
                "native": asset,
                "generation": "g-" + uuid.uuid4().hex,
                "identity": _identity(entry),
            }
            _atomic_json(payload / ".raven-native.json", fixed)
            (root / "generations").mkdir(exist_ok=True)
            generation = root / "generations" / fixed["generation"]
            payload.rename(generation)
            record = {**fixed, **({"alias_identity": _identity(alias)} if alias.exists() else {})}
        if not alias.exists():
            alias.parent.mkdir(parents=True, exist_ok=True)
            staged_alias = stage / "agy.exe"
            with (generation / asset["entry"]).open("rb") as source, staged_alias.open("xb") as output:
                shutil.copyfileobj(source, output, _CHUNK)
                output.flush()
                os.fsync(output.fileno())
            if _raw_digest(staged_alias, asset) != asset["digest"]:
                raise ValueError("checksum_mismatch: native alias copy is not the pinned raw payload")
            record = {**record, "alias_identity": _identity(staged_alias)}
            _atomic_json(journal, record)
            (publisher or _publish_windows_alias)(staged_alias, alias)
        else:
            _atomic_json(journal, record)
        if not _windows_authority(root, asset, alias, record):
            raise ValueError("native_entry_missing: Windows native authority failed verification")
        _atomic_json(index, record)
        _write_path_receipt(record, alias)
        if not ready(root, asset, alias):
            raise ValueError("native_entry_missing: Windows PATH publication failed verification")
        if _json(journal) != record:
            raise ValueError("native_conflict: Windows publication ownership changed")
        journal.unlink()


def main() -> int:
    try:
        spec = json.loads(sys.argv[1])
        install(spec["asset"], Path(spec["root"]), Path(spec["alias"]))
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
        tarfile.TarError,
    ) as exc:
        sys.stderr.write(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
