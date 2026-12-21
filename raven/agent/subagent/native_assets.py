"""Immutable native distribution candidates; publication does not imply platform acceptance."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class NativeAsset:
    """Pinned bytes and layout from a reviewed publisher manifest."""

    preset: str
    version: str
    system: str
    arch: str
    libc: str
    url: str
    algorithm: Literal["sha256", "sha512"]
    digest: str
    format: Literal["tar.gz", "zip", "raw"]
    entry: str
    size: int | None
    max_download: int
    max_expanded: int
    strip_prefix: str = ""
    links: bool = False
    required: tuple[str, ...] = ()


NATIVE_ASSETS = (
    NativeAsset(
        preset="antigravity",
        version="1.6.1",
        system="win32",
        arch="x64",
        libc="",
        url="https://storage.googleapis.com/antigravity-public/antigravity-cli/1.6.1-5833254750781440/windows-x64/cli_windows_x64.exe",
        algorithm="sha512",
        digest="1bc7d46da13a31c3520b108b31409274403a8dcb54266cd72e83e7415d5803d2542364e1880f0ddb51aa8de537a6e989bc4f0265a854c127e3ef2d5cfa31c410",
        format="raw",
        entry="agy.exe",
        size=None,
        max_download=512 * 1024**2,
        max_expanded=512 * 1024**2,
    ),
    NativeAsset(
        preset="antigravity",
        version="1.5.32",
        system="linux",
        arch="arm64",
        libc="musl",
        url="https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.32-6473668667244544/linux-arm-musl/cli_linux_arm64_musl.tar.gz",
        algorithm="sha512",
        digest="78a311f74f2f0ed0f5e296329c885979d8ed9e2026cb95212b641c5d900d661cbcf29ef850c376da48d0dc611d282227fdd707119674a024ac240aad8d5f75c7",
        format="tar.gz",
        entry="antigravity",
        size=None,
        max_download=512 * 1024**2,
        max_expanded=2 * 1024**3,
    ),
    NativeAsset(
        preset="antigravity",
        version="1.5.32",
        system="linux",
        arch="x64",
        libc="glibc",
        url="https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.32-6473668667244544/linux-x64/cli_linux_x64.tar.gz",
        algorithm="sha512",
        digest="f6ad9a71eaedf44327e9923336b5997566d2c42a960871b7dc900b38fd6a8087b37f5d2a69d155ef885292c76de655cd70d0c4c29c9e0f5592bb7f6895125545",
        format="tar.gz",
        entry="antigravity",
        size=None,
        max_download=536870912,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="antigravity",
        version="1.5.32",
        system="linux",
        arch="arm64",
        libc="glibc",
        url="https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.32-6473668667244544/linux-arm/cli_linux_arm64.tar.gz",
        algorithm="sha512",
        digest="b70c88fcc428517080a2b3978b517a85bcbded6ce90d72feb7b377ee3561536fcb58a18e4a250cc853ca2ee06a338a592541c940ae51c905bf6beec41232ee16",
        format="tar.gz",
        entry="antigravity",
        size=None,
        max_download=536870912,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="antigravity",
        version="1.5.32",
        system="linux",
        arch="x64",
        libc="musl",
        url="https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.32-6473668667244544/linux-x64-musl/cli_linux_x64_musl.tar.gz",
        algorithm="sha512",
        digest="91832081c5e07aaa699df01884afef7e86802e302499d9418197fb1c3efcdcc2b6eb6398d97cfef624701236bf3c92433b2934c7645dbfcb1e77cb7bbe29556f",
        format="tar.gz",
        entry="antigravity",
        size=None,
        max_download=536870912,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="antigravity",
        version="1.5.32",
        system="darwin",
        arch="x64",
        libc="",
        url="https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.32-6473668667244544/darwin-x64/cli_mac_x64.tar.gz",
        algorithm="sha512",
        digest="22b36c35b05a53ff6c1f5e3b9d078c9d8b868aba2d35130416baed8c66ec8d1105958cc2215453290f642bb080287da4a4858ba5ddcb94c114347c76b9212aa7",
        format="tar.gz",
        entry="antigravity",
        size=None,
        max_download=536870912,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="antigravity",
        version="1.5.32",
        system="darwin",
        arch="arm64",
        libc="",
        url="https://storage.googleapis.com/antigravity-public/antigravity-cli/1.5.32-6473668667244544/darwin-arm/cli_mac_arm64.tar.gz",
        algorithm="sha512",
        digest="deb377d78df310c2a03dfa93092bc56f20db4152a14d9eda9f81615334a2808f3869e27b4ddc63985dcabc23e88169f5b4a73db9aa26f9b93a3a3069dca09ec6",
        format="tar.gz",
        entry="antigravity",
        size=None,
        max_download=536870912,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="kiro",
        version="3.11.1",
        system="darwin",
        arch="x64",
        libc="",
        url="https://prod.download.cli.kiro.dev/stable/3.11.1/kirocli-universal-darwin.zip",
        algorithm="sha256",
        digest="11f6217f62b3e0d4b60a510ba85cf2ece5c5f081c4fb206da454d1ff18eb8b2f",
        format="zip",
        entry="kirocli/bin/kiro-cli",
        size=272199465,
        max_download=272199465,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="kiro",
        version="3.11.1",
        system="darwin",
        arch="arm64",
        libc="",
        url="https://prod.download.cli.kiro.dev/stable/3.11.1/kirocli-universal-darwin.zip",
        algorithm="sha256",
        digest="11f6217f62b3e0d4b60a510ba85cf2ece5c5f081c4fb206da454d1ff18eb8b2f",
        format="zip",
        entry="kirocli/bin/kiro-cli",
        size=272199465,
        max_download=272199465,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="kiro",
        version="3.11.1",
        system="linux",
        arch="x64",
        libc="glibc",
        url="https://prod.download.cli.kiro.dev/stable/3.11.1/kirocli-x86_64-linux.zip",
        algorithm="sha256",
        digest="9600ed7d296461452a401481e54ad725d76db3286ff8100de61c3f3cf781e3d6",
        format="zip",
        entry="kirocli/bin/kiro-cli",
        size=141631000,
        max_download=141631000,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="kiro",
        version="3.11.1",
        system="linux",
        arch="arm64",
        libc="glibc",
        url="https://prod.download.cli.kiro.dev/stable/3.11.1/kirocli-aarch64-linux.zip",
        algorithm="sha256",
        digest="a0d3dbb52995f6ce9fb472f615b8dddcce68f532acab7e54b9112f06b5b52f2d",
        format="zip",
        entry="kirocli/bin/kiro-cli",
        size=137702757,
        max_download=137702757,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="kiro",
        version="3.11.1",
        system="linux",
        arch="x64",
        libc="musl",
        url="https://prod.download.cli.kiro.dev/stable/3.11.1/kirocli-x86_64-linux-musl.zip",
        algorithm="sha256",
        digest="4781b579158acaaeaf7b102cadbfc19260237bedfe5524262fec092e9362cf19",
        format="zip",
        entry="kirocli/bin/kiro-cli",
        size=145752676,
        max_download=145752676,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="kiro",
        version="3.11.1",
        system="linux",
        arch="arm64",
        libc="musl",
        url="https://prod.download.cli.kiro.dev/stable/3.11.1/kirocli-aarch64-linux-musl.zip",
        algorithm="sha256",
        digest="b19d27e7dea45ee219a45482c7a9bd05f34bc3565f0d4270581db9ba768b5f70",
        format="zip",
        entry="kirocli/bin/kiro-cli",
        size=140151347,
        max_download=140151347,
        max_expanded=2147483648,
        strip_prefix="",
        links=False,
        required=(),
    ),
    NativeAsset(
        preset="hermes",
        version="1.0.6",
        system="darwin",
        arch="arm64",
        libc="",
        url="https://hermes-assets.nousresearch.com/releases/tag/rc.1-v1.0.6/HermesBundled-1.0.6-mac-arm64.zip",
        algorithm="sha512",
        digest="14e2f504b47c9bdd6661f978190bb2350d0f64d7f3dfe69bbc48fd1ce867b7e9c693a29f829f6f387b660064909608defdf0f9394436a9933a31e803780bdbf0",
        format="zip",
        entry="bin/hermes",
        size=912673152,
        max_download=912673152,
        max_expanded=4294967296,
        strip_prefix="Hermes Agent.app/Contents/Resources/agent-payload/",
        links=True,
        required=("manifest.json", "hermes-agent/pyproject.toml", "hermes-agent/acp_adapter/entry.py"),
    ),
)


def native_asset(preset: str, system: str, arch: str, libc: str, libc_version: tuple[int, ...] = ()) -> NativeAsset:
    """Select reviewed layouts, explicitly blocking unsupported or unproven routes."""
    if system == "win32" and (preset, arch) != ("antigravity", "x64"):
        raise ValueError("platform_unverified: native Windows activation is not accepted")
    if preset == "hermes" and (system, arch) != ("darwin", "arm64"):
        raise ValueError("native_asset_unreviewed: Hermes needs a reviewed relocatable CLI payload on this target")
    if preset == "kiro" and system == "linux" and libc == "glibc":
        minimum = (2, 39) if arch == "arm64" else (2, 34)
        if libc_version < minimum:
            libc = "musl"
    if system == "linux" and libc not in ("glibc", "musl"):
        raise ValueError("platform_unverified: libc cannot be determined")
    for asset in NATIVE_ASSETS:
        if (asset.preset, asset.system, asset.arch, asset.libc) == (
            preset,
            system,
            arch,
            libc if system == "linux" else "",
        ):
            return asset
    raise ValueError("native_asset_unreviewed: no reviewed asset/layout for this target")
