"""Prompt-token estimation counts tool calls and reasoning fields for consolidation triggers."""

from __future__ import annotations

import asyncio
import random
from unittest.mock import AsyncMock, MagicMock

import pytest
import regex

from raven.memory_engine.consolidate.consolidator import MemoryConsolidator
from raven.session.manager import Session
from raven.utils import images, tokens


@pytest.mark.parametrize("after_scope", [False, True])
def test_estimates_outside_a_trim_do_not_share_cached_state(monkeypatch, after_scope) -> None:
    calls: list[str] = []

    class MeasuredEncoding:
        def encode(self, payload):
            calls.append(payload)
            return list(payload)

    monkeypatch.setattr(tokens.tiktoken, "get_encoding", lambda _name: MeasuredEncoding())
    history = [{"role": "user", "content": "unscoped estimate"}]
    if after_scope:
        with tokens.reuse_prompt_tokenization():
            tokens.estimate_prompt_tokens(history)
        calls.clear()
    tokens.estimate_prompt_tokens(history)
    tokens.estimate_prompt_tokens(history)
    assert calls == ["unscoped estimate", "unscoped estimate"]


def test_reused_prompt_tokenization_matches_whole_payload_counts() -> None:
    rng = random.Random(886)
    atoms = ["alpha", "123456", "?!", "\n", "\r", "\t", " ", "  ", "A\u0301", "\u2603", "{}", "'s"]
    histories = [
        [{"role": "user", "content": "".join(rng.choices(atoms, k=rng.randrange(1, 60)))} for _ in range(5)]
        for _ in range(100)
    ]
    histories += [[{"role": "user", "content": "repeat"}] * count for count in (5, 2, 7, 1, 0)]
    expected = [tokens.estimate_prompt_tokens(history) for history in histories]

    with tokens.reuse_prompt_tokenization():
        assert [tokens.estimate_prompt_tokens(history) for history in histories] == expected


def test_cache_boundaries_match_the_selected_encoding() -> None:
    history = [{"role": "user", "content": "!\n/s"}]
    expected = tokens.estimate_prompt_tokens(history)
    with tokens.reuse_prompt_tokenization():
        tokens.estimate_prompt_tokens([{"role": "user", "content": "warmup"}])
        assert tokens.estimate_prompt_tokens(history) == expected


@pytest.mark.parametrize("reset", ["empty", "unavailable"])
def test_the_initial_prompt_is_forgotten_when_the_cache_clears(monkeypatch, reset) -> None:
    history = [{"role": "user", "content": "The first prompt has more than one token."}]
    expected = tokens.estimate_prompt_tokens(history)
    with tokens.reuse_prompt_tokenization():
        assert tokens.estimate_prompt_tokens(history) == expected
        if reset == "empty":
            tokens.estimate_prompt_tokens([])
        else:

            def unavailable(_name):
                raise RuntimeError("encoding unavailable")

            with monkeypatch.context() as patch:
                patch.setattr(tokens.tiktoken, "get_encoding", unavailable)
                tokens.estimate_prompt_tokens(history)
        assert tokens.estimate_prompt_tokens(history) == expected


def test_reused_prompt_tokens_keep_reasoning_tools_images_and_error_fallback() -> None:
    image = {"type": "image_url", "image_url": {"url": "https://example.com/image.png"}}
    history = [
        {"role": "user", "content": [{"type": "text", "text": "Look.\n"}, image]},
        {
            "role": "assistant",
            "content": "  Now.\n\n",
            "reasoning_content": "thinking",
            "thinking_blocks": [{"thinking": "more"}],
        },
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c", "function": {"name": "read", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c", "name": "read", "content": {"answer": "found"}},
    ]
    tool_definitions = [{"type": "function", "function": {"name": "read"}}]
    cases = [
        (history, tool_definitions),
        (history[1:], []),
        ([{"role": "user", "content": "<|endoftext|>"}], []),
        (history, tool_definitions),
    ]
    expected = [tokens.estimate_prompt_tokens(messages, tools) for messages, tools in cases]

    with tokens.reuse_prompt_tokenization():
        assert [tokens.estimate_prompt_tokens(messages, tools) for messages, tools in cases] == expected


