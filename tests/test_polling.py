"""Tests for polling cost, resume-from-suspend handling, and menu churn.

These cover the behaviour that only shows up over time: what gets re-run on
every poll, what happens when the machine sleeps, and when the tray menu is
allowed to be rebuilt underneath the user.
"""

import os
import subprocess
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
            # No config-helper: project/account/auth come from the per-field
            # fallbacks below, which these tests drive directly.
            "_run_config_helper": None,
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

    def _sign_out(self):
        self.mocks["check_user_auth"].return_value = (False, None)
        self.mocks["check_adc_auth"].return_value = (False, None)

    def _sign_in(self):
        self.mocks["check_user_auth"].return_value = (True, "tok")
        self.mocks["check_adc_auth"].return_value = (True, "tok")

    def test_signing_in_refreshes_the_cache_on_the_next_poll(self):
        # Regression: the key ignored auth, so the "Auth required" placeholder
        # read while signed out was served for five more polls after login.
        self._sign_out()
        with patch.object(gcloud, "is_network_reachable", return_value=True):
            signed_out = gcloud.fetch_full_status()
        self.assertEqual(signed_out.billing_info, "Auth required")
        self.assertEqual(signed_out.recent_projects, [])

        self._sign_in()
        signed_in = gcloud.fetch_full_status()
        self.assertEqual(signed_in.billing_info, "Active")
        self.assertEqual(signed_in.recent_projects, [("proj-a", "A")])
        self.assertEqual(self.mocks["list_recent_projects"].call_count, 1)

    def test_configurations_are_listed_while_signed_out(self):
        # An expired profile is exactly when you need to switch profiles.
        self._sign_out()
        self.mocks["list_configurations"].return_value = [("default", False), ("work", True)]
        with patch.object(gcloud, "is_network_reachable", return_value=True):
            status = gcloud.fetch_full_status()

        self.mocks["list_configurations"].assert_called_once_with()
        self.assertEqual(status.configurations, [("default", False), ("work", True)])
        self.mocks["list_recent_projects"].assert_not_called()
        self.mocks["get_billing_snapshot"].assert_not_called()

    def test_transient_billing_error_is_retried_next_poll(self):
        self.mocks["get_billing_snapshot"].return_value = gcloud.BILLING_STATUS_UNAVAILABLE
        first = gcloud.fetch_full_status()
        self.assertEqual(first.billing_info, gcloud.BILLING_STATUS_UNAVAILABLE)

        self.mocks["get_billing_snapshot"].return_value = "Active"
        second = gcloud.fetch_full_status()
        self.assertEqual(second.billing_info, "Active")
        self.assertEqual(self.mocks["get_billing_snapshot"].call_count, 2)
        # Only billing is retried; the rest stays cached.
        self.assertEqual(self.mocks["list_recent_projects"].call_count, 1)
        self.assertEqual(self.mocks["list_configurations"].call_count, 1)

        # Once it succeeds it is cached like everything else.
        gcloud.fetch_full_status()
        self.assertEqual(self.mocks["get_billing_snapshot"].call_count, 2)

    def test_definitive_billing_answers_are_cached(self):
        self.mocks["get_billing_snapshot"].return_value = "Access Restricted (No IAM)"
        for _ in range(3):
            gcloud.fetch_full_status()
        self.assertEqual(self.mocks["get_billing_snapshot"].call_count, 1)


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
            # Explicit: a bare MagicMock attribute is truthy, which would make
            # every project switch also run `set-quota-project` for real.
            auto_sync_adc_quota_project=False,
            show_menubar_countdown=False,
            notify_on_auto_renew=False,
            recent_projects_mru=[],
            quick_links=[],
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

    def test_unchanged_status_does_not_reassign_icon_or_tooltip(self):
        # Assigning icon.icon re-encodes the image and pushes it to the status
        # item; doing that every poll for an unchanged state is pure churn.
        app = make_app()
        app.status = self._status()
        app._update_ui()

        app.icon = RecordingIcon()
        app.status = self._status()
        app._update_ui()
        self.assertEqual(app.icon.writes, [])

    def test_state_change_reassigns_icon_and_tooltip(self):
        app = make_app()
        app.status = self._status()
        app._update_ui()

        app.icon = RecordingIcon()
        app.status = self._status(state=AuthState.RED, user_auth_valid=False, adc_auth_valid=False)
        app._update_ui()
        self.assertIn("icon", app.icon.writes)
        self.assertIn("title", app.icon.writes)
        self.assertEqual(app.icon.values["title"], app.status.tooltip)

    def test_tooltip_only_change_does_not_reassign_icon(self):
        app = make_app()
        app.status = self._status()
        app._update_ui()

        app.icon = RecordingIcon()
        app.status = self._status(active_project="proj-b")
        app._update_ui()
        self.assertIn("title", app.icon.writes)
        self.assertNotIn("icon", app.icon.writes)

    def test_checking_flag_rebuilds_so_refresh_label_updates(self):
        app = make_app()
        app.status = self._status()
        app._update_ui()

        app._is_checking = True
        with patch.object(app, "_build_menu", wraps=app._build_menu) as build:
            app._update_ui()
        build.assert_called_once()

    def _poll(self, app, show_progress):
        with patch("gspot.app.fetch_full_status", return_value=self._status()), \
             patch.object(app.notifier, "handle_state_transition"), \
             patch.object(app, "_maybe_auto_renew"), \
             patch.object(app, "_build_menu", wraps=app._build_menu) as build:
            app._run_check(show_progress=show_progress)
        return build

    def test_background_poll_with_unchanged_status_does_not_rebuild(self):
        # Regression: every poll flipped _is_checking True then False, and the
        # flag is in the menu signature, so the menu was rebuilt twice per poll
        # even when nothing changed - dismissing it if it was open.
        app = make_app()
        app.status = self._status()
        app._update_ui()

        build = self._poll(app, show_progress=False)
        build.assert_not_called()
        self.assertFalse(app._is_checking)

    def test_user_triggered_poll_shows_checking_then_clears_it(self):
        app = make_app()
        app.status = self._status()
        app._update_ui()

        build = self._poll(app, show_progress=True)
        self.assertEqual(build.call_count, 2)
        self.assertFalse(app._is_checking)

    def _run_worker(self, wait_results):
        app = make_app()
        results = list(wait_results)

        def fake_wait():
            if not results:
                app._stop_event.set()
                return False, False
            return results.pop(0)

        with patch.object(app, "_wait_for_next_poll", side_effect=fake_wait), \
             patch.object(app, "_run_check") as run_check:
            app._worker_loop()
        return run_check.call_args_list

    def test_worker_only_shows_progress_for_user_refreshes(self):
        calls = self._run_worker([(False, False), (False, True), (True, False)])
        # startup, timer poll, wake-from-suspend, user refresh
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[0].kwargs, {"force_slow_refresh": True})
        self.assertEqual(calls[1].kwargs, {"force_slow_refresh": False, "show_progress": False})
        self.assertEqual(calls[2].kwargs, {"force_slow_refresh": True, "show_progress": False})
        self.assertEqual(calls[3].kwargs, {"force_slow_refresh": True, "show_progress": True})


