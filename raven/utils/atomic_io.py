"""Crash-safe file primitives: locked append, replace, and update.

The helpers serialize cross-process writers with an advisory lock on a
sidecar lock kept in a hidden ``.lock/`` subdir of the target's own parent
(auto-released on process death, so no stale-lock cleanup is needed). The
lock is cross-platform (``portalocker``: POSIX ``fcntl`` + Windows
``msvcrt.locking``), so concurrent writers are serialized on Windows too.
"""

import itertools
import os
import stat
import threading
import time
import weakref
from contextlib import contextmanager, suppress
from functools import cache
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

from raven.utils.portable_lock import LockTimeoutError, file_lock

T = TypeVar("T")

_held = threading.local()
_thread_locks_guard = threading.Lock()
# Weak values let session-churned lock entries evict automatically once no thread holds or waits on them.
_thread_locks: weakref.WeakValueDictionary[str, threading.RLock] = weakref.WeakValueDictionary()


def _thread_lock_for(key: str) -> threading.RLock:
    with _thread_locks_guard:
        lock = _thread_locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _thread_locks[key] = lock
        return lock


#: A reader on Windows holds the target open without delete sharing, so the
#: replacement fails at its temp-file open or at ``os.replace`` with a sharing
#: violation (WinError 32/5). A scanner can also hold the new ``.tmp`` itself,
#: so the retry's ``O_EXCL`` create fails with ``FileExistsError`` until the
#: handle is released. Conversely, an unlocked or scanner-contended read during
#: ``os.replace`` on Windows can raise ``PermissionError`` (errno 13). The hold
#: is normally brief; retry instead of losing the read/write. The bound is
#: deliberately small; callers that must not block an event loop should reach
#: the helpers through a thread.
_REPLACE_ATTEMPTS = 5
_REPLACE_BACKOFF = 0.05


def _retry_sharing(action: Callable[[], T], *, retry_errors: tuple[type[BaseException], ...]) -> T:
    delay = _REPLACE_BACKOFF
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            return action()
        except retry_errors:
            if attempt + 1 == _REPLACE_ATTEMPTS:
                raise
            time.sleep(delay)
            delay *= 2
    raise AssertionError("unreachable: attempt loop always returns or raises")


def _replace_with_retry(
    path: Path,
    data: str,
    create_mode: int | None = None,
    newline: str | None = None,
    like: Path | None = None,
) -> None:
    _retry_sharing(
        lambda: _replace_unlocked(path, data, create_mode=create_mode, newline=newline, like=like),
        retry_errors=(PermissionError, FileExistsError),
    )


def _read_text_with_retry(path: Path, *, encoding: str = "utf-8") -> str | None:
    def _attempt() -> str | None:
        try:
            return path.read_text(encoding=encoding)
        except FileNotFoundError:
            return None

    return _retry_sharing(_attempt, retry_errors=(PermissionError,))


@contextmanager
def _locked(path: Path, *, timeout: float | None = None) -> Iterator[None]:
    # Reentrant within a thread: a helper called from inside write_transaction
    # on the same path must not flock the sidecar a second time — a second
    # LOCK_EX on another fd of the same file blocks even within one process.
    # Tracked per-thread, so holders must not await while inside (an
    # interleaving task on this thread would be treated as the holder).
    # Same-process threads serialize on a per-path RLock first because Windows
    # msvcrt.locking raises EDEADLK (Errno 36) across same-process handles.
    held: set[str] = getattr(_held, "paths", None) or set()
    _held.paths = held
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.parent / ".lock" / (path.name + ".lock")
    key = os.path.normcase(os.path.abspath(lock_path))
    if key in held:
        yield
        return
    tlock = _thread_lock_for(key)
    deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
    acquired = tlock.acquire(timeout=max(0.0, timeout)) if timeout is not None else tlock.acquire()
    if not acquired:
        raise LockTimeoutError(f"thread lock timed out after {timeout}s: {lock_path}")
    try:
        lock_ctx = (
            file_lock(lock_path)
            if deadline is None
            else file_lock(lock_path, timeout=max(0.0, deadline - time.monotonic()))
        )
        with lock_ctx:
            held.add(key)
            try:
                yield
            finally:
                held.discard(key)
    finally:
        tlock.release()


@contextmanager
def write_transaction(path: Path, *, timeout: float | None = None) -> Iterator[None]:
    """Hold ``path``'s write lock across a wider read-modify-write.

    A read made inside the block is still current when the write lands —
    without this, two processes doing read-modify-write around the locked
    helpers can still swallow each other's update between their read and
    their write. Helpers re-entered on the same path from the same thread
    (``atomic_replace`` / ``locked_append``) skip re-acquiring. Do not await
    while holding.
    """
    with _locked(path, timeout=timeout):
        yield


