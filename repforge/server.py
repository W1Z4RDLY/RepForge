"""Local web app: serves the UI and a small JSON API on 127.0.0.1."""

import json
import mimetypes
import os
import re
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import numpy as np

from . import __version__, gcode as gcodemod, preview, printer as printermod, slicer, stl
from dataclasses import replace

from .machines import MACHINES, DEFAULT_MACHINE, get_machine

WEB_DIR = os.path.join(os.path.dirname(__file__), "web")
CONFIG_DIR = os.path.expanduser("~/.repforge")
CONFIG_FILE = os.path.join(CONFIG_DIR, "settings.json")

MATERIALS = {
    "PLA": {"extruder_temp": 210, "bed_temp": 60, "fan_enabled": True, "retract_length": 1.0},
    "ABS": {"extruder_temp": 230, "bed_temp": 110, "fan_enabled": False, "retract_length": 1.0},
    "PETG": {"extruder_temp": 235, "bed_temp": 80, "fan_enabled": True, "retract_length": 1.2},
}


class AppState:
    def __init__(self):
        self.lock = threading.RLock()
        cfg = self._load_config()
        self.machine_key = cfg.get("machine", DEFAULT_MACHINE)
        if self.machine_key not in MACHINES:
            self.machine_key = DEFAULT_MACHINE
        self.settings = slicer.SliceSettings.from_dict(cfg.get("settings", {}))
        self.motion = cfg.get("motion", "classic")      # classic (139) or x3g (155)
        self.last_port = cfg.get("port")
        self.invert_extruder = cfg.get("invert_extruder", True)
        self.printer = printermod.Printer(self.machine)
        # model
        self.model_name = None
        self.model_raw = None
        self.model = None
        self.transform = {"scale": 100.0, "rot_x": 0.0, "rot_y": 0.0, "rot_z": 0.0, "x": 0.0, "y": 0.0}
        # gcode
        self.gcode = None
        self.gcode_name = None
        self.gcode_source = None     # "sliced" or "file"
        self.summary = None
        self.preview_bin = None
        self.model_rev = 0
        self.gcode_rev = 0
        # slicing
        self.slice_progress = None
        self.slice_msg = ""
        self.slice_error = None
        self._slice_cancel = False
        self.slice_thread = None

    @property
    def machine(self):
        return replace(get_machine(self.machine_key), invert_extruder=bool(self.invert_extruder))

    # ---- persistence --------------------------------------------------
    def _load_config(self):
        try:
            with open(CONFIG_FILE) as f:
                return json.load(f)
        except Exception:
            return {}

    def save_config(self):
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(CONFIG_FILE, "w") as f:
                json.dump({"machine": self.machine_key, "settings": self.settings.to_dict(),
                           "motion": self.motion, "port": self.last_port,
                           "invert_extruder": self.invert_extruder}, f, indent=2)
        except Exception:
            pass

    # ---- model --------------------------------------------------------
    def load_model(self, name, data):
        tris = stl.load_stl_bytes(data)
        if len(tris) == 0:
            raise ValueError("The STL has no triangles")
        with self.lock:
            self.model_name = name
            self.model_raw = tris
            self.transform = {"scale": 100.0, "rot_x": 0.0, "rot_y": 0.0, "rot_z": 0.0, "x": 0.0, "y": 0.0}
            # very small models are usually in inches or cm
            lo, hi = stl.bounds(tris)
            if max(hi - lo) < 5:
                self.transform["scale"] = 2540.0
            self.apply_transform()
            self.clear_gcode()

    def apply_transform(self):
        t = self.transform
        self.model_rev += 1
        self.model = stl.transform(self.model_raw, scale=t["scale"] / 100.0, rot_x=t["rot_x"],
                                   rot_y=t["rot_y"], rot_z=t["rot_z"], offset_x=t["x"], offset_y=t["y"])

    def model_info(self):
        if self.model is None:
            return None
        lo, hi = stl.bounds(self.model)
        bx, by, bz = self.machine.bed_size
        size = (hi - lo).tolist()
        fits = (lo[0] >= -bx / 2 - 0.01 and hi[0] <= bx / 2 + 0.01 and lo[1] >= -by / 2 - 0.01
                and hi[1] <= by / 2 + 0.01 and hi[2] <= bz + 0.01)
        return {"name": self.model_name, "triangles": int(len(self.model)),
                "size": [round(v, 2) for v in size], "min": lo.tolist(), "max": hi.tolist(),
                "fits": bool(fits), "transform": self.transform}

    def clear_gcode(self):
        self.gcode_rev += 1
        self.gcode = None
        self.gcode_name = None
        self.summary = None
        self.preview_bin = None
        self.gcode_source = None

    def set_gcode(self, text, name, source, summary=None):
        segs = preview.extract(text)
        self.preview_bin = preview.to_binary(segs)
        self.gcode = text
        self.gcode_name = name
        self.gcode_source = source
        if summary is None:
            payloads, tr = gcodemod.gcode_to_payloads(text, self.machine)
            summary = {"layers": len(set(round(s[4], 3) for s in segs)),
                       "est_seconds": round(tr.est_seconds), "filament_mm": None,
                       "filament_g": None, "warnings": tr.warnings[:10]}
        self.summary = summary
        self.gcode_rev += 1

    # ---- slicing ------------------------------------------------------
    def start_slice(self):
        if self.model is None:
            raise ValueError("Open an STL file first")
        if self.slice_thread and self.slice_thread.is_alive():
            raise ValueError("Already slicing")
        self.slice_error = None
        self.slice_progress = 0.0
        self.slice_msg = "Starting"
        self._slice_cancel = False
        model = self.model.copy()
        settings = slicer.SliceSettings.from_dict(self.settings.to_dict())
        machine = self.machine
        name = os.path.splitext(self.model_name or "model")[0]

        def progress(frac, msg):
            self.slice_progress = frac
            self.slice_msg = msg

        def run():
            try:
                res = slicer.slice_mesh(model, settings, machine, name, progress,
                                        cancel=lambda: self._slice_cancel)
                with self.lock:
                    self.set_gcode(res.gcode, name + ".gcode", "sliced", res.summary())
                self.slice_msg = "Done"
            except slicer.SliceCancelled:
                self.slice_msg = "Cancelled"
            except Exception as exc:
                traceback.print_exc()
                self.slice_error = str(exc)
                self.slice_msg = "Failed"
            finally:
                self.slice_progress = None

        self.slice_thread = threading.Thread(target=run, daemon=True)
        self.slice_thread.start()

    # ---- printing -----------------------------------------------------
    def payloads(self):
        if not self.gcode:
            raise ValueError("Slice a model or open a G-code file first")
        name = os.path.splitext(self.gcode_name or "print")[0]
        payloads, tr = gcodemod.gcode_to_payloads(self.gcode, self.machine,
                                                  use_x3g_moves=(self.motion == "x3g"),
                                                  build_name=name)
        return payloads, tr, name

    def start_print(self):
        p = self.printer
        if not p.connected:
            raise ValueError("Connect to the printer first")
        if p.job and p.job.running:
            raise ValueError("A print is already running")
        payloads, tr, name = self.payloads()
        for w in tr.warnings:
            p.log(w)
        job = printermod.PrintJob(p, payloads, name, tr.est_seconds)
        job.start()

    def state(self):
        p = self.printer
        job = p.job.status() if p.job else None
        return {
            "version": __version__,
            "machine": self.machine_key,
            "machine_info": self.machine.to_dict(),
            "machines": {k: m.name for k, m in MACHINES.items()},
            "materials": MATERIALS,
            "settings": self.settings.to_dict(),
            "motion": self.motion,
            "connected": p.connected,
            "port": p.port,
            "last_port": self.last_port,
            "firmware": p.firmware_version,
            "temps": p.temps,
            "position": p.position_mm() if p.connected else None,
            "home_offsets": [round(v, 2) for v in p.home_offsets[:3]] if p.connected and p.home_offsets else None,
            "invert_extruder": self.invert_extruder,
            "job": job,
            "slicing": self.slice_progress is not None,
            "slice_progress": self.slice_progress,
            "slice_msg": self.slice_msg,
            "slice_error": self.slice_error,
            "model": self.model_info(),
            "model_rev": self.model_rev,
            "gcode_rev": self.gcode_rev,
            "gcode": {"name": self.gcode_name, "source": self.gcode_source,
                      "summary": self.summary} if self.gcode else None,
            "log": list(p.log_lines)[-80:],
        }


