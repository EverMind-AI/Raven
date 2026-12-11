"""Windows User/Machine environment lookup for long-lived processes that predate a ``setx``."""

import os
import sys


def win_registry_env(name: str) -> str | None:
    """User, then Machine, registry value (stripped, ``%VAR%`` expanded); ``None`` if unset/blank.

    Skipped under pytest so the real host registry never leaks into a test; a test that
    exercises this function clears ``PYTEST_CURRENT_TEST`` itself.
    """
    if sys.platform != "win32" or os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    import winreg

    for hive, sub in (
        (winreg.HKEY_CURRENT_USER, "Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    ):
        try:
            with winreg.OpenKey(hive, sub) as key:
                value, _ = winreg.QueryValueEx(key, name)
        except OSError:
            continue
        if isinstance(value, str) and (value := os.path.expandvars(value.strip()).strip()):
            return value
    return None


def host_env(name: str) -> str | None:
    """Process env (an explicit empty string wins), else the registry."""
    val = os.environ.get(name)
    return val if val is not None else win_registry_env(name)
