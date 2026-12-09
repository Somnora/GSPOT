"""Configuration, State Enums, and Constants for G-Spot."""

import math
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import List, Optional, Tuple


class AuthState(Enum):
    SEARCHING = "searching"
    GREEN = "green"      # Both User and ADC active
    YELLOW = "yellow"    # Only one set active
    RED = "red"          # Expired / Missing / Error
    OFFLINE = "offline"  # No network reachable - credential state is unknown, not bad


# Traffic Light Colors (RGBA)
COLOR_GREEN: Tuple[int, int, int, int] = (52, 168, 83, 255)     # #34A853 - Google Green
COLOR_YELLOW: Tuple[int, int, int, int] = (251, 188, 5, 255)   # #FBBC05 - Google Yellow
COLOR_RED: Tuple[int, int, int, int] = (234, 67, 53, 255)       # #EA4335 - Google Red
COLOR_BLUE: Tuple[int, int, int, int] = (66, 133, 244, 255)     # #4285F4 - Google Blue / Searching
COLOR_GRAY: Tuple[int, int, int, int] = (128, 134, 139, 255)   # #80868B - Disabled / Offline

DEFAULT_CHECK_INTERVAL_SECONDS = 300  # 5 minutes
MIN_CHECK_INTERVAL_SECONDS = 30
MAX_CHECK_INTERVAL_SECONDS = 3600
SUBPROCESS_TIMEOUT_SECONDS = 15

# Renew when the access token has fewer than this many minutes left.
DEFAULT_AUTO_RENEW_THRESHOLD_MINUTES = 10

# Auto-renew asks gcloud for this many minutes more than the threshold. The
# expiry is floored to whole minutes, so a token with 10m25s left reads as 10m;
# asking gcloud for exactly 10m then refreshed nothing and was reported as a
# failed renewal.
AUTO_RENEW_BUFFER_MINUTES = 2

# Choices offered by the tray's Check Interval and Auto-Renew Threshold
# submenus. Other values (from --interval or a hand-edited config) still work
# and show up as "Custom".
CHECK_INTERVAL_PRESETS_SECONDS = (60, 120, 300, 600, 900)
AUTO_RENEW_THRESHOLD_PRESETS_MINUTES = (5, 10, 15, 20)

# Switch Project lists this many projects, newest first...
RECENT_PROJECTS_LIMIT = 25
# ...after the active project and this many you used most recently.
PROJECT_MRU_LIMIT = 8

# How often the macOS menu bar countdown is redrawn between polls.
COUNTDOWN_TICK_SECONDS = 30

# Projects/configs/billing are refreshed this many polls apart rather than
# every poll; at the 5-minute default that is roughly every 30 minutes.
SLOW_CALL_REFRESH_EVERY_N_POLLS = 6

# Sleep/wake detection: the poll wait is sliced this small so a resume is
# noticed promptly, and a slice overrunning wall clock by more than the
# tolerance is read as the machine having been suspended.
WAKE_DETECT_SLICE_SECONDS = 30
WAKE_JUMP_TOLERANCE_SECONDS = 60
# After a resume, wait this long before the first check so Wi-Fi and DNS are
# back; checking at once timed gcloud out into a false "auth expired" alert.
WAKE_SETTLE_SECONDS = 4
# When a previously green check fails because an auth command timed out,
# re-check after this long before believing it and alerting.
AUTH_TIMEOUT_RETRY_DELAY_SECONDS = 3

# macOS: the reason given when opting out of automatic termination, sudden
# termination and App Nap, and the name macOS stores the icon's menu bar
# position under (so a Cmd-dragged position survives restarts).
MACOS_ACTIVITY_REASON = "G-Spot monitors credentials from the menu bar"
STATUS_ITEM_AUTOSAVE_NAME = "com.somnora.gspot.statusitem"

# After opening the sign-in terminal, re-check this often until the status
# turns green (or the window below runs out), so the icon goes green within
# seconds of the browser login finishing instead of at the next 5-minute poll.
REAUTH_BURST_INTERVAL_SECONDS = 4
REAUTH_BURST_TIMEOUT_SECONDS = 120

# Vertex/Gen AI SDK location. The current docs use the global endpoint,
# which has better availability than a single region.
DEFAULT_VERTEX_LOCATION = "global"

