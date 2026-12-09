"""Menu bar countdown, native checkmarks, launch at login, interval/threshold
submenus, and the Switch Project ordering.

Nothing here writes outside a temp dir: autostart paths, the registry and
G-Spot's config dir are all redirected.
"""

import os
import plistlib
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pystray import Menu

from gspot import autostart
from gspot.config import (
    AUTO_RENEW_THRESHOLD_PRESETS_MINUTES,
    CHECK_INTERVAL_PRESETS_SECONDS,
    PROJECT_MRU_LIMIT,
    RECENT_PROJECTS_LIMIT,
    AuthState,
    GSpotStatus,
)
from gspot.gcloud import list_recent_projects
from gspot.settings import Settings
from tests.helpers import isolate_config_dir
from tests.test_polling import make_app

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def walk(menu):
    """Every MenuItem in a pystray Menu, submenus included."""
    for item in menu.items:
        yield item
        if item.submenu:
            yield from walk(item.submenu)


def submenu(menu, text):
    for item in menu.items:
        if item.text == text:
            return item.submenu
    raise AssertionError(f"no submenu {text!r} in {[i.text for i in menu.items]}")


def item_named(items, text):
    for item in items:
        if item.text == text:
            return item
    raise AssertionError(f"no item {text!r} in {[i.text for i in items]}")


def texts(items):
    return [item.text for item in items]


# ------------------------------------------------------------------ countdown


class TestCountdownText(unittest.TestCase):

    NOW = datetime(2026, 12, 9, 12, 0, 0)

    def _text(self, minutes, state=AuthState.GREEN, checked_ago=0):
        status = GSpotStatus(
            state=state,
            token_expiry_minutes=minutes,
            last_checked=self.NOW - timedelta(minutes=checked_ago),
        )
        return status.menubar_countdown(now=self.NOW)

    def test_minutes_then_hours(self):
        self.assertEqual(self._text(48), " 48m")
        self.assertEqual(self._text(59), " 59m")
        self.assertEqual(self._text(60), " 1h")
        self.assertEqual(self._text(125), " 2h")

    def test_counts_down_between_polls(self):
        self.assertEqual(self._text(48, checked_ago=10), " 38m")
        self.assertEqual(self._text(48, checked_ago=48), " EXP")
        self.assertEqual(self._text(48, checked_ago=300), " EXP")

    def test_clock_skew_never_adds_time(self):
        self.assertEqual(self._text(48, checked_ago=-30), " 48m")

    def test_matches_the_menu_right_after_a_poll(self):
        status = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=48, last_checked=self.NOW)
        self.assertEqual(status.menubar_countdown(now=self.NOW + timedelta(seconds=2)), " 48m")
        self.assertEqual(status.menubar_countdown(now=self.NOW + timedelta(seconds=61)), " 47m")

    def test_states(self):
        self.assertEqual(self._text(48, state=AuthState.RED), " EXP")
        self.assertEqual(self._text(None, state=AuthState.OFFLINE), " OFF")
        self.assertEqual(self._text(None, state=AuthState.SEARCHING), "")
        self.assertEqual(self._text(None, state=AuthState.GREEN), "")
        self.assertEqual(self._text(0), " EXP")

    def test_yellow_still_counts_down(self):
        self.assertEqual(self._text(30, state=AuthState.YELLOW), " 30m")


