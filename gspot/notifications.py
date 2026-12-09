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
        self.notifications_enabled: bool = True
        self.popup_enabled: bool = True
        self._notify_handler: Optional[Callable[[str, str], None]] = None
        # Held while a modal popup is on screen, so a second alert (a poll
        # landing while the first is still unanswered) can't stack another.
        self._popup_lock = threading.Lock()

    def set_notify_handler(self, handler: Optional[Callable[[str, str], None]]) -> None:
        """Sets an optional native notification handler (e.g. pystray.Icon.notify)."""
        self._notify_handler = handler

    def send_notification(self, title: str, message: str, timeout: int = 10, force: bool = False) -> bool:
        """Sends a native desktop notification safely with OS-specific fallbacks."""
        if not self.notifications_enabled and not force:
            logger.debug("Desktop notifications disabled; skipping: %s - %s", title, message)
            return False
        return self._deliver(title, message, timeout)

    def _deliver(self, title: str, message: str, timeout: int = 10) -> bool:
        """Delivers a banner through the first backend that works."""
        # 0. Try active tray icon notify handler if available
        if self._notify_handler:
            try:
                self._notify_handler(title, message)
                logger.info("Sent notification via handler: %s - %s", title, message)
                return True
            except Exception as handler_err:
                logger.debug("Notify handler unavailable (%s), trying fallbacks...", str(handler_err))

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
    ) -> bool:
        """
        Displays a prominent modal popup window with action buttons in a separate thread.
        If user confirms, on_confirm() is invoked.

        Returns False without showing anything when a G-Spot popup is already
        on screen: a stack of identical modals is worse than one.
        """
        if not self._popup_lock.acquire(blocking=False):
            logger.info("A popup is already on screen; not stacking another: %s", title)
            return False

        def _popup_worker():
            confirmed = False
            try:
                confirmed = self._run_popup_dialog(title, message, confirm_label, cancel_label)
            except Exception as e:
                logger.error("Failed to display popup dialog: %s", str(e))
            finally:
                self._popup_lock.release()

            # Outside the lock, so the action is free to raise a popup itself.
            if confirmed and on_confirm:
                logger.info("User confirmed popup dialog (%s). Triggering action...", confirm_label)
                on_confirm()

        try:
            threading.Thread(target=_popup_worker, daemon=True).start()
        except Exception:
            self._popup_lock.release()
            raise
        return True

    def _run_popup_dialog(
        self,
        title: str,
        message: str,
        confirm_label: str,
        cancel_label: str,
    ) -> bool:
        """Shows the modal and blocks until it is answered. True means confirmed."""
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
            return confirm_label in proc.stdout

        if sys.platform == "win32":
            # In PowerShell a literal single quote inside a single-quoted
            # string is escaped by doubling it. Without this, a project
            # named "james's-proj" breaks the whole command.
            ps_msg = message.replace("'", "''")
            ps_title = title.replace("'", "''")
            ps_script = f'''
            Add-Type -AssemblyName PresentationFramework
            $res = [System.Windows.MessageBox]::Show('{ps_msg}','{ps_title}','YesNo','Warning')
            if ($res -eq 'Yes') {{ Write-Output 'CONFIRM' }}
            '''
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                capture_output=True,
                text=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return "CONFIRM" in proc.stdout

        # Linux zenity or kdialog
        if shutil.which("zenity"):
            proc = subprocess.run([
                "zenity", "--question",
                f"--title={title}",
                f"--text={message}",
                f"--ok-label={confirm_label}",
                f"--cancel-label={cancel_label}",
            ])
            return proc.returncode == 0

        if shutil.which("kdialog"):
            proc = subprocess.run([
                "kdialog",
                f"--title={title}",
                f"--yesno={message}",
                f"--yes-label={confirm_label}",
                f"--no-label={cancel_label}",
            ])
            return proc.returncode == 0

        # Tkinter fallback
        try:
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            ans = messagebox.askyesno(title, message)
            root.destroy()
            return bool(ans)
        except Exception as tk_err:
            logger.warning("Tkinter popup fallback failed: %s", str(tk_err))
            return False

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

        # Offline is not an auth failure. Say so quietly and never pop a modal
        # asking someone to re-authenticate against a network they can't reach.
        if current_state == AuthState.OFFLINE:
            if previous_state not in (None, AuthState.SEARCHING):
                self.send_notification(
                    title="G-Spot: Offline",
                    message="No network connection. Credential status is unknown until you're back online.",
                )
            self.last_state = current_state
            return

        # A first check that lands on RED or YELLOW is the single most common
        # real-world case - you opened your laptop and the session died
        # overnight. previous_state is None there, so treating it as "no
        # transition" meant the app stayed silent exactly when it mattered.
        first_check = previous_state in (None, AuthState.SEARCHING)
        back_online = previous_state == AuthState.OFFLINE

        if current_state == AuthState.RED:
            # Every arrival at RED is news: from healthy, from partial auth,
            # from offline (the network came back but the session didn't), or
            # at startup. RED -> RED returned early above.
            if first_check:
                title = "G-Spot: Not Authenticated"
                message = "No active GCP credentials. Re-authenticate before starting an agent run."
            elif back_online:
                title = "G-Spot: Back Online - Auth Expired"
                message = "The network is back, but your GCP credentials have expired. Re-authenticate (User + ADC)."
            else:
                title = "G-Spot: Connection Lost (Auth Expired)"
                message = "G-Spot lost connection. Re-authenticate (User + ADC) to keep AI coding agents running."
            self.send_notification(title=title, message=message)

            if self.popup_enabled:
                self.show_popup_dialog(
                    title="G-Spot: Authentication Lost",
                    message="G-Spot detected that your Google Cloud authentication has expired.\n\nAI coding agents may fail or time out.\n\nWould you like to re-authenticate now?",
                    confirm_label="Re-Authenticate Now",
                    cancel_label="Dismiss",
                    on_confirm=on_reauth_confirm,
                )

        elif current_state == AuthState.YELLOW and previous_state != AuthState.RED:
            # From GREEN, from OFFLINE, or at startup. RED -> YELLOW is a
            # partial recovery the user just made happen, so it stays quiet.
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
