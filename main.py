#!/usr/bin/env python3
"""G-Spot: Google Status, Project, & Optimization Tool

Hard to find, but keeps everything running smoothly.

System tray application for monitoring Google Cloud SDK auth,
active projects, and billing to prevent AI agent timeouts.

Also usable headlessly (--status / --check / --renew) on machines with no
display; those paths never import the tray or pystray.
"""

import argparse
import logging
import sys
from gspot import __app_name__, __version__
from gspot.config import DEFAULT_CHECK_INTERVAL_SECONDS
# Safe at module scope: gspot.headless pulls in no GUI dependencies.
from gspot.headless import DEFAULT_CHECK_MIN_MINUTES, DEFAULT_RENEW_MIN_MINUTES


def parse_args():
    parser = argparse.ArgumentParser(
        prog="gspot",
        description=f"{__app_name__} v{__version__}: Google Status, Project, & Optimization Tool",
    )
    parser.add_argument(
        "-i", "--interval",
        type=int,
        default=None,
        help=(
            "Polling check interval in seconds, overriding the saved preference "
            f"for this run (default: {DEFAULT_CHECK_INTERVAL_SECONDS}s / 5 min)"
        ),
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug level logging output",
    )
    parser.add_argument(
        "-v", "--version",
        action="version",
        version=f"{__app_name__} v{__version__}",
    )

    headless = parser.add_argument_group("headless mode (no tray, no display required)")
    mode = headless.add_mutually_exclusive_group()
    mode.add_argument(
        "--status",
        action="store_true",
        help="Print current status and exit 0",
    )
    mode.add_argument(
        "--check",
        action="store_true",
        help=(
            "Exit 0 if both user credentials and ADC are valid and the "
            "credential has at least --min-minutes left, else 1. "
            "Intended as a preflight gate before an agent run."
        ),
    )
    mode.add_argument(
        "--renew",
        action="store_true",
        help=(
            "Force a non-interactive credential refresh; exit 0 when the "
            "credential ends up with at least --min-minutes left and ADC is valid"
        ),
    )
    headless.add_argument(
        "--json",
        action="store_true",
        help="With --status, print machine-readable JSON instead of one line",
    )
    headless.add_argument(
        "--min-minutes",
        type=int,
        default=None,
        help=(
            "Minutes of credential lifetime required "
            f"(--check default: {DEFAULT_CHECK_MIN_MINUTES}, "
            f"--renew default: {DEFAULT_RENEW_MIN_MINUTES})"
        ),
    )
    headless.add_argument(
        "--allow-partial",
        action="store_true",
        help=(
            "With --check/--renew, accept partial auth (only one of user "
            "credentials / ADC valid) with a warning instead of failing"
        ),
    )

    return parser.parse_args()


def run_headless(args) -> int:
    """Dispatches a headless subcommand. Imports nothing that needs a display."""
    from gspot.headless import cmd_check, cmd_renew, cmd_status

    if args.status:
        return cmd_status(as_json=args.json)

    if args.check:
        minimum = args.min_minutes if args.min_minutes is not None else DEFAULT_CHECK_MIN_MINUTES
        return cmd_check(min_minutes=minimum, allow_partial=args.allow_partial)

    minimum = args.min_minutes if args.min_minutes is not None else DEFAULT_RENEW_MIN_MINUTES
    return cmd_renew(min_minutes=minimum, allow_partial=args.allow_partial)


def _attach_console_on_windows():
    """Attaches to parent console on Windows when running as a windowed binary."""
    if sys.platform == "win32":
        try:
            import ctypes
            # ATTACH_PARENT_PROCESS = -1
            if ctypes.windll.kernel32.AttachConsole(-1):
                if sys.stdout is None or getattr(sys.stdout, "name", "") == "<null>":
                    sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
                if sys.stderr is None or getattr(sys.stderr, "name", "") == "<null>":
                    sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
        except Exception:
            pass


def main():
    args = parse_args()

    if args.status or args.check or args.renew:
        _attach_console_on_windows()
        # Quiet by default: stdout is the machine-readable surface here, and
        # INFO chatter on stderr is noise in a CI log.
        logging.basicConfig(
            level=logging.DEBUG if args.debug else logging.WARNING,
            format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
            datefmt="%H:%M:%S",
        )
        sys.exit(run_headless(args))

    import os, threading
    from gspot.settings import get_config_dir

    log_level = logging.DEBUG if args.debug else logging.INFO
    log_dir = get_config_dir()
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "gspot.log")

    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(sys.stderr) if sys.stderr else logging.NullHandler(),
        ],
    )

    def handle_exception(exc_type, exc_value, exc_traceback):
        logging.critical("Uncaught top-level exception:", exc_info=(exc_type, exc_value, exc_traceback))
    sys.excepthook = handle_exception

    if hasattr(threading, "excepthook"):
        threading.excepthook = lambda args: logging.critical(
            "Uncaught thread exception:", exc_info=(args.exc_type, args.exc_value, args.exc_traceback)
        )

    logging.info("Starting %s v%s...", __app_name__, __version__)

    # Imported here rather than at module scope so that the headless paths
    # above never pull in pystray, which raises on a machine with no display.
    from gspot.app import GSpotApp

    app = GSpotApp(check_interval=args.interval)
    logging.info("Check interval set to %d seconds.", app.check_interval)

    try:
        app.run()
    except KeyboardInterrupt:
        logging.info("Shutting down %s...", __app_name__)
        sys.exit(0)
    except Exception:
        logging.critical("Fatal error running app.run()", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
