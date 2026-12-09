"""GCloud CLI Wrapper and Async/Threaded Inspection Routines."""

import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from gspot.config import (
    AuthState,
    DEFAULT_VERTEX_LOCATION,
    CONNECTIVITY_PROBE_HOST,
    CONNECTIVITY_PROBE_PORT,
    CONNECTIVITY_PROBE_TIMEOUT_SECONDS,
    DEFAULT_AUTO_RENEW_THRESHOLD_MINUTES,
    RECENT_PROJECTS_LIMIT,
    SLOW_CALL_REFRESH_EVERY_N_POLLS,
    GSpotStatus,
    SUBPROCESS_TIMEOUT_SECONDS,
    normalize_project_id,
)

logger = logging.getLogger(__name__)

# Independent gcloud calls run side by side, at most this many at once. Each is
# a separate Python process that mostly waits on startup and the network.
MAX_PARALLEL_GCLOUD_CALLS = 4

# Shown instead of a billing reading when a caller skipped the slow calls.
BILLING_NOT_CHECKED = "Not checked"

_gcloud_binary_lock = threading.Lock()
_gcloud_binary_cache: Optional[str] = None


def find_gcloud_binary() -> Optional[str]:
    """
    Finds the gcloud executable, checking system PATH and standard install paths.

    Every gcloud call goes through here, so a found path is cached and only
    searched for again if it stops existing (an SDK upgrade or uninstall). A
    miss is never cached: installing gcloud should be noticed on the next poll.
    """
    global _gcloud_binary_cache
    cached = _gcloud_binary_cache
    if cached and os.path.isfile(cached):
        return cached

    found = _locate_gcloud_binary()
    with _gcloud_binary_lock:
        _gcloud_binary_cache = found
    return found


def _reset_gcloud_binary_cache() -> None:
    """Forgets the cached gcloud path (for tests)."""
    global _gcloud_binary_cache
    with _gcloud_binary_lock:
        _gcloud_binary_cache = None


def _locate_gcloud_binary() -> Optional[str]:
    """Searches PATH, then the standard install locations, for gcloud."""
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


# Timeouts seen per thread. Each auth check runs on its own worker thread, so
# fetch_full_status can tell "gcloud was too slow to answer" (common right
# after wake, while DNS comes back) from "gcloud said the credential is bad",
# without counting timeouts from unrelated calls running at the same time.
_thread_timeouts = threading.local()


def _timeouts_on_this_thread() -> int:
    return getattr(_thread_timeouts, "count", 0)


def _with_timeout_flag(fn: Callable[[], Any]) -> Callable[[], Tuple[Any, bool]]:
    """Wraps fn to return (result, whether a gcloud call it made timed out)."""
    def run() -> Tuple[Any, bool]:
        before = _timeouts_on_this_thread()
        result = fn()
        return result, _timeouts_on_this_thread() > before
    return run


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
        _thread_timeouts.count = _timeouts_on_this_thread() + 1
        return -2, "", f"Command timed out after {timeout} seconds"
    except Exception as e:
        logger.error("Failed to run gcloud command %s: %s", " ".join(cmd), str(e))
        return -3, "", str(e)


def _run_parallel(calls: Dict[str, Callable[[], Any]]) -> Dict[str, Any]:
    """
    Runs independent zero-argument calls concurrently; returns results by name.

    A fresh pool per call keeps nested use (fetch_full_status -> slow values)
    free of pool-starvation deadlocks. An exception in any call propagates,
    exactly as it would have run sequentially.
    """
    if not calls:
        return {}
    if len(calls) == 1:
        name, fn = next(iter(calls.items()))
        return {name: fn()}

    workers = min(MAX_PARALLEL_GCLOUD_CALLS, len(calls))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="gspot-gcloud") as pool:
        futures = {name: pool.submit(fn) for name, fn in calls.items()}
        return {name: future.result() for name, future in futures.items()}


