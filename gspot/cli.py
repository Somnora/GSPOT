"""Command-line entry point for G-Spot, installed as the `gspot` command.

With no mode flag it runs the system tray app, which monitors Google Cloud SDK
auth, the active project and billing to prevent AI agent timeouts.

--status / --check / --renew / --env are headless and work on machines with no
display; those paths never import the tray or pystray.
"""

import argparse
import atexit
import logging
import logging.handlers
import os
import signal
import sys
import threading
from typing import Callable, List, Optional

from gspot import __app_name__, __version__
from gspot.config import DEFAULT_CHECK_INTERVAL_SECONDS
from gspot.gcloud import EXPORT_SHELLS
# Safe at module scope: gspot.headless pulls in no GUI dependencies.
from gspot.headless import DEFAULT_CHECK_MIN_MINUTES, DEFAULT_RENEW_MIN_MINUTES
from gspot.instance_lock import LOCK_FILE_NAME, SingleInstanceLock, read_holder_pid
from gspot.settings import get_config_dir

logger = logging.getLogger("gspot.cli")

# Signals that stop the tray cleanly (and are logged). POSIX only.
TERMINATION_SIGNAL_NAMES = ("SIGTERM", "SIGHUP")

LOG_FILE_NAME = "gspot.log"
LOG_MAX_BYTES = 2_000_000
LOG_BACKUP_COUNT = 3

# Flags that print something for the user to read. A windowed Windows build
# has no console, so it must attach to the parent's before argparse writes.
CONSOLE_FLAGS = frozenset({
    "-h", "--help", "-v", "--version", "--status", "--check", "--renew", "--env",
})


