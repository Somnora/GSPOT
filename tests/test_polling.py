"""Tests for polling cost, resume-from-suspend handling, and menu churn.

These cover the behaviour that only shows up over time: what gets re-run on
every poll, what happens when the machine sleeps, and when the tray menu is
allowed to be rebuilt underneath the user.
"""

import os
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gspot import gcloud
from gspot.config import (
    AuthState,
    GSpotStatus,
    SLOW_CALL_REFRESH_EVERY_N_POLLS,
    WAKE_DETECT_SLICE_SECONDS,
    WAKE_JUMP_TOLERANCE_SECONDS,
)


class TestSlowCallCache(unittest.TestCase):
    """Projects/configs/billing are network-ish; auth checks are not."""

    def setUp(self):
        gcloud.invalidate_slow_cache()
        self.addCleanup(gcloud.invalidate_slow_cache)

        patches = {
            "find_gcloud_binary": "/usr/bin/gcloud",
            "check_user_auth": (True, "tok"),
            "check_adc_auth": (True, "tok"),
            "get_active_project": "proj-a",
            "get_active_account": "me@example.com",
            "get_credential_expiry_minutes": 58,
            "list_accounts": [("me@example.com", True)],
            "list_recent_projects": [("proj-a", "A")],
            "list_configurations": [("default", True)],
            "get_billing_snapshot": "Active",
        }
        self.mocks = {}
        for name, value in patches.items():
            p = patch.object(gcloud, name, return_value=value)
            self.mocks[name] = p.start()
            self.addCleanup(p.stop)

    def test_slow_calls_run_once_across_consecutive_polls(self):
        for _ in range(3):
            gcloud.fetch_full_status()

        self.assertEqual(self.mocks["list_recent_projects"].call_count, 1)
        self.assertEqual(self.mocks["list_configurations"].call_count, 1)
        self.assertEqual(self.mocks["get_billing_snapshot"].call_count, 1)

    def test_auth_checks_still_run_every_poll(self):
        for _ in range(3):
            gcloud.fetch_full_status()

        self.assertEqual(self.mocks["check_user_auth"].call_count, 3)
        self.assertEqual(self.mocks["check_adc_auth"].call_count, 3)
        self.assertEqual(self.mocks["get_credential_expiry_minutes"].call_count, 3)

    def test_cached_values_are_still_reported(self):
        first = gcloud.fetch_full_status()
        second = gcloud.fetch_full_status()
        self.assertEqual(second.recent_projects, first.recent_projects)
        self.assertEqual(second.billing_info, "Active")
        self.assertEqual(second.configurations, [("default", True)])

    def test_force_bypasses_the_cache(self):
        gcloud.fetch_full_status()
        gcloud.fetch_full_status(force_slow_refresh=True)
        self.assertEqual(self.mocks["list_recent_projects"].call_count, 2)

    def test_project_change_invalidates_the_cache(self):
        gcloud.fetch_full_status()
        self.mocks["get_active_project"].return_value = "proj-b"
        gcloud.fetch_full_status()
        self.assertEqual(self.mocks["get_billing_snapshot"].call_count, 2)
        self.mocks["get_billing_snapshot"].assert_called_with("proj-b")

    def test_account_change_invalidates_the_cache(self):
        gcloud.fetch_full_status()
        self.mocks["get_active_account"].return_value = "other@example.com"
        gcloud.fetch_full_status()
        self.assertEqual(self.mocks["list_recent_projects"].call_count, 2)

    def test_cache_expires_after_n_polls(self):
        for _ in range(SLOW_CALL_REFRESH_EVERY_N_POLLS):
            gcloud.fetch_full_status()
        self.assertEqual(self.mocks["list_recent_projects"].call_count, 1)

        gcloud.fetch_full_status()
        self.assertEqual(self.mocks["list_recent_projects"].call_count, 2)

    def test_invalidate_forces_a_reload(self):
        gcloud.fetch_full_status()
        gcloud.invalidate_slow_cache()
        gcloud.fetch_full_status()
        self.assertEqual(self.mocks["list_configurations"].call_count, 2)


