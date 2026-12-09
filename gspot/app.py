"""Main System Tray Application for G-Spot using Pystray."""

import io
import logging
import sys
import threading
import time
import webbrowser
from datetime import datetime
from typing import Callable, List, Optional, Tuple

import pystray
from pystray import Menu, MenuItem

from gspot import autostart
from gspot.clipboard import copy_to_clipboard
from gspot.config import (
    ACCESS_CONTEXT_MANAGER_SESSION_URL,
    AUTH_TIMEOUT_RETRY_DELAY_SECONDS,
    AUTO_RENEW_BUFFER_MINUTES,
    AUTO_RENEW_THRESHOLD_PRESETS_MINUTES,
    AuthState,
    CHECK_INTERVAL_PRESETS_SECONDS,
    COUNTDOWN_TICK_SECONDS,
    DEFAULT_QUICK_LINKS,
    GCP_BILLING_URL,
    GCP_CONSOLE_URL,
    GCP_QUICK_LINKS,
    GSpotStatus,
    MACOS_ACTIVITY_REASON,
    REAUTH_BURST_INTERVAL_SECONDS,
    REAUTH_BURST_TIMEOUT_SECONDS,
    SESSION_REAUTH_DOCS_URL,
    STATUS_ITEM_AUTOSAVE_NAME,
    WAKE_DETECT_SLICE_SECONDS,
    WAKE_JUMP_TOLERANCE_SECONDS,
    WAKE_SETTLE_SECONDS,
    WORKSPACE_SESSION_CONTROL_URL,
)
from gspot.gcloud import (
    activate_configuration,
    default_export_shell,
    fetch_full_status,
    generate_agent_env_export,
    renew_credentials,
    run_agent_health_doctor,
    set_active_account,
    set_active_project,
    set_adc_quota_project,
)
from gspot.icons import get_tray_icon
from gspot.notifications import NotificationManager
from gspot.settings import Settings, get_config_path
from gspot.terminal import launch_auth_terminal

logger = logging.getLogger(__name__)


def _is_main_thread() -> bool:
    return threading.current_thread() is threading.main_thread()


def _call_on_main_thread(fn: Callable[[], None]) -> None:
    """
    Runs fn on the main thread: inline if already there, else queued.

    AppKit is main-thread-only. Up to macOS 26 an NSStatusItem tolerated being
    mutated from a background thread, but from macOS 27 status items are backed
    by a FrontBoard scene that traps (SIGTRAP, "assertBarrierOnQueue") on any
    off-main-thread change. Every pystray icon/title/menu/visibility change
    therefore has to be marshalled to the main thread, or the app dies a few
    seconds after launch and silently vanishes from the menu bar.

    Off macOS this is a plain call: pystray's other backends already accept
    cross-thread updates, and that is how the app has always driven them.
    """
    if sys.platform != "darwin" or _is_main_thread():
        fn()
        return

    def _guarded() -> None:
        # An exception escaping into the Cocoa run loop is reported and
        # swallowed at best, so log it here where it is still readable.
        try:
            fn()
        except Exception:
            logger.exception("Main-thread UI task failed")

    # Queued with performSelectorOnMainThread in the common run-loop modes, so
    # it runs even while the user has the menu open. Calls made before the
    # Cocoa run loop starts simply wait for it.
    from PyObjCTools import AppHelper
    AppHelper.callAfter(_guarded)


_retina_patch_applied = False


def _patch_pystray_retina() -> None:
    """
    Patches pystray on macOS to preserve full high-DPI Retina resolution.

    Called from GSpotApp.__init__ rather than at import, so importing this
    module has no side effects on pystray. Idempotent: only the first call
    patches anything.
    """
    global _retina_patch_applied
    if _retina_patch_applied:
        return
    _retina_patch_applied = True

    if sys.platform != "darwin":
        return
    try:
        import pystray._darwin
        import AppKit
        import Foundation

        def _assert_image_retina(self):
            thickness = self._status_bar.thickness()
            if self._icon_image is not None and getattr(self, "_icon_valid", False):
                return

            # Retain high-resolution source image (e.g. 64x64) without downscaling to 22px
            source = self._icon
            b = io.BytesIO()
            source.save(b, "PNG")
            raw_bytes = b.getvalue()
            data = Foundation.NSData.alloc().initWithBytes_length_(raw_bytes, len(raw_bytes))

            nsimage = AppKit.NSImage.alloc().initWithData_(data)
            if nsimage:
                # Setting logical point size enables full Retina pixel density rendering
                nsimage.setSize_(AppKit.NSMakeSize(thickness, thickness))
                self._icon_image = nsimage
                button = self._status_item.button()
                if button:
                    button.setImage_(self._icon_image)
            self._icon_valid = True

        pystray._darwin.Icon._assert_image = _assert_image_retina
        logger.debug("Successfully applied macOS Retina high-DPI patch to pystray.")
    except Exception as e:
        logger.debug("macOS Retina patch not applied: %s", e)


# NSCellImagePosition values for the status item button (AppKit's
# NSImageOnly / NSImageLeft), inlined so this module imports without AppKit.
_NS_IMAGE_ONLY = 1
_NS_IMAGE_LEFT = 2

# NSActivityUserInitiatedAllowingIdleSystemSleep: NSActivityUserInitiated
# (0x00FFFFFF) minus NSActivityIdleSystemSleepDisabled (1 << 20). Keeps App
# Nap off for the poller without stopping the Mac from idle-sleeping. Used
# only if Foundation doesn't export the named constant.
_NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP = 0x00EFFFFF


def _format_interval(seconds: int) -> str:
    """60 -> "1 minute", 300 -> "5 minutes", 45 -> "45 seconds"."""
    if seconds % 60:
        return f"{seconds} seconds"
    minutes = seconds // 60
    return f"{minutes} minute" if minutes == 1 else f"{minutes} minutes"


def _short_error(message: str, limit: int = 200) -> str:
    """First meaningful line of a gcloud error, trimmed to fit a banner."""
    for line in (message or "").splitlines():
        line = line.strip()
        if line:
            return line if len(line) <= limit else line[: limit - 3] + "..."
    return "Unknown error"


def _enable_left_click_menu_on_windows():
    """Patches pystray win32 backend so that left-click also opens the tray menu."""
    if sys.platform == "win32":
        try:
            import pystray._win32 as pw

            def _custom_on_notify(self, wparam, lparam):
                if self._menu_handle and lparam in (pw.win32.WM_LBUTTONUP, pw.win32.WM_RBUTTONUP):
                    pw.win32.SetForegroundWindow(self._hwnd)
                    point = pw.wintypes.POINT()
                    pw.win32.GetCursorPos(pw.ctypes.byref(point))
                    hmenu, descriptors = self._menu_handle
                    index = pw.win32.TrackPopupMenuEx(
                        hmenu,
                        pw.win32.TPM_RIGHTALIGN | pw.win32.TPM_BOTTOMALIGN | pw.win32.TPM_RETURNCMD,
                        point.x,
                        point.y,
                        self._menu_hwnd,
                        None,
                    )
                    if index > 0:
                        descriptors[index - 1](self)
                elif lparam == pw.win32.WM_LBUTTONUP:
                    self()

            pw.Icon._on_notify = _custom_on_notify
        except Exception as e:
            logger.debug("Could not patch pystray left-click menu: %s", str(e))


