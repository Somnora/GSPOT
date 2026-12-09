"""Real-world false alerts seen in gspot.log: the 10m -> 10m "Renewal Failed",
repeated failure banners, a banner on every routine renewal, and post-wake
timeouts reported as expired auth.
"""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gspot import gcloud
from gspot.config import (
    AUTH_TIMEOUT_RETRY_DELAY_SECONDS,
    AUTO_RENEW_BUFFER_MINUTES,
    WAKE_SETTLE_SECONDS,
    AuthState,
    GSpotStatus,
)
from gspot.gcloud import RenewalResult
from gspot.settings import Settings
from tests.helpers import config_helper_payload
from tests.test_polling import make_app


def titles(mock_notify):
    return [c[0][0] for c in mock_notify.call_args_list]


class GcloudTokenModel:
    """
    A credential with a real (unfloored) lifetime, refreshed the way
    `gcloud config config-helper --min-expiry=Nm` does: only when fewer than
    N minutes are left, and never past the end of the session.
    """

    def __init__(self, seconds_left, session_seconds_left=None):
        self.seconds_left = seconds_left
        self.session_seconds_left = session_seconds_left

    def expiry_minutes(self, min_expiry_minutes=0):
        if min_expiry_minutes and self.seconds_left < min_expiry_minutes * 60:
            fresh = 3570  # a new token: ~59.5 minutes
            if self.session_seconds_left is not None:
                fresh = min(fresh, self.session_seconds_left)
            self.seconds_left = fresh
        return int(self.seconds_left // 60)  # G-Spot floors, like _parse_expiry_to_minutes


class TestRenewalRoundingBuffer(unittest.TestCase):

    def setUp(self):
        self.app = make_app(state=AuthState.GREEN, token_expiry_minutes=10)
        self.app.settings.auto_renew_threshold_minutes = 10
        for target, kwargs in (
            ((self.app, "_run_check"), {}),
            ((self.app, "_update_ui"), {}),
            ((self.app.notifier, "send_notification"), {}),
        ):
            p = patch.object(*target, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        p = patch("gspot.gcloud.check_adc_auth", return_value=(True, "ya29.token"))
        p.start()
        self.addCleanup(p.stop)

    def _renew_with(self, model):
        with patch("gspot.gcloud.get_credential_expiry_minutes", side_effect=model.expiry_minutes):
            self.app._maybe_auto_renew()

    def test_ten_minutes_twenty_five_seconds_renews(self):
        # Exactly the log line "Renewal did not extend the token (10m -> 10m)".
        self._renew_with(GcloudTokenModel(seconds_left=10 * 60 + 25))
        self.assertNotIn("G-Spot: Renewal Failed", titles(self.app.notifier.send_notification))
        self.assertEqual(self.app.status.token_expiry_minutes, 59)

    def test_without_the_buffer_the_same_token_reads_as_a_failure(self):
        with patch("gspot.app.AUTO_RENEW_BUFFER_MINUTES", 0):
            self._renew_with(GcloudTokenModel(seconds_left=10 * 60 + 25))
        self.assertIn("G-Spot: Renewal Failed", titles(self.app.notifier.send_notification))

    def test_asks_gcloud_for_threshold_plus_buffer(self):
        with patch("gspot.app.renew_credentials",
                   return_value=RenewalResult(True, 59, user_renewed=True, adc_ok=True)) as renew:
            self.app._maybe_auto_renew()
        renew.assert_called_once_with(threshold_minutes=10 + AUTO_RENEW_BUFFER_MINUTES)
        self.assertEqual(AUTO_RENEW_BUFFER_MINUTES, 2)

    def test_a_session_that_is_really_ending_still_fails_honestly(self):
        # The 04:03 renewal in the log only reached 41m: the session was capped.
        self._renew_with(GcloudTokenModel(seconds_left=10 * 60 + 25, session_seconds_left=10 * 60 + 25))
        self.assertIn("G-Spot: Renewal Failed", titles(self.app.notifier.send_notification))


class TestRenewalFailureDedup(unittest.TestCase):

    def setUp(self):
        self.app = make_app(state=AuthState.GREEN, token_expiry_minutes=10)
        self.app.settings.auto_renew_threshold_minutes = 10
        p = patch.object(self.app.notifier, "send_notification")
        self.notify = p.start()
        self.addCleanup(p.stop)
        p = patch.object(self.app, "_update_ui")
        p.start()
        self.addCleanup(p.stop)

    def _fail_at(self, minutes):
        self.app.status = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=minutes)
        with patch("gspot.app.renew_credentials", return_value=RenewalResult(False, minutes)):
            self.app._maybe_auto_renew()

    def _failures(self):
        return titles(self.notify).count("G-Spot: Renewal Failed")

    def test_one_banner_for_a_dying_session_not_three(self):
        with self.assertLogs("gspot.app", level="INFO") as logs:
            for minutes in (10, 5, 0):
                self._fail_at(minutes)
        self.assertEqual(self._failures(), 1)
        self.assertEqual(sum("not repeating" in line for line in logs.output), 2)

    def test_a_healthy_check_rearms_the_alert(self):
        self._fail_at(10)
        healthy = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=59)
        with patch("gspot.app.fetch_full_status", return_value=healthy), \
             patch.object(self.app.notifier, "handle_state_transition"), \
             patch.object(self.app, "_maybe_auto_renew"):
            self.app._run_check()
        self._fail_at(10)
        self.assertEqual(self._failures(), 2)

    def test_green_but_still_short_does_not_rearm(self):
        self._fail_at(10)
        still_short = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=8)
        with patch("gspot.app.fetch_full_status", return_value=still_short), \
             patch.object(self.app.notifier, "handle_state_transition"), \
             patch.object(self.app, "_maybe_auto_renew"):
            self.app._run_check()
        self._fail_at(5)
        self.assertEqual(self._failures(), 1)

    def test_a_successful_renewal_rearms_the_alert(self):
        self._fail_at(10)
        self.app.status = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=9)
        with patch("gspot.app.renew_credentials", return_value=RenewalResult(True, 59, True, True)), \
             patch.object(self.app, "_run_check"):
            self.app._maybe_auto_renew()
        self._fail_at(10)
        self.assertEqual(self._failures(), 2)

    def test_adc_not_renewed_is_also_announced_once(self):
        for _ in range(3):
            self.app.status = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=9)
            with patch("gspot.app.renew_credentials",
                       return_value=RenewalResult(False, 59, user_renewed=True, adc_ok=False)), \
                 patch.object(self.app, "_run_check"):
                self.app._maybe_auto_renew()
        self.assertEqual(titles(self.notify).count("G-Spot: ADC Not Renewed"), 1)


