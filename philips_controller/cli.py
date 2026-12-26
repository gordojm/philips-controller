"""Command line: `lights [room, group or light] COMMAND`."""
from __future__ import annotations

import sys
from collections.abc import Callable, Sequence

from philips_controller import context_menu, migration, startup, windows
from philips_controller.capture import CaptureError, capture, check_name, save_action, summarize
from philips_controller.commands import parse_command
from philips_controller.config import Config, ConfigError, ConfigMissing, ConfigStore, Light, QuickAction
from philips_controller.controller import Controller, Outcome
from philips_controller.pilot import describe, follows_rhythm
from philips_controller.protocol import Transport
from philips_controller.sync import SyncError, SyncSession

USAGE = """\
Usage: lights [NAME] COMMAND

NAME is a room, group or light. Without it, the command applies to all lights.

Commands:
  (nothing), status    show what each light is doing
  info                 the same, with signal, firmware and address
  on, off, toggle      switch lights on or off
  50                   brightness in % (0 switches off)
  +, -                 brightness up or down by 10
  3000k                color temperature
  focus, daylight...   any WiZ scene, by name
  rhythm               go back to the rhythm set in the WiZ app
  QUICK ACTION         run one of your quick actions, by name

Quick actions:
  lights actions          list them
  lights capture          save what the lights are doing now, choosing which ones
  lights capture NAME     the same for all lights, without a window
  lights delete NAME      delete one

Setup:
  lights sync             look up lights, name them and organize groups
  lights rename OLD NEW   rename a room, group or light
  lights menu install     add the menu to the desktop right-click menu (or: uninstall)
  lights tray             show the tray icon
  lights startup on       show the tray icon when Windows starts (or: off)
"""

OK, FAILED, USAGE_ERROR, CANCELLED = 0, 1, 2, 3
NO_ANSWER = "no answer (switched off at the wall, or not on this network)"


class UsageError(Exception):
    """The command line makes no sense. The message is meant for the user."""


EXPECTED_ERRORS = (UsageError, ConfigError, SyncError, CaptureError, FileNotFoundError)


class App:
    def __init__(
        self,
        store: ConfigStore,
        transport: Transport,
        output: Callable[[str], object] = print,
        windowed: bool = False,
    ):
        self.store = store
        self.transport = transport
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
            "run": self._run_action,
        }
        if first in setup_commands:
            return setup_commands[first](config, rest)
        return self._control(Controller(config, self.transport, self.store), args)

    def sync(self) -> Config | None:
        from philips_controller.sync_window import sync  # tkinter is slow to import

        is_first = not self.store.path.exists()
        config = sync(self.store, self.transport)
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
            Tray(self.store, lambda args: run_for_window(args, self.store, self.transport)).run()
        instance.release()
        return OK

    def _actions(self, config: Config, _args: Sequence[str]) -> int:
        for action in config.quick_actions:
            self._print(action.name)
            for line in summarize(config, action):
                self._print(f"  {line}")
        return OK

    def _capture(self, config: Config, args: Sequence[str]) -> int:
        if not args:
            from philips_controller.capture_window import CaptureWindow

            return OK if CaptureWindow(self.store, self.transport).show() else CANCELLED
        controller = Controller(config, self.transport, self.store)
        name = check_name(config, " ".join(args))
        existing = controller.find_action(name)
        if existing and input(f'Replace "{existing.name}"? [y/N] ').strip().lower() != "y":
            self._print("Nothing was saved.")
            return CANCELLED
        action = capture(controller, name, config.lights)
        save_action(config, action)
        self.store.save(config)
        self._print(f'Saved "{action.name}":')
        for line in summarize(config, action):
            self._print(f"  {line}")
        return OK

    def _delete(self, config: Config, args: Sequence[str]) -> int:
        action = self._find_action(config, args)
        config.quick_actions.remove(action)
        self.store.save(config)
        self._print(f'Deleted "{action.name}".')
        return OK

    def _run_action(self, config: Config, args: Sequence[str]) -> int:
        action = self._find_action(config, args)
        return self._report(Controller(config, self.transport, self.store).run_action(action))

    def _find_action(self, config: Config, args: Sequence[str]) -> QuickAction:
        name = " ".join(args)
        action = Controller(config, self.transport).find_action(name)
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
            if command := parse_command(rest):
                return self._report(controller.run(command, lights))
        raise UsageError(f'I don\'t understand "{" ".join(args)}".')

    def _status(self, controller: Controller, lights: list[Light]) -> int:
        pilots = controller.read(lights)
        width = max((len(light.name) for light in lights), default=0)
        macs = {light.mac for light in lights}
        for room in controller.config.rooms:
            sections = [
                (group.name, controller.config.lights_in("group", group.id))
                for group in controller.config.groups_in_room(room.id)
            ]
            sections.append(("no group", controller.config.single_lights(room.id)))
            for title, members in sections:
                members = [x for x in members if x.mac in macs and x.room_id == room.id]
                if members:
                    self._print(f"{room.name} / {title}")
                for light in members:
                    pilot = pilots[light.mac]
                    self._print(f"  {light.name:{width}}  {describe(pilot) if pilot else NO_ANSWER}")
        return OK if any(pilots.values()) else FAILED

    def _info(self, controller: Controller, lights: list[Light]) -> int:
        pilots = controller.read(lights)
        systems = self.transport.request_many(
            {light.ip: ("getSystemConfig", {}) for light in lights if pilots[light.mac]}
        )
        for light in lights:
            self._print(light.name)
            pilot = pilots[light.mac]
            if not pilot:
                self._print(f"  {NO_ANSWER}")
                continue
            system = systems.get(light.ip, {}).get("result", {})
            self._print(f"  state     {describe(pilot)}")
            self._print(f"  rhythm    {'active' if follows_rhythm(pilot) else 'not active'}")
            self._print(f"  signal    {pilot.get('rssi', '?')} dBm")
            self._print(f"  range     {light.min_temp}-{light.max_temp}K")
            self._print(f"  firmware  {system.get('fwVersion', '?')} ({system.get('moduleName', '?')})")
            self._print(f"  address   {light.ip} ({light.mac})")
        return OK if any(pilots.values()) else FAILED

    def _report(self, outcomes: list[Outcome]) -> int:
        for outcome in outcomes:
            if not outcome.reached:
                self._print(f"{outcome.light.name}: {NO_ANSWER}")
            elif outcome.error:
                self._print(f"{outcome.light.name}: {outcome.error}")
        return OK if any(outcome.ok for outcome in outcomes) else FAILED


def run_for_window(args: Sequence[str], store: ConfigStore, transport: Transport) -> str | None:
    """Run a menu command. Returns the problem to show, or None if it worked."""
    lines: list[str] = []
    try:
        code = App(store, transport, output=lines.append, windowed=True).run(args)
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
        return App(_open_store(), Transport()).run(sys.argv[1:] if argv is None else argv)
    except UsageError as error:
        print(f"{error}\nRun 'lights help' to see the commands.", file=sys.stderr)
        return USAGE_ERROR
    except EXPECTED_ERRORS as error:
        print(error, file=sys.stderr)
        return FAILED


def main_windowed() -> int:
    """There is no console here, so problems show in a message box."""
    problem = run_for_window(sys.argv[1:], _open_store(), Transport())
    if problem is not None:
        windows.show_warning(problem or "Something went wrong.")
        return FAILED
    return OK
