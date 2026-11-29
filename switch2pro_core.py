"""
switch2pro_core.py — shared protocol constants, user settings and input processing.

Both the GUI (switch2pro_gui.py) and the console version (switch2pro_ble.py) use
this module, so the button table, stick maths and settings live in one place.

Deliberately does NOT import vgamepad: importing vgamepad opens the ViGEmBus driver
at import time, which would make this module impossible to load (or test) on a
machine without the driver. Xbox button values are plain XInput constants instead.

Pipeline for every BLE notification (one per connection event; ~17/s on Windows 10):

    raw bytes -> buttons (remap, turbo) + sticks (center, deadzone, curve)
              -> OutputState -> write_gamepad() -> virtual Xbox 360 pad
"""

import ctypes
import json
import math
import os
import sys
import time
from collections import deque
from dataclasses import asdict, dataclass, field, fields

# ---------------------------------------------------------------------------
# BLE identifiers (reverse-engineered Switch 2 controller protocol)
# ---------------------------------------------------------------------------

NINTENDO_MANUFACTURER_ID = 1363              # Company ID in the BLE advertisement
SWITCH2_DATA_PREFIX = bytes([0x01, 0x00, 0x03, 0x7E])  # Marks Switch 2 controllers

INPUT_REPORT_UUID = "ab7de9be-89fe-49ad-828f-118f09df7fd2"   # notifies input state
WRITE_COMMAND_UUID = "649d4ac9-8eb7-4e6c-af44-1ea54fe5f005"  # accepts commands

