"""Persisted user preferences for G-Spot.

Preferences are distinct from status: status is re-fetched from gcloud on every
poll and replaced wholesale, whereas these values are chosen by the user and
must survive both a poll and a restart.
"""

import json
import logging
import os
import sys
import tempfile
from dataclasses import asdict, dataclass, field, fields
from typing import List, Optional

from gspot.config import (
    DEFAULT_AUTO_RENEW_THRESHOLD_MINUTES,
    DEFAULT_CHECK_INTERVAL_SECONDS,
    DEFAULT_QUICK_LINKS,
    GCP_QUICK_LINKS,
    MAX_CHECK_INTERVAL_SECONDS,
    MIN_CHECK_INTERVAL_SECONDS,
    PROJECT_MRU_LIMIT,
    normalize_project_id,
)

logger = logging.getLogger(__name__)


def get_config_dir() -> str:
    """Returns the platform-appropriate directory for G-Spot's own config."""
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "gspot")

    xdg_home = os.environ.get("XDG_CONFIG_HOME")
    if xdg_home:
        return os.path.join(xdg_home, "gspot")

    return os.path.expanduser("~/.config/gspot")


def get_config_path() -> str:
    """Returns the full path to the G-Spot preferences file."""
    return os.path.join(get_config_dir(), "config.json")


@dataclass
class Settings:
    """User preferences, persisted to disk as JSON."""

    auto_renew_enabled: bool = True
    notifications_enabled: bool = True
    popup_alerts_enabled: bool = True
    check_interval_seconds: int = DEFAULT_CHECK_INTERVAL_SECONDS
    auto_renew_threshold_minutes: int = DEFAULT_AUTO_RENEW_THRESHOLD_MINUTES
    quick_links: List[str] = field(default_factory=lambda: list(DEFAULT_QUICK_LINKS))
    # Also point ADC's quota project at a project picked from Switch Project.
    auto_sync_adc_quota_project: bool = False
    # Banner on every successful auto-renewal. Off by default: with hour-long
    # tokens that is a banner every ~50 minutes. Failures always notify.
    notify_on_auto_renew: bool = False
    # macOS only: show time left (" 48m") beside the menu bar icon.
    show_menubar_countdown: bool = False
    # Projects most recently active, newest first; pinned atop Switch Project.
    recent_projects_mru: List[str] = field(default_factory=list)

    @classmethod
    def load(cls) -> "Settings":
        """
        Loads preferences from disk, falling back to defaults on any problem.

        A corrupt or hand-edited config file must never stop the tray from
        starting, so every failure path here returns usable defaults.
        """
        path = get_config_path()
        if not os.path.isfile(path):
            return cls()

        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            logger.warning("Could not read settings at %s (%s); using defaults.", path, e)
            return cls()

        if not isinstance(data, dict):
            logger.warning("Settings file %s is not a JSON object; using defaults.", path)
            return cls()

        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            logger.debug("Ignoring unknown settings keys: %s", ", ".join(sorted(unknown)))

        instance = cls(**{k: v for k, v in data.items() if k in known})
        instance.normalize()
        return instance

    def normalize(self) -> None:
        """Coerces values into safe ranges so a hand-edited file can't wedge the app."""
        self.auto_renew_enabled = bool(self.auto_renew_enabled)
        self.notifications_enabled = bool(self.notifications_enabled)
        self.popup_alerts_enabled = bool(self.popup_alerts_enabled)
        self.auto_sync_adc_quota_project = bool(self.auto_sync_adc_quota_project)
        self.show_menubar_countdown = bool(self.show_menubar_countdown)
        self.notify_on_auto_renew = bool(self.notify_on_auto_renew)

        try:
            interval = int(self.check_interval_seconds)
        except (TypeError, ValueError):
            interval = DEFAULT_CHECK_INTERVAL_SECONDS
        self.check_interval_seconds = max(
            MIN_CHECK_INTERVAL_SECONDS, min(MAX_CHECK_INTERVAL_SECONDS, interval)
        )

        try:
            threshold = int(self.auto_renew_threshold_minutes)
        except (TypeError, ValueError):
            threshold = DEFAULT_AUTO_RENEW_THRESHOLD_MINUTES
        self.auto_renew_threshold_minutes = max(1, min(60, threshold))

        if not isinstance(self.quick_links, list):
            self.quick_links = list(DEFAULT_QUICK_LINKS)
        else:
            seen = set()
            filtered = []
            for item in self.quick_links:
                if isinstance(item, str) and item in GCP_QUICK_LINKS and item not in seen:
                    seen.add(item)
                    filtered.append(item)
            self.quick_links = filtered

        mru: List[str] = []
        if isinstance(self.recent_projects_mru, list):
            for item in self.recent_projects_mru:
                project = normalize_project_id(item) if isinstance(item, str) else None
                if project and project not in mru:
                    mru.append(project)
        self.recent_projects_mru = mru[:PROJECT_MRU_LIMIT]

    def remember_project(self, project_id: Optional[str]) -> bool:
        """
        Moves project_id to the front of recent_projects_mru.

        Returns True when the list changed (and so is worth saving). Placeholders
        like "N/A" are ignored.
        """
        project = normalize_project_id(project_id)
        if not project:
            return False
        current = list(self.recent_projects_mru)
        updated = ([project] + [p for p in current if p != project])[:PROJECT_MRU_LIMIT]
        if updated == current:
            return False
        self.recent_projects_mru = updated
        return True

    def save(self) -> bool:
        """
        Writes preferences to disk atomically.

        Writing to a temp file in the target directory and then replacing means a
        crash mid-write leaves the previous good config intact rather than a
        truncated file that fails to parse on next launch.
        """
        self.normalize()
        path = get_config_path()
        directory = os.path.dirname(path)

        try:
            os.makedirs(directory, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".config-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(asdict(self), f, indent=2, sort_keys=True)
                    f.write("\n")
                os.replace(tmp_path, path)
            except Exception:
                # Don't leave the temp file behind if the write or replace failed.
                if os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                raise
            logger.debug("Saved settings to %s", path)
            return True
        except OSError as e:
            logger.warning("Could not save settings to %s: %s", path, e)
            return False
