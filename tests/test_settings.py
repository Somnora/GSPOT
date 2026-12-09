"""Tests for persisted user preferences."""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from gspot.config import DEFAULT_CHECK_INTERVAL_SECONDS, MIN_CHECK_INTERVAL_SECONDS
from gspot.settings import Settings, get_config_dir, get_config_path


class TestSettingsPaths(unittest.TestCase):
    """Config location should follow platform conventions."""

    def test_respects_xdg_config_home(self):
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/xdg-test"}, clear=False):
            with patch("sys.platform", "linux"):
                self.assertEqual(get_config_dir(), os.path.join("/tmp/xdg-test", "gspot"))

    def test_windows_uses_appdata(self):
        with patch.dict(os.environ, {"APPDATA": "C:\\Users\\dev\\AppData\\Roaming"}, clear=False):
            with patch("sys.platform", "win32"):
                self.assertIn("gspot", get_config_dir())

    def test_config_path_is_json_file(self):
        self.assertTrue(get_config_path().endswith("config.json"))


class TestSettingsPersistence(unittest.TestCase):
    """Preferences must survive a restart, which is the whole point."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "config.json")
        patcher = patch("gspot.settings.get_config_path", return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_defaults_when_no_file(self):
        settings = Settings.load()
        self.assertTrue(settings.auto_renew_enabled)
        self.assertTrue(settings.notifications_enabled)
        self.assertTrue(settings.popup_alerts_enabled)
        self.assertEqual(settings.check_interval_seconds, DEFAULT_CHECK_INTERVAL_SECONDS)

    def test_save_then_load_round_trip(self):
        original = Settings(auto_renew_enabled=False, notifications_enabled=False, popup_alerts_enabled=False)
        self.assertTrue(original.save())

        reloaded = Settings.load()
        self.assertFalse(reloaded.auto_renew_enabled)
        self.assertFalse(reloaded.notifications_enabled)
        self.assertFalse(reloaded.popup_alerts_enabled)

    def test_corrupt_file_falls_back_to_defaults(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{ this is not valid json")

        with self.assertLogs("gspot.settings", level="WARNING") as logs:
            settings = Settings.load()
        self.assertTrue(settings.auto_renew_enabled)
        self.assertIn("using defaults", logs.output[0])

    def test_non_object_json_falls_back_to_defaults(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(["not", "an", "object"], f)

        with self.assertLogs("gspot.settings", level="WARNING"):
            settings = Settings.load()
        self.assertEqual(settings.check_interval_seconds, DEFAULT_CHECK_INTERVAL_SECONDS)

    def test_unknown_keys_are_ignored(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"auto_renew_enabled": False, "some_removed_key": 123}, f)

        settings = Settings.load()
        self.assertFalse(settings.auto_renew_enabled)

    def test_out_of_range_interval_is_clamped(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"check_interval_seconds": 1}, f)

        self.assertEqual(Settings.load().check_interval_seconds, MIN_CHECK_INTERVAL_SECONDS)

    def test_garbage_interval_type_falls_back(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"check_interval_seconds": "not a number"}, f)

        self.assertEqual(Settings.load().check_interval_seconds, DEFAULT_CHECK_INTERVAL_SECONDS)

    def test_save_creates_parent_directory(self):
        nested = os.path.join(self._tmp.name, "a", "b", "config.json")
        with patch("gspot.settings.get_config_path", return_value=nested):
            self.assertTrue(Settings().save())
            self.assertTrue(os.path.isfile(nested))

    def test_save_leaves_no_temp_files_behind(self):
        Settings().save()
        leftovers = [n for n in os.listdir(self._tmp.name) if n.startswith(".config-")]
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
