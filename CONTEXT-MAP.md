# Context Map

## Contexts

- [Raven Runtime](./CONTEXT.md) — the Python agent runtime: channels, spine, agent loop, engines, providers
- [TUI](./ui-tui/CONTEXT.md) — the terminal frontend (`ui-tui/`, React/Ink); talks to the Runtime only via the RPC protocol
- [Rune](./desktop/rune/README.md) — the shared browser and native desktop client
- [Agents over ACP](./agents/README.md) -- the agent-serving vocabulary: rendered config, state root, ACP home, tool-face pin, regenerated prompts; `agents/BUILDING.md` is the from-zero guide

## Relationships

- **TUI ↔ Runtime**: communicate exclusively over the RPC protocol (`raven/rpc/`); the TUI never imports Runtime internals
- **Rune ↔ Runtime**: the native app and the served WebAssembly page use the Gateway WebSocket RPC interface.
- **bridge/ (WhatsApp TS)**: part of the Runtime context's channel boundary, not a separate context


## Architecture terms (routing)

The five-layer vocabulary lives in `CONTEXT.md`; look these up there:
**Kernel** (spine + contracts + tracing), **Paper** and the two tiers, **Assembly Root**
(`core/`, `build_runtime`), **Admission** and **Config-with-cargo**, **Channel Socket**,
**Generation** (the swap model), **Live preference** (`config/live.py`, the pull lane),
**Control Plane** (`rpc/control.py` / `gateway/live_probe.py`),
**Wire Schema** (`rpc-schema/openrpc.json`), **Layer Seats** (where every package sits and which
are deliberately unseated).