class RecordingIcon:
    """Stands in for pystray.Icon and records which attributes were assigned."""

    def __init__(self):
        object.__setattr__(self, "writes", [])
        object.__setattr__(self, "values", {})

    def __setattr__(self, name, value):
        self.writes.append(name)
        self.values[name] = value
        object.__setattr__(self, name, value)


class TestIconCache(unittest.TestCase):

    def test_each_state_is_rendered_once(self):
        from gspot import icons
        icons.get_tray_icon.cache_clear()
        self.addCleanup(icons.get_tray_icon.cache_clear)
        with patch.object(icons, "create_tray_icon", wraps=icons.create_tray_icon) as render:
            first = icons.get_tray_icon(AuthState.GREEN)
            second = icons.get_tray_icon(AuthState.GREEN)
            icons.get_tray_icon(AuthState.RED)
        self.assertIs(first, second)
        self.assertEqual(render.call_count, 2)


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipUnless(sys.platform == "darwin", "the Retina patch only applies on macOS")
class TestRetinaPatch(unittest.TestCase):
    """The pystray patch must not happen as an import side effect, and only once."""

    def test_patch_is_applied_by_the_app_not_by_import_and_only_once(self):
        code = (
            "import pystray._darwin as d\n"
            "original = d.Icon._assert_image\n"
            "import gspot.app as app\n"
            "print('after import:', d.Icon._assert_image is original)\n"
            "app._patch_pystray_retina()\n"
            "first = d.Icon._assert_image\n"
            "app._patch_pystray_retina()\n"
            "print('patched:', first is not original)\n"
            "print('idempotent:', d.Icon._assert_image is first)\n"
        )
        env = dict(os.environ, PYTHONPATH=REPO_ROOT)
        proc = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, env=env, cwd=REPO_ROOT, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("after import: True", proc.stdout)
        self.assertIn("patched: True", proc.stdout)
        self.assertIn("idempotent: True", proc.stdout)