APP = None
HTTPD = None


class Handler(BaseHTTPRequestHandler):
    server_version = "RepForge/" + __version__

    def log_message(self, fmt, *args):
        pass

    # ---- helpers ------------------------------------------------------
    def _send(self, code, body, ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 512 * 1024 * 1024:
            raise ValueError("file too large")
        return self.rfile.read(n) if n else b""

    def _json(self):
        raw = self._body()
        return json.loads(raw) if raw else {}

    def _check_origin(self):
        # Only accept API writes from our own page (blocks other websites
        # from driving the printer through the browser).
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if origin and urlparse(origin).netloc != host:
            return False
        return True

    # ---- GET ----------------------------------------------------------
    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        app = APP
        try:
            if path == "/api/state":
                return self._send(200, app.state())
            if path == "/api/ping":
                return self._send(200, {"app": "repforge", "version": __version__})
            if path == "/api/ports":
                return self._send(200, printermod.list_ports())
            if path == "/api/model.bin":
                if app.model is None:
                    return self._send(404, {"error": "no model"})
                return self._send(200, app.model.astype(np.float32).tobytes(), "application/octet-stream")
            if path == "/api/preview.bin":
                if not app.preview_bin:
                    return self._send(404, {"error": "no gcode"})
                return self._send(200, app.preview_bin, "application/octet-stream")
            if path == "/api/download/gcode":
                if not app.gcode:
                    return self._send(404, {"error": "nothing sliced"})
                name = os.path.splitext(app.gcode_name or "print")[0] + ".gcode"
                return self._send(200, app.gcode, "text/plain",
                                  {"Content-Disposition": 'attachment; filename="%s"' % _safe(name)})
            if path == "/api/download/x3g":
                payloads, tr, name = app.payloads()
                return self._send(200, gcodemod.payloads_to_x3g(payloads), "application/octet-stream",
                                  {"Content-Disposition": 'attachment; filename="%s.x3g"' % _safe(name)})
            # static files
            if path == "/":
                path = "/index.html"
            fpath = os.path.normpath(os.path.join(WEB_DIR, path.lstrip("/")))
            if not fpath.startswith(WEB_DIR) or not os.path.isfile(fpath):
                return self._send(404, "not found", "text/plain")
            with open(fpath, "rb") as f:
                ctype = mimetypes.guess_type(fpath)[0] or "application/octet-stream"
                return self._send(200, f.read(), ctype)
        except Exception as exc:
            traceback.print_exc()
            return self._send(400, {"error": str(exc)})

    # ---- POST ---------------------------------------------------------
    def do_POST(self):
        url = urlparse(self.path)
        path = url.path
        qs = parse_qs(url.query)
        app = APP
        if not self._check_origin():
            return self._send(403, {"error": "forbidden"})
        try:
            p = app.printer
            if path == "/api/model":
                name = qs.get("name", ["model.stl"])[0]
                app.load_model(name, self._body())
                return self._send(200, {"ok": True, "model": app.model_info()})
            if path == "/api/gcode":
                name = qs.get("name", ["print.gcode"])[0]
                text = self._body().decode("utf-8", errors="replace")
                with app.lock:
                    app.set_gcode(text, name, "file")
                return self._send(200, {"ok": True})
            body = self._json()
            if path == "/api/transform":
                if app.model_raw is None:
                    raise ValueError("no model loaded")
                for k in app.transform:
                    if k in body:
                        app.transform[k] = float(body[k])
                if app.transform["scale"] <= 0:
                    app.transform["scale"] = 100.0
                with app.lock:
                    app.apply_transform()
                    if app.gcode_source == "sliced":
                        app.clear_gcode()
                return self._send(200, {"ok": True, "model": app.model_info()})
            if path == "/api/settings":
                merged = app.settings.to_dict()
                merged.update(body.get("settings", {}))
                app.settings = slicer.SliceSettings.from_dict(merged)
                if body.get("motion") in ("classic", "x3g"):
                    app.motion = body["motion"]
                if "invert_extruder" in body:
                    if p.job and p.job.running:
                        raise ValueError("Can't change extruder direction while printing")
                    app.invert_extruder = bool(body["invert_extruder"])
                    p.machine = app.machine
                app.save_config()
                return self._send(200, {"ok": True, "settings": app.settings.to_dict()})
            if path == "/api/machine":
                key = body.get("machine")
                if key not in MACHINES:
                    raise ValueError("unknown machine")
                if p.job and p.job.running:
                    raise ValueError("Can't change machine while printing")
                app.machine_key = key
                p.machine = app.machine
                if not app.machine.heated_bed:
                    app.settings.bed_temp = 0
                app.save_config()
                if app.model is not None:
                    app.apply_transform()
                return self._send(200, {"ok": True})
            if path == "/api/connect":
                port = body.get("port")
                if not port:
                    raise ValueError("choose a port")
                p.machine = app.machine
                v = p.connect(port)
                app.last_port = port
                app.save_config()
                return self._send(200, {"ok": True, "firmware": v})
            if path == "/api/disconnect":
                p.disconnect()
                return self._send(200, {"ok": True})
            if path == "/api/slice":
                app.start_slice()
                return self._send(200, {"ok": True})
            if path == "/api/slice/cancel":
                app._slice_cancel = True
                return self._send(200, {"ok": True})
            if path == "/api/print":
                app.start_print()
                return self._send(200, {"ok": True})
            if path == "/api/pause":
                if p.job:
                    p.job.pause()
                return self._send(200, {"ok": True})
            if path == "/api/resume":
                if p.job:
                    p.job.resume()
                return self._send(200, {"ok": True})
            if path == "/api/cancel":
                if p.job:
                    p.job.cancel()
                return self._send(200, {"ok": True})
            if path == "/api/quit":
                self._send(200, {"ok": True})
                threading.Thread(target=HTTPD.shutdown, daemon=True).start()
                return None
            if path == "/api/estop":
                if p.job and p.job.running:
                    p.job.cancel()
                p.emergency_stop()
                p.log("EMERGENCY STOP sent")
                return self._send(200, {"ok": True})
            if path == "/api/jog":
                p.jog(body["axis"], float(body["distance"]), body.get("feed"))
                return self._send(200, {"ok": True})
            if path == "/api/home":
                p.home()
                p.homed = True
                return self._send(200, {"ok": True})
            if path == "/api/zcheck":
                # paper test: nozzle over the centre at "Z offset + one sheet of paper"
                if not getattr(p, "homed", False):
                    p.home()
                    p.homed = True
                z = 0.1 + app.settings.z_offset
                p.run_gcode("G1 Z5 F1000\nG1 X0 Y0 F3000\nG1 Z%.3f F300" % z)
                p.log("Paper test: nozzle at Z %.2f (paper thickness 0.1 + Z offset %+.2f)" % (z, app.settings.z_offset))
                return self._send(200, {"ok": True})
            if path == "/api/temp":
                p.set_temp(body["target"], float(body["value"]))
                p.log("Set %s temperature to %d°C" % (
                    "platform" if body["target"] == "bed" else "extruder %s" % body["target"],
                    float(body["value"])))
                return self._send(200, {"ok": True})
            if path == "/api/motors_off":
                p.motors_off()
                return self._send(200, {"ok": True})
            if path == "/api/console":
                text = body.get("gcode", "")
                p.log("> " + text.replace("\n", " | "))
                n = p.run_gcode(text)
                return self._send(200, {"ok": True, "sent": n})
            return self._send(404, {"error": "unknown endpoint"})
        except (printermod.PrinterError, ValueError, KeyError, gcodemod.TranslateError, stl.StlError) as exc:
            return self._send(400, {"error": str(exc)})
        except Exception as exc:
            traceback.print_exc()
            return self._send(500, {"error": "%s: %s" % (type(exc).__name__, exc)})


def _safe(name):
    return re.sub(r"[^A-Za-z0-9._ -]", "_", name)[:80]


def _already_running(host, port):
    """True if a RepForge server already answers on this port."""
    import urllib.request
    try:
        with urllib.request.urlopen("http://%s:%d/api/ping" % (host, port), timeout=1.5) as r:
            return json.loads(r.read().decode()).get("app") == "repforge"
    except Exception:
        return False


def serve(host="127.0.0.1", port=8765, open_browser=True):
    global APP, HTTPD
    if _already_running(host, port):
        url = "http://%s:%d/" % (host, port)
        print("RepForge is already running at %s - opening it." % url)
        if open_browser:
            webbrowser.open(url)
        return
    APP = AppState()
    httpd = None
    for p in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer((host, p), Handler)
            port = p
            break
        except OSError:
            continue
    if httpd is None:
        raise SystemExit("Could not find a free port")
    HTTPD = httpd
    url = "http://%s:%d/" % (host, port)
    print("RepForge %s running at %s  (Ctrl+C or the Quit button to stop)" % (__version__, url), flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        print("Shutting down...")
        try:
            if APP.printer.job and APP.printer.job.running:
                print("Warning: a print was running; cancelling it.")
                APP.printer.job.cancel()
                time.sleep(1.0)
            APP.printer.disconnect()
        except Exception:
            pass
