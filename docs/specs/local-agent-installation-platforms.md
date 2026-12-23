# Local Agent platform acceptance

This matrix separates installation evidence from published artifacts, host
prerequisites and production enablement. It covers all sixteen local presets.
Mira, MiroThinker, custom/remote Agents and Model/provider reuse are excluded.
No cell is approved merely by changing `accepted_targets`.

## Current installation scope

The [four-host run after retry](https://github.com/EverMind-AI/Raven/actions/runs/51240275588/attempts/2)
established 63 preparation, detection and warm-reuse successes. Four macOS
cases had no runner on the first attempt. The retry supplied those results.
All eight Claude and Codex SDK handshakes passed. The aggregate failed because
Windows Kiro failed twice after cabinet extraction.

A [separate Windows x64 Kiro run](https://github.com/EverMind-AI/Raven/actions/runs/51296657474)
after the extraction fix verified Kiro CLI 3.11.1 installation, detection,
duplicate suppression and warm reuse with unchanged configuration. The original
`kiro-cli acp --agent-engine=v3` command exited with `home directory not found`
before responding to `initialize`. The installed file passed its digest check.
The running image could not be verified. The maintainer accepted this exact
MSI for installation only. The table combines preparation results from two
revisions. Neither run passed all launch checks.

| Host | Automatic installation | Manual only |
| --- | ---: | --- |
| Linux x64, glibc 2.39 | 16 | None |
| Linux ARM64, glibc 2.39 | 16 | None |
| macOS ARM64 | 16 | None |
| Windows x64 | 16 | None |

The Windows Grok command timed out on the first attempt and passed on retry.
The [separate cold-start diagnostic](https://github.com/EverMind-AI/Raven/actions/runs/51240237250)
also timed out at 30 seconds. Both warm controls responded. The new default
for local Windows Grok is 60 seconds. Explicit values, remote launches and
the diagnostic budget remain unchanged. Cold startup at the new default has
not been remeasured.

The release list matches the recorded host variants and native digests.
Preparation does not establish authentication, model responses or support for
all runtime configurations. The run used an explicit PATH and private cache.
The default-cache change has fixture coverage. The following historical
tables retain their original scope and results.

## Initial retained evidence

The 2026-12-21 developer runs used Linux x64, glibc 2.39, Python 3.12,
and private Node 26.13.1/npm 11.20.0. All installs used the real service/worker
under existing UID/GID 65534 with private homes, caches and configuration.
Fifteen recipes completed preparation, static re-detection, overlapping-request
deduplication and warm repeat without changing Raven configuration. Hermes was
blocked before download because that revision lacked a reviewed Linux asset.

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

## Initial retained execution matrix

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

## Source-bound four-host cohort

The [second physical cohort](https://github.com/EverMind-AI/Raven/actions/runs/50847088809)
completed all 64 cells. Independent evidence review verified the retained artifact
inventories, all 136 raw JSON hashes and eighteen source hashes against that run's
frozen source. Preparation, static re-detection, overlapping-request deduplication
and warm reuse passed in 59 cells; five native-route cells were blocked. The eight
separate Claude/Codex original launch/initialize checks passed. The cohort as a
whole did not pass, and production targets were empty at that point.

Here `P` means those preparation checks passed in this specific cohort, and `R`
means the cohort's frozen source had no reviewed usable native route. Neither
means authentication, a model response or production acceptance.

| Agent | Linux x64 glibc | Linux ARM64 glibc | macOS ARM64 | Windows x64 |
| --- | --- | --- | --- | --- |
| Claude Code | P | P | P | P |
| Codex | P | P | P | P |
| OpenCode | P | P | P | P |
| Hermes | R | R | P | R |
| OpenClaw | P | P | P | P |
| MiniMax Code | P | P | P | P |
| DSH | P | P | P | P |
| Antigravity | P | P | P | R |
| GitHub Copilot | P | P | P | P |
| Qwen Code | P | P | P | P |
| CodeBuddy | P | P | P | P |
| Qoder | P | P | P | P |
| Grok | P | P | P | P |
| Kimi Code | P | P | P | P |
| Kiro | P | P | P | R |
| Pi | P | P | P | P |

The profile used Python 3.12.13, Node 26.13.1/npm 11.20.0, and one disabled
canonical configuration with explicit private PATH across real environment
refresh, detection and launch. Linux used glibc 2.39. Windows ran as administrator;
these are not nonadministrator results or proof for arbitrary default PATHs.
The older matrix above retains its original, narrower source and runtime scope.

Windows Grok preparation and actual same-version repair passed with its private
vendor configuration preserved. Its additional original-launch gate did not pass:
initialize returned protocol1 and `_meta.agentVersion=1.0.112`, but the harness
expected `agentInfo.version` and stopped before native-image/hash and final-state
capture. The later corrected version reader requires new source-bound evidence;
it cannot retroactively pass this cohort.

A later Windows x64 Antigravity candidate now publishes the fixed raw 1.6.1
executable without invoking vendor setup, changing shared PATH or registering a
service. Code review and controlled fixtures do not replace its pending real
preparation, owned-image/digest and original initialize checks. This candidate
does not change the historical Antigravity `R` above or open a production tuple.
Hermes Linux/Windows and Kiro Windows still lack accepted private routes.

The [third physical cohort](https://github.com/EverMind-AI/Raven/actions/runs/50868393718)
then completed all 64 preparation cells at one frozen source. Independent review
matched all 64 artifact inventories, 136 JSON files and eighteen source hashes.
It accepted 60 preparation/detection/warm-reuse passes, four route blocks and all
eight separate SDK initialize checks, but returned an overall nonpassing verdict.
Compared with the preceding table, Windows Antigravity preparation and its separate
original initialize now pass: protocol1, version1.6.1, actual managed alias image
and publisher SHA512, unchanged configuration and complete targets were verified.
The per-host preparation totals are 15/16, 15/16, 16/16 and 14/16 respectively.

Third-cohort preparation matrix; `P` remains preparation-only:

| Agent | Linux x64 glibc | Linux ARM64 glibc | macOS ARM64 | Windows x64 |
| --- | --- | --- | --- | --- |
| Claude Code | P | P | P | P |
| Codex | P | P | P | P |
| OpenCode | P | P | P | P |
| Hermes | R | R | P | R |
| OpenClaw | P | P | P | P |
| MiniMax Code | P | P | P | P |
| DSH | P | P | P | P |
| Antigravity | P | P | P | P |
| GitHub Copilot | P | P | P | P |
| Qwen Code | P | P | P | P |
| CodeBuddy | P | P | P | P |
| Qoder | P | P | P | P |
| Grok | P | P | P | P; startup unverified |
| Kimi Code | P | P | P | P |
| Kiro | P | P | P | R |
| Pi | P | P | P | P |

The remaining blocks are Hermes Linux x64/ARM64 and Windows x64, plus Kiro Windows
x64. They are missing accepted Raven routes, not official vendor exclusions.
Windows Grok preparation and same-version repair pass, but initialize timed out
at the unchanged 30-second budget in both the full cohort and one separately
retained fresh-runner repeat. Neither run has a response/native-image/final-state
proof. These records do not establish a baseline flake or a passing launch gate;
installation remains successful independently of that startup failure. Further
diagnostics must preserve this distinction and all existing assertions.

## Additional candidates after the third cohort

These four routes were added after the third cohort. Approximate sizes below exclude filesystem overhead and worker logs.

| Candidate | Publisher input | Download | Installed payload |
| --- | --- | ---: | ---: |
| Hermes 1.0.8 Linux x64 | [AppImage feed](https://hermes-assets.nousresearch.com/releases/linux/stable/stable-linux.yml) | 968 MiB | 2627 MiB |
| Hermes 1.0.8 Linux ARM64 | [AppImage feed](https://hermes-assets.nousresearch.com/releases/linux/stable/stable-linux-arm64.yml) | 900 MiB | 2275 MiB |
| Hermes 1.0.8 Windows x64 | [MSIX](https://hermes-assets.nousresearch.com/releases/tag/rc.1-v1.0.8/HermesBundled-1.0.8-win-x64.msix) | 1680 MiB | 3882 MiB |
| Kiro 3.11.1 Windows x64 | [MSI index](https://prod.download.cli.kiro.dev/stable/index.json) | 377 MiB | 495 MiB |

Kiro also stages a 377 MiB cabinet. The installer removes temporary archives
after publication. Windows package registration, PATH registration and
elevation are outside these routes. The MSIX is pinned by its measured SHA256.
Its block map matched the x64 bundle member. No local Authenticode verification
or native Windows startup is inferred from those checks.

## Platform decisions requiring review

- [Qoder's official requirements](https://docs.qoder.com/cli/installation)
  exclude Windows ARM64. Its npm wrapper's existence does not remove that limit.
- [Grok's official requirements](https://docs.grok.com/build/overview)
  exclude musl. Windows preparation and repair now have separate evidence above;
  the later original-launch check passed on retry.
- The frozen [lancedb 0.34.0 distribution metadata](https://pypi.org/pypi/lancedb/0.34.0/json)
  contains macOS ARM64, Linux glibc x64/ARM64 and Windows x64 wheels, with no sdist.
  No native Intel macOS, Windows ARM64 or musl wheel exists in that release.
  This is a Raven host constraint, not a vendor Agent exclusion. Changing storage
  dependencies or assuming emulation is outside this installation repair.
- [Hermes installation documentation](https://hermesagent.com/docs/getting-started/installation)
  describes more platforms than the reviewed macOS ARM64 bundle route.
  Both Linux architectures and Windows x64 passed preparation in the later cohort.
- [Antigravity](https://antigravity.google/docs/getting-started/?tab=cli)
  Windows passed the original launch gate in the third cohort.
  [Kiro](https://kiro.dev/docs/cli/installation/) Windows publishes MSI assets;
  the x64 cabinet route passed preparation. ACP startup remains unverified.
  The fixed Kiro 3.11.1 index has no Windows ARM64 artifact; this does not establish
  a permanent product-wide exclusion.

Reviewer confirmation is required for vendor-unsupported exceptions and the
applicable Raven host boundary. Missing routes, missing host environments,
unsupported vendor tuples and unexecuted cases remain distinct blockers.

## Remaining release gates

Complete native testing and independent result review before expanding the release list. Verify the selected libc/native
digest and runtime/cache identity on the actual host. Preserve original Connect,
authentication, Retry, Raven handoff and Model behavior; installation completion
does not require an authenticated model response.

The [acceptance plan](local-agent-installation-acceptance.md) specifies recovery,
duplicate, permission and UI checks. Browser terminal re-detection and normal
enabled-add/model readiness remain separate missing evidence. Active-reader
leases, bounded receipt/quarantine/generation cleanup and the private ZIP helper's
Python-version compatibility remain disclosed limitations. No merge or automatic
merge is authorized by this document.
