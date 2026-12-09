"""Keeping G-Spot alive on macOS: Info.plist opt-outs, NSProcessInfo wiring,
LaunchAgent restart policy, and logging of signal-driven exits.

Foundation/AppKit are faked; the only real signals are sent to this test
process, with handlers installed first and restored afterwards.
"""

import argparse
import logging
import os
import signal
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gspot import __version__, cli
from gspot.app import _NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP
from gspot.config import MACOS_ACTIVITY_REASON, STATUS_ITEM_AUTOSAVE_NAME, AuthState, GSpotStatus
from tests.test_polling import make_app

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_spec(name):
    """Executes a PyInstaller spec with stand-ins; returns what it passed to each stage."""
    calls = {}

    def recorder(stage):
        def record(*args, **kwargs):
            calls[stage] = SimpleNamespace(args=args, kwargs=kwargs)
            return SimpleNamespace(pure=[], zipped_data=[], scripts=[], binaries=[], zipfiles=[], datas=[])
        return record

    namespace = {"SPECPATH": REPO_ROOT, "__file__": os.path.join(REPO_ROOT, name)}
    for stage in ("Analysis", "PYZ", "EXE", "COLLECT", "BUNDLE"):
        namespace[stage] = recorder(stage)
    with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as f:
        exec(compile(f.read(), name, "exec"), namespace)
    return calls


class TestInfoPlist(unittest.TestCase):

    def setUp(self):
        self.calls = load_spec("G-Spot.spec")
        self.plist = self.calls["BUNDLE"].kwargs["info_plist"]

    def test_opts_out_of_automatic_and_sudden_termination_and_app_nap(self):
        self.assertIs(self.plist["NSSupportsAutomaticTermination"], False)
        self.assertIs(self.plist["NSSupportsSuddenTermination"], False)
        self.assertIs(self.plist["NSAppSleepDisabled"], True)

    def test_keeps_the_existing_keys(self):
        self.assertIs(self.plist["LSUIElement"], True)
        self.assertIn("Terminal", self.plist["NSAppleEventsUsageDescription"])
        self.assertEqual(self.plist["CFBundleIdentifier"], "com.somnora.gspot")

    def test_version_comes_from_the_package(self):
        self.assertEqual(self.plist["CFBundleShortVersionString"], __version__)
        self.assertEqual(self.plist["CFBundleVersion"], __version__)

    def test_windows_exe_is_named_after_the_version(self):
        calls = load_spec("GSPOT-Windows.spec")
        self.assertEqual(calls["EXE"].kwargs["name"], f"GSPOT-{__version__}-windows")
        self.assertEqual(calls["Analysis"].kwargs["datas"], [])


def fake_foundation(with_named_constant=True):
    info = MagicMock(name="NSProcessInfo.processInfo()")
    info.beginActivityWithOptions_reason_.return_value = "activity-token"
    module = MagicMock(name="Foundation")
    module.NSProcessInfo.processInfo.return_value = info
    if with_named_constant:
        module.NSActivityUserInitiatedAllowingIdleSystemSleep = 0x00EFFFFF
    else:
        del module.NSActivityUserInitiatedAllowingIdleSystemSleep
    return module, info


class TestMacProcessLifecycle(unittest.TestCase):

    def setUp(self):
        p = patch("sys.platform", "darwin")
        p.start()
        self.addCleanup(p.stop)
        self.app = make_app()
        self.foundation, self.info = fake_foundation()
        p = patch.dict(sys.modules, {"Foundation": self.foundation})
        p.start()
        self.addCleanup(p.stop)

    def test_opts_out_of_termination_and_app_nap(self):
        self.app._configure_macos_lifecycle()
        self.info.disableAutomaticTermination_.assert_called_once_with(MACOS_ACTIVITY_REASON)
        self.info.disableSuddenTermination.assert_called_once_with()
        self.info.beginActivityWithOptions_reason_.assert_called_once_with(0x00EFFFFF, MACOS_ACTIVITY_REASON)

    def test_activity_still_allows_idle_system_sleep(self):
        # NSActivityUserInitiated (0x00FFFFFF) includes IdleSystemSleepDisabled
        # (1 << 20) and would keep the Mac awake; the fallback must exclude it.
        self.assertEqual(_NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP, 0x00FFFFFF & ~(1 << 20))
        foundation, info = fake_foundation(with_named_constant=False)
        with patch.dict(sys.modules, {"Foundation": foundation}):
            self.app._configure_macos_lifecycle()
        options = info.beginActivityWithOptions_reason_.call_args[0][0]
        self.assertFalse(options & (1 << 20), hex(options))

    def test_token_is_held_until_quit_then_ended_once(self):
        self.app._configure_macos_lifecycle()
        self.assertEqual(self.app._activity_token, "activity-token")
        self.app._on_quit(None, None)
        self.info.endActivity_.assert_called_once_with("activity-token")
        self.app._on_quit(None, None)
        self.info.endActivity_.assert_called_once_with("activity-token")

    def test_status_item_position_is_remembered(self):
        self.app._configure_macos_lifecycle()
        self.app.icon._status_item.setAutosaveName_.assert_called_once_with(STATUS_ITEM_AUTOSAVE_NAME)

    def test_one_failing_step_does_not_skip_the_others(self):
        self.info.disableAutomaticTermination_.side_effect = RuntimeError("nope")
        with self.assertLogs("gspot.app", level="WARNING"):
            self.app._configure_macos_lifecycle()
        self.info.beginActivityWithOptions_reason_.assert_called_once()
        self.app.icon._status_item.setAutosaveName_.assert_called_once()

    def test_run_configures_before_the_run_loop_starts(self):
        order = []
        with patch.object(self.app, "_configure_macos_lifecycle", side_effect=lambda: order.append("lifecycle")):
            self.app.icon.run.side_effect = lambda setup: order.append("run")
            self.app.run()
        self.assertEqual(order, ["lifecycle", "run"])

    def test_nothing_happens_off_macos(self):
        with patch("sys.platform", "linux"):
            self.app._configure_macos_lifecycle()
        self.foundation.NSProcessInfo.processInfo.assert_not_called()
        self.app.icon._status_item.setAutosaveName_.assert_not_called()



