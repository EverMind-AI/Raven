# Local third-party agent installation contract

The installation surface covers the sixteen local third-party presets. Mira routes,
MiroThinker, Raven's own agents, remote machines and arbitrary user commands are not
installation targets. It never configures models or providers, authenticates an
agent, or implicitly calls Connect.

A successful installation returns the card to Raven's original connection controls,
including its plus/Connect action, authentication guidance, Retry and Model settings.
A missing Agent credential or model configuration does not turn installation success
into failure or require a second installation. Existing credential-state rules are
unchanged; installation does not force a Connect button over an original auth state.
No automatic setup endpoint, model configuration sharing, fee notice or additional
confirmation is introduced.
The installation completion label yields to the original connection or test state,
so sign-in refusals, Retry, Hand it to Raven and model controls are not masked by
a stale installation-success message. The installation result itself stays successful.

## Current contract

`subagents.install` accepts only `{ "preset": "qwen_code" }`, using the canonical
preset key. Additional commands, URLs, paths and machine parameters are rejected.
The operation is independent of an agent loop and works without configured models.

`subagents.list` exposes an optional, nullable `installation` object. New servers
return capability and reason, installation method, candidate version, nullable
preparation verdict and nullable operation. Missing or null installation metadata
means an older server; a method-not-found response also restores the manual path.

The production acceptance set is empty. Until a target tuple is accepted every local recipe
reports `blocked` with reason `execution_unavailable`, `prepared: null` and
`operation: null`; an install request returns `started: false`. Such requests start no installer process,
download, environment change or configuration write. A blocked or manual
recipe never counts as completed one-click installation.

An operation's wire states are `queued`, `running`, `succeeded` and `failed`, with
`preflight`, `install` and `detect` phases. Installation success, a static availability
probe, ACP negotiation and a real prompt are distinct results. In particular,
`attention` can mean installed but not verified. Authentication remains outside
installation, and `prepared: null` means unknown rather than false.

## Candidate inventory

Versions below are distribution candidates, not platform acceptance results. Every
declared OS/architecture/libc combination still needs isolated installation evidence.
Native candidates below are pinned to read-only publisher manifests; unsupported formats or ownership models remain blocked.
Package Node constraints are supplemented by documented runtime restrictions; the
MiniMax Node 24 branch consequently starts at 24.2 rather than 24.0.

| Preset | Candidate | Runtime requirement | Required acceptance work |
|---|---|---|---|
| `claude_code` | `@agentclientprotocol/claude-agent-acp@0.117.1` | Node >=22 | Prepare the actual adapter/SDK runtime; shared cache locking must outlive the downloader. |
| `codex` | `@agentclientprotocol/codex-acp@2.14.1` | Node >=20, including the adapter dependency `open@11` | Validate reviewed Codex 0.177.4 native artifacts; do not substitute an unrelated global CLI. |
| `opencode` | `opencode-ai@1.18.25` (V1) | Installer policy Node >=20; package declares no engine floor | Preserve the selected series; V2 uses a different package and standalone Windows assets. |
| `hermes` | HermesBundled 1.0.6 macOS ARM64 ZIP | macOS >=13 policy; packaged Python/ACP; existing Bash/Git | Extract only the CLI payload. Linux AppImage and Windows MSIX activation remain unreviewed. |
| `openclaw` | `openclaw@2026.12.13` | Node >=24.16 <25 or >=26.1 plus SQLite compatibility | Select npm-version-specific script approvals; never start or register the gateway. |
| `minimax_code` | `@minimax-ai/code@0.8.8` | Node >=22.19 <23 or >=24.2 <27 | Optional/native SQLite dependencies, required scripts and Windows acceptance. |
| `dsh` | `@deepseek-ai/dsh@0.3.0-rc.3` | Node ^24.22.3 or >=26.13.1 | Approve the RC policy, native assets and `--profile acp` compatibility. |
| `antigravity` | Native 1.5.32, fixed GCS URL/SHA-512 | Matching OS/architecture/libc artifact | Extract `antigravity` and expose `agy`; never run `agy install`. Windows activation remains unverified. |
| `github_copilot` | `@github/copilot@1.0.128` | Documented Node >=22 | Prebuilt platform package and `copilot --acp`; no required root install script. |
| `qwen_code` | `@qwen-code/qwen-code@0.30.5` | Node >=22 | First npm chain sample; it does not replace the other fifteen acceptance gates. |
| `codebuddy` | `@tencent-ai/codebuddy-code@2.191.3` | Documented Node >=18.20, candidate verification pending | Validate runtime requirements and `codebuddy --acp` working-directory behavior. |
| `qoder` | `@qoder-ai/qodercli@1.1.114` | Node >=20.9 | Preserve `qodercli`; native alias unverified, Windows ARM64 unsupported. |
| `grok` | `@xai-official/grok@1.0.112` | Node >=20; Linux glibc >=2.28 | Required postinstall and platform assets; musl is unsupported. |
| `kimi_code` | `@moonshot-ai/kimi-code@2.10.1` | Node >=24.15 | Current distribution, not legacy Python; Windows terminal/non-interactive checks pending. |
| `kiro` | CLI 3.11.1 fixed ZIP URL/SHA-256/size | GNU Linux x64 glibc >=2.34, ARM64 >=2.39, else reviewed musl fallback; macOS policy >=13 | Extract `kirocli/bin/kiro-cli`; no bundled install script, MSI, desktop or service activation. |
| `pi` | `@earendil-works/pi-coding-agent@1.10.0` plus `pi-acp@0.0.36` | Node >=22.19; external Pi >=0.99 | Both stages, nested PATH resolution and adapter-cache safety. |

