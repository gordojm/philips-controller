"""Hue lights as a LightSystem."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import TypeVar

from philips_controller.config import Bridge, Config, ConfigStore, Light, Settings
from philips_controller.credentials import Credentials
from philips_controller.systems.base import (
    Change, Fader, Findings, LightState, LightSystemError,
)
from philips_controller.systems.hue import discovery
from philips_controller.systems.hue.client import (
    PORT, UNREACHABLE_TEXT, BridgeNotAuthorized, BridgeUnreachable, HueClient, Resource,
)
from philips_controller.systems.hue.resources import (
    describe, to_findings, to_state, unreachable_lights,
)
from philips_controller.systems.wiz.scenes import scene_id
from philips_controller.text import normalize

log = logging.getLogger(__name__)
T = TypeVar("T")

# WiZ scenes that are nothing more than a white, so Hue lights can show exactly the same.
PLAIN_WHITES = {11: 2700, 12: 4200, 13: 6500}
GROUP_FIELDS = {"on", "dimming", "color_temperature", "color", "dynamics"}
# A light reports mid-fade levels for some seconds after a room command, which would mislead "+"
# or a blink that follows. Single commands do not have that problem, but are limited to 10/s.
MOST_SINGLE_COMMANDS = 10
FADE_SECONDS = 1.5  # one way of the blink, about as long as a WiZ bulb takes


class HueSystem:
    def __init__(
        self,
        config: Config,
        credentials: Credentials,
        store: ConfigStore | None = None,
        port: int = PORT,
        discover: Callable[[], list[Bridge]] = discovery.discover,
    ):
        self._config = config
        self._credentials = credentials
        self._store = store
        self._port = port
        self._discover = discover
        self._clients: dict[str, HueClient] = {}

    # -- LightSystem --------------------------------------------------------------

    def read(self, lights: Iterable[Light]) -> dict[str, LightState]:
        def read_bridge(client: HueClient, _bridge: Bridge, ids: list[str]) -> dict:
            resources = client.get("light")
            lost = unreachable_lights(resources, client.get("zigbee_connectivity"))
            return {
                light["id"]: to_state(light)
                for light in resources if light["id"] in ids and light["id"] not in lost
            }

        return self._on_each_bridge([light.id for light in lights], read_bridge)

    def translate(self, light: Light, change: Change) -> Settings | None:
        if change.rhythm:
            return None  # a WiZ feature
        if not change.on:
            return {"on": {"on": False}}
        settings: Settings = {"on": {"on": True}}
        kelvin = change.kelvin
        if change.scene is not None:
            if scene := self._own_scene(light, change.scene):
                return {"scene": scene}
            kelvin = PLAIN_WHITES.get(scene_id(change.scene) or 0)
            if kelvin is None:
                return None
        if kelvin is not None:
            if light.min_temp is None or light.max_temp is None:
                return None
            kelvin = max(light.min_temp, min(light.max_temp, kelvin))
            settings["color_temperature"] = {"mirek": round(1_000_000 / kelvin)}
        if change.brightness is not None:
            if not light.dimmable:
                return None
            level = max(light.min_brightness, min(100, change.brightness))
            settings["dimming"] = {"brightness": level}
        return settings

    def apply(self, settings: Mapping[str, Settings]) -> dict[str, str | None]:
        def apply_on_bridge(client: HueClient, bridge: Bridge, ids: list[str]) -> dict:
            chosen = {light_id: settings[light_id] for light_id in ids}
            errors = self._activate_scenes(client, bridge, chosen)
            lost = unreachable_lights(client.get("light"), client.get("zigbee_connectivity"))
            return {
                light_id: error for light_id, error in errors.items()
                if light_id not in lost and UNREACHABLE_TEXT not in (error or "")
            }

        return self._on_each_bridge(list(settings), apply_on_bridge)

    def describe(self, settings: Settings) -> str:
        if "scene" not in settings:
            return describe(settings)
        scene = next((s for s in self._config.scenes if s.id == settings["scene"]), None)
        return f"scene {scene.name}" if scene else "a deleted scene"

    def fader(self, lights: Iterable[Light]) -> Fader:
        # A plug cannot dim, and switching it would be the abrupt blink this avoids.
        return HueFader(self, [light for light in lights if light.dimmable])

    # -- sending ------------------------------------------------------------------

    def _own_scene(self, light: Light, name: str) -> str | None:
        wanted = normalize(name)
        for scene in self._config.scenes:
            if light.id in scene.light_ids and normalize(scene.name) == wanted:
                return scene.id
        return None

    def _activate_scenes(
        self, client: HueClient, bridge: Bridge, settings: Mapping[str, Settings]
    ) -> dict[str, str | None]:
        """Send everything, using the bridge's own scenes where they cover the same lights."""
        errors: dict[str, str | None] = {}
        plain = {light_id: s for light_id, s in settings.items() if "scene" not in s}
        by_scene: dict[str, list[str]] = {}
        for light_id, chosen in settings.items():
            if "scene" in chosen:
                by_scene.setdefault(chosen["scene"], []).append(light_id)
        for scene_id_, light_ids in by_scene.items():
            scene = next((s for s in self._config.scenes if s.id == scene_id_), None)
            if scene and set(scene.light_ids) <= set(light_ids):
                client.group_limit.take()
                error = client.put(f"scene/{scene_id_}", {"recall": {"action": "active"}})
                errors |= dict.fromkeys(light_ids, error)
                continue
            # Only part of the scene's lights: activating it would change the others too.
            found = client.get(f"scene/{scene_id_}")
            actions = found[0].get("actions", []) if found else []
            plain |= {
                action["target"]["rid"]: {k: v for k, v in action["action"].items() if v}
                for action in actions if action["target"]["rid"] in light_ids
            }
        return errors | send(client, bridge, plain)

    # -- bridges ------------------------------------------------------------------

    def _on_each_bridge(
        self, light_ids: Iterable[str], work: Callable[[HueClient, Bridge, list[str]], dict]
    ) -> dict:
        by_bridge: dict[str, list[str]] = {}
        for light_id in light_ids:
            light = self._config.light(light_id)
            if light and light.bridge_id:
                by_bridge.setdefault(light.bridge_id, []).append(light_id)
        results: dict = {}
        problem: LightSystemError | None = None
        for bridge_id, ids in by_bridge.items():
            try:
                results |= self.with_bridge(bridge_id, lambda c, b, ids=ids: work(c, b, ids))
            except LightSystemError as error:
                problem = error
        if problem and not results:
            raise problem
        return results

    def with_bridge(self, bridge_id: str, work: Callable[[HueClient, Bridge], T]) -> T:
        """Run something with a bridge, looking it up again if its address changed."""
        bridge = self._config.bridge(bridge_id)
        if bridge is None:
            raise BridgeNotAuthorized('A Hue Bridge is missing. Open "Sync lights...".')
        try:
            return work(self._client(bridge), bridge)
        except BridgeUnreachable:
            if not self._find_again(bridge):
                raise
            return work(self._client(bridge), bridge)

    def _client(self, bridge: Bridge) -> HueClient:
        if bridge.id not in self._clients:
            access = self._credentials.get(bridge.id)
            if access is None:
                raise BridgeNotAuthorized(
                    f'"{bridge.name}" is not connected. Connect it in "Sync lights...".'
                )
            self._clients[bridge.id] = HueClient(bridge.address, access, self._port)
        return self._clients[bridge.id]

    def _find_again(self, bridge: Bridge) -> bool:
        self._clients.pop(bridge.id).close()
        found = next((b for b in self._discover() if b.id == bridge.id), None)
        if found is None or found.address == bridge.address:
            return False
        bridge.address = found.address
        if self._store:
            self._store.update_addresses({bridge.id: bridge.address})
        return True

    def close(self) -> None:
        for client in self._clients.values():
            client.close()
        self._clients.clear()