def locked_append(path: Path, lines: list[str]) -> None:
    """Append ``lines`` (sans newline) to ``path`` as one contiguous block."""
    if not lines:
        return
    with _locked(path):
        with open(path, "a+b") as f:
            payload = "".join(line + "\n" for line in lines).encode("utf-8")
            # A crashed writer can leave a partial line without a trailing
            # newline; start on a fresh line so records never merge.
            if f.tell() > 0:
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    payload = b"\n" + payload
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())


def _discard(tmp_path: Path) -> None:
    try:
        os.unlink(tmp_path)
    except FileNotFoundError:
        return
    except OSError:
        # Windows will not unlink a read-only file, and a tmp is read-only
        # once a read-only target's mode has been carried onto it.
        with suppress(OSError):
            os.chmod(tmp_path, stat.S_IREAD | stat.S_IWRITE)
            os.unlink(tmp_path)


_DACL_SECURITY_INFORMATION = 0x4
_GENERIC_WRITE = 0x40000000
_CREATE_NEW = 1
_FILE_ATTRIBUTE_NORMAL = 0x80


@cache
def _win32_security() -> tuple[Any, Any, Any]:  # pragma: no cover - WinDLL does not load off Windows
    """advapi32 and kernel32 with the calls bound, and the SECURITY_ATTRIBUTES type.

    Declared once per process: ctypes keeps every pointer type it is asked
    for, so a structure defined per call would pin one more type per save.
    """
    import ctypes
    from ctypes import wintypes

    class _SecurityAttributes(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.GetFileSecurityW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetFileSecurityW.restype = wintypes.BOOL
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_SecurityAttributes),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return advapi32, kernel32, _SecurityAttributes


