"""Desktop Notifications & Interactive Modal Popup Alert Manager for G-Spot."""

import logging
import subprocess
import sys
import threading
import shutil
from typing import Callable, Optional
from plyer import notification
from gspot.config import AuthState

logger = logging.getLogger(__name__)


class NotificationManager:
    """Manages cross-platform desktop notifications & interactive modal popup alerts."""

    def __init__(self, app_name: str = "G-Spot"):
        self.app_name = app_name
        self.last_state: Optional[AuthState] = None
        self.popup_enabled: bool = True

    def send_notification(self, title: str, message: str, timeout: int = 10) -> bool:
        """Sends a native desktop notification safely with OS-specific fallbacks."""
        # 1. Try plyer first
        try:
            notification.notify(
                title=title,
                message=message,
                app_name=self.app_name,
                timeout=timeout,
            )
            logger.info("Sent notification via plyer: %s - %s", title, message)
            return True
        except Exception as e:
            logger.debug("Plyer notification unavailable (%s), trying native OS fallback...", str(e))

        # 2. Native macOS AppleScript fallback
        if sys.platform == "darwin":
            try:
                safe_title = title.replace('"', '\\"')
                safe_msg = message.replace('"', '\\"')
                script = f'display notification "{safe_msg}" with title "{safe_title}"'
                subprocess.Popen(["osascript", "-e", script])
                logger.info("Sent notification via macOS AppleScript: %s - %s", title, message)
                return True
            except Exception as osascript_err:
                logger.warning("macOS notification failed: %s", str(osascript_err))

        # 3. Native Linux notify-send fallback
        elif sys.platform.startswith("linux"):
            try:
                subprocess.Popen(["notify-send", title, message])
                logger.info("Sent notification via notify-send: %s - %s", title, message)
                return True
            except Exception as notify_err:
                logger.warning("Linux notify-send failed: %s", str(notify_err))

        return False

    def show_popup_dialog(
        self,
        title: str,
        message: str,
        confirm_label: str = "Re-Authenticate Now",
        cancel_label: str = "Dismiss",
        on_confirm: Optional[Callable[[], None]] = None,
    ) -> None:
        """
        Displays a prominent modal popup window with action buttons in a separate thread.
        If user confirms, on_confirm() is invoked.
        """
        def _popup_worker():
            try:
                if sys.platform == "darwin":
                    # Escape quotes
                    safe_title = title.replace('"', '\\"')
                    safe_msg = message.replace('"', '\\"').replace("\n", "\\n")
                    script = f'''
                    tell application "System Events"
                        activate
                        display dialog "{safe_msg}" with title "{safe_title}" buttons {{"{cancel_label}", "{confirm_label}"}} default button "{confirm_label}" with icon caution
                    end tell
                    '''
                    proc = subprocess.run(
                        ["osascript", "-e", script],
                        capture_output=True,
                        text=True,
                    )
                    if confirm_label in proc.stdout and on_confirm:
                        logger.info("User confirmed popup dialog (%s). Triggering action...", confirm_label)
                        on_confirm()

                elif sys.platform == "win32":
                    ps_script = f'''
                    Add-Type -AssemblyName PresentationFramework
                    $res = [System.Windows.MessageBox]::Show('{message}','{title}','YesNo','Warning')
                    if ($res -eq 'Yes') {{ Write-Output 'CONFIRM' }}
                    '''
                    proc = subprocess.run(
                        ["powershell", "-Command", ps_script],
                        capture_output=True,
                        text=True,
                    )
                    if "CONFIRM" in proc.stdout and on_confirm:
                        on_confirm()

                else:
                    # Linux zenity or kdialog
                    if shutil.which("zenity"):
                        proc = subprocess.run([
                            "zenity", "--question",
                            f"--title={title}",
                            f"--text={message}",
                            f"--ok-label={confirm_label}",
                            f"--cancel-label={cancel_label}",
                        ])
                        if proc.returncode == 0 and on_confirm:
                            on_confirm()
                    elif shutil.which("kdialog"):
                        proc = subprocess.run([
                            "kdialog",
                            f"--title={title}",
                            f"--yesno={message}",
                            f"--yes-label={confirm_label}",
                            f"--no-label={cancel_label}",
                        ])
                        if proc.returncode == 0 and on_confirm:
                            on_confirm()
                    else:
                        # Tkinter fallback
                        try:
                            import tkinter as tk
                            from tkinter import messagebox
                            root = tk.Tk()
                            root.withdraw()
                            root.attributes("-topmost", True)
                            ans = messagebox.askyesno(title, message)
                            root.destroy()
                            if ans and on_confirm:
                                on_confirm()
                        except Exception as tk_err:
                            logger.warning("Tkinter popup fallback failed: %s", str(tk_err))

            except Exception as e:
                logger.error("Failed to display popup dialog: %s", str(e))

        threading.Thread(target=_popup_worker, daemon=True).start()

    def handle_state_transition(
        self,
        current_state: AuthState,
        previous_state: Optional[AuthState],
        on_reauth_confirm: Optional[Callable[[], None]] = None,
    ) -> None:
        """
        Evaluates state transitions, sends desktop notification banners,
        and displays an interactive popup modal when health drops to RED.
        """
        if previous_state == current_state:
            return

        if previous_state == AuthState.GREEN and current_state == AuthState.RED:
            # 1. Desktop Notification
            self.send_notification(
                title="G-Spot: Connection Lost (Auth Expired)",
                message="G-Spot lost connection. Re-authenticate (User + ADC) to keep AI coding agents running.",
            )
            # 2. Prominent Interactive Modal Popup Dialog
            if self.popup_enabled:
                self.show_popup_dialog(
                    title="G-Spot: Authentication Lost",
                    message="G-Spot detected that your Google Cloud authentication has expired.\n\nAI coding agents may fail or time out.\n\nWould you like to re-authenticate now?",
                    confirm_label="Re-Authenticate Now",
                    cancel_label="Dismiss",
                    on_confirm=on_reauth_confirm,
                )

        elif previous_state == AuthState.GREEN and current_state == AuthState.YELLOW:
            self.send_notification(
                title="G-Spot: Degraded Authentication",
                message="Only one GCP token set is active. Re-run Connect All to avoid agent timeouts.",
            )
            if self.popup_enabled:
                self.show_popup_dialog(
                    title="G-Spot: Partial Authentication Warning",
                    message="G-Spot detected that one set of GCP credentials is inactive.\n\nWould you like to run Connect All now?",
                    confirm_label="Connect All Now",
                    cancel_label="Dismiss",
                    on_confirm=on_reauth_confirm,
                )

        elif previous_state in (AuthState.RED, AuthState.YELLOW) and current_state == AuthState.GREEN:
            self.send_notification(
                title="G-Spot: All Systems Green",
                message="GCP User and ADC authentication are fully active!",
            )

        self.last_state = current_state