def test_prompt_token_cache_is_nested_scoped_and_drops_removed_text(monkeypatch) -> None:
    real = tokens.tiktoken.get_encoding("cl100k_base")
    encoded: list[str] = []

    class MeasuredEncoding:
        def encode(self, payload):
            encoded.append(payload)
            return real.encode(payload)

    monkeypatch.setattr(tokens.tiktoken, "get_encoding", lambda _name: MeasuredEncoding())
    first = [{"role": "user", "content": "first"}]
    second = [{"role": "user", "content": "second"}]
    with tokens.reuse_prompt_tokenization():
        tokens.estimate_prompt_tokens(first)
        with tokens.reuse_prompt_tokenization():
            tokens.estimate_prompt_tokens(second)
        before = len(encoded)
        tokens.estimate_prompt_tokens(first)
        assert len(encoded) == before
        tokens.estimate_prompt_tokens(second)
        before = len(encoded)
        tokens.estimate_prompt_tokens(first)
        assert encoded[before:] == ["first"]
        for unavailable in ([], [{"role": "user", "content": "<|endoftext|>"}]):
            tokens.estimate_prompt_tokens(unavailable)
            before = len(encoded)
            tokens.estimate_prompt_tokens(first)
            assert encoded[before:] == ["first"]
    before = len(encoded)
    tokens.estimate_prompt_tokens(first)
    assert encoded[before:] == ["first"]


def test_prompt_token_cache_is_released_when_the_trim_raises(monkeypatch) -> None:
    encoding = _FakeEncoding()
    calls: list[str] = []

    def encode(payload):
        calls.append(payload)
        return list(payload)

    monkeypatch.setattr(encoding, "encode", encode)
    monkeypatch.setattr(tokens.tiktoken, "get_encoding", lambda _name: encoding)
    history = [{"role": "user", "content": "unchanged"}]
    with pytest.raises(RuntimeError, match="builder failed"):
        with tokens.reuse_prompt_tokenization():
            tokens.estimate_prompt_tokens(history)
            raise RuntimeError("builder failed")
    tokens.estimate_prompt_tokens(history)
    assert calls == ["unchanged", "unchanged"]


class _FakeEncoding:
    def encode(self, payload: str) -> list[str]:
        return list(payload)


def test_estimate_prompt_tokens_counts_assistant_tool_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        tokens.tiktoken,
        "get_encoding",
        lambda _name: _FakeEncoding(),
    )
    msg = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": "x" * 10_000,
                },
            },
        ],
    }

    prompt_tokens = tokens.estimate_prompt_tokens([msg])
    message_tokens = tokens.estimate_message_tokens(msg)

    assert prompt_tokens >= message_tokens
    assert prompt_tokens > 10_000


def test_estimate_counts_reasoning_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        tokens.tiktoken,
        "get_encoding",
        lambda _name: _FakeEncoding(),
    )
    base = {"role": "assistant", "content": "answer"}
    with_reasoning = {
        "role": "assistant",
        "content": "answer",
        "reasoning_content": "r" * 5_000,
        "thinking_blocks": [{"thinking": "t" * 5_000}],
    }

    assert tokens.estimate_message_tokens(with_reasoning) > tokens.estimate_message_tokens(base)
    assert tokens.estimate_prompt_tokens([with_reasoning]) > tokens.estimate_prompt_tokens([base])
    assert tokens.estimate_message_tokens(with_reasoning) > 10_000


def test_estimate_prompt_tokens_fallback_counts_tool_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise(_name: str) -> object:
        raise RuntimeError("encoding unavailable")

    monkeypatch.setattr(tokens.tiktoken, "get_encoding", _raise)
    msg = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "edit_file",
                    "arguments": "x" * 40_000,
                },
            },
        ],
    }

    assert tokens.estimate_prompt_tokens([msg]) > 10_000


