# MiroThinker 2.0 Harnesses on Raven

This branch (`feat/mirothinker2_harness`) consolidates the three Raven domain harnesses used for **MiroThinker 2.0**
teacher trajectory sampling and benchmark evaluation into a single checkout, with each domain isolated so their
runtime behaviours stay faithful to their original builds:

| Domain | Agent launcher | Configs & docs | Offered tools |
|---|---|---|---|
| **Coding** | `agents/raven-code/run.py` | [`harnesses/mirothinker2/raven-code/`](harnesses/mirothinker2/raven-code/) | `read_file`, `write_file`, `edit_file`, `list_dir`, `grep`, `glob`, `exec`, `todo` (8) |
| **Work** | `agents/raven-work/run.py` | [`harnesses/mirothinker2/raven-work/`](harnesses/mirothinker2/raven-work/) | 8 core tools + `web_search`, `web_fetch` (+ `deliver_files` on GDPval; offline without web tools on Workspace-Bench-Lite) |
| **Deep Research** | `agents/raven-research` (`raven agent`) | [`harnesses/mirothinker2/raven-research/`](harnesses/mirothinker2/raven-research/) | `web_search`, `web_fetch` (+ reserved `tool_call`) |

This branch is a standalone harness branch for reproducibility and ongoing MiroThinker 2.0 harness updates; it is
not meant to be merged as-is into `main`.

## How the three domains coexist without interfering

Each domain keeps its own agent directory and runtime gating:

1. **Coding (`agents/raven-code`)** keeps Raven-Code's original prompts and `code-flow` tool descriptions, plus 8
   opt-in environment switches (`RAVEN_SUBAGENT`, `RAVEN_KEEP_BACKGROUND`, `RAVEN_TRIM_ABSENT_TOOL_REFS`,
   `RAVEN_IMAGE_IN_TOOL_RESULT`, `RAVEN_READ_FILE_IMAGE_DOC`, `RAVEN_UNLIMITED_COMPACTION`,
   `RAVEN_EMPTY_RETRY_AS_IS`, `RAVEN_WITHHOLD_TOOL_CALL`). All switches are off by default. Setting
   `plugins.config["code-flow"].tools.pythonLint = false` and `execPythonDiagnostics = false` reproduces the exact
   Raven v0.2.4 coding tool behaviour.
2. **Work (`agents/raven-work`)** is separated into its own product directory carrying the office prompts
   (`soul.md`, `agent.md`, `TOOLS.md`) and office `code-flow` tool descriptions from `feat/raven_work`. Launching
   via `agents/raven-work/run.py` automatically sets `RAVEN_WORK_MODE=1`, which activates the unattended office core
   overrides (unwrapped tool results, office identity assembly, proxy-resolved `web_fetch`, office tool wording)
   only for Raven Work without affecting Coding or Deep Research.
3. **Deep Research (`agents/raven-research`)** carries the full `research-flow` evaluation & rollout stack (`max`
   mode 300-iteration cap, `modelEndpoints`, chunked page `digest`, `verify` coverage evidence selection,
   `verifyRestart` with `contextResetTokens`, `bestGuess`, `benchmarkGuard` including `blockUrls`, `webCache`, and
   reader-only fetch fallback for poisoned local DNS).

## Lineage

```text
v0.2.4 (3632e604)  ──►  55c145ce (v0.2.4-107)
                         └─ e0edd5bc  Deep Research ev2..ev6 (research-flow + blockUrls)
                             └─ feat/mirothinker2_harness
                                 + Coding 8 opt-in env switches (from v0.2.4 rc patch)
                                 + Raven Work split into agents/raven-work/ behind RAVEN_WORK_MODE=1
                                 + Unified web/network proxy resolution + transport error reporting
                                 + harnesses/mirothinker2/ sampling & evaluation configs
```

For exact per-domain tool surfaces, sampling settings, environment variables, and teacher sampling vs evaluation
differences, see:

- [`harnesses/mirothinker2/raven-code/README.md`](harnesses/mirothinker2/raven-code/README.md)
- [`harnesses/mirothinker2/raven-work/README.md`](harnesses/mirothinker2/raven-work/README.md)
- [`harnesses/mirothinker2/raven-research/README.md`](harnesses/mirothinker2/raven-research/README.md)
