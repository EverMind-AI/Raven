# Local third-party Agent installation acceptance

This is the acceptance procedure and its original host plan. For current results,
the complete sixteen-Agent/eight-tuple matrix and remaining blockers, see
[platform acceptance](local-agent-installation-platforms.md). Older Node-limited
plan rows below are historical eligibility notes, not current test outcomes.

## Physical-host workflow

The `Agent installation acceptance` workflow is explicitly activated by adding the
`agent-install-acceptance` PR label after source/plan review. It runs only for a
public same-repository PR and checks out the exact labeled head. The label
authorizes that head only: subsequent pushes do not trigger new real downloads.
After another reviewed change, remove and re-add the label to test the new head.

For a source-reviewed Windows Grok startup investigation, the separate
`agent-install-windows-grok` label runs only that one case using the same setup,
original command and unchanged 30-second initialize budget. Its records are
explicitly diagnostic and cannot satisfy the complete 64-cell aggregate. Capture
bounded redacted stderr, owned process images and bootstrap file sizes before
closing a failed client; preserve the original failure if observation is unavailable.
Ordinary CI and its coverage gate must pass before either real-download label is
applied. A diagnostic result never enables a production target or replaces a
failed historical cohort.

Only that explicit diagnostic mode may follow a failed original Grok launch with
a warm comparison using the PR base and a direct-native control. The comparison
checks the base SHA, imports its ACP client in a fresh interpreter and repeats
the original command in the same workspace with the same private environment.
It records the response or exception separately. It cannot prove cold-start
equivalence. First confirm the original client closed and
the canonical private EXE still hashes to the prepared candidate; preserve all
canonical arguments and the vendor bootstrap's npm-management environment flag.
The control sends only initialize with the same 30-second budget and records its
own response/image/hash. It cannot replace the original failure or approve a
platform, and its already-warmed state prevents attributing a success to the
wrapper layer alone. No shared Connect, user home or authentication setting is
changed by this test-only comparison.
Unexpected ordinary control errors remain nested and cannot replace the original
failure; cancellation still propagates instead of being converted into evidence.

All sixteen presets run as separate jobs on four fixed standard runner classes:
Linux x64/ARM64 glibc, macOS ARM64 and Windows x64. Each job has fresh process/home,
cache and payload storage, avoiding sixteen retained trees on one 14 GB runner.
The frozen default dev group and dev extra use Python 3.12.13, with an actual
native-import smoke check; Node is pinned to 26.13.1. No all-extras environment,
larger/paid runner, system-dependency installer or shared workstation is used.
The Linux Hermes job extracts squashfs-tools into runner-local storage if missing.
Windows Hermes and Kiro include their future private bin in the configured PATH.

Each case preconfigures a disabled canonical row with an explicit private PATH
before recording the configuration baseline. The PATH includes the selected
runtime and future managed npm/native bin directories. Installation, configured
status, passive probe and original SDK launch all use that same row. The real
login-environment refresh remains enabled; initial, refreshed-default and effective
runtime selections are recorded separately. This tests the existing configured-PATH
profile, not every host's default catalog/registry PATH. In particular, Windows
registry PATH entries can precede a runner's process-only Node setup; a drift
refusal from a different initial profile remains a failure, not a successful install.

Preparation records and the two SDK initialize records use separate paths.
Only bounded JSON/hash/diagnostic evidence is retained, for seven days; downloaded
payloads stay in ephemeral runners and are not uploaded. The strict aggregate
requires all 64 actual preparation cells and eight SDK initialize records at the
same source head. Windows Grok, Antigravity, Hermes and Kiro additionally require original-launch initialization
with its actual native job image, reported version and payload hash recorded. Its
installation and this launch verdict stay separate: missing authentication cannot
turn successful package preparation into an installation failure. Missing, stale,
skipped, blocked and failed cases never count
as passing. A preparation pass is not a general Agent startup or authenticated
Model response. Independent release approval is separate from this aggregate.

The Windows Grok installer uses a child-only `GROK_HOME` inside the actual nested
platform package, preparing both compressed input and extracted executables. The
original launcher and launch environment remain unchanged. On an explicit later
Connect, the vendor bootstrap may populate its usual user-home executable from
those local bytes. Acceptance retains an existing private vendor config, verifies
installation/repair preserve it, and observes the actual owned native process at
initialize. It also moves one private generated executable aside and verifies a
real same-version install restores it; no user executable is removed or replaced.

