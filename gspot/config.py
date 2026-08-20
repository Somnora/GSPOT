"""Configuration, State Enums, and Constants for G-Spot."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import List, Optional, Tuple


class AuthState(Enum):
    SEARCHING = "searching"
    GREEN = "green"      # Both User and ADC active
    YELLOW = "yellow"    # Only one set active
    RED = "red"          # Expired / Missing / Error


# Traffic Light Colors (RGBA)
COLOR_GREEN: Tuple[int, int, int, int] = (52, 168, 83, 255)     # #34A853 - Google Green
COLOR_YELLOW: Tuple[int, int, int, int] = (251, 188, 5, 255)   # #FBBC05 - Google Yellow
COLOR_RED: Tuple[int, int, int, int] = (234, 67, 53, 255)       # #EA4335 - Google Red
COLOR_BLUE: Tuple[int, int, int, int] = (66, 133, 244, 255)     # #4285F4 - Google Blue / Searching
COLOR_GRAY: Tuple[int, int, int, int] = (128, 134, 139, 255)   # #80868B - Disabled / Offline

DEFAULT_CHECK_INTERVAL_SECONDS = 300  # 5 minutes
SUBPROCESS_TIMEOUT_SECONDS = 15

GCP_CONSOLE_URL = "https://console.cloud.google.com/?project={project_id}"
GCP_BILLING_URL = "https://console.cloud.google.com/billing/linkedaccount?project={project_id}"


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
    auto_renew_enabled: bool = True
    popup_alerts_enabled: bool = True
    adc_file_path: Optional[str] = None
    adc_file_exists: bool = False
    conflicting_env_vars: List[str] = field(default_factory=list)
    last_checked: Optional[datetime] = None
    error_message: Optional[str] = None
    gcloud_installed: bool = True

    @property
    def tooltip(self) -> str:
        if not self.gcloud_installed:
            return "G-Spot: gcloud CLI missing"

        proj_suffix = ""
        if self.active_project and not self.active_project.startswith("Searching") and not self.active_project.startswith("None") and self.active_project != "N/A":
            proj_suffix = f" ({self.active_project})"

        if self.state == AuthState.SEARCHING:
            return f"G-Spot: Searching...{proj_suffix}"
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
