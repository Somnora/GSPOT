"""AI-agent ergonomics: ADC quota project drift, env export syntaxes, --env, packaging.

gcloud is always mocked: nothing here may change the real ADC file.
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gspot import cli, headless
from gspot.config import AuthState, GSpotStatus
from gspot.gcloud import (
    EXPORT_SHELLS,
    default_export_shell,
    generate_agent_env_export,
    read_adc_metadata,
    run_agent_health_doctor,
    set_adc_quota_project,
)
from gspot.settings import Settings
from tests.test_headless import make_status
from tests.test_polling import make_app

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NASTY_PATH = '/tmp/my "adc" $HOME `whoami` \\ it\'s ${X}.json'


def write_json(directory, payload, name="adc.json"):
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(payload if isinstance(payload, str) else json.dumps(payload))
    return path


def env_lines(text):
    return dict(line.split("=", 1) for line in text.splitlines())


class TestReadAdcMetadata(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def test_reads_quota_project_and_type_only(self):
        path = write_json(self.dir, {
            "type": "authorized_user",
            "quota_project_id": "billing-proj",
            "client_id": "id",
            "client_secret": "SECRET-VALUE",
            "refresh_token": "REFRESH-VALUE",
        })
        result = read_adc_metadata(path)
        self.assertEqual(result, ("billing-proj", "authorized_user"))
        self.assertNotIn("SECRET-VALUE", repr(result))
        self.assertNotIn("REFRESH-VALUE", repr(result))

    def test_absent_quota_project(self):
        path = write_json(self.dir, {"type": "service_account"})
        self.assertEqual(read_adc_metadata(path), (None, "service_account"))

    def test_blank_and_non_string_values_are_none(self):
        path = write_json(self.dir, {"type": 7, "quota_project_id": "  "})
        self.assertEqual(read_adc_metadata(path), (None, None))

    def test_missing_unparseable_and_non_object_files(self):
        self.assertEqual(read_adc_metadata(os.path.join(self.dir, "nope.json")), (None, None))
        self.assertEqual(read_adc_metadata(write_json(self.dir, "{not json", "bad.json")), (None, None))
        self.assertEqual(read_adc_metadata(write_json(self.dir, [1, 2], "list.json")), (None, None))

    def test_defaults_to_the_effective_adc_path(self):
        path = write_json(self.dir, {"type": "authorized_user", "quota_project_id": "q"})
        with patch("gspot.gcloud.get_effective_adc_path", return_value=path):
            self.assertEqual(read_adc_metadata(), ("q", "authorized_user"))

    def test_status_carries_the_metadata(self):
        from gspot.gcloud import fetch_full_status
        from tests.helpers import config_helper_payload

        path = write_json(self.dir, {"type": "authorized_user", "quota_project_id": "other-proj"})
        with patch("gspot.gcloud.find_gcloud_binary", return_value="/usr/bin/gcloud"), \
             patch("gspot.gcloud._run_config_helper", return_value=config_helper_payload(project="proj-a")), \
             patch("gspot.gcloud.check_adc_auth", return_value=(True, "ya29.token-value")), \
             patch("gspot.gcloud.get_effective_adc_path", return_value=path), \
             patch("gspot.gcloud.check_conflicting_env_vars", return_value=[]):
            status = fetch_full_status(include_slow=False)

        self.assertEqual(status.adc_quota_project, "other-proj")
        self.assertEqual(status.adc_credential_type, "authorized_user")
        self.assertTrue(status.adc_quota_drift)


class TestQuotaDrift(unittest.TestCase):

    def test_drift_cases(self):
        cases = [
            (dict(active_project="a", adc_quota_project="b"), True),
            (dict(active_project="a", adc_quota_project="a"), False),
            (dict(active_project="a", adc_quota_project=None), False),
            (dict(active_project="N/A", adc_quota_project="b"), False),
            (dict(active_project="Searching...", adc_quota_project="b"), False),
        ]
        for kwargs, expected in cases:
            self.assertEqual(GSpotStatus(**kwargs).adc_quota_drift, expected, kwargs)


class TestHealthDoctor(unittest.TestCase):

    def _doctor(self, env=None, **status_kwargs):
        defaults = dict(
            active_project="proj-a",
            adc_auth_valid=True,
            adc_file_exists=True,
            adc_file_path="/x/adc.json",
            adc_credential_type="authorized_user",
        )
        defaults.update(status_kwargs)
        environ = {k: v for k, v in os.environ.items() if k != "CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT"}
        environ.update(env or {})
        with patch.dict(os.environ, environ, clear=True), \
             patch("gspot.gcloud.check_conflicting_env_vars", return_value=[]):
            return run_agent_health_doctor(GSpotStatus(**defaults))

    def test_flags_quota_project_drift(self):
        result = self._doctor(adc_quota_project="billing-other")
        self.assertIn("MISMATCH", result["adc_quota_project"])
        self.assertIn("billing-other", result["adc_quota_project"])
        self.assertIn("proj-a", result["adc_quota_project"])

    def test_matching_quota_project(self):
        self.assertEqual(
            self._doctor(adc_quota_project="proj-a")["adc_quota_project"],
            "proj-a (matches active project)",
        )

    def test_unset_quota_project_on_user_adc_is_called_out(self):
        self.assertIn("NOT SET", self._doctor(adc_quota_project=None)["adc_quota_project"])

    def test_unset_quota_project_on_service_account_is_fine(self):
        verdict = self._doctor(adc_quota_project=None, adc_credential_type="service_account")
        self.assertIn("service account", verdict["adc_quota_project"])
        self.assertNotIn("NOT SET", verdict["adc_quota_project"])

    def test_reports_credential_type(self):
        self.assertEqual(self._doctor()["adc_credential_type"], "authorized_user")
        self.assertEqual(self._doctor(adc_credential_type=None)["adc_credential_type"], "Unknown")

    def test_reports_gcloud_impersonation(self):
        sa = "agent@proj-a.iam.gserviceaccount.com"
        result = self._doctor(env={"CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT": sa})
        self.assertIn(sa, result["impersonation"])
        self.assertEqual(self._doctor()["impersonation"], "None")


class TestSetAdcQuotaProject(unittest.TestCase):

    @patch("gspot.gcloud.run_gcloud_command", return_value=(0, "", "Credentials saved"))
    def test_runs_set_quota_project(self, mock_run):
        ok, msg = set_adc_quota_project("proj-a")
        self.assertTrue(ok)
        self.assertIn("proj-a", msg)
        self.assertEqual(
            mock_run.call_args[0][0],
            ["auth", "application-default", "set-quota-project", "proj-a"],
        )

    @patch("gspot.gcloud.run_gcloud_command", return_value=(1, "", "ERROR: serviceusage.services.use denied"))
    def test_failure_returns_gclouds_reason(self, _mock_run):
        ok, msg = set_adc_quota_project("proj-a")
        self.assertFalse(ok)
        self.assertIn("serviceusage.services.use", msg)

    @patch("gspot.gcloud.run_gcloud_command")
    def test_placeholder_project_never_reaches_gcloud(self, mock_run):
        for bogus in ("", "N/A", "Searching...", None):
            ok, _ = set_adc_quota_project(bogus)
            self.assertFalse(ok, bogus)
        mock_run.assert_not_called()


class TestQuotaSyncMenu(unittest.TestCase):

    def _item(self, **status_kwargs):
        app = make_app(**status_kwargs)
        return app._build_quota_sync_item()

    def test_labels_show_current_state(self):
        base = dict(active_project="proj-a", adc_file_exists=True, adc_credential_type="authorized_user")
        self.assertIn("(currently other)", self._item(adc_quota_project="other", **base).text)
        self.assertIn("(in sync)", self._item(adc_quota_project="proj-a", **base).text)
        self.assertIn("(not set)", self._item(adc_quota_project=None, **base).text)

    def test_enabled_only_when_there_is_something_to_sync(self):
        base = dict(active_project="proj-a", adc_file_exists=True, adc_credential_type="authorized_user")
        self.assertTrue(self._item(**base).enabled)
        self.assertFalse(self._item(**dict(base, active_project="N/A")).enabled)
        self.assertFalse(self._item(**dict(base, adc_file_exists=False)).enabled)
        self.assertFalse(self._item(**dict(base, adc_credential_type="service_account")).enabled)

    def test_menu_contains_the_action_and_the_toggle(self):
        app = make_app(active_project="proj-a", adc_file_exists=True)
        texts = []

        def walk(menu):
            for item in menu.items:
                texts.append(item.text)
                if item.submenu:
                    walk(item.submenu)

        walk(app._build_menu())
        self.assertTrue(any(t.startswith("Sync ADC Quota Project to Active Project") for t in texts))
        self.assertTrue(any(t.startswith("Auto-Sync ADC Quota on Project Switch") for t in texts))

    def test_quota_change_rebuilds_the_menu(self):
        app = make_app(active_project="proj-a", adc_quota_project="other")
        before = app._menu_signature()
        app.status = GSpotStatus(active_project="proj-a", adc_quota_project="proj-a")
        self.assertNotEqual(before, app._menu_signature())


class TestQuotaSyncActions(unittest.TestCase):

    def setUp(self):
        self.app = make_app(active_project="proj-a", adc_file_exists=True)
        self.refreshed = threading.Event()
        for target, kwargs in (
            ((self.app, "trigger_refresh"), {"side_effect": self.refreshed.set}),
            ((self.app.notifier, "send_notification"), {}),
        ):
            p = patch.object(*target, **kwargs)
            mock = p.start()
            self.addCleanup(p.stop)
        self.notify = self.app.notifier.send_notification

    def _wait(self):
        self.assertTrue(self.refreshed.wait(timeout=5), "background task never finished")

    def test_sync_sets_the_active_project_and_confirms(self):
        with patch("gspot.app.set_adc_quota_project", return_value=(True, "ok")) as sync:
            self.app._on_sync_adc_quota_project()
            self._wait()
        sync.assert_called_once_with("proj-a")
        self.assertIn("Synced", self.notify.call_args[0][0])

    def test_sync_failure_is_reported(self):
        with patch("gspot.app.set_adc_quota_project", return_value=(False, "ERROR: denied\ntrace")):
            self.app._on_sync_adc_quota_project()
            self._wait()
        title, message = self.notify.call_args[0][:2]
        self.assertIn("Failed", title)
        self.assertIn("ERROR: denied", message)
        self.assertNotIn("trace", message)

    def test_sync_without_a_project_does_nothing(self):
        self.app.status = GSpotStatus(active_project="N/A")
        with patch("gspot.app.set_adc_quota_project") as sync:
            self.app._on_sync_adc_quota_project()
        sync.assert_not_called()
        self.assertIn("No Active Project", self.notify.call_args[0][0])

    def _switch(self, auto_sync, sync_result=(True, "ok")):
        self.app.settings.auto_sync_adc_quota_project = auto_sync
        with patch("gspot.app.set_active_project", return_value=(True, "switched")), \
             patch("gspot.app.set_adc_quota_project", return_value=sync_result) as sync:
            self.app._on_switch_project("proj-b")
            self._wait()
        return sync

    def test_switch_project_syncs_quota_when_enabled(self):
        sync = self._switch(auto_sync=True)
        sync.assert_called_once_with("proj-b")
        self.assertIn("ADC quota project synced", self.notify.call_args[0][1])

    def test_switch_project_leaves_quota_alone_by_default(self):
        self._switch(auto_sync=False).assert_not_called()

    def test_switch_succeeds_even_if_quota_sync_fails(self):
        self._switch(auto_sync=True, sync_result=(False, "ERROR: no permission"))
        title, message = self.notify.call_args[0][:2]
        self.assertIn("Project Switched", title)
        self.assertIn("ADC quota sync failed: ERROR: no permission", message)

    def test_toggle_flips_and_saves(self):
        self.app.settings.auto_sync_adc_quota_project = False
        self.app._on_toggle_auto_sync_quota(None, None)
        self.assertTrue(self.app.settings.auto_sync_adc_quota_project)
        self.app.settings.save.assert_called_once_with()


class TestAutoSyncSetting(unittest.TestCase):

    def test_defaults_off_and_round_trips(self):
        self.assertFalse(Settings().auto_sync_adc_quota_project)
        with tempfile.TemporaryDirectory() as tmp, \
             patch("gspot.settings.get_config_dir", return_value=tmp):
            Settings(auto_sync_adc_quota_project=True).save()
            self.assertTrue(Settings.load().auto_sync_adc_quota_project)

    def test_settings_from_older_versions_load(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch("gspot.settings.get_config_dir", return_value=tmp):
            write_json(tmp, {"check_interval_seconds": 120}, name="config.json")
            loaded = Settings.load()
        self.assertFalse(loaded.auto_sync_adc_quota_project)
        self.assertEqual(loaded.check_interval_seconds, 120)


class TestEnvExport(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.default_adc = os.path.join(self._tmp.name, "application_default_credentials.json")
        p = patch("gspot.gcloud.get_default_adc_path", return_value=self.default_adc)
        p.start()
        self.addCleanup(p.stop)

    def test_every_shell_names_the_same_variables(self):
        expected = [
            "GOOGLE_CLOUD_PROJECT", "CLOUDSDK_CORE_PROJECT", "GOOGLE_APPLICATION_CREDENTIALS",
            "VERTEX_AI_PROJECT", "GOOGLE_CLOUD_LOCATION",
            "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GENAI_USE_ENTERPRISE",
        ]
        for shell in EXPORT_SHELLS:
            text = generate_agent_env_export("p-1", "/custom/adc.json", shell=shell)
            self.assertTrue(text.endswith("\n"), shell)
            names = [line for line in text.splitlines()]
            self.assertEqual(len(names), len(expected), shell)
            for name, line in zip(expected, names):
                self.assertIn(name, line, shell)

    def test_shell_syntaxes(self):
        self.assertIn('export GOOGLE_CLOUD_PROJECT="p-1"', generate_agent_env_export("p-1", shell="posix"))
        self.assertIn("set -gx GOOGLE_CLOUD_PROJECT 'p-1'", generate_agent_env_export("p-1", shell="fish"))
        self.assertIn('$env:GOOGLE_CLOUD_PROJECT = "p-1"', generate_agent_env_export("p-1", shell="powershell"))
        self.assertIn("GOOGLE_CLOUD_PROJECT=p-1\n", generate_agent_env_export("p-1", shell="dotenv"))

    def test_posix_is_the_default(self):
        self.assertEqual(
            generate_agent_env_export("p-1", "/custom/adc.json"),
            generate_agent_env_export("p-1", "/custom/adc.json", shell="posix"),
        )

    def test_unknown_shell_is_rejected(self):
        with self.assertRaises(ValueError):
            generate_agent_env_export("p-1", shell="tcsh")

    def test_default_adc_path_is_not_exported(self):
        text = generate_agent_env_export("p-1", self.default_adc)
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", text)

    def test_custom_adc_path_is_exported(self):
        text = generate_agent_env_export("p-1", "/elsewhere/key.json")
        self.assertIn('export GOOGLE_APPLICATION_CREDENTIALS="/elsewhere/key.json"', text)

    def test_credentials_line_can_be_forced(self):
        self.assertIn("GOOGLE_APPLICATION_CREDENTIALS",
                      generate_agent_env_export("p-1", self.default_adc, include_credentials=True))
        self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS",
                         generate_agent_env_export("p-1", "/elsewhere/key.json", include_credentials=False))

    def test_placeholder_project_exports_empty(self):
        self.assertIn("GOOGLE_CLOUD_PROJECT=\n", generate_agent_env_export("N/A", shell="dotenv"))

    def test_values_are_quoted_for_each_shell(self):
        posix = generate_agent_env_export("p", NASTY_PATH, shell="posix")
        self.assertIn('\\"adc\\" \\$HOME \\`whoami\\` \\\\ it\'s \\${X}', posix)
        fish = generate_agent_env_export("p", NASTY_PATH, shell="fish")
        self.assertIn("'/tmp/my \"adc\" $HOME `whoami` \\\\ it\\'s ${X}.json'", fish)
        pwsh = generate_agent_env_export("p", NASTY_PATH, shell="powershell")
        self.assertIn('"/tmp/my `"adc`" `$HOME ``whoami`` \\ it\'s `${X}.json"', pwsh)
        dotenv = generate_agent_env_export("p", NASTY_PATH, shell="dotenv")
        self.assertIn('GOOGLE_APPLICATION_CREDENTIALS="/tmp/my \\"adc\\" $HOME `whoami` \\\\ it\'s ${X}.json"', dotenv)

    @unittest.skipIf(sys.platform == "win32" or not shutil.which("sh"), "needs a POSIX sh")
    def test_posix_output_round_trips_through_sh(self):
        script = generate_agent_env_export("p-1", NASTY_PATH) + 'printf %s "$GOOGLE_APPLICATION_CREDENTIALS"'
        out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=10).stdout
        self.assertEqual(out, NASTY_PATH)

    def test_os_default_shell(self):
        with patch("sys.platform", "win32"):
            self.assertEqual(default_export_shell(), "powershell")
        for platform in ("darwin", "linux"):
            with patch("sys.platform", platform):
                self.assertEqual(default_export_shell(), "posix")

    def test_tray_copies_in_the_os_shell(self):
        app = make_app(active_project="p-1", adc_file_path="/elsewhere/key.json")
        with patch("gspot.app.default_export_shell", return_value="powershell"), \
             patch("gspot.app.copy_to_clipboard", return_value=True) as copy, \
             patch.object(app.notifier, "send_notification") as notify, \
             patch.object(app, "_run_in_background", side_effect=lambda fn, name: fn()):
            app._on_copy_agent_env(None, None)
        self.assertIn('$env:GOOGLE_CLOUD_PROJECT = "p-1"', copy.call_args[0][0])
        self.assertIn("PowerShell", notify.call_args[0][1])


class TestCmdEnv(unittest.TestCase):

    def _env(self, project="proj-a", binary="/usr/bin/gcloud", shell=None, platform=None):
        out, err = io.StringIO(), io.StringIO()
        with patch("gspot.headless.find_gcloud_binary", return_value=binary), \
             patch("gspot.headless.get_active_project", return_value=project), \
             patch("gspot.gcloud.get_effective_adc_path", return_value="/d/adc.json"), \
             patch("gspot.gcloud.get_default_adc_path", return_value="/d/adc.json"), \
             patch("sys.platform", platform or sys.platform):
            code = headless.cmd_env(shell=shell, stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()

    def test_prints_exports_for_the_active_project(self):
        code, out, err = self._env(shell="posix")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertIn('export GOOGLE_CLOUD_PROJECT="proj-a"', out)

    def test_shell_flag_and_os_default(self):
        self.assertIn("GOOGLE_CLOUD_PROJECT=proj-a", self._env(shell="dotenv")[1])
        self.assertIn("$env:", self._env(platform="win32")[1])
        self.assertIn("export ", self._env(platform="linux")[1])

    def test_no_project_prints_nothing_to_stdout(self):
        for project in (None, "", "N/A"):
            code, out, err = self._env(project=project)
            self.assertEqual(code, 1, project)
            self.assertEqual(out, "", project)
            self.assertIn("no active gcloud project", err)

    def test_missing_gcloud(self):
        code, out, err = self._env(binary=None)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("gcloud CLI not found", err)

    def test_cli_dispatch(self):
        args = cli.parse_args(["--env", "--shell", "fish"])
        with patch("gspot.headless.cmd_env", return_value=0) as cmd:
            self.assertEqual(cli.run_headless(args), 0)
        cmd.assert_called_once_with(shell="fish")

    def test_cli_rejects_unknown_shells(self):
        with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            cli.parse_args(["--env", "--shell", "tcsh"])

    def test_env_gets_a_windows_console(self):
        self.assertTrue(cli.wants_console(["--env"]))


class TestStatusJsonQuotaProject(unittest.TestCase):

    def _json(self, **overrides):
        out = io.StringIO()
        with patch("gspot.headless.fetch_full_status", return_value=make_status(**overrides)):
            headless.cmd_status(as_json=True, stdout=out)
        return json.loads(out.getvalue())

    def test_present_and_null_when_unset(self):
        self.assertIsNone(self._json()["adc_quota_project"])
        self.assertEqual(self._json(adc_quota_project="q-1")["adc_quota_project"], "q-1")

    def test_original_keys_are_unchanged(self):
        payload = self._json(adc_quota_project="q-1")
        self.assertEqual(payload["state"], "green")
        self.assertEqual(payload["project"], "somnora-dev-01")
        self.assertEqual(payload["token_expiry_minutes"], 58)


class TestPackaging(unittest.TestCase):

    def setUp(self):
        try:
            import tomllib
        except ImportError:  # Python < 3.11
            self.skipTest("tomllib needs Python 3.11+")
        with open(os.path.join(REPO_ROOT, "pyproject.toml"), "rb") as f:
            self.project = tomllib.load(f)

    def test_gspot_console_script_points_at_the_cli(self):
        self.assertEqual(self.project["project"]["scripts"], {"gspot": "gspot.cli:main"})
        self.assertTrue(callable(cli.main))

    def test_version_comes_from_the_package(self):
        self.assertIn("version", self.project["project"]["dynamic"])
        self.assertEqual(
            self.project["tool"]["setuptools"]["dynamic"]["version"], {"attr": "gspot.__version__"}
        )

    def test_dependencies_match_requirements_txt(self):
        with open(os.path.join(REPO_ROOT, "requirements.txt"), encoding="utf-8") as f:
            requirements = sorted(line.strip() for line in f if line.strip() and not line.startswith("#"))
        self.assertEqual(sorted(self.project["project"]["dependencies"]), requirements)


if __name__ == "__main__":
    unittest.main()
