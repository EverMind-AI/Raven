"""Tests for the weixin adapter package — AES media crypto round-trip,
iLink protocol helpers, and inbound item parsing. Pure surface; no live
iLink connection / WeChat account required."""

import asyncio
import base64
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from loguru import logger

from raven.channels.adapters.weixin import crypto
from raven.channels.adapters.weixin import protocol as p
from raven.channels.adapters.weixin.channel import SessionEndedError, WeixinChannel
from raven.gateway.outlet import ChannelOutletAdapter
from raven.providers.transcription import TranscriptionResult
from raven.spine import ChatType, Media, MediaOut, Source, Text
from raven.spine import delivery as delivery_mod
from raven.spine.delivery import DeliveryHub
from tests.conftest import make_channel_config, with_channel_fields


def _channel():
    ch = WeixinChannel(make_channel_config("weixin"))
    ch.config = with_channel_fields(ch.config, allow_from=["*"])
    ch.intake.set_submit(AsyncMock())
    return ch


_KEY16 = b"0123456789abcdef"
_KEY_RAW_B64 = base64.b64encode(_KEY16).decode()  # base64 of 16 raw bytes
_KEY_HEX_B64 = base64.b64encode(_KEY16.hex().encode()).decode()  # base64 of 32 hex chars


# ── crypto ────────────────────────────────────────────────────────────


def test_parse_aes_key_raw_and_hex_flavours():
    assert crypto.parse_aes_key(_KEY_RAW_B64) == _KEY16
    assert crypto.parse_aes_key(_KEY_HEX_B64) == _KEY16


def test_encrypt_decrypt_roundtrip_raw_key():
    enc = crypto.encrypt(b"hello world", _KEY_RAW_B64)
    assert enc != b"hello world"
    assert crypto.decrypt(enc, _KEY_RAW_B64) == b"hello world"


def test_encrypt_decrypt_roundtrip_hex_key():
    enc = crypto.encrypt(b"some longer payload here", _KEY_HEX_B64)
    assert crypto.decrypt(enc, _KEY_HEX_B64) == b"some longer payload here"


def test_unpad_pkcs7_valid_and_invalid():
    assert crypto.unpad_pkcs7(b"abcdefghijk" + bytes([5]) * 5) == b"abcdefghijk"
    assert crypto.unpad_pkcs7(b"abc") == b"abc"  # not block-aligned -> returned as-is


def test_parse_aes_key_rejects_bad_length():
    import pytest

    with pytest.raises(ValueError):
        crypto.parse_aes_key(base64.b64encode(b"short").decode())


def test_encrypt_raises_on_bad_key():
    """Upload-side encryption must fail loudly, never upload plaintext while
    advertising an AES key (silently corrupted media for the receiver)."""
    import pytest

    with pytest.raises(ValueError):
        crypto.encrypt(b"data", base64.b64encode(b"short").decode())


def test_encrypt_raises_without_backend(monkeypatch):
    import pytest

    monkeypatch.setattr(crypto, "_run_ecb", lambda *a, **k: None)
    key = base64.b64encode(b"0123456789abcdef").decode()
    with pytest.raises(RuntimeError):
        crypto.encrypt(b"data", key)


def test_decrypt_keeps_lenient_fallback(monkeypatch):
    """Download side intentionally stays lenient: raw bytes are still the best
    available result when the backend is missing."""
    monkeypatch.setattr(crypto, "_run_ecb", lambda *a, **k: None)
    key = base64.b64encode(b"0123456789abcdef").decode()
    assert crypto.decrypt(b"data", key) == b"data"


# ── protocol ──────────────────────────────────────────────────────────


def test_build_client_version():
    assert p.build_client_version("2.1.1") == (2 << 16) | (1 << 8) | 1
    assert p.build_client_version("3") == (3 << 16)


def test_ext_for_type():
    assert p.ext_for_type("image") == ".jpg"
    assert p.ext_for_type("voice") == ".silk"
    assert p.ext_for_type("file") == ""
    assert p.ext_for_type("unknown") == ""


def test_has_downloadable_media_locator():
    assert p.has_downloadable_media_locator({"full_url": "http://x"}) is True
    assert p.has_downloadable_media_locator({"encrypt_query_param": "q"}) is True
    assert p.has_downloadable_media_locator({}) is False
    assert p.has_downloadable_media_locator(None) is False


def test_build_headers():
    h = p.build_headers("tok", "rt")
    assert h["Authorization"] == "Bearer tok"
    assert h["SKRouteTag"] == "rt"
    assert "X-WECHAT-UIN" in h
    assert "Authorization" not in p.build_headers("")  # no token -> no bearer


# ── inbound item parsing (pure) ───────────────────────────────────────


def test_render_text_plain():
    assert WeixinChannel._render_text_item({"text_item": {"text": "hi"}}) == ["hi"]


def test_render_text_quoted_media_is_just_reply():
    item = {"text_item": {"text": "reply"}, "ref_msg": {"message_item": {"type": p.ITEM_IMAGE}}}
    assert WeixinChannel._render_text_item(item) == ["reply"]


def test_render_text_quoted_text_includes_quote():
    item = {
        "text_item": {"text": "reply"},
        "ref_msg": {"title": "T", "message_item": {"type": p.ITEM_TEXT, "text_item": {"text": "orig"}}},
    }
    out = WeixinChannel._render_text_item(item)[0]
    assert "[quoted:" in out and "reply" in out and "orig" in out


def test_typed_item():
    assert WeixinChannel._typed_item({"image_item": {"k": 1}}, p.ITEM_IMAGE) == {"k": 1}


def test_first_quoted_media():
    items = [{"type": p.ITEM_TEXT, "ref_msg": {"message_item": {"type": p.ITEM_FILE, "file_item": {"file_name": "a"}}}}]
    kind, typed = WeixinChannel._first_quoted_media(items)
    assert kind == p.ITEM_FILE
    assert typed == {"file_name": "a"}


def test_first_quoted_media_none():
    assert WeixinChannel._first_quoted_media([{"type": p.ITEM_TEXT}]) is None


# ── outbound message envelope ─────────────────────────────────────────


