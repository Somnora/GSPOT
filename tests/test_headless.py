"""Tests for the headless CLI surface (--status / --check / --renew).

The point of these is the exit codes: --check gates real agent runs, so a
false 0 is worse than a false 1.
"""

import io
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gspot.config import AuthState, GSpotStatus
from gspot.gcloud import RenewalResult
from gspot.headless import (
    EXIT_FAIL,
    EXIT_OK,
    cmd_check,
    cmd_renew,
    cmd_status,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make_status(**overrides) -> GSpotStatus:
    """A healthy status, with fields overridden per test."""
    defaults = dict(
        state=AuthState.GREEN,
        user_auth_valid=True,
        adc_auth_valid=True,
        active_project="somnora-dev-01",
        active_account="james@example.com",
        token_expiry_minutes=58,
        gcloud_installed=True,
        network_reachable=True,
    )
    defaults.update(overrides)
    return GSpotStatus(**defaults)


class TestCheckExitCodes(unittest.TestCase):
    """--check must fail closed on anything it cannot positively verify."""

    def _check(self, status, min_minutes, allow_partial=False):
        out, err = io.StringIO(), io.StringIO()
        with patch("gspot.headless.fetch_full_status", return_value=status):
            code = cmd_check(
                min_minutes=min_minutes, stdout=out, stderr=err, allow_partial=allow_partial
            )
        return code, out.getvalue(), err.getvalue()

    def test_passes_with_ample_time(self):
        code, out, _ = self._check(make_status(token_expiry_minutes=58), 30)
        self.assertEqual(code, EXIT_OK)
        self.assertIn("58m", out)

    def test_fails_when_short(self):
        code, _, err = self._check(make_status(token_expiry_minutes=12), 30)
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("12m", err)
        self.assertIn("30m", err)

    def test_boundary_exactly_enough_passes(self):
        code, _, _ = self._check(make_status(token_expiry_minutes=30), 30)
        self.assertEqual(code, EXIT_OK)

    def test_boundary_one_short_fails(self):
        code, _, _ = self._check(make_status(token_expiry_minutes=29), 30)
        self.assertEqual(code, EXIT_FAIL)

    def test_zero_minutes_required_still_fails_when_expired(self):
        # An expired token has 0 left; 0 >= 0 would pass, but the state is RED
        # and RED must never gate a run through.
        code, _, err = self._check(
            make_status(
                state=AuthState.RED,
                user_auth_valid=False,
                adc_auth_valid=False,
                token_expiry_minutes=0,
            ),
            0,
        )
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("credentials", err)

    def test_fails_when_expiry_unknown(self):
        code, _, err = self._check(make_status(token_expiry_minutes=None), 30)
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("unknown", err)

    def test_fails_when_offline(self):
        code, _, err = self._check(
            make_status(
                state=AuthState.OFFLINE,
                user_auth_valid=False,
                adc_auth_valid=False,
                token_expiry_minutes=None,
                network_reachable=False,
            ),
            30,
        )
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("network", err)

    def test_fails_when_gcloud_missing(self):
        code, _, err = self._check(
            make_status(gcloud_installed=False, token_expiry_minutes=None), 30
        )
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("gcloud", err)

    def test_partial_auth_fails_closed_by_default(self):
        # Agents on the Gen AI / Vertex SDKs read ADC, so a gate that waves
        # through user-credentials-only would pass a run that then 401s.
        code, out, err = self._check(
            make_status(state=AuthState.YELLOW, adc_auth_valid=False), 30
        )
        self.assertEqual(code, EXIT_FAIL)
        self.assertEqual(out, "")
        self.assertIn("ADC", err)
        self.assertIn("application-default login", err)
        self.assertIn("--allow-partial", err)

    def test_partial_auth_missing_user_creds_names_them(self):
        code, _, err = self._check(
            make_status(state=AuthState.YELLOW, user_auth_valid=False), 30
        )
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("user credentials", err)
        self.assertIn("'gcloud auth login'", err)

    def test_partial_auth_passes_with_allow_partial_but_warns(self):
        code, out, err = self._check(
            make_status(state=AuthState.YELLOW, adc_auth_valid=False), 30, allow_partial=True
        )
        self.assertEqual(code, EXIT_OK)
        self.assertIn("ok:", out)
        self.assertIn("warning", err)
        self.assertIn("ADC", err)

    def test_allow_partial_still_enforces_min_minutes(self):
        code, _, err = self._check(
            make_status(state=AuthState.YELLOW, adc_auth_valid=False, token_expiry_minutes=5),
            30,
            allow_partial=True,
        )
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("5m", err)

    def test_allow_partial_does_not_pass_red(self):
        code, _, _ = self._check(
            make_status(state=AuthState.RED, user_auth_valid=False, adc_auth_valid=False),
            0,
            allow_partial=True,
        )
        self.assertEqual(code, EXIT_FAIL)


class TestRenewExitCodes(unittest.TestCase):

    def _renew(self, renew_result, min_minutes=55, allow_partial=False):
        out, err = io.StringIO(), io.StringIO()
        with patch("gspot.headless.renew_credentials", return_value=renew_result):
            code = cmd_renew(
                min_minutes=min_minutes, stdout=out, stderr=err, allow_partial=allow_partial
            )
        return code, out.getvalue(), err.getvalue()

    def test_renewed_exits_zero(self):
        code, out, _ = self._renew(RenewalResult(True, 60, user_renewed=True, adc_ok=True))
        self.assertEqual(code, EXIT_OK)
        self.assertIn("renewed: ~60m", out)

    def test_not_renewed_but_still_ample_exits_zero(self):
        # gcloud declines to refresh a token that is not near expiry. That is
        # not a failure, and treating it as one would break the documented
        # `--check || --renew` one-liner.
        code, out, _ = self._renew(RenewalResult(False, 58, adc_ok=True), min_minutes=30)
        self.assertEqual(code, EXIT_OK)
        self.assertIn("no refresh needed", out)

    def test_not_renewed_and_short_exits_one(self):
        code, _, err = self._renew(RenewalResult(False, 3, adc_ok=True), min_minutes=30)
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("gcloud auth login", err)

    def test_unknown_expiry_after_renew_exits_one(self):
        code, _, err = self._renew(RenewalResult(False, None))
        self.assertEqual(code, EXIT_FAIL)
        self.assertIn("expired", err)

    def test_renewed_flag_alone_is_not_enough(self):
        # Regression: a "renewed" result exited 0 even when the token it
        # produced was still short of --min-minutes.
        code, out, err = self._renew(
            RenewalResult(True, 20, user_renewed=True, adc_ok=True), min_minutes=55
        )
        self.assertEqual(code, EXIT_FAIL)
        self.assertEqual(out, "")
        self.assertIn("20m", err)
        self.assertIn("55m", err)

    def test_adc_failure_exits_one_by_default(self):
        code, out, err = self._renew(
            RenewalResult(False, 59, user_renewed=True, adc_ok=False), min_minutes=30
        )
        self.assertEqual(code, EXIT_FAIL)
        self.assertEqual(out, "")
        self.assertIn("application-default login", err)

    def test_adc_failure_with_allow_partial_exits_zero_and_warns(self):
        code, out, err = self._renew(
            RenewalResult(False, 59, user_renewed=True, adc_ok=False),
            min_minutes=30,
            allow_partial=True,
        )
        self.assertEqual(code, EXIT_OK)
        self.assertIn("renewed: ~59m", out)
        self.assertIn("warning", err)

    def test_min_minutes_is_passed_through_as_threshold(self):
        with patch(
            "gspot.headless.renew_credentials",
            return_value=RenewalResult(True, 60, user_renewed=True, adc_ok=True),
        ) as m:
            cmd_renew(min_minutes=42, stdout=io.StringIO(), stderr=io.StringIO())
        m.assert_called_once_with(threshold_minutes=42)


class TestAllowPartialFlag(unittest.TestCase):
    """The CLI wires --allow-partial through to both gates."""

    def _dispatch(self, argv):
        from gspot import cli
        args = cli.parse_args(argv)
        with patch("gspot.headless.cmd_check", return_value=EXIT_OK) as check, \
             patch("gspot.headless.cmd_renew", return_value=EXIT_OK) as renew:
            cli.run_headless(args)
        return check, renew

    def test_check_is_strict_by_default(self):
        check, _ = self._dispatch(["--check"])
        check.assert_called_once_with(min_minutes=30, allow_partial=False)

    def test_check_passes_allow_partial(self):
        check, _ = self._dispatch(["--check", "--min-minutes", "20", "--allow-partial"])
        check.assert_called_once_with(min_minutes=20, allow_partial=True)

    def test_renew_passes_allow_partial(self):
        _, renew = self._dispatch(["--renew", "--allow-partial"])
        renew.assert_called_once_with(min_minutes=55, allow_partial=True)


class TestFastPath(unittest.TestCase):
    """--status and --check must never wait on Resource Manager or Billing."""

    SLOW = ("list_recent_projects", "get_billing_snapshot", "list_configurations", "list_accounts")

    def setUp(self):
        from gspot import gcloud
        from tests.helpers import config_helper_payload

        gcloud.invalidate_slow_cache()
        self.addCleanup(gcloud.invalidate_slow_cache)
        self.slow = {}
        patches = {
            "find_gcloud_binary": "/usr/bin/gcloud",
            "_run_config_helper": config_helper_payload(expiry_minutes=50),
            "check_adc_auth": (True, "ya29.adc"),
        }
        for name in self.SLOW:
            patches[name] = []
        for name, value in patches.items():
            p = patch.object(gcloud, name, return_value=value)
            mock = p.start()
            self.addCleanup(p.stop)
            if name in self.SLOW:
                self.slow[name] = mock

    def assert_no_slow_calls(self):
        for name, mock in self.slow.items():
            self.assertFalse(mock.called, f"{name} was called on the fast path")

    def test_status_skips_slow_calls(self):
        out = io.StringIO()
        self.assertEqual(cmd_status(as_json=True, stdout=out), EXIT_OK)
        self.assertEqual(json.loads(out.getvalue())["state"], "green")
        self.assert_no_slow_calls()

    def test_check_skips_slow_calls(self):
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(cmd_check(min_minutes=30, stdout=out, stderr=err), EXIT_OK)
        self.assert_no_slow_calls()

    def test_commands_request_the_fast_path(self):
        with patch("gspot.headless.fetch_full_status", return_value=make_status()) as fetch:
            cmd_status(stdout=io.StringIO())
            cmd_check(min_minutes=30, stdout=io.StringIO(), stderr=io.StringIO())
        self.assertEqual(fetch.call_count, 2)
        for call in fetch.call_args_list:
            self.assertEqual(call.kwargs, {"include_slow": False})


class TestStatusOutput(unittest.TestCase):

    def _status(self, status, as_json):
        out = io.StringIO()
        with patch("gspot.headless.fetch_full_status", return_value=status):
            code = cmd_status(as_json=as_json, stdout=out)
        return code, out.getvalue()

    def test_human_one_line(self):
        code, out = self._status(make_status(), as_json=False)
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn("GREEN", out)
        self.assertIn("james@example.com", out)
        self.assertIn("somnora-dev-01", out)
        self.assertIn("58m", out)

    def test_human_line_handles_unknown_expiry(self):
        _, out = self._status(make_status(token_expiry_minutes=None), as_json=False)
        self.assertIn("expiry unknown", out)

    def test_json_has_exactly_the_documented_keys(self):
        _, out = self._status(make_status(), as_json=True)
        payload = json.loads(out)
        original = {
            "state",
            "account",
            "project",
            "token_expiry_minutes",
            "adc_valid",
            "user_valid",
            "network_reachable",
        }
        # Keys are only ever added, never renamed or removed.
        additive = {"adc_quota_project"}
        self.assertEqual(set(payload), original | additive)

    def test_json_values(self):
        _, out = self._status(
            make_status(
                state=AuthState.OFFLINE,
                user_auth_valid=False,
                adc_auth_valid=False,
                token_expiry_minutes=None,
                network_reachable=False,
            ),
            as_json=True,
        )
        payload = json.loads(out)
        self.assertEqual(payload["state"], "offline")
        self.assertIsNone(payload["token_expiry_minutes"])
        self.assertFalse(payload["adc_valid"])
        self.assertFalse(payload["user_valid"])
        self.assertFalse(payload["network_reachable"])

    def test_status_exits_zero_even_when_unhealthy(self):
        code, _ = self._status(
            make_status(state=AuthState.RED, user_auth_valid=False, adc_auth_valid=False),
            as_json=True,
        )
        self.assertEqual(code, EXIT_OK)


class TestNoDisplayDependency(unittest.TestCase):
    """The whole point of headless mode: no pystray, no display."""

    def _run(self, code: str):
        env = dict(os.environ)
        env.pop("DISPLAY", None)
        env["PYTHONPATH"] = REPO_ROOT
        return subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, env=env, cwd=REPO_ROOT, timeout=60,
        )

    def test_headless_module_imports_no_gui_modules(self):
        proc = self._run(
            "import sys; import gspot.headless;"
            "gui=[m for m in sys.modules if m.split('.')[0] in "
            "('pystray','plyer','PIL','gspot.app')];"
            "print('GUI:', gui); print('app:', 'gspot.app' in sys.modules)"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("GUI: []", proc.stdout)
        self.assertIn("app: False", proc.stdout)

    def test_headless_works_when_pystray_is_unimportable(self):
        # Simulates a headless box where importing pystray raises.
        proc = self._run(
            "import sys; sys.modules['pystray']=None;"
            "from gspot.headless import cmd_check; print('imported ok')"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("imported ok", proc.stdout)

    def test_main_status_path_does_not_import_pystray(self):
        proc = self._run(
            "import sys, io, contextlib;"
            "sys.argv=['gspot','--status','--json'];"
            "sys.modules['pystray']=None;"
            "import main;"
            "from unittest.mock import patch;"
            "from tests.test_headless import make_status;"
            "buf=io.StringIO();"
            "exc=None\n"
            "with patch('gspot.headless.fetch_full_status', return_value=make_status()):\n"
            "    try:\n"
            "        with contextlib.redirect_stdout(buf): main.main()\n"
            "    except SystemExit as e: exc=e.code\n"
            "print('exit:', exc); print('out:', buf.getvalue().replace(chr(10),' '))"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("exit: 0", proc.stdout)
        self.assertIn('"state": "green"', proc.stdout)


if __name__ == "__main__":
    unittest.main()
