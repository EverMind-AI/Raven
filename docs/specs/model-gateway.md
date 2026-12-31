# Model gateway control contract

The Host and Raven node share message shapes defined in
[`raven/utils/model_gateway.py`](../../raven/utils/model_gateway.py). The Node
[control decoder](../../raven/node/model_gateway.py) exposes the same records.
[Executable examples](../../tests/test_model_gateway_contracts.py) cover each method.
The contract opens no listener, chooses no route and issues no credentials.

## Compatibility

- The [local ACP adapter](connector-raven-models.md) still handles a `ravenModel`
  reference with absent or explicit `ravenModelTransport: "direct"`. An omitted
  field stays absent. Selecting a native model clears both fields.
- A remote row cannot use direct or borrow keys. Use `ravenModelTransport`
  set to `gateway` with an explicit `ravenModel` reference. Only the approved
  OpenCode Chat build can run a managed task.
  Never write a managed row for an old reader that could ignore the transport.
- Raven node v6 keeps its exact protocol and code digest checks. Source
  changes still change the bundle digest. Only the explicit v7 handshake
  can enable configuration sync, grant delivery and managed launch. Require
  matching protocol and digest, negotiated `modelGatewayV1`, an authorized
  device and a verified build and route before enabling a managed launch.
  Refuse an unavailable route without retrying direct or native credentials.

## Planning and preparing a dispatch

The Host calls [`plan_route`](../../raven/agent/subagent/backends/model_routes.py)
with an unbound ACP draft, an explicit model reference, a config snapshot
and the verified route policy. `list_routes` applies the same checks to the
catalogue. Callers supply build and device verification. Unknown combinations
stay unavailable. These functions never prepare a process or resolve a key.
They are separate from the current direct connector menus.

[`GatewayKeys`](../../raven/providers/gateway_keys.py) stores policy metadata
and audit events in a private Host SQLite file. Add a policy for the authenticated
subject, device and stored model. Bind a named endpoint by its exact label or
omit the label for a flat provider source. The initial implementation supports
one endpoint per provider. After preflight, `issue` rechecks the binding
with the resolved key. If the key selects a different upstream gateway,
the Host refuses issuance before sending any credentials to the Node.
Only the Host selects the key.
A private fingerprint binds the version to the first resolved credential.
To rotate, replace the Host credential and call `rotate(key_id)` before new
dispatches. A change without rotation after first use fails closed.
Disabling stops new issuance. The [combined test](../../tests/integration/test_model_gateway_smoke.py)
exercises an existing grant after disable and then explicitly revokes it.

## Host setup and selection

Use a private `model-gateway` directory under `raven_home()`. The Host owner
provisions `host.json` and `keys.sqlite3`. A client cannot change the policy
by submitting a different subject, endpoint, executable or key ID.
Each device has one approved public `ConfigApply` catalogue. Its routes
must also match the provider configuration at dispatch. The following
example assumes an existing custom Chat provider with model `demo`. Replace
the illustrative identities and URL with verified values before use.

```python
import json
from raven.home import raven_home
from raven.node.model_gateway import ConfigApply, Device, RoutePlan
from raven.providers.gateway_keys import GatewayKeys, ProviderKeyPolicy

directory = raven_home() / "model-gateway"
directory.mkdir(mode=0o700, parents=True, exist_ok=True)
device = Device("my-host", "installation-1", "lab")
plan = RoutePlan(
    device, 1, "opencode", "1.18.25", "gateway", "custom", "custom/demo",
    "demo", "demo", "chat", "chat", "https://models.example.com/v1",
    ("chat", "models"), ("streaming", "tools"), 65536, 4096,
)
keys = GatewayKeys(directory / "keys.sqlite3", authority_id=device.authority_id)
keys.add(ProviderKeyPolicy("lab-key", "custom", "owner", (device,), ("custom/demo",)))
entry = {"catalogue": ConfigApply(device, 1, (plan,)).to_wire(), "local_tools": ["read"]}
with (directory / "host.json").open("x", encoding="utf-8") as output:
    json.dump({"subject": "owner", "devices": [entry]}, output)
```

