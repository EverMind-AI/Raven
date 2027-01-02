# Raven models in local Agent Connectors

The existing Model picker offers compatible Raven provider models alongside
the Agent's native ACP menu. Raven stores `ravenModel: {provider, model}` on a
local third-party ACP row. Selecting a native model or clearing the selection
removes that reference. The native `model` field and `ravenModel` are exclusive.
Mira, MiroThinker, remote Agents and custom commands retain their existing paths.

The normal binding note uses muted text. An explicit **Use agent settings**
action reuses the existing clear operation and its readiness checks. The
picker fits the current provider's content up to the existing height limit;
long columns scroll. Third-party cards show a single model/source summary,
without guessing a model ID when the Agent uses its native defaults.

Listings and menu refresh validate the current Raven reference as well as the
available choices. Removed models/providers and missing or incompatible
connection settings keep their reference, report the reason, and never rebind
to another model. Repairing the provider clears that reason on refresh. A
model still explicitly selected as Raven's default remains configured even
after removal from a provider's curated list. Credentials and endpoint changes
are resolved on each later connection; in-flight sibling connections are not
forcibly replaced. New credential values are not automatically tested with a
billable model request. An invalid custom provider is skipped independently
when listing choices. Add and update recheck the selected reference after
readiness checks and before saving. A stale choice requires a new selection.

## Connections and eligibility

Provider management remains the existing Raven model settings page. The
Connector reuses provider connection, endpoint, protocol and wire-model
resolution. Only configured models and the explicitly configured Raven default
are considered. Display shortlists and display capability tags do not authorize
a connection. The runtime catalogue must declare function tools and token limits.
The lookup uses the provider-qualified model ID first. Only an unlisted
route can fall back to the model ID sent on the wire. Unknown models remain
unavailable until their runtime capabilities are known.

An explicit native model selection for a local Pi instance can still use
the row's configured `lendKeys`. These borrowed credentials stay out of
package prefetch and private model launches.

When an entry routes work to another Agent, the target's model and reasoning
settings apply. Follow-ups stay on the bound target while its direct
profile or local gateway session is available. Routed sessions belong to
the original entry across all routing hops. A target-only ACP session ID
from an older registry cannot establish ownership. Raven classifies the
request again in that case and starts a fresh conversation. Forgetting
an entry and reusing its handle also starts a fresh conversation. Concurrent first turns on one pooled
connection wait for the first binding. A queued turn rechecks the binding
if another turn could have retired it. Background events must match the
connection's session owner and the current instance binding. An identical
ACP ID on another connection cannot claim them.

The first supported builds are:

| Agent | Accepted build | Raven API protocols |
| --- | --- | --- |
| Pi | 1.10.0 with pi-acp 0.0.36 | Chat Completions, Responses, Anthropic Messages |
| OpenCode V1 | 1.18.25 | Chat Completions, Responses, Anthropic Messages |
| Qwen Code | 0.30.5 | Chat Completions, Responses, Anthropic Messages |
| Claude Code | claude-agent-acp 0.117.1 | Anthropic Messages, Claude models |
| Codex | codex-acp 2.14.1 | Responses |
| GitHub Copilot | 1.0.128 | Chat Completions, Responses, Anthropic Messages |
| Kimi Code | 2.10.1 | Chat Completions, Responses, Anthropic Messages |
| DSH | 0.3.0-rc.3 (ACP 0.0.1) | Chat Completions, Responses, Anthropic Messages |
| Grok Build | 1.0.112 | Chat Completions, Responses, Anthropic Messages |
| Hermes | Bundled 1.0.8, runtime commit a6a705983d77be85fa50121eb5f7768f4f6c321d | Chat Completions, Responses, Anthropic Messages |
| CodeBuddy | 2.191.3 | Chat Completions, Responses |
| MiniMax Code | 0.8.8 | Chat Completions, Responses, Anthropic Messages |
| OpenClaw | 2026.12.13 | Chat Completions, Responses, Anthropic Messages; isolated Gateway on Linux/macOS |
| Antigravity | 1.5.32 on Linux/macOS; 1.6.1 on Windows | Partial: native Gemini API; verified 3.1 Flash-Lite, 3.1 Pro Preview and 3.8 Flash |

