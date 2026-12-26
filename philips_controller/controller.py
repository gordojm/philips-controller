"""Runs commands on the user's lights."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from philips_controller.commands import Command
from philips_controller.config import Config, ConfigStore, Light, QuickAction
from philips_controller.pilot import Pilot
from philips_controller.protocol import Params, Reply, Transport
from philips_controller.text import normalize


@dataclass(frozen=True)
class Outcome:
    """What happened with one light."""

    light: Light
    reached: bool
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.reached and self.error is None


class Controller:
    def __init__(self, config: Config, transport: Transport, store: ConfigStore | None = None):
        self.config = config
        self.transport = transport
        self.store = store

    def find_target(self, name: str) -> list[Light] | None:
        """Lights behind a room, group or light name, or None if nothing has that name."""
        wanted = normalize(name)
        if wanted in ("", "all"):
            return self.config.lights_in("all")
        for room in self.config.rooms:
            if normalize(room.name) == wanted:
                return self.config.lights_in("room", room.id)
        for group in self.config.groups:
            if normalize(group.name) == wanted:
                return self.config.lights_in("group", group.id)
        for light in self.config.lights:
            if normalize(light.name) == wanted:
                return [light]
        return None

    def find_action(self, name: str) -> QuickAction | None:
        wanted = normalize(name)
        actions = self.config.quick_actions
        return next((a for a in actions if normalize(a.name) == wanted), None)

    def read(self, lights: Iterable[Light]) -> dict[str, Pilot | None]:
        """Current state of each light by MAC, or None if it does not answer."""
        lights = list(lights)
        replies = self._ask({light.mac: ("getPilot", {}) for light in lights})
        return {light.mac: replies.get(light.mac, {}).get("result") for light in lights}

    def run(self, command: Command, lights: Iterable[Light]) -> list[Outcome]:
        lights = list(lights)
        pilots = self.read(lights) if command.needs_state else {light.mac: {} for light in lights}
        any_on = any(pilot and pilot.get("state") for pilot in pilots.values())
        params = {
            light.mac: command.params(light, pilots[light.mac], any_on)
            for light in lights
            if pilots[light.mac] is not None
        }
        outcomes = self.apply({mac: p for mac, p in params.items() if p is not None})
        unchanged = {mac for mac, p in params.items() if p is None}
        done = {outcome.light.mac: outcome for outcome in outcomes}
        return [
            done.get(light.mac) or Outcome(light, reached=light.mac in unchanged)
            for light in lights
        ]

    def run_action(self, action: QuickAction) -> list[Outcome]:
        params: dict[str, Params] = {}
        for step in action.steps:
            for light in self.config.lights_in(step.target, step.target_id):
                params[light.mac] = step.params
        return self.apply(params)

    def apply(self, params_by_mac: Mapping[str, Params]) -> list[Outcome]:
        replies = self._ask({mac: ("setPilot", params) for mac, params in params_by_mac.items()})
        outcomes = []
        for mac in params_by_mac:
            light, reply = self._light(mac), replies.get(mac)
            error = _error_text(reply) if reply else None
            outcomes.append(Outcome(light, reached=reply is not None, error=error))
        return outcomes

    def _light(self, mac: str) -> Light:
        light = self.config.light(mac)
        if light is None:
            raise KeyError(mac)
        return light

    def _ask(self, requests: Mapping[str, tuple[str, Params]]) -> dict[str, Reply]:
        """Send requests by MAC. Lights that moved to another IP are looked up again."""
        replies = self._ask_known_addresses(requests)
        missing = {mac: request for mac, request in requests.items() if mac not in replies}
        if missing and self._refresh_addresses(missing):
            replies |= self._ask_known_addresses(missing)
        return replies

    def _ask_known_addresses(self, requests: Mapping[str, tuple[str, Params]]) -> dict[str, Reply]:
        by_ip = {
            ip: (mac, request) for mac, request in requests.items() if (ip := self._light(mac).ip)
        }
        answers = self.transport.request_many({ip: r for ip, (_, r) in by_ip.items()})
        replies = {}
        for ip, reply in answers.items():
            mac = by_ip[ip][0]
            result: Any = reply.get("result")
            answering_mac = result.get("mac", mac) if isinstance(result, dict) else mac
            if answering_mac == mac:  # otherwise the router gave this IP to another bulb
                replies[mac] = reply
        return replies

    def _refresh_addresses(self, macs: Iterable[str]) -> bool:
        macs = set(macs)
        changed = {}
        for ip, system in self.transport.discover(seconds=1.2, wanted=macs).items():
            light = self.config.light(system["mac"])
            if light and light.ip != ip:
                for other in self.config.lights:
                    if other.ip == ip:  # its old address: unknown until it answers again
                        other.ip = changed[other.mac] = ""
                light.ip = changed[light.mac] = ip
        if changed and self.store:
            self.store.update_addresses(changed)
        return any(changed.get(mac) for mac in macs)


def _error_text(reply: Reply) -> str | None:
    error = reply.get("error")
    if not error:
        return None
    return str(error.get("message", error)) if isinstance(error, dict) else str(error)