def test_consolidator_prompt_estimate_counts_tool_calls_for_trigger(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(
        tokens.tiktoken,
        "get_encoding",
        lambda _name: _FakeEncoding(),
    )
    session = Session(
        key="cli:default",
        messages=[
            {"role": "user", "content": "please write a large file"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "write_file",
                            "arguments": "x" * 70_000,
                        },
                    },
                ],
            },
        ],
    )

    consolidator = MemoryConsolidator(
        workspace=tmp_path,
        provider=object(),
        model="test-model",
        sessions=object(),
        context_window_tokens=65_536,
        build_messages=lambda **kwargs: [
            {"role": "system", "content": "system"},
            *kwargs["history"],
            {"role": "user", "content": kwargs["current_message"]},
        ],
        get_tool_definitions=lambda: [],
    )

    estimated, source = consolidator.estimate_session_prompt_tokens(session)

    assert source == "tiktoken"
    assert estimated > consolidator.context_window_tokens


def test_token_consolidation_triggers_on_tool_call_payload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.setattr(
        tokens.tiktoken,
        "get_encoding",
        lambda _name: _FakeEncoding(),
    )
    session = Session(
        key="cli:default",
        messages=[
            {"role": "user", "content": "please write a large file"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "write_file",
                            "arguments": "x" * 2_000,
                        },
                    },
                ],
            },
            {"role": "user", "content": "continue"},
        ],
    )
    sessions = MagicMock()
    consolidator = MemoryConsolidator(
        workspace=tmp_path,
        provider=object(),
        model="test-model",
        sessions=sessions,
        context_window_tokens=1_000,
        build_messages=lambda **kwargs: [
            {"role": "system", "content": "system"},
            *kwargs["history"],
            {"role": "user", "content": kwargs["current_message"]},
        ],
        get_tool_definitions=lambda: [],
    )
    consolidator.consolidate_messages = AsyncMock(return_value=True)
    consolidator.maybe_refresh_hot_tags = AsyncMock(return_value=0)

    asyncio.run(consolidator.maybe_consolidate_by_tokens(session))

    assert session.last_consolidated == 2
    consolidator.consolidate_messages.assert_awaited_once()
    sessions.save.assert_called_once_with(session)


def _png(width: int, height: int, *, compress: int = 0) -> bytes:
    """Minimal valid PNG. ``compress=0`` keeps the payload incompressible, which
    is what makes a real photo's data URI dwarf its token cost."""
    import hashlib
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    noise = hashlib.sha256(b"raven").digest()
    blob = noise * ((width * 3 * height) // len(noise) + 2)
    raw = b"".join(b"\x00" + blob[y * width * 3 : (y + 1) * width * 3] for y in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, compress))
        + chunk(b"IEND", b"")
    )


def _data_uri(png: bytes) -> str:
    import base64

    return "data:image/png;base64," + base64.b64encode(png).decode()


def test_estimate_image_tokens_matches_anthropic_published_values() -> None:
    # Published examples from Anthropic's vision docs (28x28 patches, cap 1568).
    assert images.estimate_image_tokens(1000, 1000) == 1296
    assert images.estimate_image_tokens(100, 100) == 16
    # Beyond the cap the charge saturates rather than growing with area.
    assert images.estimate_image_tokens(8000, 8000) == 1568