# Connectivity probe target, used only to tell "offline" apart from "expired".
CONNECTIVITY_PROBE_HOST = "oauth2.googleapis.com"
CONNECTIVITY_PROBE_PORT = 443
CONNECTIVITY_PROBE_TIMEOUT_SECONDS = 3.0

GCP_CONSOLE_URL = "https://console.cloud.google.com/?project={project_id}"
GCP_BILLING_URL = "https://console.cloud.google.com/billing/linkedaccount?project={project_id}"

# Catalog of customizable GCP Quick Links: id -> (Display Title, URL Template)
GCP_QUICK_LINKS = {
    "quotas": ("Quotas & System Limits", "https://console.cloud.google.com/iam-admin/quotas?project={project_id}"),
    "billing": ("Billing & Budgets", "https://console.cloud.google.com/billing/linkedaccount?project={project_id}"),
    "vertex_ai": ("Vertex AI Studio", "https://console.cloud.google.com/vertex-ai?project={project_id}"),
    "cloud_run": ("Cloud Run Services", "https://console.cloud.google.com/run?project={project_id}"),
    "logs": ("Cloud Logs & Monitoring", "https://console.cloud.google.com/logs/query?project={project_id}"),
    "apis": ("APIs & Enabled Services", "https://console.cloud.google.com/apis/dashboard?project={project_id}"),
    "storage": ("Cloud Storage (Buckets)", "https://console.cloud.google.com/storage/browser?project={project_id}"),
    "iam": ("IAM & Service Accounts", "https://console.cloud.google.com/iam-admin/iam?project={project_id}"),
    "secrets": ("Secret Manager", "https://console.cloud.google.com/security/secret-manager?project={project_id}"),
    "bigquery": ("BigQuery Studio", "https://console.cloud.google.com/bigquery?project={project_id}"),
    "compute": ("Compute Engine (VMs & GPUs)", "https://console.cloud.google.com/compute/instances?project={project_id}"),
    "cloud_build": ("Cloud Build (CI/CD)", "https://console.cloud.google.com/cloud-build/builds?project={project_id}"),
}

DEFAULT_QUICK_LINKS: List[str] = [
    "quotas",
    "billing",
    "vertex_ai",
    "cloud_run",
    "logs",
]

# Session length for Google Cloud (console, gcloud CLI and ADC alike) is a
# Google Workspace admin setting. There is no gcloud flag or local config that
# changes it, so the most G-Spot can do is take you to the right page.
WORKSPACE_SESSION_CONTROL_URL = "https://admin.google.com/ac/security/reauth/admin-tools"
SESSION_REAUTH_DOCS_URL = "https://cloud.google.com/docs/authentication/reauthentication"
ACCESS_CONTEXT_MANAGER_SESSION_URL = (
    "https://console.cloud.google.com/security/access-context-manager"
)

# Accounts on these domains have no Workspace org behind them, so no session
# length policy exists to configure.
PERSONAL_ACCOUNT_DOMAINS = frozenset({"gmail.com", "googlemail.com"})


def normalize_project_id(value: Optional[str]) -> Optional[str]:
    """
    Returns a usable project ID, or None for G-Spot's placeholder values.

    The status carries display placeholders rather than None when there is no
    project ("Searching...", "None (Unset)", "N/A"). None of them can collide
    with a real ID - project IDs are lowercase letters, digits and hyphens -
    but every caller that builds a URL or an env var has to filter them out,
    and doing that in one place keeps them from drifting apart.
    """
    if not value:
        return None
    value = value.strip()
    if not value or value == "N/A" or value.startswith(("Searching", "None")):
        return None
    return value


