"""Main System Tray Application for G-Spot using Pystray."""

import logging
import threading
import time
import webbrowser
from datetime import datetime
from typing import Optional

import pystray
from pystray import Menu, MenuItem

from gspot.clipboard import copy_to_clipboard
from gspot.config import (
    AuthState,
    DEFAULT_CHECK_INTERVAL_SECONDS,
    GCP_BILLING_URL,
    GCP_CONSOLE_URL,
    GSpotStatus,
)
from gspot.gcloud import (
    activate_configuration,
    fetch_full_status,
    generate_agent_env_export,
    run_agent_health_doctor,
    set_active_project,
)
from gspot.icons import create_tray_icon
from gspot.notifications import NotificationManager
from gspot.terminal import launch_auth_terminal

logger = logging.getLogger(__name__)


class GSpotApp:
    """Orchestrates background polling, system tray icon, and user actions."""

    def __init__(self, check_interval: int = DEFAULT_CHECK_INTERVAL_SECONDS):
        self.check_interval = check_interval
        self.status = GSpotStatus()
        self.previous_state: Optional[AuthState] = None
        self.notifier = NotificationManager()
        self._stop_event = threading.Event()
        self._refresh_event = threading.Event()
        self._is_checking = False
        self._lock = threading.Lock()

        # Initialize pystray Icon with initial searching icon
        initial_icon = create_tray_icon(AuthState.SEARCHING)
        self.icon = pystray.Icon(
            name="gspot",
            icon=initial_icon,
            title=self.status.tooltip,
            menu=self._build_menu(),
        )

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
        project_sub_items = []
        if self.status.recent_projects:
            for proj_id, proj_name in self.status.recent_projects:
                is_active = (proj_id == self.status.active_project)
                prefix = "[x] " if is_active else "    "
                label = f"{prefix}{proj_id}"
                if proj_name and proj_name != proj_id:
                    label += f" ({proj_name[:16]})"

                def make_switch_action(pid: str):
                    return lambda icon, item: self._on_switch_project(pid)

                project_sub_items.append(
                    MenuItem(label, make_switch_action(proj_id))
                )
        else:
            project_sub_items.append(
                MenuItem("No recent projects found", action=None, enabled=False)
            )

        items.append(
            MenuItem("Switch Project", Menu(*project_sub_items))
        )

        # 6. Core Action: Open GCP Console
        items.append(
            MenuItem("Open GCP Console", self._on_open_console)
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

        # 7c. Switch SDK Profile / Config Submenu
        config_sub_items = []
        if self.status.configurations:
            for cfg_name, is_act in self.status.configurations:
                prefix = "[x] " if is_act else "    "
                cfg_label = f"{prefix}{cfg_name}"

                def make_config_action(cname: str):
                    return lambda icon, item: self._on_switch_config(cname)

                config_sub_items.append(
                    MenuItem(cfg_label, make_config_action(cfg_name))
                )
        else:
            config_sub_items.append(
                MenuItem("No configurations found", action=None, enabled=False)
            )

        dev_tools_items.append(
            MenuItem("Switch SDK Profile / Config", Menu(*config_sub_items))
        )

        # 7d. Billing Snapshot
        billing_text = f"Billing: {self.status.billing_info}"
        dev_tools_items.append(
            MenuItem(billing_text, self._on_open_billing)
        )

        # 7e. Auto-Renew Toggle
        auto_renew_label = "Auto-Renew Tokens: [ON]" if self.status.auto_renew_enabled else "Auto-Renew Tokens: [OFF]"
        dev_tools_items.append(
            MenuItem(auto_renew_label, self._on_toggle_auto_renew)
        )

        # 7f. Popup Alerts on Auth Loss Toggle
        popup_label = "Popup on Auth Loss: [ON]" if self.status.popup_alerts_enabled else "Popup on Auth Loss: [OFF]"
        dev_tools_items.append(
            MenuItem(popup_label, self._on_toggle_popup_alerts)
        )

        # 7g. Test Popup Alert Action
        dev_tools_items.append(
            MenuItem("Test Auth Loss Popup Now", self._on_test_popup)
        )

        items.append(
            MenuItem("Developer & Agent Tools", Menu(*dev_tools_items))
        )

        items.append(Menu.SEPARATOR)

        # 8. Refresh Status
        refresh_label = "Refresh Status (Checking...)" if self._is_checking else "Refresh Status"
        items.append(
            MenuItem(refresh_label, self._on_refresh_clicked, enabled=not self._is_checking)
        )

        # 9. Quit
        items.append(
            MenuItem("Quit G-Spot", self._on_quit)
        )

        return Menu(*items)

    def _update_ui(self) -> None:
        """Updates the system tray icon, tooltip, and menu in a thread-safe way."""
        try:
            self.icon.icon = create_tray_icon(self.status.state)
            self.icon.title = self.status.tooltip
            self.icon.menu = self._build_menu()
        except Exception as e:
            logger.warning("Error updating tray UI: %s", str(e))

    def _run_check(self) -> None:
        """Executes full status check and notifies on degradation."""
        with self._lock:
            self._is_checking = True
            self._update_ui()

        try:
            new_status = fetch_full_status()
            new_status.auto_renew_enabled = self.status.auto_renew_enabled
            new_status.popup_alerts_enabled = self.status.popup_alerts_enabled

            self.notifier.popup_enabled = self.status.popup_alerts_enabled
            self.notifier.handle_state_transition(
                new_status.state,
                self.previous_state,
                on_reauth_confirm=self._trigger_reauth,
            )
            self.previous_state = new_status.state

            with self._lock:
                self.status = new_status
                self._is_checking = False
                self._update_ui()

            # Auto-renew logic: if enabled and token expiring in <= 10 mins, silently trigger refresh
            if (
                self.status.auto_renew_enabled
                and self.status.token_expiry_minutes is not None
                and self.status.token_expiry_minutes <= 10
                and self.status.state == AuthState.GREEN
            ):
                logger.info("Token expiring soon (~%dm). Triggering proactive renewal...", self.status.token_expiry_minutes)
                self.notifier.send_notification(
                    "G-Spot: Token Expiring Soon",
                    f"GCP token has ~{self.status.token_expiry_minutes}m remaining. Auto-renewal active."
                )

        except Exception as e:
            logger.error("Error during background health check: %s", str(e))
            with self._lock:
                self._is_checking = False
                self.status.state = AuthState.RED
                self.status.error_message = str(e)
                self._update_ui()

    def _worker_loop(self) -> None:
        """Background daemon polling loop."""
        # Initial check immediately on startup
        self._run_check()

        while not self._stop_event.is_set():
            signaled = self._refresh_event.wait(timeout=self.check_interval)
            if self._stop_event.is_set():
                break

            if signaled:
                self._refresh_event.clear()

            self._run_check()

    def _on_connect_all(self, icon, item) -> None:
        """Spawns terminal for interactive auth login, then refreshes."""
        def task():
            launch_auth_terminal()
            time.sleep(3)
            self.trigger_refresh()

        threading.Thread(target=task, daemon=True).start()

    def _on_switch_project(self, project_id: str) -> None:
        """Switches active gcloud project asynchronously."""
        def task():
            success, msg = set_active_project(project_id)
            logger.info("Set project: %s (Success=%s)", msg, success)
            if success:
                self.notifier.send_notification(
                    "G-Spot: Project Switched",
                    f"Active project set to: {project_id}"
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
            self.trigger_refresh()

        threading.Thread(target=task, daemon=True).start()

    def _on_copy_agent_env(self, icon, item) -> None:
        """Generates and copies shell export environment variables to clipboard."""
        env_text = generate_agent_env_export(self.status.active_project, self.status.adc_file_path)
        success = copy_to_clipboard(env_text)
        if success:
            self.notifier.send_notification(
                "G-Spot: Agent Env Copied",
                f"Export vars for project '{self.status.active_project}' copied to clipboard."
            )
        else:
            self.notifier.send_notification(
                "G-Spot: Clipboard Error",
                "Could not access system clipboard."
            )

    def _on_run_health_doctor(self, icon, item) -> None:
        """Runs comprehensive ADC diagnostic check and displays results."""
        doctor_res = run_agent_health_doctor(self.status)
        summary = (
            f"Project: {doctor_res['active_project']}\n"
            f"Account: {doctor_res['active_account']}\n"
            f"ADC: {doctor_res['adc_auth']} ({doctor_res['token_expiry']})\n"
            f"Env: {doctor_res['env_conflicts']}"
        )
        self.notifier.send_notification("G-Spot: Agent Health Doctor", summary, timeout=12)

    def _on_toggle_auto_renew(self, icon, item) -> None:
        """Toggles the proactive auto-renew state."""
        self.status.auto_renew_enabled = not self.status.auto_renew_enabled
        status_str = "Enabled" if self.status.auto_renew_enabled else "Disabled"
        self.notifier.send_notification(
            "G-Spot: Auto-Renew Updated",
            f"Proactive token auto-renew is now {status_str}."
        )
        self._update_ui()

    def _on_toggle_popup_alerts(self, icon, item) -> None:
        """Toggles modal popup dialog alerts on auth loss."""
        self.status.popup_alerts_enabled = not self.status.popup_alerts_enabled
        self.notifier.popup_enabled = self.status.popup_alerts_enabled
        status_str = "Enabled" if self.status.popup_alerts_enabled else "Disabled"
        self.notifier.send_notification(
            "G-Spot: Popup Alerts Updated",
            f"Interactive popup alerts on auth loss are now {status_str}."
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
        """Triggers interactive terminal authentication and scheduled refresh."""
        def task():
            launch_auth_terminal()
            time.sleep(3)
            self.trigger_refresh()

        threading.Thread(target=task, daemon=True).start()

    def _on_open_console(self, icon, item) -> None:
        """Opens GCP Console in default web browser."""
        pid = self.status.active_project
        if not pid or pid.startswith("None") or pid == "Searching...":
            url = "https://console.cloud.google.com/"
        else:
            url = GCP_CONSOLE_URL.format(project_id=pid)
        webbrowser.open(url)

    def _on_open_billing(self, icon, item) -> None:
        """Opens GCP Billing Console in default web browser."""
        pid = self.status.active_project
        if not pid or pid.startswith("None") or pid == "Searching...":
            url = "https://console.cloud.google.com/billing"
        else:
            url = GCP_BILLING_URL.format(project_id=pid)
        webbrowser.open(url)

    def _on_refresh_clicked(self, icon, item) -> None:
        """Triggers an immediate background health check."""
        self.trigger_refresh()

    def trigger_refresh(self) -> None:
        """Signals the background worker to execute a check immediately."""
        self._refresh_event.set()

    def _on_quit(self, icon, item) -> None:
        """Cleans up threads and stops the tray application."""
        logger.info("Quitting G-Spot...")
        self._stop_event.set()
        self._refresh_event.set()
        self.icon.stop()

    def run(self) -> None:
        """Starts background worker thread and runs pystray main loop."""
        worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        worker_thread.start()
        self.icon.run()
