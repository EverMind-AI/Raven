# Raven-Work Harness (MiroThinker 2.0 — Knowledge Work)

Raven Work is a minimal unattended office-work harness built on Raven-Code, packaged under `agents/raven-work/`
(split out from `feat/raven_work` so it coexists cleanly with `agents/raven-code/` and `agents/raven-research/`).

Launching via `agents/raven-work/run.py` automatically enables `RAVEN_WORK_MODE=1`, activating the unattended office
core overrides (unwrapped tool results, office identity assembly with `soul.md` as the opening line, office tool
wording, and proxy-resolved `web_fetch` with descriptive transport errors).

## Tools

| Tool | Default |
|---|---|
| `read_file`, `write_file`, `edit_file`, `list_dir`, `grep`, `glob`, `exec`, `todo` | on |
| `web_search` (Serper, needs `SERPER_API_KEY`) | on |
| `web_fetch` (Jina Reader, `JINA_API_KEY`; direct fetch as fallback) | on |
| `deliver_files` | off; turned on per benchmark (GDPval) |
| `ask_user`, `use_skill`, `read_skill`, `find_skill`, `ops_connection_add` | off |
| `tool_call` | withheld (`RAVEN_WITHHOLD_TOOL_CALL=1` or stripped by the harness proxy) |

There are no office-specific tools. Following OpenAI's GDPval paper and Artificial Analysis's Stirrup harness, the
container provides LibreOffice, Noto CJK fonts, `python-docx`, `python-pptx`, `openpyxl`, `xlsxwriter`, `pandas`,
`PyMuPDF`, `pdfplumber`, `tesseract`, ImageMagick, `ffmpeg`, `cadquery`, and standard CLI utilities (full list in
[`agents/raven-work/TOOLS.md`](../../../agents/raven-work/TOOLS.md)), invoked through `exec`.

## Running it

```bash
source harnesses/mirothinker2/raven-work/env.sh
export WORK_API_KEY=EMPTY   # CODE_API_KEY is also accepted

python agents/raven-work/run.py \
  --config harnesses/mirothinker2/raven-work/config.eval.json \
  --prompt-file /path/to/task.txt \
  --workspace /workspace \
  --session TASK_ID \
  --timeout 7200
```

Settings:

- **Container environment (`env.sh`)**: `RAVEN_WORK_MODE=1` (set automatically by `agents/raven-work/run.py`),
  `RAVEN_IMAGE_IN_TOOL_RESULT=1`, `RAVEN_UNLIMITED_COMPACTION=1`, and `RAVEN_WITHHOLD_TOOL_CALL=1` (withholds the
  `tool_call` meta-tool natively without requiring a stripping proxy).
- **Timeouts**: `config.eval.json` and `config.sampling.json` set generous standalone defaults (`llmCallTimeout: 3600`,
  `streamIdleTimeout: 600`, `llmFirstByteTimeout: 0`); container runners that enforce an external wall-clock timeout
  may unbind Raven's per-call deadlines.
- **Context**:
  - `contextWindowTokens`: `262144`;
  - compaction enabled with `triggerRatio: 0.7` and `reservedTokens` equal to `max_tokens` (`65536`);
  - `context.dropSegments: ["memory"]` and `memory.backend: null`;
  - `skillForge`, `sessionTitle`, and the `everos-memory` / `ppt-engine` / `design-engine` plugins disabled.
- **Sampling**:
  - `temperature: 1.0`, `top_p: 0.95`, `top_k: 20`, `min_p: 0`;
  - `presence_penalty: 1.5`, `repetition_penalty: 1.0`, `max_tokens: 65536`;
  - `chat_template_kwargs: {enable_thinking: true, preserve_thinking: true}`.
- **Web**: Serper search and Jina fetch through an HTTP(S) proxy (`tools.web.proxy`). With a proxy set, the proxy
  resolves hostnames (`resolve=False`).
- **Container resources**: 1 container per task, non-root user, 2 CPUs, 8 GB RAM, 512 pids.

Endpoint requirements: must accept images inside `role=tool` messages and honour `preserve_thinking` /
`reasoning_content`.

## Teacher Sampling vs Evaluation

Teacher trajectory rollouts use the exact same `agents/raven-work` prompt set, tool surface, and `role=tool` image
format (`RAVEN_IMAGE_IN_TOOL_RESULT=1`, `RAVEN_UNLIMITED_COMPACTION=1`, `RAVEN_WITHHOLD_TOOL_CALL=1`) as evaluation
(`config.sampling.json`, which keeps `deliver_files` enabled for deliverable-submission rollouts; disable
`deliver_files` for benchmarks like JobBench that collect files from `/workspace/deliverable_files`).
For offline task rollouts, disable `web_search` and `web_fetch` and run the container with `--network none`.

## Per-benchmark evaluation differences

| | GDPval | JobBench | Workspace-Bench-Lite |
|---|---|---|---|
| Tools | 10 default tools + `deliver_files` (11) | 10 default tools | 8 (no `web_search` or `web_fetch`) |
| Network | Open; web tools via proxy | Open; web tools and `exec` via proxy | None (model endpoint reachable) |
| Task message | GDPval-AA task template (reference file paths, step budget, `deliver_files` requirement, task) | Official JobBench OpenCode prompt (`/workspace/task_folder`, `/workspace/deliverable_files`) | Upstream Workspace-Bench prompt wrapper (`/workspace/workdir`, `model_output/`, final path list) |
| Submission | `deliver_files` with summary and absolute paths; harness collects listed files | Every file in `/workspace/deliverable_files` | Upstream collection (`model_output/`, final path list, workspace files) |
| Budget | 250 steps, no wall clock | 7,200 s per task (500-step budget in the technical report's outer runner; unbounded when invoked directly via `run.py`) | 7,200 s per task, no step limit; no memory cap |
| Remaining-step notices | From 20 steps left, every step (Stirrup wording, persisted in conversation) | None | None |
| Continue message | `Please continue the task` when stopping without `deliver_files` (replaced by notice once active) | None | None |
| Sampling | Default (`max_tokens: 65536`, `presence_penalty: 1.5`) | `temperature: 1.0`, `top_p: 0.95`, `top_k: 20`, `max_tokens: 65536`, `preserve_thinking: true` (no presence/frequency/min_p/repetition penalties) | Default |

Note on **Workspace-Bench-Lite**: the main benchmark table in the MiroThinker 2.0 technical report uses the official
Claude Code runner (offline, 2 CPU cores, 7,200 s per task); the column above documents the equivalent offline 8-tool
setup for running Workspace-Bench-Lite directly on Raven Work.