Installed package metadata or an unchanged executable's recorded ACP handshake
identifies a native build without a model prompt or native login. Windows npm
launchers are matched to their declared package entry and checked with the same
package-integrity reader used by installation; an unrelated launcher is refused. Pi also needs
its installed CLI package version because its ACP handshake identifies the shim.
Windows Antigravity aliases are copies, so their build is read through the
installer's verified receipt rather than inferred from the alias's parent directories.
Pinned Claude/Codex commands identify their adapters. DSH additionally needs its
installed CLI package, since its ACP build field is fixed. Hermes must match both
the bundle manifest commit and install stamp. Grok reports its runtime build in
`_meta.agentVersion`. CodeBuddy has no ACP build field: it requires installed
package metadata and accepts only the verified version, without a snapshot
fallback. The other adapters also require their accepted ACP runtime build before
prompting. Updating an Agent does not automatically expand compatibility.

Only a single representable endpoint and API-key connection is exported.
OAuth subscriptions, cloud signing, endpoint/key rotation policies, unsupported
TLS or header settings, request overrides and credentials embedded in URLs are
excluded. Direct connectors and gateway routes match request overrides
using the same identifiers as Raven's request builders. A direct Chat
connector declines models requiring built-in request parameters it cannot
enforce. The model gateway can apply those parameters on the execution
device. Chat checks the
LiteLLM routing prefix before stripping it for the Agent. Responses and
Messages check the stored model ID. Native Gemini and other dedicated drivers are not treated as Chat
Completions merely because a model has a default `chat` protocol value.

Runtime model capacities are reused from Raven's request catalogue. Private
model definitions receive the supported Agent-specific capacity fields. Raven
loop trimming preferences are not an external Agent's compaction policy.

## Configuration isolation and credentials

The browser and row configuration receive references and labels. A credential
is resolved again when a connection is acquired and enters only its private
spawn environment. Sensitive headers use environment references where supported.
Copilot's private registry reads the key through a small credential command;
the command line and generated script contain no key value.

The connector masks exact API key and private header values in ACP
errors, stderr, display updates, handshake snapshots and frame journals.
Permission checks inspect the original command. The transcript receives a
redacted copy. The connector treats recognized language tags in
`Accept-Language`, boolean flags in `X-Feature`, and JSON or event-stream
media types in `Accept` and `Content-Type` as public metadata. Other
header values are private by default.
Consecutive response chunks of the same kind are checked together for a
credential split across chunks during a prompt and when ACP loads or
resumes a session. Masking also covers background text after the prompt
returns, Claude task descriptions and adjacent text blocks displayed as
one tool result. This does not remove historical copies or
identify encoded, transformed or incomplete credentials.

Profiles use private directories and atomic files, reject symbolic links, and
do not overwrite the Agent's existing authentication or model settings. A
trusted Agent can read its own environment; API-key lending is not a security
boundary against that Agent or another process running as the same OS user.

Kimi uses a private TOML profile with `api_key_env`; inherited model and header
overrides are disabled. DSH uses a private ACP profile with an explicit provider,
model and credential reference. Grok uses its native custom-model registry and
pins main, summary, search and image-helper model slots to the same connection.
CodeBuddy uses private settings and user-only setting sources, with the main,
fast, reasoning and subagent slots pinned to the selected model. Its shell
environment snapshots are disabled because those snapshots persist API keys.
Its project `models.json` loader ignores the settings-source flag. A workspace
containing `.codebuddy/models.json` therefore refuses Raven binding before an
Agent is launched; a configured conflicting working directory also hides its
Raven choices. Native mode remains available and the project file is preserved.

