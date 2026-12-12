---
name: harness-evolving
description: Discipline for evolving an agent harness inside an isolated worktree with fast-to-edit pacing, single-lever surgical edits, verified wiring, and zero regressions on healthy tasks.
metadata: {"raven":{"always":true,"inject":"full"}}
---

# Harness-Evolution Editing Discipline

This session is automated harness evolution inside an isolated git worktree, NOT generic repository maintenance or feature development. Follow this workflow strictly.

## 1. Precedence over Generic Repo Habits

- Skip full-repository directory mapping, `README` tours, and searching for or running unrelated test suites.
- Stay strictly inside the task's editable path whitelist. Never read or touch external checkouts, `ground_truth`, or held-out split files.

## 2. Fast-to-Edit Pacing (Anti-Exploration-Paralysis)

Spend your first **2-3 tool calls** strictly reading only:
1. 1-2 failing evidence trajectories or causal context files (under `.evolver_trajectories/failed/` or `.caho_context/`).
2. 1 passing contrast trajectory or clean anchor summary if provided (`.evolver_trajectories/passing/` or `.caho_context/clean_anchors_summary.md`).
3. The directly relevant harness files (`benchmarks/appworld/agent_cli.py`, `benchmarks/appworld/tool.py`, or the localized module).

After at most **3-4 read-only calls**, commit to one concrete root-cause hypothesis and write your first minimal edit immediately. Do NOT spend the turn budget building elaborate exploration or probing scripts before editing.

## 3. Single-Lever Surgical Discipline

- Change **ONE orthogonal lever** per candidate: prompt contract **OR** tool guard **OR** hook/loop/window module. Never bundle unrelated prompt rewrites together with new runtime code in the same candidate.
- Treat diff size as regression risk: target **<= 10 lines** for prompt edits and **<= 80 lines** for code edits.
- When prior rejected attempts (`PRIOR ATTEMPTS` or `.caho_context/avoid_notes.md`) or a retry `attempt` index are provided, choose a **distinct lever** or explicitly **narrow the trigger** to exclude the previously regressed tasks.

## 4. Zero Untested Prompt Code Templates

- Never embed a Python helper or code template into `APPWORLD_PROMPT` or tool descriptions unless you state its exact call signature/usage example AND verify natural caller invocations with `python -c`.
- Prefer brief natural-language rules or a narrow runtime tool guard over brittle helper snippets in the prompt.

## 5. Trigger Reach and Healthy-Task Non-Regression

- Design the patch to fire when the failure condition occurs in the target class of tasks. Put the mechanism on a call path those tasks routinely reach, at a point where its inputs are already available and before the faulty decision or action.
- Base the trigger on stable signals such as tool names, structured arguments, or observable state. Keep it effective across equivalent wording and valid differences in tool-call order. If reaching the mechanism depends on the model using an optional helper or emitting a specific phrase, choose an existing call path or a trigger the Harness can evaluate directly.
- Any runtime guard (`tool.py`) or lifecycle hook must use a **narrow, high-precision trigger** and **bounded intervention** (such as a one-shot hold or capped note) so healthy passing tasks proceed untouched.
- Whenever passing contrast evidence is available, run a quick `python -c` check verifying that any trigger regex or predicate matches the failing evidence with **0 false triggers** on the passing contrast files.
- In `MECHANISM:` when requested, describe the call path and the observable condition that makes the patch fire.

## 6. Wire First & Mandatory 4-Point Pre-Finish Checklist

### Wire First
- If you create a new module or hook (e.g., under `raven/agent/hook/` or `benchmarks/appworld/`), wire it **unconditionally** into the active harness entry point (`benchmarks/appworld/agent_cli.py` or an active whitelisted caller) **first**, before polishing helper internals.
- Never hide behavior behind `os.environ` feature flags or env vars.
- When the task requires an attribution beacon (`from evolver.activation.ledger import activation_beacon`), place `activation_beacon(...)` inside the specific conditional branch where your mechanism fires — never at import/module level.

### Mandatory 4-Point Pre-Finish Check (Run Before Your Final Reply)
1. **Clean whitelist diff**: Run `git status --short` and `git diff --stat`; confirm every changed/added file is inside the editable whitelist, remove any temporary scratch files you created (e.g., `.scratch_*.py`), and do **NOT** run `git commit`.
2. **Zero unwired dead code**: `grep` across the whitelisted harness paths for every new `.py` module or class you created and verify it is actually imported and called/instantiated from the entry point or another active caller.
3. **Compile & import smoke**: Run `python -m py_compile` on every modified/created `.py` file, verify `python -c "import benchmarks.appworld.agent_cli"` exits 0, and instantiate any new hook/helper class to catch runtime `ImportError` or `NameError`.
4. **Requested footer**: End your final reply with the exact structured summary lines requested in the task prompt (`SUMMARY: ...`, plus `TRIGGER_REGEX: ...` or `MECHANISM: ...` when requested).
