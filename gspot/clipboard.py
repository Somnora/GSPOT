"""Cross-platform clipboard utility without heavyweight dependencies."""

import codecs
import logging
import shutil
import subprocess
import sys
from typing import List

logger = logging.getLogger(__name__)

# A clipboard tool that hasn't finished in this long is wedged, not busy.
CLIPBOARD_TIMEOUT_SECONDS = 3

# Defined here rather than read from subprocess, which only has it on Windows,
# so the flag (and the tests for it) look the same on every platform.
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

LINUX_CLIPBOARD_TOOLS = (
    ("wl-copy", []),
    ("xclip", ["-selection", "clipboard"]),
    ("xsel", ["--clipboard", "--input"]),
)


def _pipe_to(argv: List[str], data: bytes, **popen_kwargs) -> bool:
    """
    Feeds data to a clipboard tool's stdin and waits, briefly, for it to exit.

    stdout and stderr go to DEVNULL rather than pipes: xclip forks a child to
    serve the selection, and that child inheriting our pipes is what used to
    make communicate() wait forever.
    """
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **popen_kwargs,
    )
    try:
        proc.communicate(data, timeout=CLIPBOARD_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        logger.warning("%s did not finish within %ss", argv[0], CLIPBOARD_TIMEOUT_SECONDS)
        return False
    return proc.returncode == 0


def copy_to_clipboard(text: str) -> bool:
    """Copies text to system clipboard using native OS commands."""
    try:
        if sys.platform == "darwin":
            return _pipe_to(["pbcopy"], text.encode("utf-8"))

        if sys.platform == "win32":
            # clip.exe reads stdin in the console code page unless it starts
            # with a UTF-16LE byte order mark, so anything non-ASCII came out
            # mangled as UTF-8. No shell=True (nothing for cmd.exe to parse)
            # and no console window flashing up from a tray app.
            payload = codecs.BOM_UTF16_LE + text.encode("utf-16-le")
            return _pipe_to(["clip.exe"], payload, creationflags=CREATE_NO_WINDOW)

        # Linux: try wl-copy, xclip, or xsel
        for tool, args in LINUX_CLIPBOARD_TOOLS:
            if shutil.which(tool):
                return _pipe_to([tool] + args, text.encode("utf-8"))

        # Fallback to tkinter if available
        try:
            import tkinter as tk
            r = tk.Tk()
            r.withdraw()
            r.clipboard_clear()
            r.clipboard_append(text)
            r.update()
            r.destroy()
            return True
        except Exception:
            pass

        logger.warning("No clipboard tool found on Linux (install xclip or wl-copy).")
        return False

    except Exception as e:
        logger.error("Failed to copy to clipboard: %s", str(e))
        return False
