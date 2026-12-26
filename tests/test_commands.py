import unittest

from philips_controller.commands import (
    Brightness, BrightnessStep, Power, SceneByName, Temperature, Toggle, is_reserved, parse_command,
)
from philips_controller.config import Config, Light
from philips_controller.systems.base import LightState
from philips_controller.systems.wiz.pilot import describe, to_params
from philips_controller.systems.wiz.system import WizSystem

LIGHT = Light("aa", "wiz", "Lamp", "r1", min_temp=2200, max_temp=6500)


def params(text, pilot=None, any_on=False):
    """What a WiZ bulb would receive."""
    pilot = pilot or {}
    state = LightState(bool(pilot.get("state")), pilot.get("dimming"), "", {})
    change = parse_command(text).change(state, any_on)
    return change and WizSystem(Config(), None).translate(LIGHT, change)


class ParseTest(unittest.TestCase):
    def test_recognizes_each_kind(self):
        cases = {
            "on": Power(True), "OFF": Power(False), "toggle": Toggle(), "50": Brightness(50),
            "50%": Brightness(50), "3000K": Temperature(3000), "+": BrightnessStep(10),
            "-": BrightnessStep(-10), "Focus": SceneByName("focus"),
            "warm white": SceneByName("warm white"),
            "TV_time": SceneByName("tv time"),
        }
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(parse_command(text), expected)

    def test_rejects_unknown_text(self):
        for text in ("", "banana", "50x", "-5"):
            with self.subTest(text):
                self.assertIsNone(parse_command(text))

    def test_scenes(self):
        self.assertEqual(params("focus"), {"state": True, "sceneId": 15})
        self.assertIsNone(parse_command("arctic"))
        self.assertEqual(parse_command("Arctic", ["ARCTIC"]), SceneByName("arctic"))
        self.assertIsNone(
            WizSystem(Config(), None).translate(LIGHT, SceneByName("arctic").change(None, False))
        )

    def test_reserved_names(self):
        for name in ("Focus", "on", "50", "Sync", "all", "all lamps"):
            self.assertTrue(is_reserved(name), name)
        for name in ("Desk", "Focus corner", "Lamp 1"):
            self.assertFalse(is_reserved(name), name)


class ParamsTest(unittest.TestCase):
    def test_limits_come_from_the_light(self):
        self.assertEqual(params("3"), {"state": True, "dimming": 10})
        self.assertEqual(params("9000k"), {"state": True, "temp": 6500})
        self.assertEqual(params("1000k"), {"state": True, "temp": 2200})

    def test_zero_brightness_switches_off(self):
        self.assertEqual(params("0"), {"state": False})

    def test_steps(self):
        on = {"state": True, "dimming": 95}
        self.assertEqual(params("+", on)["dimming"], 100)
        self.assertEqual(params("-", on)["dimming"], 85)
        self.assertEqual(params("+", {"state": False}), {"state": True, "dimming": 10})
        self.assertIsNone(params("-", {"state": False}))

    def test_toggle_switches_everything_off_if_any_is_on(self):
        self.assertEqual(params("toggle", any_on=True), {"state": False})
        self.assertEqual(params("toggle", any_on=False), {"state": True})

    def test_rhythm_sends_only_the_state(self):
        self.assertEqual(params("rhythm"), {"state": True})


class PilotTest(unittest.TestCase):
    def test_state_to_params(self):
        cases = [
            ({"state": False, "temp": 3000}, {"state": False}),
            (
                {"state": True, "sceneId": 11, "temp": 2700, "dimming": 80},
                {"state": True, "sceneId": 11, "dimming": 80},
            ),
            (
                {"state": True, "sceneId": 0, "temp": 3000, "dimming": 50},
                {"state": True, "temp": 3000, "dimming": 50},
            ),
            (
                {"state": True, "sceneId": 0, "r": 1, "g": 2, "b": 3, "c": 0, "w": 0, "dimming": 9},
                {"state": True, "r": 1, "g": 2, "b": 3, "c": 0, "w": 0, "dimming": 9},
            ),
            ({"state": True, "sceneId": 12, "schdPsetId": 5, "dimming": 50}, {"state": True}),
        ]
        for pilot, expected in cases:
            with self.subTest(pilot):
                self.assertEqual(to_params(pilot), expected)

    def test_describe(self):
        self.assertEqual(describe({"state": False}), "off")
        self.assertEqual(describe({"state": True, "sceneId": 15, "dimming": 40}), "on 40% Focus")