def test_bot_msg_shape():
    ch = _channel()
    m = ch._bot_msg("u1", "ctok", [{"type": p.ITEM_TEXT, "text_item": {"text": "hi"}}])
    assert m["to_user_id"] == "u1"
    assert m["from_user_id"] == ""
    assert m["message_type"] == p.MESSAGE_TYPE_BOT
    assert m["message_state"] == p.MESSAGE_STATE_FINISH
    assert m["client_id"].startswith("raven-")
    assert m["item_list"][0]["text_item"]["text"] == "hi"
    assert m["context_token"] == "ctok"


def test_bot_msg_omits_empty_fields():
    m = _channel()._bot_msg("u1", "")
    assert "item_list" not in m
    assert "context_token" not in m


# ── outbound send (new contract: chat_id, content, media) ─────────────


def _send_ch():
    ch = _channel()
    ch._client = object()
    ch._token = "tok"
    ch._context_tokens = {"u1": "ctok"}
    ch._typing.start = AsyncMock()
    ch._typing.stop = AsyncMock()
    ch._stop_typing = AsyncMock()
    ch._send_text = AsyncMock()
    ch._send_one_media = AsyncMock()
    return ch


def test_send_text_reaches_send_text_with_chat_id_and_content():
    ch = _send_ch()
    asyncio.run(ch.send("u1", "hello there"))
    ch._send_text.assert_awaited_once_with("u1", "hello there", "ctok")
    ch._send_one_media.assert_not_called()


def test_send_media_reaches_send_one_media():
    ch = _send_ch()
    asyncio.run(ch.send("u1", "", media=["/media/x.jpg"]))
    ch._send_one_media.assert_awaited_once_with("u1", "/media/x.jpg", "ctok")
    ch._send_text.assert_not_called()  # empty content -> no text part


def test_send_carry_nothing_always_clears_remote_typing():
    # No metadata/_progress anymore: every send stops typing up-front and clears
    # the remote indicator in the finally (clear_remote=True unconditionally).
    ch = _send_ch()
    asyncio.run(ch.send("u1", "hi"))
    ch._stop_typing.assert_awaited_once_with("u1", clear_remote=True)
    ch._typing.stop.assert_awaited_once_with("u1", clear_remote=True)


def test_send_asks_for_a_new_scan_once_the_session_was_dropped():
    """What the delivery hub logs is all the reader gets, so the sentence has to
    name the one thing that fixes an account WeChat signed out -- which an
    adapter that never got its client off the ground does not."""
    ch = _send_ch()
    ch._token = ""
    with pytest.raises(RuntimeError, match="Settings"):
        asyncio.run(ch.send("u1", "hi"))

    ch._client = None
    with pytest.raises(RuntimeError, match="not initialized"):
        asyncio.run(ch.send("u1", "hi"))


def test_send_raises_when_context_token_missing():
    ch = _send_ch()
    ch._context_tokens = {}
    with pytest.raises(RuntimeError):
        asyncio.run(ch.send("u1", "hi"))


def _post_returning(data: dict):
    async def fake_post(endpoint, body=None, *, auth=True):
        return data

    return fake_post


def test_send_text_raises_when_ret_nonzero_but_errcode_zero():
    """iLink can refuse a send with ret=-2 while errcode stays 0; the send
    must raise rather than hand the caller a false delivery receipt (the
    verdict _poll_once already applies to its own answers)."""
    ch = _channel()
    ch._post = _post_returning({"ret": -2, "errcode": 0, "errmsg": "prepare failed"})
    with pytest.raises(RuntimeError, match=r"send text error \(ret=-2 errcode=0\): prepare failed"):
        asyncio.run(ch._send_text("u1", "test", "ctok"))


def test_send_text_still_raises_on_nonzero_errcode():
    ch = _channel()
    ch._post = _post_returning({"ret": 0, "errcode": 5, "errmsg": "rate limited"})
    with pytest.raises(RuntimeError, match=r"send text error \(ret=0 errcode=5\)"):
        asyncio.run(ch._send_text("u1", "test", "ctok"))


def test_send_text_accepts_an_all_zero_verdict():
    ch = _channel()
    ch._post = _post_returning({"ret": 0, "errcode": 0})
    asyncio.run(ch._send_text("u1", "test", "ctok"))


def test_send_media_raises_when_ret_nonzero_but_errcode_zero(tmp_path):
    """The media send reads the same verdict: the CDN upload fakes answer
    clean, then sendmessage refuses with ret=-2 and errcode=0."""
    media = tmp_path / "pic.png"
    media.write_bytes(b"not really a png")

    ch = _channel()
    ch.config = with_channel_fields(ch.config, cdn_base_url="https://cdn.example")

    async def fake_post(endpoint, body=None, *, auth=True):
        if "getuploadurl" in endpoint:
            return {"upload_full_url": "https://cdn.example/upload"}
        return {"ret": -2, "errcode": 0, "errmsg": "prepare failed"}

    async def fake_cdn_post(url, content=None, headers=None):
        return SimpleNamespace(raise_for_status=lambda: None, headers={"x-encrypted-param": "p"})

    ch._post = fake_post
    ch._client = SimpleNamespace(post=fake_cdn_post)
    with pytest.raises(RuntimeError, match=r"send media error \(ret=-2 errcode=0\)"):
        asyncio.run(ch._send_media_file("u1", str(media), "ctok"))


# ── outbound send: transient vs permanent failures ────────────────────

_DELIVERED = {"ret": 0, "errcode": 0}
_REFUSED = {"ret": -2, "errcode": 0, "errmsg": "prepare failed"}
_TWO_PARTS = "a" * p.MAX_MESSAGE_LEN + "\n" + "b" * 10
_TO_U1 = Source(channel="weixin", chat_id="u1", sender_id="u1", chat_type=ChatType.DM)


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://ilink.example/ilink/bot/sendmessage")
    return httpx.HTTPStatusError(str(code), request=request, response=httpx.Response(code, request=request))


def _wired_ch(post):
    """`_send_ch` with the real text and media sends, answered by `post`."""
    ch = _send_ch()
    del ch._send_text, ch._send_one_media
    ch._post = post
    return ch


def _post_failing_with(answer):
    """A `_post` that raises `answer` when it is an exception and returns it otherwise."""

    async def post(endpoint, body=None, *, auth=True):
        if isinstance(answer, Exception):
            raise answer
        return answer

    return post


