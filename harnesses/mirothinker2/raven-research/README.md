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

raven agent \
  --home /tmp/raven-research-home \
  --config harnesses/mirothinker2/raven-research/config.eval.json \
  --message-file /path/to/question.txt
```

Note: set `plugins.dirs` in the rendered config to the absolute path of `agents/raven-research/plugins` (the template
uses the repo-relative path `agents/raven-research/plugins`).
