"""A software stand-in for a Replicator: speaks s3g over a fake serial port.

Used by the test-suite and by the "simulator" entry in the port list, so the
whole app can be exercised without a printer attached.
"""

import struct
import threading
import time
from collections import deque

from . import s3g


class SimulatedPrinter:
    BUFFER_BYTES = 512

    def __init__(self, machine, speedup=200.0, firmware_version=705):
        self.m = machine
        self.speedup = speedup
        self.version = firmware_version
        self._out = bytearray()
        self._in = bytearray()
        self._lock = threading.Lock()
        self.queue = deque()           # pending action payloads
        self.queue_bytes = 0
        self.executed = []             # executed action payloads (for tests)
        self.pos = [0, 0, 0, 0, 0]
        self.temp = [22.0, 22.0]
        self.target = [0, 0]
        self.bed = 22.0
        self.bed_target = 0
        self.paused = False
        self.building = False
        self.closed = False
        self.fail_crc_every = 0        # tests: corrupt every Nth response
        self._responses = 0
        self._busy_until = 0.0
        self._wait = None              # ("tool", idx) / ("platform",)
        self._last = time.time()
        self.is_open = True
        self.unsupported = set()       # tests: commands this "firmware" rejects
        # EEPROM with Replicator-like home offsets (in steps)
        self.eeprom = bytearray(64)
        bx, by, _ = machine.bed_size
        spm = machine.steps_per_mm
        self.home_steps = [int(round((bx / 2 + 39.5) * spm["x"])), int(round((by / 2 + 2.5) * spm["y"])), 0, 0, 0]
        struct.pack_into("<iiiii", self.eeprom, s3g.EEPROM_HOME_POSITIONS, *self.home_steps)

    # ---- serial-like API ----------------------------------------------
    def write(self, data):
        with self._lock:
            self._in.extend(data)
            self._process()
        return len(data)

    def read(self, n=1):
        self._tick()
        with self._lock:
            if not self._out:
                time.sleep(0.001)
                return b""
            chunk = bytes(self._out[:n])
            del self._out[:n]
            return chunk

    @property
    def in_waiting(self):
        return len(self._out)

    def reset_input_buffer(self):
        with self._lock:
            self._out.clear()

    def close(self):
        self.closed = True
        self.is_open = False

    # ---- simulation -----------------------------------------------------
    def _tick(self):
        now = time.time()
        dt = (now - self._last) * self.speedup
        self._last = now
        for i in range(2):
            self.temp[i] += (self.target[i] - self.temp[i]) * min(1.0, dt * 0.05)
        self.bed += (self.bed_target - self.bed) * min(1.0, dt * 0.02)
        if self.paused:
            return
        # execute queued commands
        with self._lock:
            while self.queue and now >= self._busy_until:
                if self._wait:
                    if self._wait[0] == "tool" and abs(self.temp[self._wait[1]] - self.target[self._wait[1]]) > 2:
                        return
                    if self._wait[0] == "platform" and abs(self.bed - self.bed_target) > 2:
                        return
                    self._wait = None
                payload = self.queue.popleft()
                self.queue_bytes -= len(payload)
                self._execute(payload, now)

    def _execute(self, p, now):
        self.executed.append(p)
        cmd = p[0]
        if cmd == s3g.CMD_QUEUE_POINT_EXT:
            vals = struct.unpack_from("<iiiiiI", p, 1)
            steps = max(abs(vals[i] - self.pos[i]) for i in range(5))
            self._busy_until = now + steps * vals[5] / 1e6 / self.speedup
            self.pos = list(vals[:5])
        elif cmd == s3g.CMD_QUEUE_POINT_NEW:
            vals = struct.unpack_from("<iiiiiIB", p, 1)
            rel = vals[6]
            for i in range(5):
                if rel & (1 << i):
                    self.pos[i] += vals[i]
                else:
                    self.pos[i] = vals[i]
            self._busy_until = now + vals[5] / 1e6 / self.speedup
        elif cmd == s3g.CMD_QUEUE_POINT_X3G:
            vals = struct.unpack_from("<iiiiiIB", p, 1)
            rel = vals[6]
            steps = 0
            for i in range(5):
                if rel & (1 << i):
                    steps = max(steps, abs(vals[i]))
                    self.pos[i] += vals[i]
                else:
                    steps = max(steps, abs(vals[i] - self.pos[i]))
                    self.pos[i] = vals[i]
            self._busy_until = now + steps / max(1, vals[5]) / self.speedup
        elif cmd == s3g.CMD_SET_POSITION_EXT:
            self.pos = list(struct.unpack_from("<iiiii", p, 1))
        elif cmd in (s3g.CMD_FIND_AXES_MIN, s3g.CMD_FIND_AXES_MAX):
            self._busy_until = now + 2.0 / self.speedup
        elif cmd == s3g.CMD_RECALL_HOME:
            for i in range(5):
                if p[1] & (1 << i):
                    self.pos[i] = self.home_steps[i]
        elif cmd == s3g.CMD_DELAY:
            ms = struct.unpack_from("<I", p, 1)[0]
            self._busy_until = now + ms / 1000.0 / self.speedup
        elif cmd == s3g.CMD_TOOL_ACTION:
            tool, action, ln = p[1], p[2], p[3]
            data = p[4:4 + ln]
            if action == s3g.TA_SET_TEMP:
                self.target[tool] = struct.unpack("<h", data)[0]
            elif action == s3g.TA_SET_PLATFORM_TEMP:
                self.bed_target = struct.unpack("<h", data)[0]
        elif cmd == s3g.CMD_WAIT_FOR_TOOL:
            self._wait = ("tool", p[1])
        elif cmd == s3g.CMD_WAIT_FOR_PLATFORM:
            self._wait = ("platform",)
        elif cmd == s3g.CMD_BUILD_START:
            self.building = True
        elif cmd == s3g.CMD_BUILD_END:
            self.building = False

    def _respond(self, code, data=b""):
        payload = bytes([code]) + data
        pkt = bytearray(s3g.frame(payload))
        self._responses += 1
        if self.fail_crc_every and self._responses % self.fail_crc_every == 0:
            pkt[-1] ^= 0xFF
        self._out.extend(pkt)

    def _process(self):
        while True:
            # find start byte
            while self._in and self._in[0] != s3g.START_BYTE:
                del self._in[0]
            if len(self._in) < 2:
                return
            n = self._in[1]
            if len(self._in) < n + 3:
                return
            payload = bytes(self._in[2:2 + n])
            crc = self._in[2 + n]
            del self._in[:n + 3]
            if s3g.crc8(payload) != crc:
                self._respond(s3g.RC_CRC_MISMATCH)
                continue
            self._handle(payload)

    def _handle(self, p):
        cmd = p[0]
        if cmd in self.unsupported:
            self._respond(s3g.RC_UNSUPPORTED)
            return
        if s3g.is_action(p):
            if self.queue_bytes + len(p) > self.BUFFER_BYTES:
                self._respond(s3g.RC_BUFFER_OVERFLOW)
                return
            self.queue.append(p)
            self.queue_bytes += len(p)
            self._respond(s3g.RC_SUCCESS)
            return
        if cmd == s3g.CMD_GET_VERSION:
            self._respond(s3g.RC_SUCCESS, struct.pack("<H", self.version))
        elif cmd == s3g.CMD_GET_BUFFER_SIZE:
            self._respond(s3g.RC_SUCCESS, struct.pack("<I", self.BUFFER_BYTES - self.queue_bytes))
        elif cmd in (s3g.CMD_CLEAR_BUFFER, s3g.CMD_ABORT, s3g.CMD_EXTENDED_STOP):
            self.queue.clear()
            self.queue_bytes = 0
            self._wait = None
            if cmd == s3g.CMD_ABORT:
                self.target = [0, 0]
                self.bed_target = 0
                self.building = False
            self._respond(s3g.RC_SUCCESS)
        elif cmd == s3g.CMD_PAUSE:
            self.paused = not self.paused
            self._respond(s3g.RC_SUCCESS)
        elif cmd == s3g.CMD_IS_FINISHED:
            done = not self.queue and time.time() >= self._busy_until and not self._wait
            self._respond(s3g.RC_SUCCESS, bytes([1 if done else 0]))
        elif cmd == s3g.CMD_READ_EEPROM:
            off, count = struct.unpack_from("<HB", p, 1)
            self._respond(s3g.RC_SUCCESS, bytes(self.eeprom[off:off + count]))
        elif cmd == s3g.CMD_GET_POSITION_EXT:
            self._respond(s3g.RC_SUCCESS, struct.pack("<iiiiiH", *self.pos, 0))
        elif cmd == s3g.CMD_TOOL_QUERY:
            tool, q = p[1], p[2]
            if q == s3g.TQ_GET_TEMP:
                v = self.temp[tool]
            elif q == s3g.TQ_GET_TARGET_TEMP:
                v = self.target[tool]
            elif q == s3g.TQ_GET_PLATFORM_TEMP:
                v = self.bed
            elif q == s3g.TQ_GET_PLATFORM_TARGET:
                v = self.bed_target
            else:
                self._respond(s3g.RC_UNSUPPORTED)
                return
            self._respond(s3g.RC_SUCCESS, struct.pack("<h", int(round(v))))
        else:
            self._respond(s3g.RC_UNSUPPORTED)
