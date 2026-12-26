"""The "Open on startup" setting: starts the tray icon when the user signs in."""
from __future__ import annotations

import winreg

from philips_controller.windows import command_line

ROOT = winreg.HKEY_CURRENT_USER
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Where Task Manager notes that the user switched a startup app off.
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
VALUE_NAME = "PhilipsController"


def is_enabled(name: str = VALUE_NAME) -> bool:
    if _read(RUN, name) is None:
        return False
    approved = _read(APPROVED, name)
    # The first byte is odd when it was disabled in Task Manager.
    return not (isinstance(approved, bytes) and approved and approved[0] & 1)


def enable() -> None:
    with winreg.CreateKey(ROOT, RUN) as key:
        winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command_line(("tray",)))
    _delete(APPROVED, VALUE_NAME)


def disable(name: str = VALUE_NAME) -> None:
    _delete(RUN, name)
    _delete(APPROVED, name)


def _read(path: str, name: str) -> str | bytes | None:
    try:
        with winreg.OpenKey(ROOT, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except FileNotFoundError:
        return None


def _delete(path: str, name: str) -> None:
    try:
        with winreg.OpenKey(ROOT, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
    except FileNotFoundError:
        pass