def _post_refusing_texts_from(prefix: str):
    """A sendmessage that records each text and refuses the ones starting with `prefix`."""
    sent: list[str] = []

    async def post(endpoint, body=None, *, auth=True):
        text = body["msg"]["item_list"][0]["text_item"]["text"]
        sent.append(text)
        return _REFUSED if text.startswith(prefix) else _DELIVERED

    return post, sent


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectTimeout("connect timed out"), httpx.ReadError("connection reset"), _status_error(503)],
    ids=["timeout", "transport", "5xx"],
)
def test_send_reraises_a_transient_failure_for_the_hub_to_retry(error):
    ch = _wired_ch(_post_failing_with(error))
    with pytest.raises(type(error)):
        asyncio.run(ch.send("u1", "hi"))


@pytest.mark.parametrize(
    ("answer", "logged"),
    [
        (_REFUSED, "ret=-2 errcode=0"),
        ({"ret": 0, "errcode": 5, "errmsg": "rate limited"}, "ret=0 errcode=5"),
        (_status_error(400), "HTTPStatusError: 400"),
    ],
    ids=["ret", "errcode", "4xx"],
)
def test_send_logs_a_permanent_failure_rather_than_raising_it(answer, logged):
    """A refusal comes back the same on every retry (raven.channels.errors), so
    it is logged for the operator rather than raised for the hub to replay."""
    ch = _wired_ch(_post_failing_with(answer))
    lines: list[str] = []
    sink = logger.add(lambda m: lines.append(str(m)), level="ERROR", format="{message}")
    try:
        asyncio.run(ch.send("u1", "hi"))
    finally:
        logger.remove(sink)
    assert any(logged in line for line in lines)


async def test_a_reply_whose_second_part_is_refused_reaches_the_chat_once(monkeypatch):
    """The hub replays a whole send that raises, so a raised refusal of the
    second part delivered the first one again on every retry."""
    monkeypatch.setattr(delivery_mod, "_RETRY_BASE_DELAY", 0)
    post, sent = _post_refusing_texts_from("b")
    outlet = ChannelOutletAdapter(_wired_ch(post))
    await DeliveryHub(send_max_retries=3)._deliver_with_retry(outlet, Text(content=_TWO_PARTS, source=_TO_U1))
    assert sent == ["a" * p.MAX_MESSAGE_LEN, "b" * 10]


async def test_refused_media_whose_notice_is_refused_too_is_uploaded_once(monkeypatch, tmp_path):
    """Refused media falls back to a text notice; with the notice refused as
    well and raised, the hub uploaded the file again on every retry."""
    monkeypatch.setattr(delivery_mod, "_RETRY_BASE_DELAY", 0)
    media = tmp_path / "pic.png"
    media.write_bytes(b"not really a png")
    uploads: list[str] = []

    async def post(endpoint, body=None, *, auth=True):
        if "getuploadurl" in endpoint:
            return {"upload_full_url": "https://cdn.example/upload"}
        return _REFUSED

    async def cdn_post(url, content=None, headers=None):
        uploads.append(url)
        return SimpleNamespace(raise_for_status=lambda: None, headers={"x-encrypted-param": "p"})

    ch = _wired_ch(post)
    ch._client = SimpleNamespace(post=cdn_post)
    out = MediaOut(media=(Media(path=str(media), mime="image/png", kind="image"),), source=_TO_U1)
    await DeliveryHub(send_max_retries=3)._deliver_with_retry(ChannelOutletAdapter(ch), out)
    assert uploads == ["https://cdn.example/upload"]


# ── _process_message gating + dedup (text path, no network) ───────────


def test_process_skips_bot_message():
    ch = _channel()
    asyncio.run(ch._process_message({"message_type": p.MESSAGE_TYPE_BOT, "from_user_id": "u1"}))
    ch.intake._submit.assert_not_called()


def test_process_denies_disallowed_sender():
    ch = _channel()
    ch.config = with_channel_fields(ch.config, allow_from=["only"])
    msg = {
        "message_type": p.MESSAGE_TYPE_USER,
        "from_user_id": "other",
        "message_id": "m1",
        "item_list": [{"type": p.ITEM_TEXT, "text_item": {"text": "hi"}}],
    }
    asyncio.run(ch._process_message(msg))
    ch.intake._submit.assert_not_called()


def test_process_dedup_text_message():
    ch = _channel()
    ch._save_state = lambda: None  # avoid disk write on context_token cache
    msg = {
        "message_type": p.MESSAGE_TYPE_USER,
        "from_user_id": "u1",
        "message_id": "m1",
        "context_token": "c1",
        "item_list": [{"type": p.ITEM_TEXT, "text_item": {"text": "hi"}}],
    }
    asyncio.run(ch._process_message(msg))
    asyncio.run(ch._process_message(msg))  # same message_id -> deduped
    assert ch.intake._submit.await_count == 1


# ── state persistence round-trip ──────────────────────────────────────


def test_state_save_load_roundtrip(tmp_path):
    ch = _channel()
    ch._dir = lambda: tmp_path
    ch._token = "tok"
    ch._updates_buf = "buf"
    ch._context_tokens = {"u": "c"}
    ch._save_state()

    ch2 = _channel()
    ch2._dir = lambda: tmp_path
    assert ch2._load_state() is True
    assert ch2._token == "tok"
    assert ch2._updates_buf == "buf"
    assert ch2._context_tokens == {"u": "c"}


def test_load_state_missing_file():
    ch = _channel()
    ch._dir = lambda: __import__("pathlib").Path("/nonexistent/raven-test-dir")
    assert ch._load_state() is False


def test_authenticate_with_config_token_still_loads_state(tmp_path):
    """A configured token must not skip _load_state — the get_updates cursor
    and per-chat context_tokens have to survive a restart (the old bug lost
    them, making send() raise until each chat spoke again)."""
    seed = _channel()
    seed._dir = lambda: tmp_path
    seed._token = "persisted"
    seed._updates_buf = "buf9"
    seed._context_tokens = {"u": "c"}
    seed._save_state()

    ch = _channel()
    ch.config = with_channel_fields(ch.config, token="cfg-token")
    ch._dir = lambda: tmp_path
    assert asyncio.run(ch._authenticate()) is True
    assert ch._token == "cfg-token"  # configured token wins
    assert ch._updates_buf == "buf9"  # persisted cursor survives
    assert ch._context_tokens == {"u": "c"}  # reply context survives


