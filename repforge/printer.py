"""USB serial link to a Replicator-family printer, and print-job streaming."""

import threading
import time
from collections import deque

from . import s3g
from .gcode import Translator

SIMULATOR_PORT = "simulator"


class PrinterError(Exception):
    pass


class BuildCancelled(PrinterError):
    pass


def list_ports():
    ports = []
    try:
        from serial.tools import list_ports as lp
        for p in lp.comports():
            if "Bluetooth" in p.device or "debug-console" in p.device:
                continue
            desc = p.description or ""
            if p.vid == 0x23C1:                  # MakerBot USB vendor id
                desc = "MakerBot printer (%s)" % (p.product or desc)
            elif p.vid in (0x2341, 0x2A03):      # Arduino-based boards
                desc = "Arduino-compatible board (%s)" % (p.product or desc)
            # prefer cu.* on macOS
            if p.device.startswith("/dev/tty.") and p.device.replace("tty.", "cu.") in \
                    [q.device for q in lp.comports()]:
                continue
            ports.append({"device": p.device, "description": desc,
                          "likely_printer": p.vid in (0x23C1, 0x2341, 0x2A03)})
    except Exception:
        pass
    ports.sort(key=lambda p: not p["likely_printer"])
    ports.append({"device": SIMULATOR_PORT, "description": "Simulated printer (for testing)",
                  "likely_printer": False})
    return ports