def _run_config_helper(min_expiry_minutes: int = 0) -> Optional[Dict[str, Any]]:
    """
    Runs `gcloud config config-helper --format=json` once and parses it.

    One call reports the active project and account, a working access token
    and its expiry - work that otherwise takes four separate gcloud processes.
    Returns None when the command fails (typically: no usable credential) or
    prints something that is not a JSON object.
    """
    args = ["config", "config-helper", "--format=json"]
    if min_expiry_minutes > 0:
        args.append(f"--min-expiry={min_expiry_minutes}m")

    code, stdout, stderr = run_gcloud_command(args)
    if code != 0 or not stdout:
        logger.debug("config-helper unavailable (code=%s): %s", code, stderr)
        return None
    try:
        data = json.loads(stdout)
    except ValueError as e:
        logger.debug("Could not parse config-helper output: %s", e)
        return None
    return data if isinstance(data, dict) else None


def _helper_section(data: Dict[str, Any], *path: str) -> Dict[str, Any]:
    """Walks nested dicts in config-helper output, yielding {} for anything missing."""
    node: Any = data
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
    return node if isinstance(node, dict) else {}


def _helper_core_property(data: Dict[str, Any], name: str) -> Optional[str]:
    """A core/<name> property from config-helper output, or None if absent."""
    value = _helper_section(data, "configuration", "properties", "core").get(name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _helper_has_token(data: Dict[str, Any]) -> bool:
    """True when config-helper produced a plausible access token."""
    token = _helper_section(data, "credential").get("access_token")
    return isinstance(token, str) and len(token) > 10


def _helper_expiry_minutes(data: Dict[str, Any]) -> Optional[int]:
    """Minutes left on the config-helper credential, or None if not reported."""
    expiry = _helper_section(data, "credential").get("token_expiry")
    return _parse_expiry_to_minutes(expiry) if isinstance(expiry, str) else None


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
    data = _run_config_helper(min_expiry_minutes)
    if data is not None:
        minutes = _helper_expiry_minutes(data)
        if minutes is not None:
            return minutes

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
    def refresh_user() -> Tuple[Optional[int], Optional[int]]:
        before = get_credential_expiry_minutes()
        # config-helper with --min-expiry performs the refresh for user credentials.
        after = get_credential_expiry_minutes(min_expiry_minutes=threshold_minutes)
        return before, after

    # ADC has no config-helper equivalent, but printing the token refreshes it.
    # It shares nothing with the user refresh, so the two run side by side.
    results = _run_parallel({"user": refresh_user, "adc": check_adc_auth})
    minutes_before, minutes_after = results["user"]
    adc_ok, _ = results["adc"]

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


def list_recent_projects(limit: int = RECENT_PROJECTS_LIMIT) -> List[Tuple[str, str]]:
    """
    Lists the account's most recently created GCP projects, newest first.

    Parsed from JSON rather than split on whitespace, so a display name with
    tabs or odd spacing can't bleed into the project ID.
    """
    code, stdout, _ = run_gcloud_command([
        "projects", "list",
        "--sort-by=~createTime",
        f"--limit={limit}",
        "--format=json(projectId,name)",
    ])
    if code != 0 or not stdout:
        return []

    try:
        entries = json.loads(stdout)
    except ValueError as e:
        logger.debug("Could not parse gcloud projects list output: %s", e)
        return []
    if not isinstance(entries, list):
        return []

    projects = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        project_id = entry.get("projectId")
        if not isinstance(project_id, str) or not project_id.strip():
            continue
        project_id = project_id.strip()
        name = entry.get("name")
        name = name.strip() if isinstance(name, str) and name.strip() else project_id
        projects.append((project_id, name))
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


def get_gcloud_config_dir() -> str:
    """
    Returns gcloud's configuration directory.

    CLOUDSDK_CONFIG relocates the whole directory - credentials, configurations
    and the ADC file - so it has to win over the platform default.
    """
    override = os.environ.get("CLOUDSDK_CONFIG")
    if override:
        return os.path.expanduser(override)
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(appdata, "gcloud")
    return os.path.expanduser("~/.config/gcloud")


def get_default_adc_path() -> str:
    """Returns the default file path where gcloud stores Application Default Credentials."""
    return os.path.join(get_gcloud_config_dir(), "application_default_credentials.json")


def get_effective_adc_path() -> str:
    """Returns the active ADC path, accounting for GOOGLE_APPLICATION_CREDENTIALS override."""
    env_override = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if env_override:
        return env_override
    return get_default_adc_path()


def read_adc_metadata(path: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """
    Returns (quota_project_id, type) from the ADC JSON file.

    Reads only those two fields; the refresh token and client secret in the
    same file are never returned or logged. (None, None) when the file is
    missing or unreadable.
    """
    path = path or get_effective_adc_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None

    def text(key: str) -> Optional[str]:
        value = data.get(key)
        return value.strip() if isinstance(value, str) and value.strip() else None

    return text("quota_project_id"), text("type")


def set_adc_quota_project(project_id: str) -> Tuple[bool, str]:
    """Points ADC's quota project at project_id (`gcloud auth application-default set-quota-project`)."""
    project = normalize_project_id(project_id)
    if not project:
        return False, "No active project to use as the ADC quota project"

    # gcloud checks serviceusage.services.use on the project over the network
    # before writing the file, so allow longer than a local read.
    code, stdout, stderr = run_gcloud_command(
        ["auth", "application-default", "set-quota-project", project],
        timeout=60,
    )
    if code == 0:
        return True, f"ADC quota project set to {project}"
    return False, stderr or stdout or f"Failed to set the ADC quota project to {project}"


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

    results["adc_credential_type"] = status.adc_credential_type or "Unknown"
    results["adc_quota_project"] = _describe_quota_project(status)

    impersonated = os.environ.get("CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT")
    results["impersonation"] = (
        f"gcloud impersonates {impersonated} (CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT)"
        if impersonated else "None"
    )

    conflicts = check_conflicting_env_vars()
    results["env_conflicts"] = "None (Clean Environment)" if not conflicts else "; ".join(conflicts)
    results["billing"] = status.billing_info

    return results


def _describe_quota_project(status: GSpotStatus) -> str:
    """The health doctor's verdict on ADC's quota project."""
    quota = status.adc_quota_project
    project = status.valid_project_id
    if status.adc_quota_drift:
        return (
            f"MISMATCH: ADC quota project is {quota} but the active project is "
            f"{project} - Vertex AI calls may 403 or bill the wrong project. "
            "Use 'Sync ADC Quota Project to Active Project'."
        )
    if quota:
        return f"{quota} (matches active project)" if quota == project else quota
    if not status.adc_file_exists:
        return "Unknown (no ADC file)"
    if status.adc_credential_type == "service_account":
        return "Not set (service account: quota goes to its own project)"
    return "NOT SET - user ADC calls may fail with a quota project error; sync it to the active project"


# Shell syntaxes generate_agent_env_export can write.
EXPORT_SHELLS = ("posix", "fish", "powershell", "dotenv")

_DOTENV_SAFE = re.compile(r"[A-Za-z0-9_./:@+,=-]*")


def default_export_shell() -> str:
    """The export syntax for this OS: PowerShell on Windows, POSIX elsewhere."""
    return "powershell" if sys.platform == "win32" else "posix"


def _format_env_line(name: str, value: str, shell: str) -> str:
    """One assignment in the given shell's syntax, with value quoted for it."""
    if shell == "posix":
        # Inside double quotes only \ " $ and ` are special.
        escaped = re.sub(r'([\\"$`])', r"\\\1", value)
        return f'export {name}="{escaped}"'
    if shell == "fish":
        # Inside fish single quotes only \ and ' are special.
        escaped = value.replace("\\", "\\\\").replace("'", "\\'")
        return f"set -gx {name} '{escaped}'"
    if shell == "powershell":
        # PowerShell's escape character is the backtick.
        escaped = re.sub(r'([`"$])', r"`\1", value)
        return f'$env:{name} = "{escaped}"'
    if shell == "dotenv":
        if _DOTENV_SAFE.fullmatch(value):
            return f"{name}={value}"
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'{name}="{escaped}"'
    raise ValueError(f"Unsupported shell {shell!r}; expected one of {', '.join(EXPORT_SHELLS)}")


def generate_agent_env_export(
    project_id: str,
    adc_path: Optional[str] = None,
    location: str = DEFAULT_VERTEX_LOCATION,
    shell: str = "posix",
    include_credentials: Optional[bool] = None,
) -> str:
    """
    Generates env var assignments for AI coding agents, one per line.

    shell picks the syntax: "posix" (export X="v"), "fish" (set -gx X 'v'),
    "powershell" ($env:X = "v") or "dotenv" (X=v, quoted only when needed).

    The Gen AI SDK routes to Vertex rather than the Gemini Developer API on a
    boolean env var plus project and location. That var was renamed from
    GOOGLE_GENAI_USE_VERTEXAI to GOOGLE_GENAI_USE_ENTERPRISE; both are still
    read by the current SDK, and it only warns when they disagree, so emitting
    both at the same value keeps older and newer toolchains working. Accepted
    true values are "true" and "1".

    GOOGLE_APPLICATION_CREDENTIALS is only emitted when the ADC file isn't
    gcloud's default (include_credentials=None): pointing it at the default is
    a no-op for the SDKs, but a set variable trips G-Spot's own "overrides
    gcloud ADC" warning. Pass True or False to force it either way.
    """
    if shell not in EXPORT_SHELLS:
        raise ValueError(f"Unsupported shell {shell!r}; expected one of {', '.join(EXPORT_SHELLS)}")

    resolved_adc = adc_path or get_effective_adc_path()
    resolved_proj = normalize_project_id(project_id) or ""
    if include_credentials is None:
        include_credentials = os.path.normcase(os.path.abspath(resolved_adc)) != os.path.normcase(
            os.path.abspath(get_default_adc_path())
        )

    pairs = [
        ("GOOGLE_CLOUD_PROJECT", resolved_proj),
        ("CLOUDSDK_CORE_PROJECT", resolved_proj),
    ]
    if include_credentials:
        pairs.append(("GOOGLE_APPLICATION_CREDENTIALS", resolved_adc))
    pairs += [
        ("VERTEX_AI_PROJECT", resolved_proj),
        ("GOOGLE_CLOUD_LOCATION", location),
        ("GOOGLE_GENAI_USE_VERTEXAI", "true"),
        ("GOOGLE_GENAI_USE_ENTERPRISE", "true"),
    ]
    return "".join(_format_env_line(name, value, shell) + "\n" for name, value in pairs)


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
    calls: Dict[str, Callable[[], Any]] = {"configurations": list_configurations}
    if authed:
        calls["recent_projects"] = list_recent_projects
        calls["billing"] = lambda: get_billing_snapshot(project)
    results = _run_parallel(calls)
    recent = results.get("recent_projects", [])
    configs = results["configurations"]
    billing = results.get("billing", "Auth required")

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


def _resolve_core_values(
    helper: Optional[Dict[str, Any]],
) -> Tuple[str, str, bool, Optional[int], bool]:
    """
    Returns (project, account, user_auth, expiry_minutes, user_check_timed_out)
    from config-helper output, running the single-purpose commands only for
    what it didn't give.
    """
    project: Optional[str] = None
    account: Optional[str] = None
    user_auth: Optional[bool] = None
    expiry: Optional[int] = None

    if helper is not None:
        project = _helper_core_property(helper, "project")
        account = _helper_core_property(helper, "account")
        if _helper_has_token(helper):
            user_auth = True
            expiry = _helper_expiry_minutes(helper)

    fallbacks: Dict[str, Callable[[], Any]] = {}
    if project is None:
        fallbacks["project"] = get_active_project
    if account is None:
        fallbacks["account"] = get_active_account
    if user_auth is None:
        fallbacks["user"] = _with_timeout_flag(check_user_auth)
    if fallbacks:
        logger.debug("config-helper omitted %s; asking gcloud directly", ", ".join(fallbacks))
    results = _run_parallel(fallbacks)

    if "project" in results:
        project = results["project"]
    if "account" in results:
        account = results["account"]
    user_check_timed_out = False
    if "user" in results:
        (user_auth, _), user_check_timed_out = results["user"]
        if user_auth and helper is None:
            # config-helper failed but a token came back anyway, so the
            # failure was transient: give the expiry read one more go.
            expiry = get_credential_expiry_minutes()

    return project, account, bool(user_auth), expiry, user_check_timed_out


def fetch_full_status(
    force_slow_refresh: bool = False,
    include_slow: bool = True,
) -> GSpotStatus:
    """
    Performs a full health check across gcloud installation, auth, project, and billing.

    Auth and expiry are re-read every call; the slower project/config/billing
    lookups come from a short-lived cache unless force_slow_refresh is set.

    include_slow=False skips everything a preflight gate doesn't need - recent
    projects, configurations, billing and the account list - so --status and
    --check never wait on Resource Manager or the Billing API. Those fields
    are left empty, and billing_info reads BILLING_NOT_CHECKED.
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

    # Round one: everything that doesn't depend on anything else, in parallel.
    first_round: Dict[str, Callable[[], Any]] = {
        "helper": _with_timeout_flag(_run_config_helper),
        "adc": _with_timeout_flag(check_adc_auth),
    }
    if include_slow:
        first_round["accounts"] = list_accounts
    first = _run_parallel(first_round)

    helper, helper_timed_out = first["helper"]
    (adc_auth, _), adc_timed_out = first["adc"]
    project, account, user_auth, expiry_minutes, user_timed_out = _resolve_core_values(helper)
    # Only a check that *failed* by timing out counts; a slow call that still
    # answered, or a helper timeout the fallback recovered from, does not.
    auth_check_timed_out = (adc_timed_out and not adc_auth) or (
        (helper_timed_out or user_timed_out) and not user_auth
    )
    authed = user_auth or adc_auth
    if not authed:
        expiry_minutes = None
    elif expiry_minutes is None:
        # As before: with no expiry from gcloud, fall back to the ADC file.
        expiry_minutes = _get_adc_file_expiry_minutes()

    # Round two: the slow calls, which need the project and auth state.
    if include_slow:
        recent, configs, billing = _fetch_slow_values(
            project, account, authed=authed, force=force_slow_refresh
        )
        accounts = first["accounts"]
    else:
        recent, configs, billing, accounts = [], [], BILLING_NOT_CHECKED, []

    adc_path = get_effective_adc_path()
    adc_exists = os.path.isfile(adc_path)
    adc_quota, adc_type = read_adc_metadata(adc_path) if adc_exists else (None, None)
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
        adc_quota_project=adc_quota,
        adc_credential_type=adc_type,
        conflicting_env_vars=conflicts,
        last_checked=datetime.now(),
        error_message=_error_message_for(state),
        gcloud_installed=True,
        network_reachable=network_reachable,
        auth_check_timed_out=auth_check_timed_out,
    )


def _error_message_for(state: AuthState) -> Optional[str]:
    """Maps a resolved state to a human-readable explanation, if one is warranted."""
    if state == AuthState.RED:
        return "GCP tokens are expired or missing"
    if state == AuthState.OFFLINE:
        return "No network connection - credential status is unknown"
    return None