def test_image_pixel_size_survives_every_real_jpeg_variant() -> None:
    """The SOF walk must not desync on markers that carry no length field.

    Reading a standalone marker's payload as a segment length used to abandon the
    walk, which silently fell back to charging the per-image ceiling.
    """
    import io

    from PIL import Image

    def jpg(**kw) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (640, 480), (1, 2, 3)).save(buf, "JPEG", **kw)
        return buf.getvalue()

    plain = jpg()
    variants = {
        "plain": plain,
        "exif": jpg(exif=b"Exif\x00\x00" + b"\x00" * 64),
        "progressive": jpg(progressive=True),
        "restart_blocks": jpg(restart_marker_blocks=4),
        "optimized": jpg(optimize=True),
        # Standalone markers: TEM and RST0 have no length field.
        "tem_marker": plain[:2] + b"\xff\x01" + plain[2:],
        "rst_marker": plain[:2] + b"\xff\xd0" + plain[2:],
        # Fill bytes are legal before any marker.
        "fill_bytes": plain[:2] + b"\xff\xff\xff" + plain[2:],
    }
    for label, data in variants.items():
        assert images.image_pixel_size(data) == (640, 480), label


def test_image_pixel_size_returns_none_on_malformed_jpeg_without_raising() -> None:
    """Unparseable is fine -- the caller charges the ceiling, which over-estimates
    in the safe direction. Raising would not be fine."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (640, 480), (1, 2, 3)).save(buf, "JPEG")
    plain = buf.getvalue()

    for label, data in {
        "truncated": plain[:40],
        "garbage_tail": plain[:2] + b"\xff\xe0\x00\x02" + b"\x00" * 5,
        "zero_length_segment": plain[:2] + b"\xff\xe0\x00\x00" + plain[4:],
        "not_an_image": b"hello world",
    }.items():
        assert images.image_pixel_size(data) is None, label


def test_image_pixel_size_parses_png_gif_and_jpeg() -> None:
    assert images.image_pixel_size(_png(640, 480)) == (640, 480)

    gif = b"GIF89a" + (320).to_bytes(2, "little") + (240).to_bytes(2, "little")
    assert images.image_pixel_size(gif) == (320, 240)

    # SOF0 frame header: precision, height, width, components.
    sof = (
        b"\xff\xc0" + (11).to_bytes(2, "big") + b"\x08" + (200).to_bytes(2, "big") + (300).to_bytes(2, "big") + b"\x01"
    )
    assert images.image_pixel_size(b"\xff\xd8\xff" + b"\xe0\x00\x02" + sof) == (300, 200)

    assert images.image_pixel_size(b"not an image") is None


def test_estimate_content_part_tokens_ignores_text_parts() -> None:
    assert images.estimate_content_part_tokens({"type": "text", "text": "hi"}) is None
    assert images.estimate_content_part_tokens("not a dict") is None


def test_estimate_content_part_tokens_charges_ceiling_for_unparseable_image() -> None:
    remote = {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}
    assert images.estimate_content_part_tokens(remote) == images._IMAGE_TOKEN_CAP

    corrupt = {"type": "image_url", "image_url": {"url": "data:image/png;base64,!!!!"}}
    assert images.estimate_content_part_tokens(corrupt) == images._IMAGE_TOKEN_CAP


def test_image_data_uri_is_billed_by_patch_area_not_base64_length() -> None:
    """Regression: counting the data URI as text charged ~2000x the real cost on
    a multi-megabyte image, starving the history budget."""
    png = _png(1000, 1000)
    block = {"type": "image_url", "image_url": {"url": _data_uri(png)}}
    message = {"role": "user", "content": [block, {"type": "text", "text": "describe"}]}

    # The data URI really is enormous -- the assertion below is not vacuous.
    assert len(block["image_url"]["url"]) > 3_000_000

    estimate = tokens.estimate_prompt_tokens([message])
    assert 1296 <= estimate < 1400
    assert tokens.estimate_message_tokens(message) == estimate


def test_image_tokens_survive_the_tiktoken_fallback_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Images are counted outside tiktoken, so a tokenizer failure must not drop
    them -- nor may an image-only message report zero."""
    monkeypatch.setattr(
        tokens.tiktoken,
        "get_encoding",
        lambda _name: (_ for _ in ()).throw(RuntimeError("no tokenizer")),
    )
    block = {"type": "image_url", "image_url": {"url": _data_uri(_png(280, 280))}}

    assert tokens.estimate_prompt_tokens([{"role": "user", "content": [block]}]) == 100
    assert tokens.estimate_message_tokens({"role": "user", "content": [block]}) == 100


