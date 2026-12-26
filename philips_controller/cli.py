"""Command line: `lights [room, group or light] COMMAND`."""
from __future__ import annotations

import sys
import threading
from collections.abc import Callable, Sequence

from philips_controller import context_menu, migration, startup, windows
from philips_controller.capture import (
    CaptureError, capture, check_name, extend, save_action, summarize,
)
from philips_controller.commands import parse_command
from philips_controller.config import (
    Bridge, Config, ConfigError, ConfigMissing, ConfigStore, Light, QuickAction,
)
from philips_controller.controller import Controller, Outcome
from philips_controller.network import Network
from philips_controller.systems.base import SYSTEM_LABELS, LightState, LightSystemError
from philips_controller.sync import SyncError, SyncSession
from philips_controller.text import normalize

USAGE = """\
Usage: lights [NAME] COMMAND

NAME is a room, group or light. Without it, the command applies to all lights.

Commands:
  (nothing), status    show what each light is doing
  info                 the same, with more detail
  on, off, toggle      switch lights on or off
  50                   brightness in % (0 switches off)
  +, -                 brightness up or down by 10
  3000k                color temperature
  focus, daylight...   any WiZ or Hue scene, by name (only changes lights that have it)
  rhythm               go back to the rhythm set in the WiZ app
  QUICK ACTION         run one of your quick actions, by name

Quick actions:
  lights actions          list them
  lights capture          save what the lights are doing now, choosing which ones
  lights capture NAME     the same for all lights, without a window
  lights delete NAME      delete one
  lights manage           rename or delete them in a window

Setup:
  lights sync             look up lights, name them and organize groups
  lights rename OLD NEW   rename a room, group or light
  lights bridge connect   connect a Hue Bridge (add its address if it is not found)
  lights bridge           list connected Hue Bridges (or: disconnect [NAME])
  lights menu install     add the menu to the desktop right-click menu (or: uninstall)
  lights tray             show the tray icon
  lights startup on       show the tray icon when Windows starts (or: off)
"""

OK, FAILED, USAGE_ERROR, CANCELLED = 0, 1, 2, 3
NO_ANSWER = "no answer (no power, or not on this network)"


class UsageError(Exception):
    """The command line makes no sense. The message is meant for the user."""


EXPECTED_ERRORS = (
    UsageError, ConfigError, SyncError, CaptureError, LightSystemError, FileNotFoundError,
)