Hermes owns a home-scoped Gateway. Its private home includes the credential
generation in its opaque identity, so rotating a key cannot reattach a client to
the previous key's daemon. The native host-rendezvous lock directory is isolated
alongside that home so simultaneous private Gateways cannot compete with each
other or the user's Gateway. Automatic lazy dependency/plugin installation is
disabled. The rendered profile uses this build's schema version. Raven-bound
Hermes connections allow at least 60 seconds for Gateway preparation, which
can exceed the normal 30-second window on a fresh home. The private Gateway
can reuse a public models.dev cache from an existing Raven-owned Hermes profile
on the same filesystem. Only default-catalogue profiles qualify; credentials,
authentication files and session state are not shared. Native catalogue age and
refresh semantics are preserved. Invalid or unavailable caches retain the native
cold-start path; no additional download or readiness timeout is added by Raven.
An entirely new installation can still exceed its readiness budget under load.
The private Gateway
uses its own idle-exit setting; Raven does not
control the user's existing Gateway. Hermes receives a context capacity, while
its runtime owns output-token limits. A legacy model-state response is accepted
only when both its current model and advertised menu already match the selected
model; an empty model-switch acknowledgement is insufficient.

OpenCode uses private XDG settings/data/cache/state roots with project config
loading disabled and auto-update off. This prevents its configuration migration
from rewriting a user's `opencode.json`. Global/project OpenCode customization
is therefore not inherited by this Raven profile. Native selections continue to
use the Agent's own configuration and normal configuration-management behavior.
The small model is pinned to the selected model and only the private provider is
enabled, including when another provider is already authenticated.
The pinned 1.18.25 runtime has also stopped answering ACP after completed prompts
and an idle interval while consuming increasing CPU and memory. This reproduces
with plain native settings and direct ACP calls, independently of Raven binding.
Immediate route/tool tests do not establish its idle-lifecycle reliability; a
vendor fix or separately verified build is needed before claiming that coverage.
Claude uses the pinned adapter's session options to disable user/project/local
settings sources and API-key helpers for private sessions, including load/resume.
Its private environment clears inherited custom authentication headers, cloud
routing switches and model overrides. These session options contain no secrets;
credentials remain in the private spawn environment. Native sessions retain their
normal settings sources.
Other adapters use their documented private config roots or provider overrides.
Qwen also receives a private runtime directory. Copilot receives a private home
and uses offline BYOK mode, so its GitHub sign-in and hosted features are not
inherited by this profile. The native source retains the Agent's own setup.

Explicit Agent environment settings that conflict with the selected connection
are refused, including names differing only in case on Windows. Child environment
merges follow the same platform-specific name rules. Shared connection-pool configuration stays separate from private
spawn overlays. Public session identities contain an opaque connection identity,
never the credential. New model connections, credential rotation and header or
capacity changes cannot rewrite a sibling connection's private profile.

MiniMax uses MINIMAX_DATA_DIR with a private config.yaml. The raw provider
credential is a whole-string environment reference, resolved by the native
runtime only when needed; the CLI provider-save wizard is not used. Both the
main and light model are pinned, and the optional advisor is disabled. Its
native programmatic tool calling remains available. The runtime may issue a
Responses input-token count request even for a Chat model; an unsupported count
endpoint falls back to local estimation without changing the inference model.

OpenClaw needs an isolated foreground Gateway because its ACP command only
forwards to a Gateway. Each private connection owns its child processes, state,
loopback port and local authentication; no native service-management or force
commands are used. Provider keys remain environment SecretRefs. A separate local
Gateway token is created in a private 0600 file for the official ACP client and
removed during teardown; it is not the provider key. The model-control command
uses the same explicit row environment and checks the Gateway's resolved route,
not an echoed request. Model fallbacks, scheduled jobs, heartbeat inference and
the memory plugin are disabled. A new credential generation, workspace or parent
binding gets a separate state root, leaving active siblings alone. Old private
conversation state is not migrated across those roots. Native mode continues to
attach to the user's own Gateway and needs that Gateway to be available.
Foreground session load/resume is supported within an unchanged binding;
independent resident Gateway jobs are outside this adapter's lifecycle. Windows
keeps the native model source pending verified process-supervision support.
Cold Gateway startup can take tens of seconds and uses the native Gateway's
worker resources; no Gateway starts merely to list Raven model choices.