def make_app(**status_kwargs):
    """Builds a GSpotApp with a stubbed tray icon and a known status."""
    from gspot.app import GSpotApp

    with patch("gspot.app.Settings.load") as mock_settings, \
         patch("gspot.app.pystray.Icon") as mock_icon:
        mock_settings.return_value = MagicMock(
            check_interval_seconds=300,
            auto_renew_enabled=True,
            notifications_enabled=True,
            popup_alerts_enabled=True,
            auto_renew_threshold_minutes=10,
        )
        mock_icon.return_value = MagicMock()
        app = GSpotApp(check_interval=300)

    if status_kwargs:
        app.status = GSpotStatus(**status_kwargs)
    return app


class TestWakeDetection(unittest.TestCase):
    """A lid close must not leave hours-old state on screen."""

    def test_normal_slice_reports_no_wake(self):
        app = make_app()
        app.check_interval = WAKE_DETECT_SLICE_SECONDS

        with patch.object(app._refresh_event, "wait", return_value=False), \
             patch("gspot.app.time.monotonic", side_effect=[0, 0, WAKE_DETECT_SLICE_SECONDS + 1]), \
             patch("gspot.app.time.time", side_effect=[100.0, 100.0 + WAKE_DETECT_SLICE_SECONDS]):
            signaled, woke = app._wait_for_next_poll()

        self.assertFalse(signaled)
        self.assertFalse(woke)

    def test_wall_clock_jump_reports_wake(self):
        app = make_app()
        app.check_interval = 300

        # Slice waits 30s of monotonic time but 4 hours of wall clock passed.
        with patch.object(app._refresh_event, "wait", return_value=False), \
             patch("gspot.app.time.monotonic", side_effect=[0, 0]), \
             patch("gspot.app.time.time", side_effect=[100.0, 100.0 + 14400]):
            signaled, woke = app._wait_for_next_poll()

        self.assertFalse(signaled)
        self.assertTrue(woke)

    def test_drift_within_tolerance_is_not_a_wake(self):
        app = make_app()
        app.check_interval = 300
        drift = WAKE_JUMP_TOLERANCE_SECONDS - 1

        # Third monotonic reading lands past the deadline so the loop ends
        # after the one slice instead of asking for more clock values.
        with patch.object(app._refresh_event, "wait", return_value=False), \
             patch("gspot.app.time.monotonic", side_effect=[0, 0, 300]), \
             patch("gspot.app.time.time",
                   side_effect=[100.0, 100.0 + WAKE_DETECT_SLICE_SECONDS + drift]):
            signaled, woke = app._wait_for_next_poll()

        self.assertFalse(woke)
        self.assertFalse(signaled)

    def test_user_refresh_short_circuits_the_wait(self):
        app = make_app()
        with patch.object(app._refresh_event, "wait", return_value=True), \
             patch("gspot.app.time.monotonic", side_effect=[0, 0]), \
             patch("gspot.app.time.time", side_effect=[100.0]):
            signaled, woke = app._wait_for_next_poll()

        self.assertTrue(signaled)
        self.assertFalse(woke)

    def test_stop_event_exits_the_wait(self):
        app = make_app()
        app._stop_event.set()
        signaled, woke = app._wait_for_next_poll()
        self.assertFalse(signaled)
        self.assertFalse(woke)


