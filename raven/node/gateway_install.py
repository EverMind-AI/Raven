"""Install and verify an optional gateway environment beside a working base node."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from raven.node import bundle, protocol


def _verified(python: Path, expected: dict) -> bool:
    result = subprocess.run(
        [python, "-I", "-m", "raven.node.gateway_worker", "--check"],
        capture_output=True,
        env={"PATH": os.defpath},
        timeout=30,
    )
    return result.returncode == 0 and json.loads(result.stdout) == expected


def provision(uv: str, expected: dict, indexes: list[str]) -> None:
    """Publish only a verified environment. A failed install leaves the node intact."""
    root = Path(sys.prefix)
    destination = root / "gateway"
    if expected["digest"] != bundle.digest() or expected["protocol"] != protocol.MODEL_GATEWAY_PROTOCOL:
        raise RuntimeError("upgrade this Raven node first")
    if destination.exists():
        if not _verified(destination / "bin/python", expected):
            raise RuntimeError("incompatible gateway installation")
        return
    with tempfile.TemporaryDirectory(dir=root, prefix=".gateway-") as temp:
        stage = Path(temp) / "env"
        python = stage / "bin/python"
        subprocess.run([uv, "venv", "--quiet", "--python", sys.executable, str(stage)], check=True)
        for index in indexes or [None]:
            env = os.environ.copy()
            if index:
                env["UV_DEFAULT_INDEX"] = index
            result = subprocess.run(
                [uv, "pip", "install", "--quiet", "--python", str(python), *expected["requirements"]],
                env=env,
            )
            if result.returncode == 0:
                break
        else:
            raise RuntimeError("gateway dependencies unavailable")
        packages = subprocess.check_output(
            [python, "-I", "-c", "import site; print(site.getsitepackages()[0])"], text=True
        ).strip()
        (Path(packages) / "raven-node.pth").write_text(str(root / "lib") + "\n", encoding="utf-8")
        if not _verified(python, expected):
            raise RuntimeError("gateway verification failed")
        stage.rename(destination)


if __name__ == "__main__":
    count = int(sys.argv[3])
    provision(sys.argv[1], json.loads(sys.argv[2]), [input() for _ in range(count)])
