"""Run one Raven turn and score the workbook in a separate offline container."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from benchmarks.appworld.agent_cli import _build_agent, _format_available_skills
from benchmarks.appworld.evolve.grade import endpoint_dead, is_llm_transport_error
from caho.runtime.evaluator import _write_trace
from caho.runtime.instrumentation import StepTracker, instrument_agent
from caho.runtime.spreadsheet.container import WorkbookWorker, WorkerError
from caho.types import ExecutionTrace, PerturbationSpec
from raven.contracts.tool import Tool
from raven.spine import ChatType, Origin, Source, TurnRequest


class WorkbookExecuteTool(Tool):
    def __init__(self, worker, process, description, perturbation):
        self.worker = worker
        self.process = process
        self._description = description
        self.perturbation = perturbation
        self.tracker = None
        self.error = None
        self.lock = asyncio.Lock()

    @property
    def name(self):
        return "execute"

    @property
    def description(self):
        return self._description

    @property
    def parameters(self):
        return {
            "type": "object",
            "properties": {"code": {"type": "string", "description": "Python code to execute."}},
            "required": ["code"],
        }

    async def execute(self, code: str):
        perturbation = self.perturbation
        async with self.lock:
            if self.error is not None:
                raise self.error
            try:
                result = await asyncio.to_thread(
                    self.worker.request,
                    self.process,
                    {
                        "code": code,
                        "prefix": (perturbation.stdout_prefix or "") if perturbation else "",
                        "suffix": (perturbation.stdout_suffix or "") if perturbation else "",
                    },
                    45,
                )
            except WorkerError as error:
                self.error = WorkerError(f"workbook execute: {error}")
                raise self.error from error
        self.tracker.last_execute_perturbed_at_env = True
        return result["output"]


async def _turn(request, tool, tracker):
    rendered = request["prompt"]
    instructions = request["instruction"]
    if tool.perturbation and tool.perturbation.instruction_override:
        instructions = tool.perturbation.instruction_override
    args = SimpleNamespace(
        config=request["config"],
        workspace=request["workspace"],
        model=None,
    )
    agent, _ = _build_agent(args, skills_dir=Path(request["skills"]), execute_tool=tool)
    instrument_agent(agent, tool, tracker)
    menu = _format_available_skills(agent)
    sink = {}

    async def emit(_):
        return None

    try:
        await agent.run_turn(
            TurnRequest(
                origin=Origin.USER,
                source=Source(channel="cli", chat_id="direct", sender_id="user", chat_type=ChatType.DM),
                text=f"{rendered}\n\nTask\n{instructions}\n{menu}",
                conversation=f"spreadsheet:{request['session']}",
            ),
            emit,
            list,
            stream=False,
            text_sink=sink,
        )
    finally:
        await agent.close_executor()
        client = getattr(agent.provider, "_client", None)
        closer = getattr(client, "close", None)
        if closer:
            await closer()
        agent.context.skills.stop_file_watcher()
    return str(sink.get("text") or "")


def run(request):
    perturbation = PerturbationSpec.from_dict(request["perturbation"])
    tracker = StepTracker(
        mode=request["mode"],
        target_step_idx=request["fork_step_idx"],
        source_checkpoints=request["checkpoints"],
        intervention=request["intervention"],
        perturbation=perturbation,
        rng_seed=request["rng_seed"],
    )
    trace = ExecutionTrace(
        task_id=request["task_id"],
        harness_id=request["harness_id"],
        commit_sha=request["commit_sha"],
        is_adversarial=perturbation is not None,
        success=False,
        loss=1.0,
        partial_loss=1.0,
        mode=request["mode"],
        fork_step_idx=request["fork_step_idx"],
        rng_seed=request["rng_seed"],
        perturbation=perturbation,
        activation_source=request["activation_source"],
    )
    start = time.monotonic()
    try:
        if perturbation and perturbation.operator_preamble:
            raise ValueError("workbook perturbations must preserve the input file")
        worker = WorkbookWorker(request["image"])
        with worker.start("execute", request["worker"] + "-execute") as process:
            worker.request(
                process,
                {
                    "workbook": request["initial"],
                    "harness": request["execute"],
                },
            )
            tool = WorkbookExecuteTool(
                worker,
                process,
                request["description"],
                perturbation,
            )
            tool.tracker = tracker
            trace.final_response = asyncio.run(_turn(request, tool, tracker))
            if tool.error is not None:
                raise tool.error
            if is_llm_transport_error(trace.final_response) or (
                not trace.final_response.strip() and endpoint_dead(request["config"])
            ):
                raise WorkerError("subject model transport error")
            result = worker.request(process, {"finish": True})
        trace.activation_labels = result.get("activations", [])
        trace.activated = request["activation_source"] in trace.activation_labels
        if output := result.get("workbook"):
            report = worker.score(
                workbook=output,
                reference=request["golden"],
                metric=request["metric"],
                answer_range=request["answer_range"],
                sheet=request["answer_sheet"],
                worker_name=request["worker"],
            )
            trace.pass_count = int(report["passed"])
            trace.num_tests = int(report["total"])
            trace.success = trace.num_tests > 0 and trace.pass_count == trace.num_tests
            trace.loss = float(not trace.success)
            trace.partial_loss = 1 - trace.pass_count / trace.num_tests
            trace.evaluation_failures = report["failures"]
        else:
            trace.evaluation_failures = [{"requirement": "Submit output.xlsx"}]
    except Exception as error:
        trace.infra_error = str(error) if isinstance(error, WorkerError) else type(error).__name__
    trace.checkpoints = tracker.checkpoints
    trace.usage = tracker.total_usage
    trace.prefix_diverged_at = tracker.prefix_diverged_at
    trace.elapsed_s = time.monotonic() - start
    return trace


def main():
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    from caho.types import Checkpoint

    request["checkpoints"] = [Checkpoint.from_dict(row) for row in request["checkpoints"]]
    _write_trace(Path(request["out"]), run(request))


if __name__ == "__main__":
    main()