class Printer:
    """Thread-safe connection.  A background thread polls temperatures."""

    def __init__(self, machine, log=None):
        self.machine = machine
        self.ser = None
        self.port = None
        self.lock = threading.RLock()
        self.firmware_version = None
        self.log_lines = deque(maxlen=400)
        self._external_log = log
        self.temps = {"tool0": None, "tool0_target": None, "tool1": None, "tool1_target": None,
                      "bed": None, "bed_target": None}
        self.position = None
        self.home_offsets = None
        self._poll_thread = None
        self._stop = threading.Event()
        self.job = None
        self.stats = {"retries": 0, "buffer_full": 0}

    # ------------------------------------------------------------------
    def log(self, msg):
        line = time.strftime("%H:%M:%S ") + msg
        self.log_lines.append(line)
        if self._external_log:
            self._external_log(line)

    @property
    def connected(self):
        return self.ser is not None

    def connect(self, port, baud=None):
        self.disconnect()
        baud = baud or self.machine.baud
        if port == SIMULATOR_PORT:
            from .simulator import SimulatedPrinter
            ser = SimulatedPrinter(self.machine)
        else:
            import serial
            try:
                ser = serial.Serial(port, baud, timeout=0.05, write_timeout=2)
            except Exception as exc:
                raise PrinterError("Could not open %s: %s" % (port, exc))
        self.ser = ser
        self.port = port
        self.log("Opened %s at %d baud, waiting for the printer to boot..." % (port, baud))
        # Opening the port can reset the Mightyboard; give it time to come up.
        deadline = time.time() + 12
        version = None
        last_err = None
        time.sleep(0.2 if port == SIMULATOR_PORT else 1.0)
        while time.time() < deadline:
            try:
                self.ser.reset_input_buffer()
                rc, data = self.query(s3g.get_version(), timeout=0.6, retries=1)
                if rc == s3g.RC_SUCCESS and len(data) >= 2:
                    version = s3g.parse_u16(data)
                    break
            except PrinterError as exc:
                last_err = exc
            time.sleep(0.4)
        if version is None:
            self.disconnect()
            raise PrinterError("No answer from a Replicator on %s (%s). Check the USB cable, "
                               "that the printer is on, and that ReplicatorG is closed."
                               % (port, last_err or "timeout"))
        self.firmware_version = version
        self.log("Connected. Firmware v%d.%d" % (version // 100, version % 100))
        self.home_offsets = self.read_home_offsets()
        if self.home_offsets:
            x, y, z = self.home_offsets[:3]
            self.log("Home offsets stored in printer: X %.1f  Y %.1f  Z %.2f mm" % (x, y, z))
            if abs(z) > 0.5:
                self.log("Note: the stored Z home offset is %.2f mm (normally 0). If the first layer "
                         "is too high or low, adjust 'First layer height' on the Printer tab." % z)
        self._stop.clear()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        return version

    def disconnect(self):
        self._stop.set()
        if self.job and self.job.running:
            self.job.cancel()
        with self.lock:
            if self.ser is not None:
                try:
                    self.ser.close()
                except Exception:
                    pass
                self.log("Disconnected")
            self.ser = None
            self.port = None
            self.firmware_version = None
        for k in self.temps:
            self.temps[k] = None

    # ------------------------------------------------------------------
    # low level packet exchange
    # ------------------------------------------------------------------
    def _read_exact(self, n, deadline):
        buf = bytearray()
        while len(buf) < n:
            if time.time() > deadline:
                return None
            chunk = self.ser.read(n - len(buf))
            if chunk:
                buf.extend(chunk)
        return bytes(buf)

    def _read_response(self, timeout):
        deadline = time.time() + timeout
        while True:
            b = self._read_exact(1, deadline)
            if b is None:
                raise PrinterError("timed out waiting for printer")
            if b[0] == s3g.START_BYTE:
                break
        ln = self._read_exact(1, deadline)
        if ln is None:
            raise PrinterError("timed out reading response length")
        n = ln[0]
        body = self._read_exact(n + 1, deadline)
        if body is None:
            raise PrinterError("timed out reading response")
        payload, crc = body[:-1], body[-1]
        if s3g.crc8(payload) != crc:
            raise PrinterError("response CRC mismatch")
        if not payload:
            raise PrinterError("empty response")
        return payload[0], payload[1:]

    def query(self, payload, timeout=1.0, retries=4):
        """Send one packet and return (response_code, response_data)."""
        if self.ser is None:
            raise PrinterError("not connected")
        packet = s3g.frame(payload)
        last = None
        for attempt in range(retries + 1):
            with self.lock:
                if self.ser is None:
                    raise PrinterError("not connected")
                try:
                    self.ser.write(packet)
                    rc, data = self._read_response(timeout)
                except PrinterError as exc:
                    last = exc
                    self.stats["retries"] += 1
                    try:
                        time.sleep(0.05)
                        self.ser.reset_input_buffer()
                    except Exception:
                        pass
                    continue
                except Exception as exc:  # serial unplugged etc.
                    raise PrinterError("serial error: %s" % exc)
            if rc in (s3g.RC_GENERIC_ERROR, s3g.RC_CRC_MISMATCH, s3g.RC_PACKET_TIMEOUT):
                last = PrinterError(s3g.RESPONSE_NAMES.get(rc, hex(rc)))
                self.stats["retries"] += 1
                continue
            return rc, data
        raise last or PrinterError("no response")

    def send_action(self, payload, should_stop=None):
        """Send a buffered command, waiting while the printer's buffer is full."""
        while True:
            if should_stop and should_stop():
                raise BuildCancelled("stopped")
            rc, data = self.query(payload)
            if rc == s3g.RC_SUCCESS:
                return True
            if rc == s3g.RC_BUFFER_OVERFLOW:
                self.stats["buffer_full"] += 1
                time.sleep(0.03)
                continue
            if rc == s3g.RC_UNSUPPORTED:
                if payload[0] == s3g.CMD_RECALL_HOME:
                    return self._recall_home_fallback(payload)
                self.log("Printer does not support command %d - skipped" % payload[0])
                return False
            if rc == s3g.RC_CANCEL_BUILD:
                raise BuildCancelled("Build cancelled from the printer's control panel")
            raise PrinterError(s3g.RESPONSE_NAMES.get(rc, "error 0x%02x" % rc))

    def _recall_home_fallback(self, payload):
        """Older firmware without 'recall home offsets' (M132): set the same
        position ourselves from the offsets stored in the printer's EEPROM.
        Without this every Z height would be measured from the wrong place."""
        mask = payload[1]
        offs = self.home_offsets or self.read_home_offsets()
        # extruders move relative, so only X, Y and Z need restoring
        if not offs or (mask & 0x07) != 0x07:
            raise PrinterError("This printer's firmware can't recall its home offsets (M132), so "
                               "RepForge can't know where the bed is. Update the firmware "
                               "(MakerBot 7.x or Sailfish) or contact support.")
        spm = self.machine.steps_per_mm
        steps = [int(round(offs[i] * spm[ax])) for i, ax in enumerate("xyz")] + [0, 0]
        if not getattr(self, "_fallback_logged", False):
            self.log("Firmware doesn't support M132; setting home position from EEPROM instead")
            self._fallback_logged = True
        return self.send_action(s3g.set_position_ext(steps))

    def read_home_offsets(self):
        """Home position offsets (mm) stored in the Mightyboard's EEPROM, or None."""
        try:
            rc, data = self.query(s3g.read_eeprom(s3g.EEPROM_HOME_POSITIONS, 20), timeout=0.6, retries=2)
        except PrinterError:
            return None
        if rc != s3g.RC_SUCCESS or len(data) < 20:
            return None
        import struct
        steps = struct.unpack_from("<iiiii", data, 0)
        spm = self.machine.steps_per_mm
        mm = [steps[i] / spm[ax] for i, ax in enumerate("xyzab")]
        bx, by, bz = self.machine.bed_size
        # sanity check: a blank or unreadable EEPROM shouldn't be trusted
        if not (bx * 0.3 < abs(mm[0]) < bx * 1.2 and by * 0.3 < abs(mm[1]) < by * 1.2 and abs(mm[2]) < 30):
            self.log("Home offsets in EEPROM look wrong (X %.1f Y %.1f Z %.1f mm) - ignoring them"
                     % tuple(mm[:3]))
            return None
        return mm

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------
    def _q_i16(self, payload):
        rc, data = self.query(payload, timeout=0.5, retries=2)
        if rc == s3g.RC_SUCCESS and len(data) >= 2:
            return s3g.parse_i16(data)
        return None

    def update_temps(self):
        t = self.temps
        t["tool0"] = self._q_i16(s3g.get_tool_temp(0))
        t["tool0_target"] = self._q_i16(s3g.get_tool_target(0))
        if self.machine.extruders > 1:
            t["tool1"] = self._q_i16(s3g.get_tool_temp(1))
            t["tool1_target"] = self._q_i16(s3g.get_tool_target(1))
        if self.machine.heated_bed:
            t["bed"] = self._q_i16(s3g.get_platform_temp(0))
            t["bed_target"] = self._q_i16(s3g.get_platform_target(0))
        return dict(t)

    def position_mm(self):
        if not self.position:
            return None
        spm = self.machine.steps_per_mm
        return {ax: round(self.position[i] / spm[ax], 2) for i, ax in enumerate("xyz")}

    def get_position(self):
        rc, data = self.query(s3g.get_position_ext())
        if rc == s3g.RC_SUCCESS and len(data) >= 20:
            steps = s3g.parse_position(data)
            self.position = steps
            return steps
        return None

    def is_finished(self):
        rc, data = self.query(s3g.is_finished())
        return rc == s3g.RC_SUCCESS and len(data) >= 1 and data[0] == 1

    def _poll_loop(self):
        fails = 0
        while not self._stop.is_set():
            try:
                if self.ser is not None:
                    self.update_temps()
                    self.get_position()
                    fails = 0
            except PrinterError as exc:
                fails += 1
                if fails == 3:
                    self.log("Lost contact with printer: %s" % exc)
            self._stop.wait(1.5)

    # ------------------------------------------------------------------
    # manual control
    # ------------------------------------------------------------------
    def run_gcode(self, text):
        """Translate and send G-code typed by the user (console / buttons)."""
        if self.job and self.job.running:
            raise PrinterError("A print is running")
        tr = Translator(self.machine)
        # Positions are only meaningful once earlier commands (e.g. homing)
        # have finished moving; otherwise we'd plan from a stale position.
        deadline = time.time() + 180
        while not self.is_finished():
            if time.time() > deadline:
                raise PrinterError("Printer is still busy moving")
            time.sleep(0.2)
        steps = self.get_position()
        if steps:
            tr.sync_position(steps)
        sent = 0
        for line in text.splitlines():
            for p in tr.translate(line):
                self.send_action(p)
                sent += 1
        for w in tr.warnings:
            self.log(w)
        return sent

    def jog(self, axis, distance, feed=None):
        axis = axis.lower()
        if feed is None:
            feed = {"x": 3000, "y": 3000, "z": 600, "a": 300, "b": 300}[axis]
        code = {"a": "E", "b": "E"}.get(axis, axis.upper())
        pre = "T1\n" if axis == "b" else ""
        return self.run_gcode("%sG91\nG1 %s%.3f F%d\nG90" % (pre, code, distance, feed))

    def home(self):
        m = self.machine
        return self.run_gcode(
            "G162 X Y F%d\nG161 Z F%d\nM132 X Y Z A B" % (m.homing_feedrate["x"], m.homing_feedrate["z"]))

    def set_temp(self, target, celsius):
        if target == "bed":
            self.send_action(s3g.set_platform_temp(int(celsius)))
        else:
            self.send_action(s3g.set_tool_temp(int(target), int(celsius)))

    def motors_off(self):
        self.send_action(s3g.enable_axes("xyzab", False))

    def emergency_stop(self):
        try:
            self.query(s3g.abort())
        except PrinterError as exc:
            self.log("Abort failed: %s" % exc)


class PrintJob:
    """Streams a list of s3g payloads to the printer on a background thread."""

    def __init__(self, printer, payloads, name="print", est_seconds=0.0):
        self.printer = printer
        self.payloads = payloads
        self.name = name
        self.total = len(payloads)
        self.sent = 0
        self.state = "queued"      # queued, printing, paused, finishing, done, cancelled, error
        self.error = None
        self.est_seconds = est_seconds
        self.started = None
        self.ended = None
        self._paused_time = 0.0
        self._pause_start = None
        self._cancel = threading.Event()
        self._resume = threading.Event()
        self._resume.set()
        self.thread = threading.Thread(target=self._run, daemon=True)

    @property
    def running(self):
        return self.state in ("queued", "printing", "paused", "finishing")

    def start(self):
        self.printer.job = self
        self.thread.start()

    def pause(self):
        if self.state == "printing":
            self._resume.clear()
            self.state = "paused"
            self._pause_start = time.time()
            try:
                self.printer.query(s3g.pause_resume())
            except PrinterError as exc:
                self.printer.log("Pause command failed: %s" % exc)
            self.printer.log("Paused")

    def resume(self):
        if self.state == "paused":
            try:
                self.printer.query(s3g.pause_resume())
            except PrinterError as exc:
                self.printer.log("Resume command failed: %s" % exc)
            if self._pause_start:
                self._paused_time += time.time() - self._pause_start
                self._pause_start = None
            self.state = "printing"
            self._resume.set()
            self.printer.log("Resumed")

    def cancel(self):
        if not self.running:
            return
        self._cancel.set()
        self._resume.set()

    def elapsed(self):
        if not self.started:
            return 0.0
        end = self.ended or time.time()
        paused = self._paused_time + ((time.time() - self._pause_start) if self._pause_start else 0)
        return max(0.0, end - self.started - paused)

    def status(self):
        return {
            "name": self.name,
            "state": self.state,
            "sent": self.sent,
            "total": self.total,
            "progress": (self.sent / self.total) if self.total else 0,
            "elapsed": round(self.elapsed()),
            "est_seconds": round(self.est_seconds),
            "error": self.error,
        }

    def _stopping(self):
        return self._cancel.is_set()

    def _run(self):
        p = self.printer
        self.started = time.time()
        self.state = "printing"
        p.log("Starting print '%s' (%d commands)" % (self.name, self.total))
        try:
            for payload in self.payloads:
                self._resume.wait()
                if self._stopping():
                    raise BuildCancelled("cancelled")
                p.send_action(payload, should_stop=self._stopping)
                self.sent += 1
            self.state = "finishing"
            p.log("All commands sent; waiting for the printer to finish moving")
            while not self._stopping():
                try:
                    if p.is_finished():
                        break
                except PrinterError:
                    pass
                time.sleep(1.0)
            if self._stopping():
                raise BuildCancelled("cancelled")
            self.state = "done"
            p.log("Print finished in %d min" % (self.elapsed() // 60))
        except BuildCancelled as exc:
            self.state = "cancelled"
            p.log("Print cancelled (%s). Stopping printer and turning heaters off." % exc)
            self._shutdown()
        except PrinterError as exc:
            self.state = "error"
            self.error = str(exc)
            p.log("Print failed: %s" % exc)
            self._shutdown()
        finally:
            self.ended = time.time()

    def _shutdown(self):
        p = self.printer
        if not p.connected:
            return
        # Abort clears the printer's queue and ends the build; fall back to an
        # extended stop on firmware that doesn't accept it.
        try:
            rc, _ = p.query(s3g.abort())
            if rc != s3g.RC_SUCCESS:
                p.query(s3g.extended_stop(True, True))
        except PrinterError as exc:
            p.log("Could not stop printer cleanly: %s" % exc)
        for cmd in (s3g.set_tool_temp(0, 0),
                    s3g.set_tool_temp(1, 0) if p.machine.extruders > 1 else None,
                    s3g.set_platform_temp(0) if p.machine.heated_bed else None,
                    s3g.set_cooling_fan(False)):
            if cmd is None:
                continue
            try:
                p.query(cmd, timeout=0.5, retries=1)
            except PrinterError:
                pass
