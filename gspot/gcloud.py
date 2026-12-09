"""GCloud CLI Wrapper and Async/Threaded Inspection Routines."""

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
from datetime import datetime, timezone
from typing import Dict, List, NamedTuple, Optional, Tuple

from gspot.config import (
    AuthState,
    DEFAULT_VERTEX_LOCATION,
    CONNECTIVITY_PROBE_HOST,
    CONNECTIVITY_PROBE_PORT,
    CONNECTIVITY_PROBE_TIMEOUT_SECONDS,
    DEFAULT_AUTO_RENEW_THRESHOLD_MINUTES,
    SLOW_CALL_REFRESH_EVERY_N_POLLS,
    GSpotStatus,
    SUBPROCESS_TIMEOUT_SECONDS,
    normalize_project_id,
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


def is_network_reachable(
    host: str = CONNECTIVITY_PROBE_HOST,
    port: int = CONNECTIVITY_PROBE_PORT,
    timeout: float = CONNECTIVITY_PROBE_TIMEOUT_SECONDS,
) -> bool:
    """
    Opens a bare TCP connection to Google's auth host to tell "offline" apart
    from "credentials are dead".

    Deliberately sends nothing: this is a reachability check, not a request, so
    no token or account information leaves the machine.
    """
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError as e:
        logger.debug("Connectivity probe to %s:%s failed: %s", host, port, e)
        return False


def _parse_expiry_to_minutes(expiry_value: str) -> Optional[int]:
    """Converts an RFC3339/ISO timestamp into whole minutes remaining from now."""
    if not expiry_value:
        return None
    try:
        normalized = expiry_value.strip().replace("Z", "+00:00")
        expiry_dt = datetime.fromisoformat(normalized)
        if expiry_dt.tzinfo is None:
            # gcloud has historically emitted naive UTC timestamps.
            expiry_dt = expiry_dt.replace(tzinfo=timezone.utc)
        remaining = (expiry_dt - datetime.now(timezone.utc)).total_seconds()
        return max(0, int(remaining // 60))
    except (ValueError, TypeError) as e:
        logger.debug("Could not parse token expiry %r: %s", expiry_value, e)
        return None


def get_credential_expiry_minutes(min_expiry_minutes: int = 0) -> Optional[int]:
    """
    Returns the minutes remaining on the active user credential.

    Uses `gcloud config config-helper`, which reports the expiry locally instead
    of round-tripping the live access token through a URL query string. Passing
    a non-zero min_expiry_minutes makes gcloud refresh the credential when it
    has less than that left, which is what actually powers auto-renew.
    """
    args = ["config", "config-helper", "--format=json"]
    if min_expiry_minutes > 0:
        args.append(f"--min-expiry={min_expiry_minutes}m")

    code, stdout, stderr = run_gcloud_command(args)
    if code == 0 and stdout:
        try:
            data = json.loads(stdout)
            expiry = (data.get("credential") or {}).get("token_expiry", "")
            minutes = _parse_expiry_to_minutes(expiry)
            if minutes is not None:
                return minutes
        except (ValueError, AttributeError) as e:
            logger.debug("Could not parse config-helper output: %s", e)
    else:
        logger.debug("config-helper unavailable (code=%s): %s", code, stderr)

    return _get_adc_file_expiry_minutes()


def _get_adc_file_expiry_minutes() -> Optional[int]:
    """Fallback: read the expiry recorded in the local ADC JSON file."""
    adc_path = get_effective_adc_path()
    if not os.path.isfile(adc_path):
        return None

    try:
        with open(adc_path, "r", encoding="utf-8") as f:
            adc_data = json.load(f)
    except (OSError, ValueError) as e:
        logger.debug("Could not read ADC file %s: %s", adc_path, e)
        return None

    return _parse_expiry_to_minutes(adc_data.get("token_expiry", ""))


class RenewalResult(NamedTuple):
    """Outcome of renew_credentials."""

    # True only when the user credential was refreshed AND ADC is usable
    # afterwards - the state in which an agent run will actually work.
    renewed: bool
    # Minutes left on the user credential afterwards, or None if unknown.
    minutes_after: Optional[int]
    # The user credential was extended (or, with no reading beforehand, now
    # has at least the requested threshold left).
    user_renewed: bool = False
    # ADC produced a token, which also refreshes it when it was near expiry.
    adc_ok: bool = False


def renew_credentials(
    threshold_minutes: int = DEFAULT_AUTO_RENEW_THRESHOLD_MINUTES,
) -> RenewalResult:
    """
    Forces a non-interactive refresh of both the user credential and ADC.

    This only works while the underlying refresh token and session are still
    alive; once the Workspace session length is exceeded, nothing short of an
    interactive login helps.
    """
    minutes_before = get_credential_expiry_minutes()

    # config-helper with --min-expiry performs the refresh for user credentials.
    minutes_after = get_credential_expiry_minutes(min_expiry_minutes=threshold_minutes)

    # ADC has no config-helper equivalent, but printing the token refreshes it.
    adc_ok, _ = check_adc_auth()

    if minutes_after is None:
        user_renewed = False
    elif minutes_before is None:
        # Nothing to compare against, so the only honest claim is "it now has
        # what was asked for" - not "it moved".
        user_renewed = minutes_after >= threshold_minutes
    else:
        user_renewed = minutes_after > minutes_before

    renewed = user_renewed and adc_ok
    if renewed:
        logger.info(
            "Renewed credentials: %sm -> %sm remaining, ADC ok",
            minutes_before, minutes_after,
        )
    elif user_renewed:
        logger.info(
            "Renewed the user credential (%sm -> %sm) but ADC could not be "
            "refreshed; an ADC login is needed.",
            minutes_before, minutes_after,
        )
    else:
        logger.info(
            "Renewal did not extend the token (%sm -> %sm, ADC ok=%s). "
            "The session itself has probably expired.",
            minutes_before, minutes_after, adc_ok,
        )
    return RenewalResult(
        renewed=renewed,
        minutes_after=minutes_after,
        user_renewed=user_renewed,
        adc_ok=adc_ok,
    )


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


def list_accounts() -> List[Tuple[str, bool]]:
    """
    Lists credentialed accounts as (email, is_active).

    This is a local credential-store read, not a network call, so it is cheap
    enough to run on every poll.
    """
    code, stdout, _ = run_gcloud_command(["auth", "list", "--format=json"])
    if code != 0 or not stdout:
        return []

    try:
        entries = json.loads(stdout)
    except ValueError as e:
        logger.debug("Could not parse gcloud auth list output: %s", e)
        return []

    if not isinstance(entries, list):
        return []

    accounts = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        email = (entry.get("account") or "").strip()
        if not email:
            continue
        is_active = str(entry.get("status", "")).strip().upper() == "ACTIVE"
        accounts.append((email, is_active))
    return accounts


def set_active_account(account: str) -> Tuple[bool, str]:
    """Sets the active account in gcloud config."""
    code, stdout, stderr = run_gcloud_command(["config", "set", "account", account])
    if code == 0:
        return True, f"Switched active account to {account}"
    return False, stderr or stdout or f"Failed to set account {account}"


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
    results["network"] = "Reachable" if status.network_reachable else "UNREACHABLE (offline)"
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


def generate_agent_env_export(
    project_id: str,
    adc_path: Optional[str] = None,
    location: str = DEFAULT_VERTEX_LOCATION,
) -> str:
    """
    Generates shell export lines for AI coding agents.

    The Gen AI SDK routes to Vertex rather than the Gemini Developer API on a
    boolean env var plus project and location. That var was renamed from
    GOOGLE_GENAI_USE_VERTEXAI to GOOGLE_GENAI_USE_ENTERPRISE; both are still
    read by the current SDK, and it only warns when they disagree, so emitting
    both at the same value keeps older and newer toolchains working. Accepted
    true values are "true" and "1".
    """
    resolved_adc = adc_path or get_effective_adc_path()
    resolved_proj = normalize_project_id(project_id) or ""
    return (
        f'export GOOGLE_CLOUD_PROJECT="{resolved_proj}"\n'
        f'export CLOUDSDK_CORE_PROJECT="{resolved_proj}"\n'
        f'export GOOGLE_APPLICATION_CREDENTIALS="{resolved_adc}"\n'
        f'export VERTEX_AI_PROJECT="{resolved_proj}"\n'
        f'export GOOGLE_CLOUD_LOCATION="{location}"\n'
        f'export GOOGLE_GENAI_USE_VERTEXAI="true"\n'
        f'export GOOGLE_GENAI_USE_ENTERPRISE="true"\n'
    )


# Returned when billing could not be read for a reason that may clear up by
# itself (timeout, API hiccup). Unlike the other results it is never cached.
BILLING_STATUS_UNAVAILABLE = "Status Unavailable"


def get_billing_snapshot(project_id: str) -> str:
    """
    Fetches billing snapshot for the given project.
    Gracefully handles missing IAM permissions or disabled billing.
    """
    project_id = normalize_project_id(project_id)
    if not project_id:
        return "No Project Selected"

    code, stdout, stderr = run_gcloud_command([
        "billing", "projects", "describe", project_id,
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

    return BILLING_STATUS_UNAVAILABLE


# --- Slow-call cache -------------------------------------------------------
#
# Auth checks are cheap and must run every poll. Listing projects and reading
# billing are network round-trips that get slow on accounts with many projects,
# and they describe things that essentially never change between polls, so they
# are refreshed every Nth poll instead of every one. Switching project or
# account changes what they mean, and so does signing in: values read while
# unauthenticated are placeholders, so the cache is keyed on all three.

_slow_cache_lock = threading.Lock()
_slow_cache: Dict[str, object] = {}
_slow_cache_key: Optional[Tuple[str, str, bool]] = None
_slow_cache_polls = 0


def invalidate_slow_cache() -> None:
    """Drops the cached slow values so the next status fetch re-reads them."""
    global _slow_cache, _slow_cache_key, _slow_cache_polls
    with _slow_cache_lock:
        _slow_cache = {}
        _slow_cache_key = None
        _slow_cache_polls = 0


def _fetch_slow_values(
    project: str,
    account: str,
    authed: bool,
    force: bool = False,
) -> Tuple[List[Tuple[str, str]], List[Tuple[str, bool]], str]:
    """
    Returns (recent_projects, configurations, billing), from cache when fresh.

    Refreshes when forced, when the cache is empty, when the project, account
    or signed-in state changed, or every SLOW_CALL_REFRESH_EVERY_N_POLLS polls.
    A transient billing failure is not cached, so it is retried next poll.
    """
    global _slow_cache, _slow_cache_key, _slow_cache_polls

    key = (project, account, authed)

    with _slow_cache_lock:
        stale = (
            force
            or not _slow_cache
            or _slow_cache_key != key
            or _slow_cache_polls >= SLOW_CALL_REFRESH_EVERY_N_POLLS
        )
        if not stale:
            _slow_cache_polls += 1
            logger.debug(
                "Using cached slow values (poll %d/%d)",
                _slow_cache_polls, SLOW_CALL_REFRESH_EVERY_N_POLLS,
            )
            cached = dict(_slow_cache)

    if not stale:
        billing = cached.get("billing")
        if billing is None:
            # Last read was transient; retry billing alone, outside the lock.
            billing = get_billing_snapshot(project) if authed else "Auth required"
            if billing != BILLING_STATUS_UNAVAILABLE:
                with _slow_cache_lock:
                    if _slow_cache_key == key and _slow_cache:
                        _slow_cache["billing"] = billing
        return cached["recent_projects"], cached["configurations"], billing

    # Run the slow calls outside the lock so a concurrent poll is never blocked
    # behind a network round-trip. Configurations are a local file read, and
    # switching away from an expired profile is exactly what a signed-out user
    # needs to do, so they are listed regardless of auth.
    recent = list_recent_projects(limit=5) if authed else []
    configs = list_configurations()
    billing = get_billing_snapshot(project) if authed else "Auth required"

    with _slow_cache_lock:
        _slow_cache = {
            "recent_projects": recent,
            "configurations": configs,
        }
        if billing != BILLING_STATUS_UNAVAILABLE:
            _slow_cache["billing"] = billing
        _slow_cache_key = key
        _slow_cache_polls = 1

    return recent, configs, billing


def fetch_full_status(force_slow_refresh: bool = False) -> GSpotStatus:
    """
    Performs a full health check across gcloud installation, auth, project, and billing.

    Auth and expiry are re-read every call; the slower project/config/billing
    lookups come from a short-lived cache unless force_slow_refresh is set.
    """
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

    user_auth, _user_token = check_user_auth()
    adc_auth, _adc_token = check_adc_auth()
    project = get_active_project()
    account = get_active_account()
    expiry_minutes = get_credential_expiry_minutes() if (user_auth or adc_auth) else None
    recent, configs, billing = _fetch_slow_values(
        project, account, authed=(user_auth or adc_auth), force=force_slow_refresh
    )
    accounts = list_accounts()

    adc_path = get_effective_adc_path()
    adc_exists = os.path.isfile(adc_path)
    conflicts = check_conflicting_env_vars()

    # Traffic light evaluation. Everything failing can mean expired credentials
    # or simply no network, and showing red on a plane trains you to ignore red,
    # so the total-failure case is checked against actual reachability.
    network_reachable = True
    if user_auth and adc_auth:
        state = AuthState.GREEN
    elif user_auth or adc_auth:
        state = AuthState.YELLOW
    else:
        network_reachable = is_network_reachable()
        state = AuthState.RED if network_reachable else AuthState.OFFLINE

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
        accounts=accounts,
        adc_file_path=adc_path,
        adc_file_exists=adc_exists,
        conflicting_env_vars=conflicts,
        last_checked=datetime.now(),
        error_message=_error_message_for(state),
        gcloud_installed=True,
        network_reachable=network_reachable,
    )


def _error_message_for(state: AuthState) -> Optional[str]:
    """Maps a resolved state to a human-readable explanation, if one is warranted."""
    if state == AuthState.RED:
        return "GCP tokens are expired or missing"
    if state == AuthState.OFFLINE:
        return "No network connection - credential status is unknown"
    return None