Antigravity's custom Gemini endpoint works over ACP. The pinned build still
needs an internally recognized checkpoint registration. The earlier single-model
Gemini 2.5 catalogue omitted a usable registration; adding native Flash-Lite fixed
it. Native 3.1 Pro and 3.8 Flash can also serve both roles alone. The adapter only
offers these three verified registrations, keeping primary and auxiliary calls on
the selected configured model. Private CLI/ACP settings enable the native Gemini API-key
backend. Its documented Gateway catalogue variables register that built-in model
for ACP, using the same address/key as the native API route; no protocol proxy or
sign-in bypass is involved. Credentials remain in process variables. The model
origin must have no API-version/custom path, HTTP is loopback-only, and custom
headers are not exported. Other Gemini models and Orchestrator remain unavailable
until their checkpoint/auxiliary routing is representable explicitly. The user's settings,
Google sign-in and Agent customizations are not copied into this private profile.

## Model confirmation and native menus

The isolated session must advertise the expected model and confirm a requested
switch. OpenClaw's ACP bridge has no model menu: its private authenticated Gateway
must instead acknowledge the actual resolved provider and model through its
supported model-control API before an inference prompt is sent. A missing model, empty acknowledgement, version mismatch or refusal
stops the Raven-bound run before its prompt. Native-mode fallback behavior is
unchanged. Codex receives a host-provided session title so its adapter does not
choose an unrelated fixed model for title generation.

For a stateful Agent, native sessions and direct model profiles have
separate bindings under one instance handle. Returning to an unchanged
direct profile resumes its own session when the Agent supports it.
Forgetting the instance clears all of its profile bindings. The registry
retains legacy session IDs as native bindings because their original
profile cannot be inferred. The first direct turn after upgrade can
therefore start a new conversation.

Private model menus are used for runtime validation and never replace the
cached native model menu. While a Raven selection is active, refresh recomputes
Raven choices and measures reasoning effort through the isolated ACP configuration.
It does not launch the original Agent profile, which could migrate its own files.
Clear the Raven selection before refreshing native models. A failed native-menu
read in native mode leaves the previously recorded menu available. Source changes retain the existing
readiness gate, concurrent-write merge and failure rollback behavior. Menu refresh
results are scoped to their source, installation session and model selection;
late responses cannot overwrite a newer selection or clear its pending state.

For a Raven binding, effort choices intersect the measured Agent menu with
Raven's existing provider/model declarations. Model profiles export reasoning
levels and adaptive-thinking capabilities where the Agent requires them; these
capabilities also participate in connection identity. An unreadable declaration
or a refused bound effort fails explicitly. Clearing restores the Agent's
provider default, including DSH's empty value, Qwen's default reset and
OpenClaw's private Gateway reset. Copilot BYOK effort remains unavailable on
the verified ACP build; MiniMax Code and Antigravity expose no native ACP effort
control. These restrictions do not disable their existing native reasoning.

Model membership and build checks are reused within one menu read, and RPC model
menu computation runs outside the shared event loop. No credential cache is added.

CodeBuddy 2.191.3 can lose replies or stall when multiple sessions share one ACP
connection. Its connection-level active-session state also affects native BYOK
mode and reproduces on the Raven baseline. Sequential session lifecycles work in
the tested build. This is a retained runtime limitation, not a new per-Agent
serialization policy or a claim that all ACP Agents require serialization.

## Verification

`tests/test_subagent_model_reuse.py` covers eligibility, version changes,
capacities, profile isolation and failure handling. RPC, pool and installation
tests cover source changes, native-menu preservation and coexistence with Agent
installation. The existing Web component tests cover both sources in the same
picker, draft selection and installation state.

`tests/integration/test_agent_model_reuse_real_process.py` accepts
`RAVEN_MODEL_REUSE_BINARIES`, a JSON map of existing executable argv and PATH
entries. These matrix cases never install an Agent. Real vendor processes call synthetic
loopback APIs; assertions cover a file tool result, native title traffic,
new/load or resume, key rotation, live sibling connections and unchanged user
configuration. Cloud availability, model quality, additional versions and
cross-platform execution require separate acceptance.