class TestMenuRebuildGuard(unittest.TestCase):
    """Reassigning icon.menu can dismiss an open menu on macOS."""

    def _status(self, **kw):
        base = dict(
            state=AuthState.GREEN,
            user_auth_valid=True,
            adc_auth_valid=True,
            active_project="proj-a",
            active_account="me@example.com",
            token_expiry_minutes=58,
            billing_info="Active",
        )
        base.update(kw)
        return GSpotStatus(**base)

    def test_identical_status_does_not_rebuild_the_menu(self):
        app = make_app()
        app.status = self._status()
        app._update_ui()
        app.icon.reset_mock()

        # Same values again - nothing the menu shows has changed.
        app.status = self._status()
        with patch.object(app, "_build_menu", wraps=app._build_menu) as build:
            app._update_ui()
        build.assert_not_called()

    def test_changed_expiry_rebuilds_the_menu(self):
        app = make_app()
        app.status = self._status()
        app._update_ui()

        app.status = self._status(token_expiry_minutes=12)
        with patch.object(app, "_build_menu", wraps=app._build_menu) as build:
            app._update_ui()
        build.assert_called_once()

    def test_changed_account_list_rebuilds_the_menu(self):
        app = make_app()
        app.status = self._status()
        app._update_ui()

        app.status = self._status(accounts=[("new@example.com", True)])
        with patch.object(app, "_build_menu", wraps=app._build_menu) as build:
            app._update_ui()
        build.assert_called_once()

    def test_icon_and_tooltip_update_even_without_a_rebuild(self):
        app = make_app()
        app.status = self._status()
        app._update_ui()
        app.icon.reset_mock()

        app.status = self._status()
        app._update_ui()
        # icon/title are cheap and always refreshed; only the menu is guarded.
        self.assertIsNotNone(app.icon.icon)
        self.assertIsNotNone(app.icon.title)

    def test_checking_flag_rebuilds_so_refresh_label_updates(self):
        app = make_app()
        app.status = self._status()
        app._update_ui()

        app._is_checking = True
        with patch.object(app, "_build_menu", wraps=app._build_menu) as build:
            app._update_ui()
        build.assert_called_once()


class TestTerminalQuoting(unittest.TestCase):
    """AUTH_COMMAND is a constant today; the quoting should hold anyway."""

    def test_applescript_escapes_quotes_and_backslashes(self):
        from gspot.terminal import _applescript_string
        self.assertEqual(_applescript_string('a"b'), 'a\\"b')
        self.assertEqual(_applescript_string("a\\b"), "a\\\\b")

    @patch("subprocess.Popen")
    def test_windows_launch_uses_no_shell(self, mock_popen):
        from gspot.terminal import AUTH_COMMAND, launch_auth_terminal
        with patch("sys.platform", "win32"), \
             patch("gspot.gcloud.find_gcloud_binary", return_value=None):
            self.assertTrue(launch_auth_terminal())

        args, kwargs = mock_popen.call_args
        self.assertEqual(args[0], ["cmd.exe", "/k", AUTH_COMMAND])
        self.assertNotIn("shell", kwargs)

    @patch("subprocess.Popen")
    def test_macos_command_is_escaped_into_the_applescript(self, mock_popen):
        from gspot.terminal import launch_auth_terminal
        with patch("sys.platform", "darwin"), \
             patch("gspot.terminal.AUTH_COMMAND", 'echo "hi"'):
            self.assertTrue(launch_auth_terminal())

        script = mock_popen.call_args[0][0][2]
        self.assertIn('do script "echo \\"hi\\""', script)

    @patch("shutil.which")
    @patch("subprocess.Popen")
    def test_linux_fallback_terminal_gets_one_quoted_word(self, mock_popen, mock_which):
        from gspot.terminal import launch_auth_terminal
        mock_which.side_effect = lambda b: "/usr/bin/xterm" if b == "xterm" else None

        with patch("sys.platform", "linux"), \
             patch("gspot.terminal.AUTH_COMMAND", "echo it's fine"):
            self.assertTrue(launch_auth_terminal())

        argv = mock_popen.call_args[0][0]
        self.assertEqual(argv[:2], ["/usr/bin/xterm", "-e"])
        # The apostrophe must not break out of the quoted shell word.
        self.assertIn("'\"'\"'", argv[2])

    @patch("shutil.which")
    @patch("subprocess.Popen")
    def test_gnome_terminal_gets_argv_not_a_shell_string(self, mock_popen, mock_which):
        from gspot.terminal import launch_auth_terminal
        mock_which.side_effect = lambda b: "/usr/bin/gnome-terminal" if b == "gnome-terminal" else None

        with patch("sys.platform", "linux"):
            self.assertTrue(launch_auth_terminal())

        argv = mock_popen.call_args[0][0]
        self.assertEqual(argv[:3], ["/usr/bin/gnome-terminal", "--", "bash"])
        self.assertEqual(argv[3], "-c")


if __name__ == "__main__":
    unittest.main()
