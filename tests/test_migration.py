import tempfile
import unittest
import uuid
import winreg
from pathlib import Path
from unittest import mock

from tests.fakes import make_config
from philips_controller import context_menu, migration, startup, windows
from philips_controller.config import ConfigStore

HKCU = winreg.HKEY_CURRENT_USER


class MigrationTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.old = ConfigStore(base / "wiz-controller" / "config.json")
        self.new = ConfigStore(base / "philips-controller" / "config.json")
        root = rf"Software\PhilipsControllerTests-{uuid.uuid4().hex}"
        winreg.CloseKey(winreg.CreateKey(HKCU, root))
        self.addCleanup(context_menu._delete_tree, root)
        self.parent, self.run, self.approved = rf"{root}\Shell", rf"{root}\Run", rf"{root}\Approved"
        for key in (self.parent, self.run, self.approved):
            winreg.CloseKey(winreg.CreateKey(HKCU, key))
        for patch in (
            mock.patch.object(startup, "RUN", self.run),
            mock.patch.object(startup, "APPROVED", self.approved),
            mock.patch.object(context_menu.install, "__defaults__", (self.parent,)),
            mock.patch.object(
                context_menu.uninstall, "__defaults__", (self.parent, context_menu.KEY_NAME)
            ),
            mock.patch.object(
                context_menu.is_installed, "__defaults__", (self.parent, context_menu.KEY_NAME)
            ),
            mock.patch.object(windows, "windowed_python", return_value=Path(r"C:\pythonw.exe")),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def install_old_version(self, disabled=False):
        self.old.save(make_config())
        winreg.CloseKey(winreg.CreateKey(HKCU, rf"{self.parent}\WizController\shell\00"))
        with winreg.CreateKey(HKCU, self.run) as key:
            winreg.SetValueEx(key, "WizController", 0, winreg.REG_SZ, "old command")
        if disabled:
            with winreg.CreateKey(HKCU, self.approved) as key:
                winreg.SetValueEx(key, "WizController", 0, winreg.REG_BINARY, b"\x03" + b"\0" * 11)

    def test_keeps_everything_that_was_on(self):
        self.install_old_version()
        before = self.old.path.read_bytes()
        for _ in range(2):  # the second time there is nothing left to do
            migration.migrate(self.new)
            self.assertEqual(self.new.load(), make_config())
            self.assertTrue(context_menu.is_installed())
            self.assertFalse(context_menu.is_installed(name="WizController"))
            self.assertTrue(startup.is_enabled())
            self.assertFalse(startup.is_enabled("WizController"))
        self.assertEqual(self.old.path.read_bytes(), before)

    def test_startup_disabled_in_task_manager_stays_off(self):
        self.install_old_version(disabled=True)
        migration.migrate(self.new)
        self.assertFalse(startup.is_enabled())

    def test_new_users_get_nothing(self):
        migration.migrate(self.new)
        self.assertFalse(self.new.path.parent.exists())
        self.assertFalse(context_menu.is_installed())
        self.assertFalse(startup.is_enabled())

    def test_never_replaces_a_newer_setup(self):
        self.install_old_version()
        config = make_config(1)
        self.new.save(config)
        migration.migrate(self.new)
        self.assertEqual(self.new.load(), config)
