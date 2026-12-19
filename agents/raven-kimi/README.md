# Kimi

Raven's own maintenance agent. It diagnoses, debugs, fixes, refines and
configures Raven itself -- the install, its config, logs, providers, plugins,
processes, and the checkout it runs from -- in a process of its own that
survives the host Raven being stopped or restarted. The host dispatches to it
for work it must not do inside its own turn.

The full from-zero guide -- every file's job, custom tools, hooks, engine
wheels -- is `agents/BUILDING.md` in the raven repository.

## Ten minutes

### 1. Confirm it is discovered

Drop this folder under `<raven home>/agents/raven-kimi/` (the home tree is
discovery's first priority) and ask the roster:

```bash
uv run python -c "
from raven.agent.subagent.vendored_agents import discover_product_rows, product_state
print([ (r.name, r.enabled) for r in discover_product_rows() ])
print({ n: (s.ready, s.detail) for n, s in product_state().items() })"
```

Expect `('Kimi', True)` and `ready=True`. Restart the gateway to make a live
raven re-read the tree.

### 2. First turn

Dispatch from the host (the roster row's description tells the model when to
pick this agent), or drive the server by hand:

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1,"clientCapabilities":{}}}' \
  | python run.py --acp
```

A JSON reply with `"protocolVersion"` is the handshake; logs go to
`<state root>/logs/acp.log`.

### 3. Model

Kimi holds no key of its own: it inherits the host raven's model, provider and
reasoning effort. `KIMI_STATE_ROOT` and `KIMI_ACP_HOME` (see `.env.example`)
move where it keeps its work and its engine home.

### 4. Uninstall

Delete this folder. A discovered row disappears with it; if you ran
`install.py` (pinned row), also remove the pinned row -- with the interpreter
that serves raven:

```bash
python -c 'from raven.config.update_subagents import remove_third_party_subagent as rm; print(rm("Kimi"))'
```

Restart the gateway.
