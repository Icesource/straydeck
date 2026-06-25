#!/usr/bin/env python3
"""Generate the desktop icons with zero deps (stdlib zlib/struct only).

Produces under desktop/src-tauri/icons/:
  * icon_src.png   — 1024² colored app/Dock icon: a dark rounded tile with the
    warm attention "orb" (cockpit's --needs #ffb454). `npx tauri icon` expands
    this into the full .icns/.ico/png set.
  * tray.png       — 44² monochrome ring on transparency, a macOS TEMPLATE that
    adapts to light/dark menu bars. Used for the QUIET state.
  * tray-needs.png — 44² warm filled disc (#ff9f43). Color is the urgency cue,
    rendered NON-template so it stays orange (macOS won't color title text).
  * tray-run.png   — 44² teal ring (#56d3b6), non-template, the "running" cue.

Anti-aliasing via 4× supersampling + box downscale. Kept intentionally tiny —
the visual identity reuses the cockpit palette so the desktop "doesn't regress".
"""
import math
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ICONS = os.path.normpath(os.path.join(HERE, "..", "src-tauri", "icons"))
os.makedirs(ICONS, exist_ok=True)

SS = 4  # supersample factor


def write_png(path, w, h, rgba):
    """rgba: flat bytearray length w*h*4."""
    raw = bytearray()
    stride = w * 4
    for y in range(h):
        raw.append(0)  # filter type 0
        raw.extend(rgba[y * stride:(y + 1) * stride])
    comp = zlib.compress(bytes(raw), 9)

    def chunk(typ, data):
        return (struct.pack(">I", len(data)) + typ + data +
                struct.pack(">I", zlib.crc32(typ + data) & 0xFFFFFFFF))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)))
        f.write(chunk(b"IDAT", comp))
        f.write(chunk(b"IEND", b""))


def downscale(hi, W, H, ss):
    """Box-average a (W*ss)×(H*ss) RGBA buffer down by ss."""
    out = bytearray(W * H * 4)
    hiw = W * ss
    for y in range(H):
        for x in range(W):
            r = g = b = a = 0
            for dy in range(ss):
                base = ((y * ss + dy) * hiw + x * ss) * 4
                for dx in range(ss):
                    i = base + dx * 4
                    r += hi[i]; g += hi[i + 1]; b += hi[i + 2]; a += hi[i + 3]
            n = ss * ss
            o = (y * W + x) * 4
            out[o] = r // n; out[o + 1] = g // n
            out[o + 2] = b // n; out[o + 3] = a // n
    return out


def rounded_rect_alpha(px, py, w, h, radius):
    """Coverage 0..1 of a rounded rect for a point (analytic, crisp)."""
    # distance into the corner regions
    dx = max(radius - px, px - (w - radius), 0)
    dy = max(radius - py, py - (h - radius), 0)
    if dx <= 0 or dy <= 0:
        return 1.0
    d = math.hypot(dx, dy)
    return max(0.0, min(1.0, radius - d + 0.5))


def make_app_icon(size):
    W = H = size
    hiw = W * SS
    hih = H * SS
    hi = bytearray(hiw * hih * 4)
    # palette (cockpit)
    bg = (0x1b, 0x1b, 0x21)      # --bg-elev
    bg2 = (0x14, 0x14, 0x17)     # --bg
    orb = (0xff, 0xb4, 0x54)     # --needs
    orb_edge = (0xff, 0x9f, 0x43)
    cx, cy = hiw / 2, hih / 2
    R = hiw * 0.225              # orb radius
    radius = hiw * 0.235         # tile corner
    for y in range(hih):
        for x in range(hiw):
            cov = rounded_rect_alpha(x + 0.5, y + 0.5, hiw, hih, radius)
            i = (y * hiw + x) * 4
            if cov <= 0:
                continue
            # vertical gradient background
            t = y / hih
            br = int(bg[0] * (1 - t) + bg2[0] * t)
            bgc = int(bg[1] * (1 - t) + bg2[1] * t)
            bb = int(bg[2] * (1 - t) + bg2[2] * t)
            # orb (soft disc with a brighter rim)
            d = math.hypot(x + 0.5 - cx, y + 0.5 - cy)
            disc = max(0.0, min(1.0, R - d + 1.0))
            rim = max(0.0, 1.0 - abs(d - R * 0.82) / (R * 0.22)) if d < R else 0.0
            oc = (
                int(orb[0] * (1 - rim) + orb_edge[0] * rim),
                int(orb[1] * (1 - rim) + orb_edge[1] * rim),
                int(orb[2] * (1 - rim) + orb_edge[2] * rim),
            )
            r = int(br * (1 - disc) + oc[0] * disc)
            g = int(bgc * (1 - disc) + oc[1] * disc)
            b = int(bb * (1 - disc) + oc[2] * disc)
            hi[i] = r; hi[i + 1] = g; hi[i + 2] = b
            hi[i + 3] = int(255 * cov)
    return downscale(hi, W, H, SS)


def make_glyph(size, color, filled, alpha=255):
    """A disc (filled) or ring (outline) of `color`. color=None → white (for the
    template ring). alpha scales overall opacity."""
    W = H = size
    hiw = W * SS
    hih = H * SS
    hi = bytearray(hiw * hih * 4)
    cx, cy = hiw / 2, hih / 2
    R = hiw * 0.34
    thick = hiw * 0.12
    r, g, b = color if color else (255, 255, 255)
    for y in range(hih):
        for x in range(hiw):
            d = math.hypot(x + 0.5 - cx, y + 0.5 - cy)
            if filled:
                a = max(0.0, min(1.0, R - d + 0.5))
            else:
                a = max(0.0, min(1.0, thick / 2 - abs(d - R) + 0.5))
            if a <= 0:
                continue
            i = (y * hiw + x) * 4
            hi[i] = r; hi[i + 1] = g; hi[i + 2] = b
            hi[i + 3] = int(255 * a * (alpha / 255))
    return downscale(hi, W, H, SS)


def main():
    if "--icons-only" not in sys.argv or not os.path.exists(
            os.path.join(ICONS, "icon_src.png")):
        app = make_app_icon(1024)
        write_png(os.path.join(ICONS, "icon_src.png"), 1024, 1024, app)
        print("wrote", os.path.join(ICONS, "icon_src.png"))
    # quiet = template ring (white, adapts to light/dark); needs/run = colored.
    write_png(os.path.join(ICONS, "tray.png"), 44, 44,
              make_glyph(44, None, filled=False))
    write_png(os.path.join(ICONS, "tray-needs.png"), 44, 44,
              make_glyph(44, (0xff, 0x9f, 0x43), filled=True))
    write_png(os.path.join(ICONS, "tray-run.png"), 44, 44,
              make_glyph(44, (0x56, 0xd3, 0xb6), filled=False))
    for n in ("tray.png", "tray-needs.png", "tray-run.png"):
        print("wrote", os.path.join(ICONS, n))


if __name__ == "__main__":
    main()
