"""Looking up lights and organizing them. No user interface here: see sync_window.py.

A session edits a copy of the config. Nothing is saved until `finish()`.
"""
from __future__ import annotations

import copy
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from philips_controller.commands import is_reserved
from philips_controller.config import Config, Group, Light, QuickAction, Room, Step
from philips_controller.protocol import Transport
from philips_controller.scenes import SCENES
from philips_controller.text import normalize

DEFAULT_ROOM_ID = "default"


class SyncError(Exception):
    """An edit that is not allowed. The message is meant for the user."""


@dataclass
class FoundLight:
    """A bulb that answered the lookup."""

    ip: str
    system: dict[str, Any]
    model: dict[str, Any] = field(default_factory=dict)
    favorites: list[Any] = field(default_factory=list)

    @property
    def mac(self) -> str:
        return self.system["mac"]

    @property
    def room_id(self) -> str:
        room = self.system.get("roomId")
        return f"wiz:{self.system.get('homeId', 0)}:{room}" if room else DEFAULT_ROOM_ID

    @property
    def group_id(self) -> str | None:
        group = self.system.get("groupId")
        # Group ids are small numbers, only unique within a room.
        return f"{self.room_id}:{group}" if group else None


def look_up(transport: Transport) -> list[FoundLight]:
    """Find every bulb on the network and read what is needed to set it up.

    Broadcasts get lost now and then, and some networks block them, so every address is
    also asked directly at the same time.
    """
    with ThreadPoolExecutor(max_workers=2) as pool:
        lookups = [pool.submit(transport.discover, 3.0), pool.submit(transport.scan, 3.0)]
        systems = {ip: system for lookup in lookups for ip, system in lookup.result().items()}
    models = transport.request_many({ip: ("getModelConfig", {}) for ip in systems})
    favorites = transport.request_many({ip: ("getFavs", {}) for ip in systems})

    def result(replies, ip) -> dict[str, Any]:
        value = replies.get(ip, {}).get("result")
        return value if isinstance(value, dict) else {}

    return [
        FoundLight(ip, system, result(models, ip), result(favorites, ip).get("favs") or [])
        for ip, system in systems.items()
    ]


