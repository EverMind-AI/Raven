# Local Agent platform acceptance

This matrix separates installation evidence from published artifacts, host
prerequisites and production enablement. It covers all sixteen local presets.
Mira, MiroThinker, custom/remote Agents and Model/provider reuse are excluded.
No cell is approved merely by changing `accepted_targets`.

## Current evidence

The 2026-12-21 developer runs used Linux x64, glibc 2.39, Python 3.12,
and private Node 26.13.1/npm 11.20.0. All installs used the real service/worker
under existing UID/GID 65534 with private homes, caches and configuration.
Fifteen recipes completed preparation, static re-detection, overlapping-request
deduplication and warm repeat without changing Raven configuration. Hermes was
blocked before download because the current recipe has no reviewed Linux asset.

OpenClaw and DSH first failed on npm 11's cold global-prefix preflight, then on
unapproved dependency scripts. Those failed records are retained. After guarded
prefix initialization and review of the exact additional script versions, both
succeeded on retry in the same private homes. New script approvals are versioned;
strict checking remains enabled and no allow-all flag or shared npm setting is used.

Evidence records retain per-file source hashes. The first thirteen successful
rows preceded the additional OpenClaw/DSH script declarations; those declarations
only affect the two retried recipes. These are developer results pending final
independent acceptance, not a claim of a single final-head full-matrix rerun.

Claude and Codex also completed the existing `AcpClient.launch` and `initialize`
on Linux with actual SDK packages. Their normal registry lookup was permitted.
No `authenticate`, `session/new`, `session/prompt`, login or model request was sent.
This verifies the launch/handshake segment, not normal enabled-add readiness or a
model response. A deliberately offline launch immediately after npm-only
preparation lacked npm's full-metadata cache; offline use of that new cache is not
claimed. Existing compatible warm Connect caches retain separate regression tests.

## Execution matrix

- `P`: the developer preparation/detection checks above passed; independent
  release acceptance and production enablement are still pending.
- `N`: not run on that host/architecture/ABI. Published metadata is not a pass.
- `R`: the current Raven recipe has no reviewed usable route for this tuple.
- `H`: a frozen Raven host dependency lacks a native distribution for this tuple;
  emulation or alternate dependency builds are not validated.
- `U`: the cited vendor documentation explicitly excludes this tuple.
- Combined codes retain both independent reasons. None means an accepted target.

| Agent | Linux x64 glibc | Linux ARM64 glibc | Linux x64 musl | Linux ARM64 musl | macOS x64 | macOS ARM64 | Windows x64 | Windows ARM64 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Claude Code | P | N | H | H | H | N | P (Node 22) | H |
| Codex | P | N | H | H | H | N | P (Node 22) | H |
| OpenCode | P | N | H | H | H | N | N | H |
| Hermes | R | R | H/R | H/R | H/R | N | R | H/R |
| OpenClaw | P | N | H | H | H | N | N | H |
| MiniMax Code | P | N | H | H | H | N | N | H |
| DSH | P | N | H | H | H | N | N | H |
| Antigravity | P | N | H | H | H | N | R | H/R |
| GitHub Copilot | P | N | H | H | H | N | N | H |
| Qwen Code | P | N | H | H | H | N | N | H |
| CodeBuddy | P | N | H | H | H | N | N | H |
| Qoder | P | N | H | H | H | N | N | H/U |
| Grok | P | N | H/U | H/U | H | N | R | H/R |
| Kimi Code | P | N | H | H | H | N | N | H |
| Kiro | P | N | H | H | H | N | R | H/R |
| Pi | P | N | H | H | H | N | N | H |

Native Windows CI and independent evidence review now confirm actual Claude/Codex
preparation and the original ACP launch/initialize segment on Windows AMD64,
Python 3.13.17, Node 22.24.0/npm 10.9.9. The retained merge/head source hashes were
matched independently. No login/session/model request was sent. This supplies no
Node 26 Windows result and no other Agent's Windows pass. Inert npm and process-tree
tests cannot turn an SDK or Agent cell into `P`.

## Platform decisions requiring review

- [Qoder's official requirements](https://docs.qoder.com/cli/installation)
  exclude Windows ARM64. Its npm wrapper's existence does not remove that limit.
- [Grok's official requirements](https://docs.grok.com/build/overview)
  exclude musl. The current Raven Windows recipe also lacks proven managed-home
  alignment; this is a separate route issue, not proof Windows is unsupported.
- The frozen [lancedb 0.34.0 distribution metadata](https://pypi.org/pypi/lancedb/0.34.0/json)
  contains macOS ARM64, Linux glibc x64/ARM64 and Windows x64 wheels, with no sdist.
  No native Intel macOS, Windows ARM64 or musl wheel exists in that release.
  This is a Raven host constraint, not a vendor Agent exclusion. Changing storage
  dependencies or assuming emulation is outside this installation repair.
- [Hermes installation documentation](https://hermesagent.com/docs/getting-started/installation)
  describes more platforms than the reviewed macOS ARM64 bundle route.
  Linux AppImage and Windows MSIX/source alternatives need a separately reviewed
  extraction/runtime path; they are not complete by linking to manual instructions.
- [Antigravity](https://antigravity.google/docs/getting-started/?tab=cli)
  and [Kiro](https://kiro.dev/docs/cli/installation/)
  Windows product availability does not prove that the pinned Raven route can
  publish a contained executable without installer actions or shared changes.
  Those routes remain incomplete. The fixed Kiro 3.11.1 index has no Windows
  ARM64 artifact; this does not establish a permanent product-wide exclusion.

Reviewer confirmation is required for vendor-unsupported exceptions and the
applicable Raven host boundary. Missing routes, missing host environments,
unsupported vendor tuples and unexecuted cases remain distinct blockers.

## Remaining release gates

Complete the remaining host runs, missing routes and explicit independent result
review before approving any production tuple. Verify the selected libc/native
digest and runtime/cache identity on the actual host. Preserve original Connect,
authentication, Retry, Raven handoff and Model behavior; installation completion
does not require an authenticated model response.

The [acceptance plan](local-agent-installation-acceptance.md) specifies recovery,
duplicate, permission and UI checks. Browser terminal re-detection and normal
enabled-add/model readiness remain separate missing evidence. Active-reader
leases, bounded receipt/quarantine/generation cleanup and the private ZIP helper's
Python-version compatibility remain disclosed limitations. No merge or automatic
merge is authorized by this document.
