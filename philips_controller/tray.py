"""Tray icon with the same menu as the desktop right-click menu."""
from __future__ import annotations

import ctypes
import logging
import threading
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor

import pystray
from PIL import Image

from philips_controller import startup
from philips_controller.config import Config, ConfigError, ConfigMissing, ConfigStore
from philips_controller.menu import CAPTURE, SYNC, Entry, MenuItem, Separator, Submenu, build_menu
from philips_controller.windows import APP_NAME, icon_path, launch

log = logging.getLogger(__name__)

WATCH_SECONDS = 2
ERROR_ALREADY_EXISTS = 183
MUTEX_NAME = "Local\\PhilipsControllerTray"
NOT_SET_UP = 'Right-click this icon and choose "Sync lights..." to set up your lights.'

# Runs a command line and returns the problem to show, if any.
RunCommand = Callable[[tuple[str, ...]], str | None]


class SingleInstance:
    """Held by the running tray icon. Windows releases it if the process dies."""

    def __init__(self, name: str = MUTEX_NAME):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        self._kernel = kernel
        self._handle = kernel.CreateMutexW(None, False, name)
        self.acquired = ctypes.get_last_error() != ERROR_ALREADY_EXISTS

    def release(self) -> None:
        self._kernel.CloseHandle(self._handle)


class Tray:
    def __init__(self, store: ConfigStore, run_command: RunCommand):
        self._store = store
        self._run_command = run_command
        self._stopped = threading.Event()
        # Several workers, so a light that does not answer never holds up the next click.
        self._workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="command")
        self._icon = pystray.Icon(
            "philips-controller", _load_icon(), APP_NAME, pystray.Menu(self._items)
        )

    def run(self) -> None:
        """Show the icon until the user chooses Exit."""
        self._icon.run(setup=self._start)
        self._stopped.set()
        self._workers.shutdown(wait=False, cancel_futures=True)

    def _start(self, icon: pystray.Icon) -> None:
        icon.visible = True
        try:
            self._store.load()
        except ConfigMissing:
            self._notify(NOT_SET_UP)
        except ConfigError as error:
            self._notify(str(error))
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self) -> None:
        """Rebuild the menu when the config or the startup setting changes elsewhere."""
        previous = self._signature()
        while not self._stopped.wait(WATCH_SECONDS):
            current = self._signature()
            if current != previous:
                previous = current
                self._icon.update_menu()

    def _signature(self) -> tuple[int | None, bool]:
        try:
            modified = self._store.path.stat().st_mtime_ns
        except OSError:
            modified = None
        return modified, startup.is_enabled()

    # -- menu -------------------------------------------------------------------

    def _items(self) -> Iterator[pystray.MenuItem]:
        yield from self._render(build_menu(self._load()))
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem(
            "Open on startup", self._toggle_startup, checked=lambda _item: startup.is_enabled()
        )
        yield pystray.MenuItem("Exit", lambda icon, _item: icon.stop())

    def _load(self) -> Config | None:
        try:
            return self._store.load()
        except ConfigError:
            return None

    def _render(self, items: Iterable[MenuItem]) -> Iterator[pystray.MenuItem]:
        for item in items:
            if isinstance(item, Separator):
                yield pystray.Menu.SEPARATOR
            elif isinstance(item, Submenu):
                yield pystray.MenuItem(_label(item.label), pystray.Menu(*self._render(item.items)))
            else:
                yield pystray.MenuItem(_label(item.label), self._action(item))

    def _action(self, entry: Entry) -> Callable[[pystray.Icon, pystray.MenuItem], None]:
        def on_click(_icon: pystray.Icon, _item: pystray.MenuItem) -> None:
            if entry in (SYNC, CAPTURE):
                launch(entry.args)  # windows run in their own process
            else:
                self._workers.submit(self._execute, entry.args)

        return on_click

    def _execute(self, args: tuple[str, ...]) -> None:
        try:
            problem = self._run_command(args)
        except Exception as error:
            log.exception("Command failed: %s", args)
            problem = f"Something went wrong: {error}"
        if problem:
            self._notify(problem)

    def _toggle_startup(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        if startup.is_enabled():
            startup.disable()
        else:
            startup.enable()

    def _notify(self, text: str) -> None:
        self._icon.notify(text[:250], APP_NAME)  # Windows cuts off longer ones


def _load_icon() -> Image.Image:
    with Image.open(icon_path()) as image:  # read it now, so the file is not kept locked
        return image.copy()


def _label(text: str) -> str:
    return text.replace("&", "&&")
