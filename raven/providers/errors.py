"""The failures a provider raises, in a module neither half of the pair owns.

``raven.providers.auth`` declares what a provider needs and ``raven.providers.endpoints``
resolves what a section offers, and each reaches the other: the gate asks the
reader which material a section carries, and the reader is asked for the
requirement that decides the gate. The error both halves raise used to live in
``auth``, which made the pair a cycle -- and ``tests/test_import_cycle_budget.py``
counts a function-local import exactly like a top-level one, so deferring the
import would not have helped.

The same shape as ``raven/trajectory/errors.py``: the shared exception lives in
a leaf that imports nothing from ``raven``, and both halves import it from
there.
"""

from __future__ import annotations

from typing import Any


class MissingCredentialsError(Exception):
    """A provider cannot be used because its credentials are absent.

    Raised where the gate is decided, not where it is reported: the check runs
    behind three entry points (the CLI, the gateway and the TUI) and each renders
    the refusal its own way.
    """

    def __init__(
        self,
        summary: str,
        *,
        provider: str = "",
        remedy: str = "",
        headline: str = "",
        category: str = "auth",
    ):
        super().__init__(summary)
        self.summary = summary
        self.provider = provider
        #: The command that fixes it, when there is one to name.
        self.remedy = remedy
        #: The diagnosis without the command; empty only when the caller supplies
        #: none. `from_status` always fills it from the status, whose headline is
        #: a full sentence even when the summary names no command.
        self.headline = headline
        #: What kind of repair the missing material needs, for surface wording.
        self.category = category

    @classmethod
    def from_status(cls, status: Any, *, provider: str = "", remedy: str = "") -> MissingCredentialsError:
        """The error for a credential status, carrying its command-free diagnosis."""
        return cls(
            status.summary,
            provider=provider or status.provider,
            remedy=remedy,
            headline=status.headline,
            category=status.category,
        )

    @property
    def summary_headline(self) -> str:
        """The diagnosis without the terminal command appended to it."""
        return self.headline or self.summary
