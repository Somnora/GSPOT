#!/usr/bin/env python3
"""Generates ultra-high-resolution macOS .icns and .iconset icon bundles for G-Spot."""

import math
import os
import subprocess
import sys
from PIL import Image, ImageChops, ImageDraw, ImageFilter

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


def render_app_icon(size: int = 1024) -> Image.Image:
    """Renders a high-resolution, ultra-crisp macOS app icon at the requested resolution."""
    scale = 2 if size >= 256 else 4
    canvas_size = max(size * scale, 512)
    canvas = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    s = canvas_size / 100.0

    # 1. Base Squircle geometry
    margin = canvas_size * 0.07
    box = [margin, margin, canvas_size - margin, canvas_size - margin]
    radius = canvas_size * 0.224

    # Squircle mask
    sq_mask = Image.new("L", (canvas_size, canvas_size), 0)
    sq_draw = ImageDraw.Draw(sq_mask)
    sq_draw.rounded_rectangle(box, radius=radius, fill=255)

    # Multi-layered ambient drop shadow
    shadow_mask_1 = sq_mask.filter(ImageFilter.GaussianBlur(radius=int(canvas_size * 0.045)))
    canvas.paste(Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 140)), (0, int(canvas_size * 0.03)), mask=shadow_mask_1)

    shadow_mask_2 = sq_mask.filter(ImageFilter.GaussianBlur(radius=int(canvas_size * 0.016)))
    canvas.paste(Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 180)), (0, int(canvas_size * 0.012)), mask=shadow_mask_2)

    # Tile gradient (Dark titanium slate with top-left key lighting)
    small = 64
    tile_grad = Image.new("RGBA", (small, small))
    for y in range(small):
        for x in range(small):
            t = y / (small - 1)
            t_light = max(0.0, 1.0 - math.sqrt((x / small - 0.3) ** 2 + (y / small - 0.2) ** 2) * 1.2)
            r = int(28 + 14 * t_light - 12 * t)
            g = int(32 + 16 * t_light - 14 * t)
            b = int(38 + 18 * t_light - 16 * t)
            tile_grad.putpixel((x, y), (r, g, b, 255))
    tile_bg = tile_grad.resize((canvas_size, canvas_size), Image.Resampling.BICUBIC)

    # Tile container with subtle bevel outline
    tile_img = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    tile_img.paste(tile_bg, (0, 0), mask=sq_mask)

    border_draw = ImageDraw.Draw(tile_img)
    border_draw.rounded_rectangle(box, radius=radius, outline=(255, 255, 255, 45), width=int(canvas_size * 0.006))

    canvas = Image.alpha_composite(canvas, tile_img)

    # 2. Cloud Outer Shape Geometry
    y_off = 1.0 * s
    x1, y1, r1 = 30.5 * s, (53 + y_off / s) * s, 17.5 * s
    x2, y2, r2 = 50.0 * s, (39 + y_off / s) * s, 23.0 * s
    x3, y3, r3 = 69.5 * s, (55 + y_off / s) * s, 15.5 * s
    y_base = y1 + r1

    cloud_mask = Image.new("L", (canvas_size, canvas_size), 0)
    cdraw = ImageDraw.Draw(cloud_mask)
    cdraw.ellipse([x1 - r1, y1 - r1, x1 + r1, y1 + r1], fill=255)
    cdraw.ellipse([x2 - r2, y2 - r2, x2 + r2, y2 + r2], fill=255)
    cdraw.ellipse([x3 - r3, y3 - r3, x3 + r3, y3 + r3], fill=255)
    cdraw.polygon([(x1, y1), (x2, y2), (x3, y3), (x3, y_base), (x1, y_base)], fill=255)

    # 3. Inner Loop Cutout Mask
    ix1, iy1, ir1 = 37.5 * s, (56.5 + y_off / s) * s, 8.5 * s
    ix2, iy2, ir2 = 50.0 * s, (46.5 + y_off / s) * s, 12.0 * s
    ix3, iy3, ir3 = 62.5 * s, (58.0 + y_off / s) * s, 7.0 * s
    iy_base = iy1 + ir1

    inner_mask = Image.new("L", (canvas_size, canvas_size), 0)
    idraw = ImageDraw.Draw(inner_mask)
    idraw.ellipse([ix1 - ir1, iy1 - ir1, ix1 + ir1, iy1 + ir1], fill=255)
    idraw.ellipse([ix2 - ir2, iy2 - ir2, ix2 + ir2, iy2 + ir2], fill=255)
    idraw.ellipse([ix3 - ir3, iy3 - ir3, ix3 + ir3, iy3 + ir3], fill=255)
    idraw.polygon([(ix1, iy1), (ix2, iy2), (ix3, iy3), (ix3, iy_base), (ix1, iy_base)], fill=255)

    cloud_shape_mask = ImageChops.subtract(cloud_mask, inner_mask)

    # 4. Volumetric Ambient Green Backlight Glow
    glow_mask = cloud_mask.filter(ImageFilter.GaussianBlur(radius=int(canvas_size * 0.08)))
    canvas.paste(Image.new("RGBA", (canvas_size, canvas_size), (40, 225, 95, 120)), (0, int(canvas_size * 0.01)), mask=glow_mask)

    # 5. Emerald Gradient for Cloud Ribbon Body
    cg_small = Image.new("RGBA", (small, small))
    for y in range(small):
        for x in range(small):
            t = (x * 0.4 + y * 0.6) / (small - 1)
            r = int(75 - 50 * t)
            g = int(235 - 85 * t)
            b = int(120 - 75 * t)
            cg_small.putpixel((x, y), (r, g, b, 255))
    cloud_grad = cg_small.resize((canvas_size, canvas_size), Image.Resampling.BICUBIC)

    # Cloud Drop Shadow
    cloud_shadow = cloud_shape_mask.filter(ImageFilter.GaussianBlur(radius=int(canvas_size * 0.022)))
    canvas.paste(Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 190)), (0, int(canvas_size * 0.014)), mask=cloud_shadow)

    # Paste Cloud Body
    canvas.paste(cloud_grad, (0, 0), mask=cloud_shape_mask)

    # Subtle specular highlight on top rim of cloud
    cloud_outline = ImageChops.subtract(cloud_shape_mask, cloud_shape_mask.filter(ImageFilter.GaussianBlur(radius=int(canvas_size * 0.003))))
    canvas.paste(Image.new("RGBA", (canvas_size, canvas_size), (255, 255, 255, 110)), (0, 0), mask=cloud_outline)

    # 6. Central 'G-Spot' Pulse Core
    spot_x, spot_y = 50.0 * s, (56.0 + y_off / s) * s
    spot_r = 5.2 * s

    # Outer Pulse Ring
    pulse_mask = Image.new("L", (canvas_size, canvas_size), 0)
    pd = ImageDraw.Draw(pulse_mask)
    pd.ellipse([spot_x - spot_r * 2.5, spot_y - spot_r * 2.5, spot_x + spot_r * 2.5, spot_y + spot_r * 2.5], outline=255, width=int(s * 0.4))
    pulse_mask = pulse_mask.filter(ImageFilter.GaussianBlur(radius=int(canvas_size * 0.004)))
    canvas.paste(Image.new("RGBA", (canvas_size, canvas_size), (52, 240, 120, 100)), (0, 0), mask=pulse_mask)

    # Spot Radiant Glow
    spot_glow_mask = Image.new("L", (canvas_size, canvas_size), 0)
    sp_draw = ImageDraw.Draw(spot_glow_mask)
    sp_draw.ellipse([spot_x - spot_r * 2.6, spot_y - spot_r * 2.6, spot_x + spot_r * 2.6, spot_y + spot_r * 2.6], fill=220)
    spot_glow_mask = spot_glow_mask.filter(ImageFilter.GaussianBlur(radius=int(canvas_size * 0.032)))
    canvas.paste(Image.new("RGBA", (canvas_size, canvas_size), (65, 255, 135, 230)), (0, 0), mask=spot_glow_mask)

    # Spot Solid Core
    spot_disk_mask = Image.new("L", (canvas_size, canvas_size), 0)
    sp_draw = ImageDraw.Draw(spot_disk_mask)
    sp_draw.ellipse([spot_x - spot_r, spot_y - spot_r, spot_x + spot_r, spot_y + spot_r], fill=255)
    canvas.paste(Image.new("RGBA", (canvas_size, canvas_size), (245, 255, 248, 255)), (0, 0), mask=spot_disk_mask)

    # Spot Crisp White Rim
    spot_rim_mask = Image.new("L", (canvas_size, canvas_size), 0)
    srd = ImageDraw.Draw(spot_rim_mask)
    srd.ellipse([spot_x - spot_r, spot_y - spot_r, spot_x + spot_r, spot_y + spot_r], outline=255, width=int(s * 0.45))
    canvas.paste(Image.new("RGBA", (canvas_size, canvas_size), (255, 255, 255, 230)), (0, 0), mask=spot_rim_mask)

    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def main():
    iconset_dir = "assets/G-Spot.iconset"
    os.makedirs(iconset_dir, exist_ok=True)
    os.makedirs("assets", exist_ok=True)

    sizes = [
        (16, "icon_16x16.png"),
        (32, "icon_16x16@2x.png"),
        (32, "icon_32x32.png"),
        (64, "icon_32x32@2x.png"),
        (128, "icon_128x128.png"),
        (256, "icon_128x128@2x.png"),
        (256, "icon_256x256.png"),
        (512, "icon_256x256@2x.png"),
        (512, "icon_512x512.png"),
        (1024, "icon_512x512@2x.png"),
    ]

    print("Rendering high-resolution macOS iconset...")
    for size, filename in sizes:
        icon_img = render_app_icon(size)
        icon_img.save(os.path.join(iconset_dir, filename))
        print(f"  ✓ Rendered {filename} ({size}x{size})")

    # Master standalone logo
    master_logo = render_app_icon(1024)
    master_logo.save("assets/logo.png")
    print("  ✓ Saved assets/logo.png (1024x1024)")

    # Run iconutil on macOS to generate .icns
    icns_path = "assets/icon.icns"
    if subprocess.run(["iconutil", "-c", "icns", iconset_dir, "-o", icns_path]).returncode == 0:
        print(f"Generated {icns_path} successfully.")
    else:
        print("Failed to run iconutil.")


if __name__ == "__main__":
    main()