Each recipe records its primary documentation URLs in `installer.py`. The exact npm
metadata endpoint is `https://registry.npmjs.org/<package>/<version>`; absence of an
`engines`, `os` or `cpu` field is not evidence of universal compatibility.

## Execution acceptance gates

The executor must use a user-writable npm prefix without changing shared shell
configuration. Existing PATH entries keep priority; an explicit configured PATH
must not be silently replaced. Probe, Connect and nested Pi must resolve the same
installation. Existing conflicting installations block rather than being overwritten.

Downloads and installers need bounded logs, classified errors, duplicate-request
coalescing and shared-target locking. Existing npx downloads can outlive their
waiter: a waiting timeout is not a stopped download, and must not release a second
writer. Cross-process and crash safety require proof before adapter installation
is enabled. This contract does not promise a persistent job queue or universal
hard cancellation.

## Guarded execution

`InstallationService` holds in-memory attempt records and coalesces repeated starts.
Execution requires an explicitly accepted preset/OS/architecture tuple; candidate
metadata does not populate that acceptance set. Execution acceptance further binds
the Linux libc name and exact version, plus the selected publisher algorithm/digest
for native payloads. Legacy platform-only keys cannot enable execution. A configured row must still match
its canonical kind, command, working directory and execution environment. Renaming
alone is harmless; an old adapter pin or custom launch must not borrow a canonical
preparation verdict. Existing entries and explicit PATH overrides block conflicting
installations rather than being rewritten.

The npm runner checks an already available Node runtime, installs into this Raven
home's user prefix, and verifies package name, exact version and executable. Success
is published only after rechecking the refreshed launch PATH. Subsequent status
reads recheck artifacts and the cached effective PATH without running a login shell.
An existing managed version mismatch is not an implicit upgrade request.

`utils/install_process.py` starts a detached worker whose resource lock covers the
real installer. POSIX installers inherit the locked file descriptor, so killing
either Raven or its worker cannot free the resource while the downloader lives.
Windows uses a gated launcher assigned to an existing kill-on-close JobObject;
native Windows acceptance remains outstanding. Waiting workers recheck completion
under the lock. Normal npm attempts have a deadline and a stop marker for host
shutdown; npx downloads retain their existing continue-to-completion behavior.
An inaccessible npx cache now fails closed instead of attempting an unlocked fetch.

The mirror-prefix path in `utils/mirrors.py` uses the same worker transaction:
manifest preparation, exact-cache reuse or tag update choice, npm execution,
package/bin checks and atomic completion publication occur under its stable
download lock. Registry selection stays outside the transaction; the mirror
registry is passed only to npm, never to the agent's environment. Legacy
`install.pid` files are waited on before starting a worker for compatibility.
The mirror is tainted before its first in-place write. A failed or interrupted
update cannot fall back to the old `.installed` marker, even if the top-level bin
survives: dependencies may already have changed. Only an untouched target from a
failure before mutation, or a new successfully validated transaction, can be reused.