class TestTerminalQuoting(unittest.TestCase):
    """AUTH_COMMAND is a constant today; the quoting should hold anyway."""

    def test_applescript_escapes_quotes_and_backslashes(self):
        from gspot.applescript import applescript_string
        self.assertEqual(applescript_string('a"b'), 'a\\"b')
        self.assertEqual(applescript_string("a\\b"), "a\\\\b")

    @patch("subprocess.Popen")
    def test_windows_launch_uses_no_shell(self, mock_popen):
        from gspot.terminal import AUTH_COMMAND, launch_auth_terminal
        with patch("sys.platform", "win32"), \
             patch("gspot.gcloud.find_gcloud_binary", return_value=None):
            self.assertTrue(launch_auth_terminal())

        args, kwargs = mock_popen.call_args
        self.assertEqual(args[0], ["cmd.exe", "/k", AUTH_COMMAND])
        self.assertNotIn("shell", kwargs)

    @patch("subprocess.run")
    def test_macos_command_is_escaped_into_the_applescript(self, mock_run):
        from gspot.terminal import launch_auth_terminal
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        with patch("sys.platform", "darwin"), \
             patch.dict(os.environ, {"GSPOT_TERMINAL": "terminal"}), \
             patch("gspot.terminal.AUTH_COMMAND", 'echo "hi"'):
            self.assertTrue(launch_auth_terminal())

        script = mock_run.call_args[0][0][2]
        self.assertIn('do script "echo \\"hi\\""', script)

    @patch("shutil.which")
    @patch("subprocess.Popen")
    def test_linux_xterm_gets_argv_tokens_not_one_string(self, mock_popen, mock_which):
        from gspot.terminal import launch_auth_terminal
        mock_which.side_effect = lambda b: "/usr/bin/xterm" if b == "xterm" else None

        with patch("sys.platform", "linux"), \
             patch.dict(os.environ, {"SHELL": "/bin/zsh"}), \
             patch("gspot.terminal.AUTH_COMMAND", "echo it's fine"):
            self.assertTrue(launch_auth_terminal())

        argv = mock_popen.call_args[0][0]
        self.assertEqual(argv[:4], ["/usr/bin/xterm", "-e", "sh", "-c"])
        # Passed as its own argv token, the apostrophe needs no quoting.
        self.assertEqual(argv[4], "echo it's fine; exec /bin/zsh")

    @patch("shutil.which")
    @patch("subprocess.Popen")
    def test_gnome_terminal_gets_argv_not_a_shell_string(self, mock_popen, mock_which):
        from gspot.terminal import launch_auth_terminal
        mock_which.side_effect = lambda b: "/usr/bin/gnome-terminal" if b == "gnome-terminal" else None

        with patch("sys.platform", "linux"), \
             patch("gspot.gcloud.find_gcloud_binary", return_value=None):
            self.assertTrue(launch_auth_terminal())

        argv = mock_popen.call_args[0][0]
        self.assertEqual(argv[:3], ["/usr/bin/gnome-terminal", "--", "sh"])
        self.assertEqual(argv[3], "-c")


if __name__ == "__main__":
    unittest.main()
