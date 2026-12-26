"""Runs commands on the user's lights, whatever system they belong to."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TypeVar

from philips_controller.commands import Command
from philips_controller.config import Config, Light, QuickAction, Scene, Settings
from philips_controller.systems.base import Change, LightState, LightSystem, LightSystemError
from philips_controller.text import normalize

T = TypeVar("T")


@dataclass(frozen=True)
class Outcome:
    """What happened with one light."""

    light: Light
    reached: bool = True
    supported: bool = True
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.reached and self.supported and self.error is None


class Controller:
    def __init__(self, config: Config, systems: Mapping[str, LightSystem]):
        self.config = config
        self.systems = systems

    def __enter__(self) -> Controller:
        return self

    def __exit__(self, *_error: object) -> None:
        for system in self.systems.values():
            system.close()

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

    def read(self, lights: Iterable[Light]) -> tuple[dict[str, LightState], list[str]]:
        """Current state by light id, without the ones that do not answer, and any problems."""
        by_system: dict[str, list[Light]] = {}
        for light in lights:
            by_system.setdefault(light.system, []).append(light)
        results = self._in_parallel(
            {name: lambda s, group=group: s.read(group) for name, group in by_system.items()}
        )
        states: dict[str, LightState] = {}
        problems = []
        for result in results.values():
            if isinstance(result, LightSystemError):
                problems.append(str(result))
            else:
                states |= result
        return states, problems

    def run(self, command: Command, lights: Iterable[Light]) -> list[Outcome]:
        lights = list(lights)
        states = self.read(lights)[0] if command.needs_state else {}
        any_on = any(state.on for state in states.values())
        outcomes: dict[str, Outcome] = {}
        settings: dict[str, Settings] = {}
        for light in lights:
            if command.needs_state and light.id not in states:
                outcomes[light.id] = Outcome(light, reached=False)
                continue
            change = command.change(states.get(light.id), any_on)
            if change is None:
                outcomes[light.id] = Outcome(light)
            elif (translated := self.systems[light.system].translate(light, change)) is None:
                outcomes[light.id] = Outcome(light, supported=False)
            else:
                settings[light.id] = translated
        outcomes |= {outcome.light.id: outcome for outcome in self.apply(settings)}
        return [outcomes[light.id] for light in lights]

    def run_action(self, action: QuickAction) -> list[Outcome]:
        settings, skipped = self.resolve(action)
        return [*self.apply(settings), *(Outcome(light, supported=False) for light in skipped)]

    def resolve(self, action: QuickAction) -> tuple[dict[str, Settings], list[Light]]:
        """What the action does to each light, by id, and the lights that cannot do their part."""
        settings: dict[str, Settings] = {}
        unsupported: dict[str, Light] = {}
        for step in action.steps:
            for light in self.config.lights_in(step.target, step.target_id):
                if step.scene is not None:
                    chosen = self.systems[light.system].translate(light, Change(scene=step.scene))
                else:
                    chosen = step.settings.get(light.system)
                if chosen is None:
                    unsupported[light.id] = light
                else:
                    settings[light.id] = chosen
        return settings, [light for i, light in unsupported.items() if i not in settings]

    def run_scene(self, scene: Scene) -> list[Outcome]:
        """Show a Hue scene on all its lights."""
        return self.apply({light_id: {"scene": scene.id} for light_id in scene.light_ids})

    def apply(self, settings: Mapping[str, Settings]) -> list[Outcome]:
        lights = {light.id: light for light in self.config.lights if light.id in settings}
        by_system: dict[str, dict[str, Settings]] = {}
        for light in lights.values():
            by_system.setdefault(light.system, {})[light.id] = settings[light.id]
        results = self._in_parallel(
            {name: lambda s, chosen=chosen: s.apply(chosen) for name, chosen in by_system.items()}
        )
        outcomes = []
        for name, chosen in by_system.items():
            result = results[name]
            for light_id in chosen:
                if isinstance(result, LightSystemError):
                    outcomes.append(Outcome(lights[light_id], error=str(result)))
                elif light_id in result:
                    outcomes.append(Outcome(lights[light_id], error=result[light_id]))
                else:
                    outcomes.append(Outcome(lights[light_id], reached=False))
        return outcomes

    def _in_parallel(
        self, work: Mapping[str, Callable[[LightSystem], T]]
    ) -> dict[str, T | LightSystemError]:
        """Run once per system at the same time, so a slow one does not hold up the others."""

        def attempt(name: str) -> T | LightSystemError:
            try:
                return work[name](self.systems[name])
            except LightSystemError as error:
                return error

        if len(work) < 2:
            return {name: attempt(name) for name in work}
        with ThreadPoolExecutor(max_workers=len(work)) as pool:
            return dict(zip(work, pool.map(attempt, work)))