Cache paths are canonicalized against the actual launch directory and the launch
environment's home, so different backend working directories share one resource.
The public cache status and early-return check require real package metadata and
declared bin files, not just npm's root manifest. An active writer always prevents
that early return. A lock-owned pending marker survives a failed or interrupted
fetch until a successful, validated attempt clears it; leftover adapter files alone
cannot turn that failed transaction into a prepared target. npm retains ownership
of its root `package.json`. Managed-prefix conflicts are also rechecked inside the worker
lock: two candidate versions cannot both report success by replacing one another.
Name/version identity is checked independently of entry completeness, so a matching
candidate with a missing or nonexecutable entry may be repaired under that lock.
Unknown package ownership, a different version or an external preferred executable
still blocks installation. Managed repairs use the same incomplete-transaction
guard, so a failed repair cannot recycle an earlier success receipt.

Worker specifications and receipts remain private execution evidence. Terminal
receipt retention is not yet bounded; safe collection must not remove a live or
unconsumed worker record. Native Windows regression is still required because the
worker also changes the existing Connect prefetch path; an empty automatic-install
acceptance set does not isolate that existing path from the worker changes.

Temporary worker specifications contain arguments and target paths, never an
environment dump. Receipts and bounded, redacted output are execution evidence,
not a persistent task queue. A shared web-service owner set keeps overlapping
generations from cancelling each other's attempts. No real platform tuple has
been enabled merely because a fake-process test passed.

Tests use mocked installers before any real-download authorization. Acceptance
requires the actual binary/version/target directory, automatic environment refresh
and unchanged Connect behavior on every advertised target. Manual instructions,
unit tests and vendor platform declarations do not replace real installation
evidence. System dependency installation, shared environment changes, real agent
downloads and PR publication require separate authorization.

## Connector installation lifecycle

The existing Install control uses a separate source `install(row)` call carrying
only the canonical preset. It does not use the Connect mutation path, authenticate,
change enable/configuration, select a model, or send a test prompt. Only local
third-party presets with `availability=auto` offer the automatic action; an older
backend or a blocked/manual/excluded row keeps its existing instructions. Instructions
remain a fallback and do not count as implemented automatic installation.

Queued/running operations disable duplicate presses. `started=false` with an
existing operation continues the same watch. Failed operations show the worker's
reason and offer Retry when retryable. A configured and enabled row with a missing
entry can use the same repair action without being disabled or rewritten.

The store polls only installation fields. It preserves probe health, menus, drafts,
configuration, enable flags and the sheet epoch. After each observed terminal operation,
one successful automatic recheck refreshes the login environment and probes again;
a failed recheck can be retried. The recheck merges detection fields only for the
matching operation and yields to a newer user probe. It never automatically connects.
Sequence guards reject stale reads from before a start or reconnect. A lost start
reply triggers reconciliation rather than inventing a worker failure. Polling survives
closing the page; a fresh list on reopen discovers ongoing operations. A reconnect
invalidates old polling responses and reconciles again without remounting a form.
A new transport or successful handshake forgets only the install method's remembered
`-32601`, allowing an upgraded gateway to recover.

Browser behavior is exercised with fake sources and fixture RPCs. The default offline
library returns a blocked installation result, while tests supply queued/running,
success, failure, retry and repair data. Production execution acceptance stays closed
until the later recipe and platform gates pass. No fake-source result establishes
that an Agent really installed on any operating system.

An observed installation row's ordering and terminal deduplication belong to its
source and gateway session. The first authoritative read in a new session accepts
that session's operations even when its clock is earlier. A same-session resume
retains terminal deduplication; responses from the previous session cannot publish.
The terminal recheck reconciles installation metadata independently of its probe
fields. A replacement operation started by another tab is followed, while the
previous operation's detection is never assigned to it. Manual and automatic probe
publications share request ordering, so an earlier reply cannot replace a newer
published detection. Late manual lists still merge configuration and menus while
preserving newer probe fields and the existing form epoch.

A directly launched CLI already reported ready or needing attention keeps Connect
when Raven has no preparation evidence. An explicit missing entry or `prepared=false`
can still offer repair, and an npx interpreter being present does not establish
that its adapter is prepared. Manual instructions remain separate from this action.


