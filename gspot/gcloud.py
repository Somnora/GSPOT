"""GCloud CLI Wrapper and Async/Threaded Inspection Routines."""

import json
import logging
import os
import shutil
import subprocess
import sys
import urllib.request
import urllib.parse
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from gspot.config import (
    AuthState,
    GSpotStatus,
    SUBPROCESS_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)


def find_gcloud_binary() -> Optional[str]:
    """Finds the gcloud executable, checking system PATH and standard install paths."""
    which_path = shutil.which("gcloud")
    if which_path:
        return which_path

    # Common standard installation paths across OSes
    candidates = []
    home = os.path.expanduser("~")

    if sys.platform == "darwin":
        candidates.extend([
            "/opt/homebrew/bin/gcloud",
            "/usr/local/bin/gcloud",
            os.path.join(home, "google-cloud-sdk/bin/gcloud"),
            os.path.join(home, "Downloads/google-cloud-sdk/bin/gcloud"),
            "/opt/local/bin/gcloud",
        ])
    elif sys.platform.startswith("linux"):
        candidates.extend([
            "/usr/bin/gcloud",
            "/usr/local/bin/gcloud",
            "/snap/bin/gcloud",
            os.path.join(home, "google-cloud-sdk/bin/gcloud"),
        ])
    elif sys.platform == "win32":
        candidates.extend([
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Cloud SDK", "google-cloud-sdk", "bin", "gcloud.cmd"),
            os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Google", "Cloud SDK", "google-cloud-sdk", "bin", "gcloud.cmd"),
            os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Cloud SDK", "google-cloud-sdk", "bin", "gcloud.cmd"),
        ])

    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate

    return None


def run_gcloud_command(args: List[str], timeout: int = SUBPROCESS_TIMEOUT_SECONDS) -> Tuple[int, str, str]:
    """
    Executes a gcloud command safely with timeouts and no window popup on Windows.
    Returns (returncode, stdout, stderr).
    """
    binary = find_gcloud_binary()
    if not binary:
        return -1, "", "gcloud CLI not found on system PATH"

    cmd = [binary] + args
    kwargs = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "timeout": timeout,
    }

    # Hide window on Windows
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        kwargs["creationflags"] = creationflags

    try:
        proc = subprocess.run(cmd, **kwargs)
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except subprocess.TimeoutExpired:
        logger.warning("gcloud command timed out: %s", " ".join(cmd))
        return -2, "", f"Command timed out after {timeout} seconds"
    except Exception as e:
        logger.error("Failed to run gcloud command %s: %s", " ".join(cmd), str(e))
        return -3, "", str(e)


def check_user_auth() -> Tuple[bool, Optional[str]]:
    """Checks if User Authentication access token is valid and returns (is_valid, token)."""
    code, stdout, _ = run_gcloud_command(["auth", "print-access-token"])
    if code == 0 and len(stdout) > 10 and not stdout.startswith("ERROR"):
        return True, stdout
    return False, None


def check_adc_auth() -> Tuple[bool, Optional[str]]:
    """Checks if Application Default Credentials (ADC) token is valid and returns (is_valid, token)."""
    code, stdout, _ = run_gcloud_command(["auth", "application-default", "print-access-token"])
    if code == 0 and len(stdout) > 10 and not stdout.startswith("ERROR"):
        return True, stdout
    return False, None