class SyncSession:
    def __init__(self, config: Config | None = None):
        self.is_first = config is None
        self.config = copy.deepcopy(config) if config else Config()
        self.online: set[str] = set()
        self.changed = False
        self._original = copy.deepcopy(self.config)
        self._favorites: list[int] = []
        self.skipped_favorites = 0

    # -- lookup -----------------------------------------------------------------

    def merge(self, found: Iterable[FoundLight]) -> None:
        """Add new bulbs and refresh known ones. Saved names and groups always win."""
        found = sorted(found, key=lambda f: (f.room_id, f.group_id or "~", _ip_key(f.ip)))
        addresses = {item.ip for item in found}
        self.online = {item.mac for item in found}
        for light in self.config.lights:
            if light.mac not in self.online and light.ip in addresses:
                light.ip = ""  # another bulb has that address now
        for item in found:
            light = self.config.light(item.mac)
            if light is None:
                light = self._add_light(item)
            light.ip = item.ip
            light.stored_group_id = item.group_id
            _apply_limits(light, item.model)
            self._collect_favorites(item.favorites)

    def _add_light(self, item: FoundLight) -> Light:
        self._ensure_room(item.room_id)
        light = Light(item.mac, item.ip, self._placeholder("Light"), item.room_id)
        self.config.lights.append(light)
        self.changed = True
        if self.config.grouping == "bulbs" and item.group_id:
            self._ensure_group(item.group_id)
            light.group_id = item.group_id
        return light

    def _collect_favorites(self, favorites: list[Any]) -> None:
        for favorite in favorites:
            scene = favorite[0] if isinstance(favorite, list) and favorite else None
            if scene in self._favorites:
                continue
            if scene in SCENES:
                self._favorites.append(scene)
            elif scene is not None:
                self.skipped_favorites += 1

    # -- naming -----------------------------------------------------------------

    def rename(self, item: Room | Group | Light, name: str) -> None:
        name = self._checked_name(name, ignore=item)
        if name != item.name or not item.named:
            item.name, item.named = name, True
            self.changed = True

    def find(self, name: str) -> Room | Group | Light | None:
        return next((i for i in self._items() if normalize(i.name) == normalize(name)), None)

    def _checked_name(self, name: str, ignore: object = None) -> str:
        name = " ".join(name.split())
        if not name:
            raise SyncError("Type a name first.")
        if is_reserved(name):
            raise SyncError(f'"{name}" is a command or scene name. Choose another one.')
        for other in self._items():
            if other is not ignore and normalize(other.name) == normalize(name):
                raise SyncError(f'"{other.name}" is already in use.')
        if any(normalize(a.name) == normalize(name) for a in self.config.quick_actions):
            raise SyncError(f'"{name}" is the name of a quick action.')
        return name

    def _items(self) -> list[Room | Group | Light]:
        return [*self.config.rooms, *self.config.groups, *self.config.lights]

    def _placeholder(self, kind: str) -> str:
        taken = {normalize(item.name) for item in self._items()}
        number = 1
        while normalize(f"{kind} {number}") in taken:
            number += 1
        return f"{kind} {number}"

    # -- grouping ---------------------------------------------------------------

    def create_group(self, name: str) -> Group:
        name = self._checked_name(name)
        taken = {group.id for group in self.config.groups}
        number = 1
        while f"user:{number}" in taken:
            number += 1
        group = Group(f"user:{number}", name, named=True)
        self.config.groups.append(group)
        self.changed = True
        return group

    def add_to_group(self, light: Light, group: Group) -> None:
        if light.group_id == group.id:
            return
        if light.group_id is not None:
            current = next(g for g in self.config.groups if g.id == light.group_id)
            raise SyncError(f"{light.name} is already in {current.name}. Remove it from there first.")
        members = self.config.lights_in("group", group.id)
        if members and members[0].room_id != light.room_id:
            raise SyncError(f"{group.name} is in a different room.")
        light.group_id = group.id
        self.changed = True

    def remove_from_group(self, light: Light) -> None:
        if light.group_id is not None:
            light.group_id = None
            self.changed = True

    def remove_light(self, light: Light) -> None:
        if light.mac in self.online:
            raise SyncError(f"{light.name} is online. Only lights that do not answer can be removed.")
        self.config.lights.remove(light)
        self.changed = True

    def reset_groups(self) -> None:
        """Ungroup everything so groups can be built by hand. Only affects this config."""
        for light in self.config.lights:
            light.group_id = None
        self.config.groups.clear()
        self.config.grouping = "manual"
        self.changed = True

    def import_groups(self) -> None:
        """Go back to the groups stored in the bulbs."""
        previous = {group.id: group for group in (*self._original.groups, *self.config.groups)}
        self.config.groups.clear()
        for light in self.config.lights:
            light.group_id = light.stored_group_id
            if light.group_id:
                self._ensure_group(light.group_id, previous.get(light.group_id))
        self.config.grouping = "bulbs"
        self.changed = True

    def _ensure_room(self, room_id: str) -> None:
        if all(room.id != room_id for room in self.config.rooms):
            self.config.rooms.append(Room(room_id, self._placeholder("Room")))

    def _ensure_group(self, group_id: str, known: Group | None = None) -> None:
        if any(group.id == group_id for group in self.config.groups):
            return
        taken = {normalize(item.name) for item in self._items()}
        if known is None or normalize(known.name) in taken:
            known = Group(group_id, self._placeholder("Group"))
        self.config.groups.append(known)

    # -- finishing --------------------------------------------------------------

    def finish(self) -> Config:
        """The config to save."""
        config = self.config
        used_groups = {light.group_id for light in config.lights}
        used_rooms = {light.room_id for light in config.lights}
        config.groups = [group for group in config.groups if group.id in used_groups]
        config.rooms = [room for room in config.rooms if room.id in used_rooms]
        if self.is_first:
            config.quick_actions = [
                QuickAction(SCENES[scene], [Step("all", {"state": True, "sceneId": scene})])
                for scene in self._favorites
            ]
        else:
            self._repair_quick_actions()
        return config

    def _repair_quick_actions(self) -> None:
        """Point actions at the lights themselves when their group or room is gone."""
        config = self.config
        existing = {
            "group": {group.id for group in config.groups},
            "room": {room.id for room in config.rooms},
            "light": {light.mac for light in config.lights},
        }
        for action in config.quick_actions:
            steps = []
            for step in action.steps:
                if step.target == "all" or step.target_id in existing[step.target]:
                    steps.append(step)
                    continue
                members = self._original.lights_in(step.target, step.target_id)
                steps += [
                    Step("light", dict(step.params), light.mac)
                    for light in members if light.mac in existing["light"]
                ]
            action.steps = steps
        config.quick_actions = [action for action in config.quick_actions if action.steps]


def _apply_limits(light: Light, model: dict[str, Any]) -> None:
    if isinstance(level := model.get("minDimLevel"), int):
        light.min_dimming = max(1, level)
    temperatures = [t for t in model.get("cctRange") or [] if isinstance(t, int) and t > 0]
    if temperatures:
        light.min_temp, light.max_temp = min(temperatures), max(temperatures)


def _ip_key(ip: str) -> tuple[int, ...]:
    return tuple(int(part) for part in ip.split("."))