@dataclass
class GSpotStatus:
    """Represents the current snapshot of Google Cloud SDK status."""
    state: AuthState = AuthState.SEARCHING
    user_auth_valid: bool = False
    adc_auth_valid: bool = False
    active_project: str = "Searching..."
    active_account: str = "Searching..."
    token_expiry_minutes: Optional[int] = None
    billing_info: str = "Checking billing..."
    recent_projects: List[Tuple[str, str]] = field(default_factory=list)      # (project_id, name)
    configurations: List[Tuple[str, bool]] = field(default_factory=list)       # (config_name, is_active)
    accounts: List[Tuple[str, bool]] = field(default_factory=list)             # (email, is_active)
    adc_file_path: Optional[str] = None
    adc_file_exists: bool = False
    # From the effective ADC JSON file: the project ADC calls are billed and
    # quota-checked against, and the credential type ("authorized_user",
    # "service_account", ...). Never the secrets in that file.
    adc_quota_project: Optional[str] = None
    adc_credential_type: Optional[str] = None
    conflicting_env_vars: List[str] = field(default_factory=list)
    last_checked: Optional[datetime] = None
    error_message: Optional[str] = None
    gcloud_installed: bool = True
    network_reachable: bool = True
    # A failed auth check that failed by timing out rather than by gcloud
    # answering "no": worth one retry before alerting.
    auth_check_timed_out: bool = False

    @property
    def account_domain(self) -> Optional[str]:
        """Returns the domain of the active account, or None if there isn't one."""
        account = self.active_account or ""
        if "@" not in account:
            return None
        domain = account.rsplit("@", 1)[-1].strip().lower()
        return domain or None

    @property
    def is_personal_account(self) -> bool:
        """True when the active account is a consumer account with no Workspace org."""
        domain = self.account_domain
        return domain is not None and domain in PERSONAL_ACCOUNT_DOMAINS

    @property
    def valid_project_id(self) -> Optional[str]:
        """The active project ID, or None when it is a placeholder."""
        return normalize_project_id(self.active_project)

    @property
    def adc_quota_drift(self) -> bool:
        """
        True when ADC bills/quota-checks a different project than the active one.

        A top cause of Vertex AI 403s and surprise bills: `gcloud config set
        project` moves the CLI, but ADC keeps the quota project it was logged
        in with.
        """
        project = self.valid_project_id
        return bool(project and self.adc_quota_project and self.adc_quota_project != project)

    def menubar_countdown(self, now: Optional[datetime] = None) -> str:
        """
        Short text for beside the macOS menu bar icon: " 48m", " 2h", " EXP" or " OFF".

        The minutes count down from the last poll using wall-clock time, so the
        text stays honest between polls (and across sleep, since token expiry
        is wall-clock too). Empty while searching or when expiry is unknown.
        """
        if self.state == AuthState.OFFLINE:
            return " OFF"
        if self.state == AuthState.RED:
            return " EXP"
        if self.state == AuthState.SEARCHING or self.token_expiry_minutes is None:
            return ""

        minutes = float(self.token_expiry_minutes)
        if self.last_checked is not None:
            elapsed = ((now or datetime.now()) - self.last_checked).total_seconds()
            minutes -= max(0.0, elapsed) / 60
        # Rounded up: the poll already floored the expiry to whole minutes, so
        # flooring again would show 47m a moment after the menu said 48m.
        left = math.ceil(minutes)
        if left <= 0:
            return " EXP"
        if left < 60:
            return f" {left}m"
        return f" {left // 60}h"

    @property
    def tooltip(self) -> str:
        if not self.gcloud_installed:
            return "G-Spot: gcloud CLI missing"

        project_id = self.valid_project_id
        proj_suffix = f" ({project_id})" if project_id else ""

        if self.state == AuthState.SEARCHING:
            return f"G-Spot: Searching...{proj_suffix}"
        elif self.state == AuthState.OFFLINE:
            return f"G-Spot: Offline (no network){proj_suffix}"
        elif self.state == AuthState.GREEN:
            return f"G-Spot: Active{proj_suffix}"
        elif self.state == AuthState.YELLOW:
            return f"G-Spot: Partial Auth{proj_suffix}"
        else:
            return f"G-Spot: Expired{proj_suffix}"

    @property
    def auth_label(self) -> str:
        if self.state == AuthState.GREEN:
            return "Active"
        elif self.state == AuthState.YELLOW:
            return "Partial Auth"
        elif self.state == AuthState.SEARCHING:
            return "Searching..."
        elif self.state == AuthState.OFFLINE:
            return "Offline"
        else:
            return "Expired"

    @property
    def expiry_label(self) -> str:
        if self.token_expiry_minutes is not None:
            if self.token_expiry_minutes <= 0:
                return "Expired"
            elif self.token_expiry_minutes < 60:
                return f"~{self.token_expiry_minutes}m left"
            else:
                hours = self.token_expiry_minutes // 60
                mins = self.token_expiry_minutes % 60
                return f"~{hours}h {mins}m left"
        return "Unknown"
