"""A compact, dependable slicer: STL triangles -> layered toolpaths -> G-code.

Features: perimeters, rectilinear sparse infill, solid top/bottom skins,
skirt, brim, retraction, minimum layer time cooling, part fan control.
Coordinates are in millimetres with the origin at the centre of the bed,
which is how the Replicator family positions its axes after homing.
"""

import math
import time
from dataclasses import dataclass, asdict, fields

import numpy as np
import pyclipper

from . import stl as stlmod

SCALE = 1000.0  # clipper works in integer microns


@dataclass
class SliceSettings:
    layer_height: float = 0.2
    first_layer_height: float = 0.3
    nozzle_diameter: float = 0.4
    extrusion_width: float = 0.45
    first_layer_width: float = 0.5
    filament_diameter: float = 1.75
    extrusion_multiplier: float = 1.0
    perimeters: int = 2
    top_layers: int = 4
    bottom_layers: int = 3
    infill_density: float = 0.20     # 0..1
    infill_angle: float = 45.0
    infill_overlap: float = 0.15     # fraction of extrusion width
    print_speed: float = 40.0        # mm/s, infill
    perimeter_speed: float = 30.0
    outer_perimeter_speed: float = 25.0
    solid_speed: float = 30.0
    first_layer_speed: float = 15.0
    travel_speed: float = 100.0
    z_speed: float = 15.0
    retract_length: float = 1.0
    retract_speed: float = 25.0
    retract_min_travel: float = 1.5
    extruder_temp: int = 220
    bed_temp: int = 110
    skirt_loops: int = 2
    skirt_distance: float = 4.0
    brim_loops: int = 0
    fan_enabled: bool = False
    fan_layer: int = 2
    min_layer_time: float = 8.0
    min_print_speed: float = 8.0
    z_offset: float = 0.0
    prime_line: bool = True
    # support material
    support_enabled: bool = False
    support_buildplate_only: bool = False   # never rest support on top of the model
    support_angle: float = 55.0             # overhangs steeper than this (from vertical) get support
    support_density: float = 0.15           # 0..1
    support_xy_gap: float = 0.7             # mm between support and model walls
    support_z_gap_layers: int = 1           # empty layers between support and model
    support_interface_layers: int = 2       # dense layers directly under the model
    support_speed: float = 40.0
    tool: int = 0

    @classmethod
    def from_dict(cls, d):
        names = {f.name: f for f in fields(cls)}
        kwargs = {}
        for k, v in (d or {}).items():
            if k in names and v is not None and v != "":
                typ = names[k].type
                typ = {"int": int, "float": float, "bool": bool}.get(typ, typ) if isinstance(typ, str) else typ
                if typ is bool:
                    kwargs[k] = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
                elif typ is int:
                    kwargs[k] = int(float(v))
                else:
                    kwargs[k] = float(v)
        return cls(**kwargs)

    def to_dict(self):
        return asdict(self)


class SliceCancelled(Exception):
    pass


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def _to_int(paths):
    return [[(int(round(x * SCALE)), int(round(y * SCALE))) for x, y in p] for p in paths]


def _offset(paths, delta_mm, join=pyclipper.JT_MITER):
    if not paths:
        return []
    pco = pyclipper.PyclipperOffset(2.0, 0.25 * SCALE / 100)
    pco.AddPaths(paths, join, pyclipper.ET_CLOSEDPOLYGON)
    return pco.Execute(delta_mm * SCALE)


def _clip(subject, clip, op):
    if not subject:
        return []
    if not clip:
        if op in (pyclipper.CT_DIFFERENCE, pyclipper.CT_UNION, pyclipper.CT_XOR):
            return subject
        return []
    pc = pyclipper.Pyclipper()
    try:
        pc.AddPaths(subject, pyclipper.PT_SUBJECT, True)
        pc.AddPaths(clip, pyclipper.PT_CLIP, True)
    except pyclipper.ClipperException:
        return subject if op != pyclipper.CT_INTERSECTION else []
    return pc.Execute(op, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)


def _intersect(a, b):
    return _clip(a, b, pyclipper.CT_INTERSECTION)


def _difference(a, b):
    return _clip(a, b, pyclipper.CT_DIFFERENCE)


def _union(a, b=None):
    paths = list(a) + list(b or [])
    if not paths:
        return []
    pc = pyclipper.Pyclipper()
    try:
        pc.AddPaths(paths, pyclipper.PT_SUBJECT, True)
    except pyclipper.ClipperException:
        return []
    return pc.Execute(pyclipper.CT_UNION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)


def _drop_small(paths, min_area_mm2):
    """Remove islands whose outer contour is below a minimum area."""
    min_area = min_area_mm2 * SCALE * SCALE
    out = []
    for isl in _islands(paths):
        if abs(pyclipper.Area(isl[0])) >= min_area:
            out.extend(isl)
    return out


