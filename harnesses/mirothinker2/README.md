# MiroThinker 2.0 Harness Configurations

This directory holds the reference **teacher trajectory sampling** and **benchmark evaluation** configurations for
the three agentic domains of MiroThinker 2.0:

| Subdirectory | Domain | Launcher | Eval config | Sampling config |
|---|---|---|---|---|
| [`raven-code/`](raven-code/) | Coding (Terminal-Bench 2.1, SWE-bench Pro v2, SWE-bench Verified) | `agents/raven-code/run.py` | `config.eval.json` | `config.sampling.json` |
| [`raven-work/`](raven-work/) | Knowledge Work (GDPval, JobBench, Workspace-Bench-Lite) | `agents/raven-work/run.py` | `config.eval.json` | `config.sampling.json` |
| [`raven-research/`](raven-research/) | Deep Research (BrowseComp, BrowseComp-ZH, xBench-DeepSearch, HLE) | `agents/raven-research` (`raven agent`) | `config.eval.json`, `config.eval.xbench.json` | `config.sampling.json` |

Replace placeholder endpoints (`http://127.0.0.1:8000/v1`), model names, and API keys via environment variables
before running. No credentials or internal addresses are committed here.