class GSpotApp:
    """Orchestrates background polling, system tray icon, and user actions."""

    def __init__(self, check_interval: Optional[int] = None):
        self.settings = Settings.load()
        # An explicit --interval overrides the saved preference for this run.
        if check_interval is not None:
            self.settings.check_interval_seconds = check_interval
            self.settings.normalize()
        self.check_interval = self.settings.check_interval_seconds
        logger.debug("Preferences loaded from %s", get_config_path())

        self.status = GSpotStatus()
        self.previous_state: Optional[AuthState] = None
        self.notifier = NotificationManager()
        self.notifier.notifications_enabled = self.settings.notifications_enabled
        self.notifier.popup_enabled = self.settings.popup_alerts_enabled
        self._stop_event = threading.Event()
        self._refresh_event = threading.Event()
        self._is_checking = False
        # Re-entrant: the worker calls _update_ui while holding it, and off
        # macOS that applies the update inline, which takes it again.
        self._lock = threading.RLock()
        # Serializes whole status checks, so a post-login burst and the
        # worker's own poll never interleave their transitions. Re-entrant
        # because a successful auto-renew re-checks from inside a check.
        self._check_lock = threading.RLock()
        # Set to cancel the running post-login burst poll, if any.
        self._reauth_cancel: Optional[threading.Event] = None
        # Coalesces bursts of background UI requests into one main-thread pass.
        self._ui_pending_lock = threading.Lock()
        self._ui_update_pending = False
        # Read once, then kept in step by the toggle: the menu is rebuilt
        # often, and this reads the filesystem (or the registry on Windows).
        self._launch_at_login = self._read_launch_at_login()
        # Renewal problems already announced this session ("user", "adc"), so
        # a dying session gets one banner instead of one per poll.
        self._renewal_alerts_sent = set()
        # macOS activity assertion keeping App Nap off; held until quit, since
        # dropping the last reference to it ends the activity.
        self._activity_token = None
        # Set when a SIGTERM/SIGHUP stopped the tray, for the exit code.
        self.exit_signal: Optional[int] = None

        # Baseline for the rebuild guard in _update_ui.
        self._last_menu_signature = self._menu_signature()

        # Enable left-click opening the menu on Windows
        _enable_left_click_menu_on_windows()
        _patch_pystray_retina()

        # Initialize pystray Icon with initial searching icon
        initial_icon = get_tray_icon(AuthState.SEARCHING)
        self.icon = pystray.Icon(
            name="gspot",
            icon=initial_icon,
            title=self.status.tooltip,
            menu=self._build_menu(),
        )
        # What the tray currently shows. Assigning icon.icon re-encodes the PNG
        # and icon.title touches the status item, so _apply_ui only does
        # either when the value actually changes.
        self._shown_state: Optional[AuthState] = AuthState.SEARCHING
        self._shown_tooltip: Optional[str] = self.status.tooltip
        # Text currently beside the macOS menu bar icon ("" = icon only).
        self._shown_countdown = ""
        if hasattr(self.icon, "notify"):
            self.notifier.set_notify_handler(lambda t, m: self.icon.notify(m, t))

    def _build_menu(self) -> Menu:
        """Builds a dynamic pystray Menu reflecting the current status."""
        items = []

        # 1. Primary Status Header (Disabled)
        project_display = self.status.active_project
        if len(project_display) > 20:
            project_display = project_display[:17] + "..."
        header_text = f"Project: {project_display} | Auth: {self.status.auth_label}"
        items.append(MenuItem(header_text, action=None, enabled=False))

        # 2. Account Identity & Token Expiry Header (Disabled)
        account_display = self.status.active_account
        if len(account_display) > 22:
            account_display = account_display[:19] + "..."
        account_header = f"Account: {account_display} ({self.status.expiry_label})"
        items.append(MenuItem(account_header, action=None, enabled=False))

        # 3. Quick Token Status (Disabled)
        user_status = "[OK]" if self.status.user_auth_valid else "[EXPIRED]"
        adc_status = "[OK]" if self.status.adc_auth_valid else "[EXPIRED]"
        details_text = f"User: {user_status}  |  ADC: {adc_status}"
        items.append(MenuItem(details_text, action=None, enabled=False))

        items.append(Menu.SEPARATOR)

        # 4. Primary Core Action: Connect All
        items.append(
            MenuItem("Connect All (User + ADC)", self._on_connect_all)
        )

        # 5. Core Action: Switch Project Submenu
        items.append(
            MenuItem("Switch Project", Menu(*self._build_project_items()))
        )

        # 6. Core Action: Open GCP Console
        items.append(
            MenuItem("Open GCP Console", self._on_open_console)
        )

        # 6b. Core Action: GCP Quick Links (Customizable Hub)
        items.append(
            MenuItem("GCP Quick Links", Menu(*self._build_quick_links_items()))
        )

        items.append(Menu.SEPARATOR)

        # 7. Non-Essential / Advanced Submenu: "Developer & Agent Tools"
        dev_tools_items = []

        # 7a. Copy Agent Env Vars
        dev_tools_items.append(
            MenuItem("Copy Agent Env Vars (Export)", self._on_copy_agent_env)
        )

        # 7b. Run Agent Health Doctor
        dev_tools_items.append(
            MenuItem("Run Agent Health Doctor", self._on_run_health_doctor)
        )

        # 7b'. Sync ADC's quota project to the active project
        dev_tools_items.append(self._build_quota_sync_item())

        # 7c. Switch SDK Profile / Config Submenu
        config_sub_items = []
        if self.status.configurations:
            for cfg_name, is_act in self.status.configurations:
                def make_config_action(cname: str):
                    return lambda icon, item: self._on_switch_config(cname)

                config_sub_items.append(
                    MenuItem(
                        cfg_name,
                        make_config_action(cfg_name),
                        checked=lambda item, active=is_act: active,
                        radio=True,
                    )
                )
        else:
            config_sub_items.append(
                MenuItem("No configurations found", action=None, enabled=False)
            )

        dev_tools_items.append(
            MenuItem("Switch SDK Profile / Config", Menu(*config_sub_items))
        )

        # 7d. Switch Account Submenu
        account_sub_items = []
        if self.status.accounts:
            for email, is_act in self.status.accounts:
                def make_account_action(addr: str):
                    return lambda icon, item: self._on_switch_account(addr)

                account_sub_items.append(
                    MenuItem(
                        email,
                        make_account_action(email),
                        checked=lambda item, active=is_act: active,
                        radio=True,
                    )
                )
        else:
            account_sub_items.append(
                MenuItem("No credentialed accounts found", action=None, enabled=False)
            )

        dev_tools_items.append(
            MenuItem("Switch Account", Menu(*account_sub_items))
        )

        # 7e. Billing Snapshot
        billing_text = f"Billing: {self.status.billing_info}"
        dev_tools_items.append(
            MenuItem(billing_text, self._on_open_billing)
        )

        # 7f. Session Policy Submenu
        dev_tools_items.append(
            MenuItem("Session Policy", Menu(*self._build_session_policy_items()))
        )

        items.append(
            MenuItem("Developer & Agent Tools", Menu(*dev_tools_items))
        )

        # 8. Preferences: every toggle, with native checkmarks.
        items.append(
            MenuItem("Preferences", Menu(*self._build_preferences_items()))
        )

        items.append(Menu.SEPARATOR)

        # 9. Refresh Status
        refresh_label = "Refresh Status (Checking...)" if self._is_checking else "Refresh Status"
        items.append(
            MenuItem(refresh_label, self._on_refresh_clicked, enabled=not self._is_checking)
        )

        # 10. Quit
        items.append(
            MenuItem("Quit GSPOT", self._on_quit)
        )

        return Menu(*items)

    def _build_project_items(self) -> list:
        """
        The Switch Project submenu: the active project, then the ones used most
        recently, then the account's newest projects.

        The first group is what you actually switch between; the listing alone
        is ordered by creation date, so a project you use daily but created
        long ago would otherwise be missing or buried.
        """
        status = self.status
        names = {pid: name for pid, name in status.recent_projects}
        active = status.valid_project_id

        pinned: List[str] = [active] if active else []
        for pid in self.settings.recent_projects_mru:
            if pid not in pinned:
                pinned.append(pid)
        listed = [pid for pid, _ in status.recent_projects if pid not in pinned]

        def make_item(pid: str) -> MenuItem:
            label = pid
            name = names.get(pid)
            if name and name != pid:
                label += f" ({name[:16]})"
            return MenuItem(
                label,
                lambda icon, item: self._on_switch_project(pid),
                checked=lambda item: pid == active,
                radio=True,
            )

        items = [make_item(pid) for pid in pinned]
        if pinned and listed:
            items.append(Menu.SEPARATOR)
        items += [make_item(pid) for pid in listed]

        if not items:
            items.append(MenuItem("No recent projects found", action=None, enabled=False))
        return items

    def _build_preferences_items(self) -> list:
        """The Preferences submenu. Toggles carry native checkmarks."""
        settings = self.settings
        items = [
            MenuItem(
                "Launch at Login",
                self._on_toggle_launch_at_login,
                checked=lambda item: self._launch_at_login,
                enabled=autostart.is_supported(),
            ),
        ]
        if sys.platform == "darwin":
            items.append(
                MenuItem(
                    "Show Time Left in Menu Bar",
                    self._on_toggle_countdown,
                    checked=lambda item: settings.show_menubar_countdown,
                )
            )
        items += [
            Menu.SEPARATOR,
            MenuItem("Check Interval", Menu(*self._build_check_interval_items())),
            MenuItem(
                "Auto-Renew Tokens",
                self._on_toggle_auto_renew,
                checked=lambda item: settings.auto_renew_enabled,
            ),
            MenuItem(
                "Auto-Renew Threshold",
                Menu(*self._build_threshold_items()),
                enabled=settings.auto_renew_enabled,
            ),
            MenuItem(
                "Notify on Auto-Renew",
                self._on_toggle_notify_on_auto_renew,
                checked=lambda item: settings.notify_on_auto_renew,
                enabled=settings.auto_renew_enabled,
            ),
            Menu.SEPARATOR,
            MenuItem(
                "Desktop Notifications",
                self._on_toggle_notifications,
                checked=lambda item: settings.notifications_enabled,
            ),
            MenuItem(
                "Popup on Auth Loss",
                self._on_toggle_popup_alerts,
                checked=lambda item: settings.popup_alerts_enabled,
            ),
            MenuItem("Test Auth Loss Popup Now", self._on_test_popup),
            Menu.SEPARATOR,
            MenuItem(
                "Auto-Sync ADC Quota on Project Switch",
                self._on_toggle_auto_sync_quota,
                checked=lambda item: settings.auto_sync_adc_quota_project,
            ),
        ]
        return items

    def _build_check_interval_items(self) -> list:
        """Check Interval presets; a value set some other way shows as Custom."""
        current = self.check_interval

        def make_item(seconds: int) -> MenuItem:
            return MenuItem(
                f"Every {_format_interval(seconds)}",
                lambda icon, item: self._set_check_interval(seconds),
                checked=lambda item: self.check_interval == seconds,
                radio=True,
            )

        items = [make_item(seconds) for seconds in CHECK_INTERVAL_PRESETS_SECONDS]
        if current not in CHECK_INTERVAL_PRESETS_SECONDS:
            items.append(
                MenuItem(
                    f"Custom: every {_format_interval(current)}",
                    action=None,
                    enabled=False,
                    checked=lambda item: True,
                    radio=True,
                )
            )
        return items

    def _build_threshold_items(self) -> list:
        """Auto-Renew Threshold presets; a hand-edited value shows as Custom."""
        current = self.settings.auto_renew_threshold_minutes

        def make_item(minutes: int) -> MenuItem:
            return MenuItem(
                f"When {minutes} minutes remain",
                lambda icon, item: self._set_auto_renew_threshold(minutes),
                checked=lambda item: self.settings.auto_renew_threshold_minutes == minutes,
                radio=True,
            )

        items = [make_item(minutes) for minutes in AUTO_RENEW_THRESHOLD_PRESETS_MINUTES]
        if current not in AUTO_RENEW_THRESHOLD_PRESETS_MINUTES:
            items.append(
                MenuItem(
                    f"Custom: when {current} minutes remain",
                    action=None,
                    enabled=False,
                    checked=lambda item: True,
                    radio=True,
                )
            )
        return items

    def _build_quota_sync_item(self) -> MenuItem:
        """
        The "Sync ADC Quota Project" action, labelled with the current state.

        Disabled when there is no project to sync to, no ADC file, or the ADC
        is a service account key (set-quota-project only edits user ADC).
        """
        status = self.status
        label = "Sync ADC Quota Project to Active Project"
        if status.adc_quota_drift:
            label += f" (currently {status.adc_quota_project})"
        elif status.adc_quota_project and status.adc_quota_project == status.valid_project_id:
            label += " (in sync)"
        elif status.adc_file_exists and not status.adc_quota_project:
            label += " (not set)"

        enabled = (
            status.valid_project_id is not None
            and status.adc_file_exists
            and status.adc_credential_type != "service_account"
        )
        return MenuItem(label, self._on_sync_adc_quota_project, enabled=enabled)

    def _build_quick_links_items(self) -> list:
        """Constructs items for the GCP Quick Links submenu."""
        items = []
        project_id = self.status.valid_project_id

        # 1. Pinned Favorites
        active_keys = [k for k in self.settings.quick_links if k in GCP_QUICK_LINKS]
        if active_keys:
            for key in active_keys:
                title, url_template = GCP_QUICK_LINKS[key]
                target_url = (
                    url_template.format(project_id=project_id)
                    if project_id
                    else url_template.split("?")[0]
                )

                def make_open_action(url: str):
                    return lambda icon, item: webbrowser.open(url)

                items.append(
                    MenuItem(f"↗ {title}", make_open_action(target_url))
                )
        else:
            items.append(
                MenuItem("No quick links selected", action=None, enabled=False)
            )

        items.append(Menu.SEPARATOR)

        # 2. Customize Quick Links Submenu
        customize_items = []
        for key, (title, _) in GCP_QUICK_LINKS.items():
            def make_toggle_item(k: str, text: str) -> MenuItem:
                return MenuItem(
                    text,
                    lambda icon, item: self._on_toggle_quick_link(k),
                    checked=lambda item: k in self.settings.quick_links,
                )

            customize_items.append(make_toggle_item(key, title))

        customize_items.append(Menu.SEPARATOR)
        customize_items.append(
            MenuItem("Reset to Defaults", self._on_reset_quick_links)
        )

        items.append(
            MenuItem("⚙ Customize Quick Links", Menu(*customize_items))
        )

        return items

    def _on_toggle_quick_link(self, key: str) -> None:
        """Toggles a quick link on or off and persists preference."""
        with self._lock:
            if key in self.settings.quick_links:
                self.settings.quick_links.remove(key)
            else:
                self.settings.quick_links.append(key)
            self.settings.save()
        self._update_ui()

    def _on_reset_quick_links(self, icon=None, item=None) -> None:
        """Resets quick links to default favorites."""
        with self._lock:
            self.settings.quick_links = list(DEFAULT_QUICK_LINKS)
            self.settings.save()
        self._update_ui()

    def _build_session_policy_items(self):
        """
        Builds the Session Policy submenu.

        Token lifetime is not a local setting. Session length for Google Cloud -
        which covers the gcloud CLI and ADC, not just the web console - is a
        Google Workspace admin policy, configurable between 1 and 24 hours by
        someone with the Security Settings privilege. G-Spot can't change it, so
        it points you at the page that can, and explains itself when it can't.
        """
        items = []
        domain = self.status.account_domain

        if self.status.is_personal_account:
            items.append(
                MenuItem(
                    "Personal account - no session policy",
                    action=None,
                    enabled=False,
                )
            )
        elif domain is None:
            items.append(
                MenuItem("Sign in to check session policy", action=None, enabled=False)
            )
        else:
            items.append(
                MenuItem(
                    f"Open Session Length Settings ({domain})",
                    self._on_open_session_settings,
                )
            )
            items.append(
                MenuItem(
                    "Open Cloud Org Session Controls",
                    self._on_open_org_session_controls,
                )
            )
            items.append(
                MenuItem("(both require admin privileges)", action=None, enabled=False)
            )

        items.append(Menu.SEPARATOR)
        items.append(
            MenuItem("Why do my credentials expire?", self._on_open_session_docs)
        )
        return items

    def _menu_signature(self) -> tuple:
        """
        Everything the menu actually displays, as a comparable tuple.

        Reassigning icon.menu rebuilds every closure, and on macOS that can
        dismiss a menu the user currently has open, so the menu is only rebuilt
        when one of these values has really changed.
        """
        s = self.status
        return (
            s.active_project,
            s.auth_label,
            s.active_account,
            s.expiry_label,
            s.user_auth_valid,
            s.adc_auth_valid,
            s.billing_info,
            tuple(s.recent_projects),
            tuple(s.configurations),
            tuple(s.accounts),
            s.account_domain,
            s.is_personal_account,
            self.settings.auto_renew_enabled,
            self.settings.notifications_enabled,
            self.settings.popup_alerts_enabled,
            tuple(self.settings.quick_links),
            s.adc_quota_project,
            s.adc_credential_type,
            s.adc_file_exists,
            self.settings.auto_sync_adc_quota_project,
            self.settings.show_menubar_countdown,
            self.settings.notify_on_auto_renew,
            self.settings.auto_renew_threshold_minutes,
            tuple(self.settings.recent_projects_mru),
            self.check_interval,
            self._launch_at_login,
            self._is_checking,
        )

    def _update_ui(self) -> None:
        """
        Refreshes the tray icon, tooltip, and menu from the current status.

        Safe to call from any thread. On macOS a call from a background thread
        only schedules the refresh on the main thread (see _call_on_main_thread)
        and returns at once; several requests made before it runs collapse into
        one pass that reads whatever the status is by then.
        """
        if sys.platform == "darwin" and not _is_main_thread():
            with self._ui_pending_lock:
                if self._ui_update_pending:
                    return
                self._ui_update_pending = True
            _call_on_main_thread(self._apply_ui)
            return

        self._apply_ui()

    def _apply_ui(self) -> None:
        """Pushes the current status into pystray. Runs on the main thread on macOS."""
        # Clear the flag before reading status, so a change that lands while
        # this pass runs schedules a fresh one instead of being dropped.
        with self._ui_pending_lock:
            self._ui_update_pending = False

        with self._lock:
            try:
                state = self.status.state
                if state != self._shown_state:
                    self.icon.icon = get_tray_icon(state)
                    self._shown_state = state

                tooltip = self.status.tooltip
                if tooltip != self._shown_tooltip:
                    self.icon.title = tooltip
                    self._shown_tooltip = tooltip

                signature = self._menu_signature()
                if signature != self._last_menu_signature:
                    self.icon.menu = self._build_menu()
                    self._last_menu_signature = signature

                if sys.platform == "darwin":
                    countdown = (
                        self.status.menubar_countdown()
                        if self.settings.show_menubar_countdown
                        else ""
                    )
                    if countdown != self._shown_countdown:
                        self._set_menubar_title(countdown)
                        self._shown_countdown = countdown
            except Exception as e:
                logger.warning("Error updating tray UI: %s", str(e))

    def _set_menubar_title(self, text: str) -> None:
        """
        Puts text beside the macOS menu bar icon ("" for the icon alone).

        pystray has no API for this, so it goes through the NSStatusItem it
        owns. Main thread only, like every other status item change: callers
        reach it through _apply_ui.
        """
        status_item = getattr(self.icon, "_status_item", None)
        button = status_item.button() if status_item is not None else None
        if button is None:
            return
        button.setTitle_(text)
        button.setImagePosition_(_NS_IMAGE_LEFT if text else _NS_IMAGE_ONLY)

    def _run_check(
        self,
        force_slow_refresh: bool = False,
        show_progress: bool = False,
        allow_auto_renew: bool = True,
    ) -> None:
        """
        Executes full status check and notifies on degradation.

        force_slow_refresh bypasses the project/config/billing cache; it is set
        for user-triggered refreshes, where waiting up to half an hour for a
        just-switched project to show up would be wrong.

        show_progress flips the "Refresh Status (Checking...)" label. Only
        user-triggered checks do that: the flag is part of the menu signature,
        so flipping it on every background poll rebuilt the menu twice per
        poll - dismissing it if the user happened to have it open.
        """
        with self._check_lock:
            self._run_check_locked(force_slow_refresh, show_progress, allow_auto_renew)

    def _run_check_locked(
        self,
        force_slow_refresh: bool,
        show_progress: bool,
        allow_auto_renew: bool,
    ) -> None:
        if show_progress:
            with self._lock:
                self._is_checking = True
                self._update_ui()

        try:
            new_status = fetch_full_status(force_slow_refresh=force_slow_refresh)
            if self._timed_out_after_green(new_status):
                logger.info(
                    "An auth check timed out (status would be %s); re-checking in %ss "
                    "before believing it.",
                    new_status.state.value, AUTH_TIMEOUT_RETRY_DELAY_SECONDS,
                )
                if not self._stop_event.wait(AUTH_TIMEOUT_RETRY_DELAY_SECONDS):
                    new_status = fetch_full_status(force_slow_refresh=False)
            with self._lock:
                notifications_enabled = self.settings.notifications_enabled
                popup_enabled = self.settings.popup_alerts_enabled
            self.notifier.notifications_enabled = notifications_enabled
            self.notifier.popup_enabled = popup_enabled
            self.notifier.handle_state_transition(
                new_status.state,
                self.previous_state,
                on_reauth_confirm=self._trigger_reauth,
            )
            self.previous_state = new_status.state

            with self._lock:
                self.status = new_status
                self._is_checking = False
                # Also catches projects switched outside G-Spot, so the
                # menu's "recent" group is what you actually use.
                self._remember_project(new_status.valid_project_id)
                if self._is_healthy(new_status):
                    self._renewal_alerts_sent.clear()
                self._update_ui()

            if allow_auto_renew:
                self._maybe_auto_renew()

        except Exception as e:
            logger.error("Error during background health check: %s", str(e))
            with self._lock:
                self._is_checking = False
                self.status.state = AuthState.RED
                self.status.error_message = str(e)
                self._update_ui()

    def _timed_out_after_green(self, status: GSpotStatus) -> bool:
        """True when a green status just degraded only because gcloud timed out."""
        return (
            status.auth_check_timed_out
            and status.state in (AuthState.YELLOW, AuthState.RED)
            and self.previous_state == AuthState.GREEN
        )

    def _is_healthy(self, status: GSpotStatus) -> bool:
        """Green with more time left than the auto-renew threshold."""
        return (
            status.state == AuthState.GREEN
            and status.token_expiry_minutes is not None
            and status.token_expiry_minutes > self.settings.auto_renew_threshold_minutes
        )

    def _alert_renewal_problem(self, kind: str, title: str, message: str) -> None:
        """Notifies about a renewal problem once per session, then only logs it."""
        with self._lock:
            already_sent = kind in self._renewal_alerts_sent
            self._renewal_alerts_sent.add(kind)
        if already_sent:
            logger.info("%s (already notified for this session; not repeating the banner)", title)
            return
        self.notifier.send_notification(title, message)

    def _maybe_auto_renew(self) -> None:
        """
        Refreshes credentials when the token is close to expiring.

        This performs an actual non-interactive refresh rather than announcing
        one. If the refresh doesn't extend the token, the underlying session has
        expired and only an interactive login will help - so say that plainly
        instead of reporting success.
        """
        # The worker swaps self.status wholesale, so take one consistent reading.
        with self._lock:
            enabled = self.settings.auto_renew_enabled
            threshold = self.settings.auto_renew_threshold_minutes
            notify_success = self.settings.notify_on_auto_renew
            remaining = self.status.token_expiry_minutes
            state = self.status.state

        if not enabled:
            return
        if remaining is None or remaining > threshold:
            return
        if state not in (AuthState.GREEN, AuthState.YELLOW):
            return

        logger.info("Token expiring soon (~%dm). Attempting renewal...", remaining)
        # Ask for a little more than the threshold: the expiry is floored to
        # whole minutes, so "10m" can be 10m25s, and asking gcloud for 10m
        # would refresh nothing and read as a failed renewal.
        result = renew_credentials(threshold_minutes=threshold + AUTO_RENEW_BUFFER_MINUTES)

        if not result.user_renewed:
            self._alert_renewal_problem(
                "user",
                "G-Spot: Renewal Failed",
                "Your session has likely expired. Use Connect All to sign in again.",
            )
            return

        with self._lock:
            self.status.token_expiry_minutes = result.minutes_after
            self.status.last_checked = datetime.now()
            self._update_ui()

        if result.renewed:
            with self._lock:
                self._renewal_alerts_sent.clear()
            if notify_success:
                self.notifier.send_notification(
                    "G-Spot: Token Renewed",
                    f"Credentials refreshed automatically (~{result.minutes_after}m remaining).",
                )
            else:
                logger.info(
                    "Token renewed (~%sm remaining); no banner (Notify on Auto-Renew is off).",
                    result.minutes_after,
                )
        else:
            with self._lock:
                self._renewal_alerts_sent.discard("user")
            self._alert_renewal_problem(
                "adc",
                "G-Spot: ADC Not Renewed",
                f"User credentials refreshed (~{result.minutes_after}m), but "
                "Application Default Credentials could not be. Use Connect All.",
            )

        # Re-read everything so the icon reflects what the refresh changed
        # (ADC validity, state). Auto-renew is off for this pass so a token
        # that is somehow still short can't loop back into another renewal.
        self._run_check(allow_auto_renew=False)

    def _wait_for_next_poll(self) -> Tuple[bool, bool]:
        """
        Waits until the next poll is due. Returns (signaled, woke_from_suspend).

        The wait is sliced rather than one long timeout because a laptop that
        sleeps mid-wait resumes with the monotonic timer still counting down,
        so a single wait would keep showing hours-old state for the remainder
        of the interval. Comparing wall clock against each slice spots the jump
        within one slice of waking.
        """
        started = time.monotonic()

        while not self._stop_event.is_set():
            # Re-read every slice, so picking a new interval from the menu
            # applies to the wait already under way.
            remaining = started + self.check_interval - time.monotonic()
            if remaining <= 0:
                return False, False

            slice_seconds = min(WAKE_DETECT_SLICE_SECONDS, remaining)
            before = time.time()
            signaled = self._refresh_event.wait(timeout=slice_seconds)

            if signaled or self._stop_event.is_set():
                return signaled, False

            drift = (time.time() - before) - slice_seconds
            if drift > WAKE_JUMP_TOLERANCE_SECONDS:
                logger.info(
                    "Wall clock jumped ~%ds during a %ds wait; treating as "
                    "resume from suspend and re-checking in %ss.",
                    int(drift), int(slice_seconds), WAKE_SETTLE_SECONDS,
                )
                # Let Wi-Fi and DNS come back first: checking the instant the
                # lid opens timed gcloud out into a false "auth expired" alert.
                # A refresh click or Quit cuts the pause short.
                signaled = self._refresh_event.wait(timeout=WAKE_SETTLE_SECONDS)
                return signaled, True

        return False, False

    def _worker_loop(self) -> None:
        """Background daemon polling loop."""
        # Initial check immediately on startup
        self._run_check(force_slow_refresh=True)

        while not self._stop_event.is_set():
            signaled, woke = self._wait_for_next_poll()
            if self._stop_event.is_set():
                break

            if signaled:
                self._refresh_event.clear()

            # A user-triggered refresh should not serve cached project/billing,
            # and neither should the first check after a resume. Only the
            # user-triggered one shows "Checking..." in the menu.
            self._run_check(force_slow_refresh=signaled or woke, show_progress=signaled)

    def _on_connect_all(self, icon, item) -> None:
        """Menu action: interactive User + ADC login, then watch for it to land."""
        self._trigger_reauth()

    def _on_switch_project(self, project_id: str) -> None:
        """Switches active gcloud project asynchronously."""
        def task():
            success, msg = set_active_project(project_id)
            logger.info("Set project: %s (Success=%s)", msg, success)
            if success:
                self._remember_project(project_id)
            with self._lock:
                auto_sync = self.settings.auto_sync_adc_quota_project
            if success and auto_sync:
                synced, sync_msg = set_adc_quota_project(project_id)
                logger.info("Auto-sync ADC quota project: %s (Success=%s)", sync_msg, synced)
                detail = (
                    "ADC quota project synced too."
                    if synced else f"ADC quota sync failed: {_short_error(sync_msg)}"
                )
                self.notifier.send_notification(
                    "G-Spot: Project Switched",
                    f"Active project set to: {project_id}. {detail}",
                )
            elif success:
                self.notifier.send_notification(
                    "G-Spot: Project Switched",
                    f"Active project set to: {project_id}"
                )
            else:
                self.notifier.send_notification(
                    "G-Spot: Project Switch Failed",
                    f"Could not switch to {project_id}: {_short_error(msg)}",
                )
            self.trigger_refresh()

        threading.Thread(target=task, daemon=True).start()

    def _on_switch_config(self, config_name: str) -> None:
        """Switches active gcloud configuration asynchronously."""
        def task():
            success, msg = activate_configuration(config_name)
            logger.info("Set configuration: %s (Success=%s)", msg, success)
            if success:
                self.notifier.send_notification(
                    "G-Spot: SDK Profile Switched",
                    f"Active profile set to: {config_name}"
                )
            else:
                self.notifier.send_notification(
                    "G-Spot: Profile Switch Failed",
                    f"Could not activate {config_name}: {_short_error(msg)}",
                )
            self.trigger_refresh()

        threading.Thread(target=task, daemon=True).start()

    def _on_switch_account(self, account: str) -> None:
        """Switches the active gcloud account asynchronously."""
        def task():
            success, msg = set_active_account(account)
            logger.info("Set account: %s (Success=%s)", msg, success)
            if success:
                self.notifier.send_notification(
                    "G-Spot: Account Switched",
                    f"Active account set to: {account}"
                )
            else:
                self.notifier.send_notification(
                    "G-Spot: Account Switch Failed",
                    f"Could not switch to {account}: {_short_error(msg)}",
                )
            self.trigger_refresh()

        threading.Thread(target=task, daemon=True).start()

    def _on_sync_adc_quota_project(self, icon=None, item=None) -> None:
        """Points ADC's quota project at the active project, in the background."""
        with self._lock:
            project = self.status.valid_project_id
        if not project:
            self.notifier.send_notification(
                "G-Spot: No Active Project",
                "Pick a project first; ADC's quota project is synced to the active one.",
            )
            return

        def task():
            success, msg = set_adc_quota_project(project)
            logger.info("Sync ADC quota project: %s (Success=%s)", msg, success)
            if success:
                self.notifier.send_notification(
                    "G-Spot: ADC Quota Project Synced",
                    f"ADC calls now bill and quota-check against {project}.",
                )
            else:
                self.notifier.send_notification(
                    "G-Spot: ADC Quota Sync Failed",
                    f"Could not set the ADC quota project to {project}: {_short_error(msg)}",
                )
            self.trigger_refresh()

        threading.Thread(target=task, daemon=True).start()

    def _on_toggle_auto_sync_quota(self, icon, item) -> None:
        """Toggles syncing ADC's quota project on every Switch Project."""
        with self._lock:
            self.settings.auto_sync_adc_quota_project = not self.settings.auto_sync_adc_quota_project
            enabled = self.settings.auto_sync_adc_quota_project
            saved = self.settings.save()
        status_str = "Enabled" if enabled else "Disabled"
        suffix = "" if saved else " (could not save preference)"
        self.notifier.send_notification(
            "G-Spot: ADC Quota Auto-Sync Updated",
            f"Syncing the ADC quota project on project switch is now {status_str}.{suffix}",
        )
        self._update_ui()

    def _remember_project(self, project_id: Optional[str]) -> None:
        """Moves project_id to the top of the recent list, saving only on change."""
        with self._lock:
            if self.settings.remember_project(project_id):
                self.settings.save()

    @staticmethod
    def _read_launch_at_login() -> bool:
        try:
            return autostart.is_enabled()
        except Exception as e:
            logger.debug("Could not read launch-at-login state: %s", e)
            return False

    def _on_toggle_launch_at_login(self, icon=None, item=None) -> None:
        """Adds or removes G-Spot's login item, then reports what really happened."""
        want = not self._launch_at_login
        ok, message = autostart.enable() if want else autostart.disable()
        actual = self._read_launch_at_login()
        with self._lock:
            self._launch_at_login = actual

        if ok and actual == want:
            title = "G-Spot: Launch at Login On" if want else "G-Spot: Launch at Login Off"
        else:
            title = "G-Spot: Launch at Login Not Changed"
        self.notifier.send_notification(title, message, force=not ok)
        self._update_ui()

    def _on_toggle_notify_on_auto_renew(self, icon=None, item=None) -> None:
        """Toggles the banner on routine successful renewals (failures always notify)."""
        with self._lock:
            self.settings.notify_on_auto_renew = not self.settings.notify_on_auto_renew
            saved = self.settings.save()
        if not saved:
            self.notifier.send_notification(
                "G-Spot: Preference Not Saved",
                "Notify on Auto-Renew changed for now, but could not be saved.",
            )
        self._update_ui()

    def _run_in_background(self, fn: Callable[[], None], name: str) -> None:
        """
        Runs fn on a daemon thread. Menu callbacks use it for anything that
        spawns a process (pbcopy, gcloud), so the Cocoa run loop never waits.
        """
        threading.Thread(target=fn, daemon=True, name=name).start()

    def _on_toggle_countdown(self, icon=None, item=None) -> None:
        """Toggles the time-left text beside the macOS menu bar icon."""
        with self._lock:
            self.settings.show_menubar_countdown = not self.settings.show_menubar_countdown
            saved = self.settings.save()
        if not saved:
            self.notifier.send_notification(
                "G-Spot: Preference Not Saved",
                "The menu bar countdown changed for now, but could not be saved.",
            )
        self._update_ui()

    def _set_check_interval(self, seconds: int) -> None:
        """Applies a Check Interval choice now (the current wait included) and saves it."""
        with self._lock:
            self.settings.check_interval_seconds = seconds
            saved = self.settings.save()
            self.check_interval = self.settings.check_interval_seconds
        logger.info("Check interval set to %ss", self.check_interval)
        if not saved:
            self.notifier.send_notification(
                "G-Spot: Preference Not Saved",
                f"Checking every {_format_interval(self.check_interval)} until G-Spot restarts; "
                "the choice could not be saved.",
            )
        self._update_ui()

    def _set_auto_renew_threshold(self, minutes: int) -> None:
        """
        Applies an Auto-Renew Threshold choice and saves it.

        The current token is re-evaluated straight away, so raising the
        threshold above the time left renews now rather than at the next poll.
        """
        with self._lock:
            self.settings.auto_renew_threshold_minutes = minutes
            saved = self.settings.save()
        if not saved:
            self.notifier.send_notification(
                "G-Spot: Preference Not Saved",
                f"Renewing at {minutes} minutes until G-Spot restarts; the choice could not be saved.",
            )
        self._update_ui()

        def evaluate() -> None:
            with self._check_lock:
                self._maybe_auto_renew()

        threading.Thread(target=evaluate, daemon=True, name="gspot-renew-threshold").start()

    def _countdown_loop(self) -> None:
        """Redraws the menu bar countdown between polls, while it is switched on."""
        while not self._stop_event.wait(COUNTDOWN_TICK_SECONDS):
            with self._lock:
                enabled = self.settings.show_menubar_countdown
            if enabled:
                self._update_ui()

    def _on_copy_agent_env(self, icon, item) -> None:
        """Copies the agent env vars, in this OS's shell syntax, to the clipboard."""
        with self._lock:
            project = self.status.active_project
            adc_path = self.status.adc_file_path

        def task() -> None:
            shell = default_export_shell()
            env_text = generate_agent_env_export(project, adc_path, shell=shell)
            if copy_to_clipboard(env_text):
                syntax = "PowerShell" if shell == "powershell" else "Shell"
                self.notifier.send_notification(
                    "G-Spot: Agent Env Copied",
                    f"{syntax} env vars for project '{project}' copied to clipboard."
                )
            else:
                self.notifier.send_notification(
                    "G-Spot: Clipboard Error",
                    "Could not access system clipboard."
                )

        self._run_in_background(task, "gspot-copy-env")

    def _on_run_health_doctor(self, icon, item) -> None:
        """
        Runs the ADC diagnostic and puts the full report on the clipboard.

        The report has nine fields; a desktop notification truncates and then
        auto-dismisses it, which made the most useful output in the app the
        hardest to actually read. The toast now confirms, the clipboard carries.
        """
        with self._lock:
            status = self.status
        self._run_in_background(lambda: self._health_doctor_report(status), "gspot-doctor")

    def _health_doctor_report(self, status: GSpotStatus) -> None:
        """Builds the doctor report, copies it, and confirms with a banner."""
        doctor_res = run_agent_health_doctor(status)

        label_width = max(len(k) for k in doctor_res)
        lines = [f"G-Spot Agent Health Doctor - {datetime.now():%Y-%m-%d %H:%M:%S}", ""]
        lines += [
            f"{key.replace('_', ' ').title():<{label_width + 2}} {value}"
            for key, value in doctor_res.items()
        ]
        report = "\n".join(lines)
        logger.info("Health doctor report:\n%s", report)

        quota_warning = (
            "ADC quota project does not match the active project!\n"
            if status.adc_quota_drift else ""
        )
        if copy_to_clipboard(report):
            message = (
                f"ADC: {doctor_res['adc_auth']} ({doctor_res['token_expiry']})\n"
                f"{quota_warning}"
                "Full report copied to clipboard."
            )
        else:
            message = (
                f"ADC: {doctor_res['adc_auth']} ({doctor_res['token_expiry']})\n"
                f"Env: {doctor_res['env_conflicts']}"
            )
        self.notifier.send_notification("G-Spot: Agent Health Doctor", message, timeout=12)

    def _on_toggle_auto_renew(self, icon, item) -> None:
        """Toggles proactive auto-renew and persists the choice."""
        with self._lock:
            self.settings.auto_renew_enabled = not self.settings.auto_renew_enabled
            enabled = self.settings.auto_renew_enabled
            saved = self.settings.save()
        status_str = "Enabled" if enabled else "Disabled"
        suffix = "" if saved else " (could not save preference)"
        self.notifier.send_notification(
            "G-Spot: Auto-Renew Updated",
            f"Proactive token auto-renew is now {status_str}.{suffix}"
        )
        self._update_ui()

    def _on_toggle_notifications(self, icon, item) -> None:
        """Toggles desktop notification banners and persists the choice."""
        with self._lock:
            self.settings.notifications_enabled = not self.settings.notifications_enabled
            enabled = self.settings.notifications_enabled
            self.notifier.notifications_enabled = enabled
            saved = self.settings.save()
        status_str = "Enabled" if enabled else "Disabled"
        suffix = "" if saved else " (could not save preference)"
        self.notifier.send_notification(
            "G-Spot: Notifications Updated",
            f"Desktop notification banners are now {status_str}.{suffix}",
            force=True,
        )
        self._update_ui()

    def _on_toggle_popup_alerts(self, icon, item) -> None:
        """Toggles modal popup alerts on auth loss and persists the choice."""
        with self._lock:
            self.settings.popup_alerts_enabled = not self.settings.popup_alerts_enabled
            enabled = self.settings.popup_alerts_enabled
            self.notifier.popup_enabled = enabled
            saved = self.settings.save()
        status_str = "Enabled" if enabled else "Disabled"
        suffix = "" if saved else " (could not save preference)"
        self.notifier.send_notification(
            "G-Spot: Popup Alerts Updated",
            f"Interactive popup alerts on auth loss are now {status_str}.{suffix}",
            force=True,
        )
        self._update_ui()

    def _on_test_popup(self, icon, item) -> None:
        """Triggers a test popup modal alert for demonstration and verification."""
        self.notifier.show_popup_dialog(
            title="G-Spot: Test Authentication Alert",
            message="This is a test of the G-Spot interactive popup alert.\n\nClicking 'Re-Authenticate Now' will open your terminal to connect User + ADC credentials.",
            confirm_label="Re-Authenticate Now",
            cancel_label="Dismiss",
            on_confirm=self._trigger_reauth,
        )

    def _trigger_reauth(self) -> None:
        """
        Opens the sign-in terminal, then burst-polls until the status is green.

        Shared by Connect All and every popup's confirm button. Clicking again
        cancels the previous burst, so two sign-in attempts never poll twice.
        """
        cancel = threading.Event()
        with self._lock:
            previous = self._reauth_cancel
            self._reauth_cancel = cancel
        if previous is not None:
            previous.set()

        def task():
            launch_auth_terminal()
            self._burst_poll_until_green(cancel)

        threading.Thread(target=task, daemon=True, name="gspot-reauth").start()

    def _burst_poll_until_green(self, cancel: threading.Event) -> bool:
        """
        Re-checks every REAUTH_BURST_INTERVAL_SECONDS until the status turns
        green, the burst is cancelled, the app quits, or
        REAUTH_BURST_TIMEOUT_SECONDS pass. Returns True if it reached green.

        A browser SSO + ADC login takes anywhere from seconds to a couple of
        minutes, and one fixed re-check a few seconds in nearly always missed
        it, leaving the icon red until the next scheduled poll.
        """
        deadline = time.monotonic() + REAUTH_BURST_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if cancel.wait(REAUTH_BURST_INTERVAL_SECONDS) or self._stop_event.is_set():
                return False
            self._run_check()
            with self._lock:
                if self.status.state == AuthState.GREEN:
                    logger.info("Sign-in detected; stopping post-login polling.")
                    return True
        logger.info(
            "Status not green %ds after opening the sign-in terminal; "
            "back to the normal poll interval.",
            REAUTH_BURST_TIMEOUT_SECONDS,
        )
        return False

    def _on_open_console(self, icon, item) -> None:
        """Opens GCP Console in default web browser."""
        pid = self.status.valid_project_id
        if not pid:
            url = "https://console.cloud.google.com/"
        else:
            url = GCP_CONSOLE_URL.format(project_id=pid)
        webbrowser.open(url)

    def _on_open_billing(self, icon, item) -> None:
        """Opens GCP Billing Console in default web browser."""
        pid = self.status.valid_project_id
        if not pid:
            url = "https://console.cloud.google.com/billing"
        else:
            url = GCP_BILLING_URL.format(project_id=pid)
        webbrowser.open(url)

    def _on_open_session_settings(self, icon, item) -> None:
        """Opens the Workspace admin page that controls Google Cloud session length."""
        webbrowser.open(WORKSPACE_SESSION_CONTROL_URL)

    def _on_open_org_session_controls(self, icon, item) -> None:
        """Opens Access Context Manager, the Cloud-org-scoped equivalent."""
        webbrowser.open(ACCESS_CONTEXT_MANAGER_SESSION_URL)

    def _on_open_session_docs(self, icon, item) -> None:
        """Opens Google's explanation of why gcloud and ADC credentials expire."""
        webbrowser.open(SESSION_REAUTH_DOCS_URL)

    def _on_refresh_clicked(self, icon, item) -> None:
        """Triggers an immediate background health check."""
        self.trigger_refresh()

    def trigger_refresh(self) -> None:
        """Signals the background worker to execute a check immediately."""
        self._refresh_event.set()

    def _on_quit(self, icon, item) -> None:
        """Menu action: stops the tray; the process then exits 0."""
        logger.info("Quitting G-Spot (from the menu)...")
        self._shutdown()

    def stop_for_signal(self, signum: int) -> None:
        """
        Stops the tray after SIGTERM/SIGHUP. Safe to call from any thread.

        The CLI then exits non-zero, so a launchd job with KeepAlive
        SuccessfulExit=false restarts G-Spot, while Quit (exit 0) stays quit.
        """
        self.exit_signal = signum
        self._shutdown()

    def _shutdown(self) -> None:
        """Stops polling and any post-login burst, ends the activity, stops the tray."""
        self._stop_event.set()
        self._refresh_event.set()
        with self._lock:
            burst = self._reauth_cancel
        if burst is not None:
            burst.set()
        self._end_macos_activity()
        _call_on_main_thread(self.icon.stop)

    def _configure_macos_lifecycle(self) -> None:
        """
        Keeps macOS from quietly ending or freezing the tray. Main thread, once.

        A menu bar app has no windows, which is exactly what automatic
        termination looks for, and App Nap can freeze the poller for minutes.
        This opts out of automatic and sudden termination, holds an activity
        assertion against App Nap that still lets the Mac idle-sleep, and gives
        the status item an autosave name so a Cmd-dragged position persists.
        Each step is independent: one failing must not stop the tray.
        """
        if sys.platform != "darwin":
            return
        try:
            import Foundation
        except ImportError:
            logger.warning("Foundation unavailable; macOS lifecycle settings not applied.")
            return

        info = Foundation.NSProcessInfo.processInfo()
        try:
            info.disableAutomaticTermination_(MACOS_ACTIVITY_REASON)
            info.disableSuddenTermination()
        except Exception as e:
            logger.warning("Could not opt out of automatic/sudden termination: %s", e)

        options = getattr(
            Foundation,
            "NSActivityUserInitiatedAllowingIdleSystemSleep",
            _NS_ACTIVITY_USER_INITIATED_ALLOWING_IDLE_SYSTEM_SLEEP,
        )
        try:
            self._activity_token = info.beginActivityWithOptions_reason_(
                options, MACOS_ACTIVITY_REASON
            )
        except Exception as e:
            logger.warning("Could not begin the App Nap activity: %s", e)

        status_item = getattr(self.icon, "_status_item", None)
        if status_item is not None:
            try:
                status_item.setAutosaveName_(STATUS_ITEM_AUTOSAVE_NAME)
            except Exception as e:
                logger.warning("Could not set the status item autosave name: %s", e)

        logger.info(
            "macOS: automatic/sudden termination disabled; App Nap activity %s.",
            "held" if self._activity_token is not None else "NOT held",
        )

    def _end_macos_activity(self) -> None:
        token, self._activity_token = self._activity_token, None
        if token is None:
            return
        try:
            import Foundation
            Foundation.NSProcessInfo.processInfo().endActivity_(token)
        except Exception as e:
            logger.debug("Could not end the App Nap activity: %s", e)

    def _on_tray_ready(self, icon) -> None:
        """
        pystray setup callback: shows the icon, then starts polling.

        pystray calls this on its own helper thread, and its default setup sets
        icon.visible from there - which touches the status item, so on macOS
        that change is marshalled to the main thread too. The worker starts
        only after the icon exists, so its first update has something to update.
        """
        def show() -> None:
            icon.visible = True
            logger.info("Tray icon is up.")

        _call_on_main_thread(show)
        threading.Thread(target=self._worker_loop, daemon=True, name="gspot-worker").start()
        if sys.platform == "darwin":
            threading.Thread(
                target=self._countdown_loop, daemon=True, name="gspot-countdown"
            ).start()

    def run(self) -> None:
        """Runs the pystray main loop; polling starts once the tray is ready."""
        self._configure_macos_lifecycle()
        self.icon.run(setup=self._on_tray_ready)
