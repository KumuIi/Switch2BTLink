"""
switch2pro_usb.py — the Switch 2 Pro Controller over a USB cable (Windows).

Over USB the controller is a composite device:
  interface 0 : HID      - streams input report 0x09 every 4 ms (250/s) once started
  interface 1 : vendor   - bulk OUT/IN command channel (needs the WinUSB driver)
  interface 2-4: audio

Out of the box the controller does NOT stream input over USB: something has to send
a few start-up commands on interface 1 first. Steam does this, procon2tool does this,
and now this module does too. The command list is the one SDL (the library behind
Steam's controller support) sends - see START_COMMANDS below.

Everything here is plain Windows API through ctypes (hid.dll, winusb.dll,
cfgmgr32.dll), so no extra Python packages are needed. Like switch2pro_core, it does
not import vgamepad, so it can be loaded and tested without the ViGEmBus driver.
"""

import ctypes
import sys
import time
from ctypes import wintypes as wt

USB_VID_PID = "vid_057e&pid_2069"
COMMAND_INTERFACE = "mi_01"

# Start-up commands, in order, as sent by SDL's HIDAPI_DriverSwitch2_InitUSB
# (libsdl-org/SDL, src/joystick/hidapi/SDL_hidapi_switch2.c). Labels are SDL's.
# Format: cmd, 0x91, 0x00 (USB), subcmd, 0x00, payload length, 0x00 0x00, payload.
START_COMMANDS = [
    ("first init command", "07 91 00 01 00 00 00 00"),
    ("set feature mask (buttons, sticks, IMU, rumble)",
     "0c 91 00 02 00 04 00 00 27 00 00 00"),
    ("init command 0x11", "11 91 00 01 00 00 00 00"),
    ("rumble data", "0a 91 00 08 00 14 00 00 01 ff ff ff ff ff ff ff ff "
                    "35 00 46 00 00 00 00 00 00 00 00"),
    ("enable features", "0c 91 00 04 00 04 00 00 27 00 00 00"),
    ("init command 0x01/0x0c", "01 91 00 0c 00 00 00 00"),
    ("enable rumble", "01 91 00 01 00 00 00 00"),
    ("enable grip buttons", "08 91 00 02 00 04 00 00 01 00 00 00"),
    ("select input report 0x09", "03 91 00 0a 00 04 00 00 09 00 00 00"),
    ("start USB input", "03 91 00 0d 00 08 00 00 01 00 ff ff ff ff ff ff"),
    ("player 1 LED", "09 91 00 07 00 08 00 00 01 00 00 00 00 00 00 00"),
]


class UsbError(Exception):
    """Something the user can act on; the message is meant for the log."""


# ----------------------------- Windows API --------------------------------

if sys.platform == "win32":
    _hid = ctypes.WinDLL("hid")
    _cfg = ctypes.WinDLL("cfgmgr32")
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        _winusb = ctypes.WinDLL("winusb", use_last_error=True)
    except OSError:
        _winusb = None
else:   # lets the module import (and its pure parts be tested) elsewhere
    _hid = _cfg = _k32 = _winusb = None


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def parse(cls, text: str) -> "GUID":
        h = text.strip("{} ").replace("-", "")
        b = bytes.fromhex(h)
        return cls(int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16),
                   (ctypes.c_ubyte * 8)(*b[8:16]))


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                ("Offset", wt.DWORD), ("OffsetHigh", wt.DWORD), ("hEvent", wt.HANDLE)]


class USB_INTERFACE_DESCRIPTOR(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ubyte) for n in (
        "bLength", "bDescriptorType", "bInterfaceNumber", "bAlternateSetting",
        "bNumEndpoints", "bInterfaceClass", "bInterfaceSubClass",
        "bInterfaceProtocol", "iInterface")]


class WINUSB_PIPE_INFORMATION(ctypes.Structure):
    _fields_ = [("PipeType", ctypes.c_int), ("PipeId", ctypes.c_ubyte),
                ("MaximumPacketSize", wt.USHORT), ("Interval", ctypes.c_ubyte)]


GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
FILE_SHARE_RW = 0x3
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
ERROR_IO_PENDING = 997
ERROR_ACCESS_DENIED = 5
ERROR_SHARING_VIOLATION = 32
WAIT_OBJECT_0, WAIT_TIMEOUT = 0, 258
PIPE_TRANSFER_TIMEOUT = 0x03
USB_PIPE_BULK = 2
INVALID_HANDLE = wt.HANDLE(-1).value

if _k32:
    _k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p,
                                 wt.DWORD, wt.DWORD, wt.HANDLE]
    _k32.CreateFileW.restype = wt.HANDLE
    _k32.ReadFile.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD,
                              ctypes.POINTER(wt.DWORD), ctypes.POINTER(OVERLAPPED)]
    _k32.ReadFile.restype = wt.BOOL
    _k32.GetOverlappedResult.argtypes = [wt.HANDLE, ctypes.POINTER(OVERLAPPED),
                                         ctypes.POINTER(wt.DWORD), wt.BOOL]
    _k32.GetOverlappedResult.restype = wt.BOOL
    _k32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
    _k32.CreateEventW.restype = wt.HANDLE
    _k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    _k32.WaitForSingleObject.restype = wt.DWORD
    _k32.CancelIoEx.argtypes = [wt.HANDLE, ctypes.POINTER(OVERLAPPED)]
    _k32.CloseHandle.argtypes = [wt.HANDLE]
    _hid.HidD_GetHidGuid.argtypes = [ctypes.POINTER(GUID)]
    _cfg.CM_Get_Device_Interface_List_SizeW.argtypes = [
        ctypes.POINTER(wt.ULONG), ctypes.POINTER(GUID), wt.LPCWSTR, wt.ULONG]
    _cfg.CM_Get_Device_Interface_ListW.argtypes = [
        ctypes.POINTER(GUID), wt.LPCWSTR, ctypes.c_wchar_p, wt.ULONG, wt.ULONG]
if _winusb:
    _winusb.WinUsb_Initialize.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    _winusb.WinUsb_Initialize.restype = wt.BOOL
    _winusb.WinUsb_Free.argtypes = [ctypes.c_void_p]
    _winusb.WinUsb_QueryInterfaceSettings.argtypes = [
        ctypes.c_void_p, ctypes.c_ubyte, ctypes.POINTER(USB_INTERFACE_DESCRIPTOR)]
    _winusb.WinUsb_QueryInterfaceSettings.restype = wt.BOOL
    _winusb.WinUsb_QueryPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_ubyte,
                                         ctypes.POINTER(WINUSB_PIPE_INFORMATION)]
    _winusb.WinUsb_QueryPipe.restype = wt.BOOL
    _winusb.WinUsb_SetPipePolicy.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, wt.ULONG,
                                             wt.ULONG, ctypes.c_void_p]
    _winusb.WinUsb_SetPipePolicy.restype = wt.BOOL
    _winusb.WinUsb_WritePipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p,
                                         wt.ULONG, ctypes.POINTER(wt.ULONG), ctypes.c_void_p]
    _winusb.WinUsb_WritePipe.restype = wt.BOOL
    _winusb.WinUsb_ReadPipe.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p,
                                        wt.ULONG, ctypes.POINTER(wt.ULONG), ctypes.c_void_p]
    _winusb.WinUsb_ReadPipe.restype = wt.BOOL


def _interface_paths(guid: GUID) -> list[str]:
    """Device paths of all present interfaces of one interface class."""
    size = wt.ULONG()
    if _cfg.CM_Get_Device_Interface_List_SizeW(ctypes.byref(size), ctypes.byref(guid),
                                               None, 0) != 0 or size.value <= 1:
        return []
    buf = ctypes.create_unicode_buffer(size.value)
    if _cfg.CM_Get_Device_Interface_ListW(ctypes.byref(guid), None, buf, size.value, 0):
        return []
    return [p for p in buf[:size.value].split("\0") if p]


