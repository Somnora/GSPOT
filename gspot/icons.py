"""Dynamic GCP-Inspired High-Fidelity Cloud Silhouette Icon Generation for G-Spot."""

from PIL import Image, ImageChops, ImageDraw
from gspot.config import (
    AuthState,
    COLOR_BLUE,
    COLOR_GREEN,
    COLOR_RED,
    COLOR_YELLOW,
)


def create_tray_icon(state: AuthState, size: int = 44) -> Image.Image:
    """
    Programmatically renders an ultra-crisp, high-fidelity GCP-inspired cloud silhouette
    icon directly in Python using Pillow.

    Designed to match macOS Human Interface Guidelines (HIG) and high-DPI system status bars:
      - 44x44 pixel Retina canvas (maps to 22x22 pt status bar height).
      - Optically balanced vertical centering aligned with macOS system menu bar icons.
      - 8x supersampling (rendered on a 352x352 canvas and downsampled via Lanczos)
        for razor-sharp vector contours and perfectly anti-aliased arcs.
      - Sleek, modern negative-space inner loop cutout inspired by cloud infrastructure aesthetics.
      - Clean, vibrant solid flat color fills:
          * Solid Green (#34A853): Both User and ADC credentials active.
          * Solid Yellow (#FBBC05): Partial authentication (only one set active).
          * Solid Red (#EA4335): Both expired or missing.
          * Solid Blue (#4285F4): Initializing / actively searching.
    """
    scale = 8
    canvas = size * scale  # 352x352
    img = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    s = canvas / 100.0

    # Color selection based on auth state
    if state == AuthState.GREEN:
        color = COLOR_GREEN          # #34A853 - Google Green
    elif state == AuthState.YELLOW:
        color = COLOR_YELLOW        # #FBBC05 - Google Yellow
    elif state == AuthState.RED:
        color = COLOR_RED           # #EA4335 - Google Red
    else:  # SEARCHING
        color = COLOR_BLUE          # #4285F4 - Google Blue

    # Vertically shifted (optically balanced with adjacent menu bar icons)
    y_offset = 6.5

    # Outer geometry: 3 mathematically balanced cloud lobes
    c_left = (32 * s, (54 + y_offset) * s, 17 * s)    # Left lobe
    c_top = (52 * s, (38 + y_offset) * s, 21.5 * s)   # Center peak lobe
    c_right = (72 * s, (56 + y_offset) * s, 15.5 * s) # Right lobe

    # Draw outer cloud body
    draw.ellipse(
        [c_left[0] - c_left[2], c_left[1] - c_left[2], c_left[0] + c_left[2], c_left[1] + c_left[2]],
        fill=color,
    )
    draw.ellipse(
        [c_top[0] - c_top[2], c_top[1] - c_top[2], c_top[0] + c_top[2], c_top[1] + c_top[2]],
        fill=color,
    )
    draw.ellipse(
        [c_right[0] - c_right[2], c_right[1] - c_right[2], c_right[0] + c_right[2], c_right[1] + c_right[2]],
        fill=color,
    )
    # Fill middle cavity and lower baseline
    draw.rectangle([c_left[0], (38 + y_offset) * s, c_right[0], (54 + y_offset + 17) * s], fill=color)

    # Modern negative-space inner loop cutout
    ic_left = (36 * s, (56 + y_offset) * s, 8 * s)
    ic_top = (51 * s, (47 + y_offset) * s, 11 * s)
    ic_right = (66 * s, (58 + y_offset) * s, 7 * s)

    mask = Image.new("L", (canvas, canvas), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.ellipse(
        [ic_left[0] - ic_left[2], ic_left[1] - ic_left[2], ic_left[0] + ic_left[2], ic_left[1] + ic_left[2]],
        fill=255,
    )
    mdraw.ellipse(
        [ic_top[0] - ic_top[2], ic_top[1] - ic_top[2], ic_top[0] + ic_top[2], ic_top[1] + ic_top[2]],
        fill=255,
    )
    mdraw.ellipse(
        [ic_right[0] - ic_right[2], ic_right[1] - ic_right[2], ic_right[0] + ic_right[2], ic_right[1] + ic_right[2]],
        fill=255,
    )
    mdraw.rectangle([ic_left[0], (47 + y_offset) * s, ic_right[0], (56 + y_offset + 8) * s], fill=255)

    # Subtract cutout mask from alpha channel
    r, g, b, a = img.split()
    new_a = ImageChops.subtract(a, mask)
    img = Image.merge("RGBA", (r, g, b, new_a))

    # Downsample using Lanczos for razor-sharp antialiasing on Retina displays
    return img.resize((size, size), Image.Resampling.LANCZOS)
