"""Translate G-code into s3g command payloads for Replicator-family firmware.

Accepts RepForge's own output as well as G-code from other slicers
(Cura, PrusaSlicer, Simplify3D in "RepRap/Marlin" flavour, or MakerBot/
Sailfish flavour).  Each translated command is a raw s3g payload; join them
for an .x3g file or frame them for the serial link.
"""

import math
import re

from . import s3g

_WORD = re.compile(r"([A-Za-z])\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)?")

AXES = "xyzab"


class TranslateError(ValueError):
    pass


def parse_line(raw):
    """Return (code_letter_number e.g. 'G1', {letter: float}, comment_text)."""
    comment = ""
    line = raw
    m = line.find(";")
    if m >= 0:
        comment = line[m + 1:].strip()
        line = line[:m]
    # parenthesised comments (MakerBot style)
    while "(" in line:
        a = line.find("(")
        b = line.find(")", a)
        if b < 0:
            comment = (line[a + 1:].strip() + " " + comment).strip()
            line = line[:a]
            break
        comment = (line[a + 1:b].strip() + " " + comment).strip()
        line = line[:a] + " " + line[b + 1:]
    line = line.strip()
    if not line:
        return None, {}, comment
    words = {}
    code = None
    for letter, num in _WORD.findall(line):
        letter = letter.upper()
        if letter == "N":
            continue
        if code is None and letter in "GMT":
            if num == "":
                continue
            code = "%s%d" % (letter, int(float(num)))
            continue
        words[letter] = float(num) if num not in ("", None) else None
    return code, words, comment


