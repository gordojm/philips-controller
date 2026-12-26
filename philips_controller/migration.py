"""Brings over the setup of WiZ Controller, this app's previous name."""
from __future__ import annotations

import shutil

from philips_controller import context_menu, startup
from philips_controller.config import Config, ConfigError, ConfigStore

OLD_FOLDER = "wiz-controller"
OLD_NAME = "WizController"  # both the menu's registry key and the startup entry


def migrate(store: ConfigStore) -> None:
    """Quick when there is nothing to do, so it can run every time the app starts."""
    _copy_config(store)
    if context_menu.is_installed(name=OLD_NAME):
        context_menu.install(_load(store))
        context_menu.uninstall(name=OLD_NAME)
    if startup.is_enabled(OLD_NAME):
        startup.enable()
    startup.disable(OLD_NAME)


def _copy_config(store: ConfigStore) -> None:
    old = store.path.parent.parent / OLD_FOLDER / store.path.name
    if store.path.parent.exists() or not old.exists():
        return
    store.path.parent.mkdir(parents=True)
    shutil.copy2(old, store.path)  # the old one stays, in case the user goes back


def _load(store: ConfigStore) -> Config | None:
    try:
        return store.load()
    except ConfigError:
        return None
