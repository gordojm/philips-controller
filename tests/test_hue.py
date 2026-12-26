import threading
import time
import unittest
import uuid
from unittest import mock

from tests.fake_bridge import BRIDGE_ID, KEY, FakeBridge, FakeCredentials
from tests.fakes import mixed_network, start_bulbs
from philips_controller.capture import capture, extend, summarize
from philips_controller.commands import parse_command
from philips_controller.config import Config, QuickAction, Step
from philips_controller.controller import Controller
from philips_controller.credentials import BridgeAccess, WindowsCredentials
from philips_controller.sync import SyncSession
from philips_controller.systems.base import LightSystemError
from philips_controller.systems.hue import pairing
from philips_controller.systems.hue import system as hue
from philips_controller.systems.hue.client import (
    BridgeNotAuthorized, BridgeUnreachable, HueClient, RateLimit,
)
from philips_controller.systems.hue.discovery import identify


def connect(test, bridge: FakeBridge):
    """Authorize and import a fake bridge. Returns its config and system."""
    bridge.button_pressed = True
    credentials = FakeCredentials()
    credentials.set(bridge.id, pairing.request_access(bridge.as_bridge(), bridge.port))
    session = SyncSession()
    session.merge(hue.look_up(Config(), credentials, bridge.port, lambda: [bridge.as_bridge()]))
    config = session.finish()
    system = hue.HueSystem(config, credentials, None, bridge.port, lambda: [])
    test.addCleanup(system.close)
    bridge.requests.clear()
    return config, system


class PairingTest(unittest.TestCase):
    def setUp(self):
        self.bridge = FakeBridge(self)

    def authorize(self, seconds=5.0, cancelled=None):
        return pairing.authorize(
            self.bridge.as_bridge(), cancelled or threading.Event(), seconds, 0.05, self.bridge.port
        )

    def test_identify(self):
        self.assertEqual(identify("127.0.0.1", self.bridge.port), self.bridge.as_bridge())
        self.assertIsNone(identify("127.0.0.1", 1))

    def test_waits_for_the_button(self):
        def press():
            self.bridge.button_pressed = True

        threading.Timer(0.3, press).start()
        access = self.authorize()
        self.assertEqual(access.key, KEY)
        self.assertEqual(len(access.fingerprint), 64)

    def test_gives_up(self):
        self.assertIsNone(self.authorize(seconds=0.2))

    def test_cancel(self):
        cancelled = threading.Event()
        threading.Timer(0.2, cancelled.set).start()
        started = time.monotonic()
        self.assertIsNone(self.authorize(seconds=30, cancelled=cancelled))
        self.assertLess(time.monotonic() - started, 3)

    def test_refuses_another_device_at_the_address(self):
        self.bridge.button_pressed = True
        other = self.bridge.as_bridge()
        other.id = "001788fffe999999"
        with self.assertRaises(BridgeNotAuthorized):
            pairing.request_access(other, self.bridge.port)


class ClientTest(unittest.TestCase):
    def test_the_key_never_reaches_a_different_certificate(self):
        bridge = FakeBridge(self)
        client = HueClient("127.0.0.1", BridgeAccess(KEY, "0" * 64), bridge.port)
        with self.assertRaises(BridgeNotAuthorized):
            client.get("light")
        self.assertEqual(bridge.keys_seen, set())

    def test_revoked_key(self):
        bridge = FakeBridge(self)
        bridge.button_pressed = True
        access = pairing.request_access(bridge.as_bridge(), bridge.port)
        client = HueClient("127.0.0.1", BridgeAccess("old", access.fingerprint), bridge.port)
        self.addCleanup(client.close)
        with self.assertRaises(BridgeNotAuthorized):
            client.get("light")

    def test_unreachable(self):
        with self.assertRaises(BridgeUnreachable):
            HueClient("127.0.0.1", BridgeAccess(KEY, ""), port=1).get("light")

    def test_rate_limit(self):
        now = [0.0]
        limit = RateLimit(per_second=10, burst=3, clock=lambda: now[0])
        self.assertEqual([limit.try_take() for _ in range(4)], [True, True, True, False])
        now[0] = 0.1
        self.assertEqual([limit.try_take() for _ in range(2)], [True, False])
        now[0] = 60.0
        self.assertEqual([limit.try_take() for _ in range(4)], [True, True, True, False])

    def test_the_key_is_not_shown(self):
        self.assertNotIn(KEY, repr(BridgeAccess(KEY, "f")))