class TestMenubarTitle(unittest.TestCase):

    def setUp(self):
        p = patch("sys.platform", "darwin")
        p.start()
        self.addCleanup(p.stop)
        self.app = make_app(state=AuthState.GREEN, token_expiry_minutes=48, last_checked=datetime.now())
        self.app.settings.show_menubar_countdown = True
        self.button = self.app.icon._status_item.button.return_value

    def test_shows_time_left_beside_the_icon(self):
        self.app._apply_ui()
        self.button.setTitle_.assert_called_once_with(" 48m")
        self.button.setImagePosition_.assert_called_once_with(2)  # NSImageLeft

    def test_only_touches_the_status_item_when_the_text_changes(self):
        self.app._apply_ui()
        self.app._apply_ui()
        self.assertEqual(self.button.setTitle_.call_count, 1)

        self.app.status = GSpotStatus(state=AuthState.OFFLINE)
        self.app._apply_ui()
        self.assertEqual(self.button.setTitle_.call_args[0][0], " OFF")

    def test_switching_off_restores_icon_only(self):
        self.app._apply_ui()
        self.app.settings.show_menubar_countdown = False
        self.app._apply_ui()
        self.button.setTitle_.assert_called_with("")
        self.button.setImagePosition_.assert_called_with(1)  # NSImageOnly

    def test_disabled_means_untouched(self):
        self.app.settings.show_menubar_countdown = False
        self.app._apply_ui()
        self.button.setTitle_.assert_not_called()

    def test_not_on_other_platforms(self):
        with patch("sys.platform", "win32"):
            self.app._apply_ui()
        self.button.setTitle_.assert_not_called()

    def test_background_updates_are_marshalled_to_the_main_thread(self):
        queued = []
        with patch("gspot.app._call_on_main_thread", side_effect=queued.append):
            t = threading.Thread(target=self.app._update_ui)
            t.start()
            t.join(5)
        self.button.setTitle_.assert_not_called()
        self.assertEqual(len(queued), 1)

        queued[0]()  # what the main run loop would do
        self.button.setTitle_.assert_called_once_with(" 48m")

    def test_toggle_flips_saves_and_redraws(self):
        self.app._on_toggle_countdown()
        self.assertFalse(self.app.settings.show_menubar_countdown)
        self.app.settings.save.assert_called_once_with()

    def test_ticker_redraws_only_while_enabled(self):
        ticks = []
        three = threading.Event()

        def tick():
            ticks.append(1)
            if len(ticks) >= 3:
                three.set()

        with patch("gspot.app.COUNTDOWN_TICK_SECONDS", 0.01), \
             patch.object(self.app, "_update_ui", side_effect=tick):
            t = threading.Thread(target=self.app._countdown_loop)
            t.start()
            self.assertTrue(three.wait(5), "ticker never redrew")

            self.app.settings.show_menubar_countdown = False
            threading.Event().wait(0.05)  # let any tick already past the check finish
            seen = len(ticks)
            threading.Event().wait(0.1)
            self.assertEqual(len(ticks), seen, "kept redrawing while switched off")

            self.app._stop_event.set()
            t.join(5)
        self.assertFalse(t.is_alive())

    def test_toggle_only_offered_on_macos(self):
        self.assertIn("Show Time Left in Menu Bar", texts(self.app._build_preferences_items()))
        for platform in ("win32", "linux"):
            with patch("sys.platform", platform):
                self.assertNotIn("Show Time Left in Menu Bar", texts(self.app._build_preferences_items()))


# ------------------------------------------------------------------ checkmarks


class TestNativeCheckmarks(unittest.TestCase):

    def setUp(self):
        self.app = make_app(
            active_project="proj-a",
            recent_projects=[("proj-a", "A"), ("proj-b", "B")],
            configurations=[("default", False), ("staging", True)],
            accounts=[("me@example.com", True), ("other@example.com", False)],
        )

    def test_no_text_checkboxes_remain(self):
        for item in walk(self.app._build_menu()):
            for marker in ("[ON]", "[OFF]", "[x]"):
                self.assertNotIn(marker, item.text)
            self.assertFalse(item.text.startswith("    "), item.text)

    def test_preference_toggles_reflect_settings(self):
        s = self.app.settings
        s.auto_renew_enabled, s.notifications_enabled = True, False
        s.popup_alerts_enabled, s.auto_sync_adc_quota_project = True, False
        prefs = self.app._build_preferences_items()
        self.assertIs(item_named(prefs, "Auto-Renew Tokens").checked, True)
        self.assertIs(item_named(prefs, "Desktop Notifications").checked, False)
        self.assertIs(item_named(prefs, "Popup on Auth Loss").checked, True)
        self.assertIs(item_named(prefs, "Auto-Sync ADC Quota on Project Switch").checked, False)

    def test_profiles_and_accounts_check_the_active_one(self):
        tools = submenu(self.app._build_menu(), "Developer & Agent Tools")
        profiles = submenu(tools, "Switch SDK Profile / Config").items
        self.assertEqual([(i.text, i.checked) for i in profiles], [("default", False), ("staging", True)])
        accounts = submenu(tools, "Switch Account").items
        self.assertEqual(
            [(i.text, i.checked) for i in accounts],
            [("me@example.com", True), ("other@example.com", False)],
        )

    def test_quick_link_customizer_uses_checkmarks(self):
        self.app.settings.quick_links = ["iam"]
        links = submenu(self.app._build_menu(), "GCP Quick Links")
        customize = submenu(links, "⚙ Customize Quick Links").items
        checked = [i.text for i in customize if i.checked]
        self.assertEqual(len(checked), 1)

    def test_clicking_a_checkmarked_toggle_still_toggles(self):
        item = item_named(self.app._build_preferences_items(), "Auto-Renew Tokens")
        before = self.app.settings.auto_renew_enabled
        with patch.object(self.app.notifier, "send_notification"):
            item(None)
        self.assertEqual(self.app.settings.auto_renew_enabled, not before)


