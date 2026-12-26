"""Shows the menu when right-clicking the desktop, through the current user's registry."""
from __future__ import annotations

import winreg
from collections.abc import Iterable

from philips_controller.config import Config
from philips_controller.menu import Entry, MenuItem, Separator, Submenu, build_menu
from philips_controller.windows import APP_NAME, command_line, icon_path

ROOT = winreg.HKEY_CURRENT_USER
PARENT = r"Software\Classes\DesktopBackground\Shell"
KEY_NAME = "PhilipsController"
SEPARATOR_BEFORE = 0x20  # ECF_SEPARATORBEFORE


def is_installed(parent: str = PARENT, name: str = KEY_NAME) -> bool:
    try:
        winreg.CloseKey(winreg.OpenKey(ROOT, rf"{parent}\{name}"))
    except FileNotFoundError:
        return False
    return True


def install(config: Config | None, parent: str = PARENT) -> None:
    """Create the menu, or replace it with one for the current config."""
    uninstall(parent)
    key = rf"{parent}\{KEY_NAME}"
    _write_values(key, {"MUIVerb": APP_NAME, "Icon": str(icon_path()), "SubCommands": ""})
    _write_items(key, build_menu(config))


def uninstall(parent: str = PARENT, name: str = KEY_NAME) -> None:
    _delete_tree(rf"{parent}\{name}")


def refresh(config: Config) -> None:
    """Bring the menu up to date after a change, if the user has it."""
    if is_installed():
        install(config)


def _write_items(key: str, items: Iterable[MenuItem]) -> None:
    after_separator = False
    for number, item in enumerate(items):
        if isinstance(item, Separator):
            after_separator = True
            continue
        item_key = rf"{key}\shell\{number:02}"  # Windows sorts entries by key name
        values: dict[str, str | int] = {"MUIVerb": _label(item.label)}
        if after_separator:
            values["CommandFlags"] = SEPARATOR_BEFORE
            after_separator = False
        if isinstance(item, Submenu):
            _write_values(item_key, {**values, "SubCommands": ""})
            _write_items(item_key, item.items)
        else:
            _write_values(item_key, values)
            _write_values(rf"{item_key}\command", {"": _command(item)})


def _label(text: str) -> str:
    return text.replace("&", "&&")  # a single one underlines the next letter


def _command(entry: Entry) -> str:
    return command_line(entry.args).replace("%", "%%")  # %1, %V... are placeholders here


def _write_values(key: str, values: dict[str, str | int]) -> None:
    with winreg.CreateKey(ROOT, key) as handle:
        for name, value in values.items():
            kind = winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ
            winreg.SetValueEx(handle, name, 0, kind, value)


def _delete_tree(key: str) -> None:
    try:
        with winreg.OpenKey(ROOT, key) as handle:
            children = [winreg.EnumKey(handle, i) for i in range(winreg.QueryInfoKey(handle)[0])]
    except FileNotFoundError:
        return
    for child in children:
        _delete_tree(rf"{key}\{child}")
    winreg.DeleteKey(ROOT, key)
