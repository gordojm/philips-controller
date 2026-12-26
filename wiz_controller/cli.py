"""Command line: `wiz [room, group or light] COMMAND`."""
from __future__ import annotations

import sys
from collections.abc import Sequence

from wiz_controller.commands import parse_command
from wiz_controller.config import Config, ConfigError, ConfigMissing, ConfigStore, Light
from wiz_controller.controller import Controller, Outcome
from wiz_controller.pilot import describe, follows_rhythm
from wiz_controller.protocol import Transport
from wiz_controller.sync import SyncError, SyncSession

USAGE = """\
Usage: wiz [NAME] COMMAND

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

Setup:
  wiz sync             look up lights, name them and organize groups
  wiz rename OLD NEW   rename a room, group or light
"""

OK, FAILED, USAGE_ERROR = 0, 1, 2
NO_ANSWER = "no answer (switched off at the wall, or not on this network)"


class UsageError(Exception):
    pass


class App:
    def __init__(self, store: ConfigStore, transport: Transport):
        self.store = store
        self.transport = transport

    def run(self, args: Sequence[str]) -> int:
        first = args[0].lower() if args else ""
        if first in ("help", "-h", "--help", "/?"):
            print(USAGE)
            return OK
        if first == "sync":
            return OK if self.sync() else FAILED
        config = self._load_or_sync()
        if config is None:
            return FAILED
        if first == "rename":
            return self._rename(config, args[1:])
        return self._control(Controller(config, self.transport, self.store), args)

    def sync(self) -> Config | None:
        from wiz_controller.sync_window import sync  # tkinter is slow to import

        config = sync(self.store, self.transport)
        print(f"Saved to {self.store.path}" if config else "Nothing was saved.")
        return config

    def _load_or_sync(self) -> Config | None:
        try:
            return self.store.load()
        except ConfigMissing:
            print("No lights set up yet. Looking for them...")
            return self.sync()

    def _rename(self, config: Config, names: Sequence[str]) -> int:
        if len(names) != 2:
            raise UsageError('Use: wiz rename "OLD NAME" "NEW NAME"')
        session = SyncSession(config)
        item = session.find(names[0])
        if item is None:
            raise UsageError(f'Nothing is called "{names[0]}".')
        session.rename(item, names[1])
        self.store.save(session.finish())
        print(f"{names[0]} -> {item.name}")
        return OK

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
                return _report(controller.run_action(action))
            if command := parse_command(rest):
                return _report(controller.run(command, lights))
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
                    print(f"{room.name} / {title}")
                for light in members:
                    pilot = pilots[light.mac]
                    print(f"  {light.name:{width}}  {describe(pilot) if pilot else NO_ANSWER}")
        return OK if any(pilots.values()) else FAILED

    def _info(self, controller: Controller, lights: list[Light]) -> int:
        pilots = controller.read(lights)
        systems = self.transport.request_many(
            {light.ip: ("getSystemConfig", {}) for light in lights if pilots[light.mac]}
        )
        for light in lights:
            print(light.name)
            pilot = pilots[light.mac]
            if not pilot:
                print(f"  {NO_ANSWER}")
                continue
            system = systems.get(light.ip, {}).get("result", {})
            print(f"  state     {describe(pilot)}")
            print(f"  rhythm    {'active' if follows_rhythm(pilot) else 'not active'}")
            print(f"  signal    {pilot.get('rssi', '?')} dBm")
            print(f"  range     {light.min_temp}-{light.max_temp}K")
            print(f"  firmware  {system.get('fwVersion', '?')} ({system.get('moduleName', '?')})")
            print(f"  address   {light.ip} ({light.mac})")
        return OK if any(pilots.values()) else FAILED


def _report(outcomes: list[Outcome]) -> int:
    for outcome in outcomes:
        if not outcome.reached:
            print(f"{outcome.light.name}: {NO_ANSWER}")
        elif outcome.error:
            print(f"{outcome.light.name}: {outcome.error}")
    return OK if any(outcome.ok for outcome in outcomes) else FAILED


def main(argv: Sequence[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # names may not fit the console's encoding
    try:
        return App(ConfigStore(), Transport()).run(args)
    except UsageError as error:
        print(f"{error}\nRun 'wiz help' to see the commands.", file=sys.stderr)
        return USAGE_ERROR
    except (ConfigError, SyncError) as error:
        print(error, file=sys.stderr)
        return FAILED