## npm and adapter stages

The non-native candidates have executable installation stages behind the unchanged,
empty production acceptance set. A fake successful stage is not a real installation
result. The native paths are described separately below; their real platform acceptance remains closed.

| Preset | Script policy | Additional runtime checks and limitations |
|---|---|---|
| Claude Code | Ignore dependency lifecycle scripts | Adapter 0.117.1, SDK 0.3.341, SDK manifest and platform-native `claude` artifact. A global Claude CLI is not substituted. |
| Codex | Ignore scripts | Adapter 2.14.1, reviewed Codex 0.177.4 JS launcher and native platform alias/vendor executable. Another resolved patch fails validation pending review. |
| OpenCode | Allow the selected package postinstall | Preserve V1 1.18.25 and its installed `bin/opencode.exe`, including on POSIX. Existing other-series executables block replacement. V2 is not silently selected. |
| OpenClaw | Allow reviewed package/native-build names | Keep Node >=24.16 <25 or >=26.1; disable inherited update/Bun-launcher context. Do not invoke onboarding, doctor migration or gateway startup. Unreviewed npm-12 scripts fail closed. |
| MiniMax | Allow code, SQLite and ripgrep scripts | Keep the complete Node union. Linux SQLite prebuilds require glibc >=2.29 on Node 22/24 and >=2.34 on Node 25/26. Missing compilers/prebuilds remain failures, not automatic system-package installation. |
| DSH | Allow reviewed native-binding scripts | Keep the RC pin, Node ^24.22.3 or >=26.13.1, and canonical `--profile acp`. Native add-on and platform acceptance are outstanding. |
| GitHub Copilot | Ignore scripts | Require the actual selected prebuilt `@github/copilot-<platform>-<arch>` executable, beyond the npm loader. Authentication stays separate. |
| Qwen Code | Ignore scripts | Require `qwen`, `cli-entry.js` and `cli.js`; Node >=22. Additional optional platform capabilities require real acceptance. |
| CodeBuddy | Ignore scripts | Preserve `codebuddy` and its ACP command. Node >=18.20 is the documented floor, supplemented by npm engine-strict checks; native/PTY behavior remains unverified. |
| Qoder | Ignore scripts | Avoid the official global postinstall's `configure-path` and Windows registry edits. Preserve `qodercli`, its legacy entry, Koffi and Sharp platform files. Windows ARM64 is blocked. |
| Grok | Allow the selected postinstall | Validate the platform `.br` input, POSIX wrapper `bin/grok-native`, its actual linked entry and managed-home versioned/canonical outputs. Preserve runtime user configuration. Linux musl/glibc <2.28 are blocked; native Windows launcher/home alignment remains unverified and blocked. |
| Kimi Code | Ignore scripts | Install the current npm distribution and `dist/main.mjs`. Skip global postinstall takeover of old Python/other shims. Keep Node >=24.15. |
| Pi | Ignore scripts for both stages | Reuse a PATH-preferred Pi reporting >=0.99; prepare only pi-acp 0.0.36. If absent, install the pinned body and then the adapter. An older existing Pi is a conflict and is never upgraded implicitly. |

The environment is private to the installation invocation. It requires already
available Node/npm/npx, includes optional dependencies, enables engine-strict checks
for the resolved dependency graph and never upgrades those tools. npm 9/10 and early
11 use explicit ignore/allow behavior; npm >=11.16 uses the reviewed `allow-scripts`
list with strict checking for recipes that need scripts. npm majors outside 9-12 are
unreviewed. npm's own Node ranges are checked separately: npm 10 needs ^18.17 or
>=20, npm 11 needs ^20.17 or >=22.9, and npm 12 needs ^22.22.2 or ^24.15 or >=26.
The npm-9 path deliberately supports Node >=18 only. OpenCode's Node >=20 value is
an installer policy, not a fabricated package `engines` declaration.

Adapter preparation uses the same mirror selection and npx prefetch paths as
Connect without starting the Agent. Static validation follows Node's nested/hoisted
dependency lookup within the owning installation, validates the reviewed identities
and checks nonempty native artifacts. Status reads recheck those artifacts, pending
markers, active resource locks, the recorded runtime file identity and effective
launch PATH. Pi's preserved executable is checked for the adapter floor at the
explicit installation request, then tracked without launching it during status reads.

