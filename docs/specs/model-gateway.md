# Model gateway control contract

This reserves the Host and Raven node message shapes in
[`raven/node/model_gateway.py`](../../raven/node/model_gateway.py).
[Executable examples](../../tests/test_model_gateway_contracts.py) cover each method.
The contract opens no listener, chooses no route and issues no credentials.

## Compatibility

- The [local ACP adapter](connector-raven-models.md) still handles a `ravenModel`
  reference with absent or explicit `ravenModelTransport: "direct"`. An omitted
  field stays absent. Selecting a native model clears both fields.
- A remote row cannot use direct or borrow keys. Config rejects `gateway`
  until a managed launcher exists. RPC transport overrides are unavailable.
  Never write a managed row for an old reader that could ignore the transport.
- Raven node v6 keeps its exact protocol and code digest checks. Source
  changes still change the bundle digest. The six methods below remain
  unregistered. Only upgrade to v7 when both peers implement them. Require
  matching protocol and digest, negotiated `modelGatewayV1`, an authorized
  device and a verified build and route before enabling a managed launch.
  Refuse an unavailable route without retrying direct or native credentials.

## Reserved SSH messages

Use the existing authenticated SSH control connection. Each row names the
JSON-RPC params and result records. Fields use snake case. The caller checks
the result against the original request. Report only a stable `Refusal` code
for a rejection, never the offending input.

| Method | Params | Successful result |
| --- | --- | --- |
| `model/config.apply` | `ConfigApply(device, revision, plans)` | `ConfigApplied(device, revision)` |
| `model/grant.install` | Sensitive `GrantInstall`, the fields of `Grant` plus `api_key` | `GrantReceipt(task, grant_id, key_version, "installed")` |
| `model/grant.revoke` | `GrantTarget(device, dispatch_id, grant_id)` | `GrantReceipt(task, grant_id, key_version, "released")` |
| `dispatch/status` | `GrantTarget` | `DispatchStatus(target, task, status, grant_status)` |
| `usage/pull` | `UsagePull(device, after)` | `UsageBatch(events)` in ascending contiguous sequence |
| `usage/ack` | `UsageAck(device, through)` | The acknowledged `UsageAck`, including for a repeated ACK |

`Device(authority_id, installation_id, machine)` must match the confirmed peer.
Reinstalling with a new identity starts a separate sequence. Apply a complete
catalogue atomically. An empty list clears it. Repeat a revision only with
identical contents and use a newer revision for rollback. A plan's optional
context and output limits describe one model request. Endpoint syntax checks
do not approve an address. The execution machine must independently verify
the plan against the active catalogue, build, network and device policy.

## Credential and dispatch boundaries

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

Rotation affects future tasks. Completion, failed startup, delivered
cancellation or explicit revocation releases the key and token. A disconnected
revocation remains pending. A gateway restart loses the in-memory key and
interrupts the task. SSH loss, elapsed time, heartbeat loss, usage volume and
reporting failures never revoke a grant or stop execution.

## Usage replay

Each attempt has one terminal event. Keep `request_id` stable across attempts
and increment `attempt` from one. Missing provider counts are `usage: null`.
Store no model HTTP body. Deduplicate by authority, installation and `seq`,
and by dispatch, request and attempt within that scope. Begin with `after: 0`.
`UsageBatch.through` checks device and sequence continuity. An empty batch
keeps the cursor. Retry gaps or lost ACKs, retaining unacknowledged events
until the Host commits and acknowledges the highest contiguous sequence.
This cursor is independent of Agent output and stderr replay. Reporting is
asynchronous and imposes no budgets, leases or renewal checks.
