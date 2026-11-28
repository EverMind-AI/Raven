"""Runtime mode helper for Raven Work.

When ``RAVEN_WORK_MODE=1`` is set (set automatically by ``agents/raven-work/run.py``),
shared core modules switch to the unattended office defaults originally shipped on
``feat/raven_work`` without altering default Raven, Raven-Code, or Raven-Research
behaviour when unset.
"""

from __future__ import annotations

import os


def is_work_mode() -> bool:
    """Return True when the Raven Work runtime overrides are active."""
    return os.environ.get("RAVEN_WORK_MODE") == "1"
