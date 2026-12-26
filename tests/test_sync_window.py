import tempfile
import tkinter
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import start_bulbs, wait_until, wiz_network
from philips_controller.config import ConfigStore
from philips_controller.sync import SyncSession
from philips_controller.sync_window import SyncWindow
from philips_controller.systems.wiz import fader


class SelectionTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(fader, "FRAME_SECONDS", 0.02)
        patch.start()
        self.addCleanup(patch.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bulbs = start_bulbs(self, 2, roomId=7, groupId=1)
        self.before = [dict(bulb.pilot) for bulb in self.bulbs]
        self.session = SyncSession()
        store = ConfigStore(Path(folder.name) / "config.json")
        try:
            self.window = SyncWindow(store, wiz_network(self.bulbs), self.session)
        except tkinter.TclError as error:
            self.skipTest(f"no display: {error}")
        self.clock = 1000
        self.root, self.tree = self.window._root, self.window._tree
        self.addCleanup(self.window._close)
        self.window._search()
        self.assertTrue(self.wait(lambda: self.window._items))
        self.row = next(
            row for row, item in self.window._items.items() if item is self.session.config.groups[0]
        )

    def wait(self, condition):
        def check():
            self.root.update()
            return condition()

        return wait_until(check)

    def click(self, row=None):
        self.root.update()
        if row:
            x, y, width, height = self.tree.bbox(row, "status")
            x, y = x + width // 2, y + height // 2
        else:
            x, y = 50, self.tree.winfo_height() - 10
        self.clock += 2000  # simulated clicks need a time, or they count as a double click
        self.tree.event_generate("<Button-1>", x=x, y=y, time=self.clock)
        self.tree.event_generate("<ButtonRelease-1>", x=x, y=y, time=self.clock)
        self.root.update()

    def press_escape(self):
        self.tree.focus_force()
        self.root.update()
        self.tree.event_generate("<Escape>")
        self.root.update()

    def select_and_wait_for_blinking(self):
        self.click(self.row)
        self.assertEqual(self.tree.selection(), (self.row,))
        self.assertTrue(self.wait(lambda: len(self.bulbs[0].sent_params) > 5))

    def assert_stops_early(self):
        def settled():
            return all(b.sent_params[-1] == {"state": True, "temp": 3000, "dimming": 60}
                       and b.pilot == old for b, old in zip(self.bulbs, self.before))

        self.assertTrue(self.wait(settled))
        frames = len(self.bulbs[0].sent_params)
        self.assertLess(frames, 60, "a full blink takes over 100 frames")
        self.assertFalse(wait_until(lambda: len(self.bulbs[0].sent_params) > frames, 0.3))

    def test_ways_to_deselect(self):
        ways = {
            "same row": lambda: self.click(self.row),
            "empty area": self.click,
            "escape": self.press_escape,
        }
        for name, deselect in ways.items():
            with self.subTest(name):
                for bulb in self.bulbs:
                    bulb.received.clear()
                self.select_and_wait_for_blinking()
                deselect()
                self.assertEqual(self.tree.selection(), ())
                self.assertIsNone(self.window._current())
                self.assert_stops_early()

    def test_renaming_stops_the_blinking_and_keeps_the_selection(self):
        self.select_and_wait_for_blinking()
        self.window._name.set("Desk")
        self.window._rename()
        self.assertEqual(self.window._current().name, "Desk")
        self.assert_stops_early()
