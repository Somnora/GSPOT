"""Cross-platform interactive terminal launcher for GCP authentication flows."""

import logging
import os
import shutil
import subprocess
import sys
from typing import Optional

logger = logging.getLogger(__name__)

AUTH_COMMAND = "gcloud auth login && gcloud auth application-default login"


def launch_auth_terminal() -> bool:
    """
    Spawns a native visible interactive terminal window running:
    gcloud auth login && gcloud auth application-default login
    """
    system = sys.platform

    try:
        if system == "darwin":
            # Use AppleScript to open a new native Terminal window
            apple_script = f'''
            tell application "Terminal"
                activate
                do script "{AUTH_COMMAND}"
            end tell
            '''
            subprocess.Popen(["osascript", "-e", apple_script])
            return True

        elif system == "win32":
            # Open interactive command prompt
            cmd_string = f'start cmd.exe /k "{AUTH_COMMAND}"'
            subprocess.Popen(cmd_string, shell=True)
            return True

        else:
            # Linux and other Unix systems
            terminals = [
                ["x-terminal-emulator", "-e"],
                ["gnome-terminal", "--"],
                ["konsole", "-e"],
                ["xfce4-terminal", "-e"],
                ["kitty", "sh", "-c"],
                ["alacritty", "-e"],
                ["terminator", "-e"],
                ["xterm", "-e"],
            ]

            full_sh_cmd = f"sh -c '{AUTH_COMMAND}; exec bash'"

            for term in terminals:
                term_bin = shutil.which(term[0])
                if term_bin:
                    if term[0] == "gnome-terminal":
                        subprocess.Popen([term_bin, "--", "bash", "-c", f"{AUTH_COMMAND}; exec bash"])
                    elif term[0] == "kitty":
                        subprocess.Popen([term_bin, "sh", "-c", f"{AUTH_COMMAND}; exec bash"])
                    else:
                        subprocess.Popen([term_bin] + term[1:] + [full_sh_cmd])
                    return True

            # Fallback to background subprocess if no GUI terminal is found
            logger.warning("No standard GUI terminal emulator found. Running in background shell.")
            subprocess.Popen(["bash", "-c", AUTH_COMMAND])
            return True

    except Exception as e:
        logger.error("Failed to launch interactive terminal: %s", str(e))
        return False
