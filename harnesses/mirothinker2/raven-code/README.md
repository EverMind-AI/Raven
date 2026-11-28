# Raven-Code Harness (MiroThinker 2.0 — Coding)

Configuration and runtime switches for **Coding** teacher trajectory sampling and evaluation (Terminal-Bench 2.1,
SWE-bench Pro v2.0.0, SWE-bench Verified).

## Tools (8 offered)

| Tool | Notes |
|---|---|
| `read_file` | Parameters: `file_path`, `offset`, `limit`. Reads images directly; images stay inside `role=tool` (`RAVEN_IMAGE_IN_TOOL_RESULT=1`), and the schema documents image support (`RAVEN_READ_FILE_IMAGE_DOC=1`). |
| `write_file` | `file_path`, `content`, `mode` (`overwrite` / `append`). |
| `edit_file` | `file_path`, `old_string`, `new_string`, `replace_all`, `occurrence`. Read-before-edit enforced. |
| `list_dir` | Directory listing (`path`, `recursive`). |
| `grep` | Content regex search. |
| `glob` | Pathname glob search. |
| `exec` | Default timeout 600s, ceiling 1200s (clamped). `run_in_background` jobs outlive agent exit (`RAVEN_KEEP_BACKGROUND=1`). |
| `todo` | Session checklist. |

Disabled tools: `ask_user`, `web_search`, `web_fetch`, `use_skill`, `read_skill`, `find_skill`, `tool_call` (via
`RAVEN_WITHHOLD_TOOL_CALL=1`), `ops_connection_add` (`tools.connectionAdd = false`), `deliver_files`, and all
host/browser/media/DAG tools. `skillForge.blocklist` suppresses built-in skills (`weather`, `raven-self-config`,
`subagent-dag-orchestration`) so no skill catalog is injected into turn 1.

## Environment switches (`env.sh`)

All 8 switches are off by default in Raven and turned on (`=1`) for both teacher sampling and evaluation:

| Variable | Effect |
|---|---|
| `RAVEN_SUBAGENT=1` | Runs Raven-Code in its sub-agent identity without host-only tools. |
| `RAVEN_KEEP_BACKGROUND=1` | Disables the atexit reaper so `run_in_background` services survive for post-run verifiers. |
| `RAVEN_TRIM_ABSENT_TOOL_REFS=1` | Removes prompt/schema mentions of disabled tools (`ask_user`, `message`, `machine` / `ops_submit`). |
| `RAVEN_IMAGE_IN_TOOL_RESULT=1` | Keeps tool-returned images inside `role=tool` messages instead of synthesizing a follow-up `role=user` message. |
| `RAVEN_READ_FILE_IMAGE_DOC=1` | Restores trunk's image-reading sentence in `read_file`'s description. |
| `RAVEN_UNLIMITED_COMPACTION=1` | Lifts the per-turn emergency shrink/summary cap from 2 to 1000 for long single-turn tasks. |
| `RAVEN_EMPTY_RETRY_AS_IS=1` | Retries empty replies at the current reasoning effort up to `emptyContentMaxRetries` (100). |
| `RAVEN_WITHHOLD_TOOL_CALL=1` | Allows `disabledTools` to withhold the `tool_call` meta-tool. |

`RAVEN_OVERFLOW_CLEAR_THINKING` is also supported (off by default; kept off in the pinned MiroThinker 2.0 runs).

## Running it

```bash
source harnesses/mirothinker2/raven-code/env.sh
export RAVEN_HOME=/tmp/raven-code-home/.raven
export RAVEN_TRACING=0
export CODE_API_KEY=EMPTY

python agents/raven-code/run.py \
  --config harnesses/mirothinker2/raven-code/config.eval.json \
  --workspace /path/to/workdir \
  --session main \
  --task "$(cat /path/to/task.txt)"
```

`config.eval.json` and `config.sampling.json` set `plugins.config["code-flow"].tools.pythonLint = false` and
`execPythonDiagnostics = false` so post-edit/post-exec behaviour matches the exact Raven v0.2.4 AST syntax-note
behaviour used during MiroThinker 2.0 training and evaluation.

## Evaluation vs Teacher Sampling

| Setting | Evaluation (`config.eval.json`) | Teacher Sampling (`config.sampling.json`) |
|---|---|---|
| Tools & 8 `RAVEN_*` switches | Identical (8 tools, all 8 switches on) | Identical (8 tools, all 8 switches on) |
| Sampling | `temperature=1.0`, `top_p=0.95`, `top_k=20`, `min_p=0`, `presence_penalty=0`, `repetition_penalty=1.0`, `max_tokens=65536`, `chat_template_kwargs.preserve_thinking=true` | Teacher model default (`temperature=1.0`, `max_tokens=65536`, `reasoningEffort=high`); Responses gateway re-counts prompt usage with the student tokenizer so compaction triggers match evaluation |
| Context window | `196608` (TB2.1 & SWE-bench Pro v2); `204800` (SWE-bench Verified) | `196608` |
| `maxToolIterations` | `1000000` (bounded by wall clock) | `1000000` (bounded by wall clock) |
| `thinkingPrefillMaxRetries` | `100` | `0` |
| `emptyContentMaxRetries` | `100` | `100` |

### Per-benchmark evaluation differences

| | Terminal-Bench 2.1 | SWE-bench Pro v2.0.0 | SWE-bench Verified |
|---|---|---|---|
| First message | Task `instruction.md` verbatim | Problem statement verbatim | Wrapped with [`prompts/swe_verified_task_template.md`](prompts/swe_verified_task_template.md) |
| Network | Open (via anti-leak egress proxy) | None | None |
| Wall-clock limit | 4 hours | 9,000 s | 9,000 s |
| Resources | 1 CPU core | 1 CPU core, 4 GB RAM | 1 CPU core, 4 GB RAM |
| Context window | `196608` | `196608` | `204800` |
| Submission | Container state verified by task tests | Git diff (`patch.diff` against `HEAD`) | Git diff (`patch.diff` against initial worktree) |
| Environment notes | `cpuset` / CPU view aligned to task CPU quota | Exact image `Config.Env`, OOM guard protecting Raven, glibc compat for musl images | Conda `testbed` activated before launching Raven |

Endpoint requirements: the serving endpoint must honour `reasoning_content` across turns (`preserve_thinking: true`)
and accept image content blocks inside `role=tool` messages.
