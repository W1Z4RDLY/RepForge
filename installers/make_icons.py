"""Draws the RepForge icon and writes icon.png, icon.ico and icon.icns into installers/assets.

Run with the project's Python (needs numpy):  python installers/make_icons.py
"""
import os
import struct
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "assets")


def rounded_rect(x, y, x0, y0, x1, y1, r):
    cx = np.clip(x, x0 + r, x1 - r)
    cy = np.clip(y, y0 + r, y1 - r)
    return np.hypot(x - cx, y - cy) <= r


def draw(size):
    ss = 4                                   # supersampling for smooth edges
    n = size * ss
    y, x = (np.mgrid[0:n, 0:n] + 0.5) / n    # 0..1 coordinates
    img = np.zeros((n, n, 4), np.float32)

    def paint(mask, rgb):
        img[mask, :3] = np.array(rgb, np.float32) / 255
        img[mask, 3] = 1

    paint(rounded_rect(x, y, 0.04, 0.04, 0.96, 0.96, 0.2), (32, 38, 52))
    # build plate
    paint(rounded_rect(x, y, 0.14, 0.80, 0.86, 0.86, 0.02), (110, 120, 138))
    # printed part: stacked layers
    orange = (255, 128, 32)
    for i, (w, light) in enumerate([(0.52, 0), (0.46, 1), (0.40, 0), (0.34, 1)]):
        y1 = 0.79 - i * 0.075
        col = orange if not light else (255, 160, 80)
        paint(rounded_rect(x, y, 0.5 - w / 2, y1 - 0.065, 0.5 + w / 2, y1, 0.025), col)
    # nozzle: block and tip
    paint(rounded_rect(x, y, 0.36, 0.13, 0.64, 0.30, 0.03), (220, 224, 232))
    tip = (y >= 0.30) & (y <= 0.42) & (np.abs(x - 0.5) <= (0.42 - y) * 0.9 + 0.012)
    paint(tip, (220, 224, 232))

    img = img.reshape(size, ss, size, ss, 4).mean(axis=(1, 3))
    rgb = np.where(img[..., 3:] > 0, img[..., :3] / np.maximum(img[..., 3:], 1e-6), 0)
    out = np.concatenate([rgb, img[..., 3:]], axis=2)
    return (np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8)


def png_bytes(rgba):
    h, w = rgba.shape[:2]
    raw = b"".join(b"\0" + rgba[i].tobytes() for i in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def ico_bytes(pngs):
    # ICO files may hold PNG images directly (Windows Vista and later)
    head = struct.pack("<HHH", 0, 1, len(pngs))
    entries, blobs, offset = b"", b"", 6 + 16 * len(pngs)
    for size, data in pngs:
        s = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", s, s, 0, 0, 1, 32, len(data), offset)
        blobs += data
        offset += len(data)
    return head + entries + blobs


def icns_bytes(pngs):
    types = {16: b"icp4", 32: b"icp5", 64: b"icp6", 128: b"ic07", 256: b"ic08", 512: b"ic09", 1024: b"ic10"}
    body = b"".join(types[s] + struct.pack(">I", len(d) + 8) + d for s, d in pngs if s in types)
    return b"icns" + struct.pack(">I", len(body) + 8) + body


def main():
    os.makedirs(OUT, exist_ok=True)
    pngs = {s: png_bytes(draw(s)) for s in (16, 32, 48, 64, 128, 256, 512, 1024)}
    with open(os.path.join(OUT, "icon.png"), "wb") as f:
        f.write(pngs[256])
    with open(os.path.join(OUT, "icon.ico"), "wb") as f:
        f.write(ico_bytes([(s, pngs[s]) for s in (16, 32, 48, 256)]))
    with open(os.path.join(OUT, "icon.icns"), "wb") as f:
        f.write(icns_bytes([(s, pngs[s]) for s in (16, 32, 64, 128, 256, 512, 1024)]))
    print("Wrote icons to", OUT)


if __name__ == "__main__":
    main()
