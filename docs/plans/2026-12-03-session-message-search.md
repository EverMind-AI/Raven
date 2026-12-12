# Session Message Search Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the ui-web search dialog find text inside stored conversation messages, grouped by session, and open the matched message when a hit is clicked.

**Architecture:** A new `session.search` RPC scans the stored transcripts the session rail already lists, with a small process-local index keyed by `(mtime_ns, size)`. The web dialog keeps its instant title/last-line matches and merges in the server's message hits. A hit click opens the session and a pending-jump record survives the resume round trip; the transcript history reader records which stored message drew which segment.

**Tech Stack:** Python 3.12 / FastAPI-free JSON-RPC dispatcher (Pydantic models + `rpc-schema/openrpc.json` + generated TS clients), React + TypeScript (ui-web), vitest.

**Spec:** The design agreed in this session (option A): backend message scan, per-session grouping, click-to-jump. Prior context: `docs/specs/2026-11-13-ui-web-search-dialog-design.md` (body search was a non-goal then).

## Global Constraints

- Source and comments are English; no CJK outside the exemption zones in AGENTS.md §1.3. Snippets use ASCII `...`.
- Commit only when the maintainer says so; never use `pip`; run Python tests through the project environment.
- Generated files (`ui-web/src/rpc/generated.ts`, `ui-tui/src/rpc/generated.ts`, `ui-tui/src/i18n/messages.generated.ts`) are produced by their scripts, never hand-edited.
- `state/` may not gain a new runtime import of `features/`; reuse the existing `state/session/registry.ts -> features/transcript/source` edge (already pinned).

## Review Focus

- A query of one character, or of regex characters (`(`, `*`), must match literally and never throw.
- A conversation with more hits than the per-session cap shows the newest five, while the count line still explains what is on screen.
- An older gateway without `session.search` must leave the dialog working with title/last matches only.
- A hit whose session is archived or no longer listed must not render a header that opens nothing.
- A jump into a conversation whose stored messages have shifted (dangling tool repair) must not scroll to the wrong row; timestamp match is the fallback.

---

### Task 1: Server-side transcript index and matcher

**Files:**
- Create: `raven/session/search.py`
- Test: `tests/test_session_search.py`

**Interfaces:**
- Consumes: `SessionManager.list_sessions()` entries (`key`, `path`, `metadata`, `last_message_at`), and the transcript format read by `raven/session/manager.py:read_session_file`.
- Produces:
  ```python
  @dataclass(frozen=True)
  class Hit:
      session_id: str
      message_index: int   # 0-based index into session.resume's messages
      role: str            # "user" | "assistant"
      at: str | None       # stored timestamp, when the row carries one
      text: str            # snippet around the first match, ASCII "..." cuts

  def search_sessions(
      entries: Sequence[Mapping[str, Any]], query: str, *, per_session: int = 5, total: int = 20
  ) -> tuple[list[Hit], bool]:
      ...  # (hits, truncated)

  def _reset_cache_for_tests() -> None: ...
  ```

- [ ] **Step 1: Write the failing test**

Cover: match in an old message (not first/last); case-insensitive; `(` and `*` literal; message_index equals the index in the message list a reader loads (build a file with two metadata records and one `_type: turn_meta` record between messages); per-session cap keeps the newest; total cap and `truncated`; snippet window with ASCII `...`; an unchanged file is read once; an append or a same-size rewrite through the session manager refreshes the hits; tool/system/notice rows are not searched; empty query returns no hits.

- [ ] **Step 2: Run test to verify it fails**

Run: `UV_PROJECT_ENVIRONMENT=/Evermind/sh_evermind/xuedizhan/Raven/.venv uv run --frozen --no-sync pytest tests/test_session_search.py -q`
Expected: collection error, `raven.session.search` does not exist.

- [ ] **Step 3: Implement `raven/session/search.py`**

Read each line, skip `_type` records, count every dict with a `role` as one wire message, and keep `(index, role, at, text)` only when: `role == "user"` with no `origin`/`delegated`, or `role == "assistant"` with no `turn_ended`/`notice` and `silent is not True`, and the flattened text is non-empty. Match with `query.lower() in text.lower()`; snippet is 24 characters before and 64 after, with `...` on a cut side. Cache per path and `(st_mtime_ns, st_size)` with a 256-file LRU. Session-manager rewrites and deletes invalidate the corresponding entry. The cache lock covers lookups and updates, leaving file reads outside it. Sessions are scanned in the given order; hits within one are newest index first.

- [ ] **Step 4: Run test to verify it passes**

