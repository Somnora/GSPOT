#!/usr/bin/env python3
"""G-Spot: Google Status, Project, & Optimization Tool

Hard to find, but keeps everything running smoothly.

Entry point for running from a checkout (`python main.py`) and for the
PyInstaller builds. The CLI itself lives in gspot/cli.py, which is also what
the installed `gspot` command runs.
"""

from gspot.cli import main

if __name__ == "__main__":
    main()