def _islands(paths):
    """Split a polygon set into islands: [outer, hole, hole, ...] lists."""
    if not paths:
        return []
    pc = pyclipper.Pyclipper()
    try:
        pc.AddPaths(paths, pyclipper.PT_SUBJECT, True)
    except pyclipper.ClipperException:
        return []
    tree = pc.Execute2(pyclipper.CT_UNION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
    out = []

    def walk(node):
        for child in node.Childs:
            if not child.IsHole:
                island = [child.Contour] + [h.Contour for h in child.Childs]
                out.append(island)
                for h in child.Childs:
                    walk(h)

    walk(tree)
    return out


# ---------------------------------------------------------------------------
# Mesh -> layer polygons
# ---------------------------------------------------------------------------

def _index_mesh(tris):
    verts = tris.reshape(-1, 3)
    q = np.round(verts * 1e4).astype(np.int64)
    uniq, inverse = np.unique(q, axis=0, return_inverse=True)
    faces = inverse.reshape(-1, 3)
    points = uniq.astype(np.float64) / 1e4
    # drop degenerate faces
    good = (faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])
    return points, _repair(faces[good])


def _repair(faces):
    """Light mesh repair: drop duplicate faces and stray internal walls.

    A face with two or more edges shared by more than two faces is almost
    always an internal wall left over from a bad boolean union; it would
    otherwise cut a chord across every slice.
    """
    if len(faces) == 0:
        return faces
    _, first = np.unique(np.sort(faces, axis=1), axis=0, return_index=True)
    faces = faces[np.sort(first)]
    n = len(faces)
    for _ in range(4):
        e = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
        _, inv, cnt = np.unique(e, axis=0, return_inverse=True, return_counts=True)
        over = (cnt[inv.ravel()] > 2).reshape(3, -1).sum(axis=0)
        drop = over >= 2
        if not drop.any() or drop.all():
            break
        faces = faces[~drop]
    return faces


def _slice_layer(points, faces, fz, z):
    """Return closed loops (lists of (x, y) in mm) where the plane z cuts the mesh."""
    zv = fz  # (F, 3) z of each face vertex
    above = zv > z
    n_above = above.sum(axis=1)
    sel = (n_above == 1) | (n_above == 2)
    if not sel.any():
        return []
    f = faces[sel]
    ab = above[sel]
    # For each selected face find the two edges that cross the plane.
    edges = np.stack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]], axis=1)   # (S, 3, 2)
    abe = np.stack([ab[:, [0, 1]], ab[:, [1, 2]], ab[:, [2, 0]]], axis=1)  # (S, 3, 2)
    crosses = abe[:, :, 0] != abe[:, :, 1]                                # (S, 3)
    # Orientation: walk the face's crossing edges in a consistent order so that
    # loops come out with consistent direction (helps with even-odd anyway).
    idx = np.argsort(~crosses, axis=1, kind="stable")[:, :2]              # first two crossing edges
    rows = np.arange(len(f))[:, None]
    e2 = edges[rows, idx]                                                 # (S, 2, 2) vertex ids
    lo = np.minimum(e2[:, :, 0], e2[:, :, 1])
    hi = np.maximum(e2[:, :, 0], e2[:, :, 1])
    nv = len(points)
    keys = lo * nv + hi                                                   # (S, 2) edge keys
    pa = points[e2[:, :, 0]]
    pb = points[e2[:, :, 1]]
    dz = pb[:, :, 2] - pa[:, :, 2]
    dz = np.where(np.abs(dz) < 1e-12, 1e-12, dz)
    t = (z - pa[:, :, 2]) / dz
    xy = pa[:, :, :2] + (pb[:, :, :2] - pa[:, :, :2]) * t[:, :, None]     # (S, 2, 2)

    # Chain segments through shared mesh edges.
    # Chain segments into loops.  Nodes are mesh edges (exact topology, no
    # floating-point matching); each segment is used exactly once, so on a
    # watertight mesh (every node of even degree) every walk closes.
    key_pts = {}
    adj = {}
    seg_a = keys[:, 0].tolist()
    seg_b = keys[:, 1].tolist()
    xy_l = xy.tolist()
    for i in range(len(seg_a)):
        a, b = seg_a[i], seg_b[i]
        if a == b:
            continue
        key_pts[a] = xy_l[i][0]
        key_pts[b] = xy_l[i][1]
        adj.setdefault(a, []).append(i)
        adj.setdefault(b, []).append(i)

    used = [False] * len(seg_a)
    loops, chains = [], []
    # Walk from odd-degree nodes first (Euler-path style) so stray open
    # pieces don't swallow parts of real outlines.
    starts = [(k, si) for k, lst in adj.items() if len(lst) % 2 for si in lst]
    starts += [(None, i) for i in range(len(seg_a))]
    for node, i0 in starts:
        if used[i0] or seg_a[i0] == seg_b[i0]:
            continue
        used[i0] = True
        if node is not None and seg_b[i0] == node:
            start, cur = seg_b[i0], seg_a[i0]
        else:
            start, cur = seg_a[i0], seg_b[i0]
        chain = [start]
        closed = False
        while True:
            if cur == start:
                closed = True
                break
            chain.append(cur)
            nxt = None
            for si in adj[cur]:
                if not used[si]:
                    nxt = si
                    break
            if nxt is None:
                break
            used[nxt] = True
            cur = seg_b[nxt] if seg_a[nxt] == cur else seg_a[nxt]
        pts = [key_pts[k] for k in chain]
        if closed:
            if len(pts) >= 3:
                loops.append(pts)
        else:
            chains.append(pts)
    if chains:
        loops.extend(_stitch_chains(chains))
    return loops


