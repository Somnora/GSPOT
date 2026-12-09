"""Cross-platform reliability: AppleScript quoting, notifications, terminals, clipboard.

Every subprocess here is mocked. Nothing in this module may run a real
osascript, terminal or clipboard tool.
"""

import codecs
import os
import subprocess
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gspot import clipboard, terminal
from gspot.applescript import DIALOG_NEWLINE, applescript_string
from gspot.notifications import NotificationManager, _dialog_script


def completed(returncode=0, stdout="", stderr=""):
    return MagicMock(returncode=returncode, stdout=stdout, stderr=stderr)


def patch_plyer():
    """
    Replaces plyer's notification facade.

    `new` is passed explicitly because without it mock.patch inspects the
    original object, and touching plyer's lazy proxy makes it import its
    macOS backend - which prints an ImportError traceback (no pyobjus).
    """
    return patch("gspot.notifications.notification", new=MagicMock(name="plyer.notification"))


def in_background(fn):
    """Runs fn on a non-main thread and returns its result."""
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("value", fn()))
    t.start()
    t.join(timeout=5)
    if t.is_alive():
        raise AssertionError("background call did not return")
    return result.get("value")


class TestAppleScriptString(unittest.TestCase):

    def test_backslash_is_escaped_before_quotes(self):
        # Escaping quotes first would turn \" into \\\" - a literal backslash
        # followed by an unescaped quote that ends the string early.
        self.assertEqual(applescript_string('a\\"b'), 'a\\\\\\"b')

    def test_newlines_become_the_escape_sequence(self):
        self.assertEqual(applescript_string("one\ntwo"), "one\\ntwo")

    def test_every_line_break_style_is_converted(self):
        self.assertEqual(applescript_string("a\r\nb\rc\nd"), "a\\nb\\nc\\nd")
        self.assertNotIn("\r", applescript_string("a\r\nb\rc"))

    def test_dialog_style_splices_in_return(self):
        self.assertEqual(
            applescript_string("one\ntwo", newline=DIALOG_NEWLINE),
            'one" & return & "two',
        )

    def test_backslashes_in_dialog_text_survive(self):
        literal = '"' + applescript_string("C:\\tmp\nnext", newline=DIALOG_NEWLINE) + '"'
        self.assertEqual(literal, '"C:\\\\tmp" & return & "next"')


class TestMacNotifications(unittest.TestCase):

    def setUp(self):
        self.mgr = NotificationManager()
        p = patch("sys.platform", "darwin")
        p.start()
        self.addCleanup(p.stop)

    @patch("subprocess.run", return_value=completed())
    def test_multiline_message_is_escaped_not_raw(self, mock_run):
        message = 'ADC: Valid "ok"\nFull report copied to C:\\clip.'
        self.assertTrue(in_background(lambda: self.mgr._deliver("Doctor", message)))

        script = mock_run.call_args[0][0][2]
        self.assertNotIn("\n", script)
        self.assertIn('ADC: Valid \\"ok\\"\\nFull report copied to C:\\\\clip.', script)

    @patch("subprocess.run", return_value=completed())
    def test_pystray_notify_is_bypassed_on_macos(self, mock_run):
        # pystray's macOS notify blocks on osascript (check_call).
        handler = MagicMock()
        self.mgr.set_notify_handler(handler)
        in_background(lambda: self.mgr._deliver("T", "line1\nline2"))
        handler.assert_not_called()
        self.assertEqual(mock_run.call_args[0][0][0], "osascript")

    @patch("subprocess.run", return_value=completed())
    def test_plyer_is_not_used_on_macos(self, _mock_run):
        with patch_plyer() as mock_plyer:
            in_background(lambda: self.mgr._deliver("T", "m"))
        mock_plyer.notify.assert_not_called()

    @patch("subprocess.run", return_value=completed(returncode=1, stderr="execution error (-2740)"))
    def test_osascript_failure_is_reported(self, _mock_run):
        with self.assertLogs("gspot.notifications", level="WARNING") as logs:
            ok = in_background(lambda: self.mgr._deliver("T", "m"))
        self.assertFalse(ok)
        self.assertIn("-2740", "\n".join(logs.output))

    @patch("subprocess.run", side_effect=subprocess.TimeoutExpired("osascript", 10))
    def test_osascript_timeout_is_reported(self, _mock_run):
        with self.assertLogs("gspot.notifications", level="WARNING"):
            self.assertFalse(in_background(lambda: self.mgr._deliver("T", "m")))

    def test_main_thread_hands_off_instead_of_blocking(self):
        started = threading.Event()
        release = threading.Event()

        def slow_run(*_args, **_kwargs):
            started.set()
            release.wait(timeout=5)
            return completed()

        with patch("subprocess.run", side_effect=slow_run):
            # This test runs on the main thread: _deliver must return while
            # osascript is still "running".
            self.assertTrue(self.mgr._deliver("T", "m"))
            self.assertTrue(started.wait(timeout=5))
            release.set()


