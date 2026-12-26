import unittest
import uuid
import winreg
from pathlib import Path
from unittest import mock

import pystray

from tests.fakes import make_config
from philips_controller import context_menu, startup, tray, windows
from philips_controller.commands import parse_command
from philips_controller.config import Config, Group, Light, QuickAction, Room, Scene, Step
from philips_controller.controller import Controller
from philips_controller.menu import Entry, Separator, Submenu, build_menu

EXECUTABLE = Path(r"C:\Some folder\pythonw.exe")
COMMAND = f'"{EXECUTABLE}" -I -m philips_controller.windowed'


def with_actions(config, count):
    step = Step("all", scene="Focus")
    config.quick_actions = [QuickAction(f"Action {n}", [step]) for n in range(count)]
    return config


def two_rooms():
    config = make_config()
    config.rooms.append(Room("r2", "Attic", "user"))
    config.groups.append(Group("g2", "Beams", "user"))
    config.lights.append(Light("bb", "wiz", "Beam", "r2", group_id="g2"))
    return config


def labels(items):
    return [item.label for item in items if not isinstance(item, Separator)]


def entries(items):
    for item in items:
        if isinstance(item, Submenu):
            yield from entries(item.items)
        elif isinstance(item, Entry):
            yield item


class BuildMenuTest(unittest.TestCase):
    def test_one_room(self):
        self.assertEqual(labels(build_menu(with_actions(make_config(), 2))), [
            "Action 0", "Action 1", "Studio on", "Studio off", "Shelves", "Lamp 2", "Brightness",
            "Capture new quick action...", "Manage quick actions...", "Sync lights...",
        ])
        self.assertNotIn("Manage quick actions...", labels(build_menu(make_config())))

    def test_several_rooms(self):
        items = build_menu(two_rooms())
        self.assertEqual(labels(items)[:4], ["All on", "All off", "Studio", "Attic"])
        attic = next(item for item in items if getattr(item, "label", "") == "Attic")
        self.assertEqual(labels(attic.items), ["On", "Off", "Brightness", "Beams"])

    def test_hue_scenes_by_room(self):
        config = make_config()
        config.scenes = [
            Scene(f"s{n}", name, place, "b", ["h"])
            for n, (name, place) in enumerate(
                [("Relax", "Hall"), ("Read", "Hall"), ("Relax", "Attic")]
            )
        ]
        menu = next(i for i in build_menu(config) if getattr(i, "label", "") == "Hue scenes")
        self.assertEqual(
            {room.label: [(e.label, e.args) for e in room.items] for room in menu.items},
            {"Attic": [("Relax", ("scene", "s2"))],
             "Hall": [("Read", ("scene", "s1")), ("Relax", ("scene", "s0"))]},
        )

    def test_no_submenu_is_too_long_for_windows(self):
        config = with_actions(make_config(), 40)
        config.scenes = [Scene(f"s{n}", f"Scene {n}", "Hall", "b", ["h"]) for n in range(50)]
        menu = build_menu(config)

        def check(items):
            self.assertLessEqual(len(items), 15)
            for item in items:
                if isinstance(item, Submenu):
                    check(item.items)

        check(menu)
        self.assertEqual(sum(e.args[0] == "scene" for e in entries(menu)), 50)
        self.assertEqual(sum(e.args[0] == "run" for e in entries(menu)), 40)

    def test_nothing_set_up(self):
        for config in (None, Config()):
            self.assertEqual(labels(build_menu(config)), ["Sync lights..."])

    def test_long_lists_get_their_own_submenu(self):
        top = labels(build_menu(with_actions(make_config(12), 20)))
        self.assertIn("Quick actions", top)
        self.assertIn("Single lights", top)
        self.assertLess(len(top), 16)

    def test_every_entry_is_a_valid_command(self):
        for config in (with_actions(make_config(), 2), two_rooms()):
            controller = Controller(config, {})
            for entry in entries(build_menu(config)):
                with self.subTest(entry.args):
                    name, *rest = entry.args
                    if name == "run":
                        self.assertIsNotNone(controller.find_action(*rest))
                    elif name not in ("sync", "capture", "manage"):
                        self.assertTrue(controller.find_target(name))
                        self.assertIsNotNone(parse_command(*rest))