# Light the player-1 LED. Format: cmd(0x09) 91 01 subcmd(0x07) 00 len 00 00 + payload
SET_LED_P1 = bytes([0x09, 0x91, 0x01, 0x07, 0x00, 0x08, 0x00, 0x00,
                    0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
# Two writes that switch the controller into extended (full) report mode.
ENABLE_FULL_REPORTS_1 = bytes([0x0C, 0x91, 0x01, 0x02, 0x00, 0x04, 0x00, 0x00,
                               0x2F, 0x00, 0x00, 0x00])
ENABLE_FULL_REPORTS_2 = bytes([0x0C, 0x91, 0x01, 0x04, 0x00, 0x04, 0x00, 0x00,
                               0x2F, 0x00, 0x00, 0x00])

# ---------------------------------------------------------------------------
# Input-report layout
#   bytes 3..8   : 48-bit button bitmap (read big-endian)
#   bytes 10..12 : left stick,  12-bit X + 12-bit Y packed into 3 bytes
#   bytes 13..15 : right stick, same packing
#
# The bit positions follow the "common" button format (input report 0x05) in
# ndeadly's switch2_controller_research/hid_reports.md. GL, GR, C and Capture come
# from that same table; the original 15 buttons were verified on hardware.
# ---------------------------------------------------------------------------

# Physical buttons, in the order the Settings window lists them.
PHYSICAL_BUTTONS = {
    "A":       0x000800000000,
    "B":       0x000400000000,
    "X":       0x000200000000,
    "Y":       0x000100000000,
    "L":       0x000000400000,
    "R":       0x004000000000,
    "ZL":      0x000000800000,
    "ZR":      0x008000000000,
    "Minus":   0x000001000000,
    "Plus":    0x000002000000,
    "Home":    0x000010000000,
    "Capture": 0x000020000000,
    "C":       0x000040000000,   # GameChat button
    "LStick":  0x000008000000,   # left stick click
    "RStick":  0x000004000000,   # right stick click
    "Up":      0x000000020000,
    "Down":    0x000000010000,
    "Left":    0x000000080000,
    "Right":   0x000000040000,
    "GL":      0x000000000200,   # left back button
    "GR":      0x000000000100,   # right back button
}

# What a physical button can be sent as. Values are XInput wButtons bits;
# LT / RT are the analog triggers (sent fully pulled), None sends nothing.
XBOX_OUTPUTS = {
    "A": 0x1000, "B": 0x2000, "X": 0x4000, "Y": 0x8000,
    "LB": 0x0100, "RB": 0x0200,
    "LT": "LT", "RT": "RT",
    "Back": 0x0020, "Start": 0x0010, "Guide": 0x0400,
    "LS": 0x0040, "RS": 0x0080,
    "Up": 0x0001, "Down": 0x0002, "Left": 0x0004, "Right": 0x0008,
    "None": None,
}

# "Xbox labels": the button printed A sends Xbox A, even though Nintendo puts it
# on the right. This is how the app has always behaved.
XBOX_LABEL_MAPPING = {
    "A": "A", "B": "B", "X": "X", "Y": "Y",
    "L": "LB", "R": "RB", "ZL": "LT", "ZR": "RT",
    "Minus": "Back", "Plus": "Start", "Home": "Guide",
    "Capture": "None", "C": "None",
    "LStick": "LS", "RStick": "RS",
    "Up": "Up", "Down": "Down", "Left": "Left", "Right": "Right",
    "GL": "None", "GR": "None",
}
# "Positional": the bottom face button is always Xbox A, wherever its label says.
POSITIONAL_MAPPING = {**XBOX_LABEL_MAPPING, "A": "B", "B": "A", "X": "Y", "Y": "X"}

# The sticks never reach the full 12-bit range; this fraction of it counts as
# full tilt (the old hard-coded STICK_SCALE = 1.7). Hardware calibration, not a
# sensitivity setting - users tune feel with the deadzones and curve instead.
STICK_RANGE = 1 / 1.7

# ---------------------------------------------------------------------------
# USB input report 0x09 (Pro Controller report, 64 bytes incl. report ID)
#   byte 0      : report ID 0x09
#   byte 1      : packet counter     byte 2 : power/status
#   bytes 3..5  : buttons (bit layout below)
#   bytes 6..8  : left stick,  bytes 9..11 : right stick (same 12-bit packing)
# Bit layout from ndeadly's hid_reports.md ("Input Report 0x09"), the format the
# controller streams over USB once started (see switch2pro_usb.py).
# ---------------------------------------------------------------------------
USB_REPORT_ID = 0x09
USB_COMMON_REPORT_ID = 0x05   # report ID + Bluetooth payload (see process_usb)
USB_BUTTON_BITS = {   # name: (byte index, mask)
    "B": (3, 0x01), "A": (3, 0x02), "Y": (3, 0x04), "X": (3, 0x08),
    "R": (3, 0x10), "ZR": (3, 0x20), "Plus": (3, 0x40), "RStick": (3, 0x80),
    "Down": (4, 0x01), "Right": (4, 0x02), "Left": (4, 0x04), "Up": (4, 0x08),
    "L": (4, 0x10), "ZL": (4, 0x20), "Minus": (4, 0x40), "LStick": (4, 0x80),
    "Home": (5, 0x01), "Capture": (5, 0x02), "GR": (5, 0x04), "GL": (5, 0x08),
    "C": (5, 0x10),
}


def _build_usb_tables():
    """Per button byte: 256-entry table mapping byte value -> BLE-style bitmap.

    USB and Bluetooth reports put the buttons in different bits. Translating to
    the Bluetooth layout means remapping, turbo and the tester work unchanged,
    and a lookup per byte is cheaper than testing 21 bits on every report.
    """
    tables = []
    for byte_index in (3, 4, 5):
        bits = [(mask, PHYSICAL_BUTTONS[name])
                for name, (b, mask) in USB_BUTTON_BITS.items() if b == byte_index]
        tables.append(tuple(sum(ble for mask, ble in bits if value & mask)
                            for value in range(256)))
    return tuple(tables)


_USB_TABLES = _build_usb_tables()

CURVES = ("linear", "precise", "aggressive")
CONNECTIONS = ("auto", "bluetooth", "usb")
_CURVE_EXPONENT = {"linear": 1.0, "precise": 2.0, "aggressive": 0.6}

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@dataclass
class Settings:
    """Everything the user can change. Saved as JSON; unknown keys are ignored."""
    mapping: dict = field(default_factory=lambda: dict(XBOX_LABEL_MAPPING))
    turbo: list = field(default_factory=list)        # physical button names
    turbo_rate_hz: float = 15.0

    left_deadzone: float = 0.10     # inner deadzone, fraction of full tilt (round)
    right_deadzone: float = 0.10
    outer_deadzone: float = 0.03    # last bit of travel that already counts as full
    anti_deadzone: float = 0.0      # smallest output once outside the deadzone
    curve: str = "linear"
    invert_left_y: bool = False
    invert_right_y: bool = False
    swap_sticks: bool = False

    auto_center: bool = True        # measure the sticks' resting point on connect
    high_priority: bool = False     # raise process priority (Fast mode)
    connection: str = "auto"        # "auto" (USB when plugged in), "bluetooth", "usb"
    auto_update: bool = True        # check GitHub on start and install new releases

    def copy(self) -> "Settings":
        return Settings.from_dict(asdict(self))

    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        s = cls()
        if not isinstance(data, dict):
            return s
        for f in fields(cls):
            if f.name in data:
                setattr(s, f.name, data[f.name])
        s._sanitize()
        return s

    def _sanitize(self):
        """Repair anything a hand-edited or older settings file got wrong."""
        mapping = dict(XBOX_LABEL_MAPPING)
        if isinstance(self.mapping, dict):
            for phys, out in self.mapping.items():
                if phys in PHYSICAL_BUTTONS and out in XBOX_OUTPUTS:
                    mapping[phys] = out
        self.mapping = mapping
        self.turbo = [b for b in (self.turbo if isinstance(self.turbo, list) else [])
                      if b in PHYSICAL_BUTTONS]

        def clamp(v, lo, hi, default):
            try:
                return max(lo, min(hi, float(v)))
            except (TypeError, ValueError):
                return default

        self.turbo_rate_hz = clamp(self.turbo_rate_hz, 2, 30, 15.0)
        self.left_deadzone = clamp(self.left_deadzone, 0, 0.5, 0.10)
        self.right_deadzone = clamp(self.right_deadzone, 0, 0.5, 0.10)
        self.outer_deadzone = clamp(self.outer_deadzone, 0, 0.4, 0.03)
        self.anti_deadzone = clamp(self.anti_deadzone, 0, 0.5, 0.0)
        if self.curve not in CURVES:
            self.curve = "linear"
        if self.connection not in CONNECTIONS:
            self.connection = "auto"
        for name in ("invert_left_y", "invert_right_y", "swap_sticks",
                     "auto_center", "high_priority", "auto_update"):
            setattr(self, name, bool(getattr(self, name)))


# Presets only touch responsiveness settings; button mapping is left alone.
PRESETS = {
    "Normal": dict(left_deadzone=0.10, right_deadzone=0.10, outer_deadzone=0.03,
                   anti_deadzone=0.0, curve="linear", auto_center=True,
                   high_priority=False),
    # Fast: tiny round deadzone (safe because the center is measured on connect),
    # straight 1:1 curve, and a higher process priority so a busy game can't
    # delay input handling.
    "Fast": dict(left_deadzone=0.03, right_deadzone=0.03, outer_deadzone=0.03,
                 anti_deadzone=0.0, curve="linear", auto_center=True,
                 high_priority=True),
}


def apply_preset(settings: Settings, name: str) -> Settings:
    new = settings.copy()
    for key, value in PRESETS[name].items():
        setattr(new, key, value)
    return new


def current_preset(settings: Settings) -> str:
    """'Normal', 'Fast' or 'Custom' - which preset the settings currently match."""
    for name, values in PRESETS.items():
        if all(math.isclose(getattr(settings, k), v) if isinstance(v, float)
               else getattr(settings, k) == v for k, v in values.items()):
            return name
    return "Custom"


def settings_path() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Switch2BTLink", "settings.json")


def load_settings(path: str | None = None) -> Settings:
    path = path or settings_path()
    try:
        with open(path, encoding="utf-8") as f:
            return Settings.from_dict(json.load(f))
    except (OSError, ValueError):
        return Settings()   # first run, or a broken file: fall back to defaults


def save_settings(settings: Settings, path: str | None = None) -> None:
    path = path or settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(asdict(settings), f, indent=2)
    os.replace(tmp, path)   # atomic: a crash mid-write never leaves half a file


HIGH_PRIORITY_CLASS = 0x80
NORMAL_PRIORITY_CLASS = 0x20


def _kernel32():
    """kernel32 with real signatures declared for the calls used here.

    Without argtypes/restype, ctypes treats every value as a 32-bit int. The
    "current process" pseudo-handle is -1 as a 64-bit value, so it came back
    truncated and SetPriorityClass rejected it as an invalid handle.
    """
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.argtypes = []
    k32.SetPriorityClass.restype = wintypes.BOOL
    k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.GetPriorityClass.restype = wintypes.DWORD
    k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
    return k32


def set_high_priority(enabled: bool) -> bool:
    """Raise (or restore) this process's Windows priority class. True on success."""
    if sys.platform != "win32":
        return False
    try:
        k32 = _kernel32()
        return bool(k32.SetPriorityClass(
            k32.GetCurrentProcess(),
            HIGH_PRIORITY_CLASS if enabled else NORMAL_PRIORITY_CLASS))
    except Exception:
        return False


def get_priority_class() -> int | None:
    """Current Windows priority class of this process (0x80 = high), or None."""
    if sys.platform != "win32":
        return None
    try:
        k32 = _kernel32()
        return k32.GetPriorityClass(k32.GetCurrentProcess()) or None
    except Exception:
        return None

# ---------------------------------------------------------------------------
# Stick maths
# ---------------------------------------------------------------------------


def unpack_stick(b) -> tuple[int, int]:
    """3 packed bytes -> raw (x, y), each 0..4095 with 2048 roughly centered."""
    raw_x = ((b[1] & 0x0F) << 8) | b[0]          # low 12 bits
    raw_y = (b[2] << 4) | ((b[1] & 0xF0) >> 4)   # high 12 bits
    return raw_x, raw_y


def shape_stick(x: float, y: float, inner: float, outer: float,
                anti: float, curve: str) -> tuple[float, float]:
    """
    Apply a round deadzone, outer deadzone, curve and anti-deadzone.

    x, y are in "full tilt = 1.0" units. The direction is kept and only the
    distance from center is reshaped, so diagonals behave like straight lines
    (a per-axis "square" deadzone would make slight diagonals snap to an axis).
    """
    mag = math.hypot(x, y)
    if mag <= inner or mag == 0.0:
        return 0.0, 0.0
    top = max(1.0 - outer, inner + 1e-6)
    t = min(1.0, (mag - inner) / (top - inner))   # 0..1 past the deadzone
    t = t ** _CURVE_EXPONENT.get(curve, 1.0)
    out = anti + (1.0 - anti) * t
    ox, oy = x / mag * out, y / mag * out
    return max(-1.0, min(1.0, ox)), max(-1.0, min(1.0, oy))


def _to_axis(v: float) -> int:
    return max(-32768, min(32767, int(round(v * 32767))))

# ---------------------------------------------------------------------------
# Processing
# ---------------------------------------------------------------------------


@dataclass
class OutputState:
    buttons: int = 0      # XInput wButtons
    lt: int = 0           # 0..255
    rt: int = 0
    lx: int = 0           # -32768..32767
    ly: int = 0
    rx: int = 0
    ry: int = 0


class _Compiled:
    """Settings flattened into lookup tuples, so the per-packet loop stays cheap."""

    def __init__(self, s: Settings):
        self.settings = s
        rows = []
        for phys, mask in PHYSICAL_BUTTONS.items():
            out = XBOX_OUTPUTS[s.mapping.get(phys, "None")]
            if out is None:
                continue
            rows.append((mask, out, phys in s.turbo))
        self.rows = tuple(rows)
        self.turbo_period = 1.0 / s.turbo_rate_hz


class PerfStats:
    """Timing of recent packets, written by the BLE thread, read by the GUI."""

    def __init__(self, window: float = 1.0):
        self.window = window
        self._samples = deque(maxlen=1024)   # (arrival time, gap, processing time)
        self._last = None
        self.total = 0

    def reset(self):
        self._samples.clear()
        self._last = None
        self.total = 0

    def record(self, arrived: float, processing: float):
        gap = arrived - self._last if self._last is not None else None
        self._last = arrived
        self.total += 1
        self._samples.append((arrived, gap, processing))

    def snapshot(self) -> dict | None:
        """Stats over the last `window` seconds, or None if no recent packets."""
        now = time.perf_counter()
        recent = [s for s in list(self._samples) if now - s[0] <= self.window]
        if not recent:
            return None
        gaps = [g for _, g, _ in recent if g is not None]
        procs = [p for _, _, p in recent]
        return {
            "rate": len(recent) / self.window,
            "gap_avg_ms": (sum(gaps) / len(gaps) * 1000) if gaps else 0.0,
            "gap_max_ms": (max(gaps) * 1000) if gaps else 0.0,
            "proc_avg_us": sum(procs) / len(procs) * 1e6,
            "proc_max_us": max(procs) * 1e6,
        }


class InputProcessor:
    """
    Turns raw notifications into OutputState according to the current Settings.

    configure() may be called from the GUI thread at any time: it builds a new
    _Compiled object and swaps one reference, and process() reads that reference
    once per packet, so a packet never sees half-old, half-new settings.
    """

    CALIBRATION_SAMPLES = 24       # ~0.2 s of packets
    # Raw units from 2048 still accepted as "at rest". Real sticks rest well off
    # 2048 (a tested Pro Controller 2 sat ~200 units off on two axes), so this is
    # generous; the "steady" check below is what rejects a stick being moved.
    CALIBRATION_LIMIT = 450

    def __init__(self, settings: Settings | None = None):
        self._cfg = _Compiled(settings or Settings())
        self.stats = PerfStats()
        self.centers = [[2048, 2048], [2048, 2048]]   # left, right
        self._calib = None
        self.messages = deque()        # human-readable notes for the log
        self._unknown_report = None    # last unknown USB report ID already reported
        # Last seen values, for the live tester in the GUI.
        self.raw_buttons = 0
        self.raw_sticks = ((0.0, 0.0), (0.0, 0.0))     # centered, full tilt = 1.0
        self.out_sticks = ((0.0, 0.0), (0.0, 0.0))     # after deadzone/curve

    @property
    def settings(self) -> Settings:
        return self._cfg.settings

    def configure(self, settings: Settings):
        self._cfg = _Compiled(settings)

    def start_calibration(self):
        """Measure the sticks' resting point from the next few packets."""
        self._calib = []

    def _feed_calibration(self, raw):
        self._calib.append(raw)
        if len(self._calib) < self.CALIBRATION_SAMPLES:
            return
        samples, self._calib = self._calib, None
        for i, side in enumerate(("Left", "Right")):
            xs = [s[i][0] for s in samples]
            ys = [s[i][1] for s in samples]
            at_rest = all(abs(v - 2048) <= self.CALIBRATION_LIMIT for v in xs + ys)
            steady = max(xs) - min(xs) < 60 and max(ys) - min(ys) < 60
            if at_rest and steady:
                cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
                self.centers[i] = [cx, cy]
                self.messages.append(
                    f"{side} stick center measured: offset "
                    f"({cx - 2048:+.0f}, {cy - 2048:+.0f}) raw units.")
            else:
                self.messages.append(
                    f"{side} stick was moving during center measurement - kept "
                    f"the previous center. Use 'Recalibrate' with sticks at rest.")

    def process(self, data, now: float | None = None) -> OutputState | None:
        """Bluetooth report (0x05 layout, see PHYSICAL_BUTTONS)."""
        if len(data) < 16:
            return None   # short/partial report
        return self.process_fields(int.from_bytes(data[3:9], "big"),
                                   data[10:13], data[13:16], now)

    def process_usb(self, data, now: float | None = None) -> OutputState | None:
        """
        A USB input report. The controller sends one of two formats, depending on
        who started it: 0x09 (Pro report - our own start-up commands, SDL,
        procon2tool) or 0x05 (the common report - seen after Steam restarted and
        re-initialised the controller). 0x05 over USB is the report ID followed by
        exactly the Bluetooth payload, so it reuses the Bluetooth parser.
        """
        if len(data) >= 12 and data[0] == USB_REPORT_ID:
            t = _USB_TABLES
            buttons = t[0][data[3]] | t[1][data[4]] | t[2][data[5]]
            return self.process_fields(buttons, data[6:9], data[9:12], now)
        if len(data) >= 17 and data[0] == USB_COMMON_REPORT_ID:
            return self.process(data[1:], now)
        if data and data[0] != self._unknown_report:
            # Never drop input silently: this is what made a "connected" app look
            # frozen before 0x05 was understood.
            self._unknown_report = data[0]
            self.messages.append(f"Controller sent an unknown USB report format "
                                 f"(0x{data[0]:02x}) - it can't be read. Unplug and "
                                 f"replug the controller.")
        return None

    def process_fields(self, buttons: int, left_stick, right_stick,
                       now: float | None = None) -> OutputState:
        cfg = self._cfg
        s = cfg.settings
        now = time.perf_counter() if now is None else now
        self.raw_buttons = buttons

        out = OutputState()
        turbo_on = int(now / (cfg.turbo_period / 2)) % 2 == 0
        for mask, target, turbo in cfg.rows:
            if not buttons & mask or (turbo and not turbo_on):
                continue
            if target == "LT":
                out.lt = 255
            elif target == "RT":
                out.rt = 255
            else:
                out.buttons |= target

        raw = (unpack_stick(left_stick), unpack_stick(right_stick))
        if self._calib is not None and s.auto_center:
            self._feed_calibration(raw)

        norm = []
        for i in (0, 1):
            cx, cy = self.centers[i] if s.auto_center else (2048, 2048)
            norm.append(((raw[i][0] - cx) / 2048 / STICK_RANGE,
                         (raw[i][1] - cy) / 2048 / STICK_RANGE))
        self.raw_sticks = (norm[0], norm[1])

        left = shape_stick(*norm[0], s.left_deadzone, s.outer_deadzone,
                           s.anti_deadzone, s.curve)
        right = shape_stick(*norm[1], s.right_deadzone, s.outer_deadzone,
                            s.anti_deadzone, s.curve)
        self.out_sticks = (left, right)
        if s.swap_sticks:
            left, right = right, left
        lx, ly = left
        rx, ry = right
        if s.invert_left_y:
            ly = -ly
        if s.invert_right_y:
            ry = -ry
        out.lx, out.ly, out.rx, out.ry = _to_axis(lx), _to_axis(ly), _to_axis(rx), _to_axis(ry)
        return out


def write_gamepad(gamepad, out: OutputState):
    """Push one OutputState to a vgamepad VX360Gamepad and send it."""
    # All buttons in one assignment instead of 15 press/release calls. vgamepad's
    # own press_button() does exactly this on the same report field.
    gamepad.report.wButtons = out.buttons
    gamepad.left_trigger(out.lt)
    gamepad.right_trigger(out.rt)
    gamepad.left_joystick(x_value=out.lx, y_value=out.ly)
    gamepad.right_joystick(x_value=out.rx, y_value=out.ry)
    gamepad.update()


def make_handler(processor: InputProcessor, gamepad, usb: bool = False):
    """Report callback: process, send to the pad, record timing.

    Bluetooth (bleak) calls it as handle(sender, data); USB as handle(None, data).
    """
    process = processor.process_usb if usb else processor.process

    def handle(_sender, data):
        arrived = time.perf_counter()
        out = process(data, arrived)
        if out is None:
            return
        write_gamepad(gamepad, out)
        processor.stats.record(arrived, time.perf_counter() - arrived)

    return handle
