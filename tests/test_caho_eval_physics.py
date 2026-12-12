"""Physics option-set scoring and independent development-target screening."""

import hashlib
import json

import pytest

from caho import eval_physics as physics
from caho.types import ExecutionTrace


@pytest.mark.parametrize(
    "answer,passed,codes",
    [
        ("d, b", 4, []),
        ("B", 3, ["missed_options"]),
        ("BCD", 3, ["extra_options"]),
        ("A", 1, ["missed_options", "extra_options"]),
        ("I choose B", 0, ["invalid_format"]),
    ],
)
def test_exact_option_set(answer, passed, codes):
    trace = ExecutionTrace("P001", "v", "sha", False, False, 1.0, 1.0)
    physics.grade(trace, answer, set("BD"))
    assert trace.success == (passed == 4)
    assert trace.pass_count == passed and trace.num_tests == 4
    assert trace.partial_loss == 1 - passed / 4
    assert [entry["code"] for entry in trace.evaluation_failures] == codes


def test_screen_uses_fresh_paired_calls_and_excludes_infrastructure(tmp_path, monkeypatch):
    parent, child = "manual instructions", "candidate instructions"
    protocol = dict(
        weak="fixture",
        manual=parent,
        source_revision="rev",
        source_sha256="sha",
        split_row_numbers={"development": [1], "heldout": [2]},
        output_contract="Return letters.",
    )
    inputs = {
        "protocol.json": protocol,
        "development-questions.json": [{"id": "P001", "question": "Test?", "options": {s: s for s in "ABCD"}}],
        "development-scoring-key.json": {"P001": {"gold": "BD"}},
        "answers/development/manual/P001.json": dict(
            id="P001", response="B", instructions_sha256=hashlib.sha256(parent.encode()).hexdigest()
        ),
    }
    for name, value in inputs.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))
    calls = []

    async def model(name, instructions, request, reader):
        assert name == "fixture" and not reader.files and "BD" not in request
        calls.append(instructions)
        if calls.count(instructions) == 1 and instructions == child:
            raise TimeoutError
        return "BD" if instructions == child else "B"

    monkeypatch.setattr(physics.harness_dataset, "run_model", model)
    with pytest.raises(ValueError, match="development split"):
        physics.screen(tmp_path, "P002", "manual", child, tmp_path / "forbidden")
    assert not calls
    out = tmp_path / "result"
    result = physics.screen(tmp_path, "P001", "manual", child, out)
    assert result["outcome"] == "improves"
    assert (result["attempted_pairs"], result["valid_pairs"], result["infra_pairs"]) == (4, 3, 1)
    assert calls.count(parent) == calls.count(child) == 4
    assert json.loads((out / "result.json").read_text()) == result
    with pytest.raises(FileExistsError):
        physics.screen(tmp_path, "P001", "manual", child, out)


def physics_job(tmp_path, monkeypatch, *, max_rounds=2):
    from raven.config.loader import load_config
    from raven.ops import harness_jobs as jobs

    monkeypatch.setenv("RAVEN_HOME", str(tmp_path))
    monkeypatch.setenv("RAVEN_HARNESS_RUNS", str(tmp_path / "runs"))
    uploads = tmp_path / "ws/uploads"
    uploads.mkdir(parents=True)
    jobs.write(
        tmp_path / "config.json",
        {
            "agents": {"defaults": {"workspace": str(uploads.parent)}},
            "providers": {
                "custom": {
                    "apiBase": "http://localhost:1/v1",
                    "apiKey": "fixture",
                    "models": ["editor", "solver"],
                    "protocol": "chat",
                }
            },
        },
    )
    table = "Question,Option_A,Option_B,Option_C,Option_D,Answer\n" + "\n".join(
        f"{q},first,second,third,fourth,BD" for q in ["One", "Two", "Three", "Four", "Hidden"]
    )
    (uploads / "questions.csv").write_text(table)
    jobs.write(
        uploads / "protocol.json",
        {
            "baseline": "original",
            "output_contract": "Return letters.",
            "source_sha256": hashlib.sha256(table.encode()).hexdigest(),
            "split_row_numbers": {"development": [1, 2, 3, 4], "heldout": [5]},
        },
    )
    assert load_config().workspace_path == uploads.parent
    with monkeypatch.context() as patch:
        patch.setattr(jobs.subprocess, "Popen", lambda *args, **kwargs: None)
        record = jobs.launch(
            mode="standard",
            physics_mcq=True,
            goal="Solve the questions",
            max_rounds=max_rounds,
            strong_model="custom/editor",
            weak_model="custom/solver",
            files=["uploads/questions.csv", "uploads/protocol.json"],
        )
    return jobs.lookup(record["id"]), record


