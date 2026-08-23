"""Tests for token expiry, renewal, offline detection, and session policy surfacing."""

import json
import os
import socket
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from gspot.config import AuthState, GSpotStatus
from gspot.gcloud import (
    _parse_expiry_to_minutes,
    fetch_full_status,
    get_credential_expiry_minutes,
    is_network_reachable,
    renew_credentials,
)
from gspot.icons import create_tray_icon
from gspot.notifications import NotificationManager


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

        renewed, remaining = renew_credentials(threshold_minutes=10)
        self.assertTrue(renewed)
        self.assertEqual(remaining, 59)

    @patch("gspot.gcloud.check_adc_auth", return_value=(False, None))
    @patch("gspot.gcloud.get_credential_expiry_minutes")
    def test_reports_failure_when_expiry_does_not_move(self, mock_expiry, _mock_adc):
        mock_expiry.side_effect = [3, 3]

        renewed, remaining = renew_credentials(threshold_minutes=10)
        self.assertFalse(renewed)
        self.assertEqual(remaining, 3)

    @patch("gspot.gcloud.check_adc_auth", return_value=(False, None))
    @patch("gspot.gcloud.get_credential_expiry_minutes", return_value=None)
    def test_reports_failure_when_expiry_unknown(self, _mock_expiry, _mock_adc):
        renewed, remaining = renew_credentials()
        self.assertFalse(renewed)
        self.assertIsNone(remaining)


class TestConnectivity(unittest.TestCase):
    """Offline and expired are different problems and must look different."""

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
    @patch("gspot.gcloud.check_user_auth", return_value=(False, None))
    @patch("gspot.gcloud.check_adc_auth", return_value=(False, None))
    @patch("gspot.gcloud.get_active_project", return_value="proj")
    @patch("gspot.gcloud.get_active_account", return_value="dev@corp.com")
    @patch("gspot.gcloud.is_network_reachable", return_value=False)
    def test_total_failure_offline_is_not_red(self, *_mocks):
        status = fetch_full_status()
        self.assertEqual(status.state, AuthState.OFFLINE)
        self.assertFalse(status.network_reachable)
        self.assertIn("No network", status.error_message)

    @patch("gspot.gcloud.find_gcloud_binary", return_value="/usr/bin/gcloud")
    @patch("gspot.gcloud.check_user_auth", return_value=(False, None))
    @patch("gspot.gcloud.check_adc_auth", return_value=(False, None))
    @patch("gspot.gcloud.get_active_project", return_value="proj")
    @patch("gspot.gcloud.get_active_account", return_value="dev@corp.com")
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

    @patch("gspot.notifications.notification.notify")
    def test_first_check_red_notifies(self, mock_notify):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.RED, None)

        self.assertTrue(mock_notify.called)
        self.assertIn("Not Authenticated", mock_notify.call_args[1]["title"])

    @patch("gspot.notifications.NotificationManager.show_popup_dialog")
    @patch("gspot.notifications.notification.notify")
    def test_first_check_red_pops_dialog(self, _mock_notify, mock_popup):
        mgr = NotificationManager()
        mgr.popup_enabled = True
        mgr.handle_state_transition(AuthState.RED, None)

        self.assertTrue(mock_popup.called)

    @patch("gspot.notifications.notification.notify")
    def test_first_check_yellow_notifies(self, mock_notify):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.YELLOW, AuthState.SEARCHING)

        self.assertTrue(mock_notify.called)
        self.assertIn("Degraded", mock_notify.call_args[1]["title"])

    @patch("gspot.notifications.notification.notify")
    def test_first_check_green_stays_quiet(self, mock_notify):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.GREEN, None)

        self.assertFalse(mock_notify.called)

    @patch("gspot.notifications.NotificationManager.show_popup_dialog")
    @patch("gspot.notifications.notification.notify")
    def test_offline_never_pops_a_reauth_dialog(self, mock_notify, mock_popup):
        mgr = NotificationManager()
        mgr.popup_enabled = True
        mgr.handle_state_transition(AuthState.OFFLINE, AuthState.GREEN)

        self.assertFalse(mock_popup.called)
        self.assertTrue(mock_notify.called)
        self.assertIn("Offline", mock_notify.call_args[1]["title"])

    @patch("gspot.notifications.notification.notify")
    def test_offline_on_first_check_stays_quiet(self, mock_notify):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.OFFLINE, None)

        self.assertFalse(mock_notify.called)

    @patch("gspot.notifications.notification.notify")
    def test_notifications_disabled_suppresses_banners(self, mock_notify):
        mgr = NotificationManager()
        mgr.notifications_enabled = False
        mgr.handle_state_transition(AuthState.RED, None)

        self.assertFalse(mock_notify.called)

    @patch("gspot.notifications.notification.notify")
    def test_notifications_disabled_respects_force(self, mock_notify):
        mgr = NotificationManager()
        mgr.notifications_enabled = False
        result = mgr.send_notification("Title", "Message", force=True)

        self.assertTrue(result)
        self.assertTrue(mock_notify.called)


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

    def _make_app(self, status, settings=None):
        from gspot.app import GSpotApp
        from gspot.settings import Settings

        with patch("gspot.app.fetch_full_status", return_value=status), \
             patch("gspot.settings.Settings.load", return_value=settings or Settings()), \
             patch("gspot.app.create_tray_icon"), \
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
        mock_renew.return_value = (True, 58)
        status = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=4)
        app = self._make_app(status)

        with patch.object(app.notifier, "send_notification"), patch.object(app, "_update_ui"):
            app._maybe_auto_renew()

        self.assertTrue(mock_renew.called)
        self.assertEqual(app.status.token_expiry_minutes, 58)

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
        mock_renew.return_value = (False, 2)
        status = GSpotStatus(state=AuthState.GREEN, token_expiry_minutes=2)
        app = self._make_app(status)

        with patch.object(app.notifier, "send_notification") as mock_notify:
            app._maybe_auto_renew()

        self.assertIn("Renewal Failed", mock_notify.call_args[0][0])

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


if __name__ == "__main__":
    unittest.main()