# ------------------------------------------------------------------ interval / threshold


class TestCheckIntervalMenu(unittest.TestCase):

    def setUp(self):
        self.app = make_app()
        self.app.check_interval = 300

    def _items(self):
        prefs = self.app._build_preferences_items()
        return item_named(prefs, "Check Interval").submenu.items

    def test_presets_with_the_current_one_checked(self):
        items = self._items()
        self.assertEqual(
            texts(items),
            ["Every 1 minute", "Every 2 minutes", "Every 5 minutes", "Every 10 minutes", "Every 15 minutes"],
        )
        self.assertEqual([i.checked for i in items], [False, False, True, False, False])
        self.assertEqual(len(CHECK_INTERVAL_PRESETS_SECONDS), 5)

    def test_choosing_applies_and_saves(self):
        self.app.settings.check_interval_seconds = 300
        self.app.settings.save.side_effect = lambda: True
        item_named(self._items(), "Every 2 minutes")(None)
        self.assertEqual(self.app.settings.check_interval_seconds, 120)
        self.assertEqual(self.app.check_interval, 120)
        self.app.settings.save.assert_called_once_with()

    def test_a_non_preset_interval_shows_as_custom(self):
        self.app.check_interval = 45
        custom = self._items()[-1]
        self.assertEqual(custom.text, "Custom: every 45 seconds")
        self.assertTrue(custom.checked)
        self.assertFalse(custom.enabled)

    def test_new_interval_applies_to_the_wait_in_progress(self):
        self.app.check_interval = 900
        waits = []

        def first_slice(timeout):
            waits.append(timeout)
            self.app.check_interval = 60  # user picks 1 minute mid-wait
            return False

        with patch.object(self.app._refresh_event, "wait", side_effect=first_slice), \
             patch("gspot.app.time.monotonic", side_effect=[0, 0, 61]), \
             patch("gspot.app.time.time", side_effect=[100.0, 130.0]):
            self.assertEqual(self.app._wait_for_next_poll(), (False, False))
        self.assertEqual(len(waits), 1, "kept waiting on the old 15-minute interval")


class TestThresholdMenu(unittest.TestCase):

    def setUp(self):
        self.app = make_app(state=AuthState.GREEN, token_expiry_minutes=14)
        self.app.settings.auto_renew_threshold_minutes = 10
        self.app.settings.auto_renew_enabled = True

    def _items(self):
        return item_named(self.app._build_preferences_items(), "Auto-Renew Threshold").submenu.items

    def test_presets_with_the_current_one_checked(self):
        items = self._items()
        self.assertEqual(
            texts(items),
            [f"When {m} minutes remain" for m in AUTO_RENEW_THRESHOLD_PRESETS_MINUTES],
        )
        self.assertEqual([i.checked for i in items], [False, True, False, False])

    def test_choosing_saves_and_reevaluates_now_under_the_check_lock(self):
        evaluated = threading.Event()
        held = []

        def fake_renew():
            probe = threading.Thread(
                target=lambda: held.append(not self.app._check_lock.acquire(blocking=False))
            )
            probe.start()
            probe.join()
            evaluated.set()

        with patch.object(self.app, "_maybe_auto_renew", side_effect=fake_renew):
            item_named(self._items(), "When 15 minutes remain")(None)
            self.assertTrue(evaluated.wait(5), "threshold change was not applied straight away")

        self.assertEqual(self.app.settings.auto_renew_threshold_minutes, 15)
        self.app.settings.save.assert_called_once_with()
        self.assertEqual(held, [True])

    def test_disabled_while_auto_renew_is_off(self):
        self.app.settings.auto_renew_enabled = False
        threshold = item_named(self.app._build_preferences_items(), "Auto-Renew Threshold")
        self.assertFalse(threshold.enabled)

    def test_custom_value(self):
        self.app.settings.auto_renew_threshold_minutes = 7
        custom = self._items()[-1]
        self.assertEqual(custom.text, "Custom: when 7 minutes remain")
        self.assertTrue(custom.checked)


