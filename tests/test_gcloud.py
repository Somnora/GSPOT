import json
import os
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from gspot import gcloud
from gspot.clipboard import copy_to_clipboard
from gspot.config import AuthState, GSpotStatus, normalize_project_id
from gspot.gcloud import (
    BILLING_STATUS_UNAVAILABLE,
    activate_configuration,
    check_adc_auth,
    check_conflicting_env_vars,
    check_user_auth,
    fetch_full_status,
    generate_agent_env_export,
    list_accounts,
    get_active_account,
    get_active_project,
    get_billing_snapshot,
    invalidate_slow_cache,
    list_configurations,
    list_recent_projects,
    run_agent_health_doctor,
    set_active_account,
    set_active_project,
)
from gspot.icons import create_tray_icon
from gspot.notifications import NotificationManager
from tests.helpers import config_helper_payload

DELIVER = "gspot.notifications.NotificationManager._deliver"


class TestGSpotIcons(unittest.TestCase):
    """Test dynamic icon rendering across all AuthStates."""

    def test_icon_generation_states(self):
        for state in [AuthState.GREEN, AuthState.YELLOW, AuthState.RED, AuthState.SEARCHING]:
            icon_img = create_tray_icon(state, size=64)
            self.assertEqual(icon_img.size, (64, 64))
            self.assertEqual(icon_img.mode, "RGBA")


class TestGSpotStatusConfig(unittest.TestCase):
    """Test tooltip and status label helpers."""

    def test_tooltips(self):
        s = GSpotStatus(state=AuthState.GREEN, active_project="my-agent-proj")
        self.assertEqual(s.tooltip, "G-Spot: Active (my-agent-proj)")
        self.assertEqual(s.auth_label, "Active")

        s = GSpotStatus(state=AuthState.YELLOW, active_project="my-agent-proj")
        self.assertEqual(s.tooltip, "G-Spot: Partial Auth (my-agent-proj)")
        self.assertEqual(s.auth_label, "Partial Auth")

        s = GSpotStatus(state=AuthState.RED, active_project="my-agent-proj")
        self.assertEqual(s.tooltip, "G-Spot: Expired (my-agent-proj)")
        self.assertEqual(s.auth_label, "Expired")

        s = GSpotStatus(state=AuthState.SEARCHING)
        self.assertEqual(s.tooltip, "G-Spot: Searching...")
        self.assertEqual(s.auth_label, "Searching...")

        s = GSpotStatus(gcloud_installed=False)
        self.assertEqual(s.tooltip, "G-Spot: gcloud CLI missing")

    def test_tooltip_omits_placeholder_projects(self):
        for placeholder in ("None (Unset)", "N/A", "Searching...", ""):
            s = GSpotStatus(state=AuthState.RED, active_project=placeholder)
            self.assertEqual(s.tooltip, "G-Spot: Expired", placeholder)


class TestValidProjectId(unittest.TestCase):
    """Placeholders must never end up in a console URL or an env var."""

    def test_real_project_passes_through(self):
        self.assertEqual(GSpotStatus(active_project="my-proj-123").valid_project_id, "my-proj-123")

    def test_placeholders_are_none(self):
        for placeholder in ("", "Searching...", "None (Unset)", "None", "N/A", "   "):
            self.assertIsNone(GSpotStatus(active_project=placeholder).valid_project_id, placeholder)

    def test_default_status_has_no_project(self):
        self.assertIsNone(GSpotStatus().valid_project_id)

    def test_normalize_handles_none_and_whitespace(self):
        self.assertIsNone(normalize_project_id(None))
        self.assertEqual(normalize_project_id("  proj-a  "), "proj-a")


