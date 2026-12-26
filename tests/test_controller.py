import json
import tempfile
import unittest
from pathlib import Path

from tests.fakes import FakeTransport, make_config, start_bulbs, wiz_network
from philips_controller.commands import parse_command
from philips_controller.config import (
    Config, ConfigError, ConfigMissing, ConfigStore, QuickAction, Step,
)
from philips_controller.controller import Controller


class ConfigStoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ConfigStore(Path(folder.name) / "sub" / "config.json")

    def test_round_trip(self):
        config = make_config()
        config.quick_actions = [QuickAction("Movie", [Step("group", "g1", {"wiz": {"state": False}})])]
        self.store.save(config)
        self.assertEqual(self.store.load(), config)
        self.assertEqual(len(list(self.store.path.parent.iterdir())), 1)

    def test_upgrades_version_1(self):
        version_1 = {
            "version": 1,
            "rooms": [{"id": "r1", "name": "Studio", "named": True}],
            "groups": [{"id": "g1", "name": "Group 1", "named": False}],
            "lights": [{
                "mac": "aa", "ip": "10.0.0.1", "name": "Lamp", "room_id": "r1", "group_id": "g1",
                "named": True, "stored_group_id": "g1", "min_dimming": 10, "min_temp": 2200,
                "max_temp": 6500,
            }],
            "quick_actions": [
                {"name": "Focus", "steps": [
                    {"target": "all", "params": {"state": True, "sceneId": 15}, "target_id": None}
                ]},
                {"name": "Violet", "steps": [
                    {"target": "group", "params": {"state": True, "r": 88}, "target_id": "g1"}
                ]},
            ],
            "grouping": "bulbs",
        }
        self.store.path.parent.mkdir()
        self.store.path.write_text(json.dumps(version_1))
        config = self.store.load()
        self.assertEqual((config.lights[0].id, config.lights[0].address), ("aa", "10.0.0.1"))
        self.assertEqual(config.rooms[0].name_from, "user")
        self.assertEqual(config.groups[0].name_from, "placeholder")
        self.assertEqual([action.steps for action in config.quick_actions], [
            [Step("all", scene="Focus")],
            [Step("group", "g1", {"wiz": {"state": True, "r": 88}})],
        ])
        self.store.save(config)
        self.assertEqual(self.store.load(), config)

    def test_missing_is_different_from_corrupt(self):
        with self.assertRaises(ConfigMissing):
            self.store.load()
        self.store.path.parent.mkdir()
        for content in ("{broken", "[]", '{"version": 1}', '{"version": 99}'):
            self.store.path.write_text(content)
            with self.subTest(content), self.assertRaises(ConfigError) as caught:
                self.store.load()
            self.assertNotIsInstance(caught.exception, ConfigMissing)
            self.assertEqual(self.store.path.read_text(), content)


class TransportTest(unittest.TestCase):
    def test_retries_lost_packets(self):
        bulbs = start_bulbs(self, 2)
        bulbs[1].drop = 2
        replies = FakeTransport(bulbs).request_many({b.ip: ("getPilot", {}) for b in bulbs})
        self.assertEqual(set(replies), {b.ip for b in bulbs})
        self.assertEqual(len(bulbs[0].received), 1, "a bulb that answered is not asked again")

    def test_ignores_replies_to_other_methods(self):
        bulb = start_bulbs(self, 1)[0]
        bulb.noise = True
        reply = FakeTransport([bulb]).request(bulb.ip, "getPilot")
        self.assertEqual(reply["result"]["mac"], bulb.mac)

    def test_silent_bulb_is_left_out(self):
        bulb = start_bulbs(self, 1)[0]
        transport = FakeTransport([bulb], attempts=1)
        replies = transport.request_many(
            {bulb.ip: ("getPilot", {}), "127.0.0.99": ("getPilot", {})}
        )
        self.assertEqual(set(replies), {bulb.ip})


class ControllerTest(unittest.TestCase):
    def setUp(self):
        self.bulbs = start_bulbs(self, 3)
        self.network = wiz_network(self.bulbs)
        config = make_config()
        self.controller = Controller(config, self.network.systems(config))

    def names(self, target):
        lights = self.controller.find_target(target)
        return lights and [light.name for light in lights]

    def test_targets(self):
        self.assertEqual(len(self.names("")), 3)
        self.assertEqual(len(self.names("studio")), 3)
        self.assertEqual(self.names("SHELVES"), ["Lamp 0", "Lamp 1"])
        self.assertEqual(self.names("lamp 2"), ["Lamp 2"])
        self.assertIsNone(self.names("kitchen"))

    def test_command_reaches_only_its_target(self):
        outcomes = self.controller.run(
            parse_command("off"), self.controller.find_target("shelves")
        )
        self.assertTrue(all(outcome.ok for outcome in outcomes))
        self.assertEqual([b.pilot["state"] for b in self.bulbs], [False, False, True])

    def test_toggle_mixed_group(self):
        self.bulbs[0].pilot["state"] = False
        self.controller.run(parse_command("toggle"), self.controller.config.lights)
        self.assertEqual([b.pilot["state"] for b in self.bulbs], [False] * 3)

    def test_quick_action_can_treat_groups_differently(self):
        action = QuickAction("Movie", [
            Step("all", settings={"wiz": {"state": False}}),
            Step("group", "g1", {"wiz": {"state": True, "dimming": 20}}),
        ])
        self.controller.run_action(action)
        self.assertEqual([b.pilot["state"] for b in self.bulbs], [True, True, False])
        self.assertEqual(len(self.bulbs[0].sent_params), 1, "one message per light")

    def test_finds_a_light_whose_address_changed(self):
        self.controller.config.lights[2].address = "127.0.0.99"
        outcomes = self.controller.run(parse_command("30"), self.controller.config.lights)
        self.assertTrue(all(outcome.ok for outcome in outcomes))
        self.assertEqual(self.controller.config.lights[2].address, self.bulbs[2].ip)
        self.assertEqual(self.bulbs[2].pilot["dimming"], 30)

    def test_swapped_addresses(self):
        lights = self.controller.config.lights
        lights[0].address, lights[1].address = lights[1].address, lights[0].address
        for number, bulb in enumerate(self.bulbs):
            bulb.pilot["dimming"] = 20 + number
        states, _problems = self.controller.read(lights)
        self.assertEqual([states[light.id].brightness for light in lights], [20, 21, 22])

    def test_unreachable_light_does_not_stop_the_others(self):
        self.bulbs[2].close()
        self.network._transport.bulbs = self.bulbs[:2]
        outcomes = self.controller.run(parse_command("toggle"), self.controller.config.lights)
        self.assertEqual([o.reached for o in outcomes], [True, True, False])

    def test_empty_config(self):
        self.assertEqual(Controller(Config(), {}).run(parse_command("on"), []), [])