def test_authenticate_falls_back_to_qr(monkeypatch):
    ch = _channel()
    ch.config = with_channel_fields(ch.config, token="")
    ch._dir = lambda: __import__("pathlib").Path("/nonexistent/raven-test-dir")
    ch._qr_login = AsyncMock(return_value=True)
    assert asyncio.run(ch._authenticate()) is True
    ch._qr_login.assert_awaited_once()


def _qr_login_channel(seen: list):
    """A channel whose QR login is driven by stubs, recording pending_qr each
    time a code is published so the set-then-clear order is observable."""
    ch = _channel()
    ch._running = True
    ch._save_state = lambda: None
    ch._print_qr = lambda url: seen.append(ch.pending_qr)
    return ch


def test_qr_login_publishes_the_code_then_clears_it_on_confirm():
    """pending_qr is what the web UI polls: it has to appear as soon as the code
    is fetched and be retracted the moment login is confirmed."""
    seen: list = []
    ch = _qr_login_channel(seen)
    ch._fetch_qr = AsyncMock(return_value=("qid-1", "https://scan/1"))
    ch._get = AsyncMock(return_value={"status": "confirmed", "bot_token": "tok-1"})

    assert asyncio.run(ch._qr_login()) is True
    assert seen == ["https://scan/1"]  # published while waiting for the scan
    assert ch.pending_qr is None  # retracted on success
    assert ch._token == "tok-1"
    assert ch._paired_at > 0
    assert ch.connected is True


def test_qr_login_republishes_the_code_after_expiry():
    """An expired code is refetched; the stale one must not keep being served."""
    seen: list = []
    ch = _qr_login_channel(seen)
    ch._fetch_qr = AsyncMock(side_effect=[("qid-1", "https://scan/1"), ("qid-2", "https://scan/2")])
    ch._get = AsyncMock(side_effect=[{"status": "expired"}, {"status": "confirmed", "bot_token": "t"}])

    assert asyncio.run(ch._qr_login()) is True
    assert seen == ["https://scan/1", "https://scan/2"]
    assert ch.pending_qr is None


def test_qr_login_clears_the_code_when_it_gives_up():
    """A failed login must not leave a dead code for the UI to render."""
    seen: list = []
    ch = _qr_login_channel(seen)
    ch._fetch_qr = AsyncMock(return_value=("qid-1", "https://scan/1"))
    # Confirmed but tokenless is the one failure path that returns rather than raises.
    ch._get = AsyncMock(return_value={"status": "confirmed", "bot_token": ""})

    assert asyncio.run(ch._qr_login()) is False
    assert seen == ["https://scan/1"]
    assert ch.connected is False


def test_start_clears_a_code_the_login_gave_up_on():
    """The entrance the gateway uses needs login()'s finally too: a code left
    published after the flow gave up is still served to the page, which draws it
    as one to scan for as long as the dialog stays open."""
    ch = _channel()

    async def _gives_up():
        ch.pending_qr = "https://scan/stale"
        return False

    ch._authenticate = _gives_up
    asyncio.run(ch.start())
    assert ch.pending_qr is None
    assert ch.is_running is False


def test_a_forced_login_starts_from_nothing_the_old_account_left(tmp_path):
    """`--force` pairs a possibly different account, so everything addressed by
    the old one goes with the token: a stale context token is rejected by the
    new account, and a stale cursor replays a history that is not its own."""
    ch = _channel()
    ch._state_dir = tmp_path
    ch.config = with_channel_fields(ch.config, token="")
    ch._token = "old-token"
    ch._updates_buf = "cursor-of-the-old-account"
    ch._context_tokens = {"user-a": "ctx-a"}
    ch._save_state()
    ch._qr_login = AsyncMock(return_value=True)

    assert asyncio.run(ch.login(force=True)) is True
    ch._qr_login.assert_awaited_once()
    assert ch._updates_buf == "" and ch._context_tokens == {}
    assert not (tmp_path / "account.json").exists()


def test_login_clears_a_pending_code_on_the_way_out():
    """login()'s finally is the backstop: whatever _qr_login left behind, the
    channel must not still be advertising a code once the flow is over."""
    ch = _channel()
    ch.config = with_channel_fields(ch.config, token="")
    ch._load_state = lambda: False

    async def _leaves_a_code():
        ch.pending_qr = "https://scan/stale"
        return False

    ch._qr_login = _leaves_a_code
    assert asyncio.run(ch.login()) is False
    assert ch.pending_qr is None


# ── a session the service ended (errcode -14) ─────────────────────────


async def test_an_ended_session_is_dropped_rather_than_kept(tmp_path):
    """errcode -14 is this account being paired somewhere else: the token is
    dead for good, so keeping it -- and the file it came from -- only feeds the
    same answer to every later poll and to every later start."""
    ch = _channel()
    ch._state_dir = tmp_path
    ch._token = "dead-token"
    ch._updates_buf = "cursor-of-the-dead-session"
    ch._context_tokens = {"user-a": "ctx-a"}
    ch._save_state()
    ch._client = SimpleNamespace(timeout=None)  # _poll_once sets .timeout before posting
    ch._post = AsyncMock(return_value={"ret": 0, "errcode": p.ERRCODE_SESSION_EXPIRED})

    with pytest.raises(SessionEndedError):
        await ch._poll_once()

    assert ch._token == ""
    assert ch.connected is False
    assert ch._updates_buf == "" and ch._context_tokens == {}
    assert not (tmp_path / "account.json").exists(), "a later start would restore the dead session"