def _stitch_chains(chains, tol=1.0):
    """Join open chains (from meshes with holes) end-to-start, then close them."""
    out = []
    chains = [c for c in chains if len(c) >= 2]
    while chains:
        cur = chains.pop()
        merged = True
        while merged and chains:
            merged = False
            ex, ey = cur[-1]
            best, best_d, best_rev = None, tol * tol, False
            for j, c in enumerate(chains):
                d0 = (c[0][0] - ex) ** 2 + (c[0][1] - ey) ** 2
                d1 = (c[-1][0] - ex) ** 2 + (c[-1][1] - ey) ** 2
                if d0 < best_d:
                    best, best_d, best_rev = j, d0, False
                if d1 < best_d:
                    best, best_d, best_rev = j, d1, True
            if best is not None:
                c = chains.pop(best)
                cur = cur + (c[::-1] if best_rev else c)
                merged = True
        gx = cur[0][0] - cur[-1][0]
        gy = cur[0][1] - cur[-1][1]
        if len(cur) >= 3 and gx * gx + gy * gy < 4.0:
            out.append(cur)
    return out


def _loops_to_area(loops):
    if not loops:
        return []
    ints = _to_int(loops)
    ints = [pyclipper.CleanPolygon(p, 2.0) for p in ints]
    ints = [p for p in ints if len(p) >= 3]
    if not ints:
        return []
    pc = pyclipper.Pyclipper()
    for p in ints:
        try:
            pc.AddPath(p, pyclipper.PT_SUBJECT, True)
        except pyclipper.ClipperException:
            pass
    try:
        res = pc.Execute(pyclipper.CT_UNION, pyclipper.PFT_EVENODD, pyclipper.PFT_EVENODD)
    except pyclipper.ClipperException:
        return []
    return [p for p in pyclipper.SimplifyPolygons(res, pyclipper.PFT_NONZERO) if len(p) >= 3]


# ---------------------------------------------------------------------------
# Infill
# ---------------------------------------------------------------------------

