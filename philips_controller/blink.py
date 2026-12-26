"""Points out lights with a smooth dimming pulse, then puts them back as they were."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor

from philips_controller.config import Light
from philips_controller.systems.base import Fader, LightSystem

log = logging.getLogger(__name__)

PULSES = 2


class Blinker:
    """Pulses one set of lights at a time on a background thread.

    Asking for another set, or stopping, eases the current lights back first.
    """

    def __init__(self, get_systems: Callable[[], Mapping[str, LightSystem]]):
        self._get_systems = get_systems
        self._changed = threading.Condition()
        self._request: list[Light] | None = None
        self._interrupt = threading.Event()
        self._closing = False
        self._thread: threading.Thread | None = None

    def blink(self, lights: Iterable[Light]) -> None:
        with self._changed:
            if self._closing:
                return
            self._request = list(lights)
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
            if lights:
                self._pulse(lights)

    def _pulse(self, lights: list[Light]) -> None:
        systems = self._get_systems()
        by_system: dict[str, list[Light]] = {}
        for light in lights:
            by_system.setdefault(light.system, []).append(light)
        with ThreadPoolExecutor(max_workers=len(by_system)) as pool:

            def together(action: Callable[[Fader], None]) -> None:
                """Every system does its part at the same time, and waits for the others."""
                for future in [pool.submit(action, fader) for fader in faders]:
                    try:
                        future.result()
                    except Exception:
                        log.exception("Blinking failed")

            faders: list[Fader] = []
            for future in [pool.submit(systems[n].fader, group) for n, group in by_system.items()]:
                try:
                    faders.append(future.result())
                except Exception:
                    log.exception("Could not read the lights to blink")
            try:
                for _ in range(PULSES):
                    together(lambda fader: fader.fade(0, self._interrupt))
                    together(lambda fader: fader.fade(100, self._interrupt))
                    if self._interrupt.is_set():
                        break
                if not self._interrupt.is_set():
                    together(lambda fader: fader.fade(0, self._interrupt))
                together(lambda fader: fader.fade(None, None))
            finally:
                together(lambda fader: fader.restore())
                for name in by_system:
                    systems[name].close()
