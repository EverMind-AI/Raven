"""Run the optional model gateway in its own environment with a private parent pipe."""

from __future__ import annotations

import asyncio
import json
import sys

from raven.node import bundle


async def main() -> None:
    import httpx  # noqa: F401 - check the optional component dependencies before reporting readiness

    from raven.providers.model_gateway import ModelGateway
    from raven.providers.model_gateway.outbound import approve_endpoint

    identity = bundle.gateway_identity()
    if sys.argv[1:] == ["--check"]:
        print(json.dumps(identity, sort_keys=True))
        return
    gateway = ModelGateway()
    address = None
    try:
        while command := await asyncio.to_thread(sys.stdin.buffer.readline, 8192):
            if command == b"probe\n":
                reply = identity
            elif command.startswith(b"endpoint "):
                try:
                    async with asyncio.timeout(5):
                        await approve_endpoint(json.loads(command.removeprefix(b"endpoint ")))
                except (OSError, ValueError):
                    reply = {"approved": False}
                else:
                    reply = {"approved": True}
            elif command == b"start\n":
                if address is None:
                    address = await gateway.start()
                reply = {"base_url": address}
            else:
                return
            print(json.dumps(reply), flush=True)
    finally:
        await gateway.close()


if __name__ == "__main__":
    asyncio.run(main())
