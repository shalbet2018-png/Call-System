"""Draws the app icon (green tile, white phone with a call log) as PNG, no libraries needed.
Usage: python tools/make_icon.py"""
import os
import struct
import zlib

GREEN = (15, 138, 75)
WHITE = (255, 255, 255)


def rrect(x, y, x0, y0, x1, y1, r):
    if not (x0 <= x <= x1 and y0 <= y <= y1):
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def color_at(u, v):  # u, v in 0..1
    if not rrect(u, v, 0.02, 0.02, 0.98, 0.98, 0.22):
        return None
    if rrect(u, v, 0.30, 0.16, 0.70, 0.84, 0.07):          # phone body
        if rrect(u, v, 0.35, 0.24, 0.65, 0.70, 0.02):      # screen
            for i, w in enumerate((0.22, 0.16, 0.20, 0.12)):  # call-log lines
                y = 0.31 + i * 0.10
                if 0.40 <= u <= 0.40 + w and y <= v <= y + 0.035:
                    return WHITE
            return GREEN
        if (u - 0.5) ** 2 + (v - 0.77) ** 2 <= 0.028 ** 2:  # home button
            return GREEN
        return WHITE
    return GREEN


def render(size, ss=4):
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    c = color_at((x + (sx + .5) / ss) / size, (y + (sy + .5) / ss) / size)
                    if c:
                        acc[0] += c[0]; acc[1] += c[1]; acc[2] += c[2]; acc[3] += 255
            n = ss * ss
            a = acc[3] // n
            if a:
                row += bytes([acc[0] * 255 // acc[3], acc[1] * 255 // acc[3], acc[2] * 255 // acc[3], a])
            else:
                row += bytes(4)
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
targets = {
    os.path.join(root, "desktop", "icon.png"): 256,
    os.path.join(root, "android", "app", "src", "main", "res", "mipmap-mdpi", "ic_launcher.png"): 48,
    os.path.join(root, "android", "app", "src", "main", "res", "mipmap-hdpi", "ic_launcher.png"): 72,
    os.path.join(root, "android", "app", "src", "main", "res", "mipmap-xhdpi", "ic_launcher.png"): 96,
    os.path.join(root, "android", "app", "src", "main", "res", "mipmap-xxhdpi", "ic_launcher.png"): 144,
    os.path.join(root, "android", "app", "src", "main", "res", "mipmap-xxxhdpi", "ic_launcher.png"): 192,
}
for p, s in targets.items():
    long_p = "\\\\?\\" + p if os.name == "nt" else p  # allow paths over 260 chars on Windows
    os.makedirs(os.path.dirname(long_p), exist_ok=True)
    with open(long_p, "wb") as f:
        f.write(render(s))
    print("wrote", os.path.relpath(p, root))