This is first-time setup. Keep the upstream key in the Host provider source.
For the local computer use machine `local` and set the device entry's
`executable` to an absolute path. Remote machines use the executable on
their own PATH. The device name, installation ID and authority must match
the remote policy. Revise the catalogue when changing endpoints or models.

On the local computer, omitting `local_tools` preserves OpenCode's default
tool behavior. Set `local_tools` to `[]` to deny tools or to `["read"]` to
allow only read permission requests. Changing this policy selects a new
pool slot for subsequent launches. Remote tools require both Host and Node
approval and default to an empty list.

Use the OpenCode gateway selector in the Web Agent or Machine view. The
TUI supports local setup and editing existing remote rows. Use Ctrl+R to
refresh. For a new remote draft call `subagents.refresh_models` with
`source="preset"`, `name="opencode"`, `machine="lab"`, and `gateway_only=true`.
Existing rows use the configured name and `source="config"`. Pass the
selected `raven_model`, `raven_model_transport="gateway"` and
`gateway_binding_id` from the returned choice to `subagents.add` or
`subagents.update`. Switching device or changing a key version invalidates
the selection. A gateway switch clears the previous model's reasoning
effort. An explicit effort requires a model that advertises it. Use
`clear_model=true` to return to the native account. Remote readiness checks
the current Host route and key policy before trusting a cached handshake.

## Optional Node component

Run `raven ops connection install-node <machine> --model-gateway` to install
the base node if needed and provision an isolated environment under its
versioned directory. The default install remains unchanged. The optional
environment shares the node's code and pins aiohttp and httpx to the Host
versions. It is verified before publication. A failed component installation
leaves the base node usable. Repeating the command verifies an existing
environment. When adding the gateway to an existing Node without a usable
uv, the installer uses the same pinned uv bootstrap as the base install.
If incompatible, drain running tasks before replacing the component.

After the ordinary v6 handshake, `NodePool.model_gateway_available` requests
`node/hello` with protocol 7, the Host code digest and
`capabilities: ["modelGatewayV1"]`. Only a persistent daemon may answer.
The Host checks the protocol, code digest and package pins. An absent
component returns an empty capabilities map. A failed check requires repair
or upgrade. A component-only probe reports `managed_launch: false`. The
authenticated device handshake must explicitly enable managed launch.

The daemon supervises a worker over private stdin and stdout pipes. A probe
verifies imports without binding a port. A local start opens an empty listener
on a random IPv4 loopback port. The relay cannot start a listener or obtain
its URL. Detaching the relay leaves the worker with the daemon. A dead worker
requires recovery and cannot silently recreate the old grants.

## Local OpenCode

Use [`LocalModelGateway`](../../raven/acp_client/model_gateway.py) with a
Host key registry, a device whose machine is `local`, and an approved route
policy. The backend takes a trusted absolute path to the installed OpenCode
1.18.25 executable on Linux or macOS. This path supports Chat with tools
and streaming. The existing direct launcher remains separate.

```python
gateway = LocalModelGateway(device, keys)
try:
    backend = gateway.opencode(row, ref, config, policy, subject=subject, executable=binary)
    result = await backend.run(task, task_id=task_id, workspace=workspace, executor=executor)
finally:
    await gateway.close()
```

Keep the gateway open across turns on one event loop for connection reuse.
The pool binding includes the plan, authenticated subject, key alias and
version, executable and gateway generation. Only a pool miss prepares a
private home, verifies the build, starts the listener and issues a grant.
The Host verifies that the key policy still matches inside the issuance
transaction. The Agent gets a process token, an isolated environment and
a single provider for both its main and small models. Its ACP handshake
must also report the expected build. Connection exit releases the grant.
A newly selected model or rotated key uses a separate slot without closing
an older turn. A native session override remains a separate explicit choice.