class TestMacDialog(unittest.TestCase):

    def test_every_field_is_escaped(self):
        script = _dialog_script(
            title='Alert "1"',
            message='Line one\nC:\\path "quoted"',
            confirm_label='Go "now"',
            cancel_label="Don't",
        )
        self.assertIn('("Line one" & return & "C:\\\\path \\"quoted\\"")', script)
        self.assertIn('with title "Alert \\"1\\""', script)
        self.assertIn('buttons {"Don\'t", "Go \\"now\\""}', script)
        self.assertIn('default button "Go \\"now\\""', script)

    @patch("subprocess.run")
    def test_confirm_requires_the_exact_button(self, mock_run):
        mgr = NotificationManager()
        with patch("sys.platform", "darwin"):
            mock_run.return_value = completed(stdout="button returned:Re-Authenticate Now\n")
            self.assertTrue(mgr._run_popup_dialog("t", "m", "Re-Authenticate Now", "Dismiss"))

            mock_run.return_value = completed(stdout="button returned:Dismiss\n")
            self.assertFalse(mgr._run_popup_dialog("t", "m", "Re-Authenticate Now", "Dismiss"))

            # A cancel label that merely contains the confirm label is not a confirm.
            mock_run.return_value = completed(stdout="button returned:Not Now\n")
            self.assertFalse(mgr._run_popup_dialog("t", "m", "Now", "Not Now"))


class TestLinuxNotifications(unittest.TestCase):

    def setUp(self):
        self.mgr = NotificationManager()
        for target, value in (("sys.platform", "linux"),):
            p = patch(target, value)
            p.start()
            self.addCleanup(p.stop)
        # plyer must fail so the native fallback is what's exercised.
        p = patch_plyer()
        self.plyer = p.start()
        self.addCleanup(p.stop)
        self.plyer.notify.side_effect = NotImplementedError

    @patch("subprocess.run", return_value=completed())
    def test_notify_send_success(self, mock_run):
        self.assertTrue(self.mgr._deliver("T", "m"))
        self.assertEqual(mock_run.call_args[0][0], ["notify-send", "T", "m"])

    @patch("subprocess.run", return_value=completed(returncode=1, stderr="no daemon"))
    def test_notify_send_failure_is_not_success(self, _mock_run):
        with self.assertLogs("gspot.notifications", level="WARNING"):
            self.assertFalse(self.mgr._deliver("T", "m"))

    @patch("subprocess.run", side_effect=FileNotFoundError("notify-send"))
    def test_missing_notify_send_is_not_success(self, _mock_run):
        with self.assertLogs("gspot.notifications", level="WARNING"):
            self.assertFalse(self.mgr._deliver("T", "m"))

    @patch("shutil.which", return_value=None)
    def test_popup_without_dialog_tools_never_touches_tk_off_main_thread(self, _which):
        with patch.dict(sys.modules, {"tkinter": MagicMock(name="tkinter")}) as modules, \
             patch.object(NotificationManager, "_deliver", return_value=True) as deliver, \
             self.assertLogs("gspot.notifications", level="WARNING"):
            confirmed = in_background(
                lambda: self.mgr._run_popup_dialog("Auth lost", "m", "Go", "No")
            )
            modules["tkinter"].Tk.assert_not_called()
        self.assertFalse(confirmed)
        deliver.assert_called_once_with("Auth lost", "m")


