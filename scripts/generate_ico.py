#!/usr/bin/env python3
"""Generates multi-resolution Windows .ico icon file for GSPOT."""

import os
import sys
from PIL import Image

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from scripts.generate_icns import render_app_icon


def generate_ico():
    assets_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "assets"))
    os.makedirs(assets_dir, exist_ok=True)
    ico_path = os.path.join(assets_dir, "icon.ico")

    # Standard Windows icon dimensions
    icon_sizes = [16, 24, 32, 48, 64, 128, 256]
    images = []

    print(f"Rendering Windows icon resolutions: {icon_sizes}...")
    for size in icon_sizes:
        img = render_app_icon(size)
        images.append(img)
        print(f"  ✓ Rendered {size}x{size}")

    # The first image is the base, the rest are embedded in sizes list
    base_img = images[-1]  # 256x256
    other_imgs = images[:-1]

    base_img.save(
        ico_path,
        format="ICO",
        sizes=[(s, s) for s in icon_sizes],
        append_images=other_imgs,
    )
    print(f"\nSuccessfully generated Windows icon: {ico_path}")


if __name__ == "__main__":
    generate_ico()