[`ChatTransport`](../../raven/providers/model_gateway/transport.py) connects
directly from the execution device with aiohttp. It resolves the configured
endpoint, rejects mixed public/private answers, pins one approved address,
and preserves the original HTTPS host for TLS. No incoming authentication
or routing headers are forwarded. Local loopback testing requires the exact
approved IP, port and base URL in `local_endpoints`. The client ignores
environment proxies and follows no redirects. It makes one POST per call.
The gateway validates the client request before applying the same built-in
Chat parameters as Raven. These include the required temperature for Kimi
K2.5 and the reasoning setting for Qwen on OpenRouter. Only the verified
route can supply these extra fields. The local process and the Node mask
a process token split across consecutive ACP text chunks before forwarding
or recording the stream.

Chat accepts known SDK placeholders such as a null legacy function call or
an empty annotations list. The gateway removes them from assistant messages
and deltas so completed tool calls can return in the next request's history.
Nonempty legacy calls and unsupported fields are rejected.

For a Chat request without an explicit output limit the gateway supplies the
route's maximum output tokens. A normal stop without a tool call fails when
the request requires a tool. Local upstream status is kept in process memory
per model and key version and resets when the Host restarts.
The decoder withholds tool calls and completion until a valid finish and
the SSE terminator arrive. An interrupted committed response closes without
a second response. Revocation cancels pending requests.

Test or connect the local Agent to verify session loading. The Host retains
this handshake capability across menu refreshes for the same binding.
Remote managed dispatches remain single-turn.

A managed OpenCode process that advertises session loading keeps its session
IDs in that process's pool slot. Subsequent turns on the same session key and
instance load that session. Forgetting an instance invalidates the saved
session in every slot. Reusing its handle starts a new conversation even
when the process stays alive. A new private home starts with no inherited
sessions. The native account and the existing direct adapter retain their
own state. The gateway reports a provider authentication refusal as HTTP 403
with `upstream_auth_failed` so OpenCode does not repeatedly retry a 502.
Request IDs use a letter-only alphabet. Numeric runs such as 429 in an
error response can trigger a retry in the supported OpenCode build.
Returning to a native account requires an explicit selection.

To exercise a locally installed build against a synthetic provider, set
`RAVEN_TEST_OPENCODE_BIN` to its absolute path and run
`uv run pytest -m integration tests/integration/test_opencode_gateway_real_process.py`.

## Device configuration sync

Provision `<node_dir>/model-gateway/policy.json` locally under the dedicated
SSH account. The account owns the node directory, which must disallow group
and other writes. Use mode 0700 for the model-gateway directory and 0600
for the policy file. The file has four required fields and one optional tool list.

| Field | Value |
| --- | --- |
| `device` | The confirmed `authority_id`, `installation_id` and registered `machine` |
| `authorized` | Boolean `true` to allow sync |
| `opencode_sha256` | Lowercase SHA-256 digest of the verified executable on the Node |
| `endpoints` | List of approved public HTTPS provider base URLs |
| `local_tools` | Optional. Defaults to `[]`. Both sides must allow `["read"]` for workspace reads. |

The Host calls `await pool.apply_model_config(machine_id, config, device=device)`
with a public `ConfigApply`. The same persistent connection must verify the
v6 baseline, v7 component and device. The daemon validates new revisions
against local policy, the executable digest, version and network policy.
It atomically replaces the catalogue for that authority and installation.
File operations through the relay cannot edit the policy or catalogue.
The policy assumes a trusted OS account. Code running as that user can
change files outside the relay and must be trusted as well.

## SSH messages

A persistent Node accepts the public catalogue and, after explicit component
and device verification, grant preflight, installation, status and revocation.
`grant_install` describes this capability independently of `managed_launch`.
The verified link also carries result confirmation and incremental usage replay.