class TestMacTerminal(unittest.TestCase):

    def setUp(self):
        p = patch("sys.platform", "darwin")
        p.start()
        self.addCleanup(p.stop)
        p = patch("gspot.gcloud.find_gcloud_binary", return_value="/opt/my sdk/bin/gcloud")
        p.start()
        self.addCleanup(p.stop)

    def _launch(self, env, run_results):
        scripts = []

        def fake_run(argv, **_kwargs):
            if argv[0] == "osascript":
                scripts.append(argv[2])
            return run_results.pop(0)

        with patch.dict(os.environ, env), patch("subprocess.run", side_effect=fake_run):
            ok = terminal.launch_auth_terminal()
        return ok, scripts

    def test_terminal_app_by_default_when_iterm_is_not_running(self):
        env = {k: v for k, v in os.environ.items() if k != terminal.TERMINAL_ENV_VAR}
        with patch.dict(os.environ, env, clear=True):
            ok, scripts = self._launch({}, [completed(returncode=1), completed()])  # pgrep, osascript
        self.assertTrue(ok)
        self.assertEqual(len(scripts), 1)
        self.assertIn('tell application "Terminal"', scripts[0])
        # The resolved binary is shell-quoted, then escaped for AppleScript.
        self.assertIn("'/opt/my sdk/bin/gcloud' auth login", scripts[0])

    def test_iterm_when_running(self):
        env = {k: v for k, v in os.environ.items() if k != terminal.TERMINAL_ENV_VAR}
        with patch.dict(os.environ, env, clear=True):
            ok, scripts = self._launch({}, [completed(returncode=0), completed()])
        self.assertTrue(ok)
        self.assertEqual(len(scripts), 1)
        self.assertIn('tell application "iTerm"', scripts[0])
        self.assertIn("write text", scripts[0])

    def test_iterm_failure_falls_back_to_terminal_app(self):
        with self.assertLogs("gspot.terminal", level="WARNING"):
            ok, scripts = self._launch(
                {terminal.TERMINAL_ENV_VAR: "iterm"},
                [completed(returncode=1, stderr="iTerm got an error"), completed()],
            )
        self.assertTrue(ok)
        self.assertEqual(len(scripts), 2)
        self.assertIn('"iTerm"', scripts[0])
        self.assertIn('"Terminal"', scripts[1])

    def test_env_can_force_terminal_app(self):
        ok, scripts = self._launch({terminal.TERMINAL_ENV_VAR: "terminal"}, [completed()])
        self.assertTrue(ok)
        self.assertIn('"Terminal"', scripts[0])

    def test_failed_osascript_is_reported_as_failure(self):
        with self.assertLogs("gspot.terminal", level="WARNING"):
            ok, _ = self._launch(
                {terminal.TERMINAL_ENV_VAR: "terminal"}, [completed(returncode=1, stderr="not allowed")]
            )
        self.assertFalse(ok)


class TestLinuxTerminalArgv(unittest.TestCase):

    def _launch_with(self, name, env=None, binary="/usr/lib/google-cloud-sdk/bin/gcloud"):
        env = {"SHELL": "/usr/bin/fish"} if env is None else env
        with patch("sys.platform", "linux"), \
             patch("shutil.which", side_effect=lambda b: f"/usr/bin/{name}" if b == name else None), \
             patch("gspot.gcloud.find_gcloud_binary", return_value=binary), \
             patch.dict(os.environ, env), \
             patch("subprocess.Popen") as mock_popen:
            self.assertTrue(terminal.launch_auth_terminal())
        return mock_popen.call_args[0][0]

    def test_e_style_terminals_get_sh_c_as_separate_tokens(self):
        for name in ("xterm", "alacritty", "konsole", "x-terminal-emulator"):
            argv = self._launch_with(name)
            self.assertEqual(argv[:4], [f"/usr/bin/{name}", "-e", "sh", "-c"], name)
            self.assertEqual(len(argv), 5, name)

    def test_x_style_terminals_use_their_argv_flag(self):
        for name in ("xfce4-terminal", "terminator"):
            argv = self._launch_with(name)
            self.assertEqual(argv[:4], [f"/usr/bin/{name}", "-x", "sh", "-c"], name)

    def test_gnome_terminal_and_kitty(self):
        self.assertEqual(self._launch_with("gnome-terminal")[:4],
                         ["/usr/bin/gnome-terminal", "--", "sh", "-c"])
        self.assertEqual(self._launch_with("kitty")[:3], ["/usr/bin/kitty", "sh", "-c"])

    def test_script_uses_resolved_gcloud_and_keeps_users_shell(self):
        script = self._launch_with("xterm")[-1]
        self.assertEqual(
            script,
            "/usr/lib/google-cloud-sdk/bin/gcloud auth login && "
            "/usr/lib/google-cloud-sdk/bin/gcloud auth application-default login; "
            "exec /usr/bin/fish",
        )

    def test_shell_falls_back_to_sh(self):
        env = {k: v for k, v in os.environ.items() if k != "SHELL"}
        with patch.dict(os.environ, env, clear=True):
            script = self._launch_with("xterm", env={})[-1]
        self.assertTrue(script.endswith("; exec sh"), script)

    def test_binary_path_with_spaces_is_quoted(self):
        script = self._launch_with("xterm", binary="/home/me/my sdk/bin/gcloud")[-1]
        self.assertIn("'/home/me/my sdk/bin/gcloud' auth login", script)

    def test_no_gui_terminal_runs_the_login_in_the_background(self):
        with patch("sys.platform", "linux"), \
             patch("shutil.which", return_value=None), \
             patch("gspot.gcloud.find_gcloud_binary", return_value="/usr/bin/gcloud"), \
             patch("subprocess.Popen") as mock_popen, \
             self.assertLogs("gspot.terminal", level="WARNING"):
            self.assertTrue(terminal.launch_auth_terminal())
        self.assertEqual(
            mock_popen.call_args[0][0],
            ["sh", "-c", "/usr/bin/gcloud auth login && /usr/bin/gcloud auth application-default login"],
        )


