"""Exercise pinned dataset downloads and graded, upload-free runs."""

import hashlib
import io
import json
import tarfile
from dataclasses import replace
from types import SimpleNamespace

import pytest

from caho import science_tasks
from raven.ops import harness_catalog as catalog
from raven.ops import harness_dataset
from raven.ops import harness_jobs as jobs


def fixture_track(monkeypatch, name, payload):
    spec = replace(
        catalog.track(name), size=len(payload), sha256=hashlib.sha256(payload).hexdigest(), development=2, heldout=1
    )
    monkeypatch.setitem(catalog.TRACKS, name, spec)
    return spec


def test_download_rejects_unknown_and_corrupt_responses_and_reuses_verified_bytes(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    name, source = "science_chemistry", b"1234"
    spec = fixture_track(monkeypatch, name, source)
    attempts = iter([b"4321", source, source])

    def fetch(url, timeout):
        assert url.endswith(f"/{spec.revision}/{spec.filename}") and timeout > 0
        return io.BytesIO(next(attempts))

    monkeypatch.setattr(catalog.urllib.request, "urlopen", fetch)
    with pytest.raises(ValueError, match="Unknown"):
        catalog.download("../science_chemistry")
    with pytest.raises(ValueError, match="Checksum"):
        catalog.download(name)
    assert not catalog.describe(name)["ready"] and not list(tmp_path.rglob(spec.filename))
    assert catalog.download(name)["ready"] and catalog.download(name)["ready"]
    (path,) = tmp_path.rglob(spec.filename)
    path.write_bytes(b"0000")
    assert not catalog.describe(name)["ready"]
    assert catalog.download(name)["ready"] and path.read_bytes() == source


@pytest.mark.parametrize(
    ("name", "payload", "correct"),
    [
        (
            "science_chemistry",
            b'{"Question":"one","Answer":"H2O"}\n{"Question":"two","Answer":"OH2"}\n{"Question":"three","Answer":"H2O"}',
            "OH2",
        ),
        ("science_biology", b"Question,Answer\none,A\ntwo,A\nthree,A", "A"),
        (
            "science_materials",
            b"Question,Answer,Option_A,Option_B,Option_C,Option_D\none,AC,a,b,c,d\ntwo,AC,a,b,c,d\nthree,AC,a,b,c,d",
            "CA",
        ),
    ],
)
def test_catalog_launch_uses_private_split_and_retains_export(tmp_path, monkeypatch, name, payload, correct):
    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path / "runs"))
    jobs.write(
        tmp_path / "config.json",
        {
            "providers": {
                "custom": {
                    "apiBase": "http://localhost:1/v1",
                    "apiKey": "fixture",
                    "models": ["editor", "solver"],
                    "protocol": "chat",
                }
            }
        },
    )
    spec = fixture_track(monkeypatch, name, payload)
    monkeypatch.setattr(catalog.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(payload))
    with monkeypatch.context() as ctx:
        ctx.setattr(jobs.subprocess, "Popen", lambda *args, **kwargs: None)
        roles = dict(strong_model="custom/editor", weak_model="custom/solver")
        with pytest.raises(ValueError, match="Download"):
            jobs.launch(catalog_dataset=name, **roles)
        catalog.download(name)
        with pytest.raises(ValueError, match="single dataset"):
            jobs.launch(catalog_dataset=name, files=["other.csv"], **roles)
        record = jobs.launch(catalog_dataset=name, **roles)
    assert (len(record["train"]), len(record["dev"])) == (2, 1)
    assert record["catalog_dataset"] == name and record["files"] == [spec.filename]
    directory = jobs.lookup(record["id"])

    async def model(role, instructions, request, reader, **kwargs):
        assert request.splitlines()[0] in {"two", "three"} and not reader.files
        assert role == "custom/solver"
        return correct

    monkeypatch.setattr(harness_dataset, "run_model", model)
    catalog._path(name).unlink()
    assert jobs.worker(record["id"]) == 0
    final = json.loads((directory / "job.json").read_bytes())
    assert final["score"] == 1 and final["base"] == final["selected"]
    with tarfile.open(directory / "harness.tar.gz") as archive:
        spec = json.load(archive.extractfile("harness-version.json"))
        assert spec["output_contract"] == science_tasks.CONTRACTS[name]
        assert not any("heldout" in member for member in archive.getnames())


@pytest.mark.parametrize(
    ("expected", "response", "passed"),
    [
        ("C2H6O", "H6OC2", True),
        ("Co", "CO", False),
        ("H2O", "It is H2O", False),
        ("H2O", "", False),
        ("A", "AB", False),
        ("B", "b", True),
        ("B", "A", False),
    ],
)
def test_science_grading(expected, response, passed):
    trace = SimpleNamespace()
    grader = science_tasks.grader_for("science_biology" if expected in ("A", "B") else "science_chemistry")
    grader(trace, response, expected)
    assert trace.success is passed and trace.pass_count == int(passed) and trace.num_tests == 1


@pytest.mark.parametrize(
    ("name", "row", "good", "wrong", "invalid"),
    [
        (
            science_tasks.CRYSTAL,
            {"Peak positions": "10,20", "Peak intensities": "60,20", "Ground truth - Crystal system": "cubic"},
            "Cubic",
            "trigonal",
            "cubic or triclinic",
        ),
        (
            science_tasks.REDOX,
            {"Question": "Predict V vs SCE.", "Answer": "-1.21", "threshold": "0.25"},
            "-0.96",
            "-1.461",
            "NaN",
        ),
        (
            science_tasks.DESCRIPTORS,
            {
                "Question": "Predict from SMILES.",
                "Answer_HBD": "1",
                "Answer_HBA": "2",
                "Answer_LogP": "1.525",
                "Answer_MW": "72.314",
            },
            "HBD: 1\nMW: 72.324\nLogP: 1.515\nHBA: 2",
            "HBD: 1\nMW: 72.325\nLogP: 1.525\nHBA: 2",
            "HBD: 1\nMW: 72.314\nLogP: 1.525\nLogP: 1.525\nHBA: 2",
        ),
    ],
)
def test_track_requests_and_scoring(name, row, good, wrong, invalid):
    request, key = science_tasks.question_and_key(name, {**row, "Explanation": "private rationale"}, 1)
    assert "private rationale" not in request and "Ground truth" not in request
    grader = science_tasks.grader_for(name)
    trace = SimpleNamespace()
    grader(trace, good, key["answer"])
    assert trace.success and trace.pass_count == trace.num_tests
    grader(trace, wrong, key["answer"])
    assert not trace.success
    if name == science_tasks.DESCRIPTORS:
        assert trace.pass_count == 3 and trace.evaluation_failures[0]["field"] == "MW"
    grader(trace, invalid, key["answer"])
    assert not trace.success and trace.evaluation_failures[0]["code"] == "invalid_format"
