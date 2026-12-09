"""Tests for token expiry, renewal, offline detection, and session policy surfacing."""

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from gspot.config import AuthState, GSpotStatus
from gspot.gcloud import (
    RenewalResult,
    _parse_expiry_to_minutes,
    fetch_full_status,
    get_credential_expiry_minutes,
    invalidate_slow_cache,
    is_network_reachable,
    renew_credentials,
)
from gspot.icons import create_tray_icon
from gspot.notifications import NotificationManager
from tests.helpers import isolate_config_dir

# Notification tests patch the delivery seam rather than plyer: resolving
# plyer's proxy on macOS prints an ImportError traceback (it wants pyobjus),
# and these tests are about *whether* G-Spot alerts, not how a banner is drawn.
DELIVER = "gspot.notifications.NotificationManager._deliver"


def delivered_titles(mock_deliver):
    """Titles passed to _deliver, in call order."""
    return [c.args[0] for c in mock_deliver.call_args_list]


def wait_until(predicate, timeout=5.0):
    """Polls predicate until it is true or timeout passes; returns its last value."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _iso_in(minutes: int) -> str:
    """Builds an RFC3339 timestamp the given number of minutes from now."""
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


class TestExpiryParsing(unittest.TestCase):
    """Expiry timestamps arrive in several shapes across gcloud versions."""

    def test_parses_rfc3339_with_z(self):
        self.assertIn(_parse_expiry_to_minutes(_iso_in(50)), (49, 50))

    def test_parses_naive_timestamp_as_utc(self):
        naive = (datetime.now(timezone.utc) + timedelta(minutes=30)).replace(tzinfo=None).isoformat()
        self.assertIn(_parse_expiry_to_minutes(naive), (29, 30))

    def test_already_expired_clamps_to_zero(self):
        self.assertEqual(_parse_expiry_to_minutes(_iso_in(-120)), 0)

    def test_garbage_returns_none(self):
        self.assertIsNone(_parse_expiry_to_minutes("tomorrow-ish"))
        self.assertIsNone(_parse_expiry_to_minutes(""))


class TestCredentialExpiry(unittest.TestCase):
    """Expiry must come from local sources, never from a token in a URL."""

    @patch("gspot.gcloud.run_gcloud_command")
    def test_reads_expiry_from_config_helper(self, mock_cmd):
        payload = json.dumps({"credential": {"access_token": "ya29.x", "token_expiry": _iso_in(45)}})
        mock_cmd.return_value = (0, payload, "")

        self.assertIn(get_credential_expiry_minutes(), (44, 45))

    @patch("gspot.gcloud.run_gcloud_command")
    def test_min_expiry_flag_passed_when_renewing(self, mock_cmd):
        mock_cmd.return_value = (0, json.dumps({"credential": {"token_expiry": _iso_in(60)}}), "")
        get_credential_expiry_minutes(min_expiry_minutes=10)

        args = mock_cmd.call_args[0][0]
        self.assertIn("--min-expiry=10m", args)

    @patch("gspot.gcloud.run_gcloud_command")
    def test_no_min_expiry_flag_on_plain_read(self, mock_cmd):
        mock_cmd.return_value = (0, json.dumps({"credential": {"token_expiry": _iso_in(60)}}), "")
        get_credential_expiry_minutes()

        args = mock_cmd.call_args[0][0]
        self.assertFalse(any(a.startswith("--min-expiry") for a in args))

    @patch("gspot.gcloud.run_gcloud_command")
    def test_falls_back_to_adc_file(self, mock_cmd):
        mock_cmd.return_value = (1, "", "ERROR: config-helper unavailable")

        with tempfile.TemporaryDirectory() as tmp:
            adc_path = os.path.join(tmp, "application_default_credentials.json")
            with open(adc_path, "w", encoding="utf-8") as f:
                json.dump({"token_expiry": _iso_in(15)}, f)

            with patch("gspot.gcloud.get_effective_adc_path", return_value=adc_path):
                self.assertIn(get_credential_expiry_minutes(), (14, 15))

    @patch("gspot.gcloud.get_effective_adc_path", return_value="/nonexistent/adc.json")
    @patch("gspot.gcloud.run_gcloud_command")
    def test_returns_none_when_everything_fails(self, mock_cmd, _mock_path):
        mock_cmd.return_value = (1, "", "ERROR")
        self.assertIsNone(get_credential_expiry_minutes())


class TestRenewal(unittest.TestCase):
    """Auto-renew must actually renew, and must admit when it hasn't."""

    @patch("gspot.gcloud.check_adc_auth", return_value=(True, "ya29.adc"))
    @patch("gspot.gcloud.get_credential_expiry_minutes")
    def test_reports_renewed_when_expiry_extends(self, mock_expiry, _mock_adc):
        mock_expiry.side_effect = [4, 59]

        result = renew_credentials(threshold_minutes=10)
        self.assertTrue(result.renewed)
        self.assertTrue(result.user_renewed)
        self.assertTrue(result.adc_ok)
        self.assertEqual(result.minutes_after, 59)

    @patch("gspot.gcloud.check_adc_auth", return_value=(False, None))
    @patch("gspot.gcloud.get_credential_expiry_minutes")
    def test_reports_failure_when_expiry_does_not_move(self, mock_expiry, _mock_adc):
        mock_expiry.side_effect = [3, 3]

        result = renew_credentials(threshold_minutes=10)
        self.assertFalse(result.renewed)
        self.assertFalse(result.user_renewed)
        self.assertEqual(result.minutes_after, 3)

    @patch("gspot.gcloud.check_adc_auth", return_value=(False, None))
    @patch("gspot.gcloud.get_credential_expiry_minutes", return_value=None)
    def test_reports_failure_when_expiry_unknown(self, _mock_expiry, _mock_adc):
        result = renew_credentials()
        self.assertFalse(result.renewed)
        self.assertIsNone(result.minutes_after)

    @patch("gspot.gcloud.check_adc_auth", return_value=(True, "ya29.adc"))
    @patch("gspot.gcloud.get_credential_expiry_minutes")
    def test_unknown_before_and_short_after_is_not_renewed(self, mock_expiry, _mock_adc):
        # Regression: with no "before" reading, any "after" used to count as
        # renewed - including a token with 3 minutes left.
        mock_expiry.side_effect = [None, 3]

        result = renew_credentials(threshold_minutes=10)
        self.assertFalse(result.renewed)
        self.assertFalse(result.user_renewed)
        self.assertEqual(result.minutes_after, 3)

    @patch("gspot.gcloud.check_adc_auth", return_value=(True, "ya29.adc"))
    @patch("gspot.gcloud.get_credential_expiry_minutes")
    def test_unknown_before_and_ample_after_is_renewed(self, mock_expiry, _mock_adc):
        mock_expiry.side_effect = [None, 59]

        result = renew_credentials(threshold_minutes=10)
        self.assertTrue(result.renewed)
        self.assertEqual(result.minutes_after, 59)

    @patch("gspot.gcloud.check_adc_auth", return_value=(False, None))
    @patch("gspot.gcloud.get_credential_expiry_minutes")
    def test_user_refreshed_but_adc_failed_is_not_renewed(self, mock_expiry, _mock_adc):
        # Agents on the Gen AI / Vertex SDKs read ADC; a fresh user token
        # alone does not make them work again.
        mock_expiry.side_effect = [4, 59]

        result = renew_credentials(threshold_minutes=10)
        self.assertFalse(result.renewed)
        self.assertTrue(result.user_renewed)
        self.assertFalse(result.adc_ok)
        self.assertEqual(result.minutes_after, 59)


