"""Retry policy shared by the OAuth credential files.

Each OAuth family keeps its credential in a file under the OAuth directory, and
deleting, writing or replacing one meets the same Windows refusals whatever the
vendor: a read-only attribute (WinError 5) or another process holding the file
open (WinError 32 to delete, 5 to replace). Keeping that policy here means one
provider module does not own the behaviour of the others.
"""

from __future__ import annotations

import os
import stat
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

#: What Windows answers when a file is read-only, or when replacing one that
#: another process has open.
_WINERROR_ACCESS_DENIED = 5
#: What it answers when another process has open the file to delete or to move.
_WINERROR_SHARING_VIOLATION = 32
#: A scanner or sync client holds a file briefly: 0.75 s in all, then give up.
_WRITE_PAUSES_S = (0.05, 0.1, 0.2, 0.4)


def _is_windows_refusal(exc: OSError) -> bool:
    winerror = getattr(exc, "winerror", None)
    if winerror in (_WINERROR_ACCESS_DENIED, _WINERROR_SHARING_VIOLATION):
        return True
    return os.name == "nt" and isinstance(exc, PermissionError)


def change_credential_file(
    path: Path,
    change: Callable[[], None],
    *,
    unchanged: Callable[[], bool] | None = None,
) -> bool:
    """Run ``change``, which writes, deletes or replaces ``path``, past a Windows refusal.

    ``path`` is a credential file or the copy that is about to replace it.
    Windows refuses the last two while the file is read-only (WinError 5) or
    another process has it open (WinError 32 to delete, 5 to replace). The
    first ends when the attribute is cleared, the second when that process lets
    go. The mode is only touched on WinError 5: on POSIX a refusal is about the
    directory, and ``S_IWRITE`` alone would leave the file unreadable. A POSIX
    refusal is reported at once with a permissions hint, never retried.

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
            winerror = getattr(exc, "winerror", None)
            windows_refusal = _is_windows_refusal(exc)
            pause = next(pauses, None) if windows_refusal else None
            if pause is None:
                moving = winerror == _WINERROR_SHARING_VIOLATION and exc.filename
                message = f"could not change {moving or path} ({exc.strerror})"
                if windows_refusal:
                    message += " -- close any program that has it open or delete it by hand, then retry"
                elif isinstance(exc, PermissionError):
                    message += " -- fix its permissions, then retry"
                raise RuntimeError(message) from exc
            if unchanged is not None and not unchanged():
                return False
            if winerror == _WINERROR_ACCESS_DENIED:
                with suppress(OSError):
                    os.chmod(path, stat.S_IWRITE)
            time.sleep(pause)
