"""Draw the app icons as PNGs with the standard library only: python -m voice_agent.notes_viewer.make_icons.

Opaque full-bleed squares (iOS masks the corners itself). Design: a night-blue ground with a soft glow, and seven
rounded bars in a cyan-to-magenta gradient standing in an equalizer's shape, so it reads as a voice (the bars rise and
fall like speech) and stays a plain shape at home-screen size. The bars are drawn from distance fields, so their edges
are anti-aliased without supersampling.
"""
import math
import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent / "static" / "icons"

# the ground: a vertical gradient from the top colour to the bottom one
TOP = (14, 18, 48)
BOTTOM = (44, 12, 74)
# the bars' gradient, left to right
STOPS = ((0, 229, 255), (138, 92, 255), (255, 64, 190))
GLOW = (90, 170, 255)
# the bars, as fractions of the tallest one, left to right (a waveform: rising to a peak and falling away)
HEIGHTS = (0.36, 0.60, 0.82, 1.00, 0.82, 0.60, 0.36)


def png(size, pixels):
    raw = b"".join(b"\0" + bytes(pixels[y * size * 3:(y + 1) * size * 3]) for y in range(size))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _mix(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def _bar_colour(t):
    """The gradient at t in [0, 1]: through the first stop, the middle and the last."""
    seg = min(1, int(t * 2))
    return _mix(STOPS[seg], STOPS[seg + 1], t * 2 - seg)


def _capsules(size):
    """(centre x, top y, bottom y, radius, colour) for each bar: capsules standing on the vertical middle."""
    s = size / 512.0
    width, gap, tallest = 42 * s, 24 * s, 270 * s
    x = (size - (len(HEIGHTS) * width + (len(HEIGHTS) - 1) * gap)) / 2
    mid = size / 2
    out = []
    for i, frac in enumerate(HEIGHTS):
        half = frac * tallest / 2
        out.append((x + width / 2, mid - half + width / 2, mid + half - width / 2, width / 2,
                    _bar_colour(i / (len(HEIGHTS) - 1))))
        x += width + gap
    return out, s


def draw(size):
    px = [0] * (size * size * 3)
    bars, s = _capsules(size)
    glow_reach = 26 * s
    for y in range(size):
        ground = _mix(TOP, BOTTOM, y / (size - 1))
        for x in range(size):
            # the nearest bar: its distance (negative inside) and colour
            best, colour = None, None
            for cx, ya, yb, r, col in bars:
                dy = y - min(max(y, ya), yb)
                d = math.hypot(x - cx, dy) - r
                if best is None or d < best:
                    best, colour = d, col
            # the glow falls off with distance from the bars, over the ground
            near = max(best, 0.0)
            c = _mix(ground, GLOW, 0.42 * math.exp(-near / glow_reach))
            # the bar itself, one pixel wide anti-aliased edge
            cover = min(1.0, max(0.0, 0.5 - best))
            c = _mix(c, colour, cover)
            o = (y * size + x) * 3
            px[o:o + 3] = bytes(int(round(v)) for v in c)
    return px


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size in (("icon-192.png", 192), ("icon-512.png", 512), ("apple-touch-icon.png", 180)):
        (OUT / name).write_bytes(png(size, draw(size)))
        print("wrote", OUT / name)


if __name__ == "__main__":
    main()