Run: `UV_PROJECT_ENVIRONMENT=/Evermind/sh_evermind/xuedizhan/Raven/.venv uv run --frozen --no-sync pytest tests/test_session_search.py -q`
Expected: PASS.

- [ ] **Step 5: Report and stop for review before the RPC wiring.**

---

### Task 2: `session.search` RPC contract and handler

**Files:**
- Modify: `rpc-schema/openrpc.json` (add the method next to `session.list`)
- Modify: `raven/rpc/models.py` (`SessionSearchParams`, `SessionSearchHit`, `SessionSearchResult`, `METHOD_MODELS`)
- Modify: `raven/rpc/methods/session.py` (`session_search`, registration, `__all__`)
- Test: `tests/test_rpc_session.py` (add cases; do not create a new file)
- Test: `tests/test_rpc_registration.py`, `tests/test_rpc_schema_match.py` (must stay green)

**Interfaces:**
- Consumes: `raven.session.search.search_sessions` from Task 1; `manager_for`, `load_config`, `asyncio.to_thread`.
- Produces:
  ```python
  async def session_search(params: dict, *, agent_loop_factory=None) -> dict
  # {"hits": [{"session_id","message_index","role","at","text"}], "scanned": int, "truncated": bool}
  ```
  Params: `query: str` required; `limit: int | None` (total, 1..50, default 20); `per_session: int | None` (1..10, default 5).

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_rpc_session.py`: a hit in an earlier message is returned and its `message_index` addresses the same row in `session_resume({...})["messages"]`; archived sessions are excluded; the cron channel is searched while a `subagent:` session is not; empty/blank query returns empty; `limit` caps the total; `per_session` caps one conversation.

- [ ] **Step 2: Run tests to verify they fail**

Run: `UV_PROJECT_ENVIRONMENT=/Evermind/sh_evermind/xuedizhan/Raven/.venv uv run --frozen --no-sync pytest tests/test_rpc_session.py -q -k search`
Expected: FAIL, `session_search` is not defined.

- [ ] **Step 3: Add the contract and handler**

Models use `_Strict`; `at` is `str | None` and omitted from the OpenRPC `required` list. The handler lists `channels=["tui", "cron"]`, drops archived entries, sorts by `last_message_at`/`updated_at` descending, and awaits `asyncio.to_thread(search_sessions, ...)`. Register `session.search` beside `session.list`.

- [ ] **Step 4: Run the tests and the contract guards**

Run: `uv run pytest tests/test_rpc_session.py tests/test_rpc_registration.py tests/test_rpc_schema_match.py -q`
Expected: PASS.

- [ ] **Step 5: Report and stop for review.**

---

### Task 3: Regenerate the TypeScript clients

**Files:**
- Modify (generated): `ui-web/src/rpc/generated.ts`, `ui-tui/src/rpc/generated.ts`

- [ ] **Step 1: Regenerate**

Run: `node ui-web/scripts/gen-rpc-client.mjs && node ui-tui/scripts/gen-rpc-types.mjs`
Expected: both write `generated.ts` and report the method count.

- [ ] **Step 2: Verify they match the contract**

Run: `node ui-web/scripts/gen-rpc-client.mjs --check && node ui-tui/scripts/gen-rpc-types.mjs --check`
Expected: both print that generated matches the contract.

---

### Task 4: Jump plumbing in the transcript island

**Files:**
- Create: `ui-web/src/state/session/jump.ts`
- Modify: `ui-web/src/features/transcript/types.ts` (`Lane.hist?: Map<number, number>`)
- Modify: `ui-web/src/features/transcript/store.ts` (`history()` records index -> segment id)
- Modify: `ui-web/src/features/transcript/mount.tsx` (`revealHistoryMessage(index)`)
- Modify: `ui-web/src/features/transcript/source.ts` (re-export)
- Modify: `ui-web/src/features/transcript/TranscriptPage.tsx` (`data-step={seg.id}` on the step root)
- Modify: `ui-web/src/state/session/registry.ts` (apply after `renderHistory`)
- Test: `ui-web/src/state/session/jump.test.ts`, `ui-web/src/features/transcript/store.test.ts`

**Interfaces:**
- Produces:
  ```ts
  // state/session/jump.ts
  export interface JumpTarget { sessionId: string; index: number }
  export function want(t: JumpTarget): void
  export function take(sessionId: string): number | null
  export function _resetForTests(): void
  // features/transcript/mount.tsx
  export function revealHistoryMessage(index: number): boolean
  ```
- `Lane.hist` maps the wire message index (as `session.resume` returns it) to the drawn segment id. It is reset at the start of each main-lane `history()` read.

- [ ] **Step 1: Write the failing tests**

`jump.test.ts`: `take` returns the stored index only for the matching session and clears it; a mismatched session leaves it pending; `_resetForTests` clears. `store.test.ts`: a history read marks a user message to its ask segment, an assistant final text to its answer, and an assistant narration to its step; a second read replaces the map.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd ui-web && npm test -- --run src/state/session/jump.test.ts src/features/transcript/store.test.ts`
Expected: FAIL (module missing / no `hist`).

