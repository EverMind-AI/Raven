# Local third-party Agent installation

## Product contract

The existing Connector download icon starts automatic installation for an accepted
local preset. Raven displays progress and failure/Retry, then re-detects once after
the operation reaches a terminal state. Installed Agents retain the original +,
Connect, authentication, connection status, Retry, Hand it to Raven and Model flow.
Installation does not authenticate, send a model prompt, require a successful model
reply or modify providers. The original cards and controls remain in place.

Mira, MiroThinker, remote machines, Raven-owned Agents and custom launch commands are
excluded. A configured preset with no local rows cannot silently install locally.
A canonical catalog entry with no saved configuration can still install locally.

## Ownership and compatibility

Ordinary Connect uses the original `acp_client/npx_fetch.py` prefetch and
`utils/mirrors.py` mirror implementation. It does not import the installation worker,
apply its exact transitive runtime policy, quarantine caches or require portalocker
on a remote node. A warm npx cache retains its existing dependency resolution.
Cache lookup is memoized by relevant environment, launch directory and configuration
identities. An existing explicit-installation lock is respected before Connect
consumes that same cache; this is not a lifetime lease on an already running Agent.

The installation service owns downloads through its worker. It asks the existing
`npm_registry_env` helper only to select a source, without asking the shared launch
helpers to download first. Adapter npm installs use an exact adapter spec and an
explicit private prefix/save policy. Mirror installation and original mirror Connect
use the same `.lock`. The original mirror's update/fallback semantics remain unchanged.

Managed npm/native executable directories are appended after the user's PATH only
when successful receipts and actual entries exist. Merely creating a directory,
a failed installation or malformed receipt does not change launch PATH. An explicit
row PATH keeps its meaning. Queries create nothing and load no installer dependency.

A busy installation resource makes an earlier prepared result unknown, not broken.
It does not replace an existing Agent's Connect controls with repair. Once the
resource is idle, an actually missing entry or component still requires repair.

For Windows batch-based runtimes, explicit installation conservatively refuses
percent and exclamation marks everywhere. It refuses `&`, `^`, `|`, `<`, `>`, `(`
and `)` in argv elements without spaces/tabs, plus comma, semicolon and equals
in the unquoted resolved launcher. CPython quotes elements containing spaces or
tabs, so normal quoted parentheses/spaces and Unicode are retained. This covers
the actual batch launcher, managed prefix and adapter cache arguments. An unsupported batch invocation is
refused before that command starts; earlier safe runtime checks or private
directory setup may already have occurred. This is a declared limitation, not
general cmd escaping support. Native executable and POSIX argv are unchanged.
No automatic relocation, shared environment change or change to ordinary Connect
is introduced. A refusal before any completed target remains unknown/nonretryable;
a genuinely partial Pi body/adapter installation still reports repairable failure.

## Installation script policy

OpenCode, OpenClaw, MiniMax Code, DSH and Grok require npm 11.16.0 or later
within the supported npm and Node.js ranges. Older npm versions cannot enforce
the strict lifecycle script allowlist. Raven reports `npm_upgrade_required`
before creating the managed prefix or starting an installation worker.
After upgrading npm, retry the installation. The child process enforces the
recipe allowlist and disables the allow-all override without changing user
configuration. Script-disabled recipes retain their existing npm requirements.

## Candidates

The table describes recipes and prerequisites, not platform acceptance. Source
metadata, real execution and independent approval are separate evidence.

