"""Dynamic GCP-Inspired High-Fidelity Cloud Silhouette Icon Generation for GSPOT."""

import functools

from PIL import Image, ImageChops, ImageDraw
from gspot.config import (
    AuthState,
    COLOR_BLUE,
    COLOR_GRAY,
    COLOR_GREEN,
    COLOR_RED,
    COLOR_YELLOW,
)


def create_tray_icon(state: AuthState, size: int = 64) -> Image.Image:
    """
    Programmatically renders an ultra-crisp, high-fidelity GCP-inspired cloud silhouette
    icon directly in Python using Pillow.

    Optimized for high-DPI Retina menu bars (macOS) and Windows System Tray:
      - High-resolution canvas with 8x supersampling (rendered on 512x512 canvas and
        downsampled via Lanczos) for razor-sharp vector contours.
      - Perfectly calibrated proportions: bold, solid cloud body with a subtle,
        refined inner aperture cutout.
      - Soft rounded bottom corners.
      - Clean, vibrant solid flat color fills:
          * Solid Green (#34A853): Both User and ADC credentials active.
          * Solid Yellow (#FBBC05): Partial authentication (only one set active).
          * Solid Red (#EA4335): Both expired or missing.
          * Solid Blue (#4285F4): Initializing / actively searching.
          * Solid Gray (#80868B): Offline - credential status is unknown.
    """
    scale = 8
    canvas = size * scale  # 512x512 for default size 64
    img = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    s = canvas / 100.0

    # Color selection based on auth state
    if state == AuthState.GREEN:
        color = COLOR_GREEN          # #34A853 - Google Green
    elif state == AuthState.YELLOW:
        color = COLOR_YELLOW         # #FBBC05 - Google Yellow
    elif state == AuthState.RED:
        color = COLOR_RED            # #EA4335 - Google Red
    elif state == AuthState.OFFLINE:
        color = COLOR_GRAY           # #80868B - No network, status unknown
    else:  # SEARCHING
        color = COLOR_BLUE           # #4285F4 - Google Blue

    # Outer cloud geometry: bold, solid body with softened bottom corners
    # Left lobe: center (26.5, 64.0), radius 18.5
    # Center dome: center (50.0, 43.0), radius 24.5
    # Right lobe: center (73.5, 65.5), radius 17.0
    # Baseline: y_base = 82.5
    x1, y1, r1 = 26.5 * s, 64.0 * s, 18.5 * s
    x2, y2, r2 = 50.0 * s, 43.0 * s, 24.5 * s
    x3, y3, r3 = 73.5 * s, 65.5 * s, 17.0 * s
    y_base = 82.5 * s

    # Draw outer cloud body
    draw.ellipse([x1 - r1, y1 - r1, x1 + r1, y1 + r1], fill=color)
    draw.ellipse([x2 - r2, y2 - r2, x2 + r2, y2 + r2], fill=color)
    draw.ellipse([x3 - r3, y3 - r3, x3 + r3, y3 + r3], fill=color)
    draw.polygon([(x1, y1), (x2, y2), (x3, y3), (x3, y_base), (x1, y_base)], fill=color)

    # 1pt smaller inner cutout aperture
    ix1, iy1, ir1 = 37.5 * s, 65.0 * s, 7.25 * s
    ix2, iy2, ir2 = 50.0 * s, 55.0 * s, 10.5 * s
    ix3, iy3, ir3 = 62.5 * s, 66.0 * s, 6.25 * s
    iy_base = 72.5 * s

    mask = Image.new("L", (canvas, canvas), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.ellipse([ix1 - ir1, iy1 - ir1, ix1 + ir1, iy1 + ir1], fill=255)
    mdraw.ellipse([ix2 - ir2, iy2 - ir2, ix2 + ir2, iy2 + ir2], fill=255)
    mdraw.ellipse([ix3 - ir3, iy3 - ir3, ix3 + ir3, iy3 + ir3], fill=255)
    mdraw.polygon([(ix1, iy1), (ix2, iy2), (ix3, iy3), (ix3, iy_base), (ix1, iy_base)], fill=255)

    # Subtract cutout mask from alpha channel
    r, g, b, a = img.split()
    new_a = ImageChops.subtract(a, mask)
    img = Image.merge("RGBA", (r, g, b, new_a))

    # Downsample using Lanczos for razor-sharp antialiasing on high-DPI displays
    return img.resize((size, size), Image.Resampling.LANCZOS)


@functools.lru_cache(maxsize=None)
def get_tray_icon(state: AuthState, size: int = 64) -> Image.Image:
    """
    Returns the tray icon for a state, rendering each one only once.

    create_tray_icon supersamples on a 512px canvas, which is wasted work when
    the poller asks for the same state every few minutes. The returned image
    is shared between callers, so treat it as read-only.
    """
    return create_tray_icon(state, size)