- [ ] **Step 3: Implement**

In `history()`: `if (lane.main) lane.hist = new Map()`; a local `mark(i, segId)` writes only on the main lane. Mark the ask for a plain user message, the answer for a final assistant text (including the held answer path, which must remember its message index), and the step for a narration. In `revealHistoryMessage`, read `shownLane()?.hist`, call `reveal(id)`, then in `requestAnimationFrame` find `#stage [data-ask|data-answer|data-step="<id>"]`, `bringUp(row)`, and add a `.hit-flash` class for 1600 ms. In `registry.ts`, after `renderHistory(r.messages)` call `const index = jump.take(s.id); if (index !== null) revealHistoryMessage(index)`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd ui-web && npm test -- --run src/state/session/jump.test.ts src/features/transcript/store.test.ts && npm run type-check`
Expected: PASS.

---

### Task 5: Dialog shows grouped message hits

**Files:**
- Modify: `ui-web/src/chrome/SearchDialog.tsx`
- Modify: `ui-web/src/chrome/SearchDialog.test.tsx`
- Modify: `i18n/messages.json` (new `ui` keys)
- Modify (generated): `ui-tui/src/i18n/messages.generated.ts`
- Modify: `ui-web/src/styles/page.css`

**Interfaces:**
- Consumes: `gateway().call('session.search', { query })`, `ResultOf<'session.search'>`, `has('session.search')` / `gone()`, `jump.want`, `store.openSession`.
- Produces: dialog rows shaped as `{ kind: 'session', row, local } | { kind: 'hit', row, hit }`, one session header per session with local and/or message matches, its hits directly under it.

- [ ] **Step 1: Write the failing tests**

In `SearchDialog.test.tsx`, install a stub transport with `setGateway`. Cases: hits render under their session and mark the query; a session with both a title match and hits renders one header; clicking a hit opens that session and calls `jump.want` with its `session_id`/`message_index`; Enter activates the active hit; a `-32601` rejection leaves title/last matches and does not throw; the empty state appears only when both sources are empty; an IME composition does not fire a server call.

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd ui-web && npm test -- --run src/chrome/SearchDialog.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement**

Debounce the server term by 250 ms, skip while `composing(e.nativeEvent)`, guard stale responses with a generation counter, and call `gone('session.search', err)` on `-32601`. Merge: walk `rail.snap.rows` in order; emit a session item when the title/last matches or the server returned hits; emit its hits next (newest first). Header click opens without a jump; hit click calls `jump.want` then `store.openSession` then `find.toggle(false)`. Count line uses the new `gui.find.count_hits`; while the request runs show `gui.find.searching`; mark hits with `Marked`. Add the new keys and regenerate the TUI i18n copy with `node ui-tui/scripts/gen-i18n.mjs`. Styles: group header, hit row with role label and time, and a 1600 ms `.hit-flash` wash on tokens.

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd ui-web && npm test -- --run src/chrome/SearchDialog.test.tsx && npm run type-check && node scripts/gen-rpc-client.mjs --check`
Expected: PASS.

---

### Task 6: Full gates

- [ ] **Step 1: Python**

Run: `uv run pytest tests/test_session_search.py tests/test_rpc_session.py tests/test_rpc_registration.py tests/test_rpc_schema_match.py tests/test_session_manager.py -q`
Expected: PASS.

- [ ] **Step 2: Web**

Run: `cd ui-web && npm test && npm run type-check && npm run lint && node scripts/check-css.mjs`
Expected: all exit 0.

- [ ] **Step 3: Generated and repo gates**

Run: `node ui-web/scripts/gen-rpc-client.mjs --check && node ui-tui/scripts/gen-rpc-types.mjs --check && node ui-tui/scripts/gen-i18n.mjs --check && make check-source-language && make check-large-files`
Expected: all exit 0.

- [ ] **Step 4: Report results; do not commit without the maintainer's word.**