class RegistryTestCase(unittest.TestCase):
    def setUp(self):
        self.root = rf"Software\PhilipsControllerTests-{uuid.uuid4().hex}"
        winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, self.root))
        self.addCleanup(context_menu._delete_tree, self.root)
        patch = mock.patch.object(windows, "windowed_python", return_value=EXECUTABLE)
        patch.start()
        self.addCleanup(patch.stop)

    def read(self, key, name):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{self.root}\{key}") as handle:
            return winreg.QueryValueEx(handle, name)[0]

    def children(self, key):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{self.root}\{key}") as handle:
            return [winreg.EnumKey(handle, i) for i in range(winreg.QueryInfoKey(handle)[0])]


class ContextMenuTest(RegistryTestCase):
    def test_install_replace_and_uninstall(self):
        winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{self.root}\Other"))
        self.assertFalse(context_menu.is_installed(self.root))
        context_menu.install(with_actions(make_config(), 5), self.root)
        context_menu.install(with_actions(make_config(), 1), self.root)
        self.assertTrue(context_menu.is_installed(self.root))
        shell = r"PhilipsController\shell"
        names = [self.read(rf"{shell}\{key}", "MUIVerb") for key in self.children(shell)]
        self.assertEqual(names, labels(build_menu(with_actions(make_config(), 1))))
        context_menu.uninstall(self.root)
        self.assertEqual(self.children(""), ["Other"])

    def test_special_characters(self):
        config = make_config()
        config.quick_actions = [QuickAction('50% "Rock & Roll"', [Step("all", scene="Focus")])]
        context_menu.install(config, self.root)
        item = r"PhilipsController\shell\00"
        self.assertEqual(self.read(item, "MUIVerb"), '50% "Rock && Roll"')
        self.assertEqual(
            self.read(rf"{item}\command", ""),
            rf'{COMMAND} run "50%% \"Rock & Roll\""',
        )


class StartupTest(RegistryTestCase):
    def setUp(self):
        super().setUp()
        for name in ("RUN", "APPROVED"):
            key = rf"{self.root}\{name}"
            winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, key))
            patch = mock.patch.object(startup, name, key)
            patch.start()
            self.addCleanup(patch.stop)

    def disable_in_task_manager(self):
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, startup.APPROVED) as key:
            winreg.SetValueEx(key, startup.VALUE_NAME, 0, winreg.REG_BINARY, b"\x03" + b"\0" * 11)

    def test_toggle(self):
        self.assertFalse(startup.is_enabled())
        startup.enable()
        self.assertTrue(startup.is_enabled())
        self.assertEqual(self.read("RUN", startup.VALUE_NAME), f"{COMMAND} tray")
        startup.disable()
        self.assertFalse(startup.is_enabled())

    def test_respects_task_manager(self):
        startup.enable()
        self.disable_in_task_manager()
        self.assertFalse(startup.is_enabled())
        startup.enable()
        self.assertTrue(startup.is_enabled())


class TrayTest(unittest.TestCase):
    def test_shows_the_same_menu(self):
        config = with_actions(make_config(), 2)
        store = mock.Mock(load=mock.Mock(return_value=config))
        shown = list(tray.Tray(store, mock.Mock())._items())
        texts = [item.text for item in shown if item is not pystray.Menu.SEPARATOR]
        self.assertEqual(texts, [*labels(build_menu(config)), "Open on startup", "Exit"])

    def test_problems_become_notifications(self):
        icon = tray.Tray(mock.Mock(), mock.Mock(side_effect=["Lamp 1: no answer", None]))
        with mock.patch.object(icon, "_notify") as notify:
            icon._execute(("all", "on"))
            icon._execute(("all", "on"))
        notify.assert_called_once_with("Lamp 1: no answer")

    def test_single_instance(self):
        name = f"Local\\{uuid.uuid4().hex}"
        first, second = tray.SingleInstance(name), tray.SingleInstance(name)
        self.assertEqual((first.acquired, second.acquired), (True, False))
        first.release()
        second.release()
        third = tray.SingleInstance(name)
        self.assertTrue(third.acquired)
        third.release()