The Windows raw Antigravity candidate also uses its original canonical ACP command,
sends only initialize and observes the endpoint-owned native process image. Its
actual executable must be the private managed alias and match the fixed publisher
digest and reported version. Target/config checks follow initialization. Failure
of that separate launch gate does not rewrite a successful preparation result;
it prevents platform acceptance. No agy install or setup/service action is called.

## Scope and release gates

This plan covers all sixteen local third-party presets in the installation
contract. Mira, MiroThinker, remote/own/custom Agents, model/provider configuration,
credentials, paid requests and automatic authentication are outside this scope.
No test sends an Agent a prompt, starts a gateway/service or runs onboarding.

A plan, successful unit tests and real installation evidence are separate from an
independent acceptance verdict. Real distribution downloads require explicit operator
authorization and an isolated test environment. Preserve the source/runtime snapshot
for each result; a completed test runner does not imply reviewer approval.

The production `accepted_targets` set starts empty. A test process may instantiate
`InstallationService` with exactly the selected preset's current host tuple. This
does not enable production execution and does not replace the installer, its
worker, network client, integrity check or target validator with fakes. Production
tuples may be enabled only after the corresponding real evidence and independent
review. Untested tuples remain blocked and are listed in the PR.

Follow repository publication rules and the PR template. A PR must disclose missing
acceptance and review evidence; publishing it does not approve a production tuple.
Track actual CI and automated-review results rather than assuming a configured
workflow ran. Merge or auto-merge requires explicit maintainer authorization.

## Recording a baseline

Record the host OS, architecture, libc, exact Python/Node/npm executables, source
hashes and UTC timestamps for every run. Missing runtimes or disk capacity are
blocked results, not permission to install dependencies or change shared settings.
A previous machine's runtime or file count is not a new run's baseline. Source
changes invalidate affected evidence; identify what was retested and why.

## Isolation and execution contract

1. Create a dedicated run directory outside the repository, with separate per-Agent
   child homes, Raven homes, absolute npm caches, workspaces and evidence files.
   Never use the user's actual Raven configuration or workspace as a test fixture.
   Preserve the artifacts until review; do not remove a live worker's files.
2. Reuse existing uv/Python/Node/npm executables. Do not install project or system
   dependencies, upgrade tools, edit shared shell profiles, mutate shared npm
   configuration, register services or replace user CLIs. A missing prerequisite
   is a recorded blocked result, not permission to install it.
3. Construct an explicit child environment rather than inheriting credentials.
   Its HOME, XDG paths, RAVEN_HOME, TMPDIR and npm user/global configuration paths
   point inside the run directory. Its npm cache is absolute and private. Use a
   controlled PATH containing existing tools and the private managed bin paths;
   do not source the user's login profiles. Keep required network/proxy transport
   settings without copying tokens, model keys, SSH agents or Git credential
   helpers. Logs must not dump the complete environment.
4. Use the existing `capsh --drop=cap_dac_override,cap_dac_read_search --caps=`
   child prefix for permission checks. This is a capability-reduced process, not
   proof of a separate OS sandbox: the host UID is still root. Start with Qwen's
   script-disabled route. Before running script-enabled recipes, verify that the
   reviewed scripts and their dependency installers stay within the private home;
   if that cannot be established, record the case blocked rather than run it as
   root. An available non-root execution environment is preferable; creating an
   account or changing shared permissions is not authorized by this plan.
5. Use the pinned package/version or native URL/digest already in the recipe.
   Read and record official metadata, resolved dependencies, integrity fields and
   actual artifacts. A missing release, changed dependency, failed digest or
   unsupported layout is a failure requiring investigation; do not silently pick
   latest, skip validators or substitute a manually installed CLI.
6. Launch real work through `subagents.install` and the existing service/worker.
   Only the test-process acceptance set and isolated environment differ from the
   production path. Record both RPC/list results and actual files. No manual npm
   installation may be used to manufacture a passing installer result.
7. Keep the existing worker deadline (600 seconds) and bounded output. Observe
   shared npx jobs until a real terminal state; an observer budget expiring is
   inconclusive/running, not stopped/failed. Do not kill a shared downloader or
   release its resource merely to finish a test. Run Agents sequentially initially
   to keep network, storage and lifecycle observations attributable.
8. A bounded, non-interactive `--version` check can verify the installed entry only
   after its download/install checks pass. Keep stdin closed, cwd/private HOME
   fixed, output bounded and a 20-second process-group deadline. No login, prompt,
   model selection, auto-update or migration command is an acceptance prerequisite.
   If a CLI performs first-run writes or requires authentication even for this
   check, stop that startup check and record the limitation separately.

