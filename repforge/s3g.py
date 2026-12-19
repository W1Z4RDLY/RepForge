"""The s3g binary protocol used by MakerBot Mightyboard / Sailfish firmware.

Packet framing on the wire:  0xD5 | length | payload... | crc8(payload)
A .x3g file is simply the payloads of buffered (action) commands, concatenated.
All multi-byte integers are little endian.
"""

import struct

START_BYTE = 0xD5
MAX_PAYLOAD = 32

# ---- Host query commands (answered immediately) ----
CMD_GET_VERSION = 0
CMD_INIT = 1
CMD_GET_BUFFER_SIZE = 2
CMD_CLEAR_BUFFER = 3
CMD_ABORT = 7
CMD_PAUSE = 8
CMD_TOOL_QUERY = 10
CMD_IS_FINISHED = 11
CMD_READ_EEPROM = 12
CMD_RESET = 17
CMD_GET_POSITION_EXT = 21
CMD_EXTENDED_STOP = 22
CMD_GET_MOTHERBOARD_STATUS = 23
CMD_GET_ADVANCED_VERSION = 27

# ---- Host action commands (go into the printer's command buffer) ----
CMD_FIND_AXES_MIN = 131
CMD_FIND_AXES_MAX = 132
CMD_DELAY = 133
CMD_CHANGE_TOOL = 134
CMD_WAIT_FOR_TOOL = 135
CMD_TOOL_ACTION = 136
CMD_ENABLE_AXES = 137
CMD_QUEUE_POINT_EXT = 139
CMD_SET_POSITION_EXT = 140
CMD_WAIT_FOR_PLATFORM = 141
CMD_QUEUE_POINT_NEW = 142
CMD_STORE_HOME = 143
CMD_RECALL_HOME = 144
CMD_SET_POT = 145
CMD_SET_LED = 146
CMD_BEEP = 147
CMD_WAIT_FOR_BUTTON = 148
CMD_DISPLAY_MESSAGE = 149
CMD_SET_BUILD_PERCENT = 150
CMD_QUEUE_SONG = 151
CMD_BUILD_START = 153
CMD_BUILD_END = 154
CMD_QUEUE_POINT_X3G = 155

# ---- Tool query sub-commands (via CMD_TOOL_QUERY) ----
TQ_GET_VERSION = 0
TQ_GET_TEMP = 2
TQ_IS_TOOL_READY = 22
TQ_GET_PLATFORM_TEMP = 30
TQ_GET_TARGET_TEMP = 32
TQ_GET_PLATFORM_TARGET = 33
TQ_IS_PLATFORM_READY = 35

# ---- Tool action sub-commands (via CMD_TOOL_ACTION) ----
TA_SET_TEMP = 3
TA_SET_FAN = 12          # extruder heatsink fan
TA_SET_VALVE = 13        # "extra output" - drives the part cooling fan on Mightyboards
TA_SET_PLATFORM_TEMP = 31

# ---- Response codes ----
RC_GENERIC_ERROR = 0x80
RC_SUCCESS = 0x81
RC_BUFFER_OVERFLOW = 0x82
RC_CRC_MISMATCH = 0x83
RC_UNSUPPORTED = 0x85
RC_DOWNSTREAM_TIMEOUT = 0x87
RC_TOOL_LOCK_TIMEOUT = 0x88
RC_CANCEL_BUILD = 0x89
RC_BUILDING_FROM_SD = 0x8A
RC_OVERHEAT = 0x8B
RC_PACKET_TIMEOUT = 0x8C

RESPONSE_NAMES = {
    RC_GENERIC_ERROR: "generic packet error",
    RC_SUCCESS: "success",
    RC_BUFFER_OVERFLOW: "command buffer full",
    RC_CRC_MISMATCH: "CRC mismatch",
    RC_UNSUPPORTED: "command not supported",
    RC_DOWNSTREAM_TIMEOUT: "toolhead not responding",
    RC_TOOL_LOCK_TIMEOUT: "tool lock timeout",
    RC_CANCEL_BUILD: "build cancelled on printer",
    RC_BUILDING_FROM_SD: "printer is busy printing from SD card",
    RC_OVERHEAT: "printer shut down: overheat",
    RC_PACKET_TIMEOUT: "packet timeout",
}

# Axis bit masks
AXIS_BITS = {"x": 0x01, "y": 0x02, "z": 0x04, "a": 0x08, "b": 0x10}


