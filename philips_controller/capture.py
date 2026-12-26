"""Turns what the lights are doing right now into a quick action."""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from philips_controller.commands import RESERVED, SceneByName, parse_command
from philips_controller.config import Config, Light, QuickAction, Settings, Step
from philips_controller.controller import Controller
from philips_controller.systems.base import SYSTEM_LABELS, LightSystem
from philips_controller.text import normalize


class CaptureError(Exception):
    """The capture is not possible. The message is meant for the user."""


MOVING_COLORS = (
    "The colors of these lights are moving, so only the ones they have right now are saved: {}."
)


def capture(
    controller: Controller, name: str, lights: Iterable[Light]
) -> tuple[QuickAction, str]:
    """Read the lights and build the action. Nothing is saved.

    Also returns a note for the user, or an empty text.
    """
    name = check_name(controller.config, name)
    lights = list(lights)
    if not lights:
        raise CaptureError("Choose at least one group or light.")
    states, problems = controller.read(lights)
    silent = [light.name for light in lights if light.id not in states]
    if silent:
        reasons = "".join(f"\n{problem}" for problem in problems)
        raise CaptureError(f"No answer from: {', '.join(silent)}. Nothing was saved.{reasons}")
    settings = {light.id: states[light.id].settings for light in lights}
    moving = [light.name for light in lights if states[light.id].moving]
    note = MOVING_COLORS.format(", ".join(moving)) if moving else ""
    return QuickAction(name, build_steps(controller.config, settings)), note


def check_name(config: Config, name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise CaptureError("Type a name first.")
    command = parse_command(name)
    # Scene names are fine: a captured "Focus" is a personal version of the scene.
    is_command = command is not None and not isinstance(command, SceneByName)
    if is_command or normalize(name).split(" ")[0] in RESERVED:
        raise CaptureError(f'"{name}" is a command. Choose another name.')
    for item in (*config.rooms, *config.groups, *config.lights):
        if normalize(item.name) == normalize(name):
            raise CaptureError(f'"{item.name}" is already the name of a room, group or light.')
    return name


def build_steps(config: Config, settings: Mapping[str, Settings]) -> list[Step]:
    """Describe the lights with as few steps as possible: all, then rooms, groups, lights."""
    remaining = dict(settings)
    steps = []
    targets = [("all", None)]
    targets += [("room", room.id) for room in config.rooms]
    targets += [("group", group.id) for group in config.groups]
    targets += [("light", light.id) for light in config.lights]
    for target, target_id in targets:
        lights = config.lights_in(target, target_id)
        if not lights or any(light.id not in remaining for light in lights):
            continue
        by_system = {light.system: remaining[light.id] for light in lights}
        if all(remaining[light.id] == by_system[light.system] for light in lights):
            steps.append(Step(target, target_id, by_system))
            for light in lights:
                del remaining[light.id]
    return steps


def extend(
    controller: Controller, existing: QuickAction, captured: QuickAction
) -> tuple[QuickAction, QuickAction] | None:
    """Add the captured lights that the existing action does not change yet, for example the
    Hue half of an action made for WiZ. What it already does stays the same.

    Returns the added part and the complete action, or None if there is nothing to add.
    """
    current, _ = controller.resolve(existing)
    added = {
        light_id: settings for light_id, settings in controller.resolve(captured)[0].items()
        if light_id not in current
    }
    if not added:
        return None
    part = build_steps(controller.config, added)
    if any(step.scene is not None for step in existing.steps):
        steps = [*part, *existing.steps]  # later steps win, and scenes stay as scenes
    else:
        steps = build_steps(controller.config, {**current, **added})
    return QuickAction(existing.name, part), QuickAction(existing.name, steps)


def rename_action(config: Config, action: QuickAction, name: str) -> None:
    name = check_name(config, name)
    for other in config.quick_actions:
        if other is not action and normalize(other.name) == normalize(name):
            raise CaptureError(f'There is already a quick action called "{other.name}".')
    action.name = name


def save_action(config: Config, action: QuickAction) -> None:
    """Add the action to the config, replacing one with the same name in place."""
    for index, existing in enumerate(config.quick_actions):
        if normalize(existing.name) == normalize(action.name):
            config.quick_actions[index] = action
            return
    config.quick_actions.append(action)


def summarize(
    config: Config, action: QuickAction, systems: Mapping[str, LightSystem]
) -> list[str]:
    names = {item.id: item.name for item in (*config.rooms, *config.groups, *config.lights)}

    def words(step: Step) -> str:
        if step.scene is not None:
            return f"scene {step.scene}"
        texts = {name: systems[name].describe(s) for name, s in step.settings.items()}
        present = {light.system for light in config.lights_in(step.target, step.target_id)}
        if len(set(texts.values())) == 1 and present <= texts.keys():
            return next(iter(texts.values()))
        return ", ".join(f"{SYSTEM_LABELS[name]} {text}" for name, text in texts.items())

    return [f"{names.get(step.target_id, 'All lights')}: {words(step)}" for step in action.steps]
