"""Commands that change a light. Each one turns into `setPilot` params.

Rhythm rule: {"state": true} on its own makes a bulb resume its circadian rhythm;
`temp` and `sceneId` interrupt it, `dimming` does not.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol

from philips_controller.config import Light
from philips_controller.pilot import Pilot
from philips_controller.scenes import scene_id
from philips_controller.text import normalize

STEP = 10


class Command(Protocol):
    needs_state: ClassVar[bool]

    def params(self, light: Light, pilot: Pilot, any_on: bool) -> dict[str, Any] | None:
        """Params for this light, or None if there is nothing to change."""


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


@dataclass(frozen=True)
class Power:
    on: bool
    needs_state: ClassVar[bool] = False

    def params(self, light, pilot, any_on):
        return {"state": self.on}


@dataclass(frozen=True)
class Toggle:
    """Turns everything off if any light is on, so a group never ends up mixed."""

    needs_state: ClassVar[bool] = True

    def params(self, light, pilot, any_on):
        return {"state": not any_on}


@dataclass(frozen=True)
class Brightness:
    level: int
    needs_state: ClassVar[bool] = False

    def params(self, light, pilot, any_on):
        if self.level == 0:
            return {"state": False}
        return {"state": True, "dimming": _clamp(self.level, light.min_dimming, 100)}


@dataclass(frozen=True)
class BrightnessStep:
    delta: int
    needs_state: ClassVar[bool] = True

    def params(self, light, pilot, any_on):
        if not pilot.get("state"):
            return {"state": True, "dimming": light.min_dimming} if self.delta > 0 else None
        level = pilot.get("dimming", 50) + self.delta
        return {"state": True, "dimming": _clamp(level, light.min_dimming, 100)}


@dataclass(frozen=True)
class Temperature:
    kelvin: int
    needs_state: ClassVar[bool] = False

    def params(self, light, pilot, any_on):
        return {"state": True, "temp": _clamp(self.kelvin, light.min_temp, light.max_temp)}


@dataclass(frozen=True)
class Scene:
    scene_id: int
    needs_state: ClassVar[bool] = False

    def params(self, light, pilot, any_on):
        return {"state": True, "sceneId": self.scene_id}


_FIXED: dict[str, Command] = {
    "on": Power(True),
    "off": Power(False),
    "rhythm": Power(True),
    "toggle": Toggle(),
    "+": BrightnessStep(STEP),
    "-": BrightnessStep(-STEP),
}

# Words the command line uses for something other than changing a light.
RESERVED = {
    "all", "status", "info", "help", "sync", "rename", "capture", "run", "actions", "delete",
    "menu", "tray", "startup",
}


def parse_command(text: str) -> Command | None:
    text = normalize(text)
    if text in _FIXED:
        return _FIXED[text]
    if match := re.fullmatch(r"(\d+)%?", text):
        return Brightness(min(100, int(match[1])))
    if match := re.fullmatch(r"(\d+)k", text):
        return Temperature(int(match[1]))
    if (scene := scene_id(text)) is not None:
        return Scene(scene)
    return None


def is_reserved(name: str) -> bool:
    """True if the name could not be told apart from a command."""
    first_word = normalize(name).split(" ")[0]
    return first_word in RESERVED or parse_command(name) is not None
