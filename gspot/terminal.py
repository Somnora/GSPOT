"""Cross-platform interactive terminal launcher for GCP authentication flows."""

import logging
import shlex
import shutil
import subprocess
import sys

logger = logging.getLogger(__name__)

AUTH_COMMAND = "gcloud auth login && gcloud auth application-default login"


def _applescript_string(value: str) -> str:
    """Escapes a value for embedding in an AppleScript double-quoted literal."""
    return value.replace("\\", "\\\\").replace('"', '\\"')


def get_auth_command() -> str:
    """Returns the auth command using the resolved gcloud binary path if available."""
    if AUTH_COMMAND != "gcloud auth login && gcloud auth application-default login":
        return AUTH_COMMAND
    try:
        from gspot.gcloud import find_gcloud_binary
        binary = find_gcloud_binary()
        if binary:
            return f'"{binary}" auth login && "{binary}" auth application-default login'
    except Exception:
        pass
    return AUTH_COMMAND



def launch_auth_terminal() -> bool:
    """
    Spawns a native visible interactive terminal window running:
    gcloud auth login && gcloud auth application-default login
    """
    system = sys.platform

    try:
        if system == "darwin":
            # Use AppleScript to open a new native Terminal window. The command
            # is escaped for the AppleScript string literal rather than dropped
            # in raw, so a quote in it cannot terminate the literal early.
            cmd = get_auth_command()
            apple_script = f'''
            tell application "Terminal"
                activate
                do script "{_applescript_string(cmd)}"
            end tell
            '''
            subprocess.Popen(["osascript", "-e", apple_script])
            return True

        elif system == "win32":
            # A new console running the command directly: no shell=True, and no
            # nested quoting for cmd.exe to re-parse.
            import os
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

            # Keep the shell open after the logins finish so the user can read
            # any error the flow printed.
            script = f"{AUTH_COMMAND}; exec bash"
            # Terminals in the -e family take one string that they re-parse as a
            # command line, so the script is quoted as a single shell word.
            full_sh_cmd = f"sh -c {shlex.quote(script)}"

            for term in terminals:
                term_bin = shutil.which(term[0])
                if term_bin:
                    if term[0] == "gnome-terminal":
                        subprocess.Popen([term_bin, "--", "bash", "-c", script])
                    elif term[0] == "kitty":
                        subprocess.Popen([term_bin, "sh", "-c", script])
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
