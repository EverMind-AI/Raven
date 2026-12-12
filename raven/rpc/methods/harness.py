"""Web workbench methods for creating, observing and trying native CAHO runs."""

import asyncio

from loguru import logger

from raven.ops import harness_catalog, harness_coach, harness_control, harness_jobs, harness_rounds
from raven.rpc.errors import InvalidParamsError
from raven.rpc.models import (
    HarnessCoachSendParams,
    HarnessControlParams,
    HarnessDatasetParams,
    HarnessForkParams,
    HarnessInspectResult,
    HarnessListParams,
    HarnessStartParams,
    HarnessTryParams,
)


def register_harness_methods(dispatcher, *, agent_loop_factory=None):
    def session_manager():
        from raven.config.loader import load_config
        from raven.session.resolve import manager_for

        return manager_for(agent_loop_factory() if agent_loop_factory else None, load_config())

    async def open_chat(params):
        from raven.ops.harness_chat import open_chat as bind_chat

        try:
            request = HarnessTryParams.model_validate(params)
            return bind_chat(session_manager(), request.id)
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None

    def launch_with_chat(manager, **params):
        from raven.ops.harness_chat import open_chat as bind_chat

        # Keep both operations in the same worker thread. A dropped WebSocket
        # cancels the awaiting request, but a run already launched needs its chat.
        record = harness_jobs.launch(**params)
        result = {"id": record["id"]}
        try:
            result["chat"] = bind_chat(manager, record["id"])
        except Exception:
            # The job is already running. Return its ID so chat.open can retry.
            logger.exception("Could not initialize the Coach session for run {}", record["id"])
        return result

    async def download_dataset(params):
        try:
            request = HarnessDatasetParams.model_validate(params)
            return await asyncio.to_thread(harness_catalog.download, request.id)
        except (ValueError, OSError) as exc:
            raise InvalidParamsError(str(exc)) from None

    async def list_runs(params):
        HarnessListParams.model_validate(params)
        return await asyncio.to_thread(harness_jobs.history)

    async def start(params):
        try:
            request = HarnessStartParams.model_validate(params)
            return await asyncio.to_thread(launch_with_chat, session_manager(), **request.model_dump())
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None

    async def install(params):
        import tarfile

        from raven.ops import harness_install
        from raven.rpc.methods.subagents import hot_apply_agents

        try:
            request = HarnessTryParams.model_validate(params)
            row = await asyncio.to_thread(harness_install.prepare, request.id)
            harness_install.register(row)
            hot_apply_agents(agent_loop_factory)
        except (OSError, ValueError, tarfile.TarError) as exc:
            raise InvalidParamsError(str(exc)) from None
        return {"name": row["name"]}

    async def try_run(params):
        try:
            request = HarnessTryParams.model_validate(params)
            record = await asyncio.to_thread(harness_jobs.launch, trial=request.id)
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None
        return {"id": record["id"]}

    async def coach_read(params):
        try:
            request = HarnessTryParams.model_validate(params)
            return await asyncio.to_thread(harness_coach.read, request.id)
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None

    async def coach_send(params):
        try:
            request = HarnessCoachSendParams.model_validate(params)
            return await harness_coach.send(
                request.id, request.kind, request.text, request.request_id, expected_round=request.expected_round
            )
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None

    def inspect_run(id):
        directory = harness_jobs.lookup(id)
        from raven.ops.harness_samples import history

        evidence = harness_rounds.inspect(directory, harness_jobs.status(directory))
        evidence["samples"] = history(directory)
        return HarnessInspectResult.model_validate(evidence).model_dump(exclude_none=True)

    async def inspect(params):
        try:
            request = HarnessTryParams.model_validate(params)
            result = await asyncio.to_thread(inspect_run, request.id)
            if result["rounds"] and agent_loop_factory:
                from raven.ops.harness_chat import PREFIX, sync_reports

                manager = agent_loop_factory().sessions
                session = manager.peek(PREFIX + request.id)
                if session is not None:
                    sync_reports(manager, session, result["rounds"])
            return result
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None

    async def control(params):
        try:
            request = HarnessControlParams.model_validate(params)
            if request.action == "resume":
                await asyncio.to_thread(harness_jobs.launch, resume=request.id)
            else:
                await asyncio.to_thread(harness_control.request, request.id, request.action)
            return {"id": request.id}
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None

    async def fork(params):
        try:
            request = HarnessForkParams.model_validate(params)
            return await asyncio.to_thread(
                launch_with_chat,
                session_manager(),
                parent=request.id,
                start_round=request.round_index,
                max_rounds=request.max_rounds,
                optimization_goal=request.optimization_goal,
            )
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None

    async def sample(params):
        from raven.ops import harness_samples
        from raven.rpc.models import HarnessSampleParams

        try:
            request = HarnessSampleParams.model_validate(params)
            return await asyncio.to_thread(harness_samples.start, **request.model_dump())
        except (ValueError, OSError) as exc:
            raise InvalidParamsError(str(exc)) from None

    async def preview(params):
        from raven.rpc.models import HarnessGoalPreviewParams

        try:
            request = HarnessGoalPreviewParams.model_validate(params)
            return await harness_coach.preview_goal(**request.model_dump())
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None

    dispatcher.register("harness.goal.preview", preview)
    dispatcher.register("harness.sample.start", sample)
    dispatcher.register("harness.run.inspect", inspect)
    dispatcher.register("harness.run.control", control)
    dispatcher.register("harness.run.fork", fork)
    dispatcher.register("harness.chat.open", open_chat)
    dispatcher.register("harness.coach.read", coach_read)
    dispatcher.register("harness.coach.send", coach_send)
    dispatcher.register("harness.dataset.download", download_dataset)
    dispatcher.register("harness.list", list_runs)
    dispatcher.register("harness.start", start)
    dispatcher.register("harness.try", try_run)
    dispatcher.register("harness.install", install)