class TestConnectivity(unittest.TestCase):
    """Offline and expired are different problems and must look different."""

    def setUp(self):
        # fetch_full_status keeps a module-level slow-call cache; start clean
        # and leave nothing behind for the next test.
        invalidate_slow_cache()
        self.addCleanup(invalidate_slow_cache)

    @patch("gspot.gcloud.socket.create_connection")
    def test_reachable_when_socket_opens(self, mock_conn):
        mock_conn.return_value.__enter__.return_value = object()
        self.assertTrue(is_network_reachable())

    @patch("gspot.gcloud.socket.create_connection", side_effect=socket.gaierror("no DNS"))
    def test_unreachable_on_dns_failure(self, _mock_conn):
        self.assertFalse(is_network_reachable())

    @patch("gspot.gcloud.socket.create_connection", side_effect=OSError("network down"))
    def test_unreachable_on_os_error(self, _mock_conn):
        self.assertFalse(is_network_reachable())

    @patch("gspot.gcloud.find_gcloud_binary", return_value="/usr/bin/gcloud")
    @patch("gspot.gcloud._run_config_helper", return_value=None)
    @patch("gspot.gcloud.check_user_auth", return_value=(False, None))
    @patch("gspot.gcloud.check_adc_auth", return_value=(False, None))
    @patch("gspot.gcloud.get_active_project", return_value="proj")
    @patch("gspot.gcloud.get_active_account", return_value="dev@corp.com")
    @patch("gspot.gcloud.list_accounts", return_value=[])
    @patch("gspot.gcloud.list_configurations", return_value=[("default", True)])
    @patch("gspot.gcloud.is_network_reachable", return_value=False)
    def test_total_failure_offline_is_not_red(self, *_mocks):
        status = fetch_full_status()
        self.assertEqual(status.state, AuthState.OFFLINE)
        self.assertFalse(status.network_reachable)
        self.assertIn("No network", status.error_message)

    @patch("gspot.gcloud.find_gcloud_binary", return_value="/usr/bin/gcloud")
    @patch("gspot.gcloud._run_config_helper", return_value=None)
    @patch("gspot.gcloud.check_user_auth", return_value=(False, None))
    @patch("gspot.gcloud.check_adc_auth", return_value=(False, None))
    @patch("gspot.gcloud.get_active_project", return_value="proj")
    @patch("gspot.gcloud.get_active_account", return_value="dev@corp.com")
    @patch("gspot.gcloud.list_accounts", return_value=[])
    @patch("gspot.gcloud.list_configurations", return_value=[("default", True)])
    @patch("gspot.gcloud.is_network_reachable", return_value=True)
    def test_total_failure_online_is_red(self, *_mocks):
        status = fetch_full_status()
        self.assertEqual(status.state, AuthState.RED)
        self.assertTrue(status.network_reachable)

    def test_offline_icon_renders_in_gray(self):
        icon = create_tray_icon(AuthState.OFFLINE, size=64)
        self.assertEqual(icon.size, (64, 64))
        opaque = {c[:3] for _count, c in (icon.getcolors(maxcolors=1 << 16) or []) if c[3] > 200}
        self.assertIn((128, 134, 139), opaque)

    def test_offline_tooltip_says_offline(self):
        status = GSpotStatus(state=AuthState.OFFLINE, active_project="my-proj")
        self.assertIn("Offline", status.tooltip)
        self.assertEqual(status.auth_label, "Offline")


