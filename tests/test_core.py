import os
import struct
import sys
import time
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from repforge import s3g, stl, slicer, gcode, printer
from repforge.machines import get_machine
from repforge.simulator import SimulatedPrinter


def cube(size=20.0, cx=0.0, cy=0.0):
    h = size / 2
    v = np.array([[x, y, z] for x in (-h, h) for y in (-h, h) for z in (0, size)])
    v[:, 0] += cx
    v[:, 1] += cy
    # vertex index = 4*xi + 2*yi + zi
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = []
    for a, b, c, d in quads:
        tris.append([v[a], v[b], v[c]])
        tris.append([v[a], v[c], v[d]])
    return np.array(tris)


def tube(r_out=15.0, r_in=8.0, height=10.0, seg=48):
    """Hollow cylinder - tests holes."""
    tris = []
    for i in range(seg):
        a0 = 2 * np.pi * i / seg
        a1 = 2 * np.pi * (i + 1) / seg
        for r, flip in ((r_out, False), (r_in, True)):
            p0 = [r * np.cos(a0), r * np.sin(a0), 0]
            p1 = [r * np.cos(a1), r * np.sin(a1), 0]
            p2 = [r * np.cos(a1), r * np.sin(a1), height]
            p3 = [r * np.cos(a0), r * np.sin(a0), height]
            t1, t2 = [p0, p1, p2], [p0, p2, p3]
            if flip:
                t1, t2 = t1[::-1], t2[::-1]
            tris += [t1, t2]
        for z in (0, height):
            o0 = [r_out * np.cos(a0), r_out * np.sin(a0), z]
            o1 = [r_out * np.cos(a1), r_out * np.sin(a1), z]
            i0 = [r_in * np.cos(a0), r_in * np.sin(a0), z]
            i1 = [r_in * np.cos(a1), r_in * np.sin(a1), z]
            tris += [[o0, o1, i1], [o0, i1, i0]]
    return np.array(tris)


def box(x0, x1, y0, y1, z0, z1):
    """Closed axis-aligned box mesh."""
    v = np.array([[x, y, z] for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)], dtype=float)
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = []
    for a, b, c, d in quads:
        tris.append([v[a], v[b], v[c]])
        tris.append([v[a], v[c], v[d]])
    return np.array(tris)


def mushroom(base=False):
    """10x10 stem with a 30x30 cap at z=10..13 (optionally on a 30x30 base plate)."""
    z0 = 3.0 if base else 0.0
    parts = [box(-5, 5, -5, 5, z0, 10), box(-15, 15, -15, 15, 10, 13)]
    if base:
        parts.append(box(-15, 15, -15, 15, 0, 3))
    return np.concatenate(parts)


def extrusions_by_type(gcode_text):
    """{(layer, type): [(x, y), ...]} for extruding moves."""
    out = {}
    layer, kind = -1, None
    for line in gcode_text.splitlines():
        if line.startswith(";LAYER:"):
            layer = int(line[7:])
        elif line.startswith(";TYPE:"):
            kind = line[6:]
        elif line.startswith("G1 X") and " E" in line and layer >= 0:
            w = dict((t[0], float(t[1:])) for t in line.split()[1:])
            if w["E"] > 0:
                out.setdefault((layer, kind), []).append((w["X"], w["Y"]))
    return out


class TestS3G(unittest.TestCase):
    def test_crc_known_vectors(self):
        # Dallas/Maxim CRC-8 check value for "123456789" is 0xA1
        self.assertEqual(s3g.crc8(b"123456789"), 0xA1)
        self.assertEqual(s3g.crc8(b""), 0)

    def test_frame(self):
        pkt = s3g.frame(s3g.get_version(40))
        self.assertEqual(pkt[0], 0xD5)
        self.assertEqual(pkt[1], 3)
        self.assertEqual(pkt[2:5], bytes([0, 40, 0]))
        self.assertEqual(pkt[5], s3g.crc8(pkt[2:5]))

    def test_payload_lengths_match_parser(self):
        payloads = [
            s3g.queue_point_ext([1, 2, 3, 4, 5], 100),
            s3g.queue_point_x3g([1, 2, 3, 4, 5], 1000, 0x18, 1.5, 40.0),
            s3g.set_position_ext([0, 0, 0, 0, 0]),
            s3g.find_axes("xy", 100, maximum=True),
            s3g.set_tool_temp(0, 220),
            s3g.set_platform_temp(110),
            s3g.wait_for_tool(0),
            s3g.display_message("Hello there"),
            s3g.build_start("A very long build name that is truncated"),
            s3g.build_end(),
            s3g.set_build_percent(50),
            s3g.enable_axes("xyzab", False),
            s3g.recall_home("xyzab"),
            s3g.delay(1000),
            s3g.beep(1000, 100),
        ]
        blob = b"".join(payloads)
        off = 0
        for p in payloads:
            self.assertEqual(s3g.command_length(blob, off), len(p), "cmd %d" % p[0])
            self.assertLessEqual(len(p), s3g.MAX_PAYLOAD)
            off += len(p)


