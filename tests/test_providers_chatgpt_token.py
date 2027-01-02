"""Unit tests for the one way in to the ChatGPT credential LiteLLM's driver owns.

The behaviour under test is a refusal: everything except ``provider login`` has to
be able to ask for a token without the driver starting a device flow, which prints
a code to stdout and polls for fifteen minutes. Three callers depend on it -- the
request path, the ``model.options`` RPC and ``provider test`` -- and all three run
where nobody is waiting to type a code.
"""

from __future__ import annotations

import json
import locale
import os
import stat
import time
from pathlib import Path

import pytest

from raven.providers import chatgpt_token


@pytest.fixture
def token_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CHATGPT_TOKEN_DIR", str(tmp_path / "chatgpt"))
    (tmp_path / "chatgpt").mkdir()
    return tmp_path / "chatgpt"


def _write(token_dir: Path, payload: dict) -> None:
    (token_dir / "auth.json").write_text(json.dumps(payload), encoding="utf-8")


def test_no_credential_at_all_says_to_log_in(token_dir: Path) -> None:
    with pytest.raises(RuntimeError, match="provider login openai-codex"):
        chatgpt_token.access_token_and_account()


def test_a_revoked_refresh_token_does_not_open_a_device_flow(
    token_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The file exists, so the missing-credential check passes -- and then the
    driver's own fallback is a device flow. Reaching it means a request the user
    is waiting on prints a code and polls instead of failing."""
    from litellm.llms.chatgpt.authenticator import Authenticator, RefreshAccessTokenError

    _write(token_dir, {"refresh_token": "revoked"})
    monkeypatch.setattr(
        Authenticator,
        "_refresh_tokens",
        lambda self, token: (_ for _ in ()).throw(RefreshAccessTokenError(message="revoked", status_code=401)),
    )
    monkeypatch.setattr(
        Authenticator,
        "_request_device_code",
        lambda self: pytest.fail("a device flow was started underneath a request"),
    )

    with pytest.raises(RuntimeError, match="could not renew"):
        chatgpt_token.access_token_and_account()


def test_a_pending_device_code_is_not_waited_on(
    token_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A recent ``provider login`` leaves a cooldown behind, and the driver's
    answer to one is to block until it expires -- five minutes of a picker that
    has handed over the terminal and printed nothing."""
    import time

    from litellm.llms.chatgpt.authenticator import Authenticator, RefreshAccessTokenError

    _write(token_dir, {"refresh_token": "revoked", "device_code_requested_at": time.time()})
    monkeypatch.setattr(
        Authenticator,
        "_refresh_tokens",
        lambda self, token: (_ for _ in ()).throw(RefreshAccessTokenError(message="revoked", status_code=401)),
    )
    monkeypatch.setattr(
        Authenticator,
        "_wait_for_access_token",
        lambda self, remaining: pytest.fail("waited on a pending device code"),
    )

    with pytest.raises(RuntimeError, match="could not renew"):
        chatgpt_token.access_token_and_account()


def test_a_network_failure_is_not_reported_as_a_revocation(
    token_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The driver wraps every refresh failure in one error type, an unreachable
    network included, so this side cannot tell them apart -- and must not claim to.
    Telling a user offline that their credential is gone sends them to re-authorise
    something that never expired."""
    import httpx

    _write(token_dir, {"refresh_token": "fine"})

    # Stubbed at the transport, not at ``_refresh_tokens``: the wrapping under test
    # is LiteLLM's own, and replacing the method that does it would prove nothing.
    class _Offline:
        def post(self, *_args, **_kwargs):
            raise httpx.ConnectError("no route to host")

    monkeypatch.setattr(
        "litellm.llms.chatgpt.authenticator.get_httpx_client",
        lambda *_a, **_k: _Offline(),
    )

    with pytest.raises(RuntimeError) as excinfo:
        chatgpt_token.access_token_and_account()

    assert "network" in str(excinfo.value), "offline reported as a dead credential"


def test_a_live_credential_comes_back_with_its_account(
    token_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from litellm.llms.chatgpt.authenticator import Authenticator

    _write(token_dir, {"access_token": "live", "account_id": "acct-1"})
    monkeypatch.setattr(Authenticator, "_is_token_expired", lambda self, data, token: False)

    assert chatgpt_token.access_token_and_account() == ("live", "acct-1")


def test_the_refusal_is_wired_to_the_methods_the_driver_actually_falls_back_to() -> None:
    """The refusal replaces two private methods. Renamed upstream, the assignment
    would create new attributes and the fallback would be live again with every
    test above still green.
    """
    from litellm.llms.chatgpt.authenticator import Authenticator

    for name in ("_login_device_code", "_wait_for_access_token"):
        assert callable(getattr(Authenticator, name, None)), (
            f"LiteLLM no longer has Authenticator.{name}: re-read get_access_token and "
            "re-establish how a token is fetched without starting a login"
        )


def test_a_refresh_token_alone_counts_as_signed_in(token_dir: Path) -> None:
    """The driver exchanges it for an access token, so an expired access token is
    not the same as being signed out."""
    _write(token_dir, {"refresh_token": "r"})

    assert chatgpt_token.stored_credentials() == {"refresh_token": "r"}


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("not json at all", id="unparseable"),
        pytest.param(json.dumps([1, 2]), id="not-a-mapping"),
        pytest.param(json.dumps({"account_id": "acct"}), id="no-token-of-either-kind"),
    ],
)
def test_a_file_without_a_usable_token_is_not_a_credential(token_dir: Path, payload: str) -> None:
    (token_dir / "auth.json").write_text(payload, encoding="utf-8")

    assert chatgpt_token.stored_credentials() is None


def test_an_abandoned_device_code_is_forgotten(token_dir: Path) -> None:
    _write(token_dir, {"device_code_requested_at": 1.0})

    assert chatgpt_token.clear_abandoned_device_code() is True
    assert not (token_dir / "auth.json").exists(), "a file holding nothing else was left behind"


def test_clearing_one_never_takes_a_credential_with_it(token_dir: Path) -> None:
    """The driver stamps the file it already keeps the tokens in, so the stamp and
    a live credential coexist. Dropping the stamp must leave the rest intact --
    this rewrites the only copy of the credential there is."""
    _write(token_dir, {"access_token": "live", "refresh_token": "r", "device_code_requested_at": 1.0})

    assert chatgpt_token.clear_abandoned_device_code() is True
    assert chatgpt_token.stored_credentials() == {"access_token": "live", "refresh_token": "r"}


def test_clearing_one_leaves_the_credential_owner_only(token_dir: Path) -> None:
    """This rewrite replaces the file rather than truncating it, so the mode the
    credential had is on the inode being replaced -- the new one gets whatever the
    umask says unless it is set here."""
    import stat

    auth = token_dir / "auth.json"
    _write(token_dir, {"access_token": "live", "device_code_requested_at": 1.0})
    auth.chmod(0o600)

    assert chatgpt_token.clear_abandoned_device_code() is True
    assert stat.S_IMODE(auth.stat().st_mode) == 0o600, "the rewrite widened the credential"


def test_nothing_to_clear_leaves_the_file_alone(token_dir: Path) -> None:
    _write(token_dir, {"access_token": "live"})
    before = (token_dir / "auth.json").read_bytes()

    assert chatgpt_token.clear_abandoned_device_code() is False
    assert (token_dir / "auth.json").read_bytes() == before


def test_no_file_at_all_is_not_an_error(token_dir: Path) -> None:
    assert chatgpt_token.clear_abandoned_device_code() is False


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b'{"refresh_token": "keep"}', id="readable-credential"),
        pytest.param(b"not json at all", id="invalid-json"),
    ],
)
def test_a_read_only_readable_auth_file_is_made_writable_for_the_driver(token_dir: Path, raw: bytes) -> None:
    """LiteLLM's _write_auth_file catches OSError and returns the tokens anyway,
    so a read-only record made a sign-in report success with nothing stored."""
    auth = token_dir / "auth.json"
    auth.write_bytes(raw)
    auth.chmod(stat.S_IREAD)

    assert chatgpt_token.clear_abandoned_device_code() is False
    assert auth.read_bytes() == raw
    assert auth.stat().st_mode & stat.S_IWUSR


def test_a_readable_auth_file_no_sign_in_can_make_writable_is_named(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = token_dir / "auth.json"
    auth.write_bytes(b"not json at all")
    auth.chmod(stat.S_IREAD)

    def not_the_owner(*_args, **_kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "chmod", not_the_owner)

    with pytest.raises(RuntimeError) as caught:
        chatgpt_token.clear_abandoned_device_code()

    assert f"{auth} " in str(caught.value)
    assert "Operation not permitted" in str(caught.value)


def test_a_stamp_alone_is_not_a_credential(token_dir: Path) -> None:
    """An interrupted sign-in leaves this behind, and reporting it as a credential
    is what makes a provider look connected with no way to authenticate."""
    _write(token_dir, {"device_code_requested_at": 1.0})

    assert chatgpt_token.stored_credentials() is None


def test_non_utf8_auth_file_is_treated_as_missing_credential(token_dir: Path) -> None:
    """A UTF-16 file can still hold a valid refresh token. Reading it as UTF-8
    raises ``UnicodeDecodeError``, which is not an ``OSError``. The credential
    counts as missing, and clearing removes the file: a rename would leave the
    token in the directory, where ``provider reset`` does not look."""
    auth = token_dir / "auth.json"
    auth.write_bytes('{"refresh_token": "still-valid"}'.encode("utf-16"))

    assert chatgpt_token.stored_credentials() is None
    # False: there was no device code. Nothing may remain in the directory,
    # because both sign-in paths call this before LiteLLM opens the file.
    assert chatgpt_token.clear_abandoned_device_code() is False
    assert list(token_dir.iterdir()) == []
    with pytest.raises(RuntimeError, match="provider login openai-codex"):
        chatgpt_token.access_token_and_account()


def _refuse(monkeypatch: pytest.MonkeyPatch, call: str, winerror: int, times: int) -> list[float]:
    """Make ``call`` on the auth file fail the way Windows does; return the pauses taken."""
    real = getattr(Path if call == "unlink" else os, call)
    left = [times]
    pauses: list[float] = []

    def refused(*args, **kwargs):
        if Path(args[-1]).name == "auth.json" and left[0]:
            left[0] -= 1
            error = PermissionError(13, "Access is denied")
            error.winerror = winerror
            raise error
        return real(*args, **kwargs)

    monkeypatch.setattr(Path if call == "unlink" else os, call, refused)
    monkeypatch.setattr(time, "sleep", pauses.append)
    return pauses


#: One auth file per way ``clear_abandoned_device_code`` changes it.
_CHANGES = [
    pytest.param("unlink", b"\x80\x81\xff", id="undecodable"),
    pytest.param("unlink", b'{"device_code_requested_at": 1.0}', id="stamp-only"),
    pytest.param("replace", b'{"device_code_requested_at": 1.0, "refresh_token": "keep"}', id="stamp-and-token"),
]


@pytest.mark.parametrize(("call", "raw"), _CHANGES)
def test_a_read_only_auth_file_is_made_writable_and_changed(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch, call: str, raw: bytes
) -> None:
    """WinError 5 is the read-only attribute: no wait ends it, clearing it does."""
    auth = token_dir / "auth.json"
    auth.write_bytes(raw)
    auth.chmod(stat.S_IREAD)
    real = getattr(Path if call == "unlink" else os, call)

    def refused_while_read_only(*args, **kwargs):
        if Path(args[-1]) == auth and not auth.stat().st_mode & stat.S_IWRITE:
            error = PermissionError(13, "Access is denied")
            error.winerror = 5
            raise error
        return real(*args, **kwargs)

    monkeypatch.setattr(Path if call == "unlink" else os, call, refused_while_read_only)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    chatgpt_token.clear_abandoned_device_code()

    left = {p.name: json.loads(p.read_bytes()) for p in token_dir.iterdir()}
    assert left == ({"auth.json": {"refresh_token": "keep"}} if call == "replace" else {})


@pytest.mark.parametrize(("call", "raw"), _CHANGES)
def test_an_auth_file_another_process_holds_is_retried_without_touching_its_mode(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch, call: str, raw: bytes
) -> None:
    """A scanner lets go in a moment. The mode is not what WinError 32 is about."""
    (token_dir / "auth.json").write_bytes(raw)
    pauses = _refuse(monkeypatch, call, winerror=32, times=2)
    monkeypatch.setattr(os, "chmod", lambda *_a, **_k: pytest.fail("the mode was changed"))
    # Path.chmod, which the replacement uses, goes through os.chmod.
    monkeypatch.setattr(Path, "chmod", lambda *_a, **_k: None)

    chatgpt_token.clear_abandoned_device_code()

    assert len(pauses) == 2
    assert [p.name for p in token_dir.iterdir()] == (["auth.json"] if call == "replace" else [])


@pytest.mark.parametrize(("call", "raw"), _CHANGES)
def test_an_auth_file_that_stays_locked_is_named_in_the_error(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch, call: str, raw: bytes
) -> None:
    """The user has to know which file to free, and the replacement that never
    landed must not stay behind as a second copy of the credential."""
    auth = token_dir / "auth.json"
    auth.write_bytes(raw)
    pauses = _refuse(monkeypatch, call, winerror=32, times=1000)

    with pytest.raises(RuntimeError) as caught:
        chatgpt_token.clear_abandoned_device_code()

    assert f"{auth} " in str(caught.value)
    assert "Access is denied" in str(caught.value)
    assert "close any program" in str(caught.value)
    assert isinstance(caught.value.__cause__, PermissionError)
    assert 0 < sum(pauses) < 2
    assert [p.name for p in token_dir.iterdir()] == ["auth.json"]
    assert auth.read_bytes() == raw


def test_a_failure_waiting_cannot_fix_is_reported_at_once(token_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    auth = token_dir / "auth.json"
    auth.write_bytes(b"\x80\x81\xff")

    def read_only_disk(*_args, **_kwargs):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(Path, "unlink", read_only_disk)
    monkeypatch.setattr(time, "sleep", lambda _s: pytest.fail("waited for nothing"))

    with pytest.raises(RuntimeError, match="Read-only file system") as caught:
        chatgpt_token.clear_abandoned_device_code()

    assert "close any program" not in str(caught.value)
    assert "delete it by hand" not in str(caught.value)


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(FileExistsError(17, "File exists"), id="file-exists"),
        pytest.param(IsADirectoryError(21, "Is a directory"), id="is-a-directory"),
        pytest.param(OSError(28, "No space left on device"), id="no-space"),
    ],
)
def test_a_failure_closing_a_program_cannot_fix_names_no_such_advice(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch, error: OSError
) -> None:
    auth = token_dir / "auth.json"
    auth.write_bytes(b"\x80\x81\xff")

    def refused(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(Path, "unlink", refused)
    monkeypatch.setattr(time, "sleep", lambda _s: pytest.fail("waited for nothing"))

    with pytest.raises(RuntimeError) as caught:
        chatgpt_token.clear_abandoned_device_code()

    assert f"{auth} " in str(caught.value)
    assert error.strerror in str(caught.value)
    assert "close any program" not in str(caught.value)
    assert "delete it by hand" not in str(caught.value)


@pytest.mark.skipif(os.name == "nt", reason="simulates a POSIX EACCES")
def test_a_posix_permission_refusal_is_reported_at_once_with_a_permissions_hint(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = token_dir / "auth.json"
    auth.write_bytes(b"\x80\x81\xff")

    def denied(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "unlink", denied)
    monkeypatch.setattr(time, "sleep", lambda _s: pytest.fail("waited for nothing"))

    with pytest.raises(RuntimeError) as caught:
        chatgpt_token.clear_abandoned_device_code()

    assert f"{auth} " in str(caught.value)
    assert "fix its permissions" in str(caught.value)
    assert "close any program" not in str(caught.value)
    assert "delete it by hand" not in str(caught.value)


def test_a_bare_permission_error_counts_as_windows_only_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    from raven.providers import credential_file

    error = PermissionError(13, "Permission denied")
    assert credential_file._is_windows_refusal(error) is (os.name == "nt")
    with monkeypatch.context() as patch:
        patch.setattr(credential_file.os, "name", "nt")
        assert credential_file._is_windows_refusal(error)


def test_a_mode_that_cannot_be_cleared_still_ends_in_the_named_error(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = token_dir / "auth.json"
    auth.write_bytes(b"\x80\x81\xff")
    _refuse(monkeypatch, "unlink", winerror=5, times=1000)

    def not_the_owner(*_args, **_kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "chmod", not_the_owner)

    with pytest.raises(RuntimeError) as caught:
        chatgpt_token.clear_abandoned_device_code()

    assert f"{auth} " in str(caught.value)


def test_a_held_replacement_does_not_hide_the_auth_file_error(token_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    auth = token_dir / "auth.json"
    auth.write_bytes(b'{"device_code_requested_at": 1.0, "refresh_token": "keep"}')
    _refuse(monkeypatch, "replace", winerror=5, times=1000)

    real = Path.unlink

    def held(self: Path, *args, **kwargs) -> None:
        if self.exists():
            raise PermissionError(13, "held by a scanner")
        real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", held)

    with pytest.raises(RuntimeError) as caught:
        chatgpt_token.clear_abandoned_device_code()

    assert f"{auth} " in str(caught.value)


_STAMPED = b'{"device_code_requested_at": 1.0, "refresh_token": "keep"}'


def _refuse_the_copy(monkeypatch: pytest.MonkeyPatch, call: str, winerror: int | None, times: int) -> None:
    """Fail ``call`` when it works on ``auth.json.tmp``, the way Windows does.

    Windows puts the file it was moving in ``filename`` whichever one is held.
    WinError 32 is the copy; an open ``auth.json`` is WinError 5.
    """
    if call == "write_copy":
        owner = chatgpt_token
        target = "_write_private_file"
        real = chatgpt_token._write_private_file
    else:
        owner = os if call == "replace" else Path
        target = call
        real = getattr(owner, call)
    left = [times]

    def refused(*args, **kwargs):
        if Path(args[0]).name == "auth.json.tmp" and left[0]:
            left[0] -= 1
            error = PermissionError(13, "Access is denied", str(args[0]))
            error.winerror = winerror
            raise error
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, target, refused)
    monkeypatch.setattr(time, "sleep", lambda _s: None)


def test_a_newer_copy_put_in_place_of_the_stale_one_aborts_the_rewrite(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another login's copy is not the stale one this call decided to remove, and
    recreating the copy would hit O_EXCL over it or drop its credential."""
    auth = token_dir / "auth.json"
    auth.write_bytes(_STAMPED)
    stale = token_dir / "auth.json.tmp"
    stale.write_text('{"refresh_token": "old"}', encoding="utf-8")
    newer = b'{"access_token": "next-login"}'
    real_unlink = Path.unlink
    refused = [False]

    def refused_once(self: Path, *args, **kwargs) -> None:
        if self == stale and not refused[0]:
            refused[0] = True
            error = PermissionError(13, "Access is denied", str(self))
            error.winerror = 32
            raise error
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refused_once)
    monkeypatch.setattr(time, "sleep", lambda _s: stale.write_bytes(newer))

    assert chatgpt_token.clear_abandoned_device_code() is False
    assert auth.read_bytes() == _STAMPED
    assert stale.read_bytes() == newer


def test_a_read_only_copy_from_an_unfinished_replace_does_not_stop_a_sign_in(token_dir: Path) -> None:
    """Neither Windows nor POSIX opens a read-only file for writing."""
    (token_dir / "auth.json").write_bytes(_STAMPED)
    stale = token_dir / "auth.json.tmp"
    stale.write_text('{"refresh_token": "old"}', encoding="utf-8")
    stale.chmod(stat.S_IREAD)

    assert chatgpt_token.clear_abandoned_device_code() is True

    assert {p.name: json.loads(p.read_bytes()) for p in token_dir.iterdir()} == {"auth.json": {"refresh_token": "keep"}}


def test_a_read_only_copy_is_made_writable_before_windows_deletes_it(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (token_dir / "auth.json").write_bytes(_STAMPED)
    stale = token_dir / "auth.json.tmp"
    stale.write_text('{"refresh_token": "old"}', encoding="utf-8")
    stale.chmod(stat.S_IREAD)
    real = Path.unlink

    def refused_while_read_only(self: Path, *args, **kwargs) -> None:
        if self == stale and stale.exists() and not stale.stat().st_mode & stat.S_IWRITE:
            error = PermissionError(13, "Access is denied", str(self))
            error.winerror = 5
            raise error
        real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refused_while_read_only)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    assert chatgpt_token.clear_abandoned_device_code() is True

    assert {p.name: json.loads(p.read_bytes()) for p in token_dir.iterdir()} == {"auth.json": {"refresh_token": "keep"}}


#: Every step that touches the copy, with what Windows answers when it refuses.
_COPY_STEPS = [
    pytest.param("unlink", 32, id="delete-the-old-one"),
    pytest.param("write_copy", 32, id="write"),
    pytest.param("replace", 32, id="move"),
]


@pytest.mark.parametrize(("call", "winerror"), _COPY_STEPS)
def test_a_copy_that_is_let_go_in_a_moment_is_retried(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch, call: str, winerror: int | None
) -> None:
    (token_dir / "auth.json").write_bytes(_STAMPED)
    _refuse_the_copy(monkeypatch, call, winerror, times=2)

    assert chatgpt_token.clear_abandoned_device_code() is True

    assert {p.name: json.loads(p.read_bytes()) for p in token_dir.iterdir()} == {"auth.json": {"refresh_token": "keep"}}


@pytest.mark.parametrize(("call", "winerror"), _COPY_STEPS)
def test_a_copy_that_stays_refused_is_the_file_the_error_names(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch, call: str, winerror: int | None
) -> None:
    """Naming ``auth.json`` sends the user to a file nothing holds."""
    auth = token_dir / "auth.json"
    auth.write_bytes(_STAMPED)
    _refuse_the_copy(monkeypatch, call, winerror, times=1000)

    with pytest.raises(RuntimeError) as caught:
        chatgpt_token.clear_abandoned_device_code()

    assert f"{auth}.tmp " in str(caught.value)
    assert isinstance(caught.value.__cause__, PermissionError)
    assert auth.read_bytes() == _STAMPED


def test_an_open_auth_file_is_named_although_windows_reports_the_copy(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = token_dir / "auth.json"
    auth.write_bytes(_STAMPED)
    _refuse_the_copy(monkeypatch, "replace", winerror=5, times=1000)

    with pytest.raises(RuntimeError) as caught:
        chatgpt_token.clear_abandoned_device_code()

    assert f"{auth} " in str(caught.value)
    assert [p.name for p in token_dir.iterdir()] == ["auth.json"]


def _use_code_page(monkeypatch: pytest.MonkeyPatch, encoding: str) -> None:
    """The suite runs in UTF-8 mode, where the preferred encoding is always UTF-8."""
    monkeypatch.setattr(locale, "getpreferredencoding", lambda _do_setlocale=True: encoding)


def test_an_auth_file_in_the_windows_code_page_is_a_credential(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LiteLLM opens the file in the locale encoding, so it accepts this one. A
    sign-in that deleted it would discard a refresh token that still works."""
    _use_code_page(monkeypatch, "cp1252")
    auth = token_dir / "auth.json"
    raw = '{"refresh_token": "keep", "account_id": "Ren\u00e9"}'.encode("cp1252")
    auth.write_bytes(raw)

    assert chatgpt_token.stored_credentials() == {"refresh_token": "keep", "account_id": "Ren\u00e9"}
    assert chatgpt_token.clear_abandoned_device_code() is False
    assert auth.read_bytes() == raw


def test_a_utf8_auth_file_is_not_read_in_the_code_page(token_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """cp1252 decodes these bytes too, into the wrong account name."""
    _use_code_page(monkeypatch, "cp1252")
    (token_dir / "auth.json").write_bytes('{"refresh_token": "keep", "account_id": "Ren\u00e9"}'.encode())

    assert chatgpt_token.stored_credentials() == {"refresh_token": "keep", "account_id": "Ren\u00e9"}


def test_an_auth_file_neither_encoding_decodes_is_removed(token_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """0x81 is undefined in cp1252, so LiteLLM's reader raises on it there too."""
    _use_code_page(monkeypatch, "cp1252")
    (token_dir / "auth.json").write_bytes(b'{"refresh_token": "\x81"}')

    assert chatgpt_token.stored_credentials() is None
    assert chatgpt_token.clear_abandoned_device_code() is False
    assert list(token_dir.iterdir()) == []


@pytest.mark.parametrize(("call", "raw"), _CHANGES)
def test_a_record_written_during_a_retry_pause_is_not_deleted(
    token_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    call: str,
    raw: bytes,
) -> None:
    """Another login can publish a fresh record while a held file is retried;
    the retry must leave that newer credential in place."""
    auth = token_dir / "auth.json"
    auth.write_bytes(raw)
    newer = b'{"access_token": "new", "refresh_token": "new"}'
    owner = os if call == "replace" else Path
    real = getattr(owner, call)
    refused = [False]

    def refused_once(*args, **kwargs):
        if Path(args[-1]) == auth and not refused[0]:
            refused[0] = True
            error = PermissionError(13, "Access is denied", str(auth))
            error.winerror = 32
            raise error
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, call, refused_once)
    monkeypatch.setattr(time, "sleep", lambda _s: auth.write_bytes(newer))

    assert chatgpt_token.clear_abandoned_device_code() is False
    assert auth.read_bytes() == newer
    assert sorted(p.name for p in token_dir.iterdir()) == ["auth.json"]


def test_a_newer_replacement_copy_is_not_removed_by_the_finished_one(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After this call's replace lands, a new copy at the same path belongs to
    the next login and must survive the cleanup of this one."""
    auth = token_dir / "auth.json"
    auth.write_bytes(_STAMPED)
    other = token_dir / "auth.json.tmp"
    real_replace = os.replace
    newer = b'{"access_token": "next"}'

    def replace_then_new_copy(src, dst):
        real_replace(src, dst)
        other.write_bytes(newer)

    monkeypatch.setattr(os, "replace", replace_then_new_copy)

    assert chatgpt_token.clear_abandoned_device_code() is True
    assert json.loads(auth.read_bytes()) == {"refresh_token": "keep"}
    assert other.read_bytes() == newer


def test_the_replacement_is_owner_only_from_its_creation(token_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The copy holds the credential from its first byte; creating it under the
    process umask and narrowing it afterwards exposes a readable window."""
    auth = token_dir / "auth.json"
    auth.write_bytes(_STAMPED)
    stale = token_dir / "auth.json.tmp"
    stale.write_text('{"refresh_token": "old"}', encoding="utf-8")
    stale.chmod(0o600)
    old_umask = os.umask(0o022)
    seen: list[int] = []
    real_open = os.open

    def inspect_create(path, flags, mode=0o777, *args, **kwargs):
        fd = real_open(path, flags, mode, *args, **kwargs)
        if Path(path) == stale and flags & os.O_CREAT:
            seen.append(stat.S_IMODE(Path(path).stat().st_mode))
        return fd

    monkeypatch.setattr(os, "open", inspect_create)
    try:
        assert chatgpt_token.clear_abandoned_device_code() is True
    finally:
        os.umask(old_umask)

    assert seen == [0o600]
    assert stat.S_IMODE(auth.stat().st_mode) == 0o600
    assert [p.name for p in token_dir.iterdir()] == ["auth.json"]


def test_a_newer_copy_created_after_the_stale_removal_aborts_the_rewrite(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another login may write its copy once the stale one is gone, before this
    call creates its own; that copy is kept and the rewrite is abandoned."""
    auth = token_dir / "auth.json"
    auth.write_bytes(_STAMPED)
    stale = token_dir / "auth.json.tmp"
    stale.write_text('{"refresh_token": "old"}', encoding="utf-8")
    newer = b'{"access_token": "next-login"}'
    real_unlink = Path.unlink

    def unlink_then_new_copy(self: Path, *args, **kwargs) -> None:
        real_unlink(self, *args, **kwargs)
        if self == stale:
            stale.write_bytes(newer)

    monkeypatch.setattr(Path, "unlink", unlink_then_new_copy)

    assert chatgpt_token.clear_abandoned_device_code() is False
    assert auth.read_bytes() == _STAMPED
    assert stale.read_bytes() == newer


def test_a_newer_copy_created_before_the_exclusive_write_aborts_the_rewrite(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A copy written between the absence check and the O_EXCL create must not
    surface as a RuntimeError or be deleted as if it were this call's own."""
    auth = token_dir / "auth.json"
    auth.write_bytes(_STAMPED)
    tmp = token_dir / "auth.json.tmp"
    newer = b'{"access_token": "next-login"}'
    real_write = chatgpt_token._write_private_file

    def create_newer_then_write(path: Path, payload: bytes) -> None:
        if path == tmp:
            path.write_bytes(newer)
        real_write(path, payload)

    monkeypatch.setattr(chatgpt_token, "_write_private_file", create_newer_then_write)

    assert chatgpt_token.clear_abandoned_device_code() is False
    assert auth.read_bytes() == _STAMPED
    assert tmp.read_bytes() == newer


@pytest.mark.parametrize(
    "kind",
    [
        "directory",
        pytest.param(
            "dangling-symlink",
            marks=pytest.mark.skipif(os.name == "nt", reason="creating a symlink needs a privilege on Windows"),
        ),
        pytest.param(
            "file-symlink",
            marks=pytest.mark.skipif(os.name == "nt", reason="creating a symlink needs a privilege on Windows"),
        ),
        pytest.param(
            "fifo",
            marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO is a POSIX file type"),
        ),
    ],
)
def test_a_non_regular_path_at_the_copy_is_named_and_leaves_the_credential(
    token_dir: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Only a regular file can be another login's copy or a stale one; any other
    path at auth.json.tmp must fail loudly instead of being replaced."""
    auth = token_dir / "auth.json"
    auth.write_bytes(_STAMPED)
    tmp = token_dir / "auth.json.tmp"
    if kind == "directory":
        tmp.mkdir()
    elif kind == "dangling-symlink":
        tmp.symlink_to(token_dir / "missing-target")
    elif kind == "file-symlink":
        target = token_dir / "linked-file"
        target.write_bytes(b'{"refresh_token": "linked"}')
        tmp.symlink_to(target)
    else:
        os.mkfifo(tmp)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    with pytest.raises(RuntimeError) as caught:
        chatgpt_token.clear_abandoned_device_code()

    assert f"{tmp} " in str(caught.value)
    assert auth.read_bytes() == _STAMPED
    assert not stat.S_ISREG(tmp.lstat().st_mode)
    if kind == "file-symlink":
        assert tmp.is_symlink()
        assert target.read_bytes() == b'{"refresh_token": "linked"}'
