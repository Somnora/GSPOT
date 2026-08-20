"""Cross-platform clipboard utility without heavyweight dependencies."""

import logging
import subprocess
import sys
import shutil

logger = logging.getLogger(__name__)


def copy_to_clipboard(text: str) -> bool:
    """Copies text to system clipboard using native OS commands."""
    try:
        if sys.platform == "darwin":
            proc = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
            proc.communicate(text.encode("utf-8"))
            return proc.returncode == 0

        elif sys.platform == "win32":
            proc = subprocess.Popen(["clip"], stdin=subprocess.PIPE, shell=True)
            proc.communicate(text.encode("utf-8"))
            return proc.returncode == 0

        else:
            # Linux: try wl-copy, xclip, or xsel
            for tool, args in [("wl-copy", []), ("xclip", ["-selection", "clipboard"]), ("xsel", ["--clipboard", "--input"])]:
                if shutil.which(tool):
                    proc = subprocess.Popen([tool] + args, stdin=subprocess.PIPE)
                    proc.communicate(text.encode("utf-8"))
                    return proc.returncode == 0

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