async def test_a_dropped_session_pairs_again_inside_the_running_adapter(tmp_path):
    """The reported case, driven over the adapter's HTTP boundary: the stored
    session is the one the service ended when the account was paired on another
    gateway. `start()` has to reach a published code without a restart -- that
    is what the settings page polls for -- and persist the account it gets."""
    ch = _channel()
    ch._state_dir = tmp_path
    ch._token = "token-of-the-other-gateway"
    ch._save_state()
    ch._token = ""  # a cold adapter: the credential comes back from the file
    ch._print_qr = lambda url: None
    posts: list[str] = []
    published: list[str | None] = []

    async def _post(endpoint, body=None, **kw):
        posts.append(endpoint)
        if len(posts) > 1:  # end a loop that should have left this session behind
            ch._running = False
            return {"ret": 0, "errcode": 0}
        return {"ret": 0, "errcode": p.ERRCODE_SESSION_EXPIRED}

    async def _get(endpoint, params=None, *, base_url=None, auth=True):
        if endpoint == "ilink/bot/get_bot_qrcode":
            return {"qrcode": "qid-1", "qrcode_img_content": "https://scan/after-the-drop"}
        published.append(ch.pending_qr)
        ch._running = False  # the scan happens off-stage; end the run on its answer
        return {"status": "confirmed", "bot_token": "new-token"}

    ch._post = _post
    ch._get = _get
    await ch.start()

    assert posts == ["ilink/bot/getupdates"], "the poll went on against a session that had ended"
    assert published == ["https://scan/after-the-drop"], "no code was offered while the adapter ran"
    assert ch._token == "new-token"
    assert "new-token" in (tmp_path / "account.json").read_text()


async def test_the_adapter_stops_when_the_new_code_is_never_scanned(tmp_path):
    """`_qr_login` gives up after MAX_QR_REFRESH_COUNT reissues. From there this
    is the dead end a first login nobody scans already reaches, and the panel's
    retry path needs the row down with no expired code left on offer."""
    ch = _channel()
    ch._state_dir = tmp_path
    ch._authenticate = AsyncMock(return_value=True)
    polls = 0

    async def _poll_once():
        nonlocal polls
        polls += 1
        if polls > 1:  # end a loop that should be over rather than spin on a dead session
            ch._running = False
            return
        ch._drop_session()
        raise SessionEndedError("errcode -14")

    async def _gives_up():
        ch.pending_qr = "https://scan/stale"
        return False

    ch._poll_once = _poll_once
    ch._qr_login = AsyncMock(side_effect=_gives_up)
    await ch.start()

    ch._qr_login.assert_awaited_once()
    assert polls == 1
    assert ch.is_running is False
    assert ch.pending_qr is None


async def test_a_session_that_ends_right_after_a_scan_waits_before_a_new_code(tmp_path):
    """Two sides of the same guard. A -14 seconds after a confirmed scan would
    otherwise cost a fresh code every round trip, each asking to be scanned
    again; a session restored from disk carries no such timestamp and must not
    be delayed -- that is the reported case, a stored token already dead."""
    ch = _channel()
    ch._state_dir = tmp_path
    ch._qr_login = AsyncMock(return_value=True)

    ch._paired_at = time.time() - (p.SESSION_RELOGIN_GRACE_S - 0.2)
    started = time.monotonic()
    assert await ch._sign_in_again() is True
    assert time.monotonic() - started >= 0.15

    ch._paired_at = 0.0
    started = time.monotonic()
    assert await ch._sign_in_again() is True
    assert time.monotonic() - started < 5


async def test_a_session_ending_during_a_rebind_defers_to_that_rebind():
    """The rebind dialog already has a code up and will adopt the account it
    confirms; a second login racing it would publish a second code over the
    first. The relogin waits for the rebind and takes its outcome."""
    ch = _channel()

    async def _no_second_login():
        raise AssertionError("the relogin must not fetch a code while a rebind is up")

    ch._qr_login = _no_second_login  # type: ignore[method-assign]

    async def _rebind_confirms():
        await asyncio.sleep(0.01)
        ch._token = "tok-from-rebind"

    ch._rebind_task = asyncio.create_task(_rebind_confirms())
    assert await ch._sign_in_again() is True
    assert ch._token == "tok-from-rebind"


async def test_a_configured_token_the_service_rejected_is_not_replaced_by_a_scan(tmp_path):
    """`_authenticate` takes the configured token over anything scanned, so a
    code scanned here would be thrown away on the next start. Stop and name the
    credential to replace instead of asking for a scan that cannot stick."""
    ch = _channel()
    ch._state_dir = tmp_path
    ch.config = with_channel_fields(ch.config, token="configured-token")
    ch._qr_login = AsyncMock(return_value=True)

    assert await ch._sign_in_again() is False
    ch._qr_login.assert_not_awaited()


# ── media item rendering (download mocked) ────────────────────────────


def test_render_media_voice_uses_server_transcription():
    ch = _channel()
    parts, media = [], []
    asyncio.run(ch._render_media_item({"text": "transcribed words"}, p.ITEM_VOICE, parts, media))
    assert parts == ["[voice] transcribed words"]
    assert media == []  # no download when server already transcribed


def test_render_media_voice_uses_the_groq_transcript(monkeypatch):
    ch = _channel()
    ch._download_media = AsyncMock(return_value="/media/a.ogg")
    monkeypatch.setattr(
        "raven.channels.adapters.weixin.channel.transcribe_audio",
        AsyncMock(return_value=TranscriptionResult(text="hello")),
    )
    parts, media = [], []
    asyncio.run(ch._render_media_item({}, p.ITEM_VOICE, parts, media))
    assert parts == ["[voice] hello"]
    assert media == ["/media/a.ogg"]


def test_render_media_voice_labels_a_transcription_diagnosis(monkeypatch):
    ch = _channel()
    ch._download_media = AsyncMock(return_value="/media/a.ogg")
    monkeypatch.setattr(
        "raven.channels.adapters.weixin.channel.transcribe_audio",
        AsyncMock(return_value=TranscriptionResult(diagnosis="no key")),
    )
    parts, media = [], []
    asyncio.run(ch._render_media_item({}, p.ITEM_VOICE, parts, media))
    assert parts == ["[voice]\n[transcription unavailable: no key]"]
    assert media == ["/media/a.ogg"]


def test_render_media_voice_keeps_the_audio_marker_without_a_transcript(monkeypatch):
    ch = _channel()
    ch._download_media = AsyncMock(return_value="/media/a.ogg")
    monkeypatch.setattr(
        "raven.channels.adapters.weixin.channel.transcribe_audio",
        AsyncMock(return_value=TranscriptionResult()),
    )
    parts, media = [], []
    asyncio.run(ch._render_media_item({}, p.ITEM_VOICE, parts, media))
    assert parts == ["[voice]\n[Audio: source: /media/a.ogg]"]
    assert media == ["/media/a.ogg"]