class TestSTL(unittest.TestCase):
    def test_binary_roundtrip(self):
        import tempfile
        t = cube()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.stl")
            stl.save_binary_stl(path, t)
            back = stl.load_stl(path)
        self.assertEqual(back.shape, (12, 3, 3))
        np.testing.assert_allclose(back, t, atol=1e-5)

    def test_ascii(self):
        text = "solid t\n facet normal 0 0 1\n outer loop\n vertex 0 0 0\n vertex 1 0 0\n" \
               " vertex 0 1 0\n endloop\n endfacet\nendsolid t\n"
        t = stl.load_stl_bytes(text.encode())
        self.assertEqual(t.shape, (1, 3, 3))

    def test_transform_places_on_bed(self):
        t = stl.transform(cube() + 50, scale=2.0, rot_z=45)
        lo, hi = stl.bounds(t)
        self.assertAlmostEqual(lo[2], 0.0)
        self.assertAlmostEqual(hi[2], 40.0)
        self.assertAlmostEqual((lo[0] + hi[0]) / 2, 0.0)


class TestSlicer(unittest.TestCase):
    def setUp(self):
        self.m = get_machine("replicator_single")

    def test_cube(self):
        s = slicer.SliceSettings()
        res = slicer.slice_mesh(cube(20), s, self.m, "cube")
        self.assertEqual(res.layer_count, 99)   # 0.3 + 98*0.2 = 19.9; a 0.1mm remainder is dropped
        self.assertIn("M136", res.gcode)
        self.assertIn(";LAYER:98", res.gcode)
        self.assertGreater(res.filament_mm, 100)
        # every extrusion stays inside the cube (+ skirt/prime outside is allowed)
        xs = []
        layer = -1
        for line in res.gcode.splitlines():
            if line.startswith(";LAYER:"):
                layer = int(line[7:])
            if layer >= 1 and line.startswith("G1 X") and " E" in line:
                parts = dict((w[0], float(w[1:])) for w in line.split()[1:])
                xs.append(parts["X"])
        self.assertTrue(xs)
        self.assertLessEqual(max(xs), 10.01)
        self.assertGreaterEqual(min(xs), -10.01)

    def test_tube_has_hole(self):
        s = slicer.SliceSettings(infill_density=1.0)
        res = slicer.slice_mesh(tube(), s, self.m, "tube")
        layer = -1
        for line in res.gcode.splitlines():
            if line.startswith(";LAYER:"):
                layer = int(line[7:])
            if layer >= 2 and line.startswith("G1 X") and " E" in line:
                parts = dict((w[0], float(w[1:])) for w in line.split()[1:])
                r = (parts["X"] ** 2 + parts["Y"] ** 2) ** 0.5
                self.assertGreater(r, 7.9, line)   # nothing printed inside the hole

    def test_two_objects(self):
        t = np.concatenate([cube(10, -20, 0), cube(10, 20, 0)])
        res = slicer.slice_mesh(t, slicer.SliceSettings(), self.m, "two")
        self.assertEqual(res.layer_count, 49)

    def test_support_off_warns_about_overhangs(self):
        res = slicer.slice_mesh(mushroom(), slicer.SliceSettings(), self.m, "m")
        self.assertNotIn(";TYPE:SUPPORT", res.gcode)
        self.assertTrue(any("overhang" in w for w in res.warnings), res.warnings)

    def test_support_under_cap(self):
        s = slicer.SliceSettings(support_enabled=True)
        res = slicer.slice_mesh(mushroom(), s, self.m, "m")
        ex = extrusions_by_type(res.gcode)
        sup_layers = sorted({l for (l, k) in ex if k.startswith("SUPPORT")})
        self.assertTrue(sup_layers)
        self.assertEqual(sup_layers[0], 0)              # stands on the bed
        # cap starts at z=10 -> layer whose top is 10.1 is index 49; the layer
        # below it (top 9.9, index 48) is the z-gap and must be empty
        self.assertNotIn(48, sup_layers)
        self.assertIn(47, sup_layers)
        self.assertIn((47, "SUPPORT-INTERFACE"), ex)    # dense layer under the part
        self.assertNotIn((10, "SUPPORT-INTERFACE"), ex)
        for (l, k), pts in ex.items():
            if not k.startswith("SUPPORT"):
                continue
            for x, y in pts:
                # inside the cap footprint, outside the stem (+ xy gap)
                self.assertLessEqual(max(abs(x), abs(y)), 15.01)
                self.assertGreaterEqual(max(abs(x), abs(y)), 5 + s.support_xy_gap - 0.05, (l, k, x, y))
        # nothing above the cap bottom is support
        self.assertTrue(all(l < 49 for l in sup_layers))

    def test_support_on_model_and_buildplate_only(self):
        s = slicer.SliceSettings(support_enabled=True)
        res = slicer.slice_mesh(mushroom(base=True), s, self.m, "m")
        sup_layers = sorted({l for (l, k) in extrusions_by_type(res.gcode) if k.startswith("SUPPORT")})
        # layer k has its top at 0.3 + 0.2k: the base is layers 0..13, the stem starts at 14
        self.assertTrue(sup_layers)
        self.assertEqual(sup_layers[0], 15)             # rests on the base, after one gap layer
        s2 = slicer.SliceSettings(support_enabled=True, support_buildplate_only=True)
        res2 = slicer.slice_mesh(mushroom(base=True), s2, self.m, "m")
        self.assertNotIn(";TYPE:SUPPORT", res2.gcode)
        self.assertTrue(any("build plate" in w for w in res2.warnings), res2.warnings)

    def test_support_not_added_to_plain_cube(self):
        s = slicer.SliceSettings(support_enabled=True)
        res = slicer.slice_mesh(cube(20), s, self.m, "c")
        self.assertNotIn(";TYPE:SUPPORT", res.gcode)

    def test_settings_from_dict(self):
        s = slicer.SliceSettings.from_dict({"layer_height": "0.3", "perimeters": "3",
                                            "fan_enabled": "true", "bogus": 1})
        self.assertEqual(s.layer_height, 0.3)
        self.assertEqual(s.perimeters, 3)
        self.assertTrue(s.fan_enabled)