def test_ordinary_text_counts_exactly_as_one_encode() -> None:
    enc = tokens.tiktoken.get_encoding(tokens._ENCODING_NAME)
    rng = random.Random(7)
    words = ["alpha", "beta", "path/to/file.py", "x=1", chr(0x4E2D) + chr(0x6587), "{}", "\n"]
    text = " ".join(rng.choice(words) for _ in range(20_000))

    assert tokens._encoded_len(enc, text) == len(enc.encode(text))
    assert tokens.estimate_message_tokens({"role": "tool", "content": text}) == len(enc.encode(text))


@pytest.mark.parametrize(
    "run",
    ["=", "A", "0", " ", "\n", "\t", "=" * 999 + chr(0x1F), "-" * 500 + chr(0x1C)],
    ids=["equals", "letter", "digit", "space", "newline", "tab", "equals-glued-by-us", "dashes-glued-by-fs"],
)
def test_a_long_unbroken_run_never_reaches_the_encoder_whole(monkeypatch, run) -> None:
    """tiktoken is quadratic in one piece's length; a 200K run held the loop for about twenty seconds.

    Pieces are measured with the encoding's own pattern, not with ``tokens._RUN``:
    the two disagree on what is space, and that disagreement is what escapes.
    """
    real = tokens.tiktoken.get_encoding(tokens._ENCODING_NAME)
    pieces = regex.compile(real._pat_str)
    longest: list[int] = []

    class Measured:
        def encode(self, text):
            longest.append(max((len(m.group()) for m in pieces.finditer(text)), default=0))
            return real.encode(text)

    monkeypatch.setattr(tokens.tiktoken, "get_encoding", lambda _name: Measured())
    content = "head line\n" + run * (120_000 // len(run)) + "\ntail line"

    estimate = tokens.estimate_message_tokens({"role": "tool", "content": content})
    with tokens.reuse_prompt_tokenization():
        prompt = tokens.estimate_prompt_tokens([{"role": "tool", "content": content}])

    assert max(longest) <= tokens._RUN_SLICE
    assert estimate > 0 and prompt > 0


@pytest.mark.parametrize("length", [1_000, 1_001, 1_500, 2_001, 3_000])
def test_text_after_a_sliced_run_is_counted_once(length) -> None:
    enc = tokens.tiktoken.get_encoding(tokens._ENCODING_NAME)
    run = "A" * length
    tail = " word" * 400
    slices = -(-length // tokens._RUN_SLICE)
    by_parts = sum(len(enc.encode(run[i : i + tokens._RUN_SLICE])) for i in range(0, length, tokens._RUN_SLICE))

    assert tokens._encoded_len(enc, run + tail) == by_parts + len(enc.encode(tail))
    assert abs(tokens._encoded_len(enc, run + tail) - len(enc.encode(run + tail))) <= 2 * slices


def test_a_reused_count_with_long_runs_matches_a_fresh_one() -> None:
    """The whole-payload and fragment paths of the trim cache must agree on sliced runs."""
    rng = random.Random(11)
    for _ in range(40):

        def message() -> dict:
            body = rng.choice(["=", "A", " ", "\n"]) * rng.randint(900, 3_500) + " tail " * rng.randint(0, 30)
            return {"role": "tool", "content": body}

        a = [message() for _ in range(4)]
        b = [*a[: rng.randint(1, 4)], message()]
        with tokens.reuse_prompt_tokenization():
            tokens.estimate_prompt_tokens(a)
            reused = tokens.estimate_prompt_tokens(b)
        assert reused == tokens.estimate_prompt_tokens(b)


def test_a_filed_scratch_costs_tokens() -> None:
    """The replay puts the filed scratch back into the content; its parts and keys are never sent."""
    from raven.context_engine.scratch import render_turn_scratch
    from raven.utils.wire import RECALLED_ITEMS_FIELD, TURN_SCRATCH_FIELD, TURN_SCRATCH_PARTS_FIELD

    memory = "# Memory\n\n" + "\n".join(f"- recalled fact {n}" for n in range(40))
    scratch = render_turn_scratch([memory])
    bare = {"role": "user", "content": "q"}
    filed = {**bare, TURN_SCRATCH_FIELD: scratch}
    with_records = {**filed, TURN_SCRATCH_PARTS_FIELD: [["memory", len(memory)]], RECALLED_ITEMS_FIELD: ["k" * 16] * 40}
    replayed = {"role": "user", "content": f"q\n\n{scratch}"}

    assert tokens.estimate_message_tokens(filed) > tokens.estimate_message_tokens(bare)
    assert abs(tokens.estimate_message_tokens(filed) - tokens.estimate_message_tokens(replayed)) <= 2
    assert tokens.estimate_message_tokens(with_records) == tokens.estimate_message_tokens(filed)


def test_the_context_used_anchor_is_the_newest_row_carrying_the_reading() -> None:
    messages = [
        {"role": "system", "content": "system"},
        {"role": "assistant", "content": "one", tokens.CONTEXT_USED_KEY: 500},
        {"role": "tool", "content": "a result"},
        {"role": "assistant", "content": "two", tokens.CONTEXT_USED_KEY: 900},
        {"role": "tool", "content": "another result"},
    ]

    assert tokens.context_used_anchor(messages, 900) == 3
    assert tokens.context_used_anchor(messages, 500) == 1
    assert tokens.context_used_anchor(messages, 0) == -1
    assert tokens.context_used_anchor(messages, 901) == -1
    assert tokens.context_used_anchor(None, 900) == -1


def test_a_prompt_is_sized_from_the_reading_plus_cl100k_for_what_was_added() -> None:
    system = {"role": "system", "content": "system"}
    anchor = {"role": "assistant", "content": "first answer", tokens.CONTEXT_USED_KEY: 1_200}
    added = {"role": "tool", "content": "run the tests " * 40}
    tools = [{"type": "function", "function": {"name": "exec"}}]
    messages = [system, {"role": "user", "content": "task"}, anchor, added]

    estimate = tokens.estimate_prompt_tokens_with_reading(messages, tools, reading=1_200, anchor=2)

    assert estimate == 1_200 + tokens.estimate_prompt_tokens([added])


def test_a_rewritten_system_message_moves_the_reading_by_its_delta() -> None:
    base = "host prefix"
    billed_system = {"role": "system", "content": base + "\n\n" + "old repository rule " * 50}
    billed_system_tokens = tokens.estimate_prompt_tokens([billed_system])
    anchor = {"role": "assistant", "content": "answer", tokens.CONTEXT_USED_KEY: 900}
    added = {"role": "tool", "content": "tool output " * 30}
    candidate_system = {"role": "system", "content": base + "\n\nnew repository rule"}
    candidate = [candidate_system, {"role": "user", "content": "task"}, anchor, added]

    estimate = tokens.estimate_prompt_tokens_with_reading(
        candidate, reading=900, anchor=2, system_tokens=billed_system_tokens
    )

    assert estimate == (
        900
        + tokens.estimate_prompt_tokens([added])
        + tokens.estimate_prompt_tokens([candidate_system])
        - billed_system_tokens
    )


def test_a_reading_without_its_anchor_falls_back_to_estimating_the_prompt() -> None:
    messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]

    assert tokens.estimate_prompt_tokens_with_reading(messages, reading=700, anchor=-1) == (
        tokens.estimate_prompt_tokens(messages)
    )
    assert tokens.estimate_prompt_tokens_with_reading(messages) == tokens.estimate_prompt_tokens(messages)
