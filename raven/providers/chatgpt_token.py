"""One way in to the ChatGPT (Codex) credential LiteLLM's driver owns.

LiteLLM ships the device flow, the refresh and the account-id derivation for this
provider, so raven stops carrying its own: what is left to decide is where the
file lives and how to read it without starting a login.

That last part is the reason this module exists rather than three call sites
reaching for ``Authenticator``. Its ``get_access_token`` starts a device flow
whenever it cannot produce a token -- correct for ``provider login``, wrong for a
status report or a request the user is waiting on, where it prints a code to
stdout and polls for fifteen minutes.
"""

from __future__ import annotations

import json
import locale
import os
import stat
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

#: What Windows answers when a file is read-only, or when replacing one that
#: another process has open.
_WINERROR_ACCESS_DENIED = 5
#: What it answers when another process has open the file to delete or to move.
_WINERROR_SHARING_VIOLATION = 32
#: A scanner or sync client holds a file briefly: 0.75 s in all, then give up.
_WRITE_PAUSES_S = (0.05, 0.1, 0.2, 0.4)


def token_dir() -> Path:
    """Where the driver reads and writes this provider's credential.

    ``import_litellm`` points ``CHATGPT_TOKEN_DIR`` at raven's OAuth directory
    before LiteLLM is imported; reading the same variable here keeps one answer
    even when a user has set it themselves.
    """
    from raven.config.paths import get_oauth_dir

    configured = os.environ.get("CHATGPT_TOKEN_DIR")
    return Path(configured).expanduser() if configured else get_oauth_dir() / "chatgpt"


def auth_file() -> Path:
    return token_dir() / (os.environ.get("CHATGPT_AUTH_FILE") or "auth.json")


def auth_tmp_file() -> Path:
    """The copy written before it replaces :func:`auth_file`."""
    path = auth_file()
    return path.with_suffix(path.suffix + ".tmp")


def _decode(raw: bytes) -> str | None:
    """The auth file's text, or None when LiteLLM could not decode it either.

    LiteLLM opens the file without an ``encoding``, so on Windows it reads the
    ANSI code page: a file saved by Notepad or PowerShell 5.1 is a credential to
    it. UTF-8 goes first because it rejects nearly all text in another encoding,
    while a code page accepts most UTF-8 and garbles it.
    """
    for encoding in ("utf-8", locale.getpreferredencoding(False)):
        with suppress(UnicodeDecodeError):
            return raw.decode(encoding)

    return None


def _parse_auth(raw: bytes) -> dict[str, Any] | None:
    text = _decode(raw)
    if text is None:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None

    return data if isinstance(data, dict) else None


def _read_auth_file() -> dict[str, Any] | None:
    try:
        return _parse_auth(auth_file().read_bytes())
    except OSError:
        return None


def stored_credentials() -> dict[str, Any] | None:
    """The credential on disk, or None when there is nothing usable there.

    A refresh token alone counts: the driver exchanges it for an access token, so
    an expired access token is not the same as being signed out. Bookkeeping the
    driver leaves behind does not count -- an interrupted sign-in leaves a file
    with a timestamp in it and no way to authenticate.
    """
    data = _read_auth_file()

    return data if data and (data.get("access_token") or data.get("refresh_token")) else None


#: Both causes, because the driver reports them as one: its refresh wraps every
#: failure, a revoked token and an unreachable network alike, in the same error.
_EXPIRED = (
    "could not renew the ChatGPT credential -- it may have been revoked, or the network "
    "may be unreachable; if it was revoked, run `raven provider login openai-codex`"
)
_MISSING = "no ChatGPT credentials found -- run `raven provider login openai-codex`"


