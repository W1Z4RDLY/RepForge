"""STL loading (binary + ASCII) and simple model transforms."""

import math
import struct

import numpy as np


class StlError(ValueError):
    pass


def load_stl_bytes(data):
    """Return an (N, 3, 3) float64 array of triangles."""
    if len(data) < 15:
        raise StlError("file is too small to be an STL")
    # Binary STL: 80-byte header, uint32 count, 50 bytes per triangle.
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if count > 0 and 84 + count * 50 == len(data):
            return _load_binary(data, count)
    head = data[:512].lstrip().lower()
    if head.startswith(b"solid") and b"facet" in data[:4096].lower():
        tris = _load_ascii(data)
        if len(tris):
            return tris
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if count > 0 and 84 + count * 50 <= len(data):
            return _load_binary(data, count)
    raise StlError("could not read this file as an STL (binary or ASCII)")


def _load_binary(data, count):
    dtype = np.dtype([("normal", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])
    arr = np.frombuffer(data, dtype=dtype, count=count, offset=84)
    return arr["v"].astype(np.float64)


def _load_ascii(data):
    text = data.decode("ascii", errors="replace")
    verts = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("vertex"):
            parts = line.split()
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
    n = len(verts) // 3
    return np.array(verts[: n * 3], dtype=np.float64).reshape(n, 3, 3)


def load_stl(path):
    with open(path, "rb") as f:
        return load_stl_bytes(f.read())


def save_binary_stl(path, tris):
    tris = np.asarray(tris, dtype=np.float32)
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    lens = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.where(lens > 0, normals / np.maximum(lens, 1e-12), 0).astype(np.float32)
    with open(path, "wb") as f:
        f.write(b"RepForge binary STL".ljust(80, b" "))
        f.write(struct.pack("<I", len(tris)))
        rec = np.zeros(len(tris), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
        rec["n"] = normals
        rec["v"] = tris
        f.write(rec.tobytes())


def bounds(tris):
    flat = tris.reshape(-1, 3)
    return flat.min(axis=0), flat.max(axis=0)


def transform(tris, scale=1.0, rot_x=0.0, rot_y=0.0, rot_z=0.0, offset_x=0.0, offset_y=0.0):
    """Scale and rotate (degrees) a mesh, then sit it on z=0 centred at (offset_x, offset_y)."""
    t = np.asarray(tris, dtype=np.float64).reshape(-1, 3).copy()
    if isinstance(scale, (int, float)):
        scale = (scale, scale, scale)
    t *= np.asarray(scale, dtype=np.float64)

    def rot(axis, deg):
        r = math.radians(deg)
        c, s = math.cos(r), math.sin(r)
        if axis == "x":
            return np.array([[1, 0, 0], [0, c, -s], [0, s, c]])
        if axis == "y":
            return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]])
        return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])

    m = rot("z", rot_z) @ rot("y", rot_y) @ rot("x", rot_x)
    t = t @ m.T
    lo, hi = t.min(axis=0), t.max(axis=0)
    centre = (lo + hi) / 2
    t[:, 0] += offset_x - centre[0]
    t[:, 1] += offset_y - centre[1]
    t[:, 2] -= lo[2]
    return t.reshape(-1, 3, 3)