# ------------------------------------------------------------------ projects


class TestRecentProjectsListing(unittest.TestCase):

    @patch("gspot.gcloud.run_gcloud_command", return_value=(0, "[]", ""))
    def test_newest_twenty_five(self, mock_cmd):
        list_recent_projects()
        args = mock_cmd.call_args[0][0]
        self.assertIn("--sort-by=~createTime", args)
        self.assertIn(f"--limit={RECENT_PROJECTS_LIMIT}", args)
        self.assertEqual(RECENT_PROJECTS_LIMIT, 25)


class TestSwitchProjectOrdering(unittest.TestCase):

    def _items(self, active, mru, listed):
        app = make_app(active_project=active, recent_projects=listed)
        app.settings.recent_projects_mru = mru
        return app, app._build_project_items()

    def test_active_then_recently_used_then_newest(self):
        _, items = self._items(
            active="daily",
            mru=["daily", "weekly", "old-favourite"],
            listed=[("brand-new", "Brand New"), ("weekly", "Weekly"), ("daily", "Daily"), ("other", "other")],
        )
        self.assertEqual(
            ["---" if i is Menu.SEPARATOR else i.text for i in items],
            ["daily (Daily)", "weekly (Weekly)", "old-favourite", "---", "brand-new (Brand New)", "other"],
        )

    def test_only_the_active_project_is_checked(self):
        _, items = self._items("b", ["a"], [("a", "a"), ("b", "b"), ("c", "c")])
        self.assertEqual([(i.text, i.checked) for i in items if i is not Menu.SEPARATOR],
                         [("b", True), ("a", False), ("c", False)])

    def test_no_pinned_group_without_an_active_project_or_history(self):
        _, items = self._items("N/A", [], [("a", "a"), ("b", "b")])
        self.assertEqual(texts(items), ["a", "b"])

    def test_nothing_to_show(self):
        _, items = self._items("N/A", [], [])
        self.assertEqual(texts(items), ["No recent projects found"])
        self.assertFalse(items[0].enabled)

    def test_clicking_switches(self):
        app, items = self._items("a", [], [("a", "a"), ("b", "b")])
        with patch.object(app, "_on_switch_project") as switch:
            item_named(items, "b")(None)
        switch.assert_called_once_with("b")


class TestProjectMru(unittest.TestCase):

    def test_remember_moves_to_front_and_caps(self):
        s = Settings()
        for pid in ["a", "b", "c"]:
            self.assertTrue(s.remember_project(pid))
        self.assertEqual(s.recent_projects_mru, ["c", "b", "a"])
        self.assertTrue(s.remember_project("a"))
        self.assertEqual(s.recent_projects_mru, ["a", "c", "b"])
        self.assertFalse(s.remember_project("a"))
        for i in range(PROJECT_MRU_LIMIT + 3):
            s.remember_project(f"p{i}")
        self.assertEqual(len(s.recent_projects_mru), PROJECT_MRU_LIMIT)

    def test_placeholders_are_not_remembered(self):
        s = Settings()
        for bogus in (None, "", "N/A", "Searching..."):
            self.assertFalse(s.remember_project(bogus))
        self.assertEqual(s.recent_projects_mru, [])

    def test_normalize_cleans_hand_edited_lists(self):
        s = Settings(recent_projects_mru=["a", 3, "N/A", "a", " b ", None] + [f"x{i}" for i in range(20)])
        s.normalize()
        self.assertEqual(s.recent_projects_mru[:2], ["a", "b"])
        self.assertEqual(len(s.recent_projects_mru), PROJECT_MRU_LIMIT)
        s = Settings(recent_projects_mru="not-a-list")
        s.normalize()
        self.assertEqual(s.recent_projects_mru, [])

    def test_survives_a_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp, patch("gspot.settings.get_config_dir", return_value=tmp):
            s = Settings()
            s.remember_project("kept")
            s.save()
            self.assertEqual(Settings.load().recent_projects_mru, ["kept"])