A broken known adapter tree is quarantined under its private worker record while
the same downloader lock is held, after pending is marked. This forces npx to fetch
the missing runtime instead of trusting an intact wrapper. Failed or crashed repairs
keep the pending marker; a live child keeps the resource locked. Unknown package
identity and symlinked repair roots are refused. The standard cache and mirror
transaction use the same component checks. This also affects the pre-existing
Connect prefetch path, so native Windows regression remains necessary even while
automatic installation is closed. Quarantined trees increase the importance of the
still-pending bounded, safe worker-record collection; they are not user project data.

Read-only evidence for these policies includes the exact registry manifests linked
by each candidate, the [Claude SDK platform manifest](https://unpkg.com/@anthropic-ai/claude-agent-sdk@0.3.341/manifest.json),
[Codex launcher](https://unpkg.com/@openai/codex@0.177.4/bin/codex.js),
[Qoder postinstall](https://unpkg.com/@qoder-ai/qodercli@1.1.114/postinstall.cjs),
[Kimi takeover entry](https://unpkg.com/@moonshot-ai/kimi-code@2.10.1/scripts/postinstall.mjs),
[Grok postinstall](https://unpkg.com/@xai-official/grok@1.0.112/bin/postinstall.js),
[MiniMax prebuild verifier](https://unpkg.com/@minimax-ai/code@0.8.8/verify-native-install.mjs),
[npm script configuration](https://docs.npmjs.com/cli/v11/using-npm/config/#allow-scripts),
and [Pi's script-free npm installation](https://docs.pi.dev/latest/quickstart).
Only metadata and script text were inspected. No executable release/archive was
fetched and no official installer or Agent was run. Tests use inert local artifacts;
DLL/system-library loading, compiler fallbacks, OS-version limits, runtime self-update
behavior and real authentication/Connect remain acceptance work for each target.

The resource protocol serializes writers; it is not a lifetime read lease on an
already-running Agent. Repair while another Agent is loading files from that cache
therefore still needs real concurrency acceptance before a target is enabled.


### Observation and launch-identity guards

Adapter and mirror-selection observers do not impose a timeout that can leave a
live downloader behind and report a retryable failure. They continue awaiting the
same job beyond the ordinary npm waiting budget. The operation stays running and
duplicate starts keep its id until actual completion. Only a real terminal failure
allows a new retry; no shared npx download is killed to manufacture a terminal state.

Automatic adapter preparation currently requires an already supplied, unambiguous,
absolute process `npm_config_cache`. An omitted, relative or tilde-based value is
`blocked/cache_identity_unproven`, without starting a download. This deliberately
leaves default/project-resolved cache configurations unaccepted rather than
claiming that preparation in Raven home proves readiness in every workspace. It
also applies to Pi's adapter stage before its body can be installed. An absolute
environment cache has precedence over per-project `.npmrc` cache values; tests use
different install/launch directories and conflicting project configs to verify the
physical cache identity. The resolved cache root is recorded and checked again;
changing a cache symlink or environment withdraws preparation. No persistent npm,
project or shared setting is rewritten as a workaround.

Runtime evidence records `node`, `npm` and `npx` roles to their selected PATH entries
and file identity (device, inode, modification time and size). Status compares the
current effective PATH, including an explicit row PATH, with those roles without
executing a version command. A different preferred binary, removal or replacement
makes preparation unknown even when the originally selected file still exists.

The Grok optional packages publish `bin/grok.br` on Linux/macOS and
`bin/grok.exe.br` on Windows. They do not contain the fabricated raw optional-package
path. POSIX postinstall extracts `bin/grok-native` in the wrapper package and links
its entry there; it also creates managed-home versioned and canonical executables.
Those outputs are required in addition to compressed input. The official Windows
postinstall leaves its Node bootstrap in place. The install-only home used here has
not yet been proven to match that bootstrap's runtime home, so that target remains
explicitly `platform_unverified` even if a test acceptance set includes it. Fixtures
model these published layouts independently of the validator; inventing a raw
optional-package binary cannot repair a missing extracted entry.


## Native payload transactions and the sixteen-row implementation matrix

`native_assets.py` records fixed versioned URLs, SHA-256 or SHA-512, known sizes,
archive/layout bounds and tuple selection. Installation does not refetch a mutable
latest manifest. The pinned candidates came from these read-only sources:

- Antigravity's [official bootstrap text](https://antigravity.google/cli/install.sh)
  names the [platform manifest service](https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json).
  Version 1.5.32's version/build URL and SHA-512 are recorded for Linux glibc/musl
  x64/ARM64 and macOS x64/ARM64. Only the tar payload is extracted; `agy install`
  and its shell configuration step are never called.
- Kiro's [official installer text](https://cli.kiro.dev/install) and
  [stable version index](https://prod.download.cli.kiro.dev/stable/index.json)
  identify 3.11.1 ZIP hashes/sizes, GNU/musl variants and universal macOS.
  The `kirocli/bin/kiro-cli` path comes from the vendor's archive install contract.
  Raven does not run that archive's `install.sh`, a DMG, MSI, updater, or setup.
- Hermes's [stable macOS feed](https://hermes-assets.nousresearch.com/releases/darwin/stable/stable-mac.yml)
  fixes the 1.0.6 ZIP URL under `rc.1-v1.0.6`, SHA-512 and size (912,673,152 bytes).
  The CLI payload prefix, relative launchers and Python/ACP contract were read from
  the [pinned build configuration](https://github.com/NousResearch/hermes-agent/blob/bfc3c81caa2837c53baa6930c3c9a458b1c0acc0/apps/desktop/BUILDING.md)
  and its payload/launcher builders. Raven extracts only
  `Hermes Agent.app/Contents/Resources/agent-payload/`. It requires `bin/hermes`,
  the payload manifest, contained interpreter/site-packages and ACP extra.
  The source installer would acquire managed tools and has PATH/gateway branches,
  so it is not used. The Linux AppImage and Windows MSIX are not treated as ZIP CLI
  payloads or marked installed merely because their feeds exist.

`utils/native_install.py` streams the bounded body to a private file and verifies
its publisher pin before parsing. Redirects stay on the pinned HTTPS origin.
It enforces archive/member/expanded bounds, preflights the actual ZIP central-directory
count (including ZIP64), and extracts files without `extractall`. Preflight and
extraction share one open file and Python's end-record selector, including ZIP64
records whose legacy fields are not saturated. Limits apply to the selected
count, size and offset before `ZipInfo` allocation, then to the actual streamed
directory entries. Only single-disk, contiguous central directories and fixed-size
ZIP64 end records are supported; extended, prefixed and ambiguous layouts fail
closed. This uses a private standard-library parser, so supported Python upgrades
must retain the directory-selection contract tests. Absolute, drive,
backslash, traversal, duplicate, special, hard-link and escaping-link members fail
closed. Bounded PAX path overrides pass the same checks; sparse/oversized extensions
are rejected before reading their bodies. Only reviewed internal symbolic links are
allowed. Modes are sanitized and the selected entry receives executable permission.
No payload code runs during download, checking or publication.

The common resource-owning worker covers the whole native transaction. Data lives
under `<raven_home>/tools/native/<preset>/`, while only that preset's command link
is created in `<raven_home>/tools/native/bin/`. The captured launch environment
appends that directory after the user's PATH and managed npm entries; no shared shell
profile is written. Explicit PATH values must already include it. External preferred
executables, unowned links, different versions/digests and redirected managed paths
are refused. The worker validates the published ownership record and actual entry
before success. A missing link can reuse a validated generation after a permission
failure or interrupted publication. Corrupt/missing entries are never repaired by
modifying a published generation in place. A changed existing entry is preserved
as a possible self-update rather than silently downgraded.

The following table describes implemented paths, not successful real installations.
Every production acceptance tuple is still closed. Manual instructions, blocked
routes and local inert fixtures do not count as completed one-click installation.

| Local preset | Implemented path | Explicit tuple/dependency gaps |
|---|---|---|
| Claude Code | Pinned npx adapter + SDK/native artifacts | Existing absolute process cache required; default/project cache and real OS acceptance pending. |
| Codex | Pinned npx adapter + reviewed Codex native runtime | Same cache guard; another resolved runtime patch and real OS acceptance are unaccepted. |
| OpenCode | Managed npm V1 1.18.25 and existing `opencode` entry | No implicit V2 selection/replacement; native asset/OS smoke pending. |
| Hermes | Pinned macOS ARM64 ZIP, contained Python/ACP CLI payload | Linux AppImage, Windows MSIX, Intel macOS and real bundle startup remain unaccepted. |
| OpenClaw | Managed npm with Node union and script policy | Node/npm/SQLite requirements; no onboarding, gateway or real OS acceptance yet. |
| MiniMax | Managed npm + required SQLite/script policy | Node union and ABI/glibc checks; compiler fallbacks and native Windows remain unverified. |
| DSH | Managed npm RC + native-binding policy | RC/Node interval, native toolchain and real platform startup not accepted. |
| Antigravity | Fixed tar/SHA-512, binary extraction and private `agy` link | Windows activation, precise library floors, self-update and real startup remain unverified. |
| GitHub Copilot | Managed npm loader + platform executable | Optional/native platform artifacts and authentication/Connect smoke pending. |
| Qwen Code | Managed npm with exact candidate and JS entries | Node/dependency/platform smoke pending; it is not the only validated fake path. |
| CodeBuddy | Managed npm with canonical entry and no install scripts | Runtime floor, native/PTY behavior and ACP working directory still need real acceptance. |
| Qoder | Managed npm compatibility entry + Koffi/Sharp artifacts | Windows ARM64 blocked; native loading and compiler/system-library fallbacks unverified. |
| Grok | Managed npm with `.br`, real POSIX outputs and isolated installer home | Linux musl/old glibc blocked; Windows launcher/home alignment explicitly blocked. |
| Kimi Code | Current npm package, canonical `kimi`, takeover scripts skipped | Node >=24.15 and real terminal/platform behavior need acceptance. |
| Kiro | Fixed 3.11.1 ZIP with GNU/musl/universal-mac tuple selection | Native Windows/MSI blocked; CLI v3 migration, libraries and actual ACP flag acceptance pending. |
| Pi | Preserve compatible user CLI or install body, then pinned adapter | Absolute cache required; nested runtime PATH, native OS and real Connect still need acceptance. |

No installer selects a provider/model, logs in, opens a browser, installs a system
package or launches an Agent. Post-installation source detection and original Connect
are separate. Upstream first-run state/link migration and background self-update
behavior remain real-acceptance questions; a changed native entry invalidates its
prepared verdict without executing `--version` from a status read.

Published native generations are retained to avoid deleting files a reader may
still use. Hard interruption can leave unpublished private staging directories;
worker receipts, quarantined SDK trees, published generations and those orphan stages
do not yet have a proven bounded collector. This is an explicit remaining storage
and reader-lifecycle limitation, not a claim that retention is solved. Native Windows,
untested signed-artifact layouts, dynamic loading and runtime behavior require
separate real acceptance. Earlier isolated Linux preparation/initialize evidence
is summarized below; it does not establish authentication or normal Connect success.


## Observed acceptance and remaining review

An isolated Linux x64/glibc 2.39 run with existing Node 22.24.0/npm 10.9.9 recorded
real installation preparation and raw ACP initialization for twelve presets:
Claude Code, Codex, OpenCode, MiniMax Code, Antigravity, GitHub Copilot, Qwen Code,
CodeBuddy, Qoder, Grok, Kiro and Pi. These are developer observations, not final
independent approval of the complete feature. Raw initialization did not send an
authentication request, create a session or send a model prompt.

OpenClaw, DSH and Kimi Code were blocked by the available Node runtime; Hermes was
blocked because its reviewed relocatable payload requires macOS ARM64. No missing
system dependency or runtime was installed to manufacture a pass. Other OS/ABI
combinations, native Windows job ownership, real login, normal Connect and a real
model reply remain unverified by that run. The final browser interaction was
accepted by the requester; the automated Qoder login-refusal/Retry/Raven-handoff/Model
checks use controlled fixtures rather than a real authenticated Qoder account.

The initial real batch received a written independent review, but no valid final
second-batch or complete release-acceptance verdict was recorded. The final UI
refinement has local regression coverage and user acceptance, not a replacement
independent code review. Production acceptance remains empty until explicit tuple
approval. Active readers versus adapter-cache repair, bounded artifact collection
and private ZIP parser compatibility across Python versions remain disclosed gaps.
