"""Working with a bulb's state ("pilot" in the WiZ API)."""
from __future__ import annotations

from typing import Any

from philips_controller.systems.wiz.scenes import SCENES

Pilot = dict[str, Any]
COLOR_FIELDS = ("r", "g", "b", "c", "w")


def follows_rhythm(pilot: Pilot) -> bool:
    return "schdPsetId" in pilot


def to_params(pilot: Pilot) -> dict[str, Any]:
    """The `setPilot` params that bring a bulb back to this state."""
    if not pilot.get("state"):
        return {"state": False}
    if follows_rhythm(pilot):
        return {"state": True}  # with nothing else, the bulb resumes its rhythm
    params: dict[str, Any] = {"state": True}
    if pilot.get("sceneId"):
        fields = ("sceneId", "speed", "dimming")  # temp is derived from the scene
    elif "temp" in pilot:
        fields = ("temp", "dimming")
    else:
        fields = (*COLOR_FIELDS, "dimming")
    params.update({name: pilot[name] for name in fields if name in pilot})
    return params


def describe(pilot: Pilot) -> str:
    if not pilot.get("state"):
        return "off"
    parts = ["on"]
    if "dimming" in pilot:
        parts.append(f"{pilot['dimming']}%")
    if scene := pilot.get("sceneId"):
        parts.append(SCENES.get(scene, f"scene {scene}"))
    elif "temp" in pilot:
        parts.append(f"{pilot['temp']}K")
    elif "r" in pilot:
        parts.append(f"rgb({pilot['r']}, {pilot['g']}, {pilot['b']})")
    if follows_rhythm(pilot):
        parts.append("(rhythm)")
    return " ".join(parts)