def crc8(data):
    """Dallas/Maxim (iButton) CRC-8, as used by the s3g protocol."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x01:
                crc = (crc >> 1) ^ 0x8C
            else:
                crc >>= 1
    return crc


def frame(payload):
    """Wrap a payload in an s3g packet for sending over serial."""
    payload = bytes(payload)
    if len(payload) > MAX_PAYLOAD:
        raise ValueError("s3g payload too long (%d bytes)" % len(payload))
    return bytes([START_BYTE, len(payload)]) + payload + bytes([crc8(payload)])


def is_action(payload):
    """Action (buffered) commands have the high bit set in their command byte."""
    return payload[0] >= 128


# ---------------------------------------------------------------------------
# Payload builders.  Each returns the raw payload bytes (no framing).
# ---------------------------------------------------------------------------

def get_version(host_version=40):
    return struct.pack("<BH", CMD_GET_VERSION, host_version)


def get_advanced_version(host_version=40):
    return struct.pack("<BH", CMD_GET_ADVANCED_VERSION, host_version)


def get_buffer_size():
    return bytes([CMD_GET_BUFFER_SIZE])


def clear_buffer():
    return bytes([CMD_CLEAR_BUFFER])


def abort():
    return bytes([CMD_ABORT])


def pause_resume():
    return bytes([CMD_PAUSE])


def is_finished():
    return bytes([CMD_IS_FINISHED])


def get_position_ext():
    return bytes([CMD_GET_POSITION_EXT])


def extended_stop(halt_steppers=True, clear_queue=True):
    flags = (0x01 if halt_steppers else 0) | (0x02 if clear_queue else 0)
    return struct.pack("<BB", CMD_EXTENDED_STOP, flags)


def tool_query(tool, query, extra=b""):
    return struct.pack("<BBB", CMD_TOOL_QUERY, tool, query) + extra


def get_tool_temp(tool):
    return tool_query(tool, TQ_GET_TEMP)


def get_tool_target(tool):
    return tool_query(tool, TQ_GET_TARGET_TEMP)


def get_platform_temp(tool=0):
    return tool_query(tool, TQ_GET_PLATFORM_TEMP)


def get_platform_target(tool=0):
    return tool_query(tool, TQ_GET_PLATFORM_TARGET)


def find_axes(axes, feedrate_us_per_step, timeout_s=45, maximum=False):
    mask = axes_mask(axes)
    cmd = CMD_FIND_AXES_MAX if maximum else CMD_FIND_AXES_MIN
    return struct.pack("<BBIH", cmd, mask, int(feedrate_us_per_step), int(timeout_s))


def delay(ms):
    return struct.pack("<BI", CMD_DELAY, int(max(0, ms)))


def change_tool(tool):
    return struct.pack("<BB", CMD_CHANGE_TOOL, tool)


def wait_for_tool(tool, poll_ms=100, timeout_s=1200):
    return struct.pack("<BBHH", CMD_WAIT_FOR_TOOL, tool, poll_ms, timeout_s)


def wait_for_platform(tool=0, poll_ms=100, timeout_s=1200):
    return struct.pack("<BBHH", CMD_WAIT_FOR_PLATFORM, tool, poll_ms, timeout_s)


def tool_action(tool, action, data=b""):
    return struct.pack("<BBBB", CMD_TOOL_ACTION, tool, action, len(data)) + data


def set_tool_temp(tool, celsius):
    return tool_action(tool, TA_SET_TEMP, struct.pack("<h", int(celsius)))


def set_platform_temp(celsius, tool=0):
    return tool_action(tool, TA_SET_PLATFORM_TEMP, struct.pack("<h", int(celsius)))


def set_cooling_fan(on, tool=0):
    return tool_action(tool, TA_SET_VALVE, bytes([1 if on else 0]))


def enable_axes(axes, enable=True):
    mask = axes_mask(axes) | (0x80 if enable else 0)
    return struct.pack("<BB", CMD_ENABLE_AXES, mask)


def queue_point_ext(steps, dda_us):
    """Command 139: absolute move, dda = microseconds per step of the dominant axis."""
    x, y, z, a, b = (int(v) for v in steps)
    return struct.pack("<BiiiiiI", CMD_QUEUE_POINT_EXT, x, y, z, a, b, max(1, int(dda_us)))


def queue_point_new(steps, duration_us, relative_mask):
    """Command 142: move with total duration; axes in relative_mask move relative.

    This is what ReplicatorG sends for 5D printing on Mightyboard firmware.
    """
    x, y, z, a, b = (int(v) for v in steps)
    return struct.pack("<BiiiiiIB", CMD_QUEUE_POINT_NEW, x, y, z, a, b,
                       max(1, int(duration_us)), relative_mask)


def read_eeprom(offset, count):
    return struct.pack("<BHB", CMD_READ_EEPROM, offset, count)


# Mightyboard EEPROM map
EEPROM_AXIS_INVERSION = 0x0002
EEPROM_HOME_POSITIONS = 0x000E   # 5 x int32, in steps


def queue_point_x3g(steps, dda_rate, relative_mask, distance_mm, feedrate_mm_s):
    """Command 155 (Sailfish / MakerBot 7.x): move with info for the accel planner."""
    x, y, z, a, b = (int(v) for v in steps)
    fr64 = int(min(65535, max(0, round(feedrate_mm_s * 64))))
    return struct.pack("<BiiiiiIBfH", CMD_QUEUE_POINT_X3G, x, y, z, a, b,
                       max(1, int(dda_rate)), relative_mask, float(distance_mm), fr64)


def set_position_ext(steps):
    x, y, z, a, b = (int(v) for v in steps)
    return struct.pack("<Biiiii", CMD_SET_POSITION_EXT, x, y, z, a, b)


def store_home(axes):
    return struct.pack("<BB", CMD_STORE_HOME, axes_mask(axes))


def recall_home(axes):
    return struct.pack("<BB", CMD_RECALL_HOME, axes_mask(axes))


def set_pot(axis, value):
    return struct.pack("<BBB", CMD_SET_POT, "xyzab".index(axis), max(0, min(127, int(value))))


def set_led(r, g, b, blink=0):
    return struct.pack("<BBBBBB", CMD_SET_LED, r, g, b, blink, 0)


def beep(freq, duration_ms):
    return struct.pack("<BHHB", CMD_BEEP, int(freq), int(duration_ms), 0)


def display_message(text, timeout_s=0, x=0, y=0, options=0):
    raw = text.encode("ascii", "replace")[: MAX_PAYLOAD - 6] + b"\x00"
    return struct.pack("<BBBBB", CMD_DISPLAY_MESSAGE, options, x, y, timeout_s) + raw


def set_build_percent(percent):
    return struct.pack("<BBB", CMD_SET_BUILD_PERCENT, max(0, min(100, int(percent))), 0)


def queue_song(song_id):
    return struct.pack("<BB", CMD_QUEUE_SONG, song_id)


def build_start(name):
    raw = name.encode("ascii", "replace")[: MAX_PAYLOAD - 6] + b"\x00"
    return struct.pack("<BI", CMD_BUILD_START, 0) + raw


def build_end():
    return struct.pack("<BB", CMD_BUILD_END, 0)


def axes_mask(axes):
    mask = 0
    for ax in axes:
        mask |= AXIS_BITS[ax.lower()]
    return mask


# ---------------------------------------------------------------------------
# Response parsing helpers
# ---------------------------------------------------------------------------

def parse_u16(data, offset=0):
    return struct.unpack_from("<H", data, offset)[0]


def parse_i16(data, offset=0):
    return struct.unpack_from("<h", data, offset)[0]


def parse_u32(data, offset=0):
    return struct.unpack_from("<I", data, offset)[0]


def parse_position(data):
    """Response body (after the response code) of CMD_GET_POSITION_EXT."""
    x, y, z, a, b = struct.unpack_from("<iiiii", data, 0)
    return (x, y, z, a, b)


def command_length(data, offset):
    """Length in bytes of the action command starting at data[offset] (for .x3g parsing)."""
    cmd = data[offset]
    fixed = {
        131: 8, 132: 8, 133: 5, 134: 2, 135: 6, 137: 2, 139: 25, 140: 21,
        141: 6, 142: 26, 143: 2, 144: 2, 145: 3, 146: 6, 147: 6, 148: 5,
        150: 3, 151: 2, 152: 2, 154: 2, 155: 32, 156: 2, 157: 21,
    }
    if cmd in fixed:
        return fixed[cmd]
    if cmd == CMD_TOOL_ACTION:
        return 4 + data[offset + 3]
    if cmd == CMD_DISPLAY_MESSAGE:
        end = data.index(0, offset + 5)
        return end - offset + 1
    if cmd == CMD_BUILD_START:
        end = data.index(0, offset + 5)
        return end - offset + 1
    raise ValueError("unknown s3g command %d at offset %d" % (cmd, offset))
