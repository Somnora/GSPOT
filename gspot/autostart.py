"""Launch G-Spot at login: a LaunchAgent on macOS, the HKCU Run key on Windows,
an XDG autostart entry on Linux.

Only per-user locations are touched, so no admin rights are needed. Enabling
writes the entry for the next login; it does not start a second copy now.
On macOS, launchd also restarts G-Spot if it dies unexpectedly (non-zero exit
or a signal); Quit from the menu exits 0 and stays quit.
Disabling removes the entry and leaves the running copy alone (on macOS it
deliberately doesn't `launchctl bootout`, which would kill this process when
launchd started it).
"""

import logging
import os
import plistlib
import re
import subprocess
import sys
from typing import List, Tuple

from gspot import __app_name__

logger = logging.getLogger(__name__)

LAUNCH_AGENT_LABEL = "com.somnora.gspot"
WINDOWS_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WINDOWS_RUN_VALUE = __app_name__
LINUX_DESKTOP_FILE = "gspot.desktop"

# The randomized read-only copy macOS runs a quarantined app from; it is gone
# by the next login.
_APP_TRANSLOCATION = "/AppTranslocation/"


def is_supported() -> bool:
    return sys.platform in ("darwin", "win32") or sys.platform.startswith("linux")


def launch_command() -> List[str]:
    """
    The argv that starts this copy of G-Spot in tray mode.

    A PyInstaller build is just its executable. A source checkout runs its
    main.py, and an installed package runs `python -m gspot`. On Windows the
    console-less pythonw.exe is used when it exists, so login doesn't flash a
    console window.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable]

    interpreter = sys.executable
    if sys.platform == "win32":
        pythonw = os.path.join(os.path.dirname(interpreter), "pythonw.exe")
        if os.path.isfile(pythonw):
            interpreter = pythonw

    package_dir = os.path.dirname(os.path.abspath(__file__))
    main_py = os.path.join(os.path.dirname(package_dir), "main.py")
    if os.path.isfile(main_py):
        return [interpreter, main_py]
    return [interpreter, "-m", "gspot"]


def _on_read_only_volume(path: str) -> bool:
    try:
        return bool(os.statvfs(path).f_flag & os.ST_RDONLY)
    except (OSError, AttributeError):
        return False


def _unsuitable_location(argv: List[str]) -> str:
    """
    Why this copy can't be launched at login, or "" if it can.

    Only a macOS app build can be somewhere that vanishes: still inside the
    mounted .dmg (a read-only volume), or translocated by Gatekeeper.
    """
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return ""
    executable = argv[0]
    if _APP_TRANSLOCATION in executable or (
        executable.startswith("/Volumes/") and _on_read_only_volume(executable)
    ):
        return (
            "G-Spot is running from the disk image or a temporary copy. "
            "Move G-Spot to Applications, open it from there, then try again."
        )
    return ""


# ---------------------------------------------------------------- macOS


def launch_agent_path() -> str:
    return os.path.expanduser(f"~/Library/LaunchAgents/{LAUNCH_AGENT_LABEL}.plist")


def launch_agent_plist(argv: List[str]) -> bytes:
    return plistlib.dumps({
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": list(argv),
        "RunAtLoad": True,
        # Restart after a crash or after macOS kills it, but not after Quit
        # from the menu (exit 0). A second copy that finds one already running
        # also exits 0, so this never fights the single-instance lock.
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Interactive",
        # A menu bar app needs a GUI login session, not an SSH one.
        "LimitLoadToSessionType": "Aqua",
    })


# ---------------------------------------------------------------- Linux


def linux_autostart_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "autostart", LINUX_DESKTOP_FILE)


_DESKTOP_RESERVED = re.compile(r"""[\s"'\\><~|&;$*?#()`]""")


def _desktop_exec_arg(arg: str) -> str:
    """
    Quotes one argument for a .desktop Exec= line.

    The Desktop Entry spec quotes reserved characters inside double quotes
    with ", `, $ and \\ backslash-escaped, then applies the string escape on
    top (\\ becomes \\\\). A literal % is written %%, since % starts a field code.
    """
    if _DESKTOP_RESERVED.search(arg):
        quoted = '"' + re.sub(r'(["`$\\])', r"\\\1", arg) + '"'
        arg = quoted.replace("\\", "\\\\")
    return arg.replace("%", "%%")


def linux_desktop_entry(argv: List[str]) -> str:
    exec_line = " ".join(_desktop_exec_arg(a) for a in argv)
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={__app_name__}\n"
        "Comment=Google Cloud auth, project and billing monitor\n"
        f"Exec={exec_line}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


# ---------------------------------------------------------------- Windows


def windows_command_line(argv: List[str]) -> str:
    return subprocess.list2cmdline(argv)


def _winreg():
    import winreg  # Windows-only stdlib module
    return winreg


# ---------------------------------------------------------------- public API


def is_enabled() -> bool:
    """Whether a launch-at-login entry for G-Spot exists for this user."""
    try:
        if sys.platform == "darwin":
            return os.path.isfile(launch_agent_path())
        if sys.platform == "win32":
            winreg = _winreg()
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY) as key:
                winreg.QueryValueEx(key, WINDOWS_RUN_VALUE)
            return True
        if sys.platform.startswith("linux"):
            return os.path.isfile(linux_autostart_path())
    except OSError:
        return False
    return False


def _write_file(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def enable() -> Tuple[bool, str]:
    """Registers G-Spot to start at login. Returns (ok, message)."""
    if not is_supported():
        return False, f"Launch at login isn't supported on {sys.platform}"

    argv = launch_command()
    problem = _unsuitable_location(argv)
    if problem:
        return False, problem

    try:
        if sys.platform == "darwin":
            path = launch_agent_path()
            _write_file(path, launch_agent_plist(argv))
        elif sys.platform == "win32":
            winreg = _winreg()
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY) as key:
                winreg.SetValueEx(
                    key, WINDOWS_RUN_VALUE, 0, winreg.REG_SZ, windows_command_line(argv)
                )
            path = f"HKCU\\{WINDOWS_RUN_KEY}\\{WINDOWS_RUN_VALUE}"
        else:
            path = linux_autostart_path()
            _write_file(path, linux_desktop_entry(argv).encode("utf-8"))
    except OSError as e:
        logger.warning("Could not enable launch at login: %s", e)
        return False, f"Could not enable launch at login: {e}"

    logger.info("Launch at login enabled (%s): %s", path, argv)
    return True, "G-Spot will start when you log in"


def disable() -> Tuple[bool, str]:
    """Removes the launch-at-login entry. Returns (ok, message)."""
    if not is_supported():
        return False, f"Launch at login isn't supported on {sys.platform}"

    try:
        if sys.platform == "win32":
            winreg = _winreg()
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0, winreg.KEY_SET_VALUE
                ) as key:
                    winreg.DeleteValue(key, WINDOWS_RUN_VALUE)
            except FileNotFoundError:
                pass
        else:
            path = launch_agent_path() if sys.platform == "darwin" else linux_autostart_path()
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
    except OSError as e:
        logger.warning("Could not disable launch at login: %s", e)
        return False, f"Could not disable launch at login: {e}"

    logger.info("Launch at login disabled")
    return True, "G-Spot will no longer start at login"