Use the existing authenticated SSH control connection. Each row names the
JSON-RPC params and result records. Fields use snake case. The caller checks
the result against the original request. Report only a stable `Refusal` code
for a rejection, never the offending input.

| Method | Params | Successful result |
| --- | --- | --- |
| `model/config.apply` | `ConfigApply(device, revision, plans)` | `ConfigApplied(device, revision)` |
| `model/grant.preflight` | Public `grant`, absolute Node `workspace` and optional `local_tools` | The verified public `Grant` |
| `model/grant.install` | Sensitive `GrantInstall`, the fields of `Grant` plus `api_key` | `GrantReceipt(task, grant_id, key_version, "installed")` |
| `model/grant.revoke` | `GrantTarget(device, dispatch_id, grant_id)` | `GrantReceipt(task, grant_id, key_version, "released")` |
| `dispatch/status` | `GrantTarget` | `DispatchStatus(target, task, status, grant_status)` |
| `dispatch/reconcile` | Abandoned or uncertain `GrantTarget` | `DispatchStatus` after releasing only an unsubmitted startup |
| `agent/result.status` | Grant for an already delivered result | Grant and final output and stderr cursors |
| `agent/result.ack` | Grant and final output and stderr cursors | Confirmed request |
| `usage/pull` | `UsagePull(device, after)` | `UsageBatch(events)` in ascending contiguous sequence |
| `usage/ack` | `UsageAck(device, through)` | The acknowledged `UsageAck`, including for a repeated ACK |

`Device(authority_id, installation_id, machine)` must match the confirmed peer.
Reinstalling with a new identity starts a separate sequence. Apply a complete
catalogue atomically. An empty list clears it. Repeat a revision only with
identical contents and use a newer revision for rollback. A plan's optional
context and output limits describe one model request. Endpoint syntax checks
do not approve an address. The execution machine must independently verify
the plan against the active catalogue, build, network and device policy.

## Installing a remote grant

Use a trusted account and a preverified SSH host key. For grant operations
the Host requires `NodePool(strict_host_key=True)`, which uses OpenSSH
`StrictHostKeyChecking=yes` and disables multiplexing through existing control
sockets. Normal machine connections keep their existing behavior.

After syncing the catalogue, the Host uses the following Python API for an
actual dispatch. The workspace must already exist on the execution device
and must be separate from the Node state directory.

```python
receipt = await pool.install_model_grant(
    device.machine, plan, keys=keys, config=config, subject=subject,
    device=device, workspace=remote_workspace, dispatch_id=dispatch_id, task=task,
)
target = GrantTarget(device, dispatch_id, receipt.grant_id)
state = await pool.dispatch_status(device.machine, target, device=device)
```

The Host selects public key metadata first. The Node checks its policy,
active catalogue, executable, network destination, task and workspace before
the Host resolves the credential. Installation then travels on a dedicated
unjournaled request and the worker's private pipe. The gateway verifies the
active catalogue under a shared lock and records public metadata before
acknowledging. An ordinary Agent launch cannot claim the reserved task ID.

An installation receipt leaves dispatch status pending. It confirms neither
process launch nor prompt acceptance. If the receipt is lost, the Host uses
the recorded grant target to query status. Repeating the same dispatch
reconciles the existing record without sending the secret again. An unknown
outcome must be reconciled before executing the task. Explicit release uses
`await pool.revoke_model_grant(device.machine, target, device=device, keys=keys)`.
Passing the key registry records the intent before delivery. A disconnected
revocation stays pending and is retried before replay and new grants.
`keys.disable` stops future issuance. `keys.mark_provider_disabled` records
an already confirmed provider-side disable across aliases sharing a source.
It does not call the provider. Release standalone test grants explicitly. Relay detach and ordinary daemon idle checks preserve active
grants. If the worker exits, recovery marks unfinished grants interrupted
and rejects reuse of their IDs. It cannot recover the in-memory credential.

## Managed dispatch and recovery

