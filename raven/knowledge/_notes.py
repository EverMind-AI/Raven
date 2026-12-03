"""What went wrong during a parse that did not stop it.

A parser has two kinds of bad news and only one way to report it. A file it
cannot read at all is an exception, which fails the document and puts the
reason on its row. A *part* of a file it could not read is neither: the
document is still worth indexing, and raising would throw away the ninety
paragraphs that parsed to report the one picture that did not.

Before this, that second kind went to the log. The document indexed, the row
said ready, and nothing anywhere said that half its figures are missing from
what a search can reach -- which is the failure mode a reader cannot discover
by looking, because the file is searchable and the answers are merely worse.

So a parse collects notes, and the manager writes them onto the document beside
its status. A context variable rather than a return value because
``ParserBase.parse`` answers with sections: threading a second channel through
every parser, every caller and every test would be a large change to say one
small thing, and a parser deep in a figure loop is the only place that knows.

Mutating the list is what crosses a task boundary, not setting it: a coroutine
started with ``asyncio.gather`` copies the context, so it sees the same list
object and appends to it, while a ``set`` inside it would be invisible here.
That is exactly the shape the figure loop needs.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar


class _Collected(list[str]):
    """One parse's notes, and which of them must survive a row's cap.

    A list rather than a second context variable: :func:`joined` is handed the
    notes alone, after the collector has been reset, so the terminal one has to
    travel with them.
    """

    def __init__(self) -> None:
        super().__init__()
        self.final: set[str] = set()


_notes: ContextVar["_Collected | None"] = ContextVar("knowledge_parse_notes", default=None)


@contextmanager
def collecting() -> Iterator[_Collected]:
    """Collect the notes written while parsing, and hand them back.

    Reentrant by way of the token: a nested parse (a ``.doc`` converted and
    handed to the Word parser) restores the outer collector rather than
    clearing it.
    """
    notes = _Collected()
    token = _notes.set(notes)
    try:
        yield notes
    finally:
        _notes.reset(token)


def note(message: str, *, final: bool = False) -> None:
    """Record one thing the reader should know about this parse.

    Does nothing outside :func:`collecting`, so a parser called directly -- by
    a test, by a script -- behaves exactly as it did before notes existed.

    Deduplicated, because the natural way to write one of these is inside a
    loop over figures, and "a picture could not be read" said forty times is a
    row nobody can read.

    ``final`` marks the note that explains a parse which produced nothing at
    all. :func:`joined` keeps it even when the cap trims the others: it is
    written last, and it is the one that says why the row is empty.
    """
    bucket = _notes.get()
    if bucket is None or not message:
        return
    if message not in bucket:
        bucket.append(message)
    if final:
        bucket.final.add(message)


def joined(notes: list[str], *, limit: int = 3) -> str:
    """The notes as one line for a document row.

    Capped, with the rest counted: this lands in a tooltip, and a file whose
    every figure failed for a different reason would otherwise put a paragraph
    there. A ``final`` note keeps its place whatever the cap, because the
    note that explains a document with nothing in it is the one a reader
    cannot do without, and it is the one written last.
    """
    if not notes:
        return ""
    if len(notes) <= limit:
        return " ".join(notes)
    final = getattr(notes, "final", set())
    kept = [message for message in notes if message in final]
    room = max(limit - len(kept), 0)
    shown = [message for message in notes if message not in final][:room]
    selected = [message for message in notes if message in kept or message in shown]
    return " ".join(selected) + f" (+{len(notes) - len(selected)} more)"


__all__ = ["collecting", "joined", "note"]