def parse_args(argv: Optional[List[str]] = None):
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
    mode.add_argument(
        "--env",
        action="store_true",
        help=(
            "Print the agent env vars (project, location, Vertex routing) for "
            "the active project, e.g. eval \"$(gspot --env)\""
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
        "--shell",
        choices=EXPORT_SHELLS,
        default=None,
        help=(
            "With --env, the output syntax (default: powershell on Windows, "
            "posix elsewhere; dotenv writes KEY=VALUE for .env files)"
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

    return parser.parse_args(argv)


def run_headless(args) -> int:
    """Dispatches a headless subcommand. Imports nothing that needs a display."""
    from gspot.headless import cmd_check, cmd_env, cmd_renew, cmd_status

    if args.status:
        return cmd_status(as_json=args.json)

    if args.env:
        return cmd_env(shell=args.shell)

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


def wants_console(argv: List[str]) -> bool:
    """True when the command line asks for output a console has to show."""
    return any(arg in CONSOLE_FLAGS for arg in argv)


def make_log_file_handler(path: str) -> logging.Handler:
    """The tray's log file: rotated, so a long-running daemon can't fill the disk."""
    return logging.handlers.RotatingFileHandler(
        path,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )


def _ignore_signal_in_python(signum, frame) -> None:
    """
    The Python-level handler for TERMINATION_SIGNAL_NAMES. Its only job is to
    replace the default action (die at once); the watcher thread started by
    install_termination_logging does the logging and the shutdown.
    """


def install_termination_logging(on_signal: Callable[[int], None]) -> Callable[[], None]:
    """
    Logs SIGTERM/SIGHUP to gspot.log and hands them to on_signal straight away.

    A Python signal handler only runs when the main thread next executes
    Python, and in tray mode the main thread sits in the Cocoa run loop,
    possibly for minutes: long past launchd's grace period before SIGKILL.
    With set_wakeup_fd the C-level handler writes the signal number to a pipe
    the moment the signal arrives; a watcher thread reads it, logs it and
    calls on_signal. Must be called on the main thread. Returns a function
    that undoes it. Installs nothing on Windows.
    """
    signals = {
        getattr(signal, name) for name in TERMINATION_SIGNAL_NAMES if hasattr(signal, name)
    }
    if sys.platform == "win32" or not signals:
        return lambda: None

    read_fd, write_fd = os.pipe()
    os.set_blocking(write_fd, False)
    try:
        previous_wakeup_fd = signal.set_wakeup_fd(write_fd)
    except ValueError:
        os.close(read_fd)
        os.close(write_fd)
        logger.debug("Signal logging not installed: not on the main thread.")
        return lambda: None
    previous_handlers = {
        signum: signal.signal(signum, _ignore_signal_in_python) for signum in signals
    }

    def watch() -> None:
        while True:
            try:
                data = os.read(read_fd, 64)
            except OSError:
                return
            if not data:
                return  # write end closed: uninstalled
            for signum in data:
                if signum in signals:
                    logger.warning(
                        "Received %s (pid %d); shutting down.",
                        signal.Signals(signum).name, os.getpid(),
                    )
                    on_signal(signum)

    watcher = threading.Thread(target=watch, daemon=True, name="gspot-signals")
    watcher.start()

    def uninstall() -> None:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler if handler is not None else signal.SIG_DFL)
        signal.set_wakeup_fd(previous_wakeup_fd)
        os.close(write_fd)
        watcher.join(timeout=2)
        os.close(read_fd)

    return uninstall


_exit_logging_registered = False


def _log_process_exit() -> None:
    logger.info("%s process exiting (pid %d).", __app_name__, os.getpid())


def _register_exit_logging() -> None:
    """One "process exiting" line per run, so the log shows every clean exit."""
    global _exit_logging_registered
    if not _exit_logging_registered:
        atexit.register(_log_process_exit)
        _exit_logging_registered = True


def _configure_tray_logging(debug: bool) -> None:
    log_dir = get_config_dir()
    os.makedirs(log_dir, exist_ok=True)

    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        # With the date: a time alone can't say which day the tray died.
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            make_log_file_handler(os.path.join(log_dir, LOG_FILE_NAME)),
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


def run_tray(args) -> int:
    """Runs the tray app, unless another copy already is. Returns the exit code."""
    _configure_tray_logging(args.debug)

    lock = SingleInstanceLock(os.path.join(get_config_dir(), LOCK_FILE_NAME))
    if not lock.acquire():
        holder = read_holder_pid(lock.path)
        logger.warning(
            "%s is already running%s; this copy will exit. (Lock file: %s)",
            __app_name__,
            f" (pid {holder})" if holder else "",
            lock.path,
        )
        return 0

    try:
        logger.info("Starting %s v%s... (pid %d)", __app_name__, __version__, os.getpid())
        _register_exit_logging()

        # Imported here rather than at module scope so that the headless paths
        # never pull in pystray, which raises on a machine with no display.
        from gspot.app import GSpotApp

        app = GSpotApp(check_interval=args.interval)
        logger.info("Check interval set to %d seconds.", app.check_interval)

        uninstall_signal_logging = install_termination_logging(app.stop_for_signal)
        try:
            app.run()
        except KeyboardInterrupt:
            logger.info("Shutting down %s...", __app_name__)
        except Exception:
            logger.critical("Fatal error running app.run()", exc_info=True)
            return 1
        finally:
            uninstall_signal_logging()

        if app.exit_signal is not None:
            # Non-zero, like dying from the signal would have been, so launchd's
            # KeepAlive restarts it; only Quit from the menu exits 0.
            code = 128 + app.exit_signal
            logger.info("%s stopped by signal %d; exiting %d.", __app_name__, app.exit_signal, code)
            return code
        logger.info("%s stopped; exiting 0.", __app_name__)
        return 0
    finally:
        lock.release()


def main(argv: Optional[List[str]] = None) -> None:
    argv = sys.argv[1:] if argv is None else list(argv)

    # Before parse_args: --help and --version print and exit inside argparse.
    if wants_console(argv):
        _attach_console_on_windows()
    args = parse_args(argv)

    if args.status or args.check or args.renew or args.env:
        # Quiet by default: stdout is the machine-readable surface here, and
        # INFO chatter on stderr is noise in a CI log.
        logging.basicConfig(
            level=logging.DEBUG if args.debug else logging.WARNING,
            format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
            datefmt="%H:%M:%S",
        )
        sys.exit(run_headless(args))

    sys.exit(run_tray(args))