class Translator:
    def __init__(self, machine, use_x3g_moves=False, build_name="RepForge", replicatorg_flavor=False):
        self.m = machine
        # ReplicatorG-era G-code used M109 to set the *platform* temperature.
        self.replicatorg_flavor = replicatorg_flavor
        self.x3g = use_x3g_moves
        self.build_name = build_name
        self.spm = machine.steps_per_mm
        # logical position in mm (None = unknown, e.g. right after homing)
        self.pos = {"x": 0.0, "y": 0.0, "z": 0.0}
        self.known = {"x": True, "y": True, "z": True}
        self.ext_mm = {"a": 0.0, "b": 0.0}      # machine extruder position, mm of filament
        self.e_logical = {"a": 0.0, "b": 0.0}   # what the G-code thinks E is
        self.steps = [0, 0, 0, 0, 0]            # last commanded position in steps
        self.feed = 3000.0                       # mm/min
        self.absolute = True
        self.e_absolute = True
        self.units = 1.0
        self.tool = 0
        self.platform_target = 0
        self.est_seconds = 0.0
        self.warnings = []
        self._warned = set()
        self.line_no = 0

    # ------------------------------------------------------------------
    def _warn(self, key, msg):
        if key not in self._warned:
            self._warned.add(key)
            self.warnings.append(msg)

    def _home_pos(self, axis):
        bx, by, _ = self.m.bed_size
        if axis == "x":
            return bx / 2.0 if self.m.home_xy_max else -bx / 2.0
        if axis == "y":
            return by / 2.0 if self.m.home_xy_max else -by / 2.0
        return 0.0

    def _ext_axis(self, tool=None):
        return "b" if (self.tool if tool is None else tool) == 1 else "a"

    def _to_steps(self, axis, mm):
        v = mm * self.spm[axis]
        if axis in "ab" and self.m.invert_extruder:
            v = -v
        return int(round(v))

    def sync_position(self, steps):
        """Set the translator's idea of where the machine is (from a position query)."""
        self.steps = list(steps)
        for i, ax in enumerate("xyz"):
            self.pos[ax] = steps[i] / self.spm[ax]
            self.known[ax] = True
        for i, ax in ((3, "a"), (4, "b")):
            mm = steps[i] / self.spm[ax]
            if self.m.invert_extruder:
                mm = -mm
            self.ext_mm[ax] = mm
            self.e_logical[ax] = mm

    # ------------------------------------------------------------------
    def translate(self, raw_line):
        """Translate one line of G-code; returns a list of payloads."""
        self.line_no += 1
        code, w, comment = parse_line(raw_line)
        if code is None:
            return []
        try:
            handler = getattr(self, "_" + code, None)
            if handler is None:
                if code[0] == "T":
                    return self._tool_change(int(code[1:]))
                self._warn(code, "Ignored unsupported command %s" % code)
                return []
            return handler(w, comment) or []
        except TranslateError:
            raise
        except Exception as exc:  # malformed numbers etc.
            raise TranslateError("line %d: %s (%s)" % (self.line_no, raw_line.strip(), exc))

    def translate_program(self, lines, auto_progress=True):
        out = []
        has_progress = False
        for line in lines:
            if not has_progress and line.lstrip().upper().startswith("M73"):
                has_progress = True
            out.extend(self.translate(line))
        if auto_progress and not has_progress:
            out = self._inject_progress(out)
        return out

    def _inject_progress(self, payloads):
        """Insert build-percentage updates for G-code that has no M73 lines."""
        total = len(payloads)
        if total < 200:
            return payloads
        res = [s3g.set_build_percent(0)]
        last = 0
        for i, p in enumerate(payloads):
            res.append(p)
            pct = int(100 * (i + 1) / total)
            if pct > last and pct < 100:
                res.append(s3g.set_build_percent(pct))
                last = pct
        res.append(s3g.set_build_percent(100))
        return res

    # ------------------------------------------------------------------
    # motion
    # ------------------------------------------------------------------
    def _G0(self, w, c):
        return self._move(w)

    def _G1(self, w, c):
        return self._move(w)

    def _move(self, w):
        if w.get("F"):
            self.feed = w["F"] * self.units
        target = {}
        for ax in "xyz":
            L = ax.upper()
            if w.get(L) is not None:
                v = w[L] * self.units
                if self.absolute:
                    target[ax] = v
                else:
                    base = self.pos[ax] if self.known[ax] else self._home_pos(ax)
                    target[ax] = base + v
        # extrusion: E for current tool, or explicit A/B (MakerBot style)
        ext_delta = {"a": 0.0, "b": 0.0}
        if w.get("E") is not None:
            self._apply_e(self._ext_axis(), w["E"] * self.units, ext_delta)
        for ax in "ab":
            if w.get(ax.upper()) is not None:
                self._apply_e(ax, w[ax.upper()] * self.units, ext_delta)

        if not target and not any(ext_delta.values()):
            return []

        old = {}
        for ax in "xyz":
            old[ax] = self.pos[ax] if self.known[ax] else self._home_pos(ax)
        new = {ax: target.get(ax, old[ax]) for ax in "xyz"}
        for ax in target:
            self.pos[ax] = target[ax]
            self.known[ax] = True
        for ax in "ab":
            self.ext_mm[ax] += ext_delta[ax]

        new_steps = [self._to_steps("x", new["x"]), self._to_steps("y", new["y"]),
                     self._to_steps("z", new["z"]),
                     self._to_steps("a", self.ext_mm["a"]), self._to_steps("b", self.ext_mm["b"])]
        # axes we didn't move keep their last commanded step count exactly
        for i, ax in enumerate("xyz"):
            if ax not in target:
                new_steps[i] = self.steps[i]
        delta_steps = [new_steps[i] - self.steps[i] for i in range(5)]
        max_steps = max(abs(d) for d in delta_steps)
        if max_steps == 0:
            return []

        dmm = {ax: (new[ax] - old[ax]) for ax in "xyz"}
        dmm["a"], dmm["b"] = ext_delta["a"], ext_delta["b"]
        xyz_dist = math.sqrt(dmm["x"] ** 2 + dmm["y"] ** 2 + dmm["z"] ** 2)
        dist = xyz_dist if xyz_dist > 1e-9 else math.sqrt(dmm["a"] ** 2 + dmm["b"] ** 2)
        feed = max(1.0, self.feed)
        minutes = dist / feed
        for ax in AXES:
            if abs(dmm[ax]) > 0:
                minutes = max(minutes, abs(dmm[ax]) / self.m.max_feedrate[ax])
        if minutes <= 0:
            minutes = max_steps / (self.spm["x"] * feed)
        seconds = minutes * 60.0
        self.est_seconds += seconds
        us = seconds * 1e6

        # X/Y/Z are absolute; extruders move relative, so the extruder
        # position the printer recalls on homing (M132) can never matter.
        rel = s3g.AXIS_BITS["a"] | s3g.AXIS_BITS["b"]
        steps_out = new_steps[:3] + delta_steps[3:]
        if self.x3g:
            payload = s3g.queue_point_x3g(steps_out, max_steps / seconds, rel, dist, dist / seconds)
        else:
            payload = s3g.queue_point_new(steps_out, us, rel)
        self.steps = new_steps
        return [payload]

    def _apply_e(self, ax, value, delta):
        if self.e_absolute:
            d = value - self.e_logical[ax]
            self.e_logical[ax] = value
        else:
            d = value
            self.e_logical[ax] += value
        delta[ax] += d

    def _G4(self, w, c):
        ms = w.get("P") or 0.0
        if w.get("S"):
            ms = w["S"] * 1000.0
        self.est_seconds += ms / 1000.0
        return [s3g.delay(ms)]

    def _G10(self, w, c):
        self._warn("G10", "Ignored G10 (firmware retraction / offsets not supported)")

    def _G11(self, w, c):
        return None

    def _G20(self, w, c):
        self.units = 25.4

    def _G21(self, w, c):
        self.units = 1.0

    def _G28(self, w, c):
        axes = [ax for ax in "xyz" if ax.upper() in w] or ["x", "y", "z"]
        out = []
        xy = [a for a in axes if a in "xy"]
        if xy:
            out += self._home(xy, maximum=self.m.home_xy_max, feed=self.m.homing_feedrate["x"])
        if "z" in axes:
            out += self._home(["z"], maximum=not self.m.home_z_min, feed=self.m.homing_feedrate["z"])
        out.append(s3g.recall_home(axes))
        for ax in axes:
            self.known[ax] = False
        return out

    def _G90(self, w, c):
        self.absolute = True
        self.e_absolute = True

    def _G91(self, w, c):
        self.absolute = False
        self.e_absolute = False

    def _G92(self, w, c):
        changed_xyz = False
        for ax in "xyz":
            L = ax.upper()
            if L in w:
                self.pos[ax] = (w[L] or 0.0) * self.units
                self.known[ax] = True
                changed_xyz = True
        # E / A / B: only the logical value changes; the machine keeps counting.
        if "E" in w:
            self.e_logical[self._ext_axis()] = (w["E"] or 0.0) * self.units
        for ax in "ab":
            if ax.upper() in w:
                self.e_logical[ax] = (w[ax.upper()] or 0.0) * self.units
        if not changed_xyz:
            return []
        steps = [self._to_steps(ax, self.pos[ax] if self.known[ax] else self._home_pos(ax))
                 for ax in "xyz"] + self.steps[3:]
        self.steps = steps
        return [s3g.set_position_ext(steps)]

    def _G130(self, w, c):
        out = []
        for ax in AXES:
            if ax.upper() in w and w[ax.upper()] is not None:
                out.append(s3g.set_pot(ax, w[ax.upper()]))
        return out

    def _home(self, axes, maximum, feed):
        spm = max(self.spm[a] for a in axes)
        us_per_step = 60e6 / (feed * spm)
        return [s3g.find_axes(axes, us_per_step, timeout_s=45, maximum=maximum)]

    def _G161(self, w, c):
        axes = [ax for ax in "xyz" if ax.upper() in w]
        if not axes:
            return []
        if w.get("F"):
            self.feed = w["F"]
        for ax in axes:
            self.known[ax] = False
        return self._home(axes, False, w.get("F") or self.m.homing_feedrate[axes[0]])

    def _G162(self, w, c):
        axes = [ax for ax in "xyz" if ax.upper() in w]
        if not axes:
            return []
        if w.get("F"):
            self.feed = w["F"]
        for ax in axes:
            self.known[ax] = False
        return self._home(axes, True, w.get("F") or self.m.homing_feedrate[axes[0]])

    # ------------------------------------------------------------------
    # M codes
    # ------------------------------------------------------------------
    def _tool_change(self, tool):
        if tool >= max(1, self.m.extruders):
            self._warn("tool%d" % tool, "Tool T%d does not exist on this machine - ignored" % tool)
            return []
        self.tool = tool
        return [s3g.change_tool(tool)]

    def _tool_from(self, w):
        t = w.get("T")
        return int(t) if t is not None else self.tool

    def _M0(self, w, c):
        return [s3g.display_message(c or "Paused - press button", 0), s3g.queue_song(0)]

    def _M6(self, w, c):
        t = self._tool_from(w)
        out = [s3g.wait_for_tool(t)]
        if self.platform_target > 0:
            out.append(s3g.wait_for_platform(t))
        return out

    def _M17(self, w, c):
        axes = [ax for ax in AXES if ax.upper() in w] or list(AXES)
        return [s3g.enable_axes(axes, True)]

    def _M18(self, w, c):
        axes = [ax for ax in AXES if ax.upper() in w] or list(AXES)
        return [s3g.enable_axes(axes, False)]

    _M84 = _M18

    def _M70(self, w, c):
        secs = int(w.get("P") or 0)
        return [s3g.display_message(c or "", secs)]

    def _M117(self, w, c):
        return [s3g.display_message(c or "", 0)]

    def _M72(self, w, c):
        return [s3g.queue_song(int(w.get("P") or 0))]

    def _M73(self, w, c):
        return [s3g.set_build_percent(int(w.get("P") or 0))]

    def _M82(self, w, c):
        self.e_absolute = True

    def _M83(self, w, c):
        self.e_absolute = False

    def _M101(self, w, c):
        self._warn("M101", "Ignored old-style RPM extrusion commands (M101/M102/M103/M108); 5D extrusion is used")

    _M102 = _M103 = _M108 = _M101

    def _M104(self, w, c):
        t = self._tool_from(w)
        return [s3g.set_tool_temp(t, w.get("S") or 0)]

    def _M109(self, w, c):
        if self.replicatorg_flavor:
            return self._M140(w, c)
        t = self._tool_from(w)
        temp = w.get("S") if w.get("S") is not None else w.get("R")
        out = [s3g.set_tool_temp(t, temp or 0)]
        if temp:
            out.append(s3g.wait_for_tool(t))
        return out

    def _M140(self, w, c):
        if not self.m.heated_bed:
            self._warn("M140", "This machine has no heated build platform - bed temperature ignored")
            return []
        self.platform_target = int(w.get("S") or 0)
        return [s3g.set_platform_temp(self.platform_target, self._tool_from(w))]

    def _M190(self, w, c):
        if not self.m.heated_bed:
            self._warn("M140", "This machine has no heated build platform - bed temperature ignored")
            return []
        temp = w.get("S") if w.get("S") is not None else w.get("R")
        self.platform_target = int(temp or 0)
        out = [s3g.set_platform_temp(self.platform_target, self._tool_from(w))]
        if self.platform_target > 0:
            out.append(s3g.wait_for_platform(self._tool_from(w)))
        return out

    def _M106(self, w, c):
        on = w.get("S") is None or w.get("S") > 0
        return [s3g.set_cooling_fan(on, self.tool)]

    def _M107(self, w, c):
        return [s3g.set_cooling_fan(False, self.tool)]

    _M126 = _M106
    _M127 = _M107

    def _M131(self, w, c):
        axes = [ax for ax in AXES if ax.upper() in w] or list(AXES)
        return [s3g.store_home(axes)]

    def _M132(self, w, c):
        axes = [ax for ax in AXES if ax.upper() in w] or list(AXES)
        for ax in axes:
            if ax in "xyz":
                self.known[ax] = False
        return [s3g.recall_home(axes)]

    def _M133(self, w, c):
        return [s3g.wait_for_tool(self._tool_from(w))]

    def _M134(self, w, c):
        return [s3g.wait_for_platform(self._tool_from(w))]

    def _M135(self, w, c):
        return self._tool_change(self._tool_from(w))

    def _M136(self, w, c):
        return [s3g.build_start(c or self.build_name)]

    def _M137(self, w, c):
        return [s3g.build_end()]

    def _M300(self, w, c):
        return [s3g.beep(w.get("S") or 1000, w.get("P") or 200)]

    # harmless/unsupported Marlin codes from other slicers
    def _ignore(self, w, c):
        return None

    _M105 = _M110 = _M115 = _M201 = _M203 = _M204 = _M205 = _M220 = _M221 = _M400 = _ignore
    _M907 = _M900 = _M80 = _M81 = _M501 = _M502 = _M503 = _M500 = _G29 = _G80 = _ignore


_RG_FLAVOR = re.compile(r"^\s*(M6\s+T|M108\s|M101\b|M103\b)", re.MULTILINE)


def is_replicatorg_flavor(text):
    """Old ReplicatorG/Skeinforge output: uses RPM extrusion codes and M6 tool waits."""
    return bool(_RG_FLAVOR.search(text[:200000]))


def gcode_to_payloads(text, machine, use_x3g_moves=False, build_name="RepForge"):
    rg = is_replicatorg_flavor(text)
    tr = Translator(machine, use_x3g_moves=use_x3g_moves, build_name=build_name, replicatorg_flavor=rg)
    if rg:
        tr.warnings.append("Detected ReplicatorG-style G-code: M109 treated as platform temperature")
    payloads = tr.translate_program(text.splitlines())
    if not any(p[0] == s3g.CMD_BUILD_START for p in payloads):
        payloads.insert(0, s3g.build_start(build_name))
        payloads.append(s3g.build_end())
    return payloads, tr


def payloads_to_x3g(payloads):
    return b"".join(bytes(p) for p in payloads)