| Agent | Current recipe | Important prerequisites or route limits |
| --- | --- | --- |
| Claude Code | adapter 0.117.1 plus SDK 0.3.341 and native runtime | Node >=22; select actual glibc/musl and CPU payload |
| Codex | adapter 2.14.1, declared runtime `^0.177.3` and matching native alias | Node >=20; runtime and its platform package must carry the same patch |
| OpenCode | managed `opencode-ai@1.18.25` | Keep V1 and its postinstall entry; no implicit V2 replacement |
| Hermes | macOS ARM64 1.0.6 ZIP, Linux glibc x64/ARM64 1.0.8 AppImage, Windows x64 1.0.8 MSIX | POSIX requires Bash and Git. Linux requires unsquashfs with zstd. |
| OpenClaw | managed 2026.12.13 | Node >=24.16 <25 or >=26.1; approved scripts; no gateway/onboarding |
| MiniMax Code | managed 0.8.8 | Reviewed Node unions, SQLite scripts and native library floors |
| DSH | managed 0.3.0-rc.3 | Node ^24.22.3 or >=26.13.1; RC acceptance remains explicit |
| Antigravity | pinned native 1.5.32 on POSIX; raw 1.6.1 Windows x64 candidate | Windows original launch passed on the measured host |
| GitHub Copilot | managed 1.0.128 loader and platform executable | Existing platform libraries and runtime required |
| Qwen Code | managed 0.30.5 | Node >=22, JS CLI entries and normal re-detection |
| CodeBuddy | managed 2.191.3 | Node >=18.20, canonical entry and working-directory behavior |
| Qoder | managed 1.1.114 compatibility entry | Node >=20.9, Koffi/Sharp; official Windows ARM64 exclusion |
| Grok | managed 1.0.112 plus approved postinstall products | Node >=20, glibc >=2.28; official musl exclusion; Local Windows startup defaults to 60 seconds unless explicitly configured |
| Kimi Code | managed npm 2.10.1 | Fixed package requires Node >=24.15; skip old Python/completion takeover |
| Kiro | pinned 3.11.1 POSIX ZIP or Windows x64 embedded cabinet | Windows uses expand.exe without starting Windows Installer |
| Pi | compatible body plus adapter 0.0.36 | Reuse a compatible user Pi without replacing it; prepare only missing adapter |

