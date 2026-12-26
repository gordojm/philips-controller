"""Points out lights with a smooth dimming pulse, then puts them back as they were."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from philips_controller.config import Light
from philips_controller.pilot import Pilot, to_params
from philips_controller.protocol import Params, Transport, open_sender

log = logging.getLogger(__name__)

PULSES = 2
LEVEL_STEP = 5  # largest brightness change between two frames
FRAME_SECONDS = 0.05
# Bulbs take levels below the 10% they advertise. Any that refuse just hold their last level.
LOWEST_LEVEL = 1
OFF = 0


@dataclass
class _Lamp:
    light: Light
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


class Blinker:
    """Pulses one set of lights at a time on a background thread.

    Asking for another set, or stopping, eases the current lights back first.
    """

    def __init__(self, transport: Transport):
        self._transport = transport
        self._changed = threading.Condition()
        self._request: list[Light] | None = None
        self._interrupt = threading.Event()
        self._closing = False
        self._thread: threading.Thread | None = None

    def blink(self, lights: Iterable[Light]) -> None:
        with self._changed:
            if self._closing:
                return
            self._request = [light for light in lights if light.ip]
            self._interrupt.set()
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name="blinker")
                self._thread.start()
            self._changed.notify()

    def close(self) -> None:
        """Stop and wait until the lights are back to normal."""
        with self._changed:
            self._closing = True
            self._request = None
            self._interrupt.set()
            self._changed.notify()
        if self._thread:
            self._thread.join()

    def _work(self) -> None:
        while True:
            with self._changed:
                self._changed.wait_for(lambda: self._request is not None or self._closing)
                if self._closing:
                    return
                lights, self._request = self._request, None
                self._interrupt.clear()
            try:
                self._pulse(lights)
            except Exception:
                log.exception("Blinking failed")

    def _pulse(self, lights: list[Light]) -> None:
        lamps = self._read(lights)
        if not lamps:
            return
        with open_sender() as sock:
            try:
                for _ in range(PULSES):
                    self._move(sock, lamps, OFF)
                    self._move(sock, lamps, 100)
                    if self._interrupt.is_set():
                        break
                if not self._interrupt.is_set():
                    self._move(sock, lamps, OFF)
                self._move(sock, lamps, None, interruptible=False)
            finally:
                self._restore(lamps)

    def _read(self, lights: list[Light]) -> list[_Lamp]:
        pilots = self._transport.request_many({light.ip: ("getPilot", {}) for light in lights})
        settings = self._transport.request_many({ip: ("getUserConfig", {}) for ip in pilots})
        lamps = []
        for light in lights:
            pilot = pilots.get(light.ip, {}).get("result")
            if not isinstance(pilot, dict):
                continue
            user = settings.get(light.ip, {}).get("result", {})
            fades = [user.get("fadeIn", 0), user.get("fadeOut", 0)]
            lamp = _Lamp(light, pilot, fades=min(fades) > 0, fade_seconds=max(fades) / 1000)
            lamp.level = lamp.own_level
            lamps.append(lamp)
        return lamps

    def _move(self, sock, lamps: list[_Lamp], target: int | None, interruptible=True) -> None:
        """Take every lamp to `target` (None = its own level) frame by frame."""
        goals = [lamp.own_level if target is None else target for lamp in lamps]

        # Leaving "off": switch on at the lowest level and let the bulb fade in.
        waking = [lamp for lamp, goal in zip(lamps, goals) if lamp.level == OFF and goal != OFF]
        self._show(sock, {lamp.light.ip: LOWEST_LEVEL for lamp in waking})
        for lamp in waking:
            lamp.level = LOWEST_LEVEL

        paths = [
            ramp(lamp.level, max(goal, LOWEST_LEVEL)) if lamp.level != OFF else iter(())
            for lamp, goal in zip(lamps, goals)
        ]
        while not (interruptible and self._interrupt.is_set()):
            frame = {}
            for lamp, path in zip(lamps, paths):
                if (level := next(path, None)) is not None:
                    lamp.level = level
                    frame[lamp.light.ip] = level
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
        self._show(sock, {lamp.light.ip: OFF for lamp in sleeping})
        for lamp in sleeping:
            lamp.level = OFF
        if sleeping:
            self._pause(max(lamp.fade_seconds for lamp in sleeping), interruptible)

    def _show(self, sock, levels: dict[str, int]) -> None:
        self._transport.send_many(
            sock,
            {
                ip: ("setPilot", {"state": True, "dimming": level} if level else {"state": False})
                for ip, level in levels.items()
            },
        )

    def _pause(self, seconds: float, interruptible: bool) -> None:
        if interruptible:
            self._interrupt.wait(seconds)
        else:
            time.sleep(seconds)

    def _restore(self, lamps: list[_Lamp]) -> None:
        self._transport.request_many(
            {lamp.light.ip: ("setPilot", _restore_params(lamp.pilot)) for lamp in lamps}
        )


def _restore_params(pilot: Pilot) -> Params:
    params = to_params(pilot)
    if not pilot.get("state") and "dimming" in pilot:
        params["dimming"] = pilot["dimming"]  # remembered for the next time it is switched on
    return params
