"""The user's lights, rooms, groups and quick actions, stored in %APPDATA%."""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from philips_controller.config_upgrade import upgrade_from_1

VERSION = 2

TargetKind = Literal["all", "room", "group", "light"]
Grouping = Literal["bulbs", "manual"]
# "placeholder" is a name like "Light 1", "device" one stored in the lights or bridge.
NameOrigin = Literal["placeholder", "device", "user"]
# Settings of one light, in its own system's format.
Settings = dict[str, Any]


class ConfigError(Exception):
    """The config file exists but cannot be used."""


class ConfigMissing(ConfigError):
    """There is no config yet: the lights have to be looked up first."""


@dataclass
class Room:
    id: str
    name: str
    name_from: NameOrigin = "placeholder"
    merged_ids: list[str] = field(default_factory=list)  # rooms the user merged into this one


@dataclass
class Group:
    id: str
    name: str
    name_from: NameOrigin = "placeholder"


@dataclass
class Light:
    id: str  # the MAC address for WiZ, the bridge's light id for Hue
    system: str
    name: str
    room_id: str
    address: str = ""  # WiZ only
    bridge_id: str | None = None  # Hue only
    group_id: str | None = None  # a single field, so a light can never be in two groups
    name_from: NameOrigin = "placeholder"
    stored_room_id: str = ""  # what the light or bridge itself reports
    stored_group_id: str | None = None
    min_brightness: int = 10
    min_temp: int | None = None  # None if the light has no color temperature
    max_temp: int | None = None
    dimmable: bool = True


@dataclass
class BridgeRoom:
    """A Hue room, which the bridge can control with a single command."""

    grouped_light_id: str
    light_ids: list[str]


@dataclass
class Bridge:
    """A Hue Bridge. Its access key is kept apart, in credentials.py."""

    id: str
    name: str
    address: str
    fingerprint: str = ""  # SHA-256 of its certificate, noted when it was authorized
    rooms: list[BridgeRoom] = field(default_factory=list)


@dataclass
class Scene:
    """A scene stored in a Hue Bridge."""

    id: str
    name: str
    place: str  # name of its room or zone in the Hue app
    bridge_id: str
    light_ids: list[str]


@dataclass
class Step:
    """Part of a quick action: what to do with the lights of one target.

    `settings` has an entry per light system. Lights of a system without one are left alone.
    `scene` is used instead for a scene by name, which each system looks up on its own.
    """

    target: TargetKind
    target_id: str | None = None
    settings: dict[str, Settings] = field(default_factory=dict)
    scene: str | None = None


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
    bridges: list[Bridge] = field(default_factory=list)
    scenes: list[Scene] = field(default_factory=list)
    grouping: Grouping = "bulbs"

    def light(self, light_id: str) -> Light | None:
        return next((light for light in self.lights if light.id == light_id), None)

    def bridge(self, bridge_id: str) -> Bridge | None:
        return next((bridge for bridge in self.bridges if bridge.id == bridge_id), None)

    def lights_in(self, target: TargetKind, target_id: str | None = None) -> list[Light]:
        if target == "all":
            return list(self.lights)
        attribute = {"room": "room_id", "group": "group_id", "light": "id"}[target]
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

    def update_addresses(self, address_by_id: dict[str, str]) -> None:
        """Save changed IPs on top of the current file, keeping any other change made to it."""
        config = self.load()
        for item in (*config.lights, *config.bridges):
            item.address = address_by_id.get(item.id, item.address)
        self._write(config)


def _from_dict(raw: dict[str, Any]) -> Config:
    if raw["version"] == 1:
        raw = upgrade_from_1(raw)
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
        bridges=[
            Bridge(**{**bridge, "rooms": [BridgeRoom(**room) for room in bridge["rooms"]]})
            for bridge in raw["bridges"]
        ],
        scenes=[Scene(**scene) for scene in raw["scenes"]],
        grouping=raw["grouping"],
    )