class CredentialsTest(unittest.TestCase):
    def test_round_trip(self):
        credentials = WindowsCredentials(f"PhilipsControllerTests-{uuid.uuid4().hex}:")
        self.assertIsNone(credentials.get(BRIDGE_ID))
        self.addCleanup(credentials.delete, BRIDGE_ID)
        credentials.set(BRIDGE_ID, BridgeAccess("a", "b"))
        credentials.set(BRIDGE_ID, BridgeAccess("c", "d"))
        self.assertEqual(credentials.get(BRIDGE_ID), BridgeAccess("c", "d"))
        credentials.delete(BRIDGE_ID)
        self.assertIsNone(credentials.get(BRIDGE_ID))


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.bridge = FakeBridge(self)

    def test_names_rooms_and_limits_come_from_the_bridge(self):
        config, _ = connect(self, self.bridge)
        self.assertEqual({room.name for room in config.rooms}, {"Studio", "Hall"})
        light = config.light("h0")
        self.assertEqual((light.name, light.name_from), ("Hue lamp 0", "device"))
        self.assertEqual((light.min_brightness, light.min_temp, light.max_temp), (1, 2203, 6536))
        self.assertEqual([(s.name, s.place) for s in config.scenes], [("Arctic", "Studio")])

    def test_zones(self):
        self.bridge.add_zone("z1", "Desk", ["h0", "h1"])
        self.bridge.add_zone("z2", "Everywhere", ["h2", "h3"])
        findings = self.look_up()
        groups = {light.id: light.group_id for light in findings.lights}
        self.assertEqual(groups, {"h0": "hue:z1", "h1": "hue:z1", "h2": None, "h3": None})
        self.assertIn("Everywhere", findings.notes[0])

    def test_overlapping_zones_are_not_groups(self):
        self.bridge.add_zone("z1", "Desk", ["h0", "h1"])
        self.bridge.add_zone("z2", "Shelf", ["h1", "h2"])
        self.assertEqual({light.group_id for light in self.look_up().lights}, {None})

    def look_up(self):
        self.bridge.button_pressed = True
        bridge = self.bridge.as_bridge()
        credentials = FakeCredentials()
        credentials.set(bridge.id, pairing.request_access(bridge, self.bridge.port))
        return hue.look_up(Config(), credentials, self.bridge.port, lambda: [bridge])

    def test_unauthorized_bridge(self):
        bridge = self.bridge.as_bridge()
        findings = hue.look_up(Config(), FakeCredentials(), self.bridge.port, lambda: [bridge])
        self.assertEqual((findings.unauthorized, findings.lights), ([bridge], []))
        self.assertEqual(self.bridge.requests, [])


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.bridge = FakeBridge(self)
        self.config, self.system = connect(self, self.bridge)
        self.controller = Controller(self.config, {"hue": self.system})

    def run_command(self, text, target):
        names = [scene.name for scene in self.config.scenes]
        return self.controller.run(
            parse_command(text, names), self.controller.find_target(target)
        )

    def test_single_light(self):
        self.run_command("30", "Hue lamp 1")
        self.assertEqual(self.bridge.state("h1")[:2], (True, 30))
        self.assertEqual(self.bridge.state("h0")[:2], (True, 50))

    def test_small_room_takes_a_command_per_light(self):
        self.run_command("off", "Studio")
        self.assertEqual(
            sorted(path for path, _body in self.bridge.commands),
            ["light/h0", "light/h1", "light/h2"],
        )

    @mock.patch.object(hue, "MOST_SINGLE_COMMANDS", 2)
    def test_large_room_takes_one_command(self):
        self.run_command("off", "Studio")
        self.assertEqual(self.bridge.commands, [("grouped_light/g-r-studio", {"on": {"on": False}})])
        self.assertEqual([self.bridge.state(f"h{n}")[0] for n in range(4)], [False] * 3 + [True])

    def test_temperature_respects_the_bulb(self):
        self.run_command("9000k", "Hue lamp 0")
        self.assertEqual(self.bridge.state("h0")[2], 153)

    def test_plain_white_scenes(self):
        self.assertTrue(self.run_command("warm white", "Hue lamp 0")[0].ok)
        self.assertEqual(self.bridge.state("h0")[2], 370)
        for name in ("focus", "fireplace", "rhythm"):
            with self.subTest(name):
                self.assertFalse(self.run_command(name, "Hue lamp 0")[0].supported)

    def test_scene_for_its_whole_room_is_activated_on_the_bridge(self):
        self.run_command("arctic", "Studio")
        self.assertEqual(
            self.bridge.commands, [("scene/s-arctic", {"recall": {"action": "active"}})]
        )

    def test_scene_for_one_light_leaves_the_others_alone(self):
        self.assertTrue(self.run_command("arctic", "Hue lamp 2")[0].ok)
        self.assertEqual(self.bridge.state("h2"), (True, 80.0, 153))
        self.assertEqual(self.bridge.state("h0"), (True, 50.0, 366))

    def test_light_without_power(self):
        self.bridge.cut_power("h1")
        for text, target in (("off", "Hue lamp 1"), ("off", "Studio"), ("toggle", "Studio")):
            with self.subTest(text=text, target=target):
                outcomes = {o.light.id: o.reached for o in self.run_command(text, target)}
                self.assertEqual(outcomes.pop("h1"), False)
                self.assertTrue(all(outcomes.values()))

    def test_bridge_that_moved(self):
        bridge = self.config.bridges[0]
        bridge.address = "127.0.0.99"
        store = mock.Mock()
        system = hue.HueSystem(
            self.config, self.system._credentials, store, self.bridge.port,
            lambda: [self.bridge.as_bridge()],
        )
        self.addCleanup(system.close)
        with mock.patch("philips_controller.systems.hue.client.TIMEOUT", 0.3):
            states = system.read(self.config.lights)
        self.assertEqual(len(states), 4)
        store.update_addresses.assert_called_once_with({BRIDGE_ID: "127.0.0.1"})

    def test_disconnected_bridge_is_explained(self):
        self.system._credentials.clear()
        with self.assertRaisesRegex(LightSystemError, "not connected"):
            self.system.read(self.config.lights)

    def test_blink_restores_everything(self):
        self.bridge._change("h1", {"on": {"on": False}, "dimming": {"brightness": 33.0}})
        self.bridge._change("h2", {"dimming": {"brightness": 77.0}})
        before = [self.bridge.state(f"h{n}") for n in range(4)]
        with mock.patch.object(hue, "FADE_SECONDS", 0.05):
            fader = self.system.fader(self.controller.find_target("Studio"))
            fader.fade(0, None)
            self.assertFalse(any(self.bridge.state(f"h{n}")[0] for n in range(3)))
            fader.fade(100, None)
            self.assertEqual(self.bridge.state("h1")[:2], (True, 100))
            fader.fade(None, None)
            fader.restore()
        fades = [body for _path, body in self.bridge.commands if "dynamics" in body]
        self.assertGreaterEqual(len(fades), 3)
        self.assertEqual([self.bridge.state(f"h{n}") for n in range(4)], before)