def _line_fill(region, spacing_mm, angle_deg, phase=0.0):
    """Clip parallel lines against region; returns list of 2-point int paths."""
    if not region or spacing_mm <= 0:
        return []
    pts = np.array([pt for p in region for pt in p], dtype=np.float64)
    if len(pts) == 0:
        return []
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    # rotate region points into the line frame (lines run along local x)
    rx = pts[:, 0] * c + pts[:, 1] * s
    ry = -pts[:, 0] * s + pts[:, 1] * c
    sp = spacing_mm * SCALE
    y0 = math.floor((ry.min() - phase * sp) / sp) * sp + phase * sp
    y1 = ry.max()
    xa, xb = rx.min() - sp, rx.max() + sp
    lines = []
    y = y0
    while y <= y1:
        p1 = (xa * c - y * s, xa * s + y * c)
        p2 = (xb * c - y * s, xb * s + y * c)
        lines.append([(int(p1[0]), int(p1[1])), (int(p2[0]), int(p2[1]))])
        y += sp
    if not lines:
        return []
    pc = pyclipper.Pyclipper()
    try:
        pc.AddPaths(lines, pyclipper.PT_SUBJECT, False)
        pc.AddPaths(region, pyclipper.PT_CLIP, True)
        tree = pc.Execute2(pyclipper.CT_INTERSECTION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
    except pyclipper.ClipperException:
        return []
    segs = pyclipper.OpenPathsFromPolyTree(tree)
    min_len = 0.2 * SCALE
    out = []
    for sg in segs:
        if len(sg) >= 2:
            (x1, y1_), (x2, y2) = sg[0], sg[-1]
            if math.hypot(x2 - x1, y2 - y1_) >= min_len:
                out.append([sg[0], sg[-1]])
    return out


# ---------------------------------------------------------------------------
# Path ordering
# ---------------------------------------------------------------------------

class Path:
    __slots__ = ("pts", "closed", "kind", "speed", "width")

    def __init__(self, pts, closed, kind, speed, width):
        self.pts = pts          # list of (x, y) in mm
        self.closed = closed
        self.kind = kind
        self.speed = speed
        self.width = width


def _order_paths(paths, start):
    """Greedy nearest-neighbour ordering. Reverses open paths / rotates loops."""
    loops = [p for p in paths if p.closed]
    opens = [p for p in paths if not p.closed]
    ordered = []
    cx, cy = start
    # closed loops (usually few): pick nearest loop and start at its nearest vertex
    while loops:
        best_i, best_d, best_rot = 0, float("inf"), 0
        for i, p in enumerate(loops):
            arr = np.asarray(p.pts)
            d = (arr[:, 0] - cx) ** 2 + (arr[:, 1] - cy) ** 2
            j = int(np.argmin(d))
            if d[j] < best_d:
                best_i, best_d, best_rot = i, d[j], j
        p = loops.pop(best_i)
        if best_rot:
            p.pts = p.pts[best_rot:] + p.pts[:best_rot]
        cx, cy = p.pts[0]
        ordered.append(p)
    # open paths (infill lines, can be thousands): vectorised greedy search
    if opens:
        starts = np.array([p.pts[0] for p in opens], dtype=np.float64)
        ends = np.array([p.pts[-1] for p in opens], dtype=np.float64)
        used = np.zeros(len(opens), dtype=bool)
        for _ in range(len(opens)):
            d0 = (starts[:, 0] - cx) ** 2 + (starts[:, 1] - cy) ** 2
            d1 = (ends[:, 0] - cx) ** 2 + (ends[:, 1] - cy) ** 2
            d0[used] = np.inf
            d1[used] = np.inf
            i0, i1 = int(np.argmin(d0)), int(np.argmin(d1))
            if d0[i0] <= d1[i1]:
                i, rev = i0, False
            else:
                i, rev = i1, True
            used[i] = True
            p = opens[i]
            if rev:
                p.pts = p.pts[::-1]
            cx, cy = p.pts[-1]
            ordered.append(p)
    return ordered


def _int_path_to_mm(p):
    return [(x / SCALE, y / SCALE) for x, y in p]


# ---------------------------------------------------------------------------
# Support material
# ---------------------------------------------------------------------------

def _overhangs(areas, heights, s, open_slivers=False):
    """Per layer: the parts of a layer that the layer below can't hold up.

    On curved undersides each layer's overhang is only a thin sliver; those
    must be kept for support generation (stacked together they cover the
    whole underside).  `open_slivers` drops them, for the "needs support?" hint.
    """
    w = s.extrusion_width
    angle = max(0.0, min(89.0, s.support_angle))
    out = [[]]
    for i in range(1, len(areas)):
        if not areas[i]:
            out.append([])
            continue
        allowed = heights[i] * math.tan(math.radians(angle))
        below = _offset(areas[i - 1], allowed) if areas[i - 1] else []
        ov = _difference(areas[i], below)
        if ov:
            if open_slivers:
                ov = _offset(_offset(ov, -w * 0.5), w * 0.5)
                ov = _drop_small(ov, max(1.0, (2 * w) ** 2))
            else:
                ov = _drop_small(ov, 0.05)   # numerical specks only
                if ov:
                    # The angle allowance decides *whether* something overhangs;
                    # the support must cover the whole strip back to the layer
                    # below, or stacked slivers form rings with gaps between them.
                    full = _difference(_intersect(_offset(ov, allowed + 0.05), areas[i]), areas[i - 1])
                    # grow slightly so neighbouring layers' strips overlap and
                    # merge, but never past the edge of the part itself
                    ov = _intersect(_offset(full, 0.05), areas[i]) if full else ov
        out.append(ov)
    return out


def _generate_support(areas, heights, s, report=None):
    """Returns (support, interface) region lists, one entry per layer.

    Overhang regions are projected straight down to the bed.  Columns keep
    an XY gap from the model and leave `support_z_gap_layers` empty layers
    under (and, when resting on the model, above) the part so they snap off.
    """
    n = len(areas)
    ov = _overhangs(areas, heights, s)
    g = max(0, int(s.support_z_gap_layers))
    k_int = max(0, int(s.support_interface_layers))
    gap_model = [_offset(a, s.support_xy_gap) if a else [] for a in areas]

    support = [[] for _ in range(n)]
    carry = []
    for i in range(n - 1, -1, -1):
        src = i + 1 + g
        if src < n and ov[src]:
            carry = _union(carry, ov[src])
        if not carry:
            continue
        reg = _difference(carry, gap_model[i])
        # leave a gap above any model surface the support stands on
        for j in range(max(0, i - g), i):
            if areas[j]:
                reg = _difference(reg, areas[j])
        if reg:
            # drop pieces too thin or small to print as support
            w = s.extrusion_width
            reg = _offset(_offset(reg, -w * 0.5), w * 0.5)
            reg = _drop_small(reg, (2 * w) ** 2)
        support[i] = reg
        # what is blocked by the model can't continue further down
        carry = _difference(carry, areas[i]) if areas[i] else carry
        if report and i % 10 == 0:
            report(i, n)

    if s.support_buildplate_only:
        shadow = []
        for i in range(n):
            if support[i] and shadow:
                support[i] = _difference(support[i], _offset(shadow, s.support_xy_gap))
            if areas[i]:
                shadow = _union(shadow, areas[i])

    interface = [[] for _ in range(n)]
    if k_int:
        for i in range(n):
            if not support[i]:
                continue
            above = []
            for j in range(i + 1 + g, min(n, i + 1 + g + k_int)):
                if areas[j]:
                    above.extend(areas[j])
            if above:
                interface[i] = _intersect(support[i], _union(above))
    return support, interface, ov


# ---------------------------------------------------------------------------
# Main slicing pipeline
# ---------------------------------------------------------------------------

class SliceResult:
    def __init__(self):
        self.gcode = ""
        self.layer_count = 0
        self.est_seconds = 0.0
        self.filament_mm = 0.0
        self.bounds = None
        self.warnings = []

    def summary(self):
        grams = self.filament_mm * math.pi * (1.75 / 2) ** 2 / 1000.0 * 1.1  # ~1.1 g/cm3 avg (PLA 1.24, ABS 1.04)
        return {
            "layers": self.layer_count,
            "est_seconds": round(self.est_seconds),
            "filament_mm": round(self.filament_mm, 1),
            "filament_g": round(grams, 1),
            "warnings": self.warnings,
        }


def slice_mesh(tris, settings, machine, name="model", progress=None, cancel=None):
    """Slice a mesh already positioned on the bed (z >= 0, origin at bed centre)."""
    t0 = time.time()
    s = settings
    result = SliceResult()
    tris = np.asarray(tris, dtype=np.float64)
    if len(tris) == 0:
        raise ValueError("model has no triangles")
    lo, hi = stlmod.bounds(tris)
    result.bounds = (lo.tolist(), hi.tolist())
    bx, by, bz = machine.bed_size
    if lo[0] < -bx / 2 - 0.01 or hi[0] > bx / 2 + 0.01 or lo[1] < -by / 2 - 0.01 or hi[1] > by / 2 + 0.01:
        result.warnings.append("Model extends beyond the build plate (%.0f x %.0f mm)." % (bx, by))
    if hi[2] > bz:
        result.warnings.append("Model is taller than the printer's %.0f mm build height." % bz)

    def report(frac, msg):
        if progress:
            progress(frac, msg)
        if cancel and cancel():
            raise SliceCancelled()

    report(0.01, "Indexing mesh")
    points, faces = _index_mesh(tris)
    fz = points[faces][:, :, 2]
    fz_min = fz.min(axis=1)
    fz_max = fz.max(axis=1)
    order = np.argsort(fz_min)
    faces = faces[order]
    fz = fz[order]
    fz_min = fz_min[order]
    fz_max = fz_max[order]

    # layer heights
    layer_tops = []
    z = s.first_layer_height
    while z <= hi[2] + 1e-6 or not layer_tops:
        layer_tops.append(z)
        z += s.layer_height
    if hi[2] - layer_tops[-1] > s.layer_height * 0.5:
        layer_tops.append(layer_tops[-1] + s.layer_height)
    n = len(layer_tops)
    heights = [layer_tops[0]] + [layer_tops[i] - layer_tops[i - 1] for i in range(1, n)]

    # --- 1. slice every layer into polygon areas
    areas = []
    for i in range(n):
        zc = layer_tops[i] - heights[i] / 2.0 + 1.7e-6   # tiny nudge avoids exact vertex hits
        hi_i = np.searchsorted(fz_min, zc, side="right")
        cand = slice(0, hi_i)
        mask = fz_max[cand] > zc
        loops = _slice_layer(points, faces[cand][mask], fz[cand][mask], zc)
        areas.append(_loops_to_area(loops))
        if i % 5 == 0:
            report(0.02 + 0.38 * i / n, "Slicing layer %d/%d" % (i + 1, n))

    # trim trailing empty layers
    while areas and not areas[-1]:
        areas.pop()
        layer_tops.pop()
        heights.pop()
    n = len(areas)
    if n == 0:
        raise ValueError("Slicing produced no layers - is the model watertight and above the bed?")
    result.layer_count = n

    # --- 2. perimeters and infill areas
    w = s.extrusion_width
    perims = []    # per layer: list of (island_index, loop_index, int path)
    inner = []     # per layer: infill area (int paths)
    for i in range(n):
        wi = s.first_layer_width if i == 0 else w
        lp = []
        layer_inner = []
        for isl in _islands(areas[i]):
            loops_for_island = []
            cur = isl
            last = None
            for k in range(max(0, s.perimeters)):
                off = _offset(cur, -(wi / 2.0 if k == 0 else wi))
                if not off:
                    break
                loops_for_island.append(off)
                cur = off
                last = off
            lp.append(loops_for_island)
            if s.perimeters == 0:
                layer_inner.extend(isl)
            elif last:
                layer_inner.extend(_offset(last, -(wi / 2.0) + s.infill_overlap * wi))
        perims.append(lp)
        inner.append(_union(layer_inner))
        if i % 5 == 0:
            report(0.40 + 0.20 * i / n, "Perimeters %d/%d" % (i + 1, n))

    # --- 3. solid skins (top/bottom)
    solid = []
    for i in range(n):
        if not inner[i]:
            solid.append([])
            continue
        if i < s.bottom_layers or i >= n - s.top_layers:
            solid.append(inner[i])
            continue
        sol = []
        if s.top_layers > 0:
            cover = areas[i + 1]
            for j in range(i + 2, min(n, i + s.top_layers + 1)):
                cover = _intersect(cover, areas[j])
            sol.extend(_difference(inner[i], cover))
        if s.bottom_layers > 0:
            support = areas[i - 1]
            for j in range(max(0, i - s.bottom_layers), i - 1):
                support = _intersect(support, areas[j])
            sol.extend(_difference(inner[i], support))
        if sol:
            sol = _union(sol)
            # grow slightly so skins anchor into the walls, then clip back
            sol = _intersect(_offset(_offset(sol, -w * 0.5), w * 1.5), inner[i])
            sol = _drop_small(sol, (w * 2) ** 2)
        solid.append(sol)
        if i % 5 == 0:
            report(0.60 + 0.15 * i / n, "Top/bottom skins %d/%d" % (i + 1, n))

    # --- 3b. support material
    support = [[] for _ in range(n)]
    interface = [[] for _ in range(n)]
    if s.support_enabled:
        report(0.75, "Generating support")
        support, interface, _ = _generate_support(
            areas, heights, s, lambda i, nn: report(0.75 + 0.05 * (nn - i) / nn, "Support %d/%d" % (nn - i, nn)))
        if not any(support):
            if s.support_buildplate_only and any(_overhangs(areas, heights, s, open_slivers=True)):
                result.warnings.append("No support could reach the build plate. "
                                       "Turn off 'Support only from the build plate' to support from the model.")
            else:
                result.warnings.append("Support is on, but this model has no overhangs that need it.")
    else:
        ov = _overhangs(areas, heights, s, open_slivers=True)
        ov_area = sum(abs(pyclipper.Area(p)) for layer in ov for p in layer if pyclipper.Orientation(p)) / SCALE ** 2
        if ov_area > 30.0:
            result.warnings.append("This model has overhangs (about %.0f mm\u00b2) that may need support. "
                                   "Turn on Supports before slicing if they print badly." % ov_area)

    # --- 4. build ordered toolpaths per layer
    layers_paths = []
    first_area = _union([p for p in areas[0]] + [p for p in support[0]])
    for i in range(n):
        first = i == 0
        wi = s.first_layer_width if first else w
        layer = []
        # skirt / brim on first layer
        if first:
            if s.brim_loops > 0:
                for k in range(s.brim_loops):
                    for p in _offset(first_area, wi / 2.0 + k * wi, pyclipper.JT_ROUND):
                        layer.append(Path(_int_path_to_mm(p), True, "SKIRT", s.first_layer_speed, wi))
            if s.skirt_loops > 0:
                base = first_area
                gap = s.skirt_distance + (s.brim_loops * wi)
                for k in range(s.skirt_loops):
                    ring = _offset(base, gap + wi / 2.0 + k * wi, pyclipper.JT_ROUND)
                    for p in ring:
                        if pyclipper.Orientation(p):  # outer contours only
                            layer.append(Path(_int_path_to_mm(p), True, "SKIRT", s.first_layer_speed, wi))
        # walls: inner loops first, outer last, island by island
        wall_paths = []
        for island_loops in perims[i]:
            for k in range(len(island_loops) - 1, -1, -1):
                kind = "WALL-OUTER" if k == 0 else "WALL-INNER"
                spd = s.outer_perimeter_speed if k == 0 else s.perimeter_speed
                for p in island_loops[k]:
                    if len(p) >= 3:
                        wall_paths.append(Path(_int_path_to_mm(p), True, kind, spd, wi))
        # infill
        fill_paths = []
        angle = s.infill_angle if i % 2 == 0 else s.infill_angle + 90.0
        sol = solid[i]
        if sol:
            for seg in _line_fill(sol, wi, angle):
                fill_paths.append(Path(_int_path_to_mm(seg), False, "SKIN", s.solid_speed, wi))
        sparse = _difference(inner[i], sol) if sol else inner[i]
        if sparse and s.infill_density > 0:
            if s.infill_density >= 0.99:
                spacing, kind, spd = wi, "SKIN", s.solid_speed
            else:
                spacing, kind, spd = w / max(0.02, s.infill_density), "FILL", s.print_speed
            for seg in _line_fill(sparse, spacing, angle):
                fill_paths.append(Path(_int_path_to_mm(seg), False, kind, spd, wi))
        # support: sparse straight lines (easy to snap off) + dense interface
        sup_paths = []
        if support[i]:
            intf = interface[i]
            body = _difference(support[i], intf) if intf else support[i]
            if body and s.support_density > 0:
                spacing = w / max(0.03, s.support_density)
                for seg in _line_fill(body, spacing, 0.0):
                    sup_paths.append(Path(_int_path_to_mm(seg), False, "SUPPORT", s.support_speed, wi))
            if intf:
                for seg in _line_fill(intf, w * 1.4, 90.0 if i % 2 == 0 else 0.0):
                    sup_paths.append(Path(_int_path_to_mm(seg), False, "SUPPORT-INTERFACE",
                                          s.support_speed * 0.75, wi))
        layers_paths.append((layer, sup_paths, wall_paths, fill_paths))
        if i % 5 == 0:
            report(0.80 + 0.12 * i / n, "Toolpaths %d/%d" % (i + 1, n))

    # --- 5. G-code
    report(0.92, "Writing G-code")
    gen = _GcodeWriter(s, machine, name, (lo, hi))
    for i, (skirt, sup, walls, fills) in enumerate(layers_paths):
        gen.layer(i, n, layer_tops[i] + s.z_offset, heights[i], skirt, walls, fills, sup)
        if i % 10 == 0:
            report(0.92 + 0.07 * i / n, "Writing G-code %d/%d" % (i + 1, n))
    gen.finish(hi[2])
    result.gcode = gen.text()
    result.est_seconds = gen.time_s
    result.filament_mm = gen.filament_mm
    report(1.0, "Sliced %d layers in %.1fs" % (n, time.time() - t0))
    return result


# ---------------------------------------------------------------------------
# G-code writer
# ---------------------------------------------------------------------------

class _GcodeWriter:
    def __init__(self, s, machine, name, bounds):
        self.s = s
        self.m = machine
        self.lines = []
        self.x = self.y = 0.0
        self.z = 0.0
        self.time_s = 0.0
        self.filament_mm = 0.0
        self.retracted = False
        self.fan_on = False
        self.filament_area = math.pi * (s.filament_diameter / 2.0) ** 2
        self._start(name, bounds)

    def out(self, line):
        self.lines.append(line)

    def text(self):
        return "\n".join(self.lines) + "\n"

    def _start(self, name, bounds):
        s, m = self.s, self.m
        t = s.tool
        bx, by, bz = m.bed_size
        lo, hi = bounds
        heated = m.heated_bed and s.bed_temp > 0
        o = self.out
        o("; generated by RepForge for %s" % m.name)
        o("; model: %s" % name)
        o("; layer_height=%.3f infill=%d%% perimeters=%d temp=%d bed=%d" %
          (s.layer_height, round(s.infill_density * 100), s.perimeters, s.extruder_temp,
           s.bed_temp if heated else 0))
        o("M136 (%s)" % name[:24])
        o("M73 P0")
        o("G21")
        o("G90")
        o("M83")
        if heated:
            o("M140 S%d T%d" % (s.bed_temp, t))
        o("M104 S%d T%d" % (s.extruder_temp, t))
        o("T%d" % t)
        o("; ---- home (same sequence as ReplicatorG) ----")
        o("G162 X Y F%d" % m.homing_feedrate["x"])
        o("G161 Z F%d" % m.homing_feedrate["z"])
        o("G92 X0 Y0 Z-5 A0 B0")
        o("G1 Z0.0 F%d" % m.homing_feedrate["z"])
        o("G161 Z F100")
        o("M132 X Y Z A B")
        px, py, pz = m.park_position
        o("G1 X%.2f Y%.2f Z%.2f F3300" % (px, py, min(pz, 10.0)))
        o("; ---- heat ----")
        if heated:
            o("M134 T%d" % t)
        o("M133 T%d" % t)
        self.x, self.y, self.z = px, py, min(pz, 10.0)
        # prime line along the front edge, if it does not collide with the model
        front = -by / 2.0 + 3.0
        if s.prime_line and lo[1] - front > s.skirt_distance + 4:
            x0, x1 = -bx / 2.0 + 8.0, min(-bx / 2.0 + 88.0, bx / 2.0 - 8.0)
            zp = s.first_layer_height + s.z_offset
            o("; ---- prime ----")
            self.travel(x0, front, zp, retract=False)
            o("G1 E4 F120")
            self._extrude_to(x1, front, s.first_layer_width * 1.5, zp, 20.0)
            self._extrude_to(x1, front + 1.0, s.first_layer_width * 1.5, zp, 20.0)
            self.retract()

    # -- motion helpers -------------------------------------------------
    def retract(self):
        s = self.s
        if s.retract_length > 0 and not self.retracted:
            self.out("G1 E%.4f F%d" % (-s.retract_length, s.retract_speed * 60))
            self.time_s += s.retract_length / s.retract_speed
            self.retracted = True

    def unretract(self):
        s = self.s
        if self.retracted:
            self.out("G1 E%.4f F%d" % (s.retract_length, s.retract_speed * 60))
            self.time_s += s.retract_length / s.retract_speed
            self.retracted = False

    def travel(self, x, y, z=None, retract=True):
        s = self.s
        d = math.hypot(x - self.x, y - self.y)
        if retract and d > s.retract_min_travel:
            self.retract()
        move_z = z is not None and abs(z - self.z) > 1e-6
        if move_z and z > self.z:          # going up: lift first
            self._z(z)
        if d > 1e-4:
            self.out("G1 X%.3f Y%.3f F%d" % (x, y, s.travel_speed * 60))
            self.time_s += d / s.travel_speed
            self.x, self.y = x, y
        if move_z and z < self.z:          # going down: move over first
            self._z(z)

    def _z(self, z):
        s = self.s
        self.out("G1 Z%.3f F%d" % (z, s.z_speed * 60))
        self.time_s += abs(z - self.z) / s.z_speed
        self.z = z

    def _extrude_to(self, x, y, width, h, speed):
        d = math.hypot(x - self.x, y - self.y)
        if d < 1e-4:
            return
        self.unretract()
        e = d * width * h / self.filament_area * self.s.extrusion_multiplier
        self.out("G1 X%.3f Y%.3f E%.5f F%d" % (x, y, e, max(1, speed * 60)))
        self.time_s += d / max(0.1, speed)
        self.filament_mm += e
        self.x, self.y = x, y

    def _path_length(self, p):
        pts = p.pts + ([p.pts[0]] if p.closed else [])
        return sum(math.hypot(pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1])
                   for k in range(len(pts) - 1))

    # -- layers ---------------------------------------------------------
    def layer(self, i, n, z, h, skirt, walls, fills, support=()):
        s = self.s
        first = i == 0
        o = self.out
        o(";LAYER:%d" % i)
        o("M73 P%d" % int(100 * i / n))
        if s.fan_enabled and i == s.fan_layer and not self.fan_on:
            o("M106")
            self.fan_on = True

        pos = (self.x, self.y)
        ordered = []
        if skirt:
            ordered += _order_paths(skirt, pos)
            pos = ordered[-1].pts[0] if ordered[-1].closed else ordered[-1].pts[-1]
        if support:
            ordered += _order_paths(list(support), pos)
            pos = ordered[-1].pts[-1]
        if walls:
            ordered += _order_paths(walls, pos)
            pos = ordered[-1].pts[0] if ordered[-1].closed else ordered[-1].pts[-1]
        if fills:
            ordered += _order_paths(fills, pos)

        # cooling: slow down short layers
        factor = 1.0
        if s.min_layer_time > 0 and not first:
            est = sum(self._path_length(p) / max(0.1, p.speed) for p in ordered)
            if 0 < est < s.min_layer_time:
                factor = est / s.min_layer_time

        cur_kind = None
        for p in ordered:
            speed = s.first_layer_speed if first and p.kind != "SKIRT" else p.speed
            speed = max(s.min_print_speed, speed * factor) if factor < 1.0 else speed
            start = p.pts[0]
            short = math.hypot(start[0] - self.x, start[1] - self.y)
            # don't retract for the short hop between neighbouring infill lines
            allow_no_retract = (p.kind in ("FILL", "SKIN", "SUPPORT", "SUPPORT-INTERFACE")
                                and short < max(3.0, s.extrusion_width * 4))
            self.travel(start[0], start[1], z, retract=not allow_no_retract)
            if p.kind != cur_kind:
                o(";TYPE:%s" % p.kind)
                cur_kind = p.kind
            pts = p.pts[1:] + ([p.pts[0]] if p.closed else [])
            for (x, y) in pts:
                self._extrude_to(x, y, p.width, h, speed)

    def finish(self, top_z):
        s, m = self.s, self.m
        o = self.out
        self.retract()
        o("; ---- end ----")
        o("M73 P100")
        if self.fan_on:
            o("M107")
        o("M104 S0 T%d" % s.tool)
        if m.heated_bed:
            o("M140 S0 T%d" % s.tool)
        o("G1 Z%.2f F%d" % (min(m.bed_size[2], top_z + 20.0), m.max_feedrate["z"]))
        o("G162 X Y F%d" % m.homing_feedrate["x"])
        o("M18")
        o("M72 P1")
        o("M137")