def _create_with_dacl_of(tmp_path: Path, like: Path) -> int:  # pragma: no cover - WinDLL does not load off Windows
    """A write fd on a new ``tmp_path`` holding ``like``'s DACL from creation.

    Raises ``OSError`` when that DACL cannot be read: the tmp is then never
    made with a wider one.
    """
    import ctypes
    import msvcrt
    from ctypes import wintypes

    advapi32, kernel32, security_attributes = _win32_security()
    source = str(like)
    needed = wintypes.DWORD(0)
    if (
        not advapi32.GetFileSecurityW(source, _DACL_SECURITY_INFORMATION, None, 0, ctypes.byref(needed))
        and not needed.value
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    descriptor = ctypes.create_string_buffer(needed.value)
    if not advapi32.GetFileSecurityW(
        source, _DACL_SECURITY_INFORMATION, descriptor, needed.value, ctypes.byref(needed)
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    attributes = security_attributes(ctypes.sizeof(security_attributes), ctypes.addressof(descriptor), False)
    handle = kernel32.CreateFileW(
        str(tmp_path), _GENERIC_WRITE, 0, ctypes.byref(attributes), _CREATE_NEW, _FILE_ATTRIBUTE_NORMAL, None
    )
    if handle is None or handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(handle, os.O_WRONLY)
    except BaseException:
        kernel32.CloseHandle(handle)
        raise


def _create_like(tmp_path: Path, path: Path, preserve: int | None) -> int:
    """A write fd on a new ``tmp_path`` no more open than ``path``, from its first byte.

    The new bytes may be as private as the old: a chmod after the write, or
    on Windows the folder's inherited ACL, which os.replace carries onto the
    target, would leave them readable by more accounts in between or after.
    """
    if os.name == "nt" and preserve is not None:
        return _create_with_dacl_of(tmp_path, path)  # pragma: no cover - Windows only
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    return os.open(tmp_path, flags, 0o666 if preserve is None else preserve & 0o777)


def _replace_unlocked(
    path: Path,
    data: str,
    create_mode: int | None = None,
    newline: str | None = None,
    like: Path | None = None,
) -> None:
    tmp_path = path.with_name(path.name + ".tmp")
    # Callers hold path's lock, so a tmp already here is a dead writer's: it
    # would lend its old mode through O_CREAT, or refuse the open outright
    # when it was left read-only.
    _discard(tmp_path)
    preserve: int | None = None
    try:
        if create_mode is None:
            try:
                preserve = path.stat().st_mode & 0o7777
            except OSError:
                preserve = None
            f = os.fdopen(_create_like(tmp_path, path, preserve), "w", encoding="utf-8", newline=newline)
        else:
            # Secret-bearing files: the mode must hold from the first byte, so it
            # is applied at creation — narrowing with a chmod after the write
            # leaves the payload readable for the span in between. A Windows mode
            # cannot express a DACL, so a named source's descriptor is copied
            # instead of the folder's inherited one.
            if os.name == "nt" and like is not None:
                fd = _create_with_dacl_of(tmp_path, like)
            else:
                fd = os.open(
                    tmp_path,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                    create_mode,
                )
            f = os.fdopen(fd, "w", encoding="utf-8", newline=newline)
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        # os.replace swaps the inode, so a target that was chmod 600 (config files
        # carrying api keys) would silently come back with the tmp's umask default
        # after every save. Carry the target's own mode onto the replacement.
        if preserve is not None:
            os.chmod(tmp_path, preserve)
        os.replace(tmp_path, path)
    except BaseException:
        # Windows refuses to replace a read-only target after the tmp has
        # taken its mode; the tmp goes too, so making the target writable is
        # all a retry needs.
        _discard(tmp_path)
        raise


def remove_with_lock(path: Path) -> None:
    """Remove ``path`` and its lock sidecar; both absent is fine.

    The sidecar's location is this module's own fact -- a caller deleting a
    locked file must not re-derive it by hand, or the two drift and deleted
    files leave lock litter behind.
    """
    path.unlink(missing_ok=True)
    (path.parent / ".lock" / (path.name + ".lock")).unlink(missing_ok=True)


def atomic_replace(
    path: Path,
    data: str,
    *,
    mode: int | None = None,
    newline: str | None = None,
    like: Path | None = None,
) -> None:
    """Replace ``path``'s content with ``data`` via temp file + os.replace.

    ``mode``: hold this exact mode from the temp file's creation onward and
    carry it onto ``path`` (for secret-bearing files like token state). The
    default preserves the target's existing mode -- and on Windows its DACL --
    from the temp file's creation, umask for a new file.
    ``like``: with ``mode``, the file whose Windows DACL the new bytes must
    carry when the mode came from another file: a Windows mode cannot express
    a DACL, so the temp would otherwise take its folder's inherited one.
    ``newline`` is :func:`open`'s: ``""`` writes ``data`` byte for byte, with
    no translation of line endings to the platform's.
    """
    with _locked(path):
        _replace_with_retry(path, data, create_mode=mode, newline=newline, like=like)


# A new Windows file takes its folder's inherited ACL whatever mode os.open is
# given, so a copy of a prompt kept private in a shared folder would be open
# to every account the folder lets in.
_BACK_UP_BY_LINK = os.name == "nt"


def back_up_file(target: Path, raw: bytes) -> Path:
    """Keep ``target``'s bytes beside it under a name no earlier backup holds.

    Never readable by more accounts than ``target``, since it holds the
    operator's private text. On POSIX, a copy of ``raw`` created owner-only
    and never wider than ``target``. On Windows, a hard link to ``target``
    itself, so the backup is the same file with the same ACL and no bytes are
    written; a volume that cannot link refuses the backup instead of copying.
    """
    stem = f"{target.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    names = (target.with_name(f"{stem}-{attempt}" if attempt else stem) for attempt in itertools.count())
    if _BACK_UP_BY_LINK:
        for backup in names:
            try:
                os.link(target, backup)
            except FileExistsError:
                continue
            except OSError as exc:
                raise OSError(
                    f"cannot back it up: on Windows only a hard link keeps the file's access rights, "
                    f"and this volume refused one ({exc})"
                ) from exc
            return backup
    try:
        mode = stat.S_IMODE(target.stat().st_mode) & 0o600
    except OSError:
        mode = 0o600
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for backup in names:
        try:
            fd = os.open(backup, flags, mode)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        return backup
    raise AssertionError("unreachable: itertools.count does not end")


def atomic_read_text(path: Path, *, encoding: str = "utf-8") -> str | None:
    """Read ``path``, retrying transient Windows sharing violations.

    Writers publish via atomic temp-file replacement, so reads do not acquire
    the exclusive cross-process lock and rely on ``_read_text_with_retry`` for
    transient replace contention. Returns ``None`` when ``path`` does not exist.
    Callers that must not block an event loop should reach this through a
    thread (for example ``asyncio.to_thread``), as retry backoff may sleep up
    to the retry budget on persistent ``PermissionError``.
    """
    return _read_text_with_retry(path, encoding=encoding)


def atomic_update(
    path: Path,
    update: Callable[[str | None], tuple[str | None, T]],
    *,
    mode: int | None = None,
) -> T:
    """Lock ``path`` across a read-modify-write transaction.

    ``mode`` carries the same meaning as in ``atomic_replace``: hold that exact
    mode from the temp file's creation onward, for a transaction that writes
    secret material. Without it a brand-new file lands at the process umask,
    which a chmod afterwards can only narrow once the bytes are already there.
    """
    with _locked(path):
        current = _read_text_with_retry(path)
        replacement, result = update(current)
        if replacement is not None:
            _replace_with_retry(path, replacement, create_mode=mode)
        return result
