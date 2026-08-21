#!/usr/bin/env python3
"""Generates high-resolution status icon previews and SVGs for G-Spot."""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from gspot.config import (
    AuthState,
    COLOR_BLUE,
    COLOR_GRAY,
    COLOR_GREEN,
    COLOR_RED,
    COLOR_YELLOW,
)
from gspot.icons import create_tray_icon


def generate_previews():
    os.makedirs("assets/preview", exist_ok=True)
    os.makedirs("assets/preview_premium", exist_ok=True)

    states = [
        (AuthState.GREEN, "cloud_green.png"),
        (AuthState.YELLOW, "cloud_yellow.png"),
        (AuthState.RED, "cloud_red.png"),
        (AuthState.SEARCHING, "cloud_blue.png"),
    ]

    # Generate preview icons at 256x256 high-resolution
    for state, filename in states:
        img = create_tray_icon(state, size=256)
        path = os.path.join("assets/preview", filename)
        img.save(path)
        print(f"Saved {path}")

        # Also save in preview_premium
        prem_path = os.path.join("assets/preview_premium", filename)
        img.save(prem_path)

    print("All previews updated successfully.")


if __name__ == "__main__":
    generate_previews()
