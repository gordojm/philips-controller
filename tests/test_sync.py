import unittest

from tests.fakes import FakeTransport, start_bulbs
from philips_controller.config import QuickAction, Step
from philips_controller.sync import SyncError, SyncSession
from philips_controller.systems.base import Findings
from philips_controller.systems.wiz.system import look_up, to_found_light


def found(number, room=None, group=None, favorites=(), **model):
    system = {"mac": f"aa000000000{number}", "homeId": 1}
    if room:
        system["roomId"] = room
    if group:
        system["groupId"] = group
    return to_found_light(f"10.0.0.{number}", system, model, [[f, 0, 0] for f in favorites])


def two_groups():
    return [found(n, room=7, group=1 if n < 3 else 2) for n in range(1, 5)]


def session_with(lights, config=None):
    session = SyncSession(config)
    session.merge(Findings(lights=lights))
    return session


def layout(config):
    return {
        room.name: {
            **{
                group.name: [x.name for x in config.lights_in("group", group.id)]
                for group in config.groups_in_room(room.id)
            },
            None: [x.name for x in config.single_lights(room.id)],
        }
        for room in config.rooms
    }


class ImportTest(unittest.TestCase):
    def test_uses_the_ids_stored_in_the_bulbs(self):
        config = session_with(two_groups()).config
        self.assertEqual(layout(config), {
            "Room 1": {"Group 1": ["Light 1", "Light 2"], "Group 2": ["Light 3", "Light 4"], None: []}
        })
        self.assertFalse(config.rooms[0].name_from == "user")
        self.assertFalse(config.groups[0].name_from == "user")

    def test_bulbs_without_ids_start_ungrouped(self):
        config = session_with([found(1), found(2, room=7)]).config
        self.assertEqual([x.address for x in config.lights_in("room", "default")], ["10.0.0.1"])
        self.assertEqual(config.groups, [])

    def test_same_group_id_in_two_rooms(self):
        config = session_with([found(1, room=7, group=1), found(2, room=8, group=1)]).config
        self.assertEqual(len(config.groups), 2)

    def test_limits_come_from_the_bulb(self):
        light = session_with([found(1, minDimLevel=5, cctRange=[2700, 2700, 6000])]).config.lights[0]
        self.assertEqual((light.min_brightness, light.min_temp, light.max_temp), (5, 2700, 6000))

    def test_look_up_reads_each_bulb_and_never_writes(self):
        bulbs = start_bulbs(self, 2, roomId=7, groupId=1)
        self.assertEqual(len(look_up(FakeTransport(bulbs)).lights), 2)
        for bulb in bulbs:
            self.assertTrue(all(method.startswith("get") for method, _ in bulb.received))


    def test_a_bulb_missed_by_one_lookup_is_found_by_the_other(self):
        bulbs = start_bulbs(self, 2)
        transport = FakeTransport(bulbs)
        transport.discover = lambda *_args: {bulbs[0].ip: bulbs[0].system}
        transport.scan = lambda *_args: {bulbs[1].ip: bulbs[1].system}
        self.assertEqual({light.id for light in look_up(transport).lights}, {b.mac for b in bulbs})


class NamingTest(unittest.TestCase):
    def setUp(self):
        self.session = session_with(two_groups())

    def test_rename(self):
        group = self.session.config.groups[0]
        self.session.rename(group, "  Desk   lamps ")
        self.assertEqual((group.name, group.name_from), ("Desk lamps", "user"))

    def test_accepting_a_placeholder_marks_it_as_named(self):
        room = self.session.config.rooms[0]
        self.session.rename(room, room.name)
        self.assertEqual(room.name_from, "user")

    def test_rejected_names(self):
        group = self.session.config.groups[0]
        for name in ("", "  ", "Focus", "off", "group 2", "ROOM 1"):
            with self.subTest(name), self.assertRaises(SyncError):
                self.session.rename(group, name)