class TestGCloudOperations(unittest.TestCase):
    """Test gcloud CLI wrappers and output parsing."""

    @patch("gspot.gcloud.run_gcloud_command")
    def test_check_user_auth_valid(self, mock_cmd):
        mock_cmd.return_value = (0, "ya29.a0AfH6SMD_EXAMPLE_VALID_ACCESS_TOKEN", "")
        valid, token = check_user_auth()
        self.assertTrue(valid)
        self.assertIn("ya29", token)

    @patch("gspot.gcloud.run_gcloud_command")
    def test_check_user_auth_invalid(self, mock_cmd):
        mock_cmd.return_value = (1, "", "ERROR: (gcloud.auth.print-access-token) There are no credentials")
        valid, token = check_user_auth()
        self.assertFalse(valid)
        self.assertIsNone(token)

    @patch("gspot.gcloud.run_gcloud_command")
    def test_check_adc_auth_valid(self, mock_cmd):
        mock_cmd.return_value = (0, "ya29.a0AfH6SMD_EXAMPLE_VALID_ADC_TOKEN", "")
        valid, token = check_adc_auth()
        self.assertTrue(valid)
        self.assertIn("ya29", token)

    @patch("gspot.gcloud.run_gcloud_command")
    def test_check_adc_auth_invalid(self, mock_cmd):
        mock_cmd.return_value = (1, "", "ERROR: Application Default Credentials not found")
        valid, token = check_adc_auth()
        self.assertFalse(valid)
        self.assertIsNone(token)

    @patch("gspot.gcloud.run_gcloud_command")
    def test_get_active_project(self, mock_cmd):
        mock_cmd.return_value = (0, "my-production-agent-project", "")
        self.assertEqual(get_active_project(), "my-production-agent-project")

    @patch("gspot.gcloud.run_gcloud_command")
    def test_get_active_account(self, mock_cmd):
        mock_cmd.return_value = (0, "developer@example.com", "")
        self.assertEqual(get_active_account(), "developer@example.com")

    @patch("gspot.gcloud.run_gcloud_command")
    def test_list_recent_projects(self, mock_cmd):
        mock_cmd.return_value = (0, json.dumps([
            {"projectId": "proj-1", "name": "Proj One"},
            {"projectId": "proj-2", "name": "Proj\tTwo  Spaced"},
            {"projectId": "proj-3"},
        ]), "")
        projects = list_recent_projects(limit=5)
        self.assertEqual(projects, [
            ("proj-1", "Proj One"),
            ("proj-2", "Proj\tTwo  Spaced"),
            ("proj-3", "proj-3"),
        ])
        self.assertIn("--format=json(projectId,name)", mock_cmd.call_args[0][0])

    @patch("gspot.gcloud.run_gcloud_command")
    def test_list_recent_projects_skips_junk(self, mock_cmd):
        mock_cmd.return_value = (0, json.dumps(
            ["str", {"name": "no id"}, {"projectId": " "}, {"projectId": "ok-1", "name": ""}]), "")
        self.assertEqual(list_recent_projects(), [("ok-1", "ok-1")])

    @patch("gspot.gcloud.run_gcloud_command")
    def test_list_recent_projects_survives_bad_output(self, mock_cmd):
        for output in ("not json", json.dumps({"projectId": "x"})):
            mock_cmd.return_value = (0, output, "")
            self.assertEqual(list_recent_projects(), [])

    @patch("gspot.gcloud.run_gcloud_command")
    def test_list_configurations(self, mock_cmd):
        mock_cmd.return_value = (0, "default True\nstaging False\nprod False", "")
        configs = list_configurations()
        self.assertEqual(len(configs), 3)
        self.assertEqual(configs[0], ("default", True))
        self.assertEqual(configs[1], ("staging", False))

    @patch("gspot.gcloud.run_gcloud_command")
    def test_activate_configuration(self, mock_cmd):
        mock_cmd.return_value = (0, "Activated [staging].", "")
        success, msg = activate_configuration("staging")
        self.assertTrue(success)
        self.assertIn("staging", msg)

    @patch("gspot.gcloud.run_gcloud_command")
    def test_set_active_project(self, mock_cmd):
        mock_cmd.return_value = (0, "Updated property [core/project].", "")
        success, msg = set_active_project("new-proj-id")
        self.assertTrue(success)
        self.assertIn("new-proj-id", msg)

    @patch("gspot.gcloud.run_gcloud_command")
    def test_billing_snapshot_active(self, mock_cmd):
        mock_cmd.return_value = (0, '{"billingEnabled": true, "billingAccountName": "billingAccounts/012345-6789AB-CDEF01"}', "")
        billing_info = get_billing_snapshot("my-proj")
        self.assertIn("Active", billing_info)
        self.assertIn("012345-6789AB-CDEF01", billing_info)

    @patch("gspot.gcloud.run_gcloud_command")
    def test_billing_snapshot_permission_denied(self, mock_cmd):
        mock_cmd.return_value = (1, "", "ERROR: (gcloud.billing.projects.describe) PERMISSION_DENIED: The caller does not have permission")
        billing_info = get_billing_snapshot("my-proj")
        self.assertEqual(billing_info, "Access Restricted (No IAM)")

    @patch("gspot.gcloud.run_gcloud_command")
    def test_billing_snapshot_skips_placeholder_projects(self, mock_cmd):
        for placeholder in ("N/A", "None (Unset)", "Searching...", ""):
            self.assertEqual(get_billing_snapshot(placeholder), "No Project Selected")
        mock_cmd.assert_not_called()

    @patch("gspot.gcloud.run_gcloud_command")
    def test_billing_snapshot_unknown_error_is_transient(self, mock_cmd):
        mock_cmd.return_value = (-2, "", "Command timed out after 15 seconds")
        self.assertEqual(get_billing_snapshot("my-proj"), BILLING_STATUS_UNAVAILABLE)

    def test_generate_agent_env_export(self):
        export_str = generate_agent_env_export("ai-agent-proj", "/tmp/adc.json")
        self.assertIn('export GOOGLE_CLOUD_PROJECT="ai-agent-proj"', export_str)
        self.assertIn('export CLOUDSDK_CORE_PROJECT="ai-agent-proj"', export_str)
        self.assertIn('export GOOGLE_APPLICATION_CREDENTIALS="/tmp/adc.json"', export_str)
        self.assertIn('export VERTEX_AI_PROJECT="ai-agent-proj"', export_str)

    def test_env_export_includes_vertex_routing_vars(self):
        # Without these the Gen AI SDK talks to the Gemini Developer API and
        # ignores ADC entirely, which is the failure this export exists to stop.
        export_str = generate_agent_env_export("ai-agent-proj", "/tmp/adc.json")
        self.assertIn('export GOOGLE_CLOUD_LOCATION="global"', export_str)
        self.assertIn('export GOOGLE_GENAI_USE_VERTEXAI="true"', export_str)
        # Renamed var; the SDK reads both and warns only if they disagree.
        self.assertIn('export GOOGLE_GENAI_USE_ENTERPRISE="true"', export_str)

    def test_env_export_location_is_overridable(self):
        export_str = generate_agent_env_export(
            "ai-agent-proj", "/tmp/adc.json", location="us-west1"
        )
        self.assertIn('export GOOGLE_CLOUD_LOCATION="us-west1"', export_str)
        self.assertNotIn('GOOGLE_CLOUD_LOCATION="global"', export_str)

    def test_env_export_boolean_values_are_sdk_accepted(self):
        # The SDK does `value.lower() in ['true', '1']`; anything else is False.
        export_str = generate_agent_env_export("p", "/tmp/adc.json")
        for line in export_str.splitlines():
            if "GOOGLE_GENAI_USE_" in line:
                value = line.split("=", 1)[1].strip('"')
                self.assertIn(value.lower(), ("true", "1"), line)

    def test_env_export_blanks_unset_project(self):
        export_str = generate_agent_env_export("None (Unset)", "/tmp/adc.json")
        self.assertIn('export GOOGLE_CLOUD_PROJECT=""', export_str)

    def test_env_export_blanks_every_placeholder(self):
        for placeholder in ("N/A", "Searching..."):
            export_str = generate_agent_env_export(placeholder, "/tmp/adc.json")
            self.assertIn('export GOOGLE_CLOUD_PROJECT=""', export_str, placeholder)


    def test_run_agent_health_doctor(self):
        status = GSpotStatus(
            state=AuthState.GREEN,
            user_auth_valid=True,
            adc_auth_valid=True,
            active_project="demo-proj",
            active_account="test@example.com",
            token_expiry_minutes=55,
            gcloud_installed=True,
        )
        report = run_agent_health_doctor(status)
        self.assertEqual(report["active_project"], "demo-proj")
        self.assertEqual(report["active_account"], "test@example.com")
        self.assertIn("Valid ADC Active", report["adc_auth"])

    @patch("gspot.gcloud.find_gcloud_binary")
    @patch("gspot.gcloud.check_user_auth")
    @patch("gspot.gcloud.check_adc_auth")
    @patch("gspot.gcloud.get_active_project")
    @patch("gspot.gcloud.get_active_account")
    @patch("gspot.gcloud.get_billing_snapshot")
    @patch("gspot.gcloud.list_recent_projects")
    @patch("gspot.gcloud.list_configurations")
    @patch("gspot.gcloud.get_credential_expiry_minutes")
    @patch("gspot.gcloud.list_accounts", return_value=[("dev@example.com", True)])
    @patch("gspot.gcloud._run_config_helper", return_value=None)
    def test_fetch_full_status_green(self, _mock_helper, _mock_accounts, mock_expiry, mock_cfg, mock_rec, mock_bill, mock_acc, mock_proj, mock_adc, mock_user, mock_bin):
        invalidate_slow_cache()
        self.addCleanup(invalidate_slow_cache)
        mock_expiry.return_value = 47
        mock_bin.return_value = "/usr/local/bin/gcloud"
        mock_user.return_value = (True, "fake-user-token")
        mock_adc.return_value = (True, "fake-adc-token")
        mock_proj.return_value = "ai-project"
        mock_acc.return_value = "dev@example.com"
        mock_bill.return_value = "Active (Acct: 01A2B3)"
        mock_rec.return_value = [("ai-project", "AI Proj")]
        mock_cfg.return_value = [("default", True)]

        status = fetch_full_status()
        self.assertEqual(status.state, AuthState.GREEN)
        self.assertTrue(status.user_auth_valid)
        self.assertTrue(status.adc_auth_valid)
        self.assertEqual(status.active_project, "ai-project")
        self.assertEqual(status.active_account, "dev@example.com")
        self.assertEqual(status.token_expiry_minutes, 47)
        self.assertEqual(status.accounts, [("dev@example.com", True)])


