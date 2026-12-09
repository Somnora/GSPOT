"""Daemon hygiene: console attach order, log rotation, single instance, post-login polling."""

import argparse
import logging
import logging.handlers
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gspot import cli
from gspot.config import AuthState, GSpotStatus
from gspot.instance_lock import SingleInstanceLock, read_holder_pid
from tests.test_polling import make_app

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class TestWindowsConsoleAttach(unittest.TestCase):
    """GSPOT.exe --help printed nothing: argparse wrote before a console existed."""

    def _order(self, argv):
        order = []

        def fake_parse(_argv=None):
            order.append("parse")
            raise SystemExit(0)

        with patch.object(cli, "_attach_console_on_windows", side_effect=lambda: order.append("attach")), \
             patch.object(cli, "parse_args", side_effect=fake_parse):
            with self.assertRaises(SystemExit):
                cli.main(argv)
        return order

    def test_cli_flags_attach_before_parsing(self):
        for flag in ("--help", "-h", "--version", "-v", "--status", "--check", "--renew"):
            self.assertEqual(self._order([flag]), ["attach", "parse"], flag)

    def test_tray_launch_does_not_attach(self):
        self.assertEqual(self._order([]), ["parse"])
        self.assertEqual(self._order(["--debug", "--interval", "60"]), ["parse"])

    def test_wants_console(self):
        self.assertTrue(cli.wants_console(["--check", "--min-minutes", "20"]))
        self.assertFalse(cli.wants_console(["--interval", "60"]))


class TestLogRotation(unittest.TestCase):

    def test_tray_log_rotates(self):
        with tempfile.TemporaryDirectory() as tmp:
            handler = cli.make_log_file_handler(os.path.join(tmp, "gspot.log"))
            try:
                self.assertIsInstance(handler, logging.handlers.RotatingFileHandler)
                self.assertEqual(handler.maxBytes, 2_000_000)
                self.assertEqual(handler.backupCount, 3)
            finally:
                handler.close()


class TestSingleInstanceLock(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "nested", "gspot.lock")

    def test_second_holder_is_refused_until_release(self):
        first, second = SingleInstanceLock(self.path), SingleInstanceLock(self.path)
        self.addCleanup(first.release)
        self.addCleanup(second.release)

        self.assertTrue(first.acquire())
        self.assertFalse(second.acquire())
        self.assertFalse(second.held)

        first.release()
        self.assertTrue(second.acquire())

    def test_holder_pid_is_recorded(self):
        with SingleInstanceLock(self.path) as lock:
            self.assertTrue(lock.held)
            self.assertEqual(read_holder_pid(self.path), os.getpid())

    def test_release_is_idempotent(self):
        lock = SingleInstanceLock(self.path)
        lock.acquire()
        lock.release()
        lock.release()
        self.assertFalse(lock.held)

    def test_another_process_is_refused(self):
        code = (
            "import sys; from gspot.instance_lock import SingleInstanceLock;"
            "print('acquired:', SingleInstanceLock(sys.argv[1]).acquire())"
        )

        def child():
            env = dict(os.environ, PYTHONPATH=REPO_ROOT)
            return subprocess.run(
                [sys.executable, "-c", code, self.path],
                capture_output=True, text=True, env=env, timeout=60,
            )

        with SingleInstanceLock(self.path):
            held = child()
        free = child()

        self.assertIn("acquired: False", held.stdout, held.stderr)
        # The OS dropped our lock on release, so the next process gets it.
        self.assertIn("acquired: True", free.stdout, free.stderr)