The [Codex adapter manifest](https://registry.npmjs.org/@agentclientprotocol/codex-acp/2.14.1)
declares `@openai/codex: ^0.177.3`. It does not bundle an immutable 0.177.3 or
require exactly 0.177.4. Compatible stable patches satisfy installation validation
only when package identity, runtime files and the platform package's version agree.
Claude's [manifest](https://registry.npmjs.org/@agentclientprotocol/claude-agent-acp/0.117.1)
requires SDK 0.3.341 exactly. Missing runtime files are repairable; a conflicting
installed runtime is not permission to quarantine or replace a working installation.
A complete compatible cache can be detected read-only after a service restart.

An existing-installation or version-owner refusal before preparing any target does
not assert that the Agent is missing. The old refusal is retained, while the
refreshed installed row returns to original Connect controls and connection errors.
If that owner is later removed, a fresh explicit installation is allowed. Genuine
managed-entry or SDK repair failures retain installation Retry instead.

## Worker and filesystem contract

Only explicit installation uses `utils/install_process.py`. The requesting coroutine
may stop waiting, but actual writers remain serialized by their resource owner.
Environment variables and credentials are not persisted in spec or receipt files.
Redaction precedes bounded diagnostic publication. Initialization and cleanup failures
produce a failed terminal receipt when storage permits it, or a nonzero result/log.

On POSIX, an independent, deliberately live supervisor owns the process group and
inherits the installation lock. Its npm child gets no control stdin. A supervisor-owned
reader drains and bounds output even if the worker dies. Installer exit status is
published separately; expected supervisor termination cannot replace that status.
Normal completion, stop and timeout clean descendants through the live group owner,
never by signalling a reaped installer PID. After worker death, an active download
keeps its lock and reader until it ends, then the supervisor cleans the group itself.
This does not depend on macOS gaining `os.waitid` in Python 3.13.

Windows retains the gated JobObject owner. Cleanup failures cannot skip the lock
handle's finally block or terminal publication. Transient file-sharing replacement
errors have bounded retries; permanent errors remain failures.

Managed prefixes, package/control paths, resource locks and receipts must stay in
their declared owner boundary. Redirected directories/control files and ambiguous
hard links are refused before starting the worker. Legitimate npm executable links
remain allowed only inside the managed prefix. Installation-only targets require
nonempty bin files regardless of repair strategy.

Native distributions use fixed publisher URLs/digests, bounded streaming/extraction,
contained links and immutable generations. A changed user/self-updated entry is not
silently downgraded. ZIP preflight and extraction share the same consumer-selected
directory; valid older/newer standard-library ZIP64 conventions are supported.

The Windows Antigravity candidate uses the publisher-pinned raw EXE, independently
copied into the existing managed npm bin. The generation and launch alias remain
single-link files. The npm-prefix lock also covers its publication and typed PATH
receipt, so no shared PATH or mirror implementation changes are needed. The existing
candidate_version field reports the selected tuple's fixed version.

A fixed generation marker, authoritative record and bounded publication journal
allow interrupted same-pin publication to finish without replacing an unknown or
self-updated executable. The marker and derived PATH receipt do not duplicate mutable
alias identity; authority verifies that identity. A complete journal proves recovery
before the locked worker permits a missing-authority existing alias into the native
child. Missing receipt/alias repair reuses a verified generation. Neither agy install,
registry setup, elevation, a shell profile nor a service is invoked. This describes
the candidate mechanism, not a native Windows acceptance result.

Linux Hermes uses the pinned AppImage as data. The worker lists and extracts
only the agent payload through unsquashfs, checks the expanded size and link
destinations, and verifies the packaged Python interpreter and ACP module.
It never mounts or starts the AppImage.

On Windows x64, Hermes and Kiro retain a private per-preset directory under
`tools/native`. Raven decodes the URI paths in the Hermes MSIX before validating
and extracting the payload. Its launcher depends on the relative Python layout.
For Kiro, the worker reads the measured cabinet sectors of the pinned MSI,
checks the single-member cabinet hash and expands it into a fresh directory.
It requires one regular, unshared file with the pinned size and launcher hash
regardless of the filename returned by expand.exe. Re-measure the sector
layout and both hashes before changing that MSI. Neither route runs an installer.
The worker checks the launcher hash and publishes the tree in a single rename.
A matching internal marker can recover a missing outer receipt. An unknown,
modified or incomplete tree is preserved for manual inspection. The launch
environment appends the private bin only after validating the receipt and files.

## RPC and UI

`subagents.install` accepts only a canonical preset. It does not accept commands,
URLs, environment, credentials, enablement or model changes. Its response includes
`started` and the installation snapshot. `started=false` may return an existing
running operation. Nullable preparation remains distinct from false.

Installation polling merges only installation metadata. The terminal recheck uses
the existing free probe and preserves form drafts, connection health and newer reads.
Source/session/generation guards reject late replies. Persistent failures use capped
exponential backoff; recovery and explicit fresh requests reset it. Stable status
labels reuse the existing i18n catalog, while raw diagnostics are available as original
error details. Configured healthy npx Agents retain their original Connect control;
known missing-file repairs can still offer installation.

## Acceptance and open limits

The production service admits 64 combinations for installation based on the
[four-host results and separate Windows Kiro check](local-agent-installation-platforms.md).
Windows x64 Kiro passed installation and reuse, but its ACP check failed.
New versions, native bytes and host tuples require separate acceptance. Candidate metadata or a
mock platform is not execution evidence; inert process tests are not real Agent startup.
The full 16-Agent matrix must distinguish passed, failed, blocked, not run,
inconclusive and a vendor-documented unsupported platform.

The reviewed [Qoder requirements](https://docs.qoder.com/cli/installation) exclude
Windows ARM64. [Grok requirements](https://docs.grok.com/build/overview) exclude musl.
The Hermes desktop archive routes cover macOS ARM64, Linux glibc x64/ARM64 and Windows x64.

Raven's frozen host dependency [lancedb 0.34.0](https://pypi.org/pypi/lancedb/0.34.0/json)
has no native Intel macOS, Windows ARM64 or musl wheel/source distribution. That is a
host execution blocker requiring explicit scope confirmation, not proof those Agents
are unsupported. Emulation or source builds must be labelled and validated separately.

For Claude Code, Codex and Pi, an explicit absolute npm cache wins. If the
environment has no override, Raven checks the platform default against
`npm config get cache` before writing and after refreshing the login environment.
Only the installation child receives the resolved default. Relative overrides,
conflicting project settings and mismatched answers block preparation.
Status reads never launch npm. Connect continues to resolve the actual workspace
independently and may need a separate fetch for a workspace with a custom cache.

Use `raven agents check-updates <preset>` to compare the reviewed version with
publisher metadata. Pi reports its CLI and adapter separately. The check neither
executes a vendor binary nor changes a pin. A new release needs validation before
Raven can install it. Existing user installations keep priority on PATH.

Active readers versus cache repair and bounded safe collection of worker records,
quarantined trees and retained generations remain separate limitations. The private
ZIP consumer helper requires compatibility checks on supported Python upgrades.
Real authentication/model replies are not installation success criteria. No merge or
auto-merge occurs without the requester's authorization.