class TestStartupAlerting(unittest.TestCase):
    """Opening a laptop to dead credentials is the most common real case."""

    @patch(DELIVER, return_value=True)
    def test_first_check_red_notifies(self, mock_deliver):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.RED, None)

        self.assertTrue(mock_deliver.called)
        self.assertIn("Not Authenticated", mock_deliver.call_args.args[0])

    @patch("gspot.notifications.NotificationManager.show_popup_dialog")
    @patch(DELIVER, return_value=True)
    def test_first_check_red_pops_dialog(self, _mock_deliver, mock_popup):
        mgr = NotificationManager()
        mgr.popup_enabled = True
        mgr.handle_state_transition(AuthState.RED, None)

        self.assertTrue(mock_popup.called)

    @patch(DELIVER, return_value=True)
    def test_first_check_yellow_notifies(self, mock_deliver):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.YELLOW, AuthState.SEARCHING)

        self.assertTrue(mock_deliver.called)
        self.assertIn("Degraded", mock_deliver.call_args.args[0])

    @patch(DELIVER, return_value=True)
    def test_first_check_green_stays_quiet(self, mock_deliver):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.GREEN, None)

        self.assertFalse(mock_deliver.called)

    @patch("gspot.notifications.NotificationManager.show_popup_dialog")
    @patch(DELIVER, return_value=True)
    def test_offline_never_pops_a_reauth_dialog(self, mock_deliver, mock_popup):
        mgr = NotificationManager()
        mgr.popup_enabled = True
        mgr.handle_state_transition(AuthState.OFFLINE, AuthState.GREEN)

        self.assertFalse(mock_popup.called)
        self.assertTrue(mock_deliver.called)
        self.assertIn("Offline", mock_deliver.call_args.args[0])

    @patch(DELIVER, return_value=True)
    def test_offline_on_first_check_stays_quiet(self, mock_deliver):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.OFFLINE, None)

        self.assertFalse(mock_deliver.called)

    @patch(DELIVER, return_value=True)
    def test_notifications_disabled_suppresses_banners(self, mock_deliver):
        mgr = NotificationManager()
        mgr.notifications_enabled = False
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.RED, None)

        self.assertFalse(mock_deliver.called)

    @patch(DELIVER, return_value=True)
    def test_notifications_disabled_respects_force(self, mock_deliver):
        mgr = NotificationManager()
        mgr.notifications_enabled = False
        result = mgr.send_notification("Title", "Message", force=True)

        self.assertTrue(result)
        self.assertTrue(mock_deliver.called)


