#!/usr/bin/env python3
"""G-Spot: Google Status, Project, & Optimization Tool

Hard to find, but keeps everything running smoothly.

System tray application for monitoring Google Cloud SDK auth,
active projects, and billing to prevent AI agent timeouts.
"""

import argparse
import logging
import sys
from gspot import __app_name__, __version__
from gspot.app import GSpotApp
from gspot.config import DEFAULT_CHECK_INTERVAL_SECONDS


def parse_args():
    parser = argparse.ArgumentParser(
        prog="gspot",
        description=f"{__app_name__} v{__version__}: Google Status, Project, & Optimization Tool",
    )
    parser.add_argument(
        "-i", "--interval",
        type=int,
        default=DEFAULT_CHECK_INTERVAL_SECONDS,
        help=f"Polling check interval in seconds (default: {DEFAULT_CHECK_INTERVAL_SECONDS}s / 5 min)",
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
    return parser.parse_args()


def main():
    args = parse_args()

    log_level = logging.DEBUG if args.debug else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    logging.info("Starting %s v%s...", __app_name__, __version__)
    logging.info("Check interval set to %d seconds.", args.interval)

    app = GSpotApp(check_interval=args.interval)

    try:
        app.run()
    except KeyboardInterrupt:
        logging.info("Shutting down %s...", __app_name__)
        sys.exit(0)


if __name__ == "__main__":
    main()
