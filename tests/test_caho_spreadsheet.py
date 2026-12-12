"""Regression coverage for workbook splits and isolated scoring."""

from __future__ import annotations

import io
import json
import os
import tarfile
from contextlib import contextmanager
from pathlib import Path
from zipfile import ZipFile

import pytest

from caho.run_caho import _task_splits, load_caho_config
from caho.runtime.spreadsheet.container import WorkbookWorker, encode
from caho.runtime.spreadsheet.dataset import WorkbookDataset


def archive(path: Path, task_ids: list[str]):
    entries = [
        {
            "id": task,
            "instruction": "Calculate the total",
            "spreadsheet_path": f"spreadsheet/{task}",
            "answer_position": "Sheet1!A1",
            **({"exclude": "invalid fixture"} if task == "excluded" else {}),
        }
        for task in task_ids
    ]
    files = {"fixture/dataset.json": json.dumps(entries).encode()}
    for task in task_ids:
        files[f"fixture/spreadsheet/{task}/initial.xlsx"] = (task + " initial").encode()
        files[f"fixture/spreadsheet/{task}/golden.xlsx"] = (task + " golden").encode()
    with tarfile.open(path, "w:gz") as out:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            out.addfile(info, io.BytesIO(data))


def test_dataset_keeps_separate_workbook_splits(tmp_path):
    train = tmp_path / "train.tar.gz"
    test = tmp_path / "test.tar.gz"
    archive(train, ["one", "two", "three", "four", "excluded"])
    archive(test, ["heldout"])
    shared = WorkbookDataset(train)
    train_ids, test_ids = shared.splits(None, None)
    assert len(train_ids) == 3 and len(test_ids) == 1
    assert not set(train_ids) & set(test_ids)
    assert "excluded" not in shared.cases
    dataset = WorkbookDataset(train, test)
    assert dataset.splits(None, None) == (["four", "one", "three", "two"], ["heldout"])
    assert dataset.read(dataset.cases["heldout"].golden) == b"heldout golden"
    assert dataset.read(dataset.cases["one"].initial) == b"one initial"
    config = tmp_path / "workbook.yaml"
    config.write_text(
        "repo_root: .\nwork_dir: output\neditor: {}\n"
        "subject:\n  backend: spreadsheet\n  dataset: train.tar.gz\n  test_dataset: test.tar.gz\n"
    )
    loaded_train, loaded_test, _ = _task_splits(load_caho_config(config))
    assert (loaded_train, loaded_test) == dataset.splits(None, None)
    train_ids_file = tmp_path / "train.txt"
    train_ids_file.write_text("heldout\n")
    test_ids_file = tmp_path / "test.txt"
    test_ids_file.write_text("one\n")
    with pytest.raises(ValueError, match="eligible IDs"):
        dataset.splits(train_ids_file, test_ids_file)


def test_recalculation_runs_without_access_to_the_other_workbook(monkeypatch):
    worker = WorkbookWorker.__new__(WorkbookWorker)
    calls = []

    @contextmanager
    def start(mode, name):
        yield mode, name

    def request(process, payload, *, timeout=105):
        calls.append((process, payload))
        if process[0] == "recalculate":
            assert timeout == 195
            assert set(payload) == {"workbook"}
            return {"workbook": payload["workbook"] + " recalculated"}
        assert timeout == 105
        return {"passed": 1, "total": 1}

    monkeypatch.setattr(worker, "start", start)
    monkeypatch.setattr(worker, "request", request)
    assert worker.score(
        workbook="candidate",
        reference="golden",
        metric="spreadsheet_cells",
        answer_range="A1",
        sheet="Sheet1",
        worker_name="trial",
    ) == {"passed": 1, "total": 1}
    assert [process[1] for process, _ in calls] == ["trial-reference", "trial-candidate", "trial-grade"]
    assert calls[-1][1]["workbook"] == "candidate recalculated"
    assert calls[-1][1]["reference"] == "golden recalculated"


def test_container_keeps_child_output_out_of_the_response_channel():
    image = os.getenv("CAHO_WORKBOOK_TEST_IMAGE")
    if not image:
        pytest.skip("set CAHO_WORKBOOK_TEST_IMAGE to a built workbook image")
    buffer = io.BytesIO()
    with ZipFile(buffer, "w"):
        pass
    worker = WorkbookWorker(image)
    with worker.start("execute") as proc:
        assert worker.request(
            proc,
            {
                "workbook": encode(buffer.getvalue()),
                "harness": "def prepare(code): return code\ndef observe(output): return output",
            },
        ) == {"ready": True}
        result = worker.request(
            proc,
            {
                "code": (
                    "import subprocess, sys\n"
                    "subprocess.run([sys.executable, '-c', "
                    "\"import sys; assert not sys.stdin.read(); print('child-out'); "
                    "print('child-err', file=sys.stderr)\"], check=True)\n"
                    "print('python-out')\n"
                )
            },
        )
        assert set(result["output"].splitlines()) == {"child-out", "child-err", "python-out"}
        assert worker.request(proc, {"code": "print('next cell')"}) == {"output": "next cell\n"}
        result = worker.request(
            proc,
            {
                "code": (
                    "import subprocess, sys, time\n"
                    "from pathlib import Path\n"
                    "child = 'import os, time; n = os.fork(); "
                    "time.sleep(0.1) if n == 0 else print(n, flush=True)'\n"
                    "pid = subprocess.check_output([sys.executable, '-c', child], text=True).strip()\n"
                    "for _ in range(100):\n"
                    "    if not Path('/proc', pid).exists(): break\n"
                    "    time.sleep(0.01)\n"
                    "print(Path('/proc', pid).exists())\n"
                )
            },
        )
        assert result == {"output": "False\n"}
        assert worker.request(proc, {"finish": True})["workbook"] is None
