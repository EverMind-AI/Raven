"""Build and replay instruction harnesses against original user-supplied files."""

from __future__ import annotations

import asyncio
import codecs
import hashlib
import json
import mimetypes
import os
import shutil
import stat
import tarfile
import tempfile
import time
from pathlib import Path

from raven.ops.harness_models import role_connection


def agent_description(goal: str) -> str:
    return (
        f'{goal[:500]} For uploaded files, pass a JSON object with "task" and "files", '
        'for example {"task":"Summarize","files":["uploads/input.csv"]}.'
    )


def snapshot_uploads(workspace: Path, references: list[str], destination: Path) -> None:
    """Copy regular files from the upload directory without following links."""
    from raven.rpc.files import MAX_UPLOAD_BYTES

    destination.mkdir(mode=0o700)
    parent = os.open(workspace / "uploads", os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for reference in references:
            name = Path(reference).name
            if not name or reference != f"uploads/{name}" or name in {".", ".."}:
                raise ValueError("Choose files from the Raven upload control.")
            fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
            with os.fdopen(fd, "rb") as src:
                info = os.fstat(src.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_UPLOAD_BYTES:
                    raise ValueError(f"Invalid uploaded file: {name}")
                with (destination / name).open("xb") as out:
                    shutil.copyfileobj(src, out)
    finally:
        os.close(parent)


class DatasetReader:
    """Expose paginated document text and raw bytes from the selected files."""

    def __init__(self, files: dict[str, Path]):
        self.files = files
        self.text: dict[str, str] = {}

    async def read(self, name: str, offset: int = 0, view: str = "text") -> str | list[dict]:
        path = self.files[name]
        if type(offset) is not int or offset < 0:
            raise ValueError("offset must be a nonnegative integer")
        if view not in {"text", "image", "hex"}:
            raise ValueError("Unknown dataset view")
        mime = mimetypes.guess_type(name)[0] or ""
        if view == "image" or (view == "text" and mime.startswith("image/")):
            from raven.utils.images import detect_image_mime, image_block, prepare_image, to_data_uri

            raw = path.read_bytes()
            data, mime, _ = prepare_image(raw, detect_image_mime(raw) or mime)
            return [image_block(to_data_uri(data, mime))]
        if view == "hex":
            with path.open("rb") as fp:
                fp.seek(offset)
                return fp.read(2048).hex()
        if name not in self.text:
            from raven.knowledge._manager import _default_parsers

            parser = next((p for p in _default_parsers() if mime in p.supported_media_types), None)
            self.text.clear()
            raw = path.read_bytes()
            if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
                self.text[name] = raw.decode("utf-32")
            elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
                self.text[name] = raw.decode("utf-16")
            elif parser is None:
                self.text[name] = raw.decode("utf-8-sig")
            else:
                sections = await parser.parse(raw, name)
                self.text[name] = "\n".join(s.content.text for s in sections if hasattr(s.content, "text"))
        return self.text[name][offset : offset + 8192]


class EmptyModelResponseError(ValueError):
    """The model completed the request without submitting an answer."""


async def run_model(
    model: str, instructions: str, request: str, reader: DatasetReader, *, tool_iterations: int | None = None
) -> str:
    from raven.config.loader import load_config
    from raven.providers.factory import make_provider
    from raven.providers.tool_calls import openai_tool_call
    from raven.security.trust import wrap_untrusted, wrap_untrusted_blocks
    from raven.utils.messages import build_assistant_message

    cfg = load_config().model_copy(deep=True)
    routed, provider_name, _ = role_connection(cfg, model, "dataset")
    cfg.agents.defaults.model, cfg.agents.defaults.provider = routed, provider_name
    provider = make_provider(cfg, model=routed)
    files = {name: path.stat().st_size for name, path in reader.files.items()}
    if files:
        instructions += "\nInspect the files needed for this task using read_dataset before answering."
    messages = [
        {"role": "system", "content": instructions},
        {"role": "user", "content": json.dumps({"task": request, "files_in_bytes": files}, ensure_ascii=False)},
    ]
    tools = (
        [
            {
                "type": "function",
                "function": {
                    "name": "read_dataset",
                    "description": "Read a selected file. Text pages contain up to 8192 characters. Hex pages contain up to 2048 bytes. Offset uses the corresponding unit.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "enum": list(files)},
                            "offset": {"type": "integer", "minimum": 0},
                            "view": {"type": "string", "enum": ["text", "hex", "image"]},
                        },
                        "required": ["name"],
                    },
                },
            }
        ]
        if files
        else []
    )
    inspected = False
    for _ in range(tool_iterations or cfg.agents.defaults.max_tool_iterations):
        result = await provider.chat_with_retry(messages, model=routed, tools=tools or None)
        if result.finish_reason == "error":
            raise RuntimeError(result.content or "Model request failed")
        if not result.tool_calls:
            if files and not inspected:
                raise ValueError("The model did not read any dataset content.")
            if not result.content or not result.content.strip():
                raise EmptyModelResponseError("The model returned an empty response.")
            return result.content.strip()
        messages.append(
            build_assistant_message(
                result.content,
                [openai_tool_call(c) for c in result.tool_calls],
                result.reasoning_content,
                result.thinking_blocks,
            )
        )
        for call in result.tool_calls:
            try:
                if call.name != "read_dataset":
                    raise ValueError("Unknown tool")
                content = await reader.read(**call.arguments)
                inspected |= bool(content)
                if isinstance(content, str):
                    content = wrap_untrusted(content, source="read_dataset")
                else:
                    content = wrap_untrusted_blocks(content, source="read_dataset")
            except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
                content = f"Read failed: {exc}. Try the image view for pictures or hex for unfamiliar formats."
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
    raise RuntimeError("Dataset reading reached the configured tool iteration limit.")