The Windows CI native-install case explicitly sets `RAVEN_VERIFY_MANAGED_ANTIGRAVITY=1`
to download and verify the installer's pinned 1.6.1 executable in a sandbox. It
checks the same request, tool, session and credential assertions for all three
supported Gemini registrations. Only required Windows system environment variables
are retained; user profile and application-data paths remain isolated.

## Agents retaining native model management

These rows retain their original ACP model source and do not receive Raven keys:

| Agent | Limitation and next feasible step |
| --- | --- |
| Qoder 1.1.114 | Official SDK model-policy callbacks can pass in-memory BYOK credentials and expose BYOK management controls, but provider keys still depend on the authenticated account catalogue; service accounts disable BYOK. The SDK contract is not an ACP credential-reference contract for arbitrary Raven Base URLs, and local configuration controls accept raw keys. Keep native registered BYOK models; require a verified nonpersistent ACP path or a separately reviewed SDK integration before exporting Raven credentials. |
| Kiro 3.11.1 | Its key authenticates the Kiro service; no documented arbitrary inference endpoint exists. Enable reuse only when upstream exposes a BYOK provider contract. |

The Antigravity constraints follow its [ACP gateway documentation](https://docs.cloud.google.com/gemini/enterprise/docs/ai-developer-tools/connect-enterprise-gateway)
and real-process loopback experiments. The other entry points are documented in
[MiniMax's provider examples](https://github.com/MiniMax-AI/minimax-code/blob/83d6ef829e74471eef2ab0adfac9fad361c71967/docs/examples.md),
[Qoder BYOK](https://docs.qoder.com/cli/custom-models),
[Kiro headless authentication](https://kiro.dev/docs/cli/headless/), and
[OpenClaw ACP](https://docs.openclaw.ai/cli/acp.md). These are limits of the tested
integration contracts, not claims that upstream can never add support.

The MiniMax runtime reference is documented in its pinned
[credential reader](https://github.com/MiniMax-AI/minimax-code/blob/83d6ef829e74471eef2ab0adfac9fad361c71967/packages/config/src/credential-reference.ts).
OpenClaw uses the official [ACP bridge](https://docs.openclaw.ai/cli/acp),
[SecretRefs](https://docs.openclaw.ai/gateway/secrets/secretref-contract), and
[Gateway controls](https://docs.openclaw.ai/cli/gateway).
Qoder's [SDK reference](https://qoder.mintlify.app/en/cli/sdk/references#custommodel)
and [current CLI BYOK policy](https://docs.qoder.com/cli/custom-models) describe
the two different contracts; neither is treated as proof of an ACP credential adapter.

A later direct verification narrowed the Antigravity conclusion: GOOGLE_GEMINI_BASE_URL
is effective in ACP even though customModelsConfig entries are not added to that
ACP model selector. Gemini 2.5 alone fails while the same primary plus native Flash-Lite runs;
3.1 Pro alone also runs, with its own auxiliary requests. These comparisons narrow
the failure to internal catalogue/checkpoint mapping, not endpoint transport or
a universal requirement for a separate helper. The partial adapter keeps the
selected verified model for both roles. See the [official API-key configuration](https://antigravity.google/docs/gemini-api/)
and [model catalogue settings](https://docs.cloud.google.com/gemini/enterprise/docs/ai-developer-tools/connect-enterprise-gateway).

Qoder's authorized native model selector is already preserved by Raven. Public
bundle inspection confirms authentication precedes native model membership and
switching, including registered BYOK IDs. Anonymous ACP verification is not an
authenticated-account acceptance test. The SDK's model-policy and BYOK-management
controls must not be confused with ACP credential export; generic environment
expansion in settings still needs account-authorized credential-read/write and
priority verification. No personal account is used for the current investigation;
Mac account validation is deferred to an explicitly authorized isolated profile.