class TestRealFoundation(unittest.TestCase):
    """The fakes above match what PyObjC actually exposes."""

    def test_selectors_and_constant_exist(self):
        try:
            import Foundation
        except ImportError:
            self.skipTest("PyObjC Foundation not installed (not macOS)")
        info = Foundation.NSProcessInfo.processInfo()
        for selector in ("disableAutomaticTermination_", "disableSuddenTermination",
                         "beginActivityWithOptions_reason_", "endActivity_"):
            self.assertTrue(hasattr(info, selector), selector)
        self.assertEqual(Foundation.NSActivityUserInitiatedAllowingIdleSystemSleep, 0x00EFFFFF)


@unittest.skipIf(sys.platform == "win32", "POSIX signals")
class TestSignalLogging(unittest.TestCase):

    def _install(self):
        received = []
        got = threading.Event()

        def on_signal(signum):
            received.append(signum)
            got.set()

        previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}
        uninstall = cli.install_termination_logging(on_signal)
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in previous.items()])
        return uninstall, received, got, previous

    def test_sigterm_is_logged_and_handed_over_promptly(self):
        uninstall, received, got, _ = self._install()
        try:
            with self.assertLogs("gspot.cli", level="WARNING") as logs:
                os.kill(os.getpid(), signal.SIGTERM)
                self.assertTrue(got.wait(5), "SIGTERM never reached the handler")
        finally:
            uninstall()
        self.assertEqual(received, [signal.SIGTERM])
        self.assertIn("Received SIGTERM", logs.output[0])

    def test_sighup_too(self):
        uninstall, received, got, _ = self._install()
        try:
            with self.assertLogs("gspot.cli", level="WARNING"):
                os.kill(os.getpid(), signal.SIGHUP)
                self.assertTrue(got.wait(5))
        finally:
            uninstall()
        self.assertEqual(received, [signal.SIGHUP])

    def test_uninstall_restores_everything(self):
        uninstall, _, _, previous = self._install()
        self.assertIs(signal.getsignal(signal.SIGTERM), cli._ignore_signal_in_python)
        uninstall()
        for signum, handler in previous.items():
            self.assertEqual(signal.getsignal(signum), handler)
        self.assertEqual(signal.set_wakeup_fd(-1), -1, "wakeup fd left installed")

    def test_off_the_main_thread_installs_nothing(self):
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("u", cli.install_termination_logging(print)))
        t.start()
        t.join(5)
        result["u"]()  # a no-op, but callable
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)


class TestStopForSignal(unittest.TestCase):

    def test_records_the_signal_and_shuts_down(self):
        app = make_app()
        app._reauth_cancel = threading.Event()
        with patch.object(app, "_end_macos_activity") as end_activity:
            app.stop_for_signal(signal.SIGTERM)
        self.assertEqual(app.exit_signal, signal.SIGTERM)
        self.assertTrue(app._stop_event.is_set())
        self.assertTrue(app._reauth_cancel.is_set())
        end_activity.assert_called_once_with()
        app.icon.stop.assert_called_once_with()

    def test_quit_from_the_menu_leaves_no_signal(self):
        app = make_app()
        app._on_quit(None, None)
        self.assertIsNone(app.exit_signal)


