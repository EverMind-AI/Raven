"""Unit tests for cumulative Skillhub usage counters."""

from __future__ import annotations

import logging
from pathlib import Path

from raven.skill_hub import usage


def test_malformed_usage_files_read_as_empty_counts(tmp_path: Path) -> None:
    path = tmp_path / usage.USAGE_FILE
    path.write_text("{not json", encoding="utf-8")
    assert usage.counts(root=tmp_path) == {"searched": 0, "used": 0}

    path.write_text("[]", encoding="utf-8")
    assert usage.counts(root=tmp_path) == {"searched": 0, "used": 0}


def test_a_failed_write_is_logged_without_raising(tmp_path: Path, monkeypatch, caplog) -> None:
    def _deny(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(usage, "atomic_update", _deny)
    with caplog.at_level(logging.WARNING, logger=usage.__name__):
        usage.record_used("demo-skill", root=tmp_path)

    assert "failed to record skillhub usage" in caplog.text


def test_a_directory_at_the_usage_path_reads_as_zero_counts(tmp_path: Path, caplog) -> None:
    (tmp_path / usage.USAGE_FILE).mkdir()
    with caplog.at_level(logging.WARNING, logger=usage.__name__):
        assert usage.counts(root=tmp_path) == {"searched": 0, "used": 0}

    assert "failed to read skillhub usage" in caplog.text


def test_a_permission_error_on_read_reads_as_zero_counts(tmp_path: Path, monkeypatch, caplog) -> None:
    def _deny(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(usage, "atomic_read_text", _deny)
    with caplog.at_level(logging.WARNING, logger=usage.__name__):
        assert usage.counts(root=tmp_path) == {"searched": 0, "used": 0}

    assert "failed to read skillhub usage" in caplog.text