class TestMruRecording(unittest.TestCase):

    def setUp(self):
        isolate_config_dir(self)
        from gspot.app import GSpotApp
        with patch("gspot.settings.Settings.load", return_value=Settings()), \
             patch("gspot.app.get_tray_icon"), \
             patch("gspot.app.pystray.Icon"), \
             patch("gspot.app.autostart.is_enabled", return_value=False):
            self.app = GSpotApp(check_interval=60)

    def _switch(self, result):
        done = threading.Event()
        with patch("gspot.app.set_active_project", return_value=result), \
             patch.object(self.app.notifier, "send_notification"), \
             patch.object(self.app, "trigger_refresh", side_effect=done.set):
            self.app._on_switch_project("chosen")
            self.assertTrue(done.wait(5))

    def test_successful_switch_is_remembered_and_saved(self):
        self._switch((True, "ok"))
        self.assertEqual(self.app.settings.recent_projects_mru, ["chosen"])
        self.assertEqual(Settings.load().recent_projects_mru, ["chosen"])

    def test_failed_switch_is_not_remembered(self):
        self._switch((False, "ERROR: denied"))
        self.assertEqual(self.app.settings.recent_projects_mru, [])

    def test_a_poll_remembers_projects_switched_outside_gspot(self):
        with patch("gspot.app.fetch_full_status",
                   return_value=GSpotStatus(state=AuthState.GREEN, active_project="from-cli")), \
             patch.object(self.app.notifier, "handle_state_transition"), \
             patch.object(self.app, "_maybe_auto_renew"):
            self.app._run_check()
        self.assertEqual(self.app.settings.recent_projects_mru, ["from-cli"])

    def test_unchanged_project_does_not_rewrite_the_file(self):
        self.app.settings.remember_project("same")
        with patch.object(self.app.settings, "save") as save:
            self.app._remember_project("same")
        save.assert_not_called()


# ------------------------------------------------------------------ autostart


