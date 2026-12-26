"""The menu shown by both the tray icon and the desktop right-click menu.

It is described once here, as entries that each stand for a command line, and rendered by
tray.py and context_menu.py.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from philips_controller.config import Config, Room

BRIGHTNESS_LEVELS = (100, 75, 50, 25, 10)
# Windows stops showing entries past a certain number, so long lists get their own submenu.
MAX_ACTIONS = 8
MAX_TARGETS = 5


@dataclass(frozen=True)
class Entry:
    label: str
    args: tuple[str, ...]  # what follows `lights` on the command line


@dataclass(frozen=True)
class Submenu:
    label: str
    items: tuple[MenuItem, ...]


@dataclass(frozen=True)
class Separator:
    pass


MenuItem = Entry | Submenu | Separator

SYNC = Entry("Sync lights...", ("sync",))
CAPTURE = Entry("Capture new quick action...", ("capture",))


def build_menu(config: Config | None) -> tuple[MenuItem, ...]:
    if config is None or not config.lights:
        return (SYNC,)
    items: list[MenuItem] = []
    actions = [Entry(a.name, ("run", a.name)) for a in config.quick_actions]
    if actions:
        items += _collapse("Quick actions", actions, MAX_ACTIONS)
        items.append(Separator())
    if len(config.rooms) == 1:
        room = config.rooms[0]
        items += [
            Entry(f"{room.name} on", (room.name, "on")),
            Entry(f"{room.name} off", (room.name, "off")),
            *_room_targets(config, room),
        ]
    else:
        items += [Entry("All on", ("all", "on")), Entry("All off", ("all", "off"))]
        rooms = [
            Submenu(room.name, (*_on_off(room.name), *_room_targets(config, room)))
            for room in config.rooms
        ]
        items += _collapse("Rooms", rooms, MAX_TARGETS)
    levels = tuple(Entry(f"{level}%", ("all", str(level))) for level in BRIGHTNESS_LEVELS)
    items += [Submenu("Brightness", levels), Separator(), CAPTURE, SYNC]
    return tuple(items)


def _room_targets(config: Config, room: Room) -> list[MenuItem]:
    groups = [Submenu(g.name, _on_off(g.name)) for g in config.groups_in_room(room.id)]
    lights = [Submenu(x.name, _on_off(x.name)) for x in config.single_lights(room.id)]
    return [
        *_collapse("Groups", groups, MAX_TARGETS),
        *_collapse("Single lights", lights, MAX_TARGETS),
    ]


def _on_off(name: str) -> tuple[Entry, ...]:
    return Entry("On", (name, "on")), Entry("Off", (name, "off"))


def _collapse(label: str, items: Sequence[MenuItem], limit: int) -> list[MenuItem]:
    return list(items) if len(items) <= limit else [Submenu(label, tuple(items))]