class TestNotifyOnAutoRenew(unittest.TestCase):

    def test_off_by_default_and_round_trips(self):
        self.assertFalse(Settings().notify_on_auto_renew)
        with tempfile.TemporaryDirectory() as tmp, patch("gspot.settings.get_config_dir", return_value=tmp):
            Settings(notify_on_auto_renew=True).save()
            self.assertTrue(Settings.load().notify_on_auto_renew)

    def _renew(self, notify_on):
        app = make_app(state=AuthState.GREEN, token_expiry_minutes=9)
        app.settings.notify_on_auto_renew = notify_on
        with patch("gspot.app.renew_credentials", return_value=RenewalResult(True, 59, True, True)), \
             patch.object(app.notifier, "send_notification") as notify, \
             patch.object(app, "_run_check"), patch.object(app, "_update_ui"):
            app._maybe_auto_renew()
        return titles(notify)

    def test_routine_success_is_quiet_by_default(self):
        with self.assertLogs("gspot.app", level="INFO") as logs:
            self.assertEqual(self._renew(notify_on=False), [])
        self.assertTrue(any("Token renewed" in line for line in logs.output))

    def test_success_banner_when_turned_on(self):
        self.assertEqual(self._renew(notify_on=True), ["G-Spot: Token Renewed"])

    def test_failures_notify_regardless(self):
        app = make_app(state=AuthState.GREEN, token_expiry_minutes=9)
        app.settings.notify_on_auto_renew = False
        with patch("gspot.app.renew_credentials", return_value=RenewalResult(False, 9)), \
             patch.object(app.notifier, "send_notification") as notify:
            app._maybe_auto_renew()
        self.assertEqual(titles(notify), ["G-Spot: Renewal Failed"])

    def test_preferences_toggle(self):
        app = make_app()
        app.settings.notify_on_auto_renew = False
        app.settings.auto_renew_enabled = True
        prefs = {i.text: i for i in app._build_preferences_items()}
        item = prefs["Notify on Auto-Renew"]
        self.assertFalse(item.checked)
        self.assertTrue(item.enabled)
        item(None)
        self.assertTrue(app.settings.notify_on_auto_renew)
        app.settings.save.assert_called_once_with()

        app.settings.auto_renew_enabled = False
        prefs = {i.text: i for i in app._build_preferences_items()}
        self.assertFalse(prefs["Notify on Auto-Renew"].enabled)