class TestClipboard(unittest.TestCase):

    def _popen(self, returncode=0):
        proc = MagicMock(returncode=returncode)
        proc.communicate.return_value = (None, None)
        return proc

    def test_windows_uses_utf16_with_bom_and_no_shell(self):
        text = "export PROJECT=\"café-ünïcode\" ✓"
        with patch("sys.platform", "win32"), patch("subprocess.Popen") as mock_popen:
            mock_popen.return_value = self._popen()
            self.assertTrue(clipboard.copy_to_clipboard(text))

        args, kwargs = mock_popen.call_args
        self.assertEqual(args[0], ["clip.exe"])
        self.assertNotIn("shell", kwargs)
        self.assertEqual(kwargs["creationflags"] & clipboard.CREATE_NO_WINDOW, clipboard.CREATE_NO_WINDOW)
        payload = mock_popen.return_value.communicate.call_args[0][0]
        self.assertTrue(payload.startswith(codecs.BOM_UTF16_LE))
        self.assertEqual(payload[len(codecs.BOM_UTF16_LE):].decode("utf-16-le"), text)

    def test_linux_tool_cannot_hold_our_pipes(self):
        with patch("sys.platform", "linux"), \
             patch("shutil.which", side_effect=lambda b: "/usr/bin/xclip" if b == "xclip" else None), \
             patch("subprocess.Popen") as mock_popen:
            mock_popen.return_value = self._popen()
            self.assertTrue(clipboard.copy_to_clipboard("hello"))

        args, kwargs = mock_popen.call_args
        self.assertEqual(args[0], ["xclip", "-selection", "clipboard"])
        self.assertIs(kwargs["stdout"], subprocess.DEVNULL)
        self.assertIs(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(
            mock_popen.return_value.communicate.call_args.kwargs["timeout"],
            clipboard.CLIPBOARD_TIMEOUT_SECONDS,
        )

    def test_a_hung_tool_is_killed_and_reported(self):
        proc = self._popen()
        proc.communicate.side_effect = subprocess.TimeoutExpired("xclip", 3)
        with patch("sys.platform", "linux"), \
             patch("shutil.which", side_effect=lambda b: "/usr/bin/xclip" if b == "xclip" else None), \
             patch("subprocess.Popen", return_value=proc), \
             self.assertLogs("gspot.clipboard", level="WARNING"):
            self.assertFalse(clipboard.copy_to_clipboard("hello"))
        proc.kill.assert_called_once_with()

    def test_nonzero_exit_is_failure(self):
        with patch("sys.platform", "darwin"), patch("subprocess.Popen") as mock_popen:
            mock_popen.return_value = self._popen(returncode=1)
            self.assertFalse(clipboard.copy_to_clipboard("x"))


if __name__ == "__main__":
    unittest.main()