class GroupingTest(unittest.TestCase):
    def setUp(self):
        self.session = session_with(two_groups())
        self.config = self.session.config

    def test_a_light_cannot_be_in_two_groups(self):
        light, other = self.config.lights[0], self.config.groups[1]
        with self.assertRaises(SyncError):
            self.session.add_to_group(light, other)
        self.session.remove_from_group(light)
        self.session.add_to_group(light, other)
        self.assertEqual(light.group_id, other.id)

    def test_a_group_cannot_span_rooms(self):
        self.session.merge(Findings(lights=[*two_groups(), found(5, room=8)]))
        with self.assertRaises(SyncError):
            self.session.add_to_group(self.config.lights[-1], self.config.groups[0])

    def test_reset_build_and_finish_early(self):
        self.session.reset_groups()
        self.assertEqual(self.config.groups, [])
        group = self.session.create_group("Desk")
        self.session.create_group("Unused")
        self.session.add_to_group(self.config.lights[0], group)
        self.assertEqual(
            layout(self.session.finish()),
            {"Room 1": {"Desk": ["Light 1"], None: ["Light 2", "Light 3", "Light 4"]}},
        )

    def test_import_undoes_a_reset_and_keeps_names(self):
        self.session.rename(self.config.groups[0], "Desk")
        before = layout(self.config)
        saved = SyncSession(self.session.finish())
        saved.merge(Findings(lights=two_groups()))
        saved.reset_groups()
        saved.import_groups()
        self.assertEqual(layout(saved.config), before)

    def test_editing_does_not_touch_the_saved_config(self):
        saved = self.session.finish()
        before = layout(saved)
        SyncSession(saved).reset_groups()
        self.assertEqual(layout(saved), before)

    def test_only_offline_lights_can_be_removed(self):
        with self.assertRaises(SyncError):
            self.session.remove_light(self.config.lights[0])
        self.session.merge(Findings(lights=two_groups()[1:]))
        self.session.remove_light(self.config.lights[0])
        self.assertEqual(len(self.config.lights), 3)


class LaterSyncTest(unittest.TestCase):
    def setUp(self):
        first = session_with(two_groups())
        first.rename(first.config.groups[0], "Desk")
        self.saved = first.finish()

    def test_keeps_names_and_assignments(self):
        moved = [found(n, room=7, group=2) for n in range(1, 5)]
        self.assertEqual(layout(session_with(moved, self.saved).config), layout(self.saved))

    def test_nothing_new_is_not_a_change(self):
        self.assertFalse(session_with(two_groups(), self.saved).changed)

    def test_new_bulb_joins_its_group(self):
        config = session_with([*two_groups(), found(5, room=7, group=1)], self.saved).config
        self.assertEqual(len(layout(config)["Room 1"]["Desk"]), 3)

    def test_new_bulb_stays_single_after_a_reset(self):
        session = SyncSession(self.saved)
        session.reset_groups()
        config = session_with([*two_groups(), found(5, room=7, group=1)], session.finish()).config
        self.assertIsNone(config.lights[-1].group_id)

    def test_addresses(self):
        swapped = two_groups()
        swapped[0].address = "10.0.0.2"  # taken from light 2, which does not answer
        session = session_with([swapped[0], *swapped[2:]], self.saved)
        self.assertEqual([x.address for x in session.config.lights[:2]], ["10.0.0.2", ""])
        self.assertNotIn(session.config.lights[1].id, session.online)


class QuickActionTest(unittest.TestCase):
    def test_first_sync_uses_the_favorites(self):
        session = session_with([found(1, favorites=(11, 15, 999)), found(2, favorites=(15, 5))])
        config = session.finish()
        self.assertEqual([a.name for a in config.quick_actions], ["Warm white", "Focus", "Fireplace"])
        self.assertEqual(config.quick_actions[1].steps, [Step("all", scene="Focus")])

    def test_actions_follow_their_lights_when_a_group_goes_away(self):
        saved = session_with(two_groups()).finish()
        saved.quick_actions = [
            QuickAction("Movie", [Step("group", saved.groups[0].id, {"wiz": {"state": False}})])
        ]
        session = session_with(two_groups(), saved)
        session.reset_groups()
        steps = session.finish().quick_actions[0].steps
        self.assertEqual([(s.target, s.target_id) for s in steps],
                         [("light", "aa0000000001"), ("light", "aa0000000002")])
