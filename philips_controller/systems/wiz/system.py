"""WiZ lights as a LightSystem."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from philips_controller.config import Config, ConfigStore, Light, Settings
from philips_controller.systems.base import Change, Fader, Findings, FoundLight, LightState
from philips_controller.systems.wiz.fader import WizFader
from philips_controller.systems.wiz.pilot import describe, follows_rhythm, to_params
from philips_controller.systems.wiz.protocol import Params, Reply, Transport
from philips_controller.systems.wiz.scenes import SCENES, scene_id

NAME = "wiz"
DEFAULT_TEMPERATURES = (2200, 6500)


class WizSystem:
    def __init__(self, config: Config, transport: Transport, store: ConfigStore | None = None):
        self._config = config
        self._transport = transport
        self._store = store

    def read(self, lights: Iterable[Light]) -> dict[str, LightState]:
        replies = self._ask({light.id: ("getPilot", {}) for light in lights})
        pilots = {light_id: reply.get("result") for light_id, reply in replies.items()}
        return {
            light_id: LightState(
                on=bool(pilot.get("state")),
                brightness=pilot.get("dimming"),
                text=describe(pilot),
                settings=to_params(pilot),
                details={
                    "rhythm": "active" if follows_rhythm(pilot) else "not active",
                    "signal": f"{pilot.get('rssi', '?')} dBm",
                },
            )
            for light_id, pilot in pilots.items()
            if isinstance(pilot, dict)
        }

    def translate(self, light: Light, change: Change) -> Settings | None:
        """Rhythm rule: {"state": true} on its own makes a bulb resume its circadian rhythm;
        `temp` and `sceneId` interrupt it, `dimming` does not.
        """
        if not change.on:
            return {"state": False}
        params: Settings = {"state": True}
        if change.scene is not None:
            scene = scene_id(change.scene)
            if scene is None:
                return None
            params["sceneId"] = scene
        if change.kelvin is not None:
            if light.min_temp is None or light.max_temp is None:
                return None
            params["temp"] = max(light.min_temp, min(light.max_temp, change.kelvin))
        if change.brightness is not None:
            params["dimming"] = max(light.min_brightness, min(100, change.brightness))
        return params

    def apply(self, settings: Mapping[str, Settings]) -> dict[str, str | None]:
        replies = self._ask({light_id: ("setPilot", s) for light_id, s in settings.items()})
        return {light_id: _error_text(reply) for light_id, reply in replies.items()}

    def describe(self, settings: Settings) -> str:
        return "rhythm" if settings == {"state": True} else describe(settings)

    def fader(self, lights: Iterable[Light]) -> Fader:
        return WizFader(self._transport, lights)

    def close(self) -> None:
        pass  # every request opens and closes its own socket

    # -- requests by light id ----------------------------------------------------

    def _ask(self, requests: Mapping[str, tuple[str, Params]]) -> dict[str, Reply]:
        """Lights that moved to another IP are looked up again."""
        replies = self._ask_known_addresses(requests)
        missing = {mac: request for mac, request in requests.items() if mac not in replies}
        if missing and self._refresh_addresses(missing):
            replies |= self._ask_known_addresses(missing)
        return replies

    def _ask_known_addresses(self, requests: Mapping[str, tuple[str, Params]]) -> dict[str, Reply]:
        by_ip = {
            ip: (mac, request) for mac, request in requests.items() if (ip := self._address(mac))
        }
        answers = self._transport.request_many({ip: r for ip, (_, r) in by_ip.items()})
        replies = {}
        for ip, reply in answers.items():
            mac = by_ip[ip][0]
            result: Any = reply.get("result")
            answering_mac = result.get("mac", mac) if isinstance(result, dict) else mac
            if answering_mac == mac:  # otherwise the router gave this IP to another bulb
                replies[mac] = reply
        return replies

    def _address(self, mac: str) -> str:
        light = self._config.light(mac)
        return light.address if light else ""

    def _refresh_addresses(self, macs: Iterable[str]) -> bool:
        macs = set(macs)
        changed = {}
        for ip, system in self._transport.discover(seconds=1.2, wanted=macs).items():
            light = self._config.light(system["mac"])
            if light and light.address != ip:
                for other in self._config.lights:
                    if other.address == ip:  # its old address: unknown until it answers again
                        other.address = changed[other.id] = ""
                light.address = changed[light.id] = ip
        if changed and self._store:
            self._store.update_addresses(changed)
        return any(changed.get(mac) for mac in macs)


def look_up(transport: Transport) -> Findings:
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

    return Findings(
        lights=[
            to_found_light(ip, system, result(models, ip), result(favorites, ip).get("favs"))
            for ip, system in sorted(systems.items(), key=lambda item: _ip_key(item[0]))
        ]
    )


def to_found_light(
    ip: str, system: dict[str, Any], model: dict[str, Any], favorites: list[Any] | None
) -> FoundLight:
    room = system.get("roomId")
    room_id = f"wiz:{system.get('homeId', 0)}:{room}" if room else "default"
    group = system.get("groupId")
    minimum = model.get("minDimLevel")
    temperatures = [t for t in model.get("cctRange") or [] if isinstance(t, int) and t > 0]
    temperatures = temperatures or list(DEFAULT_TEMPERATURES)
    scenes = [favorite[0] for favorite in favorites or [] if isinstance(favorite, list) and favorite]
    return FoundLight(
        system=NAME,
        id=system["mac"],
        address=ip,
        room_id=room_id,
        # Group ids are small numbers, only unique within a room.
        group_id=f"{room_id}:{group}" if group else None,
        min_brightness=max(1, minimum) if isinstance(minimum, int) else 10,
        min_temp=min(temperatures),
        max_temp=max(temperatures),
        favorites=tuple(SCENES[scene] for scene in scenes if scene in SCENES),
    )


def _ip_key(ip: str) -> tuple[int, ...]:
    return tuple(int(part) for part in ip.split("."))


def _error_text(reply: Reply) -> str | None:
    error = reply.get("error")
    if not error:
        return None
    return str(error.get("message", error)) if isinstance(error, dict) else str(error)