def test_render_media_image_downloaded():
    ch = _channel()

    async def fake_download(_typed, _media_type, _filename=None):
        return "/media/x.jpg"

    ch._download_media = fake_download
    parts, media = [], []
    asyncio.run(ch._render_media_item({"media": {"full_url": "u"}}, p.ITEM_IMAGE, parts, media))
    assert media == ["/media/x.jpg"]
    assert any("source: /media/x.jpg" in part for part in parts)


def test_render_media_image_download_failed():
    ch = _channel()

    async def fake_download(*_a, **_k):
        return None

    ch._download_media = fake_download
    parts, media = [], []
    asyncio.run(ch._render_media_item({"media": {}}, p.ITEM_IMAGE, parts, media))
    assert media == []
    assert parts == ["[image]"]


def test_download_media_no_locator_returns_none():
    # No full_url and no encrypt_query_param -> bail before any network call.
    assert asyncio.run(_channel()._download_media({"media": {}}, "image")) is None


# ── typing tickets + keepalive (characterization baseline) ────────────
# Pins the previously untested typing subsystem ahead of its extraction:
# ticket TTL reuse, success bookkeeping, exponential backoff with stale-ticket
# serving, keepalive lifecycle, and the clear_remote CANCEL.


def _typing_ch():
    ch = _channel()
    ch._client = object()
    ch._token = "tok"
    ch._post = AsyncMock(return_value={"ret": 0, "typing_ticket": "tk1"})
    return ch


def test_typing_ticket_fetch_then_ttl_reuse():
    ch = _typing_ch()

    async def scenario():
        first = await ch._typing.ticket_for("u1", "ctx")
        second = await ch._typing.ticket_for("u1")  # within TTL -> cached
        return first, second

    first, second = asyncio.run(scenario())
    assert first == second == "tk1"
    ch._post.assert_awaited_once()  # no second fetch
    entry = ch._typing._tickets["u1"]
    assert entry["ever_succeeded"] is True
    assert entry["retry_delay_s"] == p.CONFIG_CACHE_INITIAL_RETRY_S


def test_typing_ticket_failure_backoff_doubles_and_serves_stale():
    ch = _typing_ch()
    asyncio.run(ch._typing.ticket_for("u1"))  # success -> tk1 cached
    ch._typing._tickets["u1"]["next_fetch_at"] = 0  # expire
    ch._post = AsyncMock(return_value={"ret": 1})  # refresh fails
    assert asyncio.run(ch._typing.ticket_for("u1")) == "tk1"  # stale served
    assert ch._typing._tickets["u1"]["retry_delay_s"] == p.CONFIG_CACHE_INITIAL_RETRY_S * 2
    ch._typing._tickets["u1"]["next_fetch_at"] = 0
    asyncio.run(ch._typing.ticket_for("u1"))
    assert ch._typing._tickets["u1"]["retry_delay_s"] == p.CONFIG_CACHE_INITIAL_RETRY_S * 4


def test_typing_ticket_first_failure_records_empty_entry():
    ch = _typing_ch()
    ch._post = AsyncMock(return_value={"ret": 1})
    assert asyncio.run(ch._typing.ticket_for("u1")) == ""
    entry = ch._typing._tickets["u1"]
    assert entry["ticket"] == "" and entry["ever_succeeded"] is False


def test_start_typing_keepalive_stops_cleanly(monkeypatch):
    monkeypatch.setattr(p, "TYPING_KEEPALIVE_INTERVAL_S", 0)
    ch = _typing_ch()
    sent = []

    async def fake_post(endpoint, body=None, **kw):
        if endpoint.endswith("getconfig"):
            return {"ret": 0, "typing_ticket": "tk1"}
        sent.append(body["status"])
        return {"ret": 0}

    ch._post = fake_post

    async def scenario():
        await ch._start_typing("u1")
        await asyncio.sleep(0.05)  # keepalive ticks
        await ch._stop_typing("u1", clear_remote=True)
        count = len(sent)
        await asyncio.sleep(0.05)
        assert len(sent) == count  # nothing after stop

    asyncio.run(scenario())
    assert sent[0] == p.TYPING_STATUS_TYPING
    assert sent[-1] == p.TYPING_STATUS_CANCEL  # clear_remote sends CANCEL
    assert not ch._typing._tasks


def test_stop_typing_without_clear_remote_sends_no_cancel():
    ch = _typing_ch()
    sent = []

    async def fake_post(endpoint, body=None, **kw):
        if endpoint.endswith("getconfig"):
            return {"ret": 0, "typing_ticket": "tk1"}
        sent.append(body["status"])
        return {"ret": 0}

    ch._post = fake_post

    async def scenario():
        await ch._start_typing("u1")
        await ch._stop_typing("u1", clear_remote=False)

    asyncio.run(scenario())
    assert p.TYPING_STATUS_CANCEL not in sent


# ── contract conformance (interactive-login channel) ──────────────────


def test_weixin_satisfies_channel_contract():
    from raven.channels import Channel, SupportsLogin
    from raven.channels.contract import capability_violations

    ch = _channel()
    assert isinstance(ch, Channel)
    assert isinstance(ch, SupportsLogin)  # QR pairing
    assert ch.capabilities.interactive_login is True
    assert capability_violations(ch) == []  # declared interactive_login ↔ implements SupportsLogin