class TestTrayExitCodes(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        for target, kwargs in (
            ("gspot.cli.get_config_dir", {"return_value": self._tmp.name}),
            ("gspot.cli._configure_tray_logging", {}),
            ("gspot.cli._register_exit_logging", {}),
            ("gspot.cli.install_termination_logging", {"return_value": lambda: None}),
        ):
            p = patch(target, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        self.args = argparse.Namespace(debug=False, interval=None)

    def _run(self, exit_signal):
        app = MagicMock(check_interval=300, exit_signal=None)

        def run():
            app.exit_signal = exit_signal

        app.run.side_effect = run
        with patch("gspot.app.GSpotApp", return_value=app):
            return cli.run_tray(self.args)

    def test_quit_exits_zero_so_launchd_leaves_it_quit(self):
        self.assertEqual(self._run(None), 0)

    @unittest.skipIf(sys.platform == "win32", "POSIX signals")
    def test_signal_exits_non_zero_so_launchd_restarts_it(self):
        self.assertEqual(self._run(signal.SIGTERM), 128 + signal.SIGTERM)

    def test_signal_handlers_are_removed_when_the_tray_stops(self):
        uninstalled = []
        with patch("gspot.cli.install_termination_logging", return_value=lambda: uninstalled.append(1)):
            self._run(None)
        self.assertEqual(uninstalled, [1])


class TestExitLogging(unittest.TestCase):

    def test_exit_line_is_registered_once(self):
        with patch.object(cli, "_exit_logging_registered", False), \
             patch("gspot.cli.atexit.register") as register:
            cli._register_exit_logging()
            cli._register_exit_logging()
        register.assert_called_once_with(cli._log_process_exit)

    def test_log_timestamps_include_the_date(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch("gspot.cli.get_config_dir", return_value=tmp), \
             patch("gspot.cli.logging.basicConfig") as basic_config, \
             patch.object(sys, "excepthook"), \
             patch.object(threading, "excepthook"):
            cli._configure_tray_logging(debug=False)
            for handler in basic_config.call_args.kwargs["handlers"]:
                handler.close()
        self.assertEqual(basic_config.call_args.kwargs["datefmt"], "%Y-%m-%d %H:%M:%S")


class TestMenuWorkStaysOffTheMainThread(unittest.TestCase):
    """pbcopy or a slow doctor run must never stall the Cocoa run loop."""

    def setUp(self):
        self.app = make_app(state=AuthState.GREEN, active_project="proj-a")
        self.done = threading.Event()
        self.threads = []
        p = patch.object(self.app.notifier, "send_notification", side_effect=lambda *a, **k: self.done.set())
        p.start()
        self.addCleanup(p.stop)

    def _record_thread(self, *args, **kwargs):
        self.threads.append(threading.current_thread().name)
        return True

    def test_copy_agent_env(self):
        with patch("gspot.app.copy_to_clipboard", side_effect=self._record_thread):
            self.app._on_copy_agent_env(None, None)
            self.assertTrue(self.done.wait(5))
        self.assertEqual(self.threads, ["gspot-copy-env"])

    def test_health_doctor(self):
        with patch("gspot.app.copy_to_clipboard", side_effect=self._record_thread), \
             patch("gspot.app.run_agent_health_doctor",
                   return_value={"adc_auth": "Valid", "token_expiry": "~40m", "env_conflicts": "None"}):
            self.app._on_run_health_doctor(None, None)
            self.assertTrue(self.done.wait(5))
        self.assertEqual(self.threads, ["gspot-doctor"])

    def test_copy_reads_status_under_the_lock(self):
        from tests.test_auth_lifecycle import RecordingLock

        reads = []

        class Audited(GSpotStatus):
            def __getattribute__(inner, name):
                if name in ("active_project", "adc_file_path"):
                    reads.append(self.app._lock.held)
                return super().__getattribute__(name)

        self.app._lock = RecordingLock()
        self.app.status = Audited(state=AuthState.GREEN, active_project="p")
        with patch.object(self.app, "_run_in_background"):
            self.app._on_copy_agent_env(None, None)
        self.assertEqual(reads, [True, True])

    def test_doctor_reports_on_the_status_it_was_asked_about(self):
        queued = []
        asked_about = self.app.status
        with patch.object(self.app, "_run_in_background", side_effect=lambda fn, name: queued.append(fn)):
            self.app._on_run_health_doctor(None, None)
        self.app.status = GSpotStatus(state=AuthState.RED)  # a poll lands before the thread runs
        with patch("gspot.app.run_agent_health_doctor",
                   return_value={"adc_auth": "x", "token_expiry": "y", "env_conflicts": "z"}) as doctor, \
             patch("gspot.app.copy_to_clipboard", return_value=True):
            queued[0]()
        doctor.assert_called_once_with(asked_about)


if __name__ == "__main__":
    unittest.main()