def send(
    client: HueClient, bridge: Bridge, settings: Mapping[str, Settings]
) -> dict[str, str | None]:
    """Send settings by light. If they are many, use one command for rooms that get the same."""
    errors: dict[str, str | None] = {}
    pending = dict(settings)
    for room in bridge.rooms:
        if len(pending) <= MOST_SINGLE_COMMANDS:
            break
        if len(room.light_ids) < 2 or any(light_id not in pending for light_id in room.light_ids):
            continue
        shared = pending[room.light_ids[0]]
        same = all(pending[light_id] == shared for light_id in room.light_ids)
        if same and shared.keys() <= GROUP_FIELDS and client.group_limit.try_take():
            error = client.put(f"grouped_light/{room.grouped_light_id}", shared)
            for light_id in room.light_ids:
                errors[light_id] = error
                del pending[light_id]
    for light_id, chosen in pending.items():
        client.light_limit.take()
        errors[light_id] = client.put(f"light/{light_id}", chosen)
    return errors


class HueFader:
    """The identifying blink. The bridge does each fade, from one command per light or room."""

    def __init__(self, system: HueSystem, lights: list[Light]):
        self._system = system
        self._original: dict[str, dict[str, Resource]] = {}
        for bridge_id in {light.bridge_id for light in lights if light.bridge_id}:
            ids = {light.id for light in lights}
            found = system.with_bridge(bridge_id, lambda client, _bridge: client.get("light"))
            self._original[bridge_id] = {x["id"]: x for x in found if x["id"] in ids}

    def fade(self, level: int | None, interrupt: threading.Event | None) -> None:
        if interrupt and interrupt.is_set():
            return
        if not self._original:
            return
        self._send(lambda light: _fade_settings(light, level))
        (interrupt or threading.Event()).wait(FADE_SECONDS)

    def restore(self) -> None:
        self._send(_restore_settings)

    def _send(self, choose: Callable[[Resource], Settings]) -> None:
        for bridge_id, lights in self._original.items():
            settings = {light_id: choose(light) for light_id, light in lights.items()}
            self._system.with_bridge(
                bridge_id, lambda client, bridge, s=settings: send(client, bridge, s)
            )