def find_hid_path() -> str | None:
    """Path of the controller's HID interface, or None if it isn't plugged in."""
    if not _hid:
        return None
    guid = GUID()
    _hid.HidD_GetHidGuid(ctypes.byref(guid))
    for p in _interface_paths(guid):
        if USB_VID_PID in p.lower():
            return p
    return None


def is_plugged_in() -> bool:
    return find_hid_path() is not None


def _command_interface_guids() -> list[GUID]:
    """Interface GUIDs the WinUSB driver (Zadig/libwdi) registered for interface 1."""
    import winreg
    base = r"SYSTEM\CurrentControlSet\Enum\USB\VID_057E&PID_2069&MI_01"
    guids = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
            for i in range(winreg.QueryInfoKey(k)[0]):
                inst = winreg.EnumKey(k, i)
                try:
                    with winreg.OpenKey(k, inst + r"\Device Parameters") as p:
                        for name in ("DeviceInterfaceGUIDs", "DeviceInterfaceGUID"):
                            try:
                                v, _ = winreg.QueryValueEx(p, name)
                            except OSError:
                                continue
                            for g in (v if isinstance(v, list) else [v]):
                                if g:
                                    guids.append(GUID.parse(g))
                except OSError:
                    continue
    except OSError:
        pass
    return guids


def find_command_path() -> str | None:
    for guid in _command_interface_guids():
        for p in _interface_paths(guid):
            low = p.lower()
            if USB_VID_PID in low and COMMAND_INTERFACE in low:
                return p
    return None


# ----------------------------- start-up -----------------------------------

