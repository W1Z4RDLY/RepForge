"""Extract extrusion segments from G-code for the layer preview.

Binary format served to the browser (little endian):
  uint32 n_segments, uint32 n_layers
  float32 layer_z[n_layers]
  uint32  layer_start[n_layers]     (index of first segment of each layer)
  float32 coords[n_segments * 6]    (x0 y0 z0 x1 y1 z1)
  uint8   types[n_segments]
"""

import struct

import numpy as np

TYPE_CODES = {
    "WALL-OUTER": 1, "EXTERNAL PERIMETER": 1, "OUTER WALL": 1,
    "WALL-INNER": 2, "PERIMETER": 2, "OVERHANG PERIMETER": 2, "INNER WALL": 2,
    "FILL": 3, "INTERNAL INFILL": 3, "INFILL": 3,
    "SKIN": 4, "SOLID INFILL": 4, "TOP SOLID INFILL": 4, "BRIDGE INFILL": 4, "TOP/BOTTOM": 4,
    "SKIRT": 5, "SKIRT/BRIM": 5, "BRIM": 5,
    "SUPPORT": 6, "SUPPORT MATERIAL": 6, "SUPPORT-INTERFACE": 6, "SUPPORT MATERIAL INTERFACE": 6,
}


def _type_code(name):
    name = name.strip().upper()
    if name in TYPE_CODES:
        return TYPE_CODES[name]
    if name.startswith("SUPPORT"):
        return 6
    return 7


def extract(gcode_text, max_segments=3_000_000):
    x = y = z = 0.0
    e = 0.0
    absolute = True
    e_abs = True
    kind = 7
    segs = []      # (x0, y0, x1, y1, z, type)
    for raw in gcode_text.splitlines():
        if not raw:
            continue
        c = raw[0]
        if c == ";":
            if raw.startswith(";TYPE:"):
                kind = _type_code(raw[6:])
            continue
        line = raw.split(";", 1)[0]
        if "(" in line:
            line = line.split("(", 1)[0]
        parts = line.split()
        if not parts:
            continue
        cmd = parts[0].upper()
        if cmd in ("G0", "G1", "G00", "G01"):
            nx, ny, nz = x, y, z
            de = 0.0
            has_e = False
            for p in parts[1:]:
                L = p[0].upper()
                try:
                    v = float(p[1:])
                except ValueError:
                    continue
                if L == "X":
                    nx = v if absolute else x + v
                elif L == "Y":
                    ny = v if absolute else y + v
                elif L == "Z":
                    nz = v if absolute else z + v
                elif L in "EAB":
                    has_e = True
                    if e_abs:
                        de = v - e
                        e = v
                    else:
                        de = v
            if has_e and de > 0 and (nx != x or ny != y) and len(segs) < max_segments:
                segs.append((x, y, nx, ny, nz, kind))
            x, y, z = nx, ny, nz
        elif cmd == "G90":
            absolute = True
            e_abs = True
        elif cmd == "G91":
            absolute = False
            e_abs = False
        elif cmd == "M82":
            e_abs = True
        elif cmd == "M83":
            e_abs = False
        elif cmd == "G92":
            for p in parts[1:]:
                L = p[0].upper()
                try:
                    v = float(p[1:]) if len(p) > 1 else 0.0
                except ValueError:
                    continue
                if L in "EAB":
                    e = v
                elif L == "X":
                    x = v
                elif L == "Y":
                    y = v
                elif L == "Z":
                    z = v
    return segs


def to_binary(segs):
    if not segs:
        return struct.pack("<II", 0, 0)
    arr = np.array(segs, dtype=np.float64)
    zs = np.round(arr[:, 4], 3)
    layer_z, layer_idx = np.unique(zs, return_inverse=True)
    order = np.argsort(layer_idx, kind="stable")
    arr = arr[order]
    layer_idx = layer_idx[order]
    n = len(arr)
    starts = np.searchsorted(layer_idx, np.arange(len(layer_z)))
    coords = np.empty((n, 6), dtype=np.float32)
    coords[:, 0] = arr[:, 0]
    coords[:, 1] = arr[:, 1]
    coords[:, 2] = arr[:, 4]
    coords[:, 3] = arr[:, 2]
    coords[:, 4] = arr[:, 3]
    coords[:, 5] = arr[:, 4]
    types = arr[:, 5].astype(np.uint8)
    return (struct.pack("<II", n, len(layer_z)) + layer_z.astype(np.float32).tobytes()
            + starts.astype(np.uint32).tobytes() + coords.tobytes() + types.tobytes())