The Host keeps the caller's task ID for reports. It derives a separate dispatch
ID from the session, task ID and scheduled attempt identity. A retry of a DAG
node has a new attempt identity. Recovery uses the original persisted grant.

Before sending the credential the Host records the pending installation in
the same transaction as issuance. An exclusive per-dispatch file lock keeps
concurrent synchronization from claiming a live startup. Recording the
session transfers responsibility to run recovery. If the Host loses the
receipt and cannot verify the outcome, a later sync asks the Node to
reconcile the abandoned installation without sending another credential.

The Host creates a dedicated process per remote dispatch. The launch message
carries a grant target, workspace, task, channel and approved tool list.
The Node constructs an isolated environment and injects only the local token.
A launch receipt means the process exists. The Node records the ACP session,
prompt ID and input digest and acknowledges acceptance after writing the
prompt. An uncertain outcome triggers a status lookup. The prompt never
enters the reconnect resend queue.

The daemon locks each task's frame log until the exit record is written.
A sibling daemon leaves locked tasks alone. Process exit releases the lock
even if the Node crashes. Older versions may lack this check. Keep the
original version available and drain tasks before a downgrade.

Before publishing a recovery record the running Host claims the task.
Recovery takes the same claim and rechecks the record after acquisition.
A temporary failure reading the key registry, reading the Node policy or
probing the gateway defers verification while the Node continues the
accepted task. Reattachment still requires a verified device and policy. If the original
Agent or machine is missing, restore that configuration before recovery.
The unread result remains on the Node. At Host startup each managed task
recovers independently. A failed connection is retried after 2, 4, 8, 16
and then 30 seconds, repeating at 30 seconds while the Host is running.
Retries only retrieve the original turn. A terminal ACP error for that
prompt is reported once by code and acknowledged like a completed result.
A confirmed process exit without a final ACP response is reported as a
failure after complete replay. A gap in either stream defers confirmation.

Each new output or stderr line advances the replay deadline. Recovery
retries a stalled transfer after 30 seconds without progress. A changed
Host prompt timeout does not cancel work the Node already accepted.
An explicit user cancellation still applies.

A managed DAG turn keeps its recovery record until the runner has saved
the node output, the attempt archive and the node index. If a write fails, or
the turn is interrupted before the writes finish, the Host releases its
claim and leaves the result available for recovery. The recovery record
identifies the session's node directory, run and original attempt. Recovery
checks ownership and the archived prompt before restoring the output.
It also updates the node index so downstream tasks can read the result.
A newer attempt keeps its own latest output. If the destination cannot be
verified, the result remains pending. Temporary I/O failures while saving
or announcing a managed result use the same retry schedule as reconnection.

Once the reply is reported, the Host marks its run record before queuing
the ACK in SQLite. A busy ledger delays the receipt without causing a
second announcement. Startup checks for pending acknowledgements, pending
revocations and unfinished installations even when no run file remains.
The Host retries synchronization with the verified Node using backoff.
It checks the installation lock and the dispatch status before releasing
an abandoned startup. Accepted work continues through a disconnection.
A recovered spawn records the full answer before sending any shortened
notification. A failed notification retries against the original task.
If a live spawn has already announced a summary but its full output or
index failed to save, recovery repairs the archive and index without a
second announcement. A routed direct chat writes its result under the
original entry before acknowledging delivery.

When a Host restarts after recording a prompt ID but before sending it, the
Node serializes reconciliation with pending prompt writes. Only an unsubmitted
startup is stopped. Failed startups without a prompt have no turn result to
acknowledge. If delivery succeeded but the exit notification was lost, the
Host retrieves and commits the terminal cursors before acknowledging the
result. It never redisplays the answer.