def send_start_commands(log=print) -> None:
    """Send SDL's start-up sequence on interface 1. Raises UsbError with advice."""
    if not _winusb:
        raise UsbError("WinUSB isn't available on this system.")
    path = find_command_path()
    if path is None:
        raise UsbError(
            "The controller's USB command channel has no WinUSB driver, so the app "
            "can't start USB input. One-time fix: install WinUSB for 'Switch 2 Pro "
            "Controller (Interface 1)' with Zadig (the same step procon2tool needs).")
    h = _k32.CreateFileW(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_RW, None,
                         OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
    if h in (None, INVALID_HANDLE):
        err = ctypes.get_last_error()
        if err in (ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION):
            raise UsbError(
                "Another program is using the controller's USB command channel - "
                "usually Steam (its Nintendo controller support) or a procon2tool "
                "browser tab. Close it, unplug and replug the controller, then Connect.")
        raise UsbError(f"Couldn't open the USB command channel (Windows error {err}).")
    wh = ctypes.c_void_p()
    try:
        if not _winusb.WinUsb_Initialize(h, ctypes.byref(wh)):
            raise UsbError(f"WinUSB setup failed (Windows error {ctypes.get_last_error()}).")
        try:
            out_ep, in_ep = _bulk_endpoints(wh)
            for ep, ms in ((out_ep, 1000), (in_ep, 100)):
                t = wt.ULONG(ms)
                _winusb.WinUsb_SetPipePolicy(wh, ep, PIPE_TRANSFER_TIMEOUT,
                                             ctypes.sizeof(t), ctypes.byref(t))
            reply = ctypes.create_string_buffer(64)
            for label, hexbytes in START_COMMANDS:
                data = bytes.fromhex(hexbytes)
                sent = wt.ULONG()
                if not _winusb.WinUsb_WritePipe(wh, out_ep, data, len(data),
                                                ctypes.byref(sent), None):
                    raise UsbError(f"Start-up command '{label}' failed "
                                   f"(Windows error {ctypes.get_last_error()}).")
                # SDL reads a reply after every command but doesn't require one.
                got = wt.ULONG()
                _winusb.WinUsb_ReadPipe(wh, in_ep, reply, 64, ctypes.byref(got), None)
        finally:
            _winusb.WinUsb_Free(wh)
    finally:
        _k32.CloseHandle(h)


def _bulk_endpoints(wh) -> tuple[int, int]:
    """(bulk OUT, bulk IN) endpoint addresses; falls back to 0x02 / 0x82."""
    out_ep, in_ep = 0x02, 0x82
    desc = USB_INTERFACE_DESCRIPTOR()
    if _winusb.WinUsb_QueryInterfaceSettings(wh, 0, ctypes.byref(desc)):
        for i in range(desc.bNumEndpoints):
            pipe = WINUSB_PIPE_INFORMATION()
            if (_winusb.WinUsb_QueryPipe(wh, 0, i, ctypes.byref(pipe))
                    and pipe.PipeType == USB_PIPE_BULK):
                if pipe.PipeId & 0x80:
                    in_ep = pipe.PipeId
                else:
                    out_ep = pipe.PipeId
    return out_ep, in_ep

# ----------------------------- input stream -------------------------------


class HidStream:
    """Overlapped reads from the HID interface, so a stop request is never stuck
    behind a blocking ReadFile. Opened shared: Steam can read at the same time."""

    def __init__(self, path: str):
        self.handle = _k32.CreateFileW(path, GENERIC_READ, FILE_SHARE_RW, None,
                                       OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
        if self.handle in (None, INVALID_HANDLE):
            raise UsbError(f"Couldn't open the controller's input "
                           f"(Windows error {ctypes.get_last_error()}).")
        self.event = _k32.CreateEventW(None, True, False, None)

    def close(self):
        if self.handle not in (None, INVALID_HANDLE):
            _k32.CancelIoEx(self.handle, None)
            _k32.CloseHandle(self.handle)
            self.handle = None
        if self.event:
            _k32.CloseHandle(self.event)
            self.event = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def stream(self, on_report, stop, first_timeout=None, on_first=None,
               on_idle=None, stall_timeout=None) -> str:
        """
        Call on_report(data) for every input report until stopped.

        Returns "stopped" (stop event set), "no_data" (nothing within
        first_timeout seconds), "stalled" (reports had been arriving, then none
        for stall_timeout seconds) or "lost" (read failed - usually unplugged).
        on_idle() runs about every 250 ms, for housekeeping in the caller's thread.

        Why "stalled" exists: a read handle can stop receiving reports without any
        error while the controller keeps streaming to everyone else (seen in
        testing, around Steam restarting / a second app reading the controller).
        The controller sends every 4 ms, so a second of silence means this handle
        is dead and the caller should reopen it.
        """
        buf = ctypes.create_string_buffer(64)
        got = wt.DWORD()
        ov = OVERLAPPED(hEvent=self.event)
        started = time.monotonic()
        seen = False
        last_idle = last_report = started
        while not stop.is_set():
            ok = _k32.ReadFile(self.handle, buf, 64, None, ctypes.byref(ov))
            if not ok and ctypes.get_last_error() != ERROR_IO_PENDING:
                return "lost"
            while True:
                r = _k32.WaitForSingleObject(self.event, 250)
                if r == WAIT_OBJECT_0:
                    break
                if r != WAIT_TIMEOUT:
                    return "lost"
                now = time.monotonic()
                reason = None
                if stop.is_set():
                    reason = "stopped"
                elif not seen and first_timeout is not None and now - started > first_timeout:
                    reason = "no_data"
                elif seen and stall_timeout is not None and now - last_report > stall_timeout:
                    reason = "stalled"
                if reason:
                    _k32.CancelIoEx(self.handle, ctypes.byref(ov))
                    _k32.GetOverlappedResult(self.handle, ctypes.byref(ov),
                                             ctypes.byref(got), True)
                    return reason
                if on_idle:
                    on_idle()
                    last_idle = now
            if not _k32.GetOverlappedResult(self.handle, ctypes.byref(ov),
                                            ctypes.byref(got), False):
                return "lost"
            last_report = time.monotonic()
            if not seen:
                seen = True
                if on_first:
                    on_first()
            on_report(buf.raw[:got.value])
            if on_idle and time.monotonic() - last_idle > 0.25:
                on_idle()
                last_idle = time.monotonic()
        return "stopped"