class MixedTest(unittest.TestCase):
    """A WiZ bulb and a Hue lamp in the same group."""

    def setUp(self):
        self.bulb = start_bulbs(self, 1)[0]
        self.bridge = FakeBridge(self)
        self.bridge.add_scene("s-relax", "Relax", "r-studio", ["h0"], 400)
        network = mixed_network([self.bulb], self.bridge)
        self.bridge.button_pressed = True
        self.assertTrue(network.authorize(self.bridge.as_bridge(), threading.Event()))
        session = SyncSession()
        session.merge(network.look_up(session.config))
        wiz = session.config.light(self.bulb.mac)
        lamp = session.config.light("h0")
        session.rename(wiz, "Bulb")
        rooms = {room.id: room for room in session.config.rooms}
        session.merge_rooms(rooms[wiz.room_id], rooms[lamp.room_id])
        group = session.create_group("Corner")
        for light in (wiz, lamp):
            session.add_to_group(light, group)
        self.config = session.finish()
        self.controller = Controller(self.config, network.systems(self.config))
        self.addCleanup(self.controller.__exit__)
        self.bulb.received.clear()

    def run_command(self, text):
        names = [scene.name for scene in self.config.scenes]
        outcomes = self.controller.run(
            parse_command(text, names), self.controller.find_target("Corner")
        )
        self.assertTrue(all(outcome.reached for outcome in outcomes if outcome.supported))
        return {o.light.system for o in outcomes if o.supported}

    def test_what_applies_to_which_lights(self):
        both = {"wiz", "hue"}
        for text, expected in {
            "off": both, "on": both, "toggle": both, "40": both, "+": both, "3000k": both,
            "warm white": both, "daylight": both, "cool white": both,
            "relax": both,  # each uses its own
            "focus": {"wiz"}, "fireplace": {"wiz"}, "rhythm": {"wiz"},
            "arctic": {"hue"},
        }.items():
            with self.subTest(text):
                self.assertEqual(self.run_command(text), expected)

    def test_values_match(self):
        self.run_command("40")
        self.assertEqual((self.bulb.pilot["dimming"], self.bridge.state("h0")[1]), (40, 40))
        self.run_command("3000k")
        self.assertEqual((self.bulb.pilot["temp"], self.bridge.state("h0")[2]), (3000, 333))

    def test_each_system_uses_its_own_scene(self):
        self.run_command("relax")
        self.assertEqual(self.bulb.pilot["sceneId"], 16)
        self.assertEqual(self.bridge.state("h0")[2], 400)

    def test_toggle_never_leaves_half_on(self):
        self.bridge._change("h0", {"on": {"on": False}})
        self.run_command("toggle")
        self.assertEqual((self.bulb.pilot["state"], self.bridge.state("h0")[0]), (False, False))
        self.run_command("toggle")
        self.assertEqual((self.bulb.pilot["state"], self.bridge.state("h0")[0]), (True, True))

    def test_hue_failure_does_not_stop_wiz(self):
        self.controller.systems["hue"]._credentials.clear()
        outcomes = self.controller.run(
            parse_command("off"), self.controller.find_target("Corner")
        )
        self.assertFalse(self.bulb.pilot["state"])
        worked = {outcome.light.system: outcome.ok for outcome in outcomes}
        self.assertEqual(worked, {"wiz": True, "hue": False})