def get_token_expiry_minutes(token: Optional[str]) -> Optional[int]:
    """
    Queries Google OAuth2 tokeninfo endpoint to calculate remaining token lifetime in minutes.
    """
    if not token:
        return None

    try:
        url = f"https://oauth2.googleapis.com/tokeninfo?access_token={urllib.parse.quote(token)}"
        req = urllib.request.Request(url, headers={"User-Agent": "G-Spot-Monitor/1.0"})
        with urllib.request.urlopen(req, timeout=3) as resp:
            if resp.status == 200:
                data = json.loads(resp.read().decode("utf-8"))
                expires_in = int(data.get("expires_in", 0))
                return max(0, expires_in // 60)
    except Exception as e:
        logger.debug("Could not query Google tokeninfo endpoint: %s", str(e))

    # Fallback to checking ADC JSON file timestamp if available
    adc_path = get_default_adc_path()
    if os.path.isfile(adc_path):
        try:
            with open(adc_path, "r", encoding="utf-8") as f:
                adc_data = json.load(f)
                if "token_expiry" in adc_data:
                    expiry_dt = datetime.fromisoformat(adc_data["token_expiry"].replace("Z", "+00:00"))
                    now_dt = datetime.now(timezone.utc)
                    diff = (expiry_dt - now_dt).total_seconds()
                    return max(0, int(diff // 60))
        except Exception:
            pass

    return None


def get_active_project() -> str:
    """Fetches the currently active project from gcloud config."""
    code, stdout, _ = run_gcloud_command(["config", "get-value", "project"])
    if code == 0 and stdout and stdout != "(unset)":
        return stdout
    return "None (Unset)"


def get_active_account() -> str:
    """Fetches the currently authenticated Google account email."""
    code, stdout, _ = run_gcloud_command(["config", "get-value", "account"])
    if code == 0 and stdout and stdout != "(unset)":
        return stdout
    return "None (Unset)"


def list_recent_projects(limit: int = 5) -> List[Tuple[str, str]]:
    """Lists recent GCP projects available to the authenticated account."""
    code, stdout, _ = run_gcloud_command([
        "projects", "list",
        f"--limit={limit}",
        "--format=value(projectId,name)"
    ])
    if code != 0 or not stdout:
        return []

    projects = []
    for line in stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            projects.append((parts[0].strip(), parts[1].strip()))
        elif len(parts) == 1:
            projects.append((parts[0].strip(), parts[0].strip()))
    return projects


def set_active_project(project_id: str) -> Tuple[bool, str]:
    """Sets the active project in gcloud config."""
    code, stdout, stderr = run_gcloud_command(["config", "set", "project", project_id])
    if code == 0:
        return True, f"Switched active project to {project_id}"
    return False, stderr or stdout or "Failed to set project"


def list_configurations() -> List[Tuple[str, bool]]:
    """Lists gcloud named configurations/profiles with active status."""
    code, stdout, _ = run_gcloud_command([
        "config", "configurations", "list",
        "--format=value(name,is_active)"
    ])
    if code != 0 or not stdout:
        return [("default", True)]

    configs = []
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            name = parts[0].strip()
            is_active = parts[1].strip().lower() in ("true", "yes", "1")
            configs.append((name, is_active))
        elif len(parts) == 1:
            configs.append((parts[0].strip(), False))
    return configs


def activate_configuration(config_name: str) -> Tuple[bool, str]:
    """Activates a specified gcloud configuration profile."""
    code, stdout, stderr = run_gcloud_command(["config", "configurations", "activate", config_name])
    if code == 0:
        return True, f"Activated SDK profile: {config_name}"
    return False, stderr or stdout or f"Failed to activate configuration {config_name}"


def get_default_adc_path() -> str:
    """Returns the default file path where gcloud stores Application Default Credentials."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", os.path.expanduser("~"))
        return os.path.join(appdata, "gcloud", "application_default_credentials.json")
    return os.path.expanduser("~/.config/gcloud/application_default_credentials.json")


def get_effective_adc_path() -> str:
    """Returns the active ADC path, accounting for GOOGLE_APPLICATION_CREDENTIALS override."""
    env_override = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if env_override:
        return env_override
    return get_default_adc_path()


def check_conflicting_env_vars() -> List[str]:
    """Identifies any environment variables that might conflict or override ADC."""
    warnings = []
    g_app_creds = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if g_app_creds:
        if not os.path.isfile(g_app_creds):
            warnings.append(f"GOOGLE_APPLICATION_CREDENTIALS points to missing file: {g_app_creds}")
        else:
            warnings.append(f"GOOGLE_APPLICATION_CREDENTIALS is set (overrides gcloud ADC): {g_app_creds}")

    token_override = os.environ.get("CLOUDSDK_AUTH_ACCESS_TOKEN")
    if token_override:
        warnings.append("CLOUDSDK_AUTH_ACCESS_TOKEN is set (hardcoded access token override)")

    return warnings


def run_agent_health_doctor(status: GSpotStatus) -> Dict[str, str]:
    """
    Executes a comprehensive health check for AI Coding Agents and returns a diagnostic summary.
    """
    results = {}
    adc_path = get_effective_adc_path()
    adc_exists = os.path.isfile(adc_path)

    results["gcloud_cli"] = "Installed & In PATH" if status.gcloud_installed else "MISSING / Not Found"
    results["active_project"] = status.active_project
    results["active_account"] = status.active_account
    results["user_auth"] = "Valid Token Active" if status.user_auth_valid else "Expired / Inactive"
    results["adc_auth"] = "Valid ADC Active" if status.adc_auth_valid else "Expired / Inactive"
    results["adc_file"] = f"Found at {adc_path}" if adc_exists else f"MISSING (run Connect All) at {adc_path}"
    results["token_expiry"] = status.expiry_label

    conflicts = check_conflicting_env_vars()
    results["env_conflicts"] = "None (Clean Environment)" if not conflicts else "; ".join(conflicts)
    results["billing"] = status.billing_info

    return results


def generate_agent_env_export(project_id: str, adc_path: Optional[str] = None) -> str:
    """Generates standard shell export lines for AI coding agents."""
    resolved_adc = adc_path or get_effective_adc_path()
    resolved_proj = project_id if (project_id and not project_id.startswith("None")) else ""
    return (
        f'export GOOGLE_CLOUD_PROJECT="{resolved_proj}"\n'
        f'export CLOUDSDK_CORE_PROJECT="{resolved_proj}"\n'
        f'export GOOGLE_APPLICATION_CREDENTIALS="{resolved_adc}"\n'
        f'export VERTEX_AI_PROJECT="{resolved_proj}"\n'
    )


def get_billing_snapshot(project_id: str) -> str:
    """
    Fetches billing snapshot for the given project.
    Gracefully handles missing IAM permissions or disabled billing.
    """
    if not project_id or project_id.startswith("None") or project_id == "Searching...":
        return "No Project Selected"

    code, stdout, stderr = run_gcloud_command([
        "beta", "billing", "projects", "describe", project_id,
        "--format=json"
    ])

    if code == 0 and stdout:
        try:
            data = json.loads(stdout)
            enabled = data.get("billingEnabled", False)
            account_name = data.get("billingAccountName", "")
            if enabled:
                account_id = account_name.split("/")[-1] if "/" in account_name else account_name
                return f"Active (Acct: {account_id})" if account_id else "Active (Enabled)"
            else:
                return "Billing Disabled / Unlinked"
        except Exception:
            return "Linked"

    # Handle permission or feature errors gracefully
    combined_err = (stderr + stdout).lower()
    if "permission" in combined_err or "403" in combined_err or "access denied" in combined_err:
        return "Access Restricted (No IAM)"
    elif "not found" in combined_err or "404" in combined_err:
        return "Project Not Found"

    return "Status Unavailable"


def fetch_full_status() -> GSpotStatus:
    """Performs a full health check across gcloud installation, auth, project, and billing."""
    binary = find_gcloud_binary()
    if not binary:
        return GSpotStatus(
            state=AuthState.RED,
            user_auth_valid=False,
            adc_auth_valid=False,
            active_project="N/A",
            active_account="N/A",
            token_expiry_minutes=None,
            billing_info="gcloud not installed",
            recent_projects=[],
            configurations=[],
            last_checked=datetime.now(),
            error_message="Google Cloud SDK (gcloud) is not installed or not in PATH.",
            gcloud_installed=False,
        )

    user_auth, user_token = check_user_auth()
    adc_auth, adc_token = check_adc_auth()
    project = get_active_project()
    account = get_active_account()
    expiry_minutes = get_token_expiry_minutes(user_token or adc_token)
    billing = get_billing_snapshot(project) if (user_auth or adc_auth) else "Auth required"
    recent = list_recent_projects(limit=5) if (user_auth or adc_auth) else []
    configs = list_configurations() if (user_auth or adc_auth) else [("default", True)]

    adc_path = get_effective_adc_path()
    adc_exists = os.path.isfile(adc_path)
    conflicts = check_conflicting_env_vars()

    # Traffic light evaluation
    if user_auth and adc_auth:
        state = AuthState.GREEN
    elif user_auth or adc_auth:
        state = AuthState.YELLOW
    else:
        state = AuthState.RED

    return GSpotStatus(
        state=state,
        user_auth_valid=user_auth,
        adc_auth_valid=adc_auth,
        active_project=project,
        active_account=account,
        token_expiry_minutes=expiry_minutes,
        billing_info=billing,
        recent_projects=recent,
        configurations=configs,
        adc_file_path=adc_path,
        adc_file_exists=adc_exists,
        conflicting_env_vars=conflicts,
        last_checked=datetime.now(),
        error_message=None if state != AuthState.RED else "GCP Tokens are expired or missing",
        gcloud_installed=True,
    )
