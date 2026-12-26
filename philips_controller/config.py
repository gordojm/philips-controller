"""The user's lights, rooms, groups and quick actions, stored in %APPDATA%."""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

VERSION = 1

TargetKind = Literal["all", "room", "group", "light"]
Grouping = Literal["bulbs", "manual"]


class ConfigError(Exception):
    """The config file exists but cannot be used."""


class ConfigMissing(ConfigError):
    """There is no config yet: the lights have to be looked up first."""


@dataclass
class Room:
    id: str
    name: str
    named: bool = False  # False while it still has a placeholder name


@dataclass
class Group:
    id: str
    name: str
    named: bool = False


@dataclass
class Light:
    mac: str
    ip: str
    name: str
    room_id: str
    group_id: str | None = None  # a single field, so a light can never be in two groups
    named: bool = False
    stored_group_id: str | None = None  # what the bulb itself reports
    min_dimming: int = 10
    min_temp: int = 2200
    max_temp: int = 6500


@dataclass
class Step:
    """Part of a quick action: the `setPilot` params to send to one target."""

    target: TargetKind
    params: dict[str, Any]
    target_id: str | None = None


@dataclass
class QuickAction:
    name: str
    steps: list[Step]


@dataclass
class Config:
    rooms: list[Room] = field(default_factory=list)
    groups: list[Group] = field(default_factory=list)
    lights: list[Light] = field(default_factory=list)
    quick_actions: list[QuickAction] = field(default_factory=list)
    grouping: Grouping = "bulbs"

    def light(self, mac: str) -> Light | None:
        return next((light for light in self.lights if light.mac == mac), None)

    def lights_in(self, target: TargetKind, target_id: str | None = None) -> list[Light]:
        if target == "all":
            return list(self.lights)
        attribute = {"room": "room_id", "group": "group_id", "light": "mac"}[target]
        return [light for light in self.lights if getattr(light, attribute) == target_id]

    def groups_in_room(self, room_id: str) -> list[Group]:
        ids = {light.group_id for light in self.lights_in("room", room_id)}
        return [group for group in self.groups if group.id in ids]

    def single_lights(self, room_id: str) -> list[Light]:
        return [light for light in self.lights_in("room", room_id) if light.group_id is None]


def default_path() -> Path:
    base = os.environ.get("APPDATA") or Path.home() / ".config"
    return Path(base) / "philips-controller" / "config.json"


class ConfigStore:
    def __init__(
        self, path: Path | None = None, on_save: Callable[[Config], None] | None = None
    ):
        self.path = path or default_path()
        self._on_save = on_save

    def load(self) -> Config:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ConfigMissing("No lights set up yet. Run: lights sync") from None
        except (OSError, ValueError) as error:
            raise ConfigError(f"Cannot read {self.path}: {error}") from error
        try:
            return _from_dict(raw)
        except (KeyError, TypeError, AttributeError) as error:
            raise ConfigError(f"Unexpected content in {self.path}: {error!r}") from error

    def save(self, config: Config) -> None:
        self._write(config)
        if self._on_save:
            self._on_save(config)

    def _write(self, config: Config) -> None:
        """Write to a temporary file and swap it in, so a crash cannot leave half a file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps({"version": VERSION, **asdict(config)}, indent=2, ensure_ascii=False)
        handle, temporary = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                file.write(content)
            os.replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def update_addresses(self, ip_by_mac: dict[str, str]) -> None:
        """Save changed IPs on top of the current file, keeping any other change made to it."""
        config = self.load()
        for light in config.lights:
            light.ip = ip_by_mac.get(light.mac, light.ip)
        self._write(config)


def _from_dict(raw: dict[str, Any]) -> Config:
    if raw["version"] != VERSION:
        raise ConfigError(f"Config version {raw['version']} is not supported")
    return Config(
        rooms=[Room(**room) for room in raw["rooms"]],
        groups=[Group(**group) for group in raw["groups"]],
        lights=[Light(**light) for light in raw["lights"]],
        quick_actions=[
            QuickAction(action["name"], [Step(**step) for step in action["steps"]])
            for action in raw["quick_actions"]
        ],
        grouping=raw["grouping"],
    )