class TestTrayStartup(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        for target, kwargs in (
            ("gspot.cli.get_config_dir", {"return_value": self._tmp.name}),
            ("gspot.cli._configure_tray_logging", {}),
        ):
            p = patch(target, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        self.args = argparse.Namespace(debug=False, interval=None)

    def test_second_tray_exits_cleanly_without_starting(self):
        holder = SingleInstanceLock(os.path.join(self._tmp.name, "gspot.lock"))
        self.assertTrue(holder.acquire())
        self.addCleanup(holder.release)

        with patch("gspot.app.GSpotApp") as app_cls, \
             self.assertLogs("gspot.cli", level="WARNING") as logs:
            code = cli.run_tray(self.args)

        self.assertEqual(code, 0)
        app_cls.assert_not_called()
        self.assertIn("already running", logs.output[0])
        self.assertIn(f"pid {os.getpid()}", logs.output[0])

    def test_first_tray_holds_the_lock_while_running_and_releases_it(self):
        seen = {}

        def fake_run():
            probe = SingleInstanceLock(os.path.join(self._tmp.name, "gspot.lock"))
            seen["second_acquire"] = probe.acquire()
            probe.release()

        with patch("gspot.app.GSpotApp") as app_cls:
            app_cls.return_value = MagicMock(check_interval=300, run=fake_run, exit_signal=None)
            self.assertEqual(cli.run_tray(self.args), 0)

        self.assertFalse(seen["second_acquire"])
        after = SingleInstanceLock(os.path.join(self._tmp.name, "gspot.lock"))
        self.assertTrue(after.acquire())
        after.release()

    def test_headless_commands_never_take_the_lock(self):
        with patch.object(cli, "SingleInstanceLock") as lock_cls, \
             patch("gspot.headless.cmd_status", return_value=0):
            with self.assertRaises(SystemExit) as exit_info:
                cli.main(["--status"])
        self.assertEqual(exit_info.exception.code, 0)
        lock_cls.assert_not_called()


class TestPostLoginBurst(unittest.TestCase):
    """After Connect All, poll fast until green instead of one fixed re-check."""

    def setUp(self):
        for name, value in (("REAUTH_BURST_INTERVAL_SECONDS", 0.01), ("REAUTH_BURST_TIMEOUT_SECONDS", 5)):
            p = patch(f"gspot.app.{name}", value)
            p.start()
            self.addCleanup(p.stop)
        self.app = make_app(state=AuthState.RED)

    def _checks_until_green_after(self, n):
        calls = []

        def run_check(**_kwargs):
            calls.append(1)
            if len(calls) >= n:
                self.app.status = GSpotStatus(state=AuthState.GREEN)

        return calls, run_check

    def test_stops_as_soon_as_status_is_green(self):
        calls, run_check = self._checks_until_green_after(3)
        with patch.object(self.app, "_run_check", side_effect=run_check):
            self.assertTrue(self.app._burst_poll_until_green(threading.Event()))
        self.assertEqual(len(calls), 3)

    def test_gives_up_after_the_timeout(self):
        with patch("gspot.app.REAUTH_BURST_TIMEOUT_SECONDS", 0.1), \
             patch.object(self.app, "_run_check") as run_check, \
             self.assertLogs("gspot.app", level="INFO"):
            self.assertFalse(self.app._burst_poll_until_green(threading.Event()))
        self.assertGreater(run_check.call_count, 0)
        self.assertEqual(self.app.status.state, AuthState.RED)

    def test_cancelled_burst_checks_nothing(self):
        cancel = threading.Event()
        cancel.set()
        with patch.object(self.app, "_run_check") as run_check:
            self.assertFalse(self.app._burst_poll_until_green(cancel))
        run_check.assert_not_called()

    def test_quitting_stops_the_burst(self):
        self.app._stop_event.set()
        with patch.object(self.app, "_run_check") as run_check:
            self.assertFalse(self.app._burst_poll_until_green(threading.Event()))
        run_check.assert_not_called()

    def test_clicking_again_cancels_the_previous_burst(self):
        bursts = []

        def fake_burst(cancel):
            bursts.append(cancel)
            cancel.wait(timeout=5)

        with patch("gspot.app.launch_auth_terminal") as launch, \
             patch.object(self.app, "_burst_poll_until_green", side_effect=fake_burst):
            self.app._trigger_reauth()
            self.assertTrue(wait_until(lambda: len(bursts) == 1))
            self.app._trigger_reauth()
            self.assertTrue(wait_until(lambda: len(bursts) == 2))

            self.assertTrue(bursts[0].is_set(), "first burst was not cancelled")
            self.assertFalse(bursts[1].is_set())
            self.assertEqual(launch.call_count, 2)
            self.app._on_quit(None, None)
            self.assertTrue(bursts[1].is_set(), "quit did not cancel the running burst")

    def test_connect_all_and_popup_confirm_share_one_path(self):
        with patch.object(self.app, "_trigger_reauth") as reauth:
            self.app._on_connect_all(None, None)
        reauth.assert_called_once_with()

    def test_burst_checks_never_overlap_the_worker_poll(self):
        overlapped = []

        def fetch(**_kwargs):
            probe = threading.Thread(
                target=lambda: overlapped.append(self.app._check_lock.acquire(blocking=False))
            )
            probe.start()
            probe.join()
            return GSpotStatus(state=AuthState.GREEN)

        with patch("gspot.app.fetch_full_status", side_effect=fetch), \
             patch.object(self.app.notifier, "handle_state_transition"), \
             patch.object(self.app, "_maybe_auto_renew"):
            self.app._run_check()
        self.assertEqual(overlapped, [False])


if __name__ == "__main__":
    unittest.main()