class TestGcloudBinaryCache(unittest.TestCase):
    """find_gcloud_binary runs before every subprocess; it shouldn't hit disk each time."""

    def setUp(self):
        gcloud._reset_gcloud_binary_cache()
        self.addCleanup(gcloud._reset_gcloud_binary_cache)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.binary = os.path.join(self._tmp.name, "gcloud")
        with open(self.binary, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n")

    def test_found_path_is_cached(self):
        with patch.object(gcloud, "_locate_gcloud_binary", return_value=self.binary) as locate:
            self.assertEqual(gcloud.find_gcloud_binary(), self.binary)
            self.assertEqual(gcloud.find_gcloud_binary(), self.binary)
        self.assertEqual(locate.call_count, 1)

    def test_vanished_path_is_searched_for_again(self):
        with patch.object(gcloud, "_locate_gcloud_binary", return_value=self.binary) as locate:
            gcloud.find_gcloud_binary()
            os.unlink(self.binary)
            locate.return_value = "/somewhere/else/gcloud"
            self.assertEqual(gcloud.find_gcloud_binary(), "/somewhere/else/gcloud")
        self.assertEqual(locate.call_count, 2)

    def test_a_miss_is_not_cached(self):
        # Installing gcloud while G-Spot runs should be noticed next poll.
        with patch.object(gcloud, "_locate_gcloud_binary", return_value=None) as locate:
            self.assertIsNone(gcloud.find_gcloud_binary())
            locate.return_value = self.binary
            self.assertEqual(gcloud.find_gcloud_binary(), self.binary)
        self.assertEqual(locate.call_count, 2)


class TestCloudsdkConfig(unittest.TestCase):
    """CLOUDSDK_CONFIG moves gcloud's whole config dir, ADC file included."""

    def test_default_adc_path_follows_cloudsdk_config(self):
        with patch.dict(os.environ, {"CLOUDSDK_CONFIG": "/srv/gcloud-cfg"}, clear=False):
            self.assertEqual(
                gcloud.get_default_adc_path(),
                os.path.join("/srv/gcloud-cfg", "application_default_credentials.json"),
            )

    def test_cloudsdk_config_expands_home(self):
        with patch.dict(os.environ, {"CLOUDSDK_CONFIG": "~/alt-gcloud"}, clear=False):
            self.assertEqual(
                gcloud.get_gcloud_config_dir(), os.path.expanduser("~/alt-gcloud")
            )

    def test_platform_default_without_override(self):
        env = {k: v for k, v in os.environ.items() if k != "CLOUDSDK_CONFIG"}
        with patch.dict(os.environ, env, clear=True), patch("sys.platform", "linux"):
            self.assertEqual(
                gcloud.get_default_adc_path(),
                os.path.join(
                    os.path.expanduser("~/.config/gcloud"), "application_default_credentials.json"
                ),
            )

    def test_google_application_credentials_still_wins(self):
        with patch.dict(os.environ, {
            "CLOUDSDK_CONFIG": "/srv/gcloud-cfg",
            "GOOGLE_APPLICATION_CREDENTIALS": "/keys/sa.json",
        }, clear=False):
            self.assertEqual(gcloud.get_effective_adc_path(), "/keys/sa.json")


class TestConfigHelperConsolidation(unittest.TestCase):
    """One config-helper call replaces four gcloud processes when it can."""

    def setUp(self):
        gcloud.invalidate_slow_cache()
        self.addCleanup(gcloud.invalidate_slow_cache)
        self.mocks = {}
        for name, value in {
            "find_gcloud_binary": "/usr/bin/gcloud",
            "check_adc_auth": (True, "ya29.adc"),
            "get_active_project": "fallback-proj",
            "get_active_account": "fallback@example.com",
            "check_user_auth": (True, "ya29.user"),
            "get_credential_expiry_minutes": 33,
            "_get_adc_file_expiry_minutes": None,
            "list_accounts": [("me@example.com", True)],
            "list_recent_projects": [("proj-a", "A")],
            "list_configurations": [("default", True)],
            "get_billing_snapshot": "Active",
            "is_network_reachable": True,
        }.items():
            p = patch.object(gcloud, name, return_value=value)
            self.mocks[name] = p.start()
            self.addCleanup(p.stop)

    def _fetch(self, helper, **kwargs):
        with patch.object(gcloud, "_run_config_helper", return_value=helper):
            return gcloud.fetch_full_status(**kwargs)

    def test_complete_helper_output_needs_no_fallbacks(self):
        status = self._fetch(config_helper_payload(expiry_minutes=45))

        for fallback in ("get_active_project", "get_active_account", "check_user_auth",
                         "get_credential_expiry_minutes"):
            self.mocks[fallback].assert_not_called()
        self.assertEqual(status.active_project, "proj-a")
        self.assertEqual(status.active_account, "me@example.com")
        self.assertTrue(status.user_auth_valid)
        self.assertIn(status.token_expiry_minutes, (44, 45))
        self.assertEqual(status.state, AuthState.GREEN)

    def test_missing_project_falls_back_for_project_only(self):
        status = self._fetch(config_helper_payload(project=None))

        self.mocks["get_active_project"].assert_called_once_with()
        self.mocks["get_active_account"].assert_not_called()
        self.mocks["check_user_auth"].assert_not_called()
        self.assertEqual(status.active_project, "fallback-proj")
        self.assertEqual(status.active_account, "me@example.com")

    def test_missing_token_falls_back_to_print_access_token(self):
        status = self._fetch(config_helper_payload(token=None, expiry_minutes=None))
        self.mocks["check_user_auth"].assert_called_once_with()
        self.assertTrue(status.user_auth_valid)

    def test_helper_failure_falls_back_for_everything(self):
        status = self._fetch(None)

        for fallback in ("get_active_project", "get_active_account", "check_user_auth"):
            self.mocks[fallback].assert_called_once_with()
        self.assertEqual(status.active_project, "fallback-proj")
        self.assertEqual(status.active_account, "fallback@example.com")
        # The user token worked, so the helper failure was transient and the
        # expiry read gets one more try.
        self.assertEqual(status.token_expiry_minutes, 33)
        self.assertEqual(status.state, AuthState.GREEN)

    def test_dead_user_credential_with_live_adc_is_yellow(self):
        self.mocks["check_user_auth"].return_value = (False, None)
        self.mocks["_get_adc_file_expiry_minutes"].return_value = 20
        status = self._fetch(None)

        self.assertEqual(status.state, AuthState.YELLOW)
        self.assertFalse(status.user_auth_valid)
        self.assertEqual(status.token_expiry_minutes, 20)
        self.mocks["get_credential_expiry_minutes"].assert_not_called()

    def test_include_slow_false_skips_every_slow_call(self):
        status = self._fetch(config_helper_payload(), include_slow=False)

        for slow in ("list_recent_projects", "list_configurations",
                     "get_billing_snapshot", "list_accounts"):
            self.mocks[slow].assert_not_called()
        self.assertEqual(status.state, AuthState.GREEN)
        self.assertEqual(status.billing_info, gcloud.BILLING_NOT_CHECKED)
        self.assertEqual(status.recent_projects, [])
        self.assertEqual(status.accounts, [])

    def test_include_slow_true_still_reads_everything(self):
        status = self._fetch(config_helper_payload())
        self.assertEqual(status.billing_info, "Active")
        self.assertEqual(status.recent_projects, [("proj-a", "A")])
        self.assertEqual(status.accounts, [("me@example.com", True)])
        self.mocks["get_billing_snapshot"].assert_called_once_with("proj-a")

    def test_config_helper_and_adc_check_run_concurrently(self):
        # Each waits for the other; run one after the other, the barrier
        # would time out and break.
        barrier = threading.Barrier(2, timeout=5)

        def helper():
            barrier.wait()
            return config_helper_payload()

        def adc():
            barrier.wait()
            return True, "ya29.adc"

        with patch.object(gcloud, "_run_config_helper", side_effect=helper), \
             patch.object(gcloud, "check_adc_auth", side_effect=adc):
            status = gcloud.fetch_full_status(include_slow=False)
        self.assertEqual(status.state, AuthState.GREEN)

    def test_slow_calls_run_concurrently(self):
        barrier = threading.Barrier(3, timeout=5)

        def meet(value):
            def call(*_args, **_kwargs):
                barrier.wait()
                return value
            return call

        self.mocks["list_recent_projects"].side_effect = meet([("proj-a", "A")])
        self.mocks["list_configurations"].side_effect = meet([("default", True)])
        self.mocks["get_billing_snapshot"].side_effect = meet("Active")
        status = self._fetch(config_helper_payload())
        self.assertEqual(status.billing_info, "Active")


class TestRenewalConcurrency(unittest.TestCase):

    def test_adc_refresh_overlaps_the_user_refresh(self):
        barrier = threading.Barrier(2, timeout=5)
        readings = iter([4, 59])

        def expiry(min_expiry_minutes=0):
            value = next(readings)
            if min_expiry_minutes:
                barrier.wait()
            return value

        def adc():
            barrier.wait()
            return True, "ya29.adc"

        with patch.object(gcloud, "get_credential_expiry_minutes", side_effect=expiry), \
             patch.object(gcloud, "check_adc_auth", side_effect=adc):
            result = gcloud.renew_credentials(threshold_minutes=10)
        self.assertTrue(result.renewed)
        self.assertEqual(result.minutes_after, 59)


class TestAccountSwitching(unittest.TestCase):
    """list_accounts / set_active_account back the Switch Account submenu."""

    @patch("gspot.gcloud.run_gcloud_command")
    def test_list_accounts_marks_the_active_one(self, mock_run):
        mock_run.return_value = (0, json.dumps([
            {"account": "work@corp.com", "status": "ACTIVE"},
            {"account": "personal@gmail.com", "status": ""},
        ]), "")
        self.assertEqual(
            list_accounts(),
            [("work@corp.com", True), ("personal@gmail.com", False)],
        )

    @patch("gspot.gcloud.run_gcloud_command")
    def test_list_accounts_status_match_is_case_insensitive(self, mock_run):
        mock_run.return_value = (0, json.dumps(
            [{"account": "a@b.com", "status": "active"}]), "")
        self.assertEqual(list_accounts(), [("a@b.com", True)])

    @patch("gspot.gcloud.run_gcloud_command")
    def test_list_accounts_empty_when_none_credentialed(self, mock_run):
        mock_run.return_value = (0, "[]", "")
        self.assertEqual(list_accounts(), [])

    @patch("gspot.gcloud.run_gcloud_command")
    def test_list_accounts_survives_command_failure(self, mock_run):
        mock_run.return_value = (1, "", "ERROR: not logged in")
        self.assertEqual(list_accounts(), [])

    @patch("gspot.gcloud.run_gcloud_command")
    def test_list_accounts_survives_malformed_json(self, mock_run):
        mock_run.return_value = (0, "not json at all", "")
        self.assertEqual(list_accounts(), [])

    @patch("gspot.gcloud.run_gcloud_command")
    def test_list_accounts_skips_junk_entries(self, mock_run):
        mock_run.return_value = (0, json.dumps(
            ["a string", {"status": "ACTIVE"}, {"account": "  "},
             {"account": "ok@x.com", "status": "ACTIVE"}]), "")
        self.assertEqual(list_accounts(), [("ok@x.com", True)])

    @patch("gspot.gcloud.run_gcloud_command")
    def test_set_active_account_success(self, mock_run):
        mock_run.return_value = (0, "", "")
        ok, msg = set_active_account("work@corp.com")
        self.assertTrue(ok)
        self.assertIn("work@corp.com", msg)
        mock_run.assert_called_once_with(
            ["config", "set", "account", "work@corp.com"])

    @patch("gspot.gcloud.run_gcloud_command")
    def test_set_active_account_failure_returns_stderr(self, mock_run):
        mock_run.return_value = (1, "", "ERROR: no such account")
        ok, msg = set_active_account("ghost@corp.com")
        self.assertFalse(ok)
        self.assertIn("no such account", msg)


class TestNotifications(unittest.TestCase):
    """Test notification triggers on status transitions and popup dialogs."""

    @patch(DELIVER, return_value=True)
    def test_notification_on_green_to_red(self, mock_notify):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.RED, AuthState.GREEN)
        self.assertTrue(mock_notify.called)
        self.assertIn("Connection Lost", mock_notify.call_args.args[0])

    @patch(DELIVER, return_value=True)
    def test_notification_on_green_to_yellow(self, mock_notify):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.YELLOW, AuthState.GREEN)
        self.assertTrue(mock_notify.called)
        self.assertIn("Degraded", mock_notify.call_args.args[0])

    @patch(DELIVER, return_value=True)
    def test_no_notification_same_state(self, mock_notify):
        mgr = NotificationManager()
        mgr.popup_enabled = False
        mgr.handle_state_transition(AuthState.GREEN, AuthState.GREEN)
        self.assertFalse(mock_notify.called)

    @patch("subprocess.run")
    def test_popup_dialog_macos_confirm(self, mock_subproc):
        mock_res = MagicMock()
        mock_res.stdout = "button returned:Re-Authenticate Now"
        mock_subproc.return_value = mock_res

        callback_called = threading.Event()

        def confirm_cb():
            callback_called.set()

        mgr = NotificationManager()
        with patch("sys.platform", "darwin"):
            mgr.show_popup_dialog("Test Title", "Test Message", on_confirm=confirm_cb)

        self.assertTrue(callback_called.wait(timeout=2))

    @patch("gspot.notifications.NotificationManager.show_popup_dialog")
    @patch(DELIVER, return_value=True)
    def test_popup_triggered_on_auth_loss(self, mock_notify, mock_popup):
        mgr = NotificationManager()
        mgr.popup_enabled = True
        mgr.handle_state_transition(AuthState.RED, AuthState.GREEN)
        self.assertTrue(mock_popup.called)
        args, kwargs = mock_popup.call_args
        self.assertEqual(kwargs["title"], "G-Spot: Authentication Lost")


