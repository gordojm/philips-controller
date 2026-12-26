"""Small Windows helpers shared by the menus."""
from __future__ import annotations

import ctypes
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

APP_NAME = "Philips Controller"

_MB_YESNO, _MB_ICONQUESTION, _MB_ICONWARNING = 0x04, 0x20, 0x30
_MB_SETFOREGROUND, _IDYES = 0x10000, 6


def icon_path() -> Path:
    return Path(str(files("philips_controller") / "assets" / "icon.ico"))


def windowed_python() -> Path:
    path = Path(sys.executable).with_name("pythonw.exe")
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing. Install the app again.")
    return path


def windowed_command(args: tuple[str, ...]) -> list[str]:
    """Runs the app without a console window.

    It goes through Python's own signed executable because Smart App Control blocks the
    unsigned launchers that installers generate for each package. -I keeps Python from
    importing modules that happen to be in the current folder, such as the desktop.
    """
    return [str(windowed_python()), "-I", "-m", "philips_controller.windowed", *args]


def command_line(args: tuple[str, ...]) -> str:
    executable, *rest = windowed_command(args)
    return f'"{executable}" {subprocess.list2cmdline(rest)}'


def launch(args: tuple[str, ...]) -> None:
    """Start the app with these arguments, independent from this process."""
    subprocess.Popen(
        windowed_command(args),
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )


def show_warning(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, _MB_ICONWARNING | _MB_SETFOREGROUND)


def ask(text: str) -> bool:
    flags = _MB_YESNO | _MB_ICONQUESTION | _MB_SETFOREGROUND
    return ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, flags) == _IDYES