class TestDegradationFromOfflineAndPartial(unittest.TestCase):
    """
    Regression: alerts used to fire only from GREEN or at startup, so coming
    back online to dead credentials, or partial auth decaying to none, was
    silent - the icon changed colour and nothing else happened.
    """

    def _transition(self, current, previous, popups=True):
        mgr = NotificationManager()
        mgr.popup_enabled = popups
        with patch(DELIVER, return_value=True) as deliver, \
             patch.object(NotificationManager, "show_popup_dialog") as popup:
            mgr.handle_state_transition(current, previous, on_reauth_confirm=lambda: None)
        return delivered_titles(deliver), popup

    def test_offline_to_red_alerts_and_pops(self):
        titles, popup = self._transition(AuthState.RED, AuthState.OFFLINE)
        self.assertEqual(len(titles), 1)
        self.assertIn("Back Online", titles[0])
        self.assertTrue(popup.called)

    def test_offline_to_yellow_alerts_and_pops(self):
        titles, popup = self._transition(AuthState.YELLOW, AuthState.OFFLINE)
        self.assertEqual(len(titles), 1)
        self.assertIn("Degraded", titles[0])
        self.assertTrue(popup.called)

    def test_yellow_to_red_alerts_and_pops(self):
        titles, popup = self._transition(AuthState.RED, AuthState.YELLOW)
        self.assertEqual(len(titles), 1)
        self.assertIn("Connection Lost", titles[0])
        self.assertTrue(popup.called)

    def test_popups_disabled_still_sends_the_banner(self):
        titles, popup = self._transition(AuthState.RED, AuthState.OFFLINE, popups=False)
        self.assertEqual(len(titles), 1)
        self.assertFalse(popup.called)

    def test_red_to_yellow_is_a_quiet_partial_recovery(self):
        titles, popup = self._transition(AuthState.YELLOW, AuthState.RED)
        self.assertEqual(titles, [])
        self.assertFalse(popup.called)

    def test_offline_to_green_stays_quiet(self):
        titles, popup = self._transition(AuthState.GREEN, AuthState.OFFLINE)
        self.assertEqual(titles, [])
        self.assertFalse(popup.called)


class TestPopupStacking(unittest.TestCase):
    """A poll landing while a popup is unanswered must not stack a second one."""

    def test_second_popup_is_refused_while_first_is_open(self):
        release = threading.Event()
        shown = []

        def blocking_dialog(_self, title, *_args):
            shown.append(title)
            release.wait(timeout=5)
            return False

        mgr = NotificationManager()
        unlocked = lambda: not mgr._popup_lock.locked()
        with patch.object(NotificationManager, "_run_popup_dialog", blocking_dialog):
            self.assertTrue(mgr.show_popup_dialog("first", "m"))
            self.assertFalse(mgr.show_popup_dialog("second", "m"))
            release.set()

            # Once the first is answered, a new popup is allowed again.
            self.assertTrue(wait_until(unlocked))
            self.assertTrue(mgr.show_popup_dialog("third", "m"))
            self.assertTrue(wait_until(unlocked))

        self.assertEqual(shown, ["first", "third"])

    def test_confirm_runs_after_the_lock_is_released(self):
        seen = {}
        done = threading.Event()
        mgr = NotificationManager()

        def on_confirm():
            seen["locked"] = mgr._popup_lock.locked()
            done.set()

        with patch.object(NotificationManager, "_run_popup_dialog", return_value=True):
            mgr.show_popup_dialog("t", "m", on_confirm=on_confirm)
            self.assertTrue(done.wait(timeout=5))

        self.assertFalse(seen["locked"])

    def test_failed_dialog_releases_the_lock(self):
        mgr = NotificationManager()
        with patch.object(NotificationManager, "_run_popup_dialog", side_effect=RuntimeError("boom")), \
             self.assertLogs("gspot.notifications", level="ERROR"):
            mgr.show_popup_dialog("t", "m")
            self.assertTrue(wait_until(lambda: not mgr._popup_lock.locked()))