def test_weixin_spec_declares_interactive_login_and_is_cheap():
    """spec.py declares interactive_login (CLI login routing reads it) and its
    import must NOT pull in httpx (deferred into SPEC.factory)."""
    import subprocess
    import sys

    code = (
        "import sys, raven.channels.adapters.weixin.spec as s;"
        "assert 'httpx' not in sys.modules, 'spec import pulled in httpx';"
        "assert s.SPEC.capabilities.interactive_login is True;"
        "assert callable(s.SPEC.factory) and s.SPEC.display_name == 'WeChat'"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_download_media_non_image_requires_key():
    # Locator present but no AES key, non-image type -> bail before network.
    assert asyncio.run(_channel()._download_media({"media": {"full_url": "u"}}, "voice")) is None


# ── rebinding a live channel to a different account ───────────────────
#
# The property these pin is that the paired account survives everything except a
# confirmed scan. The flow this replaces deleted `account.json` before fetching a
# code, so a reader who closed the dialog -- or simply never scanned -- came back
# to a channel that could not receive at all and no longer said why.


def _live_channel(tmp_path, *, token="old-token"):
    """A channel that believes it is running, with an account already paired."""
    ch = _channel()
    ch._state_dir = tmp_path
    ch._token = token
    ch._updates_buf = "cursor-of-the-old-account"
    ch._context_tokens = {"user-a": "ctx-a"}
    ch._running = True
    ch._client = object()  # begin_rebind only checks that one exists
    return ch


def _qr_statuses(ch, statuses):
    """Drive `_rebind_loop` off a scripted status sequence, one per poll."""
    seq = list(statuses)
    ch._fetch_qr = AsyncMock(side_effect=lambda: ("qid-%d" % len(seq), "https://scan/%d" % len(seq)))

    async def _get(endpoint, params=None, *, base_url=None, auth=True):
        return seq.pop(0) if seq else {"status": "waiting"}

    ch._get = _get
    return ch


async def test_rebind_keeps_the_paired_account_until_a_scan_is_confirmed(tmp_path):
    ch = _qr_statuses(_live_channel(tmp_path), [{"status": "waiting"}, {"status": "waiting"}])
    started = await ch.begin_rebind()
    assert started["started"] is True
    await asyncio.sleep(0.05)

    # A code is on offer and the old account is still the one serving messages.
    assert ch.pending_qr and ch.pending_qr.startswith("https://scan/")
    assert ch.rebind_state()["phase"] == "waiting"
    assert ch._token == "old-token"
    assert ch._updates_buf == "cursor-of-the-old-account"
    assert not (tmp_path / "account.json").exists(), "nothing may be written before a confirmation"
    ch.cancel_rebind()


async def test_a_confirmed_scan_swaps_the_account_and_drops_the_old_one_s_state(tmp_path):
    ch = _qr_statuses(
        _live_channel(tmp_path),
        [{"status": "confirmed", "bot_token": "new-token", "baseurl": "https://new.weixin.qq.com"}],
    )
    await ch.begin_rebind()
    for _ in range(40):
        if ch.rebind_state()["phase"] == "confirmed":
            break
        await asyncio.sleep(0.02)

    assert ch.rebind_state()["phase"] == "confirmed"
    assert ch._token == "new-token"
    assert ch._base_url == "https://new.weixin.qq.com"
    # Everything addressed by the previous account goes with it: a stale cursor
    # replays someone else's history, and a stale context token is rejected.
    assert ch._updates_buf == ""
    assert ch._context_tokens == {}
    assert ch.pending_qr is None
    assert "new-token" in (tmp_path / "account.json").read_text()
    # No restart: the token is read per request, so the running poll picks it up.
    assert ch._running is True


async def test_giving_up_after_too_many_expiries_leaves_the_account_paired(tmp_path):
    expired = [{"status": "expired"}] * (p.MAX_QR_REFRESH_COUNT + 1)
    ch = _qr_statuses(_live_channel(tmp_path), expired)
    await ch.begin_rebind()
    for _ in range(60):
        if ch.rebind_state()["phase"] == "failed":
            break
        await asyncio.sleep(0.02)

    state = ch.rebind_state()
    assert state["phase"] == "failed"
    assert state["detail"] == "expired"
    # The count is codes actually reissued, so it stops at the cap: the expiry
    # that pushes past it ends the flow instead of buying another code.
    assert state["refreshes"] == p.MAX_QR_REFRESH_COUNT
    assert ch._token == "old-token", "a code nobody scanned must not cost the account"
    assert ch.pending_qr is None


async def test_a_second_rebind_is_refused_rather_than_racing_the_first(tmp_path):
    ch = _qr_statuses(_live_channel(tmp_path), [{"status": "waiting"}])
    assert (await ch.begin_rebind())["started"] is True
    await asyncio.sleep(0.02)
    second = await ch.begin_rebind()
    assert second["started"] is False
    assert second["reason"] == "already_rebinding"
    ch.cancel_rebind()


async def test_rebind_is_refused_on_a_channel_that_is_not_running(tmp_path):
    ch = _live_channel(tmp_path)
    ch._running = False
    out = await ch.begin_rebind()
    assert out == {"started": False, "reason": "not_running", **ch.rebind_state()}
    assert ch.pending_qr is None


async def test_cancelling_keeps_the_current_account_and_clears_the_code(tmp_path):
    ch = _qr_statuses(_live_channel(tmp_path), [{"status": "waiting"}])
    await ch.begin_rebind()
    await asyncio.sleep(0.05)
    assert ch.pending_qr is not None

    state = ch.cancel_rebind()
    assert state["phase"] == "cancelled"
    assert ch.pending_qr is None
    assert ch._token == "old-token"
    await asyncio.sleep(0.02)  # let the cancellation land
    assert ch._rebind_task is None or ch._rebind_task.cancelled() or ch._rebind_task.done()


async def test_a_rebind_keeps_the_running_poll_on_the_wire(tmp_path):
    """The token is read per request, so a confirmed swap needs no restart: the
    loop that was polling for the old account keeps polling for the new one."""
    ch = _qr_statuses(_live_channel(tmp_path), [{"status": "confirmed", "bot_token": "new-token"}])
    await ch.begin_rebind()
    for _ in range(40):
        if ch.rebind_state()["phase"] == "confirmed":
            break
        await asyncio.sleep(0.02)
    assert ch._token == "new-token"
    assert ch._paired_at > 0

    posted: list[str] = []

    async def _post(endpoint, body=None, **kw):
        posted.append(endpoint)
        return {"ret": 0, "errcode": 0}

    ch._post = _post
    ch._client = SimpleNamespace(timeout=None)  # _poll_once sets .timeout before posting
    await ch._poll_once()
    assert posted == ["ilink/bot/getupdates"]


async def test_a_stale_poll_answer_does_not_drop_a_freshly_rebound_session(tmp_path):
    """A rebind confirms while the old account's long poll is still on the wire;
    when that request finally answers -14 it speaks for the retired account, and
    must leave the new token and its state file alone."""
    ch = _live_channel(tmp_path)
    release = asyncio.Event()

    async def _post(endpoint, body=None, **kw):
        await release.wait()
        return {"ret": 0, "errcode": -14}

    ch._post = _post
    ch._client = SimpleNamespace(timeout=None)
    poll = asyncio.create_task(ch._poll_once())
    await asyncio.sleep(0.01)
    ch._adopt_account("fresh-token", "")
    release.set()
    await poll
    assert ch._token == "fresh-token"
    assert (ch._dir() / "account.json").exists()


async def test_stopping_the_channel_cancels_a_rebind_in_flight(tmp_path):
    ch = _qr_statuses(_live_channel(tmp_path), [{"status": "waiting"}])
    await ch.begin_rebind()
    await asyncio.sleep(0.05)
    task = ch._rebind_task
    assert task is not None and not task.done()

    ch._typing.stop_all = AsyncMock()
    ch._close_client = AsyncMock()
    ch._save_state = lambda: None
    await ch.stop()
    await asyncio.sleep(0.02)
    assert task.cancelled() or task.done(), "a rebind outliving the channel logs a traceback"


@pytest.mark.parametrize(
    "given,expected",
    [
        ("", ""),
        ("   ", ""),
        ("http://evil.test", ""),
        ("HTTP://evil.test", ""),
        ("https://ok.test", ""),
        ("https://new.weixin.qq.com", "https://new.weixin.qq.com"),
        ("HTTPS://new.weixin.qq.com", "HTTPS://new.weixin.qq.com"),
        ("bare.weixin.qq.com", "https://bare.weixin.qq.com"),
        ("https://weixin.qq.com.evil.test", ""),
    ],
)
def test_a_response_cannot_move_polling_off_the_operator_or_to_plaintext(given: str, expected: str) -> None:
    """The login exchange this poll carries is what a bot token comes out of: it
    may move to another host of the configured operator over https and nowhere
    else. An empty answer leaves the caller on the base it already had."""
    from raven.channels.adapters.weixin.channel import _https_redirect_target

    assert _https_redirect_target(given, "https://ilinkai.weixin.qq.com") == expected


async def test_a_confirmed_scan_does_not_move_polling_to_another_operator(tmp_path):
    ch = _qr_statuses(
        _live_channel(tmp_path),
        [{"status": "confirmed", "bot_token": "new-token", "baseurl": "https://new.example"}],
    )
    before = ch._base_url
    await ch.begin_rebind()
    for _ in range(40):
        if ch.rebind_state()["phase"] == "confirmed":
            break
        await asyncio.sleep(0.02)

    assert ch.rebind_state()["phase"] == "confirmed"
    assert ch._token == "new-token"
    assert ch._base_url == before, "a base outside the configured operator is not adopted"


def test_a_turn_that_ended_without_a_reply_stops_typing_the_way_send_does():
    ch = _send_ch()

    asyncio.run(ch.end_turn("u1"))

    ch._stop_typing.assert_awaited_once_with("u1", clear_remote=True)


async def test_post_strips_trailing_slash_from_base_url():
    ch = _channel()
    ch._base_url = "https://ilinkai.weixin.qq.com/"
    seen_urls: list[str] = []

    class _FakeResp:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"ret": 0}

    class _FakeClient:
        async def post(self, url: str, **kwargs):
            seen_urls.append(url)
            return _FakeResp()

    ch._client = _FakeClient()
    await ch._post("ilink/bot/getupdates", {"get_updates_buf": ""})
    assert seen_urls == ["https://ilinkai.weixin.qq.com/ilink/bot/getupdates"]


