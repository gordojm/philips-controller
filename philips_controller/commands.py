"""Commands that change a light. Each one turns into a Change any system can translate."""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import ClassVar, Protocol

from philips_controller.systems.base import Change, LightState
from philips_controller.systems.wiz.scenes import scene_id
from philips_controller.text import normalize

STEP = 10


class Command(Protocol):
    needs_state: ClassVar[bool]

    def change(self, state: LightState | None, any_on: bool) -> Change | None:
        """What to do to a light in this state, or None if there is nothing to change."""


@dataclass(frozen=True)
class Power:
    on: bool
    needs_state: ClassVar[bool] = False

    def change(self, state, any_on):
        return Change(on=self.on)


@dataclass(frozen=True)
class Rhythm:
    needs_state: ClassVar[bool] = False

    def change(self, state, any_on):
        return Change(rhythm=True)


@dataclass(frozen=True)
class Toggle:
    """Turns everything off if any light is on, so a group never ends up mixed."""

    needs_state: ClassVar[bool] = True

    def change(self, state, any_on):
        return Change(on=not any_on)


@dataclass(frozen=True)
class Brightness:
    level: int
    needs_state: ClassVar[bool] = False

    def change(self, state, any_on):
        return Change(brightness=self.level) if self.level else Change(on=False)


@dataclass(frozen=True)
class BrightnessStep:
    delta: int
    needs_state: ClassVar[bool] = True

    def change(self, state, any_on):
        if not state.on:
            return Change(brightness=1) if self.delta > 0 else None  # its lowest level
        level = (50 if state.brightness is None else state.brightness) + self.delta
        return Change(brightness=max(1, min(100, level)))


@dataclass(frozen=True)
class Temperature:
    kelvin: int
    needs_state: ClassVar[bool] = False

    def change(self, state, any_on):
        return Change(kelvin=self.kelvin)


@dataclass(frozen=True)
class SceneByName:
    name: str
    needs_state: ClassVar[bool] = False

    def change(self, state, any_on):
        return Change(scene=self.name)


_FIXED: dict[str, Command] = {
    "on": Power(True),
    "off": Power(False),
    "rhythm": Rhythm(),
    "toggle": Toggle(),
    "+": BrightnessStep(STEP),
    "-": BrightnessStep(-STEP),
}

# Words the command line uses for something other than changing a light.
RESERVED = {
    "all", "status", "info", "help", "sync", "rename", "capture", "run", "actions", "delete",
    "manage", "menu", "tray", "startup", "bridge", "scene",
}


def parse_command(text: str, scenes: Iterable[str] = ()) -> Command | None:
    """`scenes` are the names of the user's own scenes, besides the ones built into WiZ."""
    text = normalize(text)
    if text in _FIXED:
        return _FIXED[text]
    if match := re.fullmatch(r"(\d+)%?", text):
        return Brightness(min(100, int(match[1])))
    if match := re.fullmatch(r"(\d+)k", text):
        return Temperature(int(match[1]))
    if scene_id(text) is not None or text in map(normalize, scenes):
        return SceneByName(text)
    return None


def is_reserved(name: str) -> bool:
    """True if the name could not be told apart from a command."""
    first_word = normalize(name).split(" ")[0]
    return first_word in RESERVED or parse_command(name) is not None