class AutostartSandbox(unittest.TestCase):
    """Redirects every autostart location into a temp dir."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name
        self.plist_path = os.path.join(self.dir, "LaunchAgents", "com.somnora.gspot.plist")
        for target, kwargs in (
            ("gspot.autostart.launch_agent_path", {"return_value": self.plist_path}),
            ("gspot.autostart.launch_command", {"return_value": ["/Applications/G-Spot.app/Contents/MacOS/G-Spot"]}),
            ("subprocess.run", {"side_effect": AssertionError("autostart must not run commands")}),
        ):
            p = patch(target, **kwargs)
            p.start()
            self.addCleanup(p.stop)

    def platform(self, name):
        p = patch("sys.platform", name)
        p.start()
        self.addCleanup(p.stop)


class TestMacLaunchAgent(AutostartSandbox):

    def setUp(self):
        super().setUp()
        self.platform("darwin")

    def test_enable_writes_a_launch_agent(self):
        ok, _ = autostart.enable()
        self.assertTrue(ok)
        with open(self.plist_path, "rb") as f:
            plist = plistlib.load(f)
        self.assertEqual(plist["Label"], "com.somnora.gspot")
        self.assertEqual(plist["ProgramArguments"], ["/Applications/G-Spot.app/Contents/MacOS/G-Spot"])
        self.assertIs(plist["RunAtLoad"], True)
        # Restarted after a crash or a kill, but Quit (exit 0) stays quit.
        self.assertEqual(plist["KeepAlive"], {"SuccessfulExit": False})
        self.assertEqual(plist["LimitLoadToSessionType"], "Aqua")
        self.assertTrue(autostart.is_enabled())

    def test_disable_removes_it_and_is_idempotent(self):
        autostart.enable()
        self.assertEqual(autostart.disable()[0], True)
        self.assertFalse(os.path.exists(self.plist_path))
        self.assertEqual(autostart.disable()[0], True)
        self.assertFalse(autostart.is_enabled())

    def test_refuses_to_register_a_copy_inside_the_disk_image(self):
        dmg = ["/Volumes/G-Spot/G-Spot.app/Contents/MacOS/G-Spot"]
        with patch.object(sys, "frozen", True, create=True), \
             patch("gspot.autostart.launch_command", return_value=dmg), \
             patch("gspot.autostart._on_read_only_volume", return_value=True):
            ok, message = autostart.enable()
        self.assertFalse(ok)
        self.assertIn("Applications", message)
        self.assertFalse(os.path.exists(self.plist_path))

    def test_refuses_a_translocated_copy(self):
        translocated = ["/private/var/folders/x/AppTranslocation/ABC/d/G-Spot.app/Contents/MacOS/G-Spot"]
        with patch.object(sys, "frozen", True, create=True), \
             patch("gspot.autostart.launch_command", return_value=translocated):
            self.assertFalse(autostart.enable()[0])

    def test_a_source_checkout_on_an_external_drive_is_fine(self):
        with patch("gspot.autostart.launch_command", return_value=["/usr/bin/python3", "/Volumes/Work/G_Spot/main.py"]):
            self.assertTrue(autostart.enable()[0])


class TestLinuxAutostart(AutostartSandbox):

    def setUp(self):
        super().setUp()
        self.platform("linux")
        p = patch.dict(os.environ, {"XDG_CONFIG_HOME": self.dir})
        p.start()
        self.addCleanup(p.stop)

    def test_enable_writes_a_desktop_entry(self):
        with patch("gspot.autostart.launch_command", return_value=["/usr/bin/python3", "/opt/g spot/main.py"]):
            self.assertTrue(autostart.enable()[0])
        path = os.path.join(self.dir, "autostart", "gspot.desktop")
        with open(path, encoding="utf-8") as f:
            entry = f.read()
        self.assertIn("[Desktop Entry]\nType=Application\n", entry)
        self.assertIn('Exec=/usr/bin/python3 "/opt/g spot/main.py"\n', entry)
        self.assertIn("Terminal=false", entry)
        self.assertTrue(autostart.is_enabled())
        autostart.disable()
        self.assertFalse(os.path.exists(path))

    def test_exec_quoting_follows_the_desktop_entry_spec(self):
        quote = autostart._desktop_exec_arg
        self.assertEqual(quote("/usr/bin/python3"), "/usr/bin/python3")
        self.assertEqual(quote("/x/100%/a"), "/x/100%%/a")
        self.assertEqual(quote("/my apps/main.py"), '"/my apps/main.py"')
        # Inside quotes: \" \$ \` \\ ; then every backslash doubled again.
        self.assertEqual(quote('/x/$HOME "q"\\b'), '"/x/\\\\$HOME \\\\"q\\\\"\\\\\\\\b"')


class FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self):
        self.values = {}

    class _Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def CreateKey(self, root, path):
        self.path = path
        return self._Key()

    def OpenKey(self, root, path, *args):
        return self._Key()

    def SetValueEx(self, key, name, reserved, kind, value):
        self.values[name] = (kind, value)

    def QueryValueEx(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name][1], self.values[name][0]

    def DeleteValue(self, key, name):
        if name not in self.values:
            raise FileNotFoundError(name)
        del self.values[name]


class TestWindowsRunKey(AutostartSandbox):

    def setUp(self):
        super().setUp()
        self.platform("win32")
        self.reg = FakeWinreg()
        p = patch("gspot.autostart._winreg", return_value=self.reg)
        p.start()
        self.addCleanup(p.stop)

    def test_enable_writes_a_quoted_command_line(self):
        exe = "C:\\Program Files\\G-Spot\\GSPOT.exe"
        with patch("gspot.autostart.launch_command", return_value=[exe]):
            self.assertTrue(autostart.enable()[0])
        self.assertEqual(self.reg.path, r"Software\Microsoft\Windows\CurrentVersion\Run")
        self.assertEqual(self.reg.values["G-Spot"], (FakeWinreg.REG_SZ, f'"{exe}"'))
        self.assertTrue(autostart.is_enabled())

    def test_disable_deletes_the_value_and_tolerates_absence(self):
        autostart.enable()
        self.assertTrue(autostart.disable()[0])
        self.assertNotIn("G-Spot", self.reg.values)
        self.assertTrue(autostart.disable()[0])
        self.assertFalse(autostart.is_enabled())


class TestLaunchCommand(unittest.TestCase):

    def test_frozen_build_runs_itself(self):
        with patch.object(sys, "frozen", True, create=True), \
             patch.object(sys, "executable", "/Applications/G-Spot.app/Contents/MacOS/G-Spot"):
            self.assertEqual(autostart.launch_command(), ["/Applications/G-Spot.app/Contents/MacOS/G-Spot"])

    def test_source_checkout_runs_main_py(self):
        with patch("sys.platform", "darwin"):
            argv = autostart.launch_command()
        self.assertEqual(argv, [sys.executable, os.path.join(REPO_ROOT, "main.py")])

    def test_installed_package_runs_the_module(self):
        with patch("sys.platform", "linux"), patch("gspot.autostart.os.path.isfile", return_value=False):
            self.assertEqual(autostart.launch_command(), [sys.executable, "-m", "gspot"])

    def test_windows_prefers_pythonw(self):
        real_isfile = os.path.isfile
        with patch("sys.platform", "win32"), \
             patch("gspot.autostart.os.path.isfile",
                   side_effect=lambda p: p.endswith("pythonw.exe") or real_isfile(p)):
            argv = autostart.launch_command()
        self.assertTrue(argv[0].endswith("pythonw.exe"), argv)

    def test_python_m_gspot_works(self):
        proc = subprocess.run(
            [sys.executable, "-m", "gspot", "--version"],
            capture_output=True, text=True, timeout=60, cwd=REPO_ROOT,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("G-Spot v", proc.stdout)


class TestLaunchAtLoginToggle(unittest.TestCase):

    def setUp(self):
        self.app = make_app()
        self.app._launch_at_login = False
        p = patch.object(self.app.notifier, "send_notification")
        self.notify = p.start()
        self.addCleanup(p.stop)

    def test_turning_on(self):
        with patch("gspot.app.autostart.enable", return_value=(True, "will start")) as enable, \
             patch("gspot.app.autostart.is_enabled", return_value=True):
            self.app._on_toggle_launch_at_login()
        enable.assert_called_once_with()
        self.assertTrue(self.app._launch_at_login)
        self.assertIn("Launch at Login On", self.notify.call_args[0][0])
        item = item_named(self.app._build_preferences_items(), "Launch at Login")
        self.assertTrue(item.checked)

    def test_turning_off(self):
        self.app._launch_at_login = True
        with patch("gspot.app.autostart.disable", return_value=(True, "no longer")) as disable, \
             patch("gspot.app.autostart.is_enabled", return_value=False):
            self.app._on_toggle_launch_at_login()
        disable.assert_called_once_with()
        self.assertFalse(self.app._launch_at_login)
        self.assertIn("Launch at Login Off", self.notify.call_args[0][0])

    def test_failure_is_reported_even_with_banners_off(self):
        with patch("gspot.app.autostart.enable", return_value=(False, "Move G-Spot to Applications")), \
             patch("gspot.app.autostart.is_enabled", return_value=False):
            self.app._on_toggle_launch_at_login()
        self.assertFalse(self.app._launch_at_login)
        title, message = self.notify.call_args[0][:2]
        self.assertIn("Not Changed", title)
        self.assertIn("Applications", message)
        self.assertTrue(self.notify.call_args.kwargs["force"])

    def test_state_changes_rebuild_the_menu(self):
        before = self.app._menu_signature()
        self.app._launch_at_login = True
        self.assertNotEqual(before, self.app._menu_signature())


if __name__ == "__main__":
    unittest.main()
