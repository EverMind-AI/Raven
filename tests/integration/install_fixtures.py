"""Drive installation-owned mirror workers without changing the production Connect helpers."""

import hashlib
import re
import shutil
import time

from raven.agent.subagent.adapter_install import mirror_target
from raven.utils.install_process import resource_busy, start_install_process, target_complete


def complete(prefix, manifest):
    return (prefix / ".installed").is_file() and target_complete(mirror_target(prefix, manifest))


def install(request, env, deadline, cache):
    prefix = cache / hashlib.sha256("\n".join(sorted(request.specs)).encode()).hexdigest()[:16]
    manifest = {"private": True, "dependencies": {name: version or "latest" for name, version in request.packages}}
    npm = shutil.which("npm", path=env["PATH"])
    if npm is None:
        return prefix if complete(prefix, manifest) and not resource_busy(prefix / ".lock") else None
    job = start_install_process(
        [npm, "install", "--no-audit", "--no-fund"],
        env=env,
        cwd=str(prefix),
        resource=prefix / ".lock",
        complete_file=prefix / ".installed",
        validation=mirror_target(prefix, manifest),
        reuse_complete=all(re.fullmatch(r"\d+\.\d+\.\d+", version) for _, version in request.packages),
        timeout=max(0, deadline - time.monotonic()) if deadline is not None else 60,
    )
    job.process.wait(timeout=70)
    return prefix if job.status().get("returncode") == 0 else None