async def test_download_media_strips_trailing_slash_from_cdn_base_url(tmp_path, monkeypatch):
    ch = _channel()
    ch.config = with_channel_fields(ch.config, cdn_base_url="https://novac2c.cdn.weixin.qq.com/c2c/")
    seen_urls: list[str] = []

    class _FakeResp:
        content = b"raw-image-bytes"

        def raise_for_status(self) -> None:
            pass

    class _FakeClient:
        async def get(self, url: str, **kwargs):
            seen_urls.append(url)
            return _FakeResp()

    ch._client = _FakeClient()
    monkeypatch.setattr(
        "raven.channels.adapters.weixin.channel.save_media_bytes", lambda ch_name, data, name: tmp_path / name
    )
    saved = await ch._download_media({"media": {"encrypt_query_param": "abc"}}, "image")
    assert saved is not None
    assert seen_urls == ["https://novac2c.cdn.weixin.qq.com/c2c/download?encrypted_query_param=abc"]


async def test_upload_media_strips_trailing_slash_from_base_and_cdn_urls(tmp_path):
    ch = _channel()
    ch._base_url = "https://ilinkai.weixin.qq.com/"
    ch.config = with_channel_fields(ch.config, cdn_base_url="https://novac2c.cdn.weixin.qq.com/c2c/")
    media_file = tmp_path / "photo.jpg"
    media_file.write_bytes(b"fake-jpeg-data")
    seen_urls: list[str] = []

    class _FakeResp:
        status_code = 200

        def __init__(self, body: dict | None = None, headers: dict | None = None):
            self._body = body or {}
            self.headers = headers or {}

        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return self._body

    class _FakeClient:
        async def post(self, url: str, **kwargs):
            seen_urls.append(url)
            if url.endswith("/getuploadurl"):
                return _FakeResp(body={"upload_param": "up123"})
            if "/upload?" in url:
                return _FakeResp(headers={"x-encrypted-param": "dl456"})
            return _FakeResp(body={"ret": 0})

    ch._client = _FakeClient()
    await ch._send_media_file("u1", str(media_file), "ctx1")
    assert seen_urls[0] == "https://ilinkai.weixin.qq.com/ilink/bot/getuploadurl"
    assert seen_urls[1].startswith("https://novac2c.cdn.weixin.qq.com/c2c/upload?encrypted_query_param=up123&filekey=")
    assert seen_urls[2] == "https://ilinkai.weixin.qq.com/ilink/bot/sendmessage"
