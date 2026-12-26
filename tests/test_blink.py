import unittest
from unittest import mock

from tests.fakes import make_config, start_bulbs, wait_until, wiz_network
from philips_controller.blink import Blinker
from philips_controller.systems.wiz import fader
from philips_controller.systems.wiz.fader import LEVEL_STEP, LOWEST_LEVEL, ramp

STATES = {
    "on": {"state": True, "temp": 3000, "dimming": 60},
    "off": {"state": False, "temp": 3000, "dimming": 45},
    "scene": {"state": True, "sceneId": 15, "temp": 4200, "dimming": 80},
    "rhythm": {"state": True, "sceneId": 12, "temp": 4200, "dimming": 70, "schdPsetId": 3},
}


class RampTest(unittest.TestCase):
    def test_reaches_both_ends_in_small_steps(self):
        for start, end in ((100, 1), (1, 100), (63, 60), (50, 50)):
            levels = [start, *ramp(start, end)]
            self.assertEqual(levels[-1], end)
            self.assertLessEqual(max(abs(a - b) for a, b in zip(levels, levels[1:] or levels)),
                                 LEVEL_STEP)


class BlinkerTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(fader, "FRAME_SECONDS", 0.003)
        patch.start()
        self.addCleanup(patch.stop)

    def start(self, count=1, pilot=None):
        self.bulbs = start_bulbs(self, count, pilot=pilot)
        config = make_config(count)
        self.lights = config.lights
        self.blinker = Blinker(lambda: wiz_network(self.bulbs).systems(config))
        self.addCleanup(self.blinker.close)

    def assert_smooth(self, bulb, own_level):
        level = own_level
        for params in bulb.sent_params[:-1]:  # the last one restores the state
            if not params["state"]:
                self.assertEqual(level, LOWEST_LEVEL, "switched off before being fully dimmed")
                level = 0
                continue
            if level == 0:
                self.assertEqual(params["dimming"], LOWEST_LEVEL)
            else:
                self.assertLessEqual(abs(params["dimming"] - level), LEVEL_STEP)
            level = params["dimming"]
        self.assertEqual(level, own_level)

    def test_smooth_and_restored(self):
        for name, pilot in STATES.items():
            with self.subTest(name):
                self.start(pilot=pilot)
                bulb = self.bulbs[0]
                before = dict(bulb.pilot)
                self.blinker.blink(self.lights)
                own_level = pilot["dimming"] if pilot["state"] else 0
                self.assertTrue(wait_until(lambda: len(bulb.sent_params) > 80))
                self.blinker.close()
                self.assert_smooth(bulb, own_level)
                levels = [p.get("dimming", 0) for p in bulb.sent_params[:-1]]
                self.assertIn(100, levels)
                after = dict(bulb.pilot)
                if name == "rhythm":  # {"state": true} hands the level back to the rhythm
                    self.assertEqual(bulb.sent_params[-1], {"state": True})
                if "sceneId" in pilot:  # real bulbs derive temp from the scene; the fake does not
                    before.pop("temp")
                    after.pop("temp", None)
                self.assertEqual(after, before)

    def test_new_selection_eases_the_previous_one_back(self):
        self.start(count=2)
        first, second = self.bulbs
        before = dict(first.pilot)
        self.blinker.blink(self.lights[:1])
        self.assertTrue(wait_until(lambda: len(first.sent_params) > 5))
        self.blinker.blink(self.lights[1:])
        self.assertTrue(wait_until(lambda: len(second.sent_params) > 5))
        self.assertEqual(first.pilot, before)
        self.assert_smooth(first, 60)

    def test_closing_restores(self):
        self.start()
        before = dict(self.bulbs[0].pilot)
        self.blinker.blink(self.lights)
        self.assertTrue(wait_until(lambda: len(self.bulbs[0].sent_params) > 5))
        self.blinker.close()
        self.assertEqual(self.bulbs[0].pilot, before)

    def test_bulb_without_fade_is_never_switched_off(self):
        self.start()
        self.bulbs[0].user = {"fadeIn": 0, "fadeOut": 0}
        self.blinker.blink(self.lights)
        self.assertTrue(wait_until(lambda: len(self.bulbs[0].sent_params) > 40))
        self.blinker.close()
        self.assertTrue(all(params["state"] for params in self.bulbs[0].sent_params))