class App:
    def __init__(
        self,
        store: ConfigStore,
        network: Network,
        output: Callable[[str], object] = print,
        windowed: bool = False,
    ):
        self.store = store
        self.network = network
        self._print = output
        self._windowed = windowed

    def run(self, args: Sequence[str]) -> int:
        first, rest = (args[0].lower(), args[1:]) if args else ("", [])
        if first in ("help", "-h", "--help", "/?"):
            self._print(USAGE)
            return OK
        if first == "sync":
            return OK if self.sync() else CANCELLED
        if first == "tray":
            return self._tray()
        if first == "bridge" and rest[:1] == ["connect"]:
            return self._connect_bridge(rest[1:])
        if first == "startup":
            return self._startup(rest)
        if first == "menu" and rest == ["uninstall"]:
            context_menu.uninstall()
            self._print("Removed from the desktop right-click menu.")
            return OK
        config = self._load_or_sync()
        if config is None:
            return CANCELLED
        setup_commands = {
            "rename": self._rename,
            "menu": self._menu,
            "actions": self._actions,
            "capture": self._capture,
            "delete": self._delete,
            "manage": self._manage,
            "bridge": self._bridge,
            "run": self._run_action,
            "scene": self._run_scene,
        }
        if first in setup_commands:
            return setup_commands[first](config, rest)
        with self._controller(config) as controller:
            return self._control(controller, args)

    def _controller(self, config: Config) -> Controller:
        return Controller(config, self.network.systems(config, self.store))

    def sync(self, bridges: Sequence[Bridge] = ()) -> Config | None:
        from philips_controller.sync_window import sync  # tkinter is slow to import

        is_first = not self.store.path.exists()
        config = sync(self.store, self.network, bridges)
        self._print(f"Saved to {self.store.path}" if config else "Nothing was saved.")
        if config and is_first:
            self._offer_extras(config)
        return config

    def _offer_extras(self, config: Config) -> None:
        if not context_menu.is_installed() and windows.ask(
            "Your lights are ready.\n\nAdd Philips Controller to the desktop right-click menu?"
        ):
            context_menu.install(config)
        if not startup.is_enabled() and windows.ask(
            "Open Philips Controller in the tray every time Windows starts?"
        ):
            startup.enable()
            windows.launch(("tray",))

    def _load_or_sync(self) -> Config | None:
        try:
            return self.store.load()
        except ConfigMissing:
            self._print("No lights set up yet. Looking for them...")
            return self.sync()

    # -- bridges ------------------------------------------------------------------

    def _connect_bridge(self, args: Sequence[str]) -> int:
        if args:
            found = [bridge for a in args[:1] if (bridge := self.network.identify_bridge(a))]
        else:
            self._print("Looking for Hue Bridges...")
            found = self.network.find_bridges()
        if not found:
            self._print("No Hue Bridge answered. Try: lights bridge connect ADDRESS")
            return FAILED
        for bridge in found:
            self._print(f"Press the round button on {bridge.name} ({bridge.address}).")
            self._print("Waiting up to a minute. Ctrl+C cancels.")
            cancelled = threading.Event()
            try:
                connected = self.network.authorize(bridge, cancelled)
            except KeyboardInterrupt:
                self._print("Cancelled.")
                return CANCELLED
            if not connected:
                self._print("The button was not pressed in time.")
                return FAILED
            self._print("Connected. Opening the sync window to add its lights...")
        return OK if self.sync(found) else CANCELLED

    def _bridge(self, config: Config, args: Sequence[str]) -> int:
        if not args or list(args) == ["list"]:
            for bridge in config.bridges:
                count = sum(light.bridge_id == bridge.id for light in config.lights)
                self._print(f"{bridge.name} ({bridge.address}): {count} lights")
            if not config.bridges:
                self._print("No Hue Bridge connected. To add one: lights bridge connect")
            return OK
        if args[0] != "disconnect":
            raise UsageError("Use: lights bridge connect [ADDRESS], list or disconnect [NAME]")
        name = normalize(" ".join(args[1:]))
        chosen = [b for b in config.bridges if not name or name in (normalize(b.name), b.address)]
        if len(chosen) != 1:
            raise UsageError("Say which bridge, by name or address. To see them: lights bridge")
        question = f"Remove {chosen[0].name} and its lights from this app? [y/N] "
        if input(question).strip().lower() != "y":
            self._print("Nothing was changed.")
            return CANCELLED
        session = SyncSession(config)
        session.remove_bridge(session.config.bridge(chosen[0].id))
        self.store.save(session.finish())
        self.network.forget_bridge(chosen[0].id)
        self._print("Disconnected. The Hue app is not affected.")
        return OK

    def _rename(self, config: Config, names: Sequence[str]) -> int:
        if len(names) != 2:
            raise UsageError('Use: lights rename "OLD NAME" "NEW NAME"')
        session = SyncSession(config)
        item = session.find(names[0])
        if item is None:
            raise UsageError(f'Nothing is called "{names[0]}".')
        session.rename(item, names[1])
        self.store.save(session.finish())
        self._print(f"{names[0]} -> {item.name}")
        return OK

    def _menu(self, config: Config, args: Sequence[str]) -> int:
        if list(args) != ["install"]:
            raise UsageError("Use: lights menu install, or lights menu uninstall")
        context_menu.install(config)
        self._print("Added. Right-click the desktop to see it.")
        return OK

    def _startup(self, args: Sequence[str]) -> int:
        if list(args) == ["on"]:
            startup.enable()
        elif list(args) == ["off"]:
            startup.disable()
        elif args:
            raise UsageError("Use: lights startup on, or lights startup off")
        self._print(f"Open on startup: {'on' if startup.is_enabled() else 'off'}")
        return OK

    def _tray(self) -> int:
        if not self._windowed:  # started from a console: do not tie it up
            windows.launch(("tray",))
            self._print("Philips Controller is in the tray, next to the clock.")
            return OK
        from philips_controller.tray import SingleInstance, Tray

        instance = SingleInstance()
        if instance.acquired:
            Tray(self.store, lambda args: run_for_window(args, self.store, self.network)).run()
        instance.release()
        return OK

    def _actions(self, config: Config, _args: Sequence[str]) -> int:
        systems = self._controller(config).systems
        for action in config.quick_actions:
            self._print(action.name)
            for line in summarize(config, action, systems):
                self._print(f"  {line}")
        return OK

    def _capture(self, config: Config, args: Sequence[str]) -> int:
        if not args:
            from philips_controller.capture_window import CaptureWindow

            return OK if CaptureWindow(self.store, self.network).show() else CANCELLED
        with self._controller(config) as controller:
            return self._capture_now(controller, " ".join(args))

    def _capture_now(self, controller: Controller, name: str) -> int:
        config = controller.config
        name = check_name(config, name)
        action, note = capture(controller, name, config.lights)
        if existing := controller.find_action(name):
            chosen = self._add_or_replace(controller, existing, action)
            if chosen is None:
                self._print("Nothing was saved.")
                return CANCELLED
            action = chosen
        save_action(config, action)
        self.store.save(config)
        self._print(f'Saved "{action.name}":')
        for line in summarize(config, action, controller.systems):
            self._print(f"  {line}")
        if note:
            self._print(note)
        return OK

    def _add_or_replace(
        self, controller: Controller, existing: QuickAction, captured: QuickAction
    ) -> QuickAction | None:
        extended = extend(controller, existing, captured)
        if extended is None:
            answer = input(f'Replace "{existing.name}"? [y/N] ').strip().lower()
            return captured if answer == "y" else None
        part, complete = extended
        self._print(f'"{existing.name}" already exists. It can stay as it is and also do this:')
        for line in summarize(controller.config, part, controller.systems):
            self._print(f"  {line}")
        answer = input("[a]dd this, [r]eplace everything, or cancel? ").strip().lower()
        return {"a": complete, "add": complete, "r": captured, "replace": captured}.get(answer)

    def _delete(self, config: Config, args: Sequence[str]) -> int:
        action = self._find_action(config, args)
        config.quick_actions.remove(action)
        self.store.save(config)
        self._print(f'Deleted "{action.name}".')
        return OK

    def _manage(self, _config: Config, _args: Sequence[str]) -> int:
        from philips_controller.actions_window import ActionsWindow

        ActionsWindow(self.store, self.network).show()
        return OK

    def _run_action(self, config: Config, args: Sequence[str]) -> int:
        action = self._find_action(config, args)
        with self._controller(config) as controller:
            return self._report(controller.run_action(action))

    def _run_scene(self, config: Config, args: Sequence[str]) -> int:
        """Used by the menus: the id tells apart scenes with the same name in several rooms."""
        scene = next((s for s in config.scenes if [s.id] == list(args)), None)
        if scene is None:
            raise UsageError('That Hue scene is gone. Open "Sync lights..." to update the list.')
        with self._controller(config) as controller:
            return self._report(controller.run_scene(scene))

    def _find_action(self, config: Config, args: Sequence[str]) -> QuickAction:
        name = " ".join(args)
        action = self._controller(config).find_action(name)
        if action is None:
            raise UsageError(f'There is no quick action called "{name}".')
        return action

    def _control(self, controller: Controller, args: Sequence[str]) -> int:
        # Names can contain spaces, so try the longest name first.
        for split in range(len(args), -1, -1):
            lights = controller.find_target(" ".join(args[:split]))
            if lights is None:
                continue
            rest = " ".join(args[split:])
            if rest.lower() in ("", "status"):
                return self._status(controller, lights)
            if rest.lower() == "info":
                return self._info(controller, lights)
            if split == 0 and (action := controller.find_action(rest)):
                return self._report(controller.run_action(action))
            if command := parse_command(rest, (scene.name for scene in controller.config.scenes)):
                return self._report(controller.run(command, lights))
        raise UsageError(f'I don\'t understand "{" ".join(args)}".')

    def _status(self, controller: Controller, lights: list[Light]) -> int:
        states, problems = controller.read(lights)
        width = max((len(light.name) for light in lights), default=0)
        chosen = {light.id for light in lights}
        for room in controller.config.rooms:
            sections = [
                (group.name, controller.config.lights_in("group", group.id))
                for group in controller.config.groups_in_room(room.id)
            ]
            sections.append(("no group", controller.config.single_lights(room.id)))
            for title, members in sections:
                members = [x for x in members if x.id in chosen and x.room_id == room.id]
                if members:
                    self._print(f"{room.name} / {title}")
                for light in members:
                    state = states.get(light.id)
                    self._print(f"  {light.name:{width}}  {state.text if state else NO_ANSWER}")
        return self._finish_reading(states, problems)

    def _info(self, controller: Controller, lights: list[Light]) -> int:
        states, problems = controller.read(lights)
        for light in lights:
            self._print(f"{light.name} ({SYSTEM_LABELS[light.system]})")
            state = states.get(light.id)
            if not state:
                self._print(f"  {NO_ANSWER}")
                continue
            details = {"state": state.text, **state.details}
            if light.min_temp:
                details["range"] = f"{light.min_temp}-{light.max_temp}K"
            if light.address:
                details["address"] = f"{light.address} ({light.id})"
            for name, value in details.items():
                self._print(f"  {name:9} {value}")
        return self._finish_reading(states, problems)

    def _finish_reading(self, states: dict[str, LightState], problems: list[str]) -> int:
        for problem in problems:
            self._print(problem)
        return OK if states else FAILED

    def _report(self, outcomes: list[Outcome]) -> int:
        if outcomes and not any(outcome.supported for outcome in outcomes):
            self._print("None of these lights can do that.")
            return FAILED
        shared: set[str] = set()  # a bridge problem affects many lights, but is told once
        for outcome in outcomes:
            if not outcome.reached:
                self._print(f"{outcome.light.name}: {NO_ANSWER}")
            elif outcome.error and outcome.error not in shared:
                shared.add(outcome.error)
                self._print(f"{outcome.light.name}: {outcome.error}")
        return OK if any(outcome.ok for outcome in outcomes) else FAILED


def run_for_window(args: Sequence[str], store: ConfigStore, network: Network) -> str | None:
    """Run a menu command. Returns the problem to show, or None if it worked."""
    lines: list[str] = []
    try:
        code = App(store, network, output=lines.append, windowed=True).run(args)
    except EXPECTED_ERRORS as error:
        return str(error)
    return None if code in (OK, CANCELLED) else "\n".join(lines)


def _open_store() -> ConfigStore:
    store = ConfigStore(on_save=context_menu.refresh)
    migration.migrate(store)
    return store


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # names may not fit the console's encoding
    try:
        return App(_open_store(), Network()).run(sys.argv[1:] if argv is None else argv)
    except UsageError as error:
        print(f"{error}\nRun 'lights help' to see the commands.", file=sys.stderr)
        return USAGE_ERROR
    except EXPECTED_ERRORS as error:
        print(error, file=sys.stderr)
        return FAILED


def main_windowed() -> int:
    """There is no console here, so problems show in a message box."""
    problem = run_for_window(sys.argv[1:], _open_store(), Network())
    if problem is not None:
        windows.show_warning(problem or "Something went wrong.")
        return FAILED
    return OK