class TestTranslator(unittest.TestCase):
    def setUp(self):
        self.m = get_machine("replicator_single")

    def test_basic_move(self):
        tr = gcode.Translator(self.m)
        tr.translate("G92 X0 Y0 Z0")
        out = tr.translate("G1 X10 Y0 F600")
        self.assertEqual(len(out), 1)
        p = out[0]
        # command 142, as ReplicatorG uses: absolute XYZ, relative extruders
        self.assertEqual(p[0], s3g.CMD_QUEUE_POINT_NEW)
        self.assertEqual(len(p), 26)
        x, y, z, a, b, us, rel = struct.unpack_from("<iiiiiIB", p, 1)
        self.assertEqual(x, round(10 * 94.139704))
        self.assertAlmostEqual(us, 1e6, delta=10)       # 10mm at 600mm/min = 1s
        self.assertEqual(rel, s3g.AXIS_BITS["a"] | s3g.AXIS_BITS["b"])

    def test_extrusion_direction_matches_makerbot(self):
        # A positive E (push filament out) must send *negative* A steps on a
        # stock Replicator, like MakerBot's own drivers.
        self.assertTrue(self.m.invert_extruder)
        tr = gcode.Translator(self.m)
        tr.translate("G92 X0 Y0 Z0")
        a = struct.unpack_from("<iiiii", tr.translate("G1 X1 E1 F600")[0], 1)[3]
        self.assertEqual(a, -round(96.275201870333662))
        from dataclasses import replace
        tr2 = gcode.Translator(replace(self.m, invert_extruder=False))
        tr2.translate("G92 X0 Y0 Z0")
        a2 = struct.unpack_from("<iiiii", tr2.translate("G1 X1 E1 F600")[0], 1)[3]
        self.assertEqual(a2, round(96.275201870333662))

    def test_relative_extrusion_and_g92(self):
        tr = gcode.Translator(self.m)
        tr.translate("G92 X0 Y0 Z0")
        tr.translate("M83")
        tr.translate("G1 X1 E1 F600")
        tr.translate("G1 X2 E1 F600")
        self.assertAlmostEqual(tr.ext_mm["a"], 2.0)
        tr.translate("M82")
        tr.translate("G92 E0")
        out = tr.translate("G1 X3 E0.5")
        a = struct.unpack_from("<iiiii", out[0], 1)[3]
        # relative step delta for 0.5mm (inverted), with no rounding drift
        self.assertEqual(a, -(round(2.5 * 96.275201870333662) - round(2.0 * 96.275201870333662)))

    def test_extruder_deltas_sum_without_drift(self):
        tr = gcode.Translator(self.m)
        tr.translate("G92 X0 Y0 Z0")
        tr.translate("M83")
        total = 0
        for i in range(1000):
            out = tr.translate("G1 X%.3f E0.0137 F1200" % (i * 0.1 + 0.1))
            total += struct.unpack_from("<iiiii", out[0], 1)[3]
        self.assertEqual(total, -round(13.7 * 96.275201870333662))

    def test_z_feed_clamped(self):
        tr = gcode.Translator(self.m)
        tr.translate("G92 X0 Y0 Z0")
        out = tr.translate("G1 Z10 F9000")
        us = struct.unpack_from("<iiiiiI", out[0], 1)[5]
        # max Z 1170 mm/min -> 10mm takes >= 0.513s
        self.assertGreaterEqual(us, 0.5128e6 - 100)

    def test_x3g_moves(self):
        tr = gcode.Translator(self.m, use_x3g_moves=True)
        tr.translate("G92 X0 Y0 Z0")
        out = tr.translate("G1 X10 E1 F600")
        self.assertEqual(out[0][0], s3g.CMD_QUEUE_POINT_X3G)
        self.assertEqual(len(out[0]), 32)

    def test_whole_program(self):
        res = slicer.slice_mesh(cube(10), slicer.SliceSettings(), self.m, "c")
        payloads, tr = gcode.gcode_to_payloads(res.gcode, self.m)
        self.assertGreater(len(payloads), 100)
        self.assertEqual(payloads[0][0], s3g.CMD_BUILD_START)
        x3g = gcode.payloads_to_x3g(payloads)
        off, count = 0, 0
        while off < len(x3g):
            off += s3g.command_length(x3g, off)
            count += 1
        self.assertEqual(count, len(payloads))

    def test_cura_style_gcode(self):
        text = """;FLAVOR:Marlin
M140 S60
M105
M190 S60
M104 S200
M109 S200
G28
G92 E0
G1 Z2.0 F3000
G1 X10 Y10 Z0.3 F5000
G1 X60 Y10 Z0.3 F1500.0 E15
G1 E-2 F2400
M107
M84
"""
        payloads, tr = gcode.gcode_to_payloads(text, self.m)
        cmds = [p[0] for p in payloads]
        self.assertIn(s3g.CMD_WAIT_FOR_PLATFORM, cmds)
        self.assertIn(s3g.CMD_WAIT_FOR_TOOL, cmds)
        self.assertIn(s3g.CMD_FIND_AXES_MAX, cmds)
        self.assertIn(s3g.CMD_RECALL_HOME, cmds)

    def test_replicatorg_flavor_m109_is_platform(self):
        text = "M103\nM109 S110 T0\nM104 S220 T0\nM6 T0\nG1 X1 Y1 Z1 F100\n"
        payloads, tr = gcode.gcode_to_payloads(text, self.m)
        actions = [(p[0], p[2]) for p in payloads if p[0] == s3g.CMD_TOOL_ACTION]
        self.assertIn((s3g.CMD_TOOL_ACTION, s3g.TA_SET_PLATFORM_TEMP), actions)
        temps = [struct.unpack_from("<h", p, 4)[0] for p in payloads
                 if p[0] == s3g.CMD_TOOL_ACTION and p[2] == s3g.TA_SET_TEMP]
        self.assertEqual(temps, [220])


