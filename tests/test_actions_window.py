import tempfile
import tkinter
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import make_config, wiz_network
from philips_controller.actions_window import ActionsWindow
from philips_controller.config import ConfigStore, QuickAction, Step


class ActionsWindowTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.saved = mock.Mock()
        self.store = ConfigStore(Path(folder.name) / "config.json", on_save=self.saved)
        config = make_config()
        config.quick_actions = [
            QuickAction(name, [Step("all", scene="Focus")]) for name in ("Movie", "Work", "Rest")
        ]
        self.store.save(config)
        self.saved.reset_mock()
        self.answer = "ok"
        self.asked = []
        boxes = mock.patch("tkinter.messagebox._show", side_effect=self.answer_box)
        boxes.start()
        self.addCleanup(boxes.stop)
        try:
            self.window = ActionsWindow(self.store, wiz_network([]))
        except tkinter.TclError as error:
            self.skipTest(f"no display: {error}")
        self.addCleanup(self.window._root.destroy)

    def answer_box(self, _title, message, *_kind, **_options):
        self.asked.append(message)
        return self.answer

    def select(self, number):
        self.window._tree.selection_set(str(number))
        self.window._root.update()

    def names(self):
        return [action.name for action in self.store.load().quick_actions]

    def test_nothing_selected(self):
        self.assertTrue(self.window._delete_button.instate(["disabled"]))
        self.window._delete()
        self.assertEqual((self.asked, len(self.names())), ([], 3))

    def test_delete(self):
        self.select(1)
        self.window._delete_button.invoke()
        self.assertIn('Delete "Work"', self.asked[0])
        self.assertEqual(self.names(), ["Movie", "Rest"])
        self.saved.assert_called_once()  # which refreshes the desktop menu
        self.assertEqual(self.window._name.get(), "Rest")
        self.window._delete_button.invoke()
        self.window._delete_button.invoke()
        self.assertEqual(self.names(), [])
        self.assertTrue(self.window._delete_button.instate(["disabled"]))

    def test_cancel_deleting(self):
        self.answer = "cancel"
        self.select(0)
        self.window._delete_button.invoke()
        self.assertEqual(len(self.names()), 3)
        self.saved.assert_not_called()

    def test_rename(self):
        self.select(0)
        self.window._name.set("Cinema")
        self.window._rename_button.invoke()
        self.assertEqual(self.names(), ["Cinema", "Work", "Rest"])
        for taken in ("work", "Shelves", "off", ""):
            with self.subTest(taken):
                self.window._name.set(taken)
                self.window._rename_button.invoke()
                self.assertEqual(self.names(), ["Cinema", "Work", "Rest"])
        self.assertEqual(len(self.asked), 4)

    def test_keeps_changes_made_elsewhere(self):
        config = self.store.load()
        config.quick_actions.append(QuickAction("New", [Step("all", scene="Focus")]))
        self.store.save(config)
        self.select(0)
        self.window._delete_button.invoke()
        self.assertEqual(self.names(), ["Work", "Rest", "New"])
