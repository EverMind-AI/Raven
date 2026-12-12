"""Install AppWorld's official applications and publish a complete local dataset."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path


def validate_data(data: Path) -> None:
    for split in ("train", "dev"):
        tasks = (data / "datasets" / f"{split}.txt").read_text().split()
        if not tasks or not all(
            (data / "tasks" / task / "specs.json").is_file() and (data / "tasks" / task / "ground_truth").is_dir()
            for task in tasks
        ):
            raise ValueError(f"Incomplete AppWorld {split} split in {data}")
    if not (data / "base_dbs/supervisor.db").is_file():
        raise ValueError(f"Missing AppWorld base database in {data}")


def prepare(root: Path) -> None:
    venv = root / "appworld-venv/bin"
    env = {**os.environ, "APPWORLD_ROOT": str(root), "APPWORLD_CACHE": str(root / ".cache")}
    check = subprocess.run(
        [venv / "python", "-c", "from appworld.cli import verify_fully_installed; verify_fully_installed()"],
        env=env,
        cwd=root,
        capture_output=True,
    )
    if check.returncode:
        subprocess.run([venv / "appworld", "install"], env=env, cwd=root, check=True)
    data = root / "data"
    if data.exists():
        validate_data(data)
        return
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        subprocess.run(
            [venv / "appworld", "download", "data", "--root", tmp], env=env, cwd=tmp, check=True, timeout=300
        )
        staged = Path(tmp) / "data"
        validate_data(staged)
        staged.rename(data)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())