def _file_identity(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _record_is(path: Path, raw: bytes) -> Callable[[], bool]:
    """Whether ``path`` still holds the exact bytes the decision was made on."""
    identity = _file_identity(path)

    def unchanged() -> bool:
        try:
            return path.read_bytes() == raw
        except OSError:
            # Clearing the read-only attribute can leave the file unreadable on
            # POSIX; the inode, size and mtime still tell the same record.
            return identity is not None and _file_identity(path) == identity

    return unchanged


def _write_private_file(path: Path, payload: bytes) -> None:
    """Create ``path`` owner-only and write ``payload`` without a readable gap."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            with suppress(OSError):
                os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(payload)
    except BaseException:
        if fd != -1:
            os.close(fd)
        with suppress(OSError):
            path.unlink()
        raise


def _change_auth_file(
    path: Path,
    change: Callable[[], None],
    *,
    unchanged: Callable[[], bool] | None = None,
) -> bool:
    """Run ``change``, which writes, deletes or replaces ``path``, past a Windows refusal.

    ``path`` is the auth file or the copy that is about to replace it. Windows
    refuses the last two while the file is read-only (WinError 5) or another
    process has it open (WinError 32 to delete, 5 to replace). The first ends
    when the attribute is cleared, the second when that process lets go. The
    mode is only touched on WinError 5: on POSIX a refusal is about the
    directory, and ``S_IWRITE`` alone would leave the file unreadable.

    ``unchanged`` is asked before each attempt, and again before the pause ends:
    a retry must not act on a record another login wrote over the file while it
    was held. When it answers false the change is abandoned and this returns
    false, leaving the newer record alone.

    Raises ``RuntimeError`` naming the file when it still cannot be changed. For
    a replace refused with WinError 32 that is the copy being moved, which
    Windows reports in ``filename``.
    """
    pauses = iter(_WRITE_PAUSES_S)
    while True:
        if unchanged is not None and not unchanged():
            return False
        try:
            change()
            return True
        except OSError as exc:
            pause = next(pauses, None) if isinstance(exc, PermissionError) else None
            if pause is None:
                winerror = getattr(exc, "winerror", None)
                moving = winerror == _WINERROR_SHARING_VIOLATION and exc.filename
                message = f"could not change {moving or path} ({exc.strerror})"
                if isinstance(exc, PermissionError) or winerror in (
                    _WINERROR_ACCESS_DENIED,
                    _WINERROR_SHARING_VIOLATION,
                ):
                    message += " -- close any program that has it open or delete it by hand, then retry"
                raise RuntimeError(message) from exc
            if unchanged is not None and not unchanged():
                return False
            if getattr(exc, "winerror", None) == _WINERROR_ACCESS_DENIED:
                with suppress(OSError):
                    os.chmod(path, stat.S_IWRITE)
            time.sleep(pause)


def _ensure_owner_writable(path: Path) -> None:
    """Give ``path`` its owner-write bit so LiteLLM's ``open(..., "w")`` lands.

    Its ``_write_auth_file`` catches ``OSError`` and only logs it, returning the
    tokens regardless, so a read-only record lets a sign-in announce success with
    no credential stored. The read bits stay as they are.
    """
    try:
        info = path.stat()
    except OSError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_mode & stat.S_IWUSR:
        return
    try:
        os.chmod(path, stat.S_IMODE(info.st_mode) | stat.S_IWUSR)
    except OSError as exc:
        raise RuntimeError(
            f"could not make {path} writable ({exc.strerror}) -- fix its permissions, then retry"
        ) from exc


def _discard_unreadable_auth_file() -> bool:
    """Remove an auth file LiteLLM cannot decode so a sign-in can open the path.

    LiteLLM's ``Authenticator._read_auth_file`` reads the file as text and only
    catches ``OSError``, ``JSONDecodeError`` and ``ValidationError``.
    ``UnicodeDecodeError`` is none of those, so the device flow the
    missing-credential error tells the user to start dies on the same bytes.
    Invalid JSON stays put: that reader already treats it as absent. The file
    is removed, not renamed: a rename would leave the credential beside the
    path, where ``provider reset`` does not delete it.

    Returns false when another login wrote a new record during a retry pause;
    the caller leaves that record alone.
    """
    path = auth_file()
    try:
        raw = path.read_bytes()
    except OSError:
        return True

    if _decode(raw) is not None:
        return True

    return _change_auth_file(path, lambda: path.unlink(missing_ok=True), unchanged=_record_is(path, raw))


def clear_abandoned_device_code() -> bool:
    """Forget a device code nobody finished using. True when one was there.

    The driver stamps the auth file when it requests a code, and treats a stamp
    from the last five minutes as a flow already in progress: the next sign-in
    waits for that one to land instead of starting its own, printing nothing while
    it does. After an abandoned attempt -- the window closed, the code expired --
    that turns ``provider login`` into five silent minutes.

    A file LiteLLM cannot decode is removed first, because both sign-in paths
    call this before constructing its ``Authenticator``. That removal alone
    returns False: no device code was read from the file. A readable record
    without the stamp is made owner-writable before returning, because the
    driver's write catches ``OSError`` and the sign-in would otherwise announce
    success with no credential stored. A record another login writes while a
    retried change is waiting is left alone, and that returns False too. So is
    a newer copy another login puts at ``auth.json.tmp``.

    Raises ``RuntimeError`` naming the file when it, or the copy that replaces it,
    cannot be changed.
    """
    if not _discard_unreadable_auth_file():
        return False

    path = auth_file()
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    data = _parse_auth(raw)
    if not data or "device_code_requested_at" not in data:
        _ensure_owner_writable(path)
        return False

    del data["device_code_requested_at"]
    unchanged = _record_is(path, raw)
    if data:
        # Written through a temp file: this is the only copy of a credential, and
        # what is left of it after dropping one key is still the whole record. The
        # replacement is created owner-only before any bytes go into it.
        tmp = auth_tmp_file()
        payload = json.dumps(data).encode("utf-8")
        tmp_identity: tuple[int, int, int, int] | None = None

        def write_copy() -> None:
            nonlocal tmp_identity
            _write_private_file(tmp, payload)
            tmp_identity = _file_identity(tmp)

        # One left by an interrupted replace may be read-only, which a write
        # does not get past, and it holds a copy of the credential as well.
        stale_identity = _file_identity(tmp)
        if not _change_auth_file(
            tmp,
            lambda: tmp.unlink(missing_ok=True),
            unchanged=lambda: _file_identity(tmp) == stale_identity,
        ):
            return False
        try:
            _change_auth_file(tmp, write_copy)
            if not _change_auth_file(path, lambda: os.replace(tmp, path), unchanged=unchanged):
                return False
        finally:
            # Only remove the copy this call created; a newer login may have put
            # its own copy at the same path while this one was running.
            if tmp_identity is not None and _file_identity(tmp) == tmp_identity:
                with suppress(OSError):
                    tmp.unlink(missing_ok=True)
    else:
        if not _change_auth_file(path, lambda: path.unlink(missing_ok=True), unchanged=unchanged):
            return False

    return True


def access_token_and_account() -> tuple[str, str | None]:
    """A token to send, refreshed if it had to be, plus the account it belongs to.

    Refreshing is allowed; logging in is not. Checking the file first only covers
    having no credential at all: a stored refresh token the server has since
    revoked gets a logged warning from the driver and then the same device flow,
    underneath whatever request asked for the token. So the two entry points to it
    are stubbed out for this call, leaving the stored token and a refresh of it as
    the only ways it can succeed.
    """
    from raven.providers.litellm_setup import import_litellm

    if stored_credentials() is None:
        raise RuntimeError(_MISSING)

    import_litellm()
    from litellm.llms.chatgpt.authenticator import Authenticator

    authenticator = Authenticator()

    def _refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError(_EXPIRED)

    # Per-instance, so `provider login` -- which wants the device flow -- keeps it.
    authenticator._login_device_code = _refuse  # type: ignore[method-assign]
    authenticator._wait_for_access_token = _refuse  # type: ignore[method-assign]

    return authenticator.get_access_token(), authenticator.get_account_id()
