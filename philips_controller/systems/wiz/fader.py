"""The identifying blink for WiZ bulbs, frame by frame."""
from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from philips_controller.config import Light
from philips_controller.systems.wiz.pilot import Pilot, to_params
from philips_controller.systems.wiz.protocol import Params, Transport, open_sender

LEVEL_STEP = 5  # largest brightness change between two frames
FRAME_SECONDS = 0.05
# Bulbs take levels below the 10% they advertise. Any that refuse just hold their last level.
LOWEST_LEVEL = 1
OFF = 0


@dataclass
class _Lamp:
    ip: str
    pilot: Pilot
    fades: bool  # whether it fades by itself when switched on and off
    fade_seconds: float
    level: int = OFF

    @property
    def own_level(self) -> int:
        """Level to come back to at the end."""
        return self.pilot.get("dimming", 100) if self.pilot.get("state") else OFF


def ramp(start: int, end: int, step: int = LEVEL_STEP) -> Iterator[int]:
    """Levels after `start` up to and including `end`, never more than `step` apart."""
    direction = 1 if end > start else -1
    level = start
    while level != end:
        level = level + direction * min(step, abs(end - level))
        yield level


class WizFader:
    def __init__(self, transport: Transport, lights: Iterable[Light]):
        self._transport = transport
        self._lamps = self._read([light.address for light in lights if light.address])

    def fade(self, level: int | None, interrupt: threading.Event | None) -> None:
        with open_sender() as sock:
            self._move(sock, level, interrupt or threading.Event())

    def restore(self) -> None:
        self._transport.request_many(
            {lamp.ip: ("setPilot", _restore_params(lamp.pilot)) for lamp in self._lamps}
        )

    def _read(self, ips: list[str]) -> list[_Lamp]:
        pilots = self._transport.request_many({ip: ("getPilot", {}) for ip in ips})
        settings = self._transport.request_many({ip: ("getUserConfig", {}) for ip in pilots})
        lamps = []
        for ip, reply in pilots.items():
            pilot = reply.get("result")
            if not isinstance(pilot, dict):
                continue
            user = settings.get(ip, {}).get("result", {})
            fades = [user.get("fadeIn", 0), user.get("fadeOut", 0)]
            lamp = _Lamp(ip, pilot, fades=min(fades) > 0, fade_seconds=max(fades) / 1000)
            lamp.level = lamp.own_level
            lamps.append(lamp)
        return lamps

    def _move(self, sock, target: int | None, interrupt: threading.Event) -> None:
        lamps = self._lamps
        goals = [lamp.own_level if target is None else target for lamp in lamps]

        # Leaving "off": switch on at the lowest level and let the bulb fade in.
        waking = [lamp for lamp, goal in zip(lamps, goals) if lamp.level == OFF and goal != OFF]
        self._show(sock, {lamp.ip: LOWEST_LEVEL for lamp in waking})
        for lamp in waking:
            lamp.level = LOWEST_LEVEL

        paths = [
            ramp(lamp.level, max(goal, LOWEST_LEVEL)) if lamp.level != OFF else iter(())
            for lamp, goal in zip(lamps, goals)
        ]
        while not interrupt.is_set():
            frame = {}
            for lamp, path in zip(lamps, paths):
                if (level := next(path, None)) is not None:
                    lamp.level = level
                    frame[lamp.ip] = level
            if not frame:
                break
            self._show(sock, frame)
            time.sleep(FRAME_SECONDS)
        else:
            return

        # Reaching "off": the bulb's own fade covers the last bit. Without a fade, stay lit.
        sleeping = [
            lamp for lamp, goal in zip(lamps, goals)
            if goal == OFF and lamp.level != OFF and lamp.fades
        ]
        self._show(sock, {lamp.ip: OFF for lamp in sleeping})
        for lamp in sleeping:
            lamp.level = OFF
        if sleeping:
            interrupt.wait(max(lamp.fade_seconds for lamp in sleeping))

    def _show(self, sock, levels: dict[str, int]) -> None:
        self._transport.send_many(
            sock,
            {
                ip: ("setPilot", {"state": True, "dimming": level} if level else {"state": False})
                for ip, level in levels.items()
            },
        )


def _restore_params(pilot: Pilot) -> Params:
    params = to_params(pilot)
    if not pilot.get("state") and "dimming" in pilot:
        params["dimming"] = pilot["dimming"]  # remembered for the next time it is switched on
    return params
