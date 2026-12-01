"""The field names a persisted row files the form it was sent under, and the
live mark the history projection puts on the rows it rebuilds.

They live here rather than beside the runtime-context reader that defines what
they mean, because the token estimator has to count them and
``raven.context_engine`` imports the estimator: the constants are below both, so
neither has to reach across for the other.
"""

WIRE_CONTENT_FIELD = "wire_content"
"""The body a user or tool row was sent with, when the display content differs.

``content`` keeps what a reader sees (the user's words, the filed image note);
this keeps the body the model received (an attachment note, a hook rewrite, the
live withdrawn-picture note). The history projection replays it instead of
``content``.
"""

WIRE_AFTER_FIELD = "wire_after"
"""Rows the model was sent after a kept row that never become display rows.

The empty placeholder, the nudge, the continuation a recovery appended, and the
user message that carries a tool result's pictures on a transport that cannot
put one in ``role="tool"``: the model was shown them, but they are scaffolding.
They ride the kept row they followed and the history projection inserts them
back in place.
"""

WIRE_REPLAYED_MARK = "_wire_replayed"
"""Set on a row the history projection replayed from a parent's ``wire_after``.

Live only: the projection adds it after filtering the row to provider keys, so
the transport drops it and no session row carries it. The in-turn head summary
reads it to keep its cut out of the middle of a sent turn.
"""

WIRE_ATTACHED_IMAGE_FIELD = "attached_image"
"""Marks a ``wire_after`` row as the message carrying a tool result's pictures.

Its pictures are archived the way an inline picture's are (``_image_refs``), so
the replay rebuilds them only for a model that can see one, and puts back the
live mark the image window tells a tool's picture from the user's own by.
"""

WIRE_ATTACHED_NOTICE_FIELD = "attached_notice"
"""Where a filed tool row keeps the notice the loop wrote saying its pictures follow.

``{"at": offset, "images": count}``: the notice's offset in ``content`` and the
count it names. The loop records it as it writes the notice, so a replay to a
model that cannot see pictures -- which is sent no carrier -- rewrites that
notice and nothing else: the same words quoted anywhere else, a file the tool
read or the user's own message, are not the loop's and stay as they were sent.
A row whose content no longer holds the notice at that offset files none.
"""

WIRE_IMAGE_PROVENANCE_FIELD = "image_provenance"
"""Where a carrier's pictures came from, kept beside the archived bytes.

The live mark is turn-only; a replayable carrier keeps the same entries under
this key so a later withdrawal note can still name the tool and the round. The
reader puts them back on ``_image_sources``.
"""

TURN_SCRATCH_KEY = "_turn_scratch"
"""Set on the envelope the scratch was appended to, holding the appended text.

The history projection sets it on each row it rebuilds with a filed scratch, so
readers strip a replayed one by it too. Underscored so no provider payload
carries it (every transport sends an allowlist of keys). ``_save_turn`` pops it,
so it never reaches the session.
"""

TURN_SCRATCH_PARTS_KEY = "_turn_scratch_parts"
"""Live twin of ``TURN_SCRATCH_PARTS_FIELD``: ``[source, text]`` per part, in slot order.

Set beside ``TURN_SCRATCH_KEY`` wherever it is, and popped by ``_save_turn``.
"""

RECALLED_ITEMS_KEY = "_recalled_items"
"""Live twin of ``RECALLED_ITEMS_FIELD``: the item keys this turn's scratch carried."""

TURN_SCRATCH_FIELD = "turn_scratch"
"""The scratch text a user row was sent with, filed apart from ``content``.

The history projection puts it back in place so the replay is byte-identical.
"""

TURN_SCRATCH_TAIL_FIELD = "turn_scratch_tail"
"""What followed the scratch in the sent content: characters for a string, blocks for a list."""

TURN_SCRATCH_PARTS_FIELD = "turn_scratch_parts"
"""``[source, length]`` per scratch part, in slot order, so the parts can be rebuilt."""

RECALLED_ITEMS_FIELD = "recalled_items"
"""Keys of the recalled items the row's scratch told the model about."""

__all__ = [
    "RECALLED_ITEMS_FIELD",
    "RECALLED_ITEMS_KEY",
    "TURN_SCRATCH_FIELD",
    "TURN_SCRATCH_KEY",
    "TURN_SCRATCH_PARTS_FIELD",
    "TURN_SCRATCH_PARTS_KEY",
    "TURN_SCRATCH_TAIL_FIELD",
    "WIRE_AFTER_FIELD",
    "WIRE_ATTACHED_NOTICE_FIELD",
    "WIRE_ATTACHED_IMAGE_FIELD",
    "WIRE_CONTENT_FIELD",
    "WIRE_IMAGE_PROVENANCE_FIELD",
    "WIRE_REPLAYED_MARK",
]