## Per-Agent execution matrix

Every row receives an individual evidence record, including blocked rows. The
host column below is a planned eligibility assessment, not a pass/skip count.
All macOS, Windows, ARM64 and Linux musl tuples remain untested on this host.

| Order | Preset and pinned candidate | Installation evidence required | Current host plan and platform limits |
|---|---|---|---|
| A1 | Qwen Code: `@qwen-code/qwen-code@0.30.5` | Real managed npm install with scripts disabled; exact package/version, `qwen` link, static re-detection, warm repeat, repair and original Connect path. | First core-flow subject; Node >=22 is available. Other tuples need their own evidence. |
| B1 | Claude Code: `@agentclientprotocol/claude-agent-acp@0.117.1` | Real npx preparation and actual SDK/platform runtime components; capture resolved SDK version and workspace cache identity. A global Claude CLI is insufficient. | Node >=22 available. Only absolute private process cache accepted; default/relative/project cache remains blocked. |
| B2 | Codex: `@agentclientprotocol/codex-acp@2.14.1` | Real adapter preparation with its published `@openai/codex` dependency `^0.177.3`; record actual resolution and verify that the native package has the same resolved version and host suffix. | Node >=20 required. Compatible 0.177.x patches are accepted; missing files or a mismatched native version are not. Existing Connect caches are not subjected to the installation-only validator. |
| B3 | Pi: `@earendil-works/pi-coding-agent@1.10.0` + `pi-acp@0.0.36` | Real two-stage installation, nested Pi PATH and exact adapter target. Also preserve a compatible CLI from an earlier private installation and prepare only its missing adapter. | Node >=22.19 available. During isolated acceptance, do not use or alter the operator's pre-existing Pi; test product reuse with a separate compatible fixture installation. Absolute adapter cache required. |
| C1 | GitHub Copilot: `@github/copilot@1.0.128` | Real script-disabled managed npm route and platform executable, not only the JS wrapper. | Node >=22 available. Authentication/subscription and ACP authorization are separate, untested results. |
| C2 | CodeBuddy: `@tencent-ai/codebuddy-code@2.191.3` | Exact package, `codebuddy` entry, runtime metadata and workspace lookup; scripts remain disabled. | Node >=18.20 available, supplemented by engine-strict resolution. PTY/native/runtime behavior remains conditional. |
| C3 | OpenCode: `opencode-ai@1.18.25` | Reviewed script-enabled V1 install and actual native entry; preserve V1, do not replace it with V2. | Node >=20 available. Run only after script containment review; standalone Windows/V2 is outside this candidate. |
| C4 | MiniMax: `@minimax-ai/code@0.8.8` | Real script policy, required SQLite/ripgrep artifacts and `mcode` entry. Compiler fallback must not trigger system installation. | Node >=22.19 <23 or >=24.2 <27; current Node/glibc fit the declared prebuilt path. Scripts/toolchain/ABI still need actual acceptance. |
| C5 | Qoder: `@qoder-ai/qodercli@1.1.114` | `qodercli` compatibility entry and real Koffi/Sharp components, not a guessed alias. | Node >=20.9 available. Script containment first; Windows ARM64 remains blocked. |
| C6 | Grok: `@xai-official/grok@1.0.112` | Actual `.br` input, postinstall-produced `grok-native`/links and versioned outputs in the private GROK_HOME. | Node >=20/glibc >=2.28 available. Postinstall containment first; musl/old glibc unsupported, Windows home alignment blocked. |
| D1 | Antigravity: native 1.5.32 | Real fixed Linux x64 tar, publisher SHA-512, bounded extraction, immutable generation and private `agy` link. Never run `agy install`. | Linux glibc candidate exists. Dynamic libraries and bounded startup are separate checks; Windows remains unaccepted. |
| D2 | Kiro: CLI 3.11.1 | Real fixed Linux x64 GNU ZIP (141631000 bytes), SHA-256, `kirocli/bin/kiro-cli` and private link. Never run bundled installer/setup. | glibc 2.39 meets x64 >=2.34. Record dynamic loading and v3 first-run limitations; no MSI/service activation. |
| E1 | OpenClaw: `openclaw@2026.12.13` | Real npm/script/SQLite/native acceptance and entry; no onboarding or gateway startup. | BLOCKED here: needs Node >=24.16 <25 or >=26.1. Do not upgrade/install Node. Other platform tuples remain pending. |
| E2 | DSH: `@deepseek-ai/dsh@0.3.0-rc.3` | Exact RC, native binding artifacts and canonical `dsh --profile acp` launch shape. | BLOCKED here: needs Node ^24.22.3 or >=26.13.1. RC and compiler/platform limits remain explicit. |
| E3 | Kimi Code: `@moonshot-ai/kimi-code@2.10.1` | Current npm distribution and `kimi` entry; no legacy Python substitute or completion/PATH takeover. | BLOCKED here: needs Node >=24.15. Native terminal/Windows behavior remains pending. |
| E4 | Hermes: bundled 1.0.6 | Real macOS ARM64 pinned ZIP/SHA-512, contained Python/ACP payload, manifests and `hermes` entry; no desktop installer/bootstrap. | BLOCKED here: reviewed route requires macOS ARM64 >=13 with existing Bash/Git. Linux AppImage, Intel macOS and Windows MSIX stay unaccepted. |

