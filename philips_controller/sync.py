"""Organizing the lights a lookup found. No user interface here: see sync_window.py.

A session edits a copy of the config. Nothing is saved until `finish()`.
"""
from __future__ import annotations

import copy
from dataclasses import replace

from philips_controller.commands import is_reserved
from philips_controller.config import (
    Bridge, Config, Group, Light, QuickAction, Room, Step,
)
from philips_controller.systems.base import SYSTEM_LABELS, Findings, FoundLight
from philips_controller.text import normalize

Item = Room | Group | Light


class SyncError(Exception):
    """An edit that is not allowed. The message is meant for the user."""


class SyncSession:
    def __init__(self, config: Config | None = None):
        self.is_first = config is None
        self.config = copy.deepcopy(config) if config else Config()
        self.online: set[str] = set()
        self.changed = False
        # Rooms of different systems with the same name, probably one physical room.
        self.same_rooms: list[tuple[Room, Room]] = []
        self.unauthorized: list[Bridge] = []
        self.extra_bridges: dict[str, Bridge] = {}  # connected by address, not in the config yet
        self.disconnected: set[str] = set()  # bridges whose keys to forget when finishing
        self.notes: list[str] = []
        self._original = copy.deepcopy(self.config)
        self._names: dict[str, str] = {}
        self._favorites: list[str] = []

    # -- lookup -----------------------------------------------------------------

    def merge(self, findings: Findings) -> None:
        """Add new lights and refresh known ones. The user's names and groups always win."""
        findings = self._without_disconnected(findings)
        self.unauthorized, self.notes = findings.unauthorized, findings.notes
        found = sorted(findings.lights, key=lambda f: (f.system, f.room_id, f.group_id or "~"))
        self._names |= findings.names
        self.online = {item.id for item in found if item.online}
        addresses = {item.address for item in found if item.address}
        for light in self.config.lights:
            if light.id not in self.online and light.address in addresses:
                light.address = ""  # another light has that address now
        for bridge in findings.bridges:
            self._update_bridge(bridge, findings)
        for item in found:
            light = self.config.light(item.id) or self._add_light(item)
            _update_light(light, item)
            self._use_device_name(light, item.name, item.system)
            self._favorites += [f for f in item.favorites if f not in self._favorites]
        for place in (*self.config.rooms, *self.config.groups):
            self._use_device_name(place, self._names.get(place.id), "hue")

    def known_bridges(self) -> Config:
        """What a lookup needs to know: also the bridges connected during this session."""
        known = {bridge.id: bridge for bridge in self.config.bridges}
        return replace(self.config, bridges=[*({**known, **self.extra_bridges}).values()])

    def _without_disconnected(self, findings: Findings) -> Findings:
        gone = [b for b in findings.bridges if b.id in self.disconnected]
        if not gone:
            return findings
        return replace(
            findings,
            lights=[x for x in findings.lights if x.bridge_id not in self.disconnected],
            bridges=[b for b in findings.bridges if b not in gone],
            unauthorized=[*findings.unauthorized, *gone],
        )

    def _update_bridge(self, bridge: Bridge, findings: Findings) -> None:
        known = self.config.bridge(bridge.id)
        if known is None:
            self.changed = True
        else:
            self.config.bridges.remove(known)
        self.config.bridges.append(bridge)
        self.config.scenes = [s for s in self.config.scenes if s.bridge_id != bridge.id]
        self.config.scenes += [s for s in findings.scenes if s.bridge_id == bridge.id]

    def _add_light(self, item: FoundLight) -> Light:
        room = self._ensure_room(item.room_id)
        light = Light(item.id, item.system, self._placeholder("Light"), room.id)
        self.config.lights.append(light)
        self.changed = True
        if self.config.grouping == "bulbs" and item.group_id:
            self._ensure_group(item.group_id)
            light.group_id = item.group_id
        return light

    def remove_bridge(self, bridge: Bridge) -> None:
        config = self.config
        config.bridges = [b for b in config.bridges if b.id != bridge.id]
        config.scenes = [s for s in config.scenes if s.bridge_id != bridge.id]
        config.lights = [light for light in config.lights if light.bridge_id != bridge.id]
        self._drop_unused()
        self.disconnected.add(bridge.id)
        self.unauthorized.append(bridge)
        self.changed = True

    # -- naming -----------------------------------------------------------------

    def rename(self, item: Item, name: str) -> None:
        name = self._checked_name(name, ignore=item)
        if name != item.name or item.name_from == "placeholder":
            item.name, item.name_from = name, "user"
            self.changed = True

    def find(self, name: str) -> Item | None:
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
        for owner, names in (
            ("a quick action", [action.name for action in self.config.quick_actions]),
            ("a Hue scene", [scene.name for scene in self.config.scenes]),
        ):
            if normalize(name) in map(normalize, names):
                raise SyncError(f'"{name}" is the name of {owner}.')
        return name

    def _use_device_name(self, item: Item, name: str | None, system: str) -> None:
        """Take the name stored in the light or bridge, unless the user chose another."""
        if not name or item.name_from == "user":
            return
        label = SYSTEM_LABELS[system]
        candidates = [name, f"{label} {name}", *(f"{label} {name} {n}" for n in range(2, 100))]
        for candidate in candidates:
            try:
                candidate = self._checked_name(candidate, ignore=item)
            except SyncError:
                if candidate == name:
                    self._note_same_room(item, name)
                continue
            if candidate != item.name:
                item.name = candidate
                self.changed = True
            item.name_from = "device"
            return

    def _note_same_room(self, item: Item, name: str) -> None:
        if item.name_from != "placeholder":
            return  # not new, so the user has already been asked
        other = self.find(name)
        if isinstance(item, Room) and isinstance(other, Room):
            self.same_rooms.append((item, other))

    def _items(self) -> list[Item]:
        return [*self.config.rooms, *self.config.groups, *self.config.lights]

    def _placeholder(self, kind: str) -> str:
        taken = {normalize(item.name) for item in self._items()}
        number = 1
        while normalize(f"{kind} {number}") in taken:
            number += 1
        return f"{kind} {number}"

    # -- rooms ------------------------------------------------------------------

    def merge_rooms(self, room: Room, into: Room) -> None:
        """Treat two rooms as one, so their lights can share groups. Later syncs keep it."""
        if room is into:
            return
        for light in self.config.lights_in("room", room.id):
            light.room_id = into.id
        into.merged_ids += [room.id, *room.merged_ids]
        self.config.rooms.remove(room)
        self.same_rooms = [pair for pair in self.same_rooms if room not in pair]
        self.changed = True

    def _ensure_room(self, room_id: str) -> Room:
        for room in self.config.rooms:
            if room.id == room_id or room_id in room.merged_ids:
                return room
        room = Room(room_id, self._placeholder("Room"))
        self.config.rooms.append(room)
        return room

    # -- grouping ---------------------------------------------------------------

    def create_group(self, name: str) -> Group:
        name = self._checked_name(name)
        taken = {group.id for group in self.config.groups}
        number = 1
        while f"user:{number}" in taken:
            number += 1
        group = Group(f"user:{number}", name, name_from="user")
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
            raise SyncError(
                f"{group.name} is in a different room. If both are the same place, "
                'select one of the rooms and use "Merge into room..." first.'
            )
        light.group_id = group.id
        self.changed = True

    def remove_from_group(self, light: Light) -> None:
        if light.group_id is not None:
            light.group_id = None
            self.changed = True

    def remove_light(self, light: Light) -> None:
        if light.id in self.online:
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
        """Go back to the rooms and groups stored in the bulbs and bridges."""
        known = {
            item.id: item
            for config in (self._original, self.config)
            for item in (*config.rooms, *config.groups)
        }
        self.config.rooms, self.config.groups = [], []
        self.config.grouping = "bulbs"
        for light in self.config.lights:
            light.room_id = light.stored_room_id or light.room_id
            light.group_id = light.stored_group_id
            self._restore(self.config.rooms, Room, "Room", light.room_id, known)
            if light.group_id:
                self._restore(self.config.groups, Group, "Group", light.group_id, known)
        self.changed = True

    def _restore(self, items: list, kind: type, label: str, item_id: str, known: dict) -> None:
        if any(item.id == item_id for item in items):
            return
        previous = known.get(item_id)
        item = kind(item_id, self._placeholder(label))
        taken = {normalize(other.name) for other in self._items()}
        if previous and normalize(previous.name) not in taken:
            item.name, item.name_from = previous.name, previous.name_from
        items.append(item)
        self._use_device_name(item, self._names.get(item_id), "hue")

    def _ensure_group(self, group_id: str) -> None:
        if all(group.id != group_id for group in self.config.groups):
            self.config.groups.append(Group(group_id, self._placeholder("Group")))

    # -- finishing --------------------------------------------------------------

    def finish(self) -> Config:
        """The config to save."""
        self._drop_unused()
        if self.is_first:
            self.config.quick_actions = [
                QuickAction(scene, [Step("all", scene=scene)]) for scene in self._favorites
            ]
        else:
            self._repair_quick_actions()
        return self.config

    def _drop_unused(self) -> None:
        config = self.config
        used_groups = {light.group_id for light in config.lights}
        used_rooms = {light.room_id for light in config.lights}
        config.groups = [group for group in config.groups if group.id in used_groups]
        config.rooms = [room for room in config.rooms if room.id in used_rooms]

    def _repair_quick_actions(self) -> None:
        """Point actions at the lights themselves when their group or room is gone."""
        config = self.config
        existing = {
            "group": {group.id for group in config.groups},
            "room": {room.id for room in config.rooms},
            "light": {light.id for light in config.lights},
        }
        for action in config.quick_actions:
            steps = []
            for step in action.steps:
                if step.target == "all" or step.target_id in existing[step.target]:
                    steps.append(step)
                    continue
                members = self._original.lights_in(step.target, step.target_id)
                steps += [
                    Step("light", light.id, copy.deepcopy(step.settings), step.scene)
                    for light in members if light.id in existing["light"]
                ]
            action.steps = steps
        config.quick_actions = [action for action in config.quick_actions if action.steps]


def _update_light(light: Light, found: FoundLight) -> None:
    light.address = found.address
    light.bridge_id = found.bridge_id
    light.stored_room_id = found.room_id
    light.stored_group_id = found.group_id
    light.min_brightness = found.min_brightness
    light.min_temp, light.max_temp = found.min_temp, found.max_temp
    light.dimmable = found.dimmable
