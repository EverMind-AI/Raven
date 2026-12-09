"""Web workbench methods for creating, observing and trying native CAHO runs."""

import asyncio

from raven.ops import harness_jobs
from raven.rpc.errors import InvalidParamsError
from raven.rpc.models import HarnessListParams, HarnessStartParams, HarnessTryParams


def register_harness_methods(dispatcher):
    async def list_runs(params):
        HarnessListParams.model_validate(params)
        return await asyncio.to_thread(harness_jobs.history)

    async def start(params):
        try:
            request = HarnessStartParams.model_validate(params)
            record = await asyncio.to_thread(harness_jobs.launch, **request.model_dump())
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None
        return {"id": record["id"]}

    async def try_run(params):
        try:
            request = HarnessTryParams.model_validate(params)
            record = await asyncio.to_thread(harness_jobs.launch, trial=request.id)
        except ValueError as exc:
            raise InvalidParamsError(str(exc)) from None
        return {"id": record["id"]}

    dispatcher.register("harness.list", list_runs)
    dispatcher.register("harness.start", start)
    dispatcher.register("harness.try", try_run)