class TestGSpotApp(unittest.TestCase):
    """Test GSpotApp initialization and menu construction."""

    @patch("gspot.app.pystray.Icon")
    @patch("gspot.app.Settings.load")
    @patch("gspot.app.fetch_full_status")
    def test_menu_construction(self, mock_fetch, mock_load, _mock_icon):
        from gspot.app import GSpotApp
        from gspot.settings import Settings
        mock_load.return_value = Settings()
        mock_fetch.return_value = GSpotStatus(
            state=AuthState.GREEN,
            user_auth_valid=True,
            adc_auth_valid=True,
            active_project="demo-cloud-project",
            active_account="dev@example.com",
            token_expiry_minutes=42,
            billing_info="Active (Acct: 123)",
            recent_projects=[("demo-cloud-project", "Demo"), ("second-proj", "Second")],
            configurations=[("default", True), ("staging", False)],
        )

        app = GSpotApp(check_interval=60)
        app.status = mock_fetch.return_value
        menu = app._build_menu()
        self.assertIsNotNone(menu)
        # Verify menu items count
        self.assertTrue(len(menu.items) >= 8)


class TestTerminalAndClipboard(unittest.TestCase):
    """Test cross-platform interactive terminal launching and clipboard."""

    @patch("subprocess.run")
    def test_launch_terminal_macos(self, mock_run):
        from gspot.terminal import launch_auth_terminal
        mock_run.return_value = MagicMock(returncode=0, stderr="")
        with patch("sys.platform", "darwin"), \
             patch.dict("os.environ", {"GSPOT_TERMINAL": "terminal"}):
            res = launch_auth_terminal()
        self.assertTrue(res)
        argv = mock_run.call_args[0][0]
        self.assertEqual(argv[:2], ["osascript", "-e"])
        self.assertIn('tell application "Terminal"', argv[2])

    @patch("subprocess.Popen")
    def test_clipboard_copy(self, mock_popen):
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.communicate.return_value = (b"", b"")
        mock_popen.return_value = mock_proc

        with patch("sys.platform", "darwin"):
            res = copy_to_clipboard("export GOOGLE_CLOUD_PROJECT=test")
            self.assertTrue(res)


if __name__ == "__main__":
    unittest.main()
