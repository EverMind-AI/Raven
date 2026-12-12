"""Pinned DeepPrinciple evaluation tracks available to the Harness workbench."""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path

from raven.home import raven_home


@dataclass(frozen=True)
class Track:
    revision: str
    filename: str
    sha256: str
    size: int
    development: int
    heldout: int


TRACKS = {
    "science_physics": Track(
        "5f5f92db129a26aa1d1c94608f88eb7ed9922539",
        "multiple_choice.csv",
        "74239643ce828d18a106874f61bdd1675923140dde6394d32c740104bec2777d",
        43173,
        14,
        21,
    ),
    "science_chemistry": Track(
        "12deea01ceefce3b1f8205ec152476cab48bb17a",
        "molecular_weights_to_formula.jsonl",
        "666ff6d8bd8b54ecd42cef325c00a78417c1b4a9c394d54eed4844614829c553",
        8814,
        10,
        5,
    ),
    "science_biology": Track(
        "0e23996d43882adfb7ba2aa1893f2f3ce9e55c96",
        "lipinski_prediction.csv",
        "b02e6275795d8d2920df8e4eb7190145f077ce6bfd7e88f8e84b50b7787af362",
        18143,
        13,
        7,
    ),
    "science_materials": Track(
        "af1c11c8dc0ebbd4b10323a4916e910f1f48a00c",
        "basic_materials_science_qa.csv",
        "302353b5762d2fdfa6cff8749c9bc10ccfd01bc7e5c192da65b825f1d2040007",
        13031,
        19,
        10,
    ),
    "science_materials.pxrd_crystal_system": Track(
        "af1c11c8dc0ebbd4b10323a4916e910f1f48a00c",
        "pxrd-crystal-system-classification.csv",
        "f7e15a9afbcbfa036d315af938e86545e72dd84967676782b8113c265a276eb7",
        21536,
        40,
        20,
    ),
    "science_chemistry.redox_potential": Track(
        "12deea01ceefce3b1f8205ec152476cab48bb17a",
        "redox_potential.jsonl",
        "92f4163ccf1d7ccc592e83b629742e1dfe72739022c073e7631e016ac40de499",
        48352,
        5,
        3,
    ),
    "science_biology.descriptor_prediction": Track(
        "0e23996d43882adfb7ba2aa1893f2f3ce9e55c96",
        "descriptor_prediction.csv",
        "62a761f4f5f22299356fcb09daf78981c4c9b159c957ce41fce39bb3502a1739",
        16435,
        13,
        7,
    ),
}
_locks = {name: threading.Lock() for name in TRACKS}


def track(name: str) -> Track:
    if name not in TRACKS:
        raise ValueError("Unknown DeepPrinciple dataset.")
    return TRACKS[name]


def _path(name: str) -> Path:
    spec = track(name)
    return raven_home() / "harness" / "datasets" / name.partition(".")[0] / spec.revision / spec.filename


def cached(name: str) -> bytes | None:
    spec = track(name)
    try:
        with _path(name).open("rb") as source:
            data = source.read(spec.size + 1)
    except FileNotFoundError:
        return None
    if len(data) == spec.size and hashlib.sha256(data).hexdigest() == spec.sha256:
        return data
    return None


def describe(name: str) -> dict:
    spec = track(name)
    return dict(
        id=name,
        filename=spec.filename,
        bytes=spec.size,
        development=spec.development,
        heldout=spec.heldout,
        ready=cached(name) is not None,
    )


def download(name: str) -> dict:
    spec = track(name)
    with _locks[name]:
        if cached(name) is None:
            subject = name.partition(".")[0]
            url = f"https://huggingface.co/datasets/deep-principle/{subject}/resolve/{spec.revision}/{spec.filename}"
            try:
                with urllib.request.urlopen(url, timeout=20) as source:
                    data = source.read(spec.size + 1)
            except (OSError, HTTPException) as exc:
                raise ValueError(f"Could not download {spec.filename} from Hugging Face: {exc}") from exc
            if len(data) != spec.size or hashlib.sha256(data).hexdigest() != spec.sha256:
                raise ValueError(f"Checksum mismatch for {spec.filename}. Retry the download.")
            path = _path(name)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=path.parent) as staging:
                pending = Path(staging) / spec.filename
                pending.write_bytes(data)
                os.replace(pending, path)
        return describe(name)
