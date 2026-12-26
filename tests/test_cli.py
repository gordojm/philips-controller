import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from tests.fake_bridge import KEY, FakeBridge
from tests.fakes import make_config, mixed_network, start_bulbs, wiz_network
from philips_controller.cli import CANCELLED, FAILED, OK, App, UsageError, run_for_window
from philips_controller.config import ConfigStore, QuickAction, Step
from philips_controller.sync import SyncSession


class CliTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.saved = mock.Mock()
        self.store = ConfigStore(Path(folder.name) / "config.json", on_save=self.saved)
        self.bulbs = start_bulbs(self, 3)
        self.network = wiz_network(self.bulbs, attempts=1)
        config = make_config()
        config.quick_actions = [
            QuickAction("Movie night", [Step("group", "g1", {"wiz": {"state": True, "dimming": 15}})])
        ]
        self.store.save(config)
        self.saved.reset_mock()
        self.lines = []
        self.app = App(self.store, self.network, output=self.lines.append)

    def levels(self):
        return [b.pilot["dimming"] if b.pilot["state"] else 0 for b in self.bulbs]

    def test_control(self):
        self.assertEqual(self.app.run(["40"]), OK)
        self.assertEqual(self.app.run(["lamp", "2", "off"]), OK)
        self.assertEqual(self.levels(), [40, 40, 0])
        self.app.run(["movie", "night"])
        self.assertEqual(self.levels(), [15, 15, 0])
        self.app.run(["Shelves", "off"])
        self.app.run(["run", "Movie night"])
        self.assertEqual(self.levels(), [15, 15, 0])

    def test_status(self):
        self.app.run([])
        self.assertEqual(self.lines[0], "Studio / Shelves")
        self.assertIn("on 60% 3000K", self.lines[1])

    def test_capture_and_delete(self):
        self.app.run(["capture", "Work"])
        self.assertEqual([a.name for a in self.store.load().quick_actions], ["Movie night", "Work"])
        self.app.run(["delete", "work"])
        self.assertEqual(len(self.store.load().quick_actions), 1)
        self.assertEqual(self.saved.call_count, 2, "each save refreshes the menus")

    def test_capture_asks_before_replacing(self):
        with mock.patch("builtins.input", return_value=""):
            self.assertEqual(self.app.run(["capture", "Movie night"]), CANCELLED)
        self.saved.assert_not_called()

    def test_capture_can_add_to_an_action(self):
        with mock.patch("builtins.input", return_value="a"):
            self.assertEqual(self.app.run(["capture", "Movie night"]), OK)
        steps = self.store.load().quick_actions[0].steps
        self.assertEqual([(s.target, s.settings["wiz"]["dimming"]) for s in steps],
                         [("group", 15), ("light", 60)])

    def test_rename(self):
        self.app.run(["rename", "Shelves", "Desk"])
        self.assertEqual(self.store.load().groups[0].name, "Desk")

    def test_mistakes(self):
        for args in (["nonsense"], ["delete", "nope"], ["menu"], ["startup", "maybe"], ["run"]):
            with self.subTest(args), self.assertRaises(UsageError):
                self.app.run(args)

    def test_menu_commands_only_report_real_problems(self):
        def run(*args):
            return run_for_window(args, self.store, self.network)

        self.assertIsNone(run("all", "on"))
        self.bulbs[0].close()
        self.network._transport.bulbs = self.bulbs[1:]
        self.assertIsNone(run("all", "on"), "some lights answered")
        self.assertIn("Lamp 0: no answer", run("Lamp 0", "on"))
        self.assertIn("no quick action", run("run", "gone"))

    def test_first_sync_offers_the_menu_and_startup(self):
        for answers, installed, enabled in (((True, False), 1, 0), ((False, True), 0, 1)):
            with (
                self.subTest(answers),
                mock.patch("philips_controller.cli.context_menu") as menu,
                mock.patch("philips_controller.cli.startup") as startup,
                mock.patch("philips_controller.cli.windows") as windows,
                mock.patch("philips_controller.sync_window.sync", return_value=make_config()),
            ):
                menu.is_installed.return_value = startup.is_enabled.return_value = False
                windows.ask.side_effect = answers
                self.app.run(["sync"])
                self.assertEqual(windows.ask.call_count, 0, "not on later syncs")
                self.store.path.unlink()
                self.app.run(["sync"])
                self.assertEqual(menu.install.call_count, installed)
                self.assertEqual(startup.enable.call_count, enabled)
                self.store.save(make_config())

    def test_unreachable(self):
        for bulb in self.bulbs:
            bulb.close()
        self.network._transport.bulbs = []
        self.assertEqual(self.app.run(["on"]), FAILED)
        self.assertEqual(len(self.lines), 3)


class BridgeCommandTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ConfigStore(Path(folder.name) / "config.json")
        self.store.save(make_config())
        self.bridge = FakeBridge(self)
        self.network = mixed_network([], self.bridge)
        self.lines = []
        self.app = App(self.store, self.network, output=self.lines.append)

    def connect(self, *address):
        def add_everything(store, network, bridges):
            session = SyncSession(store.load())
            session.merge(network.look_up(replace(session.config, bridges=list(bridges))))
            store.save(session.finish())
            return store.load()

        self.bridge.button_pressed = True
        with mock.patch("philips_controller.sync_window.sync", side_effect=add_everything):
            return self.app.run(["bridge", "connect", *address])

    def test_connect_list_and_disconnect(self):
        self.app.run(["bridge"])
        self.assertIn("No Hue Bridge connected", self.lines[-1])
        self.assertEqual(self.connect(), 0)
        self.app.run(["bridge", "list"])
        self.assertEqual(self.lines[-1], "Hue Bridge (127.0.0.1): 4 lights")
        with mock.patch("builtins.input", return_value=""):
            self.app.run(["bridge", "disconnect"])
        self.assertEqual(len(self.store.load().bridges), 1)
        with mock.patch("builtins.input", return_value="y"):
            self.app.run(["bridge", "disconnect", "hue", "bridge"])
        config = self.store.load()
        self.assertEqual((config.bridges, config.scenes, len(config.lights)), ([], [], 3))
        self.assertIsNone(self.network._credentials.get(self.bridge.id))

    def test_connect_by_address(self):
        self.network._discover_bridges = lambda: []
        self.assertEqual(self.connect(), 1)
        self.assertEqual(self.connect("127.0.0.1"), 0)
        self.assertNotIn(KEY, "\n".join(self.lines))