The first release accepts text prompts. A local read requires an explicit
approval on both machines and a file under the resolved workspace. The Node
deduplicates permission requests. Tasks requiring Host MCP servers or
interactive approval cannot run unattended. Once accepted, a turn continues
through link loss, including streaming and local callbacks. The relay can
reattach using independent stdout and stderr positions. The Host can recover
the original dispatch after restart without issuing a new credential.
The [integrated test](../../tests/integration/test_gateway_host_e2e.py)
uses a real OpenCode process, a local relay and a synthetic provider.

## Credential and dispatch boundaries

The [grant preparation API](../../raven/providers/model_gateway/grants.py)
requires an actual dispatch or an explicit Test or Connect that needs
inference. Other purposes such as warmup and refresh issue nothing.
The [credential store](../../raven/providers/model_gateway/credentials.py)
uses a remote task or local ACP connection as the lifetime boundary.
Installation is idempotent for an identical live grant. A repeated Host
dispatch must reconcile its existing grant before attempting delivery.

Only the Host manages provider keys. After preflight, an actual inference
task receives one specific key version. No key accompanies discovery, menu
refresh, ordinary probes, configuration sync or launch. Route the sensitive
message separately before logging, through restricted local IPC into gateway
memory. Never persist it or put it in ACP, environment variables or arguments.
Only the final Agent gets a loopback URL and its own high-entropy local token.
The execution machine calls the provider directly and reuses its in-memory
key across requests. Same-user processes are within the device trust boundary.

Scope each dispatch ID to the Host authority and installation. The process
ID `task` survives SSH disconnect. A successful launch or grant receipt leaves
dispatch acceptance pending until the actual prompt is confirmed. On lost
receipt, query status first. Repeating the same install is idempotent.
Reject changed contents, stale versions and closed grants. An unknown
outcome needs reconciliation. Never replay inference.

For configured Agents the Host reads the credential source after selecting
the key version and rechecks that version inside the issuance transaction.
Rotation affects future tasks. Completion, failed startup, delivered
cancellation or explicit revocation releases the key and token. A disconnected
revocation remains pending. A gateway restart loses the in-memory key and
interrupts the task. SSH loss, elapsed time, heartbeat loss, usage volume and
reporting failures never revoke a grant or stop execution.

## Usage replay

The Node worker uses a private directory per Host authority and device
installation under `<node_dir>/model-gateway`. Only one worker may own that
directory at a time. Local callers can opt in with
`LocalModelGateway(device, keys, directory=path)`. Omitting the directory
keeps local observations in memory.

The grant journal stores task IDs, key identifiers and versions, revisions
and lifecycle states. An unavailable journal blocks new durable installs.
The separate usage database stores terminal observations through a background
writer. A disk fault leaves inference enabled and signals incomplete
statistics. A crash can lose queued events. A marker survives an unclean
shutdown so the next worker exposes `usage_degraded` and the daemon warns
on its next control reply. Never reconstruct missing usage by rerunning a
model request.

The Host persists each contiguous usage batch before acknowledging it.
`NodePool.sync_model_gateway` retries pending revocations and result ACKs
before pulling usage. The Host SQLite ledger is authoritative. Telemetry
is best effort and is written only for newly ingested observations.
Host connectivity and the last reported provider network error are separate
signals. Cancellation and authentication refusal do not imply a network outage. Managed task records retain
their output until `Daemon.ack_result` confirms both terminal stream counts
for the same grant target. This protection applies to cleanup and reuse
of the task ID. Ordinary task retention stays unchanged.

Each attempt has one terminal event. Keep `request_id` stable across attempts
and increment `attempt` from one. Missing provider counts are `usage: null`.
Store no model HTTP body. Deduplicate by authority, installation and `seq`,
and by dispatch, request and attempt within that scope. Begin with `after: 0`.
`UsageBatch.through` checks device and sequence continuity. An empty batch
keeps the cursor. Retry gaps or lost ACKs, retaining unacknowledged events
until the Host commits and acknowledges the highest contiguous sequence.
This cursor is independent of Agent output and stderr replay. Reporting is
asynchronous and imposes no budgets, leases or renewal checks.

## Release gates and rollback

