# Raven-Research Harness (MiroThinker 2.0 — Deep Research)

Configuration and prompts for **Deep Research** teacher trajectory sampling and evaluation (BrowseComp,
BrowseComp-ZH, xBench-DeepSearch 2510, HLE text-only), matching the `ev6` / `ev6xb` protocol on
`agents/raven-research` (`max` mode).

## Tools

| Tool | Notes |
|---|---|
| `web_search` | Serper search (`SERPER_API_KEY`) via `research-flow`. |
| `web_fetch` | Jina Reader (`JINA_API_KEY`) with chunked page extraction (`digest.model`, 200k chars in 100k chunks) via `research-flow`. |
| `tool_call` | Raven's reserved meta-tool (always present in `raven agent` unless `RAVEN_WITHHOLD_TOOL_CALL=1`). |

Host file tools (`read_file`, `write_file`, `edit_file`, `list_dir`, `find`, `grep`), `ask_user`, DAG controls
(`cancel_dag`, `dag_status`, `resolve_dag_node`), `image_search`, `knowledge_search`, `exec`, and browser/media
tools are all disabled.

## Prompt (`prompts/soul.md`)

[`prompts/soul.md`](prompts/soul.md) is the trimmed research identity (with `ask_user` and host file-tool sentences
removed). Before running `raven agent`, render the workspace's `agent_memory/profile/soul.md` and `agent.md` through
`research-flow`'s prompt renderer using `prompts/soul.md` and the active `research-flow` config slice.

## Flow & Runtime Settings

- **Protocol**: OpenAI Chat Completions (`providers.custom.protocol = "chat"`).
- **Context & Sampling**:
  - `contextWindowTokens`: `262144`
  - `temperature`: `1.0`, `top_p`: `0.95`, `top_k`: `20`, `presence_penalty`: `1.5`, `max_tokens`: `32768`
  - `thinking_token_budget`: `8192` (vLLM >= 0.32 per-request thinking budget; omit on endpoints that reject it)
- **Research-flow overrides (`max` mode)**:
  - `askUser`, `conversation`, `evidenceFloor`, `plainFirst`: disabled
  - `finalShape.requireMarker = true` (extract the final `<answer>...</answer>` block); report-shaping flags off
  - **Page digest (`digest`)**: routed via `modelEndpoints` (e.g., `deepseek-flash` with `DEEPSEEK_API_KEY`),
    `sourceCapChars: 200000`, `mapReduce: true`, `chunkChars: 100000`, `maxChunks: 12`, `totalTimeoutSeconds: 420`
  - **Reviewer (`verify`)**: runs on the served model itself (`verify.model` unset), `evidenceSelect: "coverage"`,
    `evidenceItems: 16`, `evidenceItemChars: 4000`, `evidenceKeepTail: 6`; review verdict is returned as tool output
    so prior turns' reasoning is preserved under Qwen chat templates
  - **Restarts (`verifyRestart`)**: `enabled: true`, `maxAttempts: 5`, `contextResetTokens: 131072` (an attempt
    whose context crosses 131,072 tokens before answering is dropped and restarted)
  - **Best guess (`bestGuess`)**: `enabled: true`
  - **Anti-leak guard (`benchmarkGuard`)**: `enabled: true`, `blockQueries: true`, `blockQuestionPages: true`,
    `questionRunChars: 60`, `questionPagesShadow: false`, `audit: true`

## Evaluation vs Teacher Sampling

| Setting | Evaluation (`config.eval.json` / `config.eval.xbench.json`) | Teacher Sampling (`config.sampling.json`) |
|---|---|---|
| `maxToolIterations` / `flow.maxIterations` | `300` | `150` |
| Total item wall clock (shared across restarts) | `24000 s` (`wallClockSeconds: 3600` per attempt) | `10800 s` (3 h; originally `7200 s`) |
| `webCache.enabled` | `false` (must stay off for clean benchmark evaluation) | `true` optional (host-wide disk cache for search/reader reuse across rollouts) |
| `benchmarkGuard.blockUrls` | Empty in `config.eval.json` (BrowseComp, BrowseComp-ZH, HLE); 4 xBench answer-mirror prefixes in `config.eval.xbench.json` | Empty (synthetic tasks) |
| Model endpoint | Evaluated model (e.g., MiroThinker 2.0) | Teacher model (e.g., DeepSeek) |

## Running it

```bash
export SERPER_API_KEY=...
export JINA_API_KEY=...
export DEEPSEEK_API_KEY=...   # for the digest modelEndpoint

export RAVEN_RESEARCH_HOME=/tmp/raven-research-home
export RAVEN_RESEARCH_CFG=harnesses/mirothinker2/raven-research/config.eval.json

# 1. Render soul.md and agent.md into $RAVEN_RESEARCH_HOME/agent_memory/profile/
#    and write a config copy with an absolute plugins.dirs path.
python - <<'PY'
import json, os, sys
from pathlib import Path

repo = Path.cwd().resolve()
home = Path(os.environ["RAVEN_RESEARCH_HOME"]).resolve()
cfg_path = repo / os.environ["RAVEN_RESEARCH_CFG"]
cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
cfg["plugins"]["dirs"] = [str(repo / "agents/raven-research/plugins")]

sys.path.insert(0, str(repo / "agents/raven-research/plugins/research-flow"))
from research_flow.config import FlowConfig
from research_flow.prompts import render_identity_and_contract

soul_override = (repo / "harnesses/mirothinker2/raven-research/prompts/soul.md").read_text(encoding="utf-8").rstrip("\n")
flow_cfg = FlowConfig.from_slice(dict(cfg["plugins"]["config"]["research-flow"], identityOverride=soul_override))
soul_text, agent_text = render_identity_and_contract(flow_cfg)

profile = home / "agent_memory" / "profile"
profile.mkdir(parents=True, exist_ok=True)
(profile / "soul.md").write_text(soul_text, encoding="utf-8")
(profile / "agent.md").write_text(agent_text, encoding="utf-8")
(home / "config.rendered.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
PY

# 2. Run one evaluation turn
raven agent \
  --home "$RAVEN_RESEARCH_HOME" \
  --config "$RAVEN_RESEARCH_HOME/config.rendered.json" \
  --message-file /path/to/question.txt \
  --no-markdown --no-logs
```

Note: `raven agent --home <dir>` reads `agent_memory/profile/{soul,agent}.md` directly under `<dir>`, and
`plugins.dirs` should point to the absolute path of `agents/raven-research/plugins` so the plugin loads regardless of
working directory.