def _fade_settings(light: Resource, level: int | None) -> Settings:
    if level is None:
        level = light["dimming"]["brightness"] if light["on"]["on"] else 0
    fade = {"dynamics": {"duration": round(FADE_SECONDS * 1000)}}
    if not level:
        return {"on": {"on": False}, **fade}
    return {"on": {"on": True}, "dimming": {"brightness": level}, **fade}


def _restore_settings(light: Resource) -> Settings:
    settings = dict(to_state(light).settings)
    if not light["on"]["on"]:  # its level for the next time it is switched on
        settings["dimming"] = {"brightness": light["dimming"]["brightness"]}
    return settings


def look_up(
    config: Config,
    credentials: Credentials,
    port: int = PORT,
    discover: Callable[[], list[Bridge]] = discovery.discover,
) -> Findings:
    """Everything in the bridges this app may use, and which ones still need authorization."""
    bridges = {bridge.id: bridge for bridge in config.bridges}
    bridges |= {bridge.id: bridge for bridge in discover()}
    findings = Findings()
    for bridge in bridges.values():
        access = credentials.get(bridge.id)
        if access is None:
            findings.unauthorized.append(bridge)
            continue
        client = HueClient(bridge.address, access, port)
        try:
            findings.add(to_findings(bridge, client.get()))
        except BridgeNotAuthorized as error:
            findings.unauthorized.append(bridge)
            findings.notes.append(str(error))
        except LightSystemError as error:
            findings.notes.append(str(error))
        finally:
            client.close()
    return findings