## Core cases and acceptance observations

The first Qwen run must record C01-C08 before extending to more recipes. Reuse
existing independent regression evidence for fake failure/concurrency cases; label it
historical rather than implying those cases were repeated against real releases.

| Case | Action | Required observation |
|---|---|---|
| C01 | Read the original preset and probe before install. Snapshot private config and runtime files. | Missing actual target is distinguished from installed `node`/`npx`; no model, credential or enable changes. |
| C02 | Submit two overlapping real install RPC calls. Observe list/status. | First starts; second has `started:false` and the same running operation ID. See queued/running before a truthful terminal state; only the resource-owning worker writes. |
| C03 | Let the real worker install and validate. | Actual selected package/version/components match, no pending marker, no live writer, service reports `succeeded` and `prepared:true`. An exit-zero npm process alone is insufficient. |
| C04 | Refresh the real launch environment, re-detect once and resolve the entry from a separate private workspace. | Probe and eventual Connect select the same managed CLI or adapter cache. `attention` is acceptable for installed-but-unverified ACP; it is not handshake success. |
| C05 | Request installation again and reopen the scoped service/listing. | Intact target is reused without another package download, version change or config change. A new service's unknown `prepared` is recorded rather than fabricated as true. |
| C06 | Inspect the original Connect/add path and preserve the private roster during installation. | The normal enabled-add gate sends a real prompt. Do not invoke it within no-prompt acceptance, replace its guard, or count a forced add as normal Connect success. Record normal Connect as not_run pending authorized credentials/prompt testing. Canonical command, cwd and environment must survive installation. |
| C07 | In a separate private test installation, make only the managed entry unavailable and retry. | Same-version repair succeeds through the real installer and returns a valid actual entry. Preserve user/external/conflicting versions. This is controlled product recovery, not a malformed archive or vulnerability exercise. |
| C08 | Check failure/Retry with a private unwritable destination, then restore its original permissions and retry. | No target is published on preflight failure; classified failure is visible and retry can complete. Drop DAC capabilities for this check. Do not fill disks, corrupt executable packages, modify DNS or interrupt an unrelated download. |
| C09 | Feed the real recorded RPC/list operation transitions into existing frontend state handling; if a local browser session is available, click the real Install surface too. | Install -> progress -> terminal -> one re-detection; preserve original Connect and form drafts. Distinguish recorded-source frontend testing from an actual browser/network E2E run. Missing browser coverage is explicit. |
| C10 | Separately perform bounded version/startup and, only if non-authenticated, the original ACP capability handshake. | Report startup, handshake, needs-auth and untested separately. No live model request or authentication is attempted. Handshake cannot manufacture installation success. |

For later recipes repeat C01-C06 and the bounded entry checks, adding each matrix
row's special component assertions. Apply real recovery C07-C08 to representative
npm/npx/native routes; do not redownload every large payload just to mirror a
previously passed fake-process test. Record the resulting coverage per Agent.

## Order, evidence and pass criteria

1. Reviewer approves this plan and any boundary corrections. Persist environment
   preparation and an initial sixteen-row pending/blocked result matrix.
2. A1: real Qwen core C01-C08, plus C09/C10 where available. Developer fixes any
   issue, runs affected regressions and freezes the result for independent review.
3. B: adapter/nested-runtime routes. Verify actual SDK and cache identity before
   accepting any tuple. Preserve compatible private Pi and test missing adapter.
