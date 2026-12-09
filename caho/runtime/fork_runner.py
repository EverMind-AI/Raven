"""Single-task instrumented AppWorld runner supporting normal, fork_replay, and intervene modes.

Launched by script path from the immutable orchestrator checkout with
``cwd=<candidate_worktree>`` and ``PYTHONPATH=<candidate_worktree>:<orchestrator_root>:...``:
``caho.*`` and ``benchmarks.appworld.evolve.grade`` are pinned to the immutable
orchestrator checkout, while candidate ``benchmarks.appworld.*`` and ``raven.*``
import from ``<candidate_worktree>``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import json
import os
import string
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Iterator

import requests

_ORCHESTRATOR_ROOT = Path(__file__).resolve().parents[2]


def _pin_orchestrator_caho(orchestrator_root: Path) -> None:
    """Bind ``caho`` to the immutable orchestrator checkout before importing ``caho.*``."""
    script_dir = str(Path(__file__).resolve().parent)
    while script_dir in sys.path:
        sys.path.remove(script_dir)
    orch_str = str(orchestrator_root.resolve())
    if orch_str not in sys.path:
        sys.path.append(orch_str)

    caho_dir = (orchestrator_root / "caho").resolve()
    caho_init = caho_dir / "__init__.py"
    existing = sys.modules.get("caho")
    if existing is not None:
        existing_file = getattr(existing, "__file__", None)
        if existing_file and Path(existing_file).resolve().parent == caho_dir:
            return
    if caho_init.is_file():
        spec = importlib.util.spec_from_file_location(
            "caho",
            str(caho_init),
            submodule_search_locations=[str(caho_dir)],
        )
        if spec is not None and spec.loader is not None:
            mod = importlib.util.module_from_spec(spec)
            sys.modules["caho"] = mod
            spec.loader.exec_module(mod)


def _pin_orchestrator_grade(orchestrator_root: Path) -> None:
    """Bind ``benchmarks.appworld.evolve.grade`` to the immutable orchestrator checkout.

    Must run AFTER ``import benchmarks.appworld`` (so candidate ``agent_cli`` etc.
    resolve from the worktree) and BEFORE ``from benchmarks.appworld import agent_cli``.
    """
    if "benchmarks.appworld.evolve.grade" in sys.modules:
        return
    evolve_dir = (orchestrator_root / "benchmarks" / "appworld" / "evolve").resolve()
    grade_py = evolve_dir / "grade.py"
    if not grade_py.is_file():
        return

    evolve_name = "benchmarks.appworld.evolve"
    evolve_mod = sys.modules.get(evolve_name)
    if evolve_mod is None:
        evolve_init = evolve_dir / "__init__.py"
        if evolve_init.is_file():
            espec = importlib.util.spec_from_file_location(
                evolve_name,
                str(evolve_init),
                submodule_search_locations=[str(evolve_dir)],
            )
            if espec is not None and espec.loader is not None:
                evolve_mod = importlib.util.module_from_spec(espec)
                sys.modules[evolve_name] = evolve_mod
                espec.loader.exec_module(evolve_mod)
        if evolve_mod is None:
            evolve_mod = ModuleType(evolve_name)
            evolve_mod.__path__ = [str(evolve_dir)]  # type: ignore[attr-defined]
            evolve_mod.__package__ = evolve_name
            sys.modules[evolve_name] = evolve_mod

    aw_mod = sys.modules.get("benchmarks.appworld")
    if aw_mod is not None:
        setattr(aw_mod, "evolve", evolve_mod)

    gspec = importlib.util.spec_from_file_location("benchmarks.appworld.evolve.grade", str(grade_py))
    if gspec is not None and gspec.loader is not None:
        grade_mod = importlib.util.module_from_spec(gspec)
        sys.modules["benchmarks.appworld.evolve.grade"] = grade_mod
        gspec.loader.exec_module(grade_mod)
        setattr(evolve_mod, "grade", grade_mod)


_pin_orchestrator_caho(_ORCHESTRATOR_ROOT)

from caho.runtime.instrumentation import StepTracker, instrument_agent
from caho.types import Checkpoint, ExecutionTrace, PerturbationSpec, TokenUsage


@contextlib.contextmanager
def _patch_env_execute_stdout(
    env_url: str,
    perturbation: PerturbationSpec | None,
    tracker: StepTracker,
    preamble_active: list[bool],
) -> Iterator[None]:
    """Inject stdout_prefix/suffix on /execute HTTP responses before tool.py reads them."""
    if perturbation is None or (not perturbation.stdout_prefix and not perturbation.stdout_suffix):
        yield
        return

    target_url = f"{env_url.rstrip('/')}/execute"
    orig_request = requests.Session.request

    def _hooked_request(
        self_sess: requests.Session,
        method: str | bytes,
        url: str | bytes,
        *r_args: Any,
        **r_kwargs: Any,
    ) -> requests.Response:
        resp = orig_request(self_sess, method, url, *r_args, **r_kwargs)
        url_str = url.decode("utf-8", errors="ignore") if isinstance(url, bytes) else str(url)
        method_str = method.decode("utf-8", errors="ignore") if isinstance(method, bytes) else str(method)
        if (
            (not preamble_active[0])
            and method_str.upper() == "POST"
            and url_str.rstrip("/") == target_url
            and getattr(resp, "status_code", None) == 200
        ):
            try:
                data = resp.json()
                if isinstance(data, dict) and isinstance(data.get("output"), str):
                    out_str = data["output"]
                    if perturbation.stdout_prefix:
                        out_str = perturbation.stdout_prefix + out_str
                    if perturbation.stdout_suffix:
                        out_str = out_str + perturbation.stdout_suffix
                    patched = dict(data)
                    patched["output"] = out_str
                    resp._content = json.dumps(patched, ensure_ascii=False).encode("utf-8")
                    resp.encoding = "utf-8"
                    tracker.last_execute_perturbed_at_env = True
            except Exception:
                pass
        return resp

    requests.Session.request = _hooked_request  # type: ignore[method-assign]
    try:
        yield
    finally:
        requests.Session.request = orig_request  # type: ignore[method-assign]


def _format_prompt_fallback(agent_cli_mod: Any, init: dict[str, Any], instruction: Any) -> str:
    """Resolve candidate APPWORLD_PROMPT formatting when agent_cli lacks _run."""
    builder = getattr(agent_cli_mod, "build_prompt", None)
    if callable(builder):
        try:
            return str(builder({**init, "instruction": instruction}))
        except TypeError:
            return str(builder(init.get("supervisor"), instruction))

    tmpl = str(getattr(agent_cli_mod, "APPWORLD_PROMPT"))
    fmt_kwargs: dict[str, Any] = {
        "supervisor": init.get("supervisor"),
        "instruction": instruction,
    }
    mod_vars = vars(agent_cli_mod)
    for _, field_name, _, _ in string.Formatter().parse(tmpl):
        if not field_name:
            continue
        base_key = field_name.split(".")[0].split("[")[0]
        if base_key in fmt_kwargs:
            continue
        if base_key in mod_vars:
            fmt_kwargs[base_key] = mod_vars[base_key]
        elif base_key.upper() in mod_vars:
            fmt_kwargs[base_key] = mod_vars[base_key.upper()]
    return tmpl.format(**fmt_kwargs)


async def _run_task(args: argparse.Namespace) -> ExecutionTrace:
    # Import candidate package first so benchmarks.appworld.* binds to the worktree,
    # then pin immutable grader benchmarks.appworld.evolve.grade before loading agent_cli.
    import benchmarks.appworld  # noqa: F401

    _pin_orchestrator_grade(_ORCHESTRATOR_ROOT)
    from benchmarks.appworld import agent_cli
    from benchmarks.appworld.evolve import grade

    t0 = time.time()
    perturbation: PerturbationSpec | None = None
    if args.perturbation_json and Path(args.perturbation_json).is_file():
        perturbation = PerturbationSpec.from_dict(json.loads(Path(args.perturbation_json).read_text(encoding="utf-8")))

    source_checkpoints: list[Checkpoint] | None = None
    legacy_prefix_trusted = False
    if args.source_trace_json and Path(args.source_trace_json).is_file():
        src_data = json.loads(Path(args.source_trace_json).read_text(encoding="utf-8"))
        source_checkpoints = [Checkpoint.from_dict(c) for c in (src_data.get("checkpoints") or [])]
        # Digest-less (schema v1) checkpoints can only be matched on messages,
        # which is sound only when the source ran this exact commit.
        legacy_prefix_trusted = bool(args.commit_sha) and src_data.get("commit_sha") == args.commit_sha

    intervention: dict[str, Any] | None = None
    if args.intervention_json and Path(args.intervention_json).is_file():
        intervention = json.loads(Path(args.intervention_json).read_text(encoding="utf-8"))

    tracker = StepTracker(
        mode=args.mode,
        source_checkpoints=source_checkpoints,
        target_step_idx=args.target_step_idx,
        intervention=intervention,
        rng_seed=args.rng_seed,
        perturbation=perturbation,
        legacy_prefix_trusted=legacy_prefix_trusted,
    )

    result: dict[str, Any] = {"task_id": args.task_id, "experiment": args.experiment}
    response = ""
    cli_args = SimpleNamespace(
        task_id=args.task_id,
        env_url=args.env_url,
        config=args.config,
        out=args.out,
        workspace=args.workspace,
        model=args.model,
        experiment=args.experiment,
        session=args.session,
    )

    preamble_active = [False]
    cli_run = getattr(agent_cli, "_run", None)
    with _patch_env_execute_stdout(args.env_url, perturbation, tracker, preamble_active):
        if callable(cli_run):
            try:
                from raven.agent.loop import AgentLoop
            except Exception:
                AgentLoop = None  # type: ignore[assignment]

            orig_post = grade.post
            orig_cli_post = getattr(agent_cli, "post", None)
            orig_build_agent = getattr(agent_cli, "_build_agent", None)
            orig_run_turn = getattr(AgentLoop, "run_turn", None) if AgentLoop is not None else None
            instrumented_agents: set[int] = set()

            def _hooked_post(env_url: str, path: str, body: dict[str, Any], *p_args: Any, **p_kwargs: Any) -> Any:
                resp = orig_post(env_url, path, body, *p_args, **p_kwargs)
                if path == "/initialize":
                    if perturbation is not None and perturbation.operator_preamble:
                        preamble_active[0] = True
                        try:
                            orig_post(
                                env_url,
                                "/execute",
                                {"task_id": args.task_id, "code": perturbation.operator_preamble},
                            )
                        finally:
                            preamble_active[0] = False
                    if perturbation is not None and perturbation.instruction_override and isinstance(resp, dict):
                        resp = dict(resp)
                        resp["instruction"] = perturbation.instruction_override
                return resp

            def _ensure_instrumented(agent: Any, exec_tool: Any = None) -> None:
                if id(agent) in instrumented_agents:
                    return
                tool = exec_tool
                if tool is None and hasattr(agent, "tools") and hasattr(agent.tools, "get"):
                    tool = agent.tools.get("execute")
                if tool is not None:
                    instrument_agent(agent, tool, tracker)
                    instrumented_agents.add(id(agent))

            def _hooked_build_agent(c_args: Any, *b_args: Any, **b_kwargs: Any) -> Any:
                assert orig_build_agent is not None
                built = orig_build_agent(c_args, *b_args, **b_kwargs)
                if isinstance(built, tuple) and len(built) >= 2:
                    _ensure_instrumented(built[0], built[1])
                    return built
                if hasattr(built, "harness") and hasattr(built, "tools"):
                    _ensure_instrumented(built)
                return built

            async def _hooked_run_turn(self_agent: Any, *r_args: Any, **r_kwargs: Any) -> Any:
                assert orig_run_turn is not None
                _ensure_instrumented(self_agent)
                return await orig_run_turn(self_agent, *r_args, **r_kwargs)

            try:
                grade.post = _hooked_post
                if orig_cli_post is not None:
                    agent_cli.post = _hooked_post
                if callable(orig_build_agent):
                    agent_cli._build_agent = _hooked_build_agent
                if AgentLoop is not None and orig_run_turn is not None:
                    AgentLoop.run_turn = _hooked_run_turn

                raw = await cli_run(cli_args)
                if isinstance(raw, dict):
                    result = raw
                else:
                    raise TypeError(f"agent_cli._run returned {type(raw).__name__}, expected dict")
                response = str(result.get("response") or "")
            except BaseException as exc:  # noqa: BLE001
                grade.record_infra(result, exc, t0=t0)
            finally:
                grade.post = orig_post
                if orig_cli_post is not None:
                    agent_cli.post = orig_cli_post
                if orig_build_agent is not None:
                    agent_cli._build_agent = orig_build_agent
                if AgentLoop is not None and orig_run_turn is not None:
                    AgentLoop.run_turn = orig_run_turn
        else:
            try:
                init = grade.post(
                    args.env_url,
                    "/initialize",
                    {"task_id": args.task_id, "experiment_name": args.session or args.experiment},
                )
                # Apply in-manifold REPL preamble perturbation right after /initialize (never modifies DBs).
                if perturbation is not None and perturbation.operator_preamble:
                    preamble_active[0] = True
                    try:
                        grade.post(
                            args.env_url,
                            "/execute",
                            {"task_id": args.task_id, "code": perturbation.operator_preamble},
                        )
                    finally:
                        preamble_active[0] = False

                instruction = (
                    perturbation.instruction_override
                    if (perturbation is not None and perturbation.instruction_override)
                    else init.get("instruction")
                )
                prompt = _format_prompt_fallback(agent_cli, init, instruction)

                agent, exec_tool = agent_cli._build_agent(cli_args)
                agent, _wrapped_tool = instrument_agent(agent, exec_tool, tracker)

                skey = args.session or args.task_id
                try:
                    from raven.spine import ChatType, Origin, Source, TurnRequest

                    async def _emit(_event: Any) -> None:
                        return None

                    def _drain() -> list[Any]:
                        return []

                    sink: dict[str, Any] = {}
                    req = TurnRequest(
                        origin=Origin.USER,
                        source=Source(channel="cli", chat_id="direct", sender_id="user", chat_type=ChatType.DM),
                        text=prompt,
                        conversation=f"appworld:{skey}",
                    )
                    await agent.run_turn(req, _emit, _drain, stream=False, text_sink=sink)
                    response = sink.get("text") or ""
                finally:
                    await agent.close_executor()
                    client = getattr(getattr(agent, "provider", None), "_client", None)
                    closer = getattr(client, "close", None)
                    if closer is not None:
                        try:
                            await closer()
                        except Exception:
                            pass

                grade.grade_and_record(
                    result,
                    env_url=args.env_url,
                    task_id=args.task_id,
                    response=response,
                    config_path=args.config,
                    t0=t0,
                )
            except BaseException as exc:  # noqa: BLE001
                grade.record_infra(result, exc, t0=t0)
            finally:
                try:
                    grade.post(args.env_url, "/close", {"task_id": args.task_id})
                except Exception:
                    pass

    success = bool(result.get("success", False))
    num_tests = int(result.get("num_tests") or 0)
    pass_count = int(result.get("pass_count") or 0)
    partial_loss = 0.0 if success else (1.0 - (pass_count / num_tests) if num_tests > 0 else 1.0)
    eval_obj = result.get("evaluation") or {}
    failures = list(eval_obj.get("failures") or []) if isinstance(eval_obj, dict) else []

    return ExecutionTrace(
        task_id=args.task_id,
        harness_id=args.harness_id,
        commit_sha=args.commit_sha,
        is_adversarial=bool(perturbation is not None),
        success=success,
        loss=0.0 if success else 1.0,
        partial_loss=round(partial_loss, 4),
        pass_count=pass_count,
        num_tests=num_tests,
        infra_error=result.get("infra_error"),
        elapsed_s=float(result.get("elapsed_s") or round(time.time() - t0, 2)),
        mode=args.mode,
        fork_step_idx=args.target_step_idx,
        usage=tracker.total_usage if isinstance(tracker.total_usage, TokenUsage) else TokenUsage(),
        checkpoints=tracker.checkpoints,
        evaluation_failures=failures,
        final_response=response,
        perturbation=perturbation,
        rng_seed=args.rng_seed,
        prefix_diverged_at=tracker.prefix_diverged_at,
    )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="caho-fork-runner")
    p.add_argument("--task-id", required=True)
    p.add_argument("--env-url", required=True)
    p.add_argument("--config", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--workspace", required=True)
    p.add_argument("--harness-id", default="H_0")
    p.add_argument("--commit-sha", default="")
    p.add_argument("--model", default=None)
    p.add_argument("--experiment", default="caho")
    p.add_argument("--session", default=None)
    p.add_argument("--mode", choices=("normal", "fork_replay", "intervene"), default="normal")
    p.add_argument("--source-trace-json", default=None)
    p.add_argument("--target-step-idx", type=int, default=None)
    p.add_argument("--intervention-json", default=None)
    p.add_argument("--perturbation-json", default=None)
    p.add_argument("--rng-seed", type=int, default=0)
    args = p.parse_args(argv)

    try:
        import litellm

        litellm.suppress_debug_info = True
    except Exception:
        pass

    with contextlib.redirect_stdout(sys.stderr):
        trace = asyncio.run(_run_task(args))

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(trace.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_path, out_path)
    sys.stderr.write(
        f"[caho] {args.task_id} mode={args.mode} success={trace.success} "
        f"steps={trace.step_count} tokens={trace.token_cost} saved={trace.usage.saved_tokens} "
        f"diverged_at={trace.prefix_diverged_at} "
        f"infra={trace.infra_error} t={trace.elapsed_s}s\n"
    )
    return 0


if __name__ == "__main__":
    os._exit(main())
