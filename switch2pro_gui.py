"""
switch2pro_gui.py — Switch 2 Pro Controller -> PC over Bluetooth LE, with a small GUI.

Shows connection status, live input rate, a full activity log (so you always see
what's happening in the background), and Connect / Disconnect buttons. Scanning
starts automatically on launch; Connect restarts it after a Disconnect.
Exposes the controller as a virtual Xbox 360 pad via the ViGEmBus driver.

Requirements (Windows 10/11):
  - Python 3.10+ with tkinter (included in the python.org installer)
  - pip install bleak vgamepad
  - ViGEmBus driver: https://github.com/nefarius/ViGEmBus/releases/latest
    (the prebuilt .exe bundles this installer and offers to run it on first
    launch if the driver is missing - see vigem_bootstrap.py)
  - Bluetooth 4.0+ adapter

Protocol credit: @german77's reverse engineering; joycon2py / joycon2cpp (MIT).
Console version: see switch2pro_ble.py in this repo.
"""

import asyncio
import os
import queue
import threading
import sys
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

try:
    from bleak import BleakScanner, BleakClient
    import vgamepad as vg
except Exception as _exc:  # noqa: BLE001 - see below; this must be broad
    # `except ImportError` is not enough here, and neither is (ImportError, OSError).
    # Three different exception types can come out of `import vgamepad`:
    #
    #  1. Missing ViGEmBus driver -> bare Exception("VIGEM_ERROR_BUS_NOT_FOUND").
    #     vgamepad creates its VBUS global at *module level* in virtual_gamepad.py,
    #     and check_err() raises plain Exception. So it happens on this import line,
    #     not when the user clicks Connect.
    #  2. Missing ViGEmClient.dll in a frozen build -> PyInstallerImportError,
    #     which subclasses OSError, NOT ImportError. This was the v1.0 bug.
    #  3. bleak/vgamepad not installed -> ImportError. Source runs only.
    #
    # Since we build with --noconsole, anything uncaught here means the exe appears
    # to do nothing at all when double-clicked. vigem_bootstrap tells the three
    # cases apart and, for a missing driver, offers to run the bundled installer.
    from vigem_bootstrap import handle_import_failure

    handle_import_failure(_exc)  # always exits
    sys.exit(1)  # unreachable, kept so static analysis sees the exit

# ----------------------------- BLE protocol --------------------------------

NINTENDO_MANUFACTURER_ID = 1363
SWITCH2_DATA_PREFIX = bytes([0x01, 0x00, 0x03, 0x7E])

INPUT_REPORT_UUID = "ab7de9be-89fe-49ad-828f-118f09df7fd2"
WRITE_COMMAND_UUID = "649d4ac9-8eb7-4e6c-af44-1ea54fe5f005"