class TestSessionPolicyDetection(unittest.TestCase):
    """Session length is a Workspace policy, so the account domain decides the UI."""

    def test_workspace_account_is_not_personal(self):
        status = GSpotStatus(active_account="dev@company.com")
        self.assertEqual(status.account_domain, "company.com")
        self.assertFalse(status.is_personal_account)

    def test_gmail_account_is_personal(self):
        status = GSpotStatus(active_account="someone@gmail.com")
        self.assertTrue(status.is_personal_account)

    def test_googlemail_account_is_personal(self):
        self.assertTrue(GSpotStatus(active_account="someone@googlemail.com").is_personal_account)

    def test_domain_matching_is_case_insensitive(self):
        self.assertTrue(GSpotStatus(active_account="Someone@GMail.com").is_personal_account)

    def test_unset_account_has_no_domain(self):
        status = GSpotStatus(active_account="None (Unset)")
        self.assertIsNone(status.account_domain)
        self.assertFalse(status.is_personal_account)


class TestAppBehavior(unittest.TestCase):
    """App-level wiring: menu gating, real renewal, and persisted toggles."""

    def setUp(self):
        isolate_config_dir(self)

    def _make_app(self, status, settings=None):
        from gspot.app import GSpotApp
        from gspot.settings import Settings

        with patch("gspot.app.fetch_full_status", return_value=status), \
             patch("gspot.settings.Settings.load", return_value=settings or Settings()), \
             patch("gspot.app.get_tray_icon"), \
             patch("gspot.app.pystray.Icon"):
            app = GSpotApp(check_interval=60)
            app.status = status
            return app

    def _labels(self, items):
        return [getattr(i, "text", "") for i in items]

    def test_session_menu_offers_admin_link_for_workspace_account(self):
        app = self._make_app(GSpotStatus(active_account="dev@company.com"))
        labels = self._labels(app._build_session_policy_items())

        self.assertTrue(any("Session Length Settings" in l for l in labels))
        self.assertTrue(any("company.com" in l for l in labels))

    def test_session_menu_explains_itself_for_personal_account(self):
        app = self._make_app(GSpotStatus(active_account="someone@gmail.com"))
        labels = self._labels(app._build_session_policy_items())

        self.assertTrue(any("Personal account" in l for l in labels))
        self.assertFalse(any("Session Length Settings" in l for l in labels))

    def test_session_menu_always_offers_docs(self):
        for account in ("dev@company.com", "someone@gmail.com", "None (Unset)"):
            app = self._make_app(GSpotStatus(active_account=account))
            labels = self._labels(app._build_session_policy_items())
            self.assertTrue(any("expire" in l for l in labels), account)

    @patch("gspot.app.renew_credentials")
    def test_auto_renew_actually_calls_renewal(self, mock_renew):
        mock_renew.return_value = RenewalResult(True, 58, user_renewed=True, adc_ok=True)
        status = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=4)
        app = self._make_app(status)

        with patch.object(app.notifier, "send_notification") as mock_notify, \
             patch.object(app, "_update_ui"), \
             patch.object(app, "_run_check") as mock_check:
            app._maybe_auto_renew()

        # Default threshold 10, plus the rounding buffer.
        mock_renew.assert_called_once_with(threshold_minutes=12)
        self.assertEqual(app.status.token_expiry_minutes, 58)
        # Routine success is quiet by default (Notify on Auto-Renew is off).
        mock_notify.assert_not_called()
        # A successful renewal re-reads status straight away, without
        # re-entering auto-renew.
        mock_check.assert_called_once_with(allow_auto_renew=False)

    @patch("gspot.app.renew_credentials")
    def test_auto_renew_admits_when_only_adc_failed(self, mock_renew):
        mock_renew.return_value = RenewalResult(False, 58, user_renewed=True, adc_ok=False)
        app = self._make_app(GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=4))

        with patch.object(app.notifier, "send_notification") as mock_notify, \
             patch.object(app, "_update_ui"), \
             patch.object(app, "_run_check") as mock_check:
            app._maybe_auto_renew()

        self.assertIn("ADC Not Renewed", mock_notify.call_args[0][0])
        self.assertEqual(app.status.token_expiry_minutes, 58)
        mock_check.assert_called_once_with(allow_auto_renew=False)

    @patch("gspot.app.renew_credentials")
    def test_auto_renew_reads_status_under_the_lock(self, mock_renew):
        mock_renew.return_value = RenewalResult(False, 2)
        app = self._make_app(GSpotStatus())
        app._lock = RecordingLock()
        app.status = LockAuditingStatus(
            state=AuthState.GREEN, token_expiry_minutes=2, lock=app._lock
        )

        with patch.object(app.notifier, "send_notification"):
            app._maybe_auto_renew()

        self.assertTrue(mock_renew.called)
        self.assertTrue(app.status.audited_reads)
        self.assertTrue(all(app.status.audited_reads), "status read outside self._lock")

    @patch("gspot.app.renew_credentials")
    def test_auto_renew_skipped_when_plenty_of_time(self, mock_renew):
        status = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=55)
        app = self._make_app(status)
        app._maybe_auto_renew()

        self.assertFalse(mock_renew.called)

    @patch("gspot.app.renew_credentials")
    def test_auto_renew_skipped_when_disabled(self, mock_renew):
        from gspot.settings import Settings

        status = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=2)
        app = self._make_app(status, settings=Settings(auto_renew_enabled=False))
        app._maybe_auto_renew()

        self.assertFalse(mock_renew.called)

    @patch("gspot.app.renew_credentials")
    def test_auto_renew_reports_failure_honestly(self, mock_renew):
        mock_renew.return_value = RenewalResult(False, 2)
        status = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=2)
        app = self._make_app(status)

        with patch.object(app.notifier, "send_notification") as mock_notify, \
             patch.object(app, "_run_check") as mock_check:
            app._maybe_auto_renew()

        self.assertIn("Renewal Failed", mock_notify.call_args[0][0])
        self.assertFalse(mock_check.called)

    @patch("gspot.app.renew_credentials")
    def test_auto_renew_skipped_when_offline(self, mock_renew):
        status = GSpotStatus(state=AuthState.OFFLINE, token_expiry_minutes=2)
        app = self._make_app(status)
        app._maybe_auto_renew()

        self.assertFalse(mock_renew.called)

    def test_toggling_auto_renew_persists(self):
        app = self._make_app(GSpotStatus())

        with patch.object(app.settings, "save", return_value=True) as mock_save, \
             patch.object(app.notifier, "send_notification"), \
             patch.object(app, "_update_ui"):
            app._on_toggle_auto_renew(None, None)

        self.assertFalse(app.settings.auto_renew_enabled)
        self.assertTrue(mock_save.called)

    def test_toggling_notifications_persists_and_updates_notifier(self):
        app = self._make_app(GSpotStatus())

        with patch.object(app.settings, "save", return_value=True) as mock_save, \
             patch.object(app.notifier, "send_notification"), \
             patch.object(app, "_update_ui"):
            app._on_toggle_notifications(None, None)

        self.assertFalse(app.settings.notifications_enabled)
        self.assertFalse(app.notifier.notifications_enabled)
        self.assertTrue(mock_save.called)

    def test_toggling_popups_persists_and_updates_notifier(self):
        app = self._make_app(GSpotStatus())

        with patch.object(app.settings, "save", return_value=True) as mock_save, \
             patch.object(app.notifier, "send_notification"), \
             patch.object(app, "_update_ui"):
            app._on_toggle_popup_alerts(None, None)

        self.assertFalse(app.settings.popup_alerts_enabled)
        self.assertFalse(app.notifier.popup_enabled)
        self.assertTrue(mock_save.called)

    def test_settings_are_mutated_and_saved_under_the_lock(self):
        app = self._make_app(GSpotStatus())
        app._lock = RecordingLock()
        held_during_save = []

        def record_save():
            held_during_save.append(app._lock.held)
            return True

        with patch.object(app.settings, "save", side_effect=record_save), \
             patch.object(app.notifier, "send_notification"), \
             patch.object(app, "_update_ui"):
            app._on_toggle_auto_renew(None, None)
            app._on_toggle_notifications(None, None)
            app._on_toggle_popup_alerts(None, None)
            app._on_toggle_quick_link("bigquery")
            app._on_reset_quick_links()

        self.assertEqual(len(held_during_save), 5)
        self.assertTrue(all(held_during_save), held_during_save)


