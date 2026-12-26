"""Reads what a bridge reports about itself: lights, rooms, zones and scenes."""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable

from philips_controller.config import Bridge, BridgeRoom, Scene, Settings
from philips_controller.systems.base import Findings, FoundLight, LightState
from philips_controller.systems.hue.client import Resource

NAME = "hue"
NO_EFFECT = "no_effect"


def to_findings(bridge: Bridge, resources: Iterable[Resource]) -> Findings:
    by_type: dict[str, dict[str, Resource]] = {}
    for resource in resources:
        by_type.setdefault(resource["type"], {})[resource["id"]] = resource
    lights = by_type.get("light", {})
    devices = by_type.get("device", {})
    rooms = by_type.get("room", {})
    zones = by_type.get("zone", {})
    offline = unreachable_lights(lights.values(), by_type.get("zigbee_connectivity", {}).values())

    members = {place_id: _members(place, lights) for place_id, place in (rooms | zones).items()}
    room_of = {light_id: room_id for room_id in rooms for light_id in members[room_id]}
    zone_of, skipped = _zones_as_groups(zones, members, room_of)

    findings = Findings()
    for place_id in {*room_of.values(), *zone_of.values()}:
        findings.names[_id(place_id)] = _name(rooms.get(place_id) or zones[place_id])
    no_room = f"{NAME}:{bridge.id}:no-room"
    if any(light_id not in room_of for light_id in lights):
        findings.names[no_room] = "Other Hue lights"
    for light_id, light in lights.items():
        device = devices.get(light.get("owner", {}).get("rid"), {})
        temperatures = light.get("color_temperature", {}).get("mirek_schema") or {}
        findings.lights.append(FoundLight(
            system=NAME,
            id=light_id,
            name=_name(light) or _name(device),
            bridge_id=bridge.id,
            room_id=_id(room_of[light_id]) if light_id in room_of else no_room,
            group_id=_id(zone_of[light_id]) if light_id in zone_of else None,
            min_brightness=max(1, math.ceil(light.get("dimming", {}).get("min_dim_level", 1))),
            # A mirek is a million divided by the kelvins, so the limits swap.
            min_temp=_kelvin(temperatures.get("mirek_maximum")),
            max_temp=_kelvin(temperatures.get("mirek_minimum")),
            dimmable="dimming" in light,
            online=light_id not in offline,
        ))
    findings.scenes = _scenes(bridge, by_type.get("scene", {}).values(), rooms | zones)
    findings.bridges = [Bridge(
        bridge.id, bridge.name, bridge.address, _grouped_lights(by_type, rooms, members, lights)
    )]
    if skipped:
        findings.notes.append(
            "These Hue zones were not imported as groups, because they overlap or cover "
            f"several rooms: {', '.join(sorted(skipped))}."
        )
    return findings


def unreachable_lights(lights: Iterable[Resource], links: Iterable[Resource]) -> set[str]:
    """Lights whose device the bridge cannot contact, usually because they have no power."""
    lost = {
        link["owner"]["rid"] for link in links if link.get("status", "connected") != "connected"
    }
    return {light["id"] for light in lights if light.get("owner", {}).get("rid") in lost}


def to_state(light: Resource) -> LightState:
    is_on = light["on"]["on"]
    level = light.get("dimming", {}).get("brightness")
    brightness = None if level is None else max(1, round(level))
    settings = to_settings(light)
    return LightState(
        on=is_on,
        brightness=brightness,
        text=describe(settings),
        settings=settings,
        moving=light.get("dynamics", {}).get("status") == "dynamic_palette",
    )


def to_settings(light: Resource) -> Settings:
    """The part of a light's state that can be sent back to it."""
    if not light["on"]["on"]:
        return {"on": {"on": False}}
    settings: Settings = {"on": {"on": True}}
    if "dimming" in light:
        settings["dimming"] = {"brightness": light["dimming"]["brightness"]}
    temperature = light.get("color_temperature") or {}
    if temperature.get("mirek_valid") and temperature.get("mirek"):
        settings["color_temperature"] = {"mirek": temperature["mirek"]}
    elif "xy" in (light.get("color") or {}):
        settings["color"] = {"xy": light["color"]["xy"]}
    effect = (light.get("effects") or {}).get("status", NO_EFFECT)
    if effect != NO_EFFECT:
        settings["effects"] = {"effect": effect}
    return settings


def describe(settings: Settings) -> str:
    if not settings.get("on", {}).get("on", True):
        return "off"
    parts = ["on"]
    if "dimming" in settings:
        parts.append(f"{max(1, round(settings['dimming']['brightness']))}%")
    if "effects" in settings:
        parts.append(settings["effects"]["effect"])
    elif "color_temperature" in settings:
        parts.append(f"{_kelvin(settings['color_temperature']['mirek'])}K")
    elif "color" in settings:
        xy = settings["color"]["xy"]
        parts.append(f"color({xy['x']:.2f}, {xy['y']:.2f})")
    return " ".join(parts)


def _members(place: Resource, lights: dict[str, Resource]) -> list[str]:
    """Rooms list devices, zones list lights."""
    children = {child["rid"] for child in place.get("children", [])}
    return [
        light_id for light_id, light in lights.items()
        if light_id in children or light.get("owner", {}).get("rid") in children
    ]


def _zones_as_groups(
    zones: dict[str, Resource], members: dict[str, list[str]], room_of: dict[str, str]
) -> tuple[dict[str, str], list[str]]:
    """A light has one group here, so only zones that share no lights can become groups."""
    uses = Counter(light_id for zone_id in zones for light_id in members[zone_id])
    zone_of, skipped = {}, []
    for zone_id, zone in zones.items():
        lights = members[zone_id]
        if not lights:
            continue
        in_one_room = len({room_of.get(light_id) for light_id in lights}) == 1
        if in_one_room and all(uses[light_id] == 1 for light_id in lights):
            zone_of |= dict.fromkeys(lights, zone_id)
        else:
            skipped.append(_name(zone) or "unnamed")
    return zone_of, skipped


def _scenes(
    bridge: Bridge, scenes: Iterable[Resource], places: dict[str, Resource]
) -> list[Scene]:
    result = []
    for scene in scenes:
        place = places.get(scene.get("group", {}).get("rid"))
        lights = [action["target"]["rid"] for action in scene.get("actions", [])]
        if place and lights and _name(scene):
            result.append(Scene(scene["id"], _name(scene), _name(place), bridge.id, lights))
    return sorted(result, key=lambda scene: (scene.place.casefold(), scene.name.casefold()))


def _grouped_lights(
    by_type: dict[str, dict[str, Resource]],
    rooms: dict[str, Resource],
    members: dict[str, list[str]],
    lights: dict[str, Resource],
) -> list[BridgeRoom]:
    """What can be controlled with a single command, largest first."""
    result = []
    for home in by_type.get("bridge_home", {}).values():
        if service := _service(home, "grouped_light"):
            result.append(BridgeRoom(service, list(lights)))
    for room_id, room in rooms.items():
        if members[room_id] and (service := _service(room, "grouped_light")):
            result.append(BridgeRoom(service, members[room_id]))
    return sorted(result, key=lambda item: -len(item.light_ids))


def _service(resource: Resource, kind: str) -> str | None:
    services = resource.get("services", [])
    return next((service["rid"] for service in services if service["rtype"] == kind), None)


def _name(resource: Resource) -> str:
    return (resource.get("metadata") or {}).get("name", "")


def _id(place_id: str) -> str:
    return f"{NAME}:{place_id}"


def _kelvin(mirek: int | None) -> int | None:
    return round(1_000_000 / mirek) if mirek else None
