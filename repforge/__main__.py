"""RepForge command line.

  python -m repforge                       start the app (opens your browser)
  python -m repforge ports                 list serial ports
  python -m repforge slice model.stl       slice to model.gcode
  python -m repforge x3g file.gcode        convert G-code to .x3g for the SD card
  python -m repforge print file.stl|file.gcode --port /dev/cu.usbmodemXXXX
"""

import argparse
import os
import sys
import time

from . import __version__


def main(argv=None):
    ap = argparse.ArgumentParser(prog="repforge", description="Host software for MakerBot Replicator printers")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")

    g = sub.add_parser("gui", help="start the app (default)")
    g.add_argument("--port", type=int, default=8765, help="web UI port")
    g.add_argument("--no-browser", action="store_true")

    sub.add_parser("ports", help="list serial ports")

    s = sub.add_parser("slice", help="slice an STL to G-code")
    s.add_argument("stl")
    s.add_argument("-o", "--output")
    _common(s)

    x = sub.add_parser("x3g", help="convert G-code or STL to .x3g (for SD card printing)")
    x.add_argument("input")
    x.add_argument("-o", "--output")
    _common(x)

    p = sub.add_parser("print", help="print an STL or G-code file over USB")
    p.add_argument("input")
    p.add_argument("--port", required=True, help="serial port, e.g. /dev/cu.usbmodem1411 or COM3 ('simulator' to test)")
    _common(p)

    args = ap.parse_args(argv)
    if args.cmd in (None, "gui"):
        _log_to_file_if_windowless()
        from .server import serve
        serve(port=getattr(args, "port", 8765), open_browser=not getattr(args, "no_browser", False))
        return 0
    if args.cmd == "ports":
        from .printer import list_ports
        for p in list_ports():
            print("%-36s %s" % (p["device"], p["description"]))
        return 0
    if args.cmd == "slice":
        res = _slice(args.stl, args)
        out = args.output or os.path.splitext(args.stl)[0] + ".gcode"
        with open(out, "w") as f:
            f.write(res.gcode)
        _print_summary(res.summary())
        print("Wrote", out)
        return 0
    if args.cmd == "x3g":
        from .gcode import gcode_to_payloads, payloads_to_x3g
        text, name = _load_gcode(args.input, args)
        payloads, tr = gcode_to_payloads(text, _machine(args), args.motion == "x3g", name)
        for w in tr.warnings:
            print("warning:", w)
        out = args.output or os.path.splitext(args.input)[0] + ".x3g"
        with open(out, "wb") as f:
            f.write(payloads_to_x3g(payloads))
        print("Wrote %s (%d commands)" % (out, len(payloads)))
        return 0
    if args.cmd == "print":
        return _print_file(args)
    ap.print_help()
    return 1


def _log_to_file_if_windowless():
    """Started from a shortcut with no console (pythonw on Windows): keep a log file."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    path = os.path.join(os.path.expanduser("~"), ".repforge", "repforge.log")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path) and os.path.getsize(path) > 1_000_000:
        os.replace(path, path + ".old")
    f = open(path, "a", buffering=1, encoding="utf-8")
    sys.stdout = sys.stderr = f


def _common(p):
    from .machines import MACHINES, DEFAULT_MACHINE
    p.add_argument("--machine", default=DEFAULT_MACHINE, choices=sorted(MACHINES))
    p.add_argument("--layer-height", type=float)
    p.add_argument("--infill", type=float, help="infill percent, e.g. 20")
    p.add_argument("--temp", type=int, help="extruder temperature")
    p.add_argument("--bed-temp", type=int, help="platform temperature")
    p.add_argument("--scale", type=float, default=100.0, help="scale percent")
    p.add_argument("--support", action="store_true", help="generate support material")
    p.add_argument("--support-buildplate-only", action="store_true",
                   help="only support from the build plate, never on top of the model")
    p.add_argument("--motion", choices=["classic", "x3g"], default="classic")


def _machine(args):
    from .machines import get_machine
    return get_machine(args.machine)


def _settings(args):
    from .slicer import SliceSettings
    s = SliceSettings()
    if args.layer_height:
        s.layer_height = args.layer_height
    if args.infill is not None:
        s.infill_density = args.infill / 100.0
    if args.temp:
        s.extruder_temp = args.temp
    if args.bed_temp is not None:
        s.bed_temp = args.bed_temp
    if args.support or args.support_buildplate_only:
        s.support_enabled = True
        s.support_buildplate_only = args.support_buildplate_only
    return s


def _slice(path, args):
    from . import stl, slicer
    tris = stl.transform(stl.load_stl(path), scale=args.scale / 100.0)
    name = os.path.splitext(os.path.basename(path))[0]

    def progress(frac, msg):
        sys.stdout.write("\r%-50s %3d%%" % (msg[:50], frac * 100))
        sys.stdout.flush()

    res = slicer.slice_mesh(tris, _settings(args), _machine(args), name, progress)
    print()
    return res


def _load_gcode(path, args):
    name = os.path.splitext(os.path.basename(path))[0]
    if path.lower().endswith(".stl"):
        return _slice(path, args).gcode, name
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read(), name


def _print_summary(s):
    print("Layers: %d   time: ~%d min   filament: %.2f m (%.0f g)" %
          (s["layers"], s["est_seconds"] // 60, s["filament_mm"] / 1000, s["filament_g"]))
    for w in s["warnings"]:
        print("warning:", w)


def _print_file(args):
    from .gcode import gcode_to_payloads
    from .printer import Printer, PrintJob, PrinterError
    text, name = _load_gcode(args.input, args)
    m = _machine(args)
    payloads, tr = gcode_to_payloads(text, m, args.motion == "x3g", name)
    pr = Printer(m, log=print)
    try:
        pr.connect(args.port)
    except PrinterError as exc:
        print("error:", exc)
        return 2
    job = PrintJob(pr, payloads, name, tr.est_seconds)
    job.start()
    try:
        while job.running:
            st = job.status()
            t = pr.temps
            sys.stdout.write("\r%-9s %5.1f%%  extruder %s°  platform %s°   " % (
                st["state"], st["progress"] * 100, t["tool0"], t["bed"]))
            sys.stdout.flush()
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nCancelling...")
        job.cancel()
        job.thread.join(15)
    print("\nResult:", job.state, job.error or "")
    pr.disconnect()
    return 0 if job.state == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
