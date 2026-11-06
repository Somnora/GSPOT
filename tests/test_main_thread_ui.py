"""Regression tests: tray UI changes must happen on the main thread on macOS.

From macOS 27, NSStatusItem is backed by a FrontBoard scene that traps
(SIGTRAP) when it is mutated off the main thread. G-Spot's poller runs on a
background thread and used to assign icon.menu/icon/title directly, so the app
died ~3s after every launch and silently vanished from the menu bar.
"""

import os
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gspot.config import AuthState, GSpotStatus
from tests.test_polling import make_app


class ThreadRecordingIcon:
    """Stands in for pystray.Icon and records which thread set each attribute."""

    def __init__(self):
        object.__setattr__(self, "writes", [])

    def __setattr__(self, name, value):
        on_main = threading.current_thread() is threading.main_thread()
        self.writes.append((name, on_main))
        object.__setattr__(self, name, value)


def run_in_background(fn):
    t = threading.Thread(target=fn)
    t.start()
    t.join(timeout=5)
    if t.is_alive():
        raise AssertionError("background call did not return (deadlock?)")


@unittest.skipUnless(sys.platform == "darwin", "the AppKit main-thread rule is macOS-only")
class TestMainThreadUIDispatch(unittest.TestCase):

    def setUp(self):
        from PyObjCTools import AppHelper

        # Capture what would be queued to the Cocoa main run loop.
        self.queued = []
        p = patch.object(
            AppHelper, "callAfter",
            side_effect=lambda fn, *a, **k: self.queued.append(fn),
        )
        p.start()
        self.addCleanup(p.stop)

        self.app = make_app(
            state=AuthState.GREEN,
            user_auth_valid=True,
            adc_auth_valid=True,
            active_project="proj-a",
            token_expiry_minutes=58,
        )
        self.icon = ThreadRecordingIcon()
        self.app.icon = self.icon

    def drain(self):
        """Runs queued tasks the way the main run loop would."""
        while self.queued:
            self.queued.pop(0)()

    def test_background_update_is_queued_not_applied(self):
        run_in_background(self.app._update_ui)

        self.assertEqual(self.icon.writes, [], "tray was mutated off the main thread")
        self.assertEqual(len(self.queued), 1)

        self.drain()
        names = {name for name, _ in self.icon.writes}
        self.assertTrue({"icon", "title", "menu"} <= names)
        self.assertTrue(all(on_main for _, on_main in self.icon.writes))

    def test_bursts_coalesce_into_one_main_thread_pass(self):
        for _ in range(3):
            run_in_background(self.app._update_ui)
        self.assertEqual(len(self.queued), 1)

        self.drain()
        # Once that pass has run, a new change must schedule a fresh one.
        run_in_background(self.app._update_ui)
        self.assertEqual(len(self.queued), 1)

    def test_status_changed_before_the_pass_runs_is_what_gets_shown(self):
        run_in_background(self.app._update_ui)
        self.app.status = GSpotStatus(state=AuthState.RED)
        self.drain()
        self.assertEqual(self.app.icon.title, self.app.status.tooltip)

    def test_main_thread_update_applies_inline(self):
        self.app._update_ui()
        self.assertEqual(self.queued, [])
        self.assertTrue(self.icon.writes)
        self.assertTrue(all(on_main for _, on_main in self.icon.writes))

    def test_poll_holding_the_lock_does_not_deadlock_when_applied_inline(self):
        # _run_check calls _update_ui while holding self._lock; when that
        # applies inline (main thread, or any non-macOS platform) the lock is
        # taken again, so it must be re-entrant.
        with patch("gspot.app._is_main_thread", return_value=True), \
             patch("gspot.app.fetch_full_status", return_value=GSpotStatus(state=AuthState.GREEN)), \
             patch.object(self.app.notifier, "handle_state_transition"), \
             patch.object(self.app, "_maybe_auto_renew"):
            run_in_background(self.app._run_check)
        self.assertTrue(self.icon.writes)

    def test_tray_ready_shows_icon_on_main_thread_then_starts_polling(self):
        started = threading.Event()
        self.app._worker_loop = started.set

        # pystray calls the setup callback on its own helper thread.
        run_in_background(lambda: self.app._on_tray_ready(self.icon))

        self.assertTrue(started.wait(timeout=5), "worker was not started")
        self.assertNotIn("visible", [n for n, _ in self.icon.writes])
        self.drain()
        self.assertIn(("visible", True), self.icon.writes)
        self.assertTrue(self.icon.visible)

    def test_failing_main_thread_task_is_logged_not_raised(self):
        from gspot.app import _call_on_main_thread

        def boom():
            raise RuntimeError("boom")

        run_in_background(lambda: _call_on_main_thread(boom))
        with self.assertLogs("gspot.app", level="ERROR") as logs:
            self.drain()
        self.assertIn("Main-thread UI task failed", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
