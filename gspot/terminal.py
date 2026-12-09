"""Cross-platform interactive terminal launcher for GCP authentication flows."""

import logging
import os
import shlex
import shutil
import subprocess
import sys
from typing import List

from gspot.applescript import applescript_string

logger = logging.getLogger(__name__)

AUTH_COMMAND = "gcloud auth login && gcloud auth application-default login"
_DEFAULT_AUTH_COMMAND = AUTH_COMMAND

# Pins the macOS terminal: "iterm" or "terminal". Unset, iTerm2 is used when
# it is already running and Terminal.app otherwise.
TERMINAL_ENV_VAR = "GSPOT_TERMINAL"

# Generous: a cold-launched terminal, or a first-run Automation permission
# prompt, can hold osascript for a while. Callers are background threads.
OSASCRIPT_TIMEOUT_SECONDS = 120


def get_auth_command() -> str:
    """Returns the auth command using the resolved gcloud binary path if available."""
    if AUTH_COMMAND != _DEFAULT_AUTH_COMMAND:
        return AUTH_COMMAND
    try:
        from gspot.gcloud import find_gcloud_binary
        binary = find_gcloud_binary()
        if binary:
            quoted = shlex.quote(binary)
            return f"{quoted} auth login && {quoted} auth application-default login"
    except Exception:
        pass
    return AUTH_COMMAND


def _run_osascript(script: str) -> bool:
    """Runs an AppleScript and reports whether it actually succeeded."""
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=OSASCRIPT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.warning("osascript failed: %s", e)
        return False
    if proc.returncode != 0:
        logger.warning("osascript exited %s: %s", proc.returncode, (proc.stderr or "").strip())
        return False
    return True


def _iterm_is_running() -> bool:
    """True when iTerm2 is already open. Never launches it."""
    try:
        proc = subprocess.run(
            ["pgrep", "-xq", "iTerm2"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def _macos_prefers_iterm() -> bool:
    """Honours GSPOT_TERMINAL, else uses iTerm2 only if it is already running."""
    preference = os.environ.get(TERMINAL_ENV_VAR, "").strip().lower()
    if preference in ("iterm", "iterm2"):
        return True
    if preference in ("terminal", "terminal.app"):
        return False
    return _iterm_is_running()


def _terminal_app_script(command: str) -> str:
    return (
        'tell application "Terminal"\n'
        "    activate\n"
        f'    do script "{applescript_string(command)}"\n'
        "end tell"
    )


def _iterm_script(command: str) -> str:
    return (
        'tell application "iTerm"\n'
        "    activate\n"
        "    set gspotWindow to (create window with default profile)\n"
        f'    tell current session of gspotWindow to write text "{applescript_string(command)}"\n'
        "end tell"
    )


def _launch_macos(command: str) -> bool:
    """Opens the login in iTerm2 when preferred, falling back to Terminal.app."""
    if _macos_prefers_iterm():
        if _run_osascript(_iterm_script(command)):
            return True
        logger.warning("iTerm2 could not open a window; falling back to Terminal.app.")
    return _run_osascript(_terminal_app_script(command))


def _linux_terminal_argv(name: str, term_bin: str, script: str) -> List[str]:
    """
    The argv that makes a given terminal emulator run `sh -c script`.

    Every terminal here gets the command as separate argv tokens. The -e of
    xterm, alacritty, konsole and x-terminal-emulator takes the program and its
    arguments as argv; xfce4-terminal's and terminator's -e want a single
    string they re-parse, so they get -x (their argv form) instead.
    """
    shell_argv = ["sh", "-c", script]
    if name == "gnome-terminal":
        return [term_bin, "--"] + shell_argv
    if name == "kitty":
        return [term_bin] + shell_argv
    if name in ("xfce4-terminal", "terminator"):
        return [term_bin, "-x"] + shell_argv
    return [term_bin, "-e"] + shell_argv


# Tried in order; the first one installed wins.
LINUX_TERMINALS = (
    "x-terminal-emulator",
    "gnome-terminal",
    "konsole",
    "xfce4-terminal",
    "kitty",
    "alacritty",
    "terminator",
    "xterm",
)


def _launch_linux(command: str) -> bool:
    # Keep the window open afterwards, in the user's own shell, so any error
    # the login flow printed can still be read.
    user_shell = os.environ.get("SHELL") or "sh"
    script = f"{command}; exec {shlex.quote(user_shell)}"

    for name in LINUX_TERMINALS:
        term_bin = shutil.which(name)
        if term_bin:
            subprocess.Popen(_linux_terminal_argv(name, term_bin, script))
            return True

    # gcloud's login opens a browser and listens on localhost, so it can still
    # complete without a visible terminal.
    logger.warning("No standard GUI terminal emulator found. Running in background shell.")
    subprocess.Popen(["sh", "-c", command])
    return True


def launch_auth_terminal() -> bool:
    """
    Opens a visible terminal running the gcloud user + ADC login.

    Blocks for as long as osascript takes on macOS, so call it from a
    background thread, never the UI thread.
    """
    system = sys.platform

    try:
        if system == "darwin":
            return _launch_macos(get_auth_command())

        if system == "win32":
            # A new console running the command directly: no shell=True, and no
            # nested quoting for cmd.exe to re-parse.
            from gspot.gcloud import find_gcloud_binary
            binary = find_gcloud_binary()
            env = dict(os.environ)
            if binary:
                bin_dir = os.path.dirname(binary)
                if bin_dir not in env.get("PATH", ""):
                    env["PATH"] = f"{bin_dir};" + env.get("PATH", "")
                cmd = f'"{binary}" auth login && "{binary}" auth application-default login'
            else:
                cmd = AUTH_COMMAND

            subprocess.Popen(
                ["cmd.exe", "/k", cmd],
                env=env,
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            )
            return True

        return _launch_linux(get_auth_command())

    except Exception as e:
        logger.error("Failed to launch interactive terminal: %s", str(e))
        return False
