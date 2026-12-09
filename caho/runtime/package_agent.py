"""CLI roster entry for a frozen Raven AppWorld harness source package."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def main(prompt: str) -> int:
    from appworld_host import DEFAULT_WEAK, appworld_root, freeze_subject, subject_source
    from appworld_pool import AppWorldServerPool

    ids = set(re.findall(r"\b[a-f0-9]{7}_[0-9]+\b", prompt))
    if len(ids) != 1:
        raise ValueError("Supply one AppWorld task ID")
    task = ids.pop()
    checkout = Path(__file__).resolve().parent
    weak_model = json.loads((checkout / "harness-version.json").read_text()).get("weak_model", DEFAULT_WEAK)
    data = appworld_root(checkout)
    with tempfile.TemporaryDirectory(prefix="raven-appworld-") as folder:
        workspace = Path(folder)
        config = freeze_subject(subject_source(checkout, weak_model), workspace / "subject.json", weak_model)
        output = workspace / "result.json"
        with AppWorldServerPool(appworld_root=data, conc=1, base_port=int(os.getenv("RAVEN_HARNESS_TRIAL_PORT", "8970"))) as pool, pool.lease() as url:
            subprocess.run([sys.executable, "-m", "benchmarks.appworld.agent_cli", "--task-id", task,
                            "--env-url", url, "--config", str(config), "--out", str(output),
                            "--workspace", str(workspace)], cwd=Path(__file__).resolve().parent,
                           check=True, timeout=420, stdout=sys.stderr)
        result = json.loads(output.read_bytes())
        if result.get("infra_error"):
            raise RuntimeError("AppWorld trial encountered an infrastructure error")
        print(json.dumps({"task": task, "passed": bool(result["success"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main(" ".join(sys.argv[1:]) or sys.stdin.read()))