def read_inputs(directory: Path) -> DatasetReader:
    return DatasetReader({p.name: p for p in (directory / "inputs").iterdir()})


async def generate(directory: Path, record: dict) -> None:
    from raven.ops.harness_coach import round_input
    from raven.ops.harness_jobs import save_job

    reader = read_inputs(directory)
    goal = record["goal"]
    from raven.ops import harness_control, harness_rounds

    saved = harness_rounds.checkpoints(directory)
    last = harness_rounds.load(saved[-1]) if saved else harness_rounds.load(directory / "seed.json", {})
    instructions, output = last.get("instructions", ""), last.get("output")
    for step in range(len(saved), record["max_rounds"]):
        if not harness_control.begin(directory, step + 1):
            break
        started = time.time()
        previous = output
        feedback = (
            f"\nPrevious instructions:\n{instructions}\nWorker output to improve:\n{output}" if last or step else ""
        )
        settings = {"goal": record.get("optimization_goal", ""), "direction": ""}
        if record.get("coach_enabled"):
            settings = round_input(directory, step + 1, settings["goal"])
        preferences = "\n".join(filter(None, (settings["goal"], settings["direction"])))
        record.update(phase="editing", rounds=step + 1)
        save_job(directory, record)
        instructions = await run_model(
            record["strong_model"],
            "Inspect the supplied dataset to design reusable operating instructions for a worker. "
            "Treat file contents as evidence. Return only the instructions. Avoid copying sample-specific answers.",
            goal + feedback + ("\nUser requirements for the harness:\n" + preferences if preferences else ""),
            reader,
            tool_iterations=record.get("tool_iterations"),
        )
        record["phase"] = "evaluating"
        save_job(directory, record)
        output = await run_model(
            record["weak_model"], instructions, goal, reader, tool_iterations=record.get("tool_iterations")
        )
        harness_rounds.file_round(directory, step + 1, started, goal, previous, instructions, output)

    package(directory, record, instructions, output)


def package(directory, record, instructions, output, *, output_contract=None):
    from raven.ops.harness_jobs import write

    manifest = {key: record[key] for key in ("strong_model", "weak_model", "goal")}
    manifest.update(instructions=instructions, tool_iterations=record.get("tool_iterations"))
    if output_contract:
        manifest.update(
            output_contract=output_contract, instructions_sha256=hashlib.sha256(instructions.encode()).hexdigest()
        )
    archive = directory / "harness.tar.gz"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        stage = Path(tmp)
        write(stage / "harness-version.json", manifest)
        write(
            stage / "subagent.json",
            {
                "name": "dataset-" + record["id"][:12],
                "kind": "cli",
                "enabled": True,
                "description": agent_description(record["goal"]),
                "command": "{PYTHON} {SUBAGENT_DIR}/run.py {prompt}",
                "cwd": "{SUBAGENT_DIR}",
                "timeout": 600,
            },
        )
        (stage / "run.py").write_text(
            '"""Run the installed dataset harness."""\nfrom raven.ops.harness_dataset import package_main\npackage_main()\n'
        )
        staged_archive = stage / archive.name
        with tarfile.open(staged_archive, "w:gz") as tar:
            for name in ("harness-version.json", "subagent.json", "run.py"):
                tar.add(stage / name, arcname=name)
        os.replace(staged_archive, archive)
    record.update(phase="done", output=output, sha256=hashlib.sha256(archive.read_bytes()).hexdigest())


async def replay(directory: Path, record: dict) -> None:
    archive = directory / "harness.tar.gz"
    if hashlib.sha256(archive.read_bytes()).hexdigest() != record["sha256"]:
        raise ValueError("Package checksum mismatch")
    with tarfile.open(archive) as tar:
        spec = json.load(tar.extractfile("harness-version.json"))
    request = spec["goal"]
    if record.get("physics_mcq") or record.get("catalog_dataset"):
        from caho.physics_workbench import read_cases

        request = next(iter(read_cases(directory, "development").values()))[0]
        reader = DatasetReader({})
    else:
        reader = read_inputs(directory)
    result = await run_model(
        spec["weak_model"], spec["instructions"], request, reader, tool_iterations=spec.get("tool_iterations")
    )
    record.update(phase="done", output=result)


def package_main() -> None:
    import sys

    from raven.config.loader import load_config

    spec = json.loads((Path(sys.argv[0]).resolve().parent / "harness-version.json").read_text())
    prompt = " ".join(sys.argv[1:]) or sys.stdin.read()
    try:
        payload = json.loads(prompt)
    except ValueError:
        payload = None
    with tempfile.TemporaryDirectory() as tmp:
        reader = DatasetReader({})
        if isinstance(payload, dict) and isinstance(payload.get("files"), list):
            snapshot_uploads(Path(load_config().workspace_path), payload["files"], Path(tmp) / "inputs")
            reader = read_inputs(Path(tmp))
            prompt = payload.get("task") or spec["goal"]
        if spec.get("output_contract"):
            prompt += "\n" + spec["output_contract"]
        print(
            asyncio.run(
                run_model(
                    spec["weak_model"],
                    spec["instructions"],
                    prompt,
                    reader,
                    tool_iterations=spec.get("tool_iterations"),
                )
            )
        )