@pytest.mark.parametrize("promote", [True, False])
def test_physics_workbench_runs_shared_gates_and_packages_selected_prompt(tmp_path, monkeypatch, promote):
    import tarfile

    from raven.ops import harness_jobs as jobs
    from raven.ops import harness_rounds as rounds

    directory, record = physics_job(tmp_path, monkeypatch)
    edits, hidden = [], []
    assert record["train"] == ["P001", "P002", "P003", "P004"] and record["dev"] == ["P005"]
    assert not (directory / "inputs").exists()

    async def model(role, instructions, request, reader, **_):
        assert reader.files == {} and "gold" not in request
        if role == "custom/editor":
            assert "Hidden" not in request
            data = json.loads(request)
            edits.append(data["parent"])
            return "repair" + str(len(edits))
        question = request.splitlines()[0]
        if question == "Hidden":
            assert promote and instructions == "repair2"
            assert (directory / "graded/round_02/attempt_01/outcome.json").is_file()
            hidden.append(instructions)
        assert request.endswith("Return letters.")
        correct = question in {"One", "Four"} or (
            promote and instructions != "original" and (question == "Two" or instructions == "repair2")
        )
        return "BD" if correct else "B"

    monkeypatch.setattr(physics.harness_dataset, "run_model", model)
    assert jobs.worker(record["id"]) == 0, rounds.load(directory / "job.json")
    final = rounds.load(directory / "job.json")
    snapshots = [rounds.load(path) for path in rounds.checkpoints(directory)]
    if promote:
        assert edits == ["original", "repair1"] and hidden == ["repair2"] * 3
        assert [s["report"]["outcome"] for s in snapshots] == ["accepted", "accepted"]
        assert final["baseline"] == 0.5 and final["score"] == final["heldout"] == 1
        first, last = [rounds.load(directory / f"graded/round_{n:02}/attempt_01/decision.json") for n in (1, 2)]
        assert first["l1_results"][0]["clean_anchors_checked"] == 2
        assert first["k_val"] == 1 and last["k_val"] == 3
        assert last["infra_report"]["valid_paired_clean_trials"] == 12
        assert last["chosen_commit_sha"] == final["selected"]
    else:
        assert edits == ["original"] * 3 and not hidden
        assert len(snapshots) == 1 and snapshots[0]["report"]["outcome"] == "retained"
        assert final["base"] == final["selected"] and final["score"] == 0.5 and "heldout" not in final
        last = rounds.load(directory / "graded/round_01/attempt_03/decision.json")
        assert last["l1_results"][0]["stage"] == "l1_pass_inconclusive" and not last["l2b_results"][0]["passed"]
    with tarfile.open(directory / "harness.tar.gz") as tar:
        manifest = json.load(tar.extractfile("harness-version.json"))
        assert manifest["instructions"] == ("repair2" if promote else "original")
        assert manifest["output_contract"] == "Return letters."
        assert set(tar.getnames()) == {"harness-version.json", "subagent.json", "run.py"}
    assert jobs.worker(record["id"]) == 0
    assert len(edits) == (2 if promote else 3)
    assert len(hidden) == (3 if promote else 0)


def test_physics_split_requires_pinned_bytes_and_disjoint_questions(tmp_path, monkeypatch):
    from caho.physics_workbench import prepare

    directory, _ = physics_job(tmp_path, monkeypatch)
    uploads = tmp_path / "ws/uploads"
    protocol = json.loads((uploads / "protocol.json").read_bytes())
    protocol["split_row_numbers"]["heldout"] = [1]
    (uploads / "protocol.json").write_text(json.dumps(protocol))
    with pytest.raises(ValueError, match="disjoint"):
        prepare(directory, uploads)
    (uploads / "questions.csv").write_text("other")
    with pytest.raises(ValueError, match="digest"):
        prepare(directory, uploads)


def test_resume_after_heldout_interruption_reuses_decision_and_keeps_fork_seed(tmp_path, monkeypatch):
    from raven.ops import harness_jobs as jobs
    from raven.ops import harness_rounds as rounds

    directory, record = physics_job(tmp_path, monkeypatch, max_rounds=1)
    edits = []
    interrupt = True

    async def model(role, instructions, request, reader, **kwargs):
        if role == "custom/editor":
            edits.append(json.loads(request)["parent"])
            return "improved"
        if request.startswith("Hidden") and interrupt:
            raise ValueError("interrupt held-out measurement")
        return "BD" if instructions == "improved" or request.startswith("One") else "A"

    monkeypatch.setattr(physics.harness_dataset, "run_model", model)
    assert jobs.worker(record["id"]) == 1
    assert not rounds.checkpoints(directory)
    outcome = rounds.load(directory / "graded/round_01/attempt_01/outcome.json")
    assert outcome["report"]["outcome"] == "accepted"
    interrupt = False
    assert jobs.worker(record["id"]) == 0
    assert edits == ["original"]
    with monkeypatch.context() as patch:
        patch.setattr(jobs.subprocess, "Popen", lambda *args, **kwargs: None)
        child = jobs.launch(parent=record["id"], start_round=1, max_rounds=1)
    assert child["physics_mcq"]
    fork = jobs.lookup(child["id"])
    assert rounds.load(fork / "seed.json")["instructions"] == "improved"
    assert jobs.worker(child["id"]) == 0
    assert edits == ["original"]
    final = rounds.load(fork / "job.json")
    assert final["base"] == final["selected"] == hashlib.sha256(b"improved").hexdigest()
    assert rounds.load(rounds.checkpoints(fork)[0])["report"]["outcome"] == "no_target"