class TestSwitchActionFeedback(unittest.TestCase):
    """A failed switch used to be logged and otherwise silent."""

    def setUp(self):
        isolate_config_dir(self)

    def _make_app(self):
        from gspot.app import GSpotApp
        from gspot.settings import Settings

        with patch("gspot.settings.Settings.load", return_value=Settings()), \
             patch("gspot.app.get_tray_icon"), \
             patch("gspot.app.pystray.Icon"):
            return GSpotApp(check_interval=60)

    def _run_switch(self, target, invoke, result):
        app = self._make_app()
        refreshed = threading.Event()
        with patch(target, return_value=result), \
             patch.object(app.notifier, "send_notification") as mock_notify, \
             patch.object(app, "trigger_refresh", side_effect=refreshed.set):
            invoke(app)
            self.assertTrue(refreshed.wait(timeout=5), "switch task never finished")
        return mock_notify

    def test_failed_project_switch_notifies_with_the_reason(self):
        mock_notify = self._run_switch(
            "gspot.app.set_active_project",
            lambda app: app._on_switch_project("locked-proj"),
            (False, "ERROR: (gcloud.config.set) PERMISSION_DENIED\nstack trace junk"),
        )
        title, message = mock_notify.call_args[0][:2]
        self.assertIn("Project Switch Failed", title)
        self.assertIn("PERMISSION_DENIED", message)
        self.assertIn("locked-proj", message)
        self.assertNotIn("stack trace junk", message)

    def test_failed_profile_switch_notifies(self):
        mock_notify = self._run_switch(
            "gspot.app.activate_configuration",
            lambda app: app._on_switch_config("staging"),
            (False, "ERROR: Cannot activate configuration [staging]"),
        )
        self.assertIn("Profile Switch Failed", mock_notify.call_args[0][0])

    def test_failed_account_switch_notifies(self):
        mock_notify = self._run_switch(
            "gspot.app.set_active_account",
            lambda app: app._on_switch_account("ghost@corp.com"),
            (False, "ERROR: no such account"),
        )
        self.assertIn("Account Switch Failed", mock_notify.call_args[0][0])

    def test_successful_switch_still_confirms(self):
        mock_notify = self._run_switch(
            "gspot.app.set_active_project",
            lambda app: app._on_switch_project("good-proj"),
            (True, "Switched active project to good-proj"),
        )
        self.assertIn("Project Switched", mock_notify.call_args[0][0])


class RecordingLock:
    """An RLock stand-in that knows whether it is currently held."""

    def __init__(self):
        self._lock = threading.RLock()
        self._depth = 0

    def __enter__(self):
        self._lock.acquire()
        self._depth += 1
        return self

    def __exit__(self, *exc):
        self._depth -= 1
        self._lock.release()
        return False

    @property
    def held(self) -> bool:
        return self._depth > 0


class LockAuditingStatus(GSpotStatus):
    """A status that records, per read of state/expiry, whether a lock was held."""

    def __init__(self, *args, lock=None, **kwargs):
        super().__init__(*args, **kwargs)
        object.__setattr__(self, "_audit_lock", lock)
        object.__setattr__(self, "audited_reads", [])

    def __getattribute__(self, name):
        if name in ("state", "token_expiry_minutes"):
            lock = object.__getattribute__(self, "_audit_lock")
            if lock is not None:
                object.__getattribute__(self, "audited_reads").append(lock.held)
        return super().__getattribute__(name)


if __name__ == "__main__":
    unittest.main()
