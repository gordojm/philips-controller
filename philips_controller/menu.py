"""The menu shown by both the tray icon and the desktop right-click menu.

It is described once here, as entries that each stand for a command line, and rendered by
tray.py and context_menu.py.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from philips_controller.config import Config, Room, Scene
from philips_controller.text import normalize

BRIGHTNESS_LEVELS = (100, 75, 50, 25, 10)
# Windows stops showing entries past a certain number, so long lists get their own submenu.
MAX_ACTIONS = 8
MAX_TARGETS = 5
MAX_IN_SUBMENU = 15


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
MANAGE = Entry("Manage quick actions...", ("manage",))
WINDOWS = (SYNC, CAPTURE, MANAGE)  # entries that open a window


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
            Submenu(
                room.name,
                (*_on_off(room.name), _brightness(room.name), *_room_targets(config, room)),
            )
            for room in config.rooms
        ]
        items += _collapse("Rooms", rooms, MAX_TARGETS)
    items.append(_brightness("all"))
    if config.scenes:
        items.append(_hue_scenes(config.scenes))
    items += [Separator(), CAPTURE]
    if actions:
        items.append(MANAGE)
    items.append(SYNC)
    return tuple(items)


def _brightness(name: str) -> Submenu:
    levels = (Entry(f"{level}%", (name, str(level))) for level in BRIGHTNESS_LEVELS)
    return Submenu("Brightness", tuple(levels))


def _hue_scenes(scenes: Iterable[Scene]) -> Submenu:
    """By room, as in the Hue app."""
    places: dict[tuple[str, str], list[Entry]] = {}
    for scene in sorted(scenes, key=lambda s: (normalize(s.place), normalize(s.name))):
        entry = Entry(scene.name, ("scene", scene.id))
        places.setdefault((scene.bridge_id, scene.place), []).append(entry)
    rooms = [Submenu(place, _paged(entries)) for (_bridge, place), entries in places.items()]
    return Submenu("Hue scenes", _paged(rooms))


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
    return list(items) if len(items) <= limit else [Submenu(label, _paged(items))]


def _paged(items: Sequence[MenuItem]) -> tuple[MenuItem, ...]:
    if len(items) <= MAX_IN_SUBMENU:
        return tuple(items)
    page = MAX_IN_SUBMENU - 1
    return *items[:page], Submenu("More", _paged(items[page:]))
