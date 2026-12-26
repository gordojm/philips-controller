"""Turns what the lights are doing right now into a quick action."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from philips_controller.commands import RESERVED, Scene, parse_command
from philips_controller.config import Config, Light, QuickAction, Step
from philips_controller.controller import Controller
from philips_controller.pilot import Pilot, describe, to_params
from philips_controller.text import normalize


class CaptureError(Exception):
    """The capture is not possible. The message is meant for the user."""


def capture(controller: Controller, name: str, lights: Iterable[Light]) -> QuickAction:
    """Read the lights and build the action. Nothing is saved."""
    name = check_name(controller.config, name)
    lights = list(lights)
    if not lights:
        raise CaptureError("Choose at least one group or light.")
    pilots = controller.read(lights)
    silent = [light.name for light in lights if not pilots[light.mac]]
    if silent:
        raise CaptureError(f"No answer from: {', '.join(silent)}. Nothing was saved.")
    states = {light.mac: to_params(pilots[light.mac]) for light in lights}
    return QuickAction(name, build_steps(controller.config, states))


def check_name(config: Config, name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise CaptureError("Type a name first.")
    command = parse_command(name)
    # Scene names are fine: a captured "Focus" is a personal version of the scene.
    is_command = command is not None and not isinstance(command, Scene)
    if is_command or normalize(name).split(" ")[0] in RESERVED:
        raise CaptureError(f'"{name}" is a command. Choose another name.')
    for item in (*config.rooms, *config.groups, *config.lights):
        if normalize(item.name) == normalize(name):
            raise CaptureError(f'"{item.name}" is already the name of a room, group or light.')
    return name


def build_steps(config: Config, states: Mapping[str, dict[str, Any]]) -> list[Step]:
    """Describe the states with as few steps as possible: all, then rooms, groups, lights."""
    remaining = dict(states)
    steps = []
    targets = [("all", None)]
    targets += [("room", room.id) for room in config.rooms]
    targets += [("group", group.id) for group in config.groups]
    targets += [("light", light.mac) for light in config.lights]
    for target, target_id in targets:
        macs = [light.mac for light in config.lights_in(target, target_id)]
        if not macs or any(mac not in remaining for mac in macs):
            continue
        params = remaining[macs[0]]
        if all(remaining[mac] == params for mac in macs):
            steps.append(Step(target, params, target_id))
            for mac in macs:
                del remaining[mac]
    return steps


def save_action(config: Config, action: QuickAction) -> None:
    """Add the action to the config, replacing one with the same name in place."""
    for index, existing in enumerate(config.quick_actions):
        if normalize(existing.name) == normalize(action.name):
            config.quick_actions[index] = action
            return
    config.quick_actions.append(action)


def summarize(config: Config, action: QuickAction) -> list[str]:
    names = {item.id: item.name for item in (*config.rooms, *config.groups)}
    names |= {light.mac: light.name for light in config.lights}
    return [
        f"{names.get(step.target_id, 'All lights')}: {_describe_params(step.params)}"
        for step in action.steps
    ]


def _describe_params(params: Pilot) -> str:
    return "rhythm" if params == {"state": True} else describe(params)
