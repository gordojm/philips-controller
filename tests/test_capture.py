import unittest

from tests.fakes import make_config, start_bulbs, wiz_network
from philips_controller.capture import (
    CaptureError, build_steps, capture, check_name, save_action, summarize,
)
from philips_controller.config import QuickAction, Step
from philips_controller.controller import Controller

DIM = {"state": True, "temp": 2700, "dimming": 20}
OFF = {"state": False}


def targets(config, *states):
    ids = [light.id for light in config.lights]
    chosen = {light_id: state for light_id, state in zip(ids, states) if state is not None}
    return [(step.target, step.settings["wiz"]) for step in build_steps(config, chosen)]


class BuildStepsTest(unittest.TestCase):
    """The config has two lights in a group and one single light."""

    def setUp(self):
        self.config = make_config()

    def test_uses_as_few_steps_as_possible(self):
        self.assertEqual(targets(self.config, DIM, DIM, DIM), [("all", DIM)])
        self.assertEqual(targets(self.config, DIM, DIM, OFF), [("group", DIM), ("light", OFF)])
        self.assertEqual(
            targets(self.config, DIM, OFF, OFF), [("light", DIM), ("light", OFF), ("light", OFF)]
        )

    def test_lights_left_out_stay_out(self):
        self.assertEqual(targets(self.config, DIM, DIM, None), [("group", DIM)])
        self.assertEqual(targets(self.config, DIM, None, DIM), [("light", DIM), ("light", DIM)])


class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.bulbs = start_bulbs(self, 3)
        self.network = wiz_network(self.bulbs)
        self.config = make_config()
        self.controller = Controller(self.config, self.network.systems(self.config))

    def test_captured_action_brings_the_lights_back(self):
        self.bulbs[0].pilot.update(sceneId=15, dimming=33)
        self.bulbs[1].pilot.update(state=False)
        action, _note = capture(self.controller, "Movie", self.config.lights)
        for bulb in self.bulbs:
            bulb._set({"state": True, "temp": 6000, "dimming": 100})
        self.controller.run_action(action)
        self.assertEqual(self.bulbs[0].pilot["sceneId"], 15)
        self.assertEqual(self.bulbs[0].pilot["dimming"], 33)
        self.assertFalse(self.bulbs[1].pilot["state"])
        self.assertEqual(self.bulbs[2].pilot["temp"], 3000)

    def test_a_silent_light_is_named_and_nothing_is_captured(self):
        self.bulbs[1].close()
        self.network._transport.bulbs = [self.bulbs[0], self.bulbs[2]]
        with self.assertRaisesRegex(CaptureError, "Lamp 1"):
            capture(self.controller, "Movie", self.config.lights)

    def test_names(self):
        for name in ("", "on", "50", "3000k", "sync", "SHELVES", "lamp 0"):
            with self.subTest(name), self.assertRaises(CaptureError):
                check_name(self.config, name)
        self.assertEqual(check_name(self.config, " Focus "), "Focus")

    def test_same_name_replaces_in_place(self):
        self.config.quick_actions = [QuickAction("Movie", []), QuickAction("Work", [])]
        save_action(self.config, QuickAction("movie", [Step("all", settings={"wiz": OFF})]))
        self.assertEqual([a.name for a in self.config.quick_actions], ["movie", "Work"])

    def test_summary(self):
        action = QuickAction("Movie", [
            Step("group", "g1", {"wiz": DIM}), Step("all", settings={"wiz": {"state": True}}),
            Step("all", scene="Focus"),
        ])
        self.assertEqual(
            summarize(self.config, action, self.controller.systems),
            ["Shelves: on 20% 2700K", "All lights: rhythm", "All lights: scene Focus"],
        )