class FakeGcloud:
    """Answers subprocess.run for the commands a fast-path status check makes."""

    def __init__(self, adc="ok", helper="ok"):
        self.adc = adc
        self.helper = helper

    def __call__(self, cmd, **kwargs):
        args = cmd[1:]
        if args[:2] == ["config", "config-helper"]:
            if self.helper == "timeout":
                raise subprocess.TimeoutExpired(cmd, 15)
            return MagicMock(returncode=0, stdout=json.dumps(config_helper_payload()), stderr="")
        if args[:3] == ["auth", "application-default", "print-access-token"]:
            if self.adc == "timeout":
                raise subprocess.TimeoutExpired(cmd, 15)
            if self.adc == "error":
                return MagicMock(returncode=1, stdout="", stderr="ERROR: Reauthentication failed.")
            return MagicMock(returncode=0, stdout="ya29.adc-token-value", stderr="")
        if args[:2] == ["auth", "print-access-token"]:
            return MagicMock(returncode=0, stdout="ya29.user-token-value", stderr="")
        if args[:2] == ["config", "get-value"]:
            return MagicMock(returncode=0, stdout="proj-a", stderr="")
        raise AssertionError(f"unexpected gcloud call: {args}")


class TestTimeoutDetection(unittest.TestCase):

    def _status(self, fake, logs_timeout=False):
        # A timeout logs a warning; capture it so it doesn't reach stderr.
        expect = self.assertLogs("gspot.gcloud", level="WARNING") if logs_timeout else contextlib.nullcontext()
        with patch("gspot.gcloud.find_gcloud_binary", return_value="/usr/bin/gcloud"), \
             patch("gspot.gcloud.subprocess.run", side_effect=fake), \
             patch("gspot.gcloud.get_effective_adc_path", return_value="/nonexistent/adc.json"), \
             patch("gspot.gcloud.is_network_reachable", return_value=True), \
             expect:
            return gcloud.fetch_full_status(include_slow=False)

    def test_an_adc_timeout_is_flagged(self):
        status = self._status(FakeGcloud(adc="timeout"), logs_timeout=True)
        self.assertEqual(status.state, AuthState.YELLOW)
        self.assertTrue(status.auth_check_timed_out)

    def test_gcloud_saying_no_is_not_a_timeout(self):
        status = self._status(FakeGcloud(adc="error"))
        self.assertEqual(status.state, AuthState.YELLOW)
        self.assertFalse(status.auth_check_timed_out)

    def test_a_helper_timeout_the_fallback_recovered_from_is_not_flagged(self):
        status = self._status(FakeGcloud(helper="timeout"), logs_timeout=True)
        self.assertEqual(status.state, AuthState.GREEN)
        self.assertFalse(status.auth_check_timed_out)

    def test_timeouts_on_other_threads_are_not_counted(self):
        def slow():
            with patch("gspot.gcloud.subprocess.run", side_effect=subprocess.TimeoutExpired("gcloud", 1)), \
                 self.assertLogs("gspot.gcloud", level="WARNING"):
                gcloud.run_gcloud_command(["anything"])

        with patch("gspot.gcloud.find_gcloud_binary", return_value="/usr/bin/gcloud"):
            other = threading.Thread(target=slow)
            result, timed_out = gcloud._with_timeout_flag(lambda: (other.start(), other.join())[1])()
        self.assertFalse(timed_out)