class TestPrinterLink(unittest.TestCase):
    def setUp(self):
        self.m = get_machine("replicator_single")

    def _connect(self, sim):
        p = printer.Printer(self.m)
        p.ser = sim
        p.port = "test"
        rc, data = p.query(s3g.get_version())
        self.assertEqual(rc, s3g.RC_SUCCESS)
        return p

    def test_query_and_retry_on_bad_crc(self):
        sim = SimulatedPrinter(self.m)
        sim.fail_crc_every = 3
        p = self._connect(sim)
        for _ in range(10):
            temps = p.update_temps()
        self.assertIsNotNone(temps["tool0"])
        self.assertGreater(p.stats["retries"], 0)

    def test_full_print_on_simulator(self):
        sim = SimulatedPrinter(self.m, speedup=5000)
        p = self._connect(sim)
        res = slicer.slice_mesh(cube(6), slicer.SliceSettings(layer_height=0.3), self.m, "c")
        payloads, tr = gcode.gcode_to_payloads(res.gcode, self.m)
        job = printer.PrintJob(p, payloads, "cube")
        job.start()
        job.thread.join(timeout=120)
        self.assertEqual(job.state, "done", job.error)
        self.assertEqual(job.sent, len(payloads))
        self.assertEqual(len(sim.executed), len(payloads))
        self.assertGreater(p.stats["buffer_full"], 0)   # flow control exercised

    def test_cancel(self):
        sim = SimulatedPrinter(self.m, speedup=1)
        p = self._connect(sim)
        res = slicer.slice_mesh(cube(10), slicer.SliceSettings(), self.m, "c")
        payloads, _ = gcode.gcode_to_payloads(res.gcode, self.m)
        job = printer.PrintJob(p, payloads, "cube")
        job.start()
        time.sleep(0.5)
        job.cancel()
        job.thread.join(timeout=10)
        self.assertEqual(job.state, "cancelled")
        self.assertLess(job.sent, len(payloads))
        self.assertEqual(sim.target[0], 0)

    def test_reads_home_offsets(self):
        sim = SimulatedPrinter(self.m)
        p = self._connect(sim)
        offs = p.read_home_offsets()
        self.assertAlmostEqual(offs[0], self.m.bed_size[0] / 2 + 39.5, places=1)
        self.assertAlmostEqual(offs[2], 0.0)

    def test_m132_fallback_on_old_firmware(self):
        sim = SimulatedPrinter(self.m, speedup=5000)
        sim.unsupported = {s3g.CMD_RECALL_HOME}
        p = self._connect(sim)
        p.send_action(s3g.recall_home("xyzab"))
        deadline = time.time() + 2
        while sim.queue and time.time() < deadline:
            sim.read(1)
        # the printer ends up exactly where M132 would have put it
        self.assertEqual(sim.pos[:3], sim.home_steps[:3])

    def test_m132_fallback_refuses_bad_eeprom(self):
        sim = SimulatedPrinter(self.m)
        sim.unsupported = {s3g.CMD_RECALL_HOME}
        sim.eeprom[:] = bytes(64)      # blank EEPROM
        p = self._connect(sim)
        with self.assertRaises(printer.PrinterError):
            p.send_action(s3g.recall_home("xyzab"))

    def test_extrude_button_pushes_filament(self):
        sim = SimulatedPrinter(self.m, speedup=5000)
        p = self._connect(sim)
        p.jog("a", 10)
        deadline = time.time() + 2
        while (sim.queue or sim.pos[3] == 0) and time.time() < deadline:
            sim.read(1)
        self.assertEqual(sim.pos[3], -round(10 * 96.275201870333662))

    def test_connect_via_port_name(self):
        p = printer.Printer(self.m)
        v = p.connect(printer.SIMULATOR_PORT)
        self.assertEqual(v, 705)
        time.sleep(0.2)
        p.jog("x", 10)
        p.home()
        p.disconnect()


if __name__ == "__main__":
    unittest.main()
