import tempfile
import tkinter
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import make_config, start_bulbs, wiz_network
from philips_controller import capture_window
from philips_controller.config import ConfigStore, QuickAction, Step

SAVED = {"state": True, "temp": 6000, "dimming": 90}


class SameNameTest(unittest.TestCase):
    """The first two lights have a saved "Movie". All three are at 60% when capturing."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ConfigStore(Path(folder.name) / "config.json")
        config = make_config()
        config.quick_actions = [QuickAction("Movie", [Step("group", "g1", {"wiz": SAVED})])]
        self.store.save(config)
        network = wiz_network(start_bulbs(self, 3))
        boxes = mock.patch("tkinter.messagebox._show", return_value="ok")
        boxes.start()
        self.addCleanup(boxes.stop)
        try:
            self.window = capture_window.CaptureWindow(self.store, network)
        except tkinter.TclError as error:
            self.skipTest(f"no display: {error}")
        self.root = self.window._root

    def capture_and_press(self, button):
        def press():
            dialog = next(w for w in self.root.winfo_children() if w.winfo_class() == "Toplevel")
            buttons = dialog.winfo_children()[0].winfo_children()[1].winfo_children()
            next(b for b in buttons if b["text"] == button).invoke()

        self.window._name.set("movie")
        self.root.after(200, press)
        self.window._capture()
        return {
            step.target: step.settings["wiz"]["dimming"]
            for step in self.store.load().quick_actions[0].steps
        }

    def test_add(self):
        self.assertEqual(self.capture_and_press("Add to it"), {"group": 90, "light": 60})
        self.assertEqual(self.store.load().quick_actions[0].name, "Movie")

    def test_replace(self):
        self.assertEqual(self.capture_and_press("Replace"), {"all": 60})

    def test_cancel(self):
        self.assertEqual(self.capture_and_press("Cancel"), {"group": 90})
        self.root.destroy()