class TestTimeoutRetry(unittest.TestCase):

    def setUp(self):
        self.app = make_app(state=AuthState.GREEN, token_expiry_minutes=40)
        self.app.previous_state = AuthState.GREEN
        for target in ((self.app, "_maybe_auto_renew"),):
            p = patch.object(*target)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(self.app.notifier, "handle_state_transition")
        self.transition = p.start()
        self.addCleanup(p.stop)
        p = patch.object(self.app._stop_event, "wait", return_value=False)
        self.wait = p.start()
        self.addCleanup(p.stop)

    def _check(self, *statuses):
        with patch("gspot.app.fetch_full_status", side_effect=list(statuses)) as fetch:
            self.app._run_check()
        return fetch

    def test_retries_once_and_the_blip_never_alerts(self):
        blip = GSpotStatus(state=AuthState.YELLOW, auth_check_timed_out=True)
        fine = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=39)
        with self.assertLogs("gspot.app", level="INFO"):
            fetch = self._check(blip, fine)
        self.assertEqual(fetch.call_count, 2)
        self.wait.assert_called_once_with(AUTH_TIMEOUT_RETRY_DELAY_SECONDS)
        self.assertEqual(self.transition.call_args[0][0], AuthState.GREEN)
        self.assertEqual(self.app.status.state, AuthState.GREEN)

    def test_a_real_failure_still_alerts_after_the_retry(self):
        blip = GSpotStatus(state=AuthState.RED, auth_check_timed_out=True)
        with self.assertLogs("gspot.app", level="INFO"):
            fetch = self._check(blip, GSpotStatus(state=AuthState.RED, auth_check_timed_out=True))
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(self.transition.call_args[0][0], AuthState.RED)

    def test_no_retry_unless_it_was_green(self):
        self.app.previous_state = AuthState.RED
        fetch = self._check(GSpotStatus(state=AuthState.RED, auth_check_timed_out=True))
        self.assertEqual(fetch.call_count, 1)

    def test_no_retry_when_nothing_timed_out(self):
        fetch = self._check(GSpotStatus(state=AuthState.RED))
        self.assertEqual(fetch.call_count, 1)
        self.wait.assert_not_called()

    def test_quitting_during_the_pause_skips_the_retry(self):
        self.wait.return_value = True
        with self.assertLogs("gspot.app", level="INFO"):
            fetch = self._check(GSpotStatus(state=AuthState.YELLOW, auth_check_timed_out=True))
        self.assertEqual(fetch.call_count, 1)


class TestWakeSettle(unittest.TestCase):

    @staticmethod
    def _clock(*readings):
        """
        time.time() returning these readings, then the last one forever.

        Patching gspot.app.time.time patches time.time everywhere, and on
        Python < 3.13 logging calls it for every record it creates.
        """
        values = iter(readings)
        return lambda: next(values, readings[-1])

    def _wake(self, settle_result):
        app = make_app()
        app.check_interval = 300
        with patch.object(app._refresh_event, "wait", side_effect=[False, settle_result]) as wait, \
             patch("gspot.app.time.monotonic", side_effect=[0, 0]), \
             patch("gspot.app.time.time", side_effect=self._clock(100.0, 100.0 + 14400)), \
             self.assertLogs("gspot.app", level="INFO"):
            result = app._wait_for_next_poll()
        return result, wait

    def test_pauses_before_the_first_post_wake_check(self):
        result, wait = self._wake(settle_result=False)
        self.assertEqual(result, (False, True))
        self.assertEqual(wait.call_args_list[-1].kwargs, {"timeout": WAKE_SETTLE_SECONDS})
        self.assertEqual(WAKE_SETTLE_SECONDS, 4)

    def test_a_refresh_click_cuts_the_pause_short(self):
        result, _ = self._wake(settle_result=True)
        self.assertEqual(result, (True, True))


if __name__ == "__main__":
    unittest.main()