class SceneAndCaptureTest(unittest.TestCase):
    def setUp(self):
        self.bridge = FakeBridge(self)
        self.config, system = connect(self, self.bridge)
        self.controller = Controller(self.config, {"hue": system})

    def test_scene_from_the_menu(self):
        outcomes = self.controller.run_scene(self.config.scenes[0])
        self.assertTrue(all(outcome.ok for outcome in outcomes))
        self.assertEqual(self.bridge.commands[0][0], "scene/s-arctic")

    def test_deleted_scene(self):
        del self.bridge.resources["s-arctic"]
        outcomes = self.controller.run_scene(self.config.scenes[0])
        self.assertFalse(any(outcome.ok for outcome in outcomes))

    def test_capture_and_replay(self):
        self.controller.run_scene(self.config.scenes[0])
        action, note = capture(self.controller, "Mine", self.config.lights)
        self.assertEqual(note, "")
        wanted = [self.bridge.state(f"h{n}") for n in range(4)]
        self.controller.run(parse_command("10"), self.config.lights)
        self.assertNotEqual([self.bridge.state(f"h{n}") for n in range(4)], wanted)
        self.controller.run_action(action)
        self.assertEqual([self.bridge.state(f"h{n}") for n in range(4)], wanted)

    def test_capture_of_moving_colors_says_so(self):
        self.bridge.resources["h1"]["dynamics"] = {"status": "dynamic_palette"}
        _action, note = capture(self.controller, "Mine", self.config.lights)
        self.assertIn("Hue lamp 1", note)


class ExtendActionTest(MixedTest):
    """Capturing with a name that is already in use, on a WiZ bulb and four Hue lamps."""

    test_what_applies_to_which_lights = test_values_match = None
    test_each_system_uses_its_own_scene = test_toggle_never_leaves_half_on = None
    test_hue_failure_does_not_stop_wiz = None

    def lights(self, *systems):
        return [light for light in self.config.lights if light.system in systems]

    def replay(self, action):
        self.controller.run(parse_command("5"), self.config.lights)
        self.controller.run_action(action)

    def test_adds_hue_to_a_wiz_action(self):
        self.bulb.pilot["dimming"] = 70
        old, _ = capture(self.controller, "Mine", self.lights("wiz"))
        self.bulb.pilot["dimming"] = 20
        # With all lights chosen, as the window does by default, the WiZ part must not change.
        for chosen in (("hue",), ("wiz", "hue")):
            with self.subTest(chosen):
                new, _ = capture(self.controller, "Mine", self.lights(*chosen))
                part, complete = extend(self.controller, old, new)
                self.assertEqual({s for step in part.steps for s in step.settings}, {"hue"})
                self.replay(complete)
                self.assertEqual(self.bulb.pilot["dimming"], 70)
                self.assertEqual([self.bridge.state(f"h{n}")[1] for n in range(4)], [50] * 4)
                self.assertEqual([step.target for step in complete.steps], ["all"])
                self.bulb.pilot["dimming"] = 20

    def test_summary_names_the_system_when_others_are_left_alone(self):
        action, _ = capture(self.controller, "Mine", self.config.lights)
        for step in action.steps:
            step.settings.pop("hue")
        summary = summarize(self.config, action, self.controller.systems)
        self.assertEqual(summary, ["All lights: WiZ on 60% 3000K"])

    def test_keeps_scenes(self):
        old = QuickAction("Focus", [Step("all", scene="Focus")])
        new, _ = capture(self.controller, "Focus", self.lights("hue"))
        _part, complete = extend(self.controller, old, new)
        self.replay(complete)
        self.assertEqual(self.bulb.pilot["sceneId"], 15)
        self.assertEqual(self.bridge.state("h0")[1], 50)
        self.assertTrue(all(outcome.ok for outcome in self.controller.run_action(complete)))

    def test_nothing_to_add(self):
        old, _ = capture(self.controller, "Mine", self.config.lights)
        new, _ = capture(self.controller, "Mine", self.lights("hue"))
        self.assertIsNone(extend(self.controller, old, new))
