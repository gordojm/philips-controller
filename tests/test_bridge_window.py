import tempfile
import threading
import tkinter
import unittest
from pathlib import Path
from unittest import mock

from tests.fake_bridge import BRIDGE_ID, FakeBridge
from tests.fakes import mixed_network, start_bulbs, wait_until
from philips_controller import bridge_window, sync_window
from philips_controller.config import ConfigStore
from philips_controller.sync import SyncSession
from philips_controller.systems.hue import pairing


class BridgeWindowTest(unittest.TestCase):
    """The real sync window, with a fake bridge and answers instead of message boxes."""

    def setUp(self):
        for target, name, value in (
            (pairing, "INTERVAL", 0.05), (sync_window, "POLL_MS", 10), (bridge_window, "POLL_MS", 10),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(pairing.authorize, "__defaults__", (3.0, 0.05, pairing.PORT))
        patch.start()
        self.addCleanup(patch.stop)
        boxes = mock.patch("tkinter.messagebox._show", side_effect=self.answer_box)
        boxes.start()
        self.addCleanup(boxes.stop)
        self.asked: list[str] = []
        self.answers = {}

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ConfigStore(Path(folder.name) / "config.json")
        self.bulbs = start_bulbs(self, 2, roomId=7, groupId=1)
        self.bridge = FakeBridge(self)
        self.network = mixed_network(self.bulbs, self.bridge)
        self.session = SyncSession()

    def answer_box(self, _title, message, *_kind, **_options):
        self.asked.append(message)
        return next((a for text, a in self.answers.items() if text in message), "cancel")

    def open(self):
        try:
            self.window = sync_window.SyncWindow(self.store, self.network, self.session)
        except tkinter.TclError as error:
            self.skipTest(f"no display: {error}")
        self.root = self.window._root
        self.addCleanup(self.close)
        self.window._search()
        self.wait_for_search()

    def close(self):
        try:
            self.window._close()
        except tkinter.TclError:
            pass  # already closed by the test

    def wait_for_search(self):
        def done():
            self.root.update()
            return not self.window._searching

        self.assertTrue(wait_until(done, 15))
        self.root.update()

    def bridge_button(self):
        widgets = self.window._bridges.winfo_children()
        return next(w for w in widgets if w.winfo_class() == "TButton")

    def bridge_text(self):
        widgets = self.window._bridges.winfo_children()
        return next(str(w["text"]) for w in widgets if w.winfo_class() == "TLabel")

    def connect(self):
        self.bridge.button_pressed = True
        self.bridge_button().invoke()
        self.wait_for_search()

    def test_connect_adds_the_lights(self):
        self.open()
        self.assertIn("connect the Hue Bridge", self.window._message.get())
        self.assertIn("not connected", self.bridge_text())
        self.connect()
        self.assertIn("connected, 4 lights", self.bridge_text())
        rooms = {room.name for room in self.session.config.rooms}
        self.assertEqual(rooms, {"Room 1", "Studio", "Hall"})
        self.window._finish()
        self.assertEqual([b.id for b in self.store.load().bridges], [BRIDGE_ID])
        self.assertNotIn("made-up-key", self.store.path.read_text(encoding="utf-8"))

    def test_button_pressed_late(self):
        self.open()
        threading.Timer(0.4, lambda: setattr(self.bridge, "button_pressed", True)).start()
        self.bridge_button().invoke()
        self.wait_for_search()
        self.assertEqual(len(self.session.config.bridges), 1)

    def test_cancel_connecting(self):
        self.open()

        def cancel():
            dialog = next(w for w in self.root.winfo_children() if w.winfo_class() == "Toplevel")
            frame = dialog.winfo_children()[0]
            next(w for w in frame.winfo_children() if w.winfo_class() == "TButton").invoke()

        self.root.after(300, cancel)
        self.bridge_button().invoke()
        self.assertEqual((self.session.config.bridges, self.asked), ([], []))
        self.assertIsNone(self.network._credentials.get(BRIDGE_ID))

    def test_button_never_pressed(self):
        self.open()
        with mock.patch.object(pairing.authorize, "__defaults__", (0.2, 0.05, pairing.PORT)):
            self.bridge_button().invoke()
        self.assertIn("not pressed in time", self.asked[0])
        self.assertIn("not connected", self.bridge_text())

    def test_disconnect_waits_for_finish(self):
        self.answers = {"This removes": "ok"}
        self.open()
        self.connect()
        self.bridge_button().invoke()
        self.assertEqual({x.system for x in self.session.config.lights}, {"wiz"})
        self.assertIsNotNone(self.network._credentials.get(BRIDGE_ID))
        self.window._search()  # finds it again, but it was disconnected on purpose
        self.wait_for_search()
        self.assertEqual({x.system for x in self.session.config.lights}, {"wiz"})
        self.assertIn("not connected", self.bridge_text())
        self.window._finish()
        self.assertIsNone(self.network._credentials.get(BRIDGE_ID))

    def test_same_room_name_offers_to_merge(self):
        self.answers = {"same place": "yes"}
        self.open()
        self.session.rename(self.session.config.rooms[0], "Studio")
        self.connect()
        self.assertEqual({room.name for room in self.session.config.rooms}, {"Studio", "Hall"})
        studio = next(r for r in self.session.config.rooms if r.name == "Studio")
        systems = {x.system for x in self.session.config.lights_in("room", studio.id)}
        self.assertEqual(systems, {"wiz", "hue"})
        self.window._search()
        self.wait_for_search()
        self.assertEqual((len(self.session.config.rooms), len(self.asked)), (2, 1))

    def test_declined_merge_is_not_asked_again(self):
        self.answers = {"same place": "no"}
        self.open()
        self.session.rename(self.session.config.rooms[0], "Studio")
        self.connect()
        self.assertIn("Hue Studio", {room.name for room in self.session.config.rooms})
        self.window._search()
        self.wait_for_search()
        self.assertEqual(len(self.asked), 1)

    def test_merge_button(self):
        self.open()
        self.connect()
        room = next(r for r in self.session.config.rooms if r.name == "Room 1")
        self.window._refresh(room)
        self.assertTrue(self.window._merge_button.instate(["!disabled"]))
        with mock.patch.object(sync_window, "choose", return_value="Hall"):
            self.window._merge()
        self.assertEqual({r.name for r in self.session.config.rooms}, {"Studio", "Hall"})

    def test_typed_address(self):
        self.network._discover_bridges = lambda: []
        self.open()
        self.assertEqual(self.bridge_text(), "None found.")
        self.bridge.button_pressed = True
        with mock.patch.object(bridge_window.simpledialog, "askstring", return_value="127.0.0.1"):
            self.bridge_button().invoke()
        self.wait_for_search()
        self.assertEqual(len(self.session.config.bridges), 1)
