"""What the rest of the app needs from a light system, whatever its protocol."""
from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from philips_controller.config import Bridge, Light, Scene, Settings


SYSTEM_LABELS = {"wiz": "WiZ", "hue": "Hue"}


class LightSystemError(Exception):
    """A system-wide problem, such as a bridge that needs authorization. Meant for the user."""


@dataclass(frozen=True)
class Change:
    """Something to do to a light, in terms every system understands."""

    on: bool = True
    brightness: int | None = None
    kelvin: int | None = None
    scene: str | None = None  # by name: each system has its own scenes
    rhythm: bool = False


@dataclass(frozen=True)
class LightState:
    on: bool
    brightness: int | None
    text: str  # for people
    settings: Settings  # what `apply` needs to bring the light back to this state
    details: Mapping[str, str] = field(default_factory=dict)
    moving: bool = False  # its colors change by themselves, so `settings` is one moment of it


@dataclass
class FoundLight:
    """A light that answered the lookup."""

    system: str
    id: str
    room_id: str
    group_id: str | None = None
    name: str | None = None  # None if the light does not store one
    address: str = ""
    bridge_id: str | None = None
    min_brightness: int = 10
    min_temp: int | None = None
    max_temp: int | None = None
    dimmable: bool = True
    online: bool = True
    favorites: tuple[str, ...] = ()  # scene names


@dataclass
class Findings:
    """Everything one lookup found."""

    lights: list[FoundLight] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)  # of rooms and groups, by id
    scenes: list[Scene] = field(default_factory=list)
    bridges: list[Bridge] = field(default_factory=list)
    unauthorized: list[Bridge] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # for the user

    def add(self, other: Findings) -> None:
        self.lights += other.lights
        self.names |= other.names
        self.scenes += other.scenes
        self.bridges += other.bridges
        self.unauthorized += other.unauthorized
        self.notes += other.notes


class Fader(Protocol):
    """Dims a set of lights up and down for the identifying blink."""

    def fade(self, level: int | None, interrupt: threading.Event | None) -> None:
        """Go to a level smoothly: 0 is off, None is each light's own level."""

    def restore(self) -> None:
        """Put the lights back exactly as they were."""


class LightSystem(Protocol):
    def read(self, lights: Iterable[Light]) -> dict[str, LightState]:
        """State by light id. Lights that do not answer are left out."""

    def translate(self, light: Light, change: Change) -> Settings | None:
        """This system's settings for a change, or None if the light cannot do it."""

    def apply(self, settings: Mapping[str, Settings]) -> dict[str, str | None]:
        """Send settings by light id. Returns an error (or None) for each light reached."""

    def describe(self, settings: Settings) -> str:
        """Settings in words."""

    def fader(self, lights: Iterable[Light]) -> Fader:
        """Prepare a blink, remembering the current state."""

    def close(self) -> None:
        """Let go of any open connection."""