4. C: other eligible npm routes, script-disabled first. Each script-enabled route
   passes containment/prerequisite review before execution. Stop that Agent on
   compiler/system dependency demand, unavailable release or unsupported payload.
5. D: the two eligible native fixed-asset paths. Keep their digest, archive layout,
   publication, startup and dynamic-library observations separate.
6. E: record real preflight blocking for the four unavailable runtime/platform
   rows without starting a downloader. No cross-platform success is inferred.
7. Independent reviewer checks results, selected retained receipts/files and
   reproducible commands; independently repeats the representative core flow in
   a separate private home. Fixes receive targeted tests and re-review.
8. Enable only the reviewed, evidenced production tuples. Recheck affected
   Python/RPC/frontend contracts and the final acceptance manifest against that
   source hash. Freeze the final branch diff before the publication gates.

Each case records: UTC time, preset/version/tuple, source and runtime hashes,
sanitized command and environment policy, real-vs-fake status, manifest/integrity
and resolved versions, operation sequence, file/entry/cache paths, probe result,
bounded startup/handshake outcome, config comparison, logs, elapsed time and the
independent review result. Keep large/raw artifacts and downloaded executables
outside git. Include only a compact, sanitized summary and reproducible test code
in the PR; never attach credentials, user workspace data or dependency trees.

Result categories are `passed`, `failed`, `blocked`, `not_run` and `inconclusive`.
Stage outcomes (download, preparation, detection, startup, handshake and UI) are
separate. Missing runtimes and unavailable platforms are blocked/not_run, never
passed or completed through manual instructions. A failed runnable core case is
a P6 blocker until fixed or explicitly dispositioned; do not mark P6 complete
because a test harness exited successfully after recording only blocked cases.

Release acceptance requires at least the real Qwen RPC/install/detect core
and preserved Connect contract, real adapter preparation with resolved components, one real native route,
the sixteen-row honest outcome matrix, affected regressions and independent
approval. It does not promise all operating systems or all sixteen successful
installations on one Linux/Node 22 host. The PR must name every untested Agent,
tuple, startup/handshake/UI gap and lifecycle limitation; production remains
blocked for those entries. No remaining runnable failure is silently downgraded
to an unsupported-platform note.

Normal Connect/enable remains explicitly untested because its existing readiness
gate dispatches a real prompt (`subagents.add` in `rpc/methods/subagents.py`).
Configuration-only or forced-add evidence cannot close that gap. The independent
review must explicitly assess this boundary before production acceptance; a plan or test
runner returning without a written verdict is not approval.

The first real batch also exercises an install RPC before any page probe. An
accepted adapter request captures an unknown launch environment once before
deciding whether its cache is usable; status reads stay passive and custom or
unaccepted targets must not cause a shell capture. The Pi preservation case uses
this cold path with a previously installed private body and a missing adapter,
and verifies that only the adapter is prepared.

Execution acceptance now includes a fourth variant field. Linux variants contain
the exact libc name/version, and native variants additionally contain the selected
publisher algorithm/digest. Old three-part keys cannot enable execution. Switching
to musl, another glibc version or different native bytes therefore requires separate
acceptance. Production remains closed pending independent review and the remaining
P6 boundaries; passing a unit test does not enable a production tuple.

The second real batch runs script-enabled OpenCode, MiniMax and Grok through the
same RPC/worker/npm route under existing UID/GID 65534 with no supplementary groups,
inherited/ambient capabilities or new privileges. It reuses the existing Node and
read-only project dependencies. Only the existing Python interpreter/stdlib is
copied into a private read-only runtime; its site-packages link points to the existing
environment so the isolated `-I` worker can import its dependencies. No package is
installed into that runtime, no account is created and no shared permissions change.
The non-root process cannot traverse `/root` or write Raven source files. Its home,
npm prefix/cache, temporary files and configuration remain per-case private.

ACP initialize evidence sends only `initialize` with Raven's existing protocol
parameters to the preset's actual command, then closes its owned process group.
It never sends `authenticate`, `session/new` or `session/prompt`. That establishes
protocol startup/capability evidence, not authentication or normal Connect success.
Browser-backed terminal re-detection remains separate from these stdio checks.

Open lifecycle limitations from P5 remain tracked: active readers versus adapter
cache repair; bounded cleanup of terminal receipts, quarantined SDK trees, native
generations and interrupted private stages; and compatibility of the private
`zipfile._EndRecData` helper across supported Python versions. P6 results do not
automatically close them.
