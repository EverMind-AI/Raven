"""Manifest, split and paired workbook access for SpreadsheetBench V1 Verified."""

from __future__ import annotations

import hashlib
import json
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


@dataclass(frozen=True)
class SpreadsheetCase:
    instruction: str
    answer_range: str
    answer_sheet: str
    initial: tarfile.TarInfo
    golden: tarfile.TarInfo


class WorkbookDataset:
    def __init__(self, archive_path: Path, test_archive_path: Path | None = None):
        self.path = archive_path.resolve()
        self.test_path = test_archive_path.resolve() if test_archive_path else self.path
        with self.path.open("rb") as stream:
            self.digest = hashlib.file_digest(stream, "sha256").hexdigest()
        with tarfile.open(self.path, "r:gz") as archive:
            files = {member.name: member for member in archive if member.isfile()}
            (manifest,) = [member for name, member in files.items() if name.endswith("/dataset.json")]
            base = PurePosixPath(manifest.name).parent
            with archive.extractfile(manifest) as stream:
                entries = json.load(stream)
        self.cases = {}
        self.excluded = {}
        self.member_archives = {}
        groups = {}
        for name, member in files.items():
            if name.endswith(".xlsx"):
                path = PurePosixPath(name)
                groups.setdefault(path.parent, []).append((path.name, member))
        for entry in entries:
            task_id = str(entry["id"])
            if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id) or task_id in self.cases or task_id in self.excluded:
                raise ValueError("invalid or duplicated workbook task ID")
            if entry.get("exclude"):
                self.excluded[task_id] = str(entry["exclude"])
                continue
            members = groups[base / entry["spreadsheet_path"]]
            (initial,) = [member for name, member in members if name == "initial.xlsx" or name.endswith("_init.xlsx")]
            (golden,) = [member for name, member in members if name == "golden.xlsx" or name.endswith("_golden.xlsx")]
            self.cases[task_id] = SpreadsheetCase(
                str(entry["instruction"]),
                str(entry["answer_position"]),
                str(entry.get("answer_sheet") or ""),
                initial,
                golden,
            )
            self.member_archives[id(initial)] = self.path
            self.member_archives[id(golden)] = self.path
        self.train_cases = set(self.cases)
        self.test_cases = set(self.cases)
        if self.test_path != self.path:
            heldout = WorkbookDataset(self.test_path)
            overlap = set(self.cases) & set(heldout.cases)
            if overlap:
                raise ValueError("workbook training and test archives must use distinct task IDs")
            self.test_cases = set(heldout.cases)
            self.cases.update(heldout.cases)
            self.excluded.update(heldout.excluded)
            self.member_archives.update(heldout.member_archives)
            self.digest += ":" + heldout.digest

    def read(self, member: tarfile.TarInfo) -> bytes:
        if member.size > 24 * 1024 * 1024:
            raise ValueError("workbook exceeds the size limit")
        with tarfile.open(self.member_archives[id(member)], "r:gz") as archive, archive.extractfile(member) as stream:
            return stream.read()

    def splits(self, train: Path | None, test: Path | None) -> tuple[list[str], list[str]]:
        def read_ids(path: Path):
            return path.read_text(encoding="utf-8").split()

        if bool(train) != bool(test):
            raise ValueError("set both workbook split files")
        if train and test:
            train_ids, test_ids = read_ids(train), read_ids(test)
        elif self.test_path != self.path:
            train_ids, test_ids = sorted(self.train_cases), sorted(self.test_cases)
        else:
            # Stable ordering independent of archive order, with all published exclusions respected.
            ordered = sorted(self.cases, key=lambda task: hashlib.sha256(task.encode()).digest())
            boundary = len(ordered) * 3 // 4
            train_ids, test_ids = ordered[:boundary], ordered[boundary:]
        ids = train_ids + test_ids
        if (
            not train_ids
            or not test_ids
            or len(set(ids)) != len(ids)
            or set(train_ids) - self.train_cases
            or set(test_ids) - self.test_cases
        ):
            raise ValueError("workbook splits must be nonempty, disjoint and use eligible IDs")
        return train_ids, test_ids