The initial release scope is one trusted Host and a registered Linux Node
running the verified OpenCode 1.18.25 build with Chat and SSE. Start with one
internal installation. Add the exact device to a Host key policy, publish
the matching catalogue, and independently approve the executable digest
and provider address on that Node. Enable only the required workspace
read permission. A fresh installation needs its own approval. Test with
a synthetic provider before expanding to another device. Leave native
and direct connectors unchanged.

### Acceptance drill

Run the automated regression from the repository root.

```sh
uv run pytest -m integration -n 0 tests/integration/test_model_gateway_e2e.py
uv run pytest -n 0 tests/test_node_gateway_config.py tests/test_provider_gateway_keys.py
```

The [release test](../../tests/integration/test_model_gateway_e2e.py) uses
a synthetic ACP peer to assert exactly two provider requests.
The real OpenCode run makes an additional title call. Run the
[configured Host test](../../tests/integration/test_gateway_host_e2e.py)
with `RAVEN_TEST_OPENCODE_BIN` set to the verified executable. A skipped
vendor test gives no evidence for that build.

Before rollout, repeat the drill with separate network stacks. Restrict
the Host to a pinned SSH connection to the Node. Give the Node a second
interface to a synthetic provider unreachable from the Host. The fixture
worker maps only the test address to that isolated service. Keep this
mapping out of production policy. Use a fresh disposable Node and a unique
synthetic key. Never advance clocks on a shared machine.

1. Dispatch through the normal Host backend. Wait for Node acceptance
   and the first SSE fragment, then terminate the Host process and
   verify that SSH has closed. Advance the disposable Node clock by
   60 days before resuming the stream.
2. Check from the provider network that both calls originated on the
   Node interface. The second request must contain the result of the
   approved read. Before reconnecting, verify one read, a terminal
   result with `result_ack=false`, two pending observations and a
   released credential. Scan process arguments, Agent environment,
   private profiles, task records and logs for the synthetic key.
3. Restart the Host with no provider key. Drop result and usage ACKs
   after ingestion. Restart twice and confirm one displayed reply,
   two distinct usage events, cursor 2 and no additional inference.
4. Reject a mismatched device, executable or catalogue revision before
   issuance. Exercise rotation during a turn and delivery of a queued
   revocation. Distinguish link loss from provider network failure.

### Stop, drain and downgrade

On a wrong-account request, credential leak, unexpected replay or incorrect
binding, immediately pause the affected installation. A pause is durable
and is checked again in the issuance transaction. It does not change the
provider source or terminate an active turn. For an emergency stop, use
`revoke_model_grant` with the Host key registry for each affected live grant.
Offline cancellations stay pending until the device reconnects. If the
provider disables a shared key, record that separately and assess all
aliases using the same source.

```python
keys.pause_device(device)
await pool.sync_model_gateway(device.machine, keys=keys, device=device)
```

Keep the original Host and Node versions available until recovery is
complete. Let accepted work finish and confirm delivery. Back up the Host
configuration, the key policy database, the Node gateway directory and
outstanding task records under owner-only permissions. Preserve the original
model references in the backup. Explicitly remove or migrate managed rows
in the configuration intended for the older reader. A disabled row still
requires migration. Never silently convert a gateway row to direct.

Before replacing the installation, use a strict Node pool and the actual
configuration the older reader will load. Run this check for each installation
while new dispatches remain paused.

```python
await pool.require_gateway_downgrade_ready(
    device.machine, keys=keys, device=device, config=migrated_config,
)
```

The check requires a live, matching peer. It flushes pending controls,
checks for active processes and grants, rejects unreadable or unconfirmed
task records, and checks the usage cursor and storage health. A refusal
blocks this release procedure. Keep the current runtime for reconciliation.
The check neither modifies the configuration nor runs a package manager.
If abandoning rollback, restore the verified configuration and use
`keys.resume_device(device)` after pending revocations are confirmed.