SET_LED_P1 = bytes([0x09, 0x91, 0x01, 0x07, 0x00, 0x08, 0x00, 0x00,
                    0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
ENABLE_FULL_REPORTS_1 = bytes([0x0C, 0x91, 0x01, 0x02, 0x00, 0x04, 0x00, 0x00,
                               0x2F, 0x00, 0x00, 0x00])
ENABLE_FULL_REPORTS_2 = bytes([0x0C, 0x91, 0x01, 0x04, 0x00, 0x04, 0x00, 0x00,
                               0x2F, 0x00, 0x00, 0x00])

BUTTON_MASKS = {
    0x000800000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_A,
    0x000400000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_B,
    0x000200000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_X,
    0x000100000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_Y,
    0x004000000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_SHOULDER,
    0x000000400000: vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_SHOULDER,
    0x000000020000: vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_UP,
    0x000000040000: vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_RIGHT,
    0x000000010000: vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_DOWN,
    0x000000080000: vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_LEFT,
    0x000010000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_GUIDE,
    0x000001000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_BACK,
    0x000002000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_START,
    0x000004000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_THUMB,
    0x000008000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_THUMB,
}
MASK_ZL = 0x000000800000
MASK_ZR = 0x008000000000

STICK_DEADZONE = 0.08
STICK_SCALE = 1.7


def decode_stick(b):
    if len(b) != 3:
        return 0, 0
    raw_x = ((b[1] & 0x0F) << 8) | b[0]
    raw_y = (b[2] << 4) | ((b[1] & 0xF0) >> 4)
    x = (raw_x - 2048) / 2048.0
    y = (raw_y - 2048) / 2048.0
    if abs(x) < STICK_DEADZONE and abs(y) < STICK_DEADZONE:
        return 0, 0
    x = max(-1.0, min(1.0, x * STICK_SCALE))
    y = max(-1.0, min(1.0, y * STICK_SCALE))
    return int(x * 32767), int(y * 32767)


# ----------------------------- BLE worker ----------------------------------
# Runs the asyncio/BLE side in its own thread; talks to the GUI via a queue.

class Worker:
    def __init__(self, events: "queue.Queue"):
        self.events = events
        self.loop = None
        self.thread = None
        self.stop_event = None
        self.packet_count = 0          # read by GUI thread for pkt/s display

    # -- GUI-facing API --
    def start(self):
        self.thread = threading.Thread(target=self._thread_main, daemon=True)
        self.thread.start()

    def stop(self):
        if self.loop and self.stop_event:
            self.loop.call_soon_threadsafe(self.stop_event.set)

    # -- internals --
    def _emit(self, kind, *args):
        self.events.put((kind, args))

    def _log(self, msg):
        self._emit("log", msg)

    def _thread_main(self):
        try:
            asyncio.run(self._session())
        except Exception as e:
            self._log(f"Fatal error: {e}")
        self._emit("state", "stopped", "")

    def _handle_notification(self, gamepad):
        def handle(_sender, data):
            if len(data) < 16:
                return
            self.packet_count += 1
            buttons = int.from_bytes(data[3:9], "big")
            for mask, xusb in BUTTON_MASKS.items():
                (gamepad.press_button if buttons & mask
                 else gamepad.release_button)(xusb)
            gamepad.left_trigger(255 if buttons & MASK_ZL else 0)
            gamepad.right_trigger(255 if buttons & MASK_ZR else 0)
            lx, ly = decode_stick(data[10:13])
            rx, ry = decode_stick(data[13:16])
            gamepad.left_joystick(x_value=lx, y_value=ly)
            gamepad.right_joystick(x_value=rx, y_value=ry)
            gamepad.update()
        return handle

    async def _scan(self):
        """Scan until a Switch 2 controller advertises, or Disconnect is pressed."""
        found = asyncio.Event()
        result = []

        def on_adv(device, adv):
            data = adv.manufacturer_data.get(NINTENDO_MANUFACTURER_ID)
            if data and data.startswith(SWITCH2_DATA_PREFIX) and not result:
                result.append(device)
                found.set()

        scanner = BleakScanner(on_adv)
        await scanner.start()
        try:
            found_t = asyncio.create_task(found.wait())
            stop_t = asyncio.create_task(self.stop_event.wait())
            _, pending = await asyncio.wait({found_t, stop_t},
                                            return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
        finally:
            await scanner.stop()
        return result[0] if result else None

    async def _session(self):
        self.loop = asyncio.get_running_loop()
        self.stop_event = asyncio.Event()

        try:
            gamepad = vg.VX360Gamepad()
        except Exception as e:
            self._log(f"Could not create virtual gamepad: {e}")
            self._log("Is the ViGEmBus driver installed? "
                      "https://github.com/nefarius/ViGEmBus/releases/latest")
            return
        self._log("Virtual Xbox 360 pad created.")

        try:
            while not self.stop_event.is_set():
                self._emit("state", "scanning", "")
                self._log("Scanning — HOLD the sync button (small button on top edge)...")
                device = await self._scan()
                if device is None:
                    break  # user pressed Disconnect during scan

                name = device.name or "Switch 2 controller"
                self._log(f"Found {name} ({device.address}), connecting...")
                self._emit("state", "connecting", device.address)

                client = BleakClient(device.address)
                try:
                    await client.connect()

                    # Windows sometimes hands us the connection before service
                    # discovery finished — verify our characteristic is there,
                    # otherwise retry instead of failing with a cryptic error.
                    uuids = {c.uuid.lower()
                             for s in client.services for c in s.characteristics}
                    if INPUT_REPORT_UUID not in uuids:
                        raise RuntimeError("services not ready yet (normal on "
                                           "first attempt — retrying)")

                    for cmd, label in ((SET_LED_P1, "player LED"),
                                       (ENABLE_FULL_REPORTS_1, "report mode 1"),
                                       (ENABLE_FULL_REPORTS_2, "report mode 2")):
                        try:
                            await client.write_gatt_char(WRITE_COMMAND_UUID, cmd)
                            await asyncio.sleep(0.3)
                        except Exception:
                            self._log(f"(optional init '{label}' not accepted — harmless)")

                    await client.start_notify(INPUT_REPORT_UUID,
                                              self._handle_notification(gamepad))
                    self._emit("state", "connected", f"{name} ({device.address})")
                    self._log("Connected! Controller is live as an Xbox 360 pad.")

                    while client.is_connected and not self.stop_event.is_set():
                        await asyncio.sleep(0.5)

                    if self.stop_event.is_set():
                        self._log("Disconnecting (user request)...")
                    else:
                        self._log("Controller connection dropped.")
                        self._log("Tip: if reconnecting fails repeatedly, the "
                                  "controller enters a cooldown — wait ~2 minutes.")

                except Exception as e:
                    self._log(f"Attempt failed: {e}")
                    await asyncio.sleep(1.5)
                finally:
                    try:
                        if client.is_connected:
                            await client.disconnect()
                    except Exception:
                        pass
        finally:
            try:
                gamepad.reset()
                gamepad.update()
                del gamepad
            except Exception:
                pass
            self._log("Virtual pad removed. Stopped.")


# ------------------------------- GUI ---------------------------------------

STATE_COLORS = {"stopped": "#9e9e9e", "scanning": "#e6a817",
                "connecting": "#e6a817", "connected": "#2fa84f"}
STATE_TEXT = {"stopped": "Not connected", "scanning": "Scanning — hold sync button",
              "connecting": "Connecting...", "connected": "Connected"}


def _asset(name):
    """
    Absolute path to a file in assets/, whether frozen or running from source.

    PyInstaller onefile extracts bundled data to sys._MEIPASS; from source the
    assets folder sits next to this script.
    """
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "assets", name)


def _apply_window_icon(window):
    """
    Best-effort window/taskbar icon. Purely cosmetic, so every failure is ignored -
    a missing icon must never stop the app from running.
    """
    # Without an explicit AppUserModelID, Windows groups the window under the host
    # interpreter (pythonw.exe) and shows *its* icon in the taskbar. Only matters
    # when running from source; the frozen exe has its own identity.
    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("KumuIi.Switch2BTLink")
        except Exception:
            pass

    icon = _asset("Switch2BTLink.ico")
    if not os.path.isfile(icon):
        return
    try:
        window.iconbitmap(default=icon)
    except Exception:
        # Non-Windows Tk, or an .ico Tk dislikes. Fall back to a PhotoImage; keep a
        # reference on the window or Tk will garbage-collect it and drop the icon.
        try:
            png = _asset("Switch2BTLink.png")
            if os.path.isfile(png):
                window._icon_ref = tk.PhotoImage(file=png)
                window.iconphoto(True, window._icon_ref)
        except Exception:
            pass


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Switch 2 Pro — BLE Connector")
        self.geometry("560x420")
        self.minsize(460, 320)
        _apply_window_icon(self)

        self.events = queue.Queue()
        self.worker = None
        self.state = "stopped"
        self._last_count = 0

        # --- top: status row ---
        top = ttk.Frame(self, padding=(12, 10))
        top.pack(fill="x")
        self.dot = tk.Canvas(top, width=14, height=14, highlightthickness=0)
        self.dot_id = self.dot.create_oval(2, 2, 13, 13,
                                           fill=STATE_COLORS["stopped"], outline="")
        self.dot.pack(side="left")
        self.status_lbl = ttk.Label(top, text=STATE_TEXT["stopped"],
                                    font=("Segoe UI", 11, "bold"))
        self.status_lbl.pack(side="left", padx=(8, 0))
        self.rate_lbl = ttk.Label(top, text="", foreground="#666")
        self.rate_lbl.pack(side="right")

        # --- buttons ---
        btns = ttk.Frame(self, padding=(12, 0))
        btns.pack(fill="x")
        self.connect_btn = ttk.Button(btns, text="Connect", command=self.on_connect)
        self.connect_btn.pack(side="left")
        self.disconnect_btn = ttk.Button(btns, text="Disconnect",
                                         command=self.on_disconnect, state="disabled")
        self.disconnect_btn.pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="Clear log", command=self.on_clear).pack(side="right")

        # --- log ---
        self.log = ScrolledText(self, height=14, state="disabled",
                                font=("Consolas", 9), background="#1e1e1e",
                                foreground="#d4d4d4", borderwidth=0)
        self.log.pack(fill="both", expand=True, padx=12, pady=10)

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self._poll_events)
        self.after(1000, self._poll_rate)
        self._append_log("Welcome! Searching starts automatically - hold the controller's sync button.")
        # Start scanning right away instead of waiting for a Connect click. Done via
        # after() rather than calling on_connect() directly so the window is drawn
        # and mainloop is pumping events before the worker starts emitting them.
        self.after(200, self.on_connect)

    # --- actions ---
    def on_connect(self):
        if self.worker:
            return
        self.worker = Worker(self.events)
        self.worker.start()
        self.connect_btn.config(state="disabled")
        self.disconnect_btn.config(state="normal")

    def on_disconnect(self):
        if self.worker:
            self.worker.stop()
        self.disconnect_btn.config(state="disabled")

    def on_clear(self):
        self.log.config(state="normal")
        self.log.delete("1.0", "end")
        self.log.config(state="disabled")

    def on_close(self):
        if self.worker:
            self.worker.stop()
        self.after(300, self.destroy)

    # --- event pump ---
    def _append_log(self, msg):
        self.log.config(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def _set_state(self, state, detail):
        self.state = state
        self.dot.itemconfig(self.dot_id, fill=STATE_COLORS.get(state, "#9e9e9e"))
        text = STATE_TEXT.get(state, state)
        if state == "connected" and detail:
            text = f"Connected: {detail}"
        self.status_lbl.config(text=text)
        if state == "stopped":
            self.worker = None
            self.connect_btn.config(state="normal")
            self.disconnect_btn.config(state="disabled")
            self.rate_lbl.config(text="")

    def _poll_events(self):
        try:
            while True:
                kind, args = self.events.get_nowait()
                if kind == "log":
                    self._append_log(args[0])
                elif kind == "state":
                    self._set_state(args[0], args[1])
        except queue.Empty:
            pass
        self.after(100, self._poll_events)

    def _poll_rate(self):
        if self.worker and self.state == "connected":
            count = self.worker.packet_count
            self.rate_lbl.config(text=f"input: {count - self._last_count} pkt/s")
            self._last_count = count
        self.after(1000, self._poll_rate)


if __name__ == "__main__":
    App().mainloop()
