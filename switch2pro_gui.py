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
from dataclasses import asdict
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
# Identifiers, button table, stick maths and settings live in switch2pro_core.py,
# shared with the console version.

from switch2pro_core import (  # noqa: E402 - must follow the guarded vgamepad import
    CONNECTIONS, CURVES, ENABLE_FULL_REPORTS_1, ENABLE_FULL_REPORTS_2, INPUT_REPORT_UUID,
    NINTENDO_MANUFACTURER_ID, PHYSICAL_BUTTONS, POSITIONAL_MAPPING, SET_LED_P1,
    SWITCH2_DATA_PREFIX, WRITE_COMMAND_UUID, XBOX_LABEL_MAPPING, XBOX_OUTPUTS,
    InputProcessor, Settings, apply_preset, current_preset, load_settings,
    make_handler, save_settings, set_high_priority, settings_path,
)
import switch2pro_usb as usb  # noqa: E402
import switch2pro_update as updater  # noqa: E402


# ----------------------------- BLE worker ----------------------------------
# Runs the asyncio/BLE side in its own thread; talks to the GUI via a queue.

class Worker:
    def __init__(self, events: "queue.Queue", processor: InputProcessor,
                 watch_usb: bool = False):
        self.events = events
        self.processor = processor     # shared with the GUI (settings, stats, tester)
        self.watch_usb = watch_usb     # Auto mode: hand over to USB when plugged in
        self.switch_to = None
        self.loop = None
        self.thread = None
        self.stop_event = None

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
        if self.switch_to:
            self._emit("switch", self.switch_to)

    async def _wait_for_usb(self):
        while not usb.is_plugged_in():
            await asyncio.sleep(1.5)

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
            tasks = {found_t, stop_t}
            usb_t = None
            if self.watch_usb:
                usb_t = asyncio.create_task(self._wait_for_usb())
                tasks.add(usb_t)
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
        finally:
            await scanner.stop()
        if usb_t is not None and usb_t in done and not result:
            return "usb"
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
                if device == "usb":
                    self._log("USB cable detected - switching to the USB connection.")
                    self.switch_to = "usb"
                    break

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

                    self.processor.stats.reset()
                    if self.processor.settings.auto_center:
                        self.processor.start_calibration()
                    await client.start_notify(INPUT_REPORT_UUID,
                                              make_handler(self.processor, gamepad))
                    self._emit("state", "connected", f"{name} ({device.address})")
                    self._log("Connected! Controller is live as an Xbox 360 pad.")
                    if self.processor.settings.auto_center:
                        self._log("Measuring stick centers - leave the sticks at rest "
                                  "for a moment.")

                    while client.is_connected and not self.stop_event.is_set():
                        while self.processor.messages:
                            self._log(self.processor.messages.popleft())
                        await asyncio.sleep(0.25)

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


# ----------------------------- USB worker ----------------------------------
# Same GUI-facing API as Worker, but a plain thread: no asyncio needed for USB.

USB_STALL_SECONDS = 1.0   # no report for this long while connected -> reconnect


class UsbWorker:
    def __init__(self, events: "queue.Queue", processor: InputProcessor,
                 auto: bool = False):
        self.events = events
        self.processor = processor
        self.auto = auto               # Auto mode: fall back to Bluetooth when unplugged
        self.switch_to = None
        self.stop_event = threading.Event()
        self.thread = None
        self._last_msg = None

    def start(self):
        self.thread = threading.Thread(target=self._thread_main, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def _emit(self, kind, *args):
        self.events.put((kind, args))

    def _log(self, msg):
        self._emit("log", msg)

    def _log_once(self, msg):
        """Log a message unless it repeats the previous one (retry loops)."""
        if msg != self._last_msg:
            self._log(msg)
            self._last_msg = msg

    def _drain(self):
        while self.processor.messages:
            self._log(self.processor.messages.popleft())

    def _thread_main(self):
        try:
            self._session()
        except Exception as e:
            self._log(f"Fatal error: {e}")
        self._emit("state", "stopped", "")
        if self.switch_to:
            self._emit("switch", self.switch_to)

    def _session(self):
        try:
            gamepad = vg.VX360Gamepad()
        except Exception as e:
            self._log(f"Could not create virtual gamepad: {e}")
            self._log("Is the ViGEmBus driver installed? "
                      "https://github.com/nefarius/ViGEmBus/releases/latest")
            return
        self._log("Virtual Xbox 360 pad created.")
        handler = make_handler(self.processor, gamepad, usb=True)
        stop = self.stop_event
        started_by_us = False
        recovery = {"active": False}   # reopening after a stall, not a fresh connect

        def on_report(data):
            handler(None, data)

        def on_first():
            if recovery["active"]:
                recovery["active"] = False
                self._emit("state", "connected", "Switch 2 Pro Controller (USB cable)")
                self._log("USB input is flowing again.")
                self._last_msg = None
                return
            self.processor.stats.reset()
            if self.processor.settings.auto_center:
                self.processor.start_calibration()
            self._emit("state", "connected", "Switch 2 Pro Controller (USB cable)")
            self._log("Connected over USB! Controller is live as an Xbox 360 pad.")
            if not started_by_us:
                self._log("(USB input was already running - started by Steam or "
                          "procon2tool. If Steam also uses this controller, games may "
                          "see it twice; turn off Steam's Nintendo controller support "
                          "or close Steam.)")
            if self.processor.settings.auto_center:
                self._log("Measuring stick centers - leave the sticks at rest "
                          "for a moment.")
            self._last_msg = None

        try:
            while not stop.is_set():
                path = usb.find_hid_path()
                if path is None:
                    if self.auto:
                        self._log("USB cable unplugged - switching to Bluetooth.")
                        self.switch_to = "bluetooth"
                        return
                    self._emit("state", "waiting_usb", "")
                    self._log_once("Waiting for the controller - plug in the USB cable.")
                    stop.wait(1.0)
                    continue

                self._emit("state", "connecting", "USB")
                started_by_us = False
                try:
                    with usb.HidStream(path) as hid:
                        result = hid.stream(on_report, stop, first_timeout=0.5,
                                            on_first=on_first, on_idle=self._drain,
                                            stall_timeout=USB_STALL_SECONDS)
                        if result == "no_data":
                            self._log_once("Controller is plugged in but not sending "
                                           "input yet - sending USB start-up commands...")
                            try:
                                usb.send_start_commands()
                                started_by_us = True
                            except usb.UsbError as e:
                                self._log_once(str(e))
                                stop.wait(3.0)
                                continue
                            result = hid.stream(on_report, stop, first_timeout=2.0,
                                                on_first=on_first, on_idle=self._drain,
                                                stall_timeout=USB_STALL_SECONDS)
                    if result == "no_data":
                        self._log_once("Still no input after the start-up commands. "
                                       "Unplug and replug the controller.")
                        stop.wait(3.0)
                    elif result == "lost":
                        self._log("USB connection lost (cable unplugged?).")
                        self._last_msg = None
                        stop.wait(0.5)
                    elif result == "stalled":
                        # Watchdog: the controller streams every 4 ms, so a silent
                        # second means this read handle died without an error.
                        # Reopen it (and resend the start-up commands if needed).
                        self._log(f"No USB input for over {USB_STALL_SECONDS:g} s although "
                                  f"the controller is still plugged in - reconnecting...")
                        recovery["active"] = True
                        self._last_msg = None
                        stop.wait(0.2)
                except usb.UsbError as e:
                    self._log_once(str(e))
                    stop.wait(2.0)
            self._log("Disconnecting (user request)...")
        finally:
            try:
                gamepad.reset()
                gamepad.update()
                del gamepad
            except Exception:
                pass
            self._log("Virtual pad removed. Stopped.")


# ------------------------------- GUI ---------------------------------------

STATE_COLORS = {"stopped": "#9e9e9e", "scanning": "#e6a817", "waiting_usb": "#e6a817",
                "connecting": "#e6a817", "connected": "#2fa84f"}
STATE_TEXT = {"stopped": "Not connected", "scanning": "Scanning — hold sync button",
              "waiting_usb": "Waiting for USB cable",
              "connecting": "Connecting...", "connected": "Connected"}
CONNECTION_LABELS = {"auto": "Auto (USB cable when plugged in)",
                     "bluetooth": "Bluetooth only", "usb": "USB cable only"}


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


# ----------------------------- Settings window -----------------------------

BUTTON_LABELS = {
    "Minus": "Minus (−)", "Plus": "Plus (+)", "Capture": "Capture",
    "C": "C (GameChat)", "LStick": "L-stick click", "RStick": "R-stick click",
    "Up": "D-pad up", "Down": "D-pad down", "Left": "D-pad left",
    "Right": "D-pad right", "GL": "GL (back left)", "GR": "GR (back right)",
}
ACCENT = "#2f7de1"
PRESSED = "#2fa84f"
IDLE = "#d0d0d0"


class SettingsWindow(tk.Toplevel):
    """
    Live settings. Every change applies to the controller immediately (the app
    swaps the processor's settings) and is saved to disk a moment later.
    Also hosts the live testers: stick positions, pressed buttons, timing.
    """

    STICK_SIZE = 170
    STICK_R = 70

    def __init__(self, app: "App"):
        super().__init__(app)
        self.app = app
        self.title("Switch2BTLink — Settings")
        self.geometry("780x580")
        self.minsize(720, 540)
        self._loading = False          # True while copying settings into widgets
        self._vars = {}
        self._map_vars = {}
        self._turbo_vars = {}
        self._indicators = {}

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        nb.add(self._build_performance(nb), text="Performance")
        nb.add(self._build_sticks(nb), text="Sticks")
        nb.add(self._build_buttons(nb), text="Buttons")

        bottom = ttk.Frame(self, padding=(10, 4, 10, 10))
        bottom.pack(fill="x")
        ttk.Label(bottom, text="Changes apply instantly and are saved automatically.",
                  foreground="#666").pack(side="left")
        ttk.Button(bottom, text="Open settings folder",
                   command=self._open_folder).pack(side="left", padx=8)
        ttk.Button(bottom, text="Close", command=self.destroy).pack(side="right")
        ttk.Button(bottom, text="Reset all to defaults",
                   command=self._reset_defaults).pack(side="right", padx=8)

        self.load_from(self.app.settings)
        self._tick = 0
        self.after(33, self._refresh)

    # ---- tabs ----
    def _build_performance(self, parent):
        f = ttk.Frame(parent, padding=12)

        conn = ttk.Frame(f)
        conn.grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(conn, text="Connection", font=("Segoe UI", 11, "bold")).pack(
            side="left")
        self.conn_var = tk.StringVar()
        cb = ttk.Combobox(conn, textvariable=self.conn_var, state="readonly", width=32,
                          values=[CONNECTION_LABELS[c] for c in CONNECTIONS])
        cb.pack(side="left", padx=10)
        by_label = {v: k for k, v in CONNECTION_LABELS.items()}
        cb.bind("<<ComboboxSelected>>", lambda _e: self._changed(
            "connection", by_label[self.conn_var.get()]))
        ttk.Label(f, foreground="#444", wraplength=720, justify="left", text=(
            "USB cable: ~250 updates per second (every 4 ms). Bluetooth on Windows 10: "
            "~17 per second (every 60 ms). Applies on the next Connect; in Auto mode "
            "plugging or unplugging the cable switches over by itself.")).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(2, 12))

        ttk.Label(f, text="Mode", font=("Segoe UI", 11, "bold")).grid(
            row=2, column=0, sticky="w")
        modes = ttk.Frame(f)
        modes.grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 2))
        ttk.Button(modes, text="Normal", width=12,
                   command=lambda: self._preset("Normal")).pack(side="left")
        ttk.Button(modes, text="Fast", width=12,
                   command=lambda: self._preset("Fast")).pack(side="left", padx=8)
        self.mode_lbl = ttk.Label(modes, text="", font=("Segoe UI", 10, "bold"))
        self.mode_lbl.pack(side="left", padx=8)
        ttk.Label(f, wraplength=720, foreground="#444", justify="left", text=(
            "Fast mode shrinks the stick deadzones to 3% (safe because the stick "
            "centers are measured on connect), keeps a straight 1:1 response curve and "
            "raises the app's priority so a busy game can't delay input handling. "
            "Your button mapping is not touched. Changing a stick setting by hand "
            "switches the mode to Custom.")).grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(2, 10))

        self._check(f, "high_priority",
                    "High process priority (part of Fast mode)").grid(
            row=5, column=0, columnspan=2, sticky="w")
        row = ttk.Frame(f)
        row.grid(row=6, column=0, columnspan=2, sticky="w", pady=(2, 12))
        self._check(row, "auto_center",
                    "Measure stick centers on connect").pack(side="left")
        ttk.Button(row, text="Recalibrate now",
                   command=self._recalibrate).pack(side="left", padx=10)

        ttk.Label(f, text="Live responsiveness", font=("Segoe UI", 11, "bold")).grid(
            row=7, column=0, sticky="w")
        grid = ttk.Frame(f)
        grid.grid(row=8, column=0, columnspan=2, sticky="w", pady=(4, 6))
        self.readout = {}
        rows = [("rate", "Updates per second"),
                ("gap_avg", "Average time between updates"),
                ("gap_max", "Worst gap (last second)"),
                ("proc", "Time the app adds per update")]
        for i, (key, label) in enumerate(rows):
            ttk.Label(grid, text=label + ":").grid(row=i, column=0, sticky="w")
            lbl = ttk.Label(grid, text="-", font=("Consolas", 10, "bold"))
            lbl.grid(row=i, column=1, sticky="w", padx=(12, 0))
            self.readout[key] = lbl
        ttk.Label(f, wraplength=720, foreground="#666", justify="left", text=(
            "Over Bluetooth, Windows 10 fixes the rate at one update every 60 ms "
            "(about 17 per second) and apps can't change it - a steady 60 ms here is "
            "that Windows limit, not the app. Over the USB cable it is every 4 ms. "
            "Worst-gap spikes above the average usually mean radio interference (busy "
            "2.4 GHz Wi-Fi, distance, USB 3 devices near the adapter). Delay inside the "
            "controller and inside the game can't be measured here; for full "
            "press-to-screen latency, film controller and screen in 240 fps "
            "slow motion and count frames.")).grid(
            row=9, column=0, columnspan=2, sticky="w", pady=(4, 0))

        upd = ttk.Frame(f)
        upd.grid(row=10, column=0, columnspan=2, sticky="w", pady=(14, 0))
        ttk.Label(upd, text="Updates", font=("Segoe UI", 11, "bold")).pack(side="left")
        ttk.Label(upd, text=f"version {updater.APP_VERSION}",
                  foreground="#666").pack(side="left", padx=(8, 16))
        self._check(upd, "auto_update",
                    "Update automatically when the app starts").pack(side="left")
        ttk.Button(upd, text="Check now",
                   command=lambda: self.app.check_for_updates(manual=True)).pack(
            side="left", padx=10)
        return f

    def _build_sticks(self, parent):
        f = ttk.Frame(parent, padding=12)
        left = ttk.Frame(f)
        left.pack(side="left", fill="y")

        self._slider(left, "left_deadzone", "Left stick deadzone", 0, 0.30)
        self._slider(left, "right_deadzone", "Right stick deadzone", 0, 0.30)
        self._slider(left, "outer_deadzone", "Outer deadzone (full tilt sooner)",
                     0, 0.20)
        self._slider(left, "anti_deadzone",
                     "Anti-deadzone (for games with their own big deadzone)", 0, 0.30)

        ttk.Label(left, text="Response curve").pack(anchor="w", pady=(8, 0))
        curve = tk.StringVar()
        self._vars["curve"] = curve
        cb = ttk.Combobox(left, textvariable=curve, values=CURVES,
                          state="readonly", width=14)
        cb.pack(anchor="w")
        cb.bind("<<ComboboxSelected>>",
                lambda _e: self._changed("curve", curve.get()))
        ttk.Label(left, foreground="#666",
                  text="linear = 1:1    precise = slow start, fine aim    "
                       "aggressive = fast start").pack(anchor="w")

        for key, text in (("invert_left_y", "Invert left stick Y"),
                          ("invert_right_y", "Invert right stick Y"),
                          ("swap_sticks", "Swap left and right sticks")):
            self._check(left, key, text).pack(anchor="w", pady=(6, 0))

        right = ttk.Frame(f)
        right.pack(side="right", fill="y", padx=(12, 0))
        ttk.Label(right, text="Stick tester", font=("Segoe UI", 11, "bold")).pack()
        self.stick_canvases = []
        for name in ("Left stick", "Right stick"):
            ttk.Label(right, text=name).pack(pady=(4, 0))
            self.stick_canvases.append(self._stick_canvas(right))
        ttk.Label(right, foreground="#666", wraplength=200, justify="center",
                  text="grey = raw stick, blue = what games get, "
                       "dashed ring = deadzone").pack(pady=(4, 0))
        return f

    def _build_buttons(self, parent):
        f = ttk.Frame(parent, padding=12)
        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Label(top, text="Layout preset:").pack(side="left")
        ttk.Button(top, text="Xbox labels (default)",
                   command=lambda: self._layout(XBOX_LABEL_MAPPING)).pack(
            side="left", padx=(8, 0))
        ttk.Button(top, text="Positional (Xbox A at the bottom)",
                   command=lambda: self._layout(POSITIONAL_MAPPING)).pack(
            side="left", padx=8)
        ttk.Label(top, text="Turbo rate (Hz):").pack(side="left", padx=(16, 4))
        rate = tk.DoubleVar()
        self._vars["turbo_rate_hz"] = rate
        sb = ttk.Spinbox(top, from_=2, to=30, increment=1, width=5,
                         textvariable=rate,
                         command=lambda: self._spin_commit(rate))
        sb.pack(side="left")
        sb.bind("<FocusOut>", lambda _e: self._spin_commit(rate))
        sb.bind("<Return>", lambda _e: self._spin_commit(rate))

        ttk.Label(f, foreground="#666", wraplength=740, justify="left", text=(
            "Press a button on the controller and its dot lights up - handy for "
            "checking the back buttons. A virtual Xbox pad has no back paddles, so "
            "choose which Xbox button GL / GR (and C, Capture) should copy. "
            "Turbo repeats a held button automatically.")).pack(
            anchor="w", pady=(8, 6))

        table = ttk.Frame(f)
        table.pack(fill="both", expand=True)
        names = list(PHYSICAL_BUTTONS)
        half = (len(names) + 1) // 2
        for col, chunk in enumerate((names[:half], names[half:])):
            base = col * 5
            for h, text in enumerate(("", "Button", "Sends", "Turbo")):
                ttk.Label(table, text=text, foreground="#666").grid(
                    row=0, column=base + h, sticky="w", padx=2)
            for r, phys in enumerate(chunk, start=1):
                dot = tk.Canvas(table, width=12, height=12, highlightthickness=0)
                item = dot.create_oval(1, 1, 11, 11, fill=IDLE, outline="")
                dot.grid(row=r, column=base, padx=(0, 4), pady=2)
                self._indicators[phys] = (dot, item, False)
                ttk.Label(table, text=BUTTON_LABELS.get(phys, phys)).grid(
                    row=r, column=base + 1, sticky="w")
                var = tk.StringVar()
                self._map_vars[phys] = var
                cb = ttk.Combobox(table, textvariable=var,
                                  values=list(XBOX_OUTPUTS),
                                  state="readonly", width=8)
                cb.grid(row=r, column=base + 2, sticky="w", padx=4)
                cb.bind("<<ComboboxSelected>>", lambda _e: self._mapping_changed())
                tv = tk.BooleanVar()
                self._turbo_vars[phys] = tv
                ttk.Checkbutton(table, variable=tv,
                                command=self._mapping_changed).grid(
                    row=r, column=base + 3, sticky="w")
            ttk.Frame(table, width=28).grid(row=0, column=base + 4)
        return f

    # ---- widget helpers ----
    def _slider(self, parent, key, text, lo, hi):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(6, 0))
        ttk.Label(row, text=text).pack(anchor="w")
        inner = ttk.Frame(row)
        inner.pack(fill="x")
        var = tk.DoubleVar()
        self._vars[key] = var
        val = ttk.Label(inner, width=5)

        def show(*_):
            val.config(text=f"{var.get() * 100:.0f}%")

        def on_move(_v):
            show()
            self._changed(key, round(var.get(), 2))   # 1% steps

        ttk.Scale(inner, from_=lo, to=hi, variable=var, length=300,
                  command=on_move).pack(side="left")
        val.pack(side="left", padx=6)
        var.trace_add("write", show)

    def _check(self, parent, key, text):
        var = tk.BooleanVar()
        self._vars[key] = var
        return ttk.Checkbutton(parent, text=text, variable=var,
                               command=lambda: self._changed(key, var.get()))

    def _stick_canvas(self, parent):
        S, R = self.STICK_SIZE, self.STICK_R
        c = tk.Canvas(parent, width=S, height=S, background="#fafafa",
                      highlightthickness=1, highlightbackground="#ddd")
        c.pack()
        m = S / 2
        c.create_oval(m - R, m - R, m + R, m + R, outline="#bbb")
        c.create_line(m - R, m, m + R, m, fill="#eee")
        c.create_line(m, m - R, m, m + R, fill="#eee")
        items = {
            "dz": c.create_oval(m, m, m, m, outline="#e6a817", dash=(3, 2)),
            "raw": c.create_oval(m, m, m, m, fill="#9e9e9e", outline=""),
            "out": c.create_oval(m, m, m, m, fill=ACCENT, outline=""),
        }
        return c, items

    def _spin_commit(self, var):
        try:
            self._changed("turbo_rate_hz", float(var.get()))
        except (tk.TclError, ValueError):
            self.load_from(self.app.settings)    # junk typed in: show saved value

    # ---- settings <-> widgets ----
    def load_from(self, s: Settings):
        self._loading = True
        try:
            for key, var in self._vars.items():
                var.set(getattr(s, key))
            for phys, var in self._map_vars.items():
                var.set(s.mapping.get(phys, "None"))
            for phys, var in self._turbo_vars.items():
                var.set(phys in s.turbo)
            self.conn_var.set(CONNECTION_LABELS[s.connection])
            self._show_mode(s)
        finally:
            self._loading = False

    def _show_mode(self, s: Settings):
        self.mode_lbl.config(text=f"Current: {current_preset(s)}")

    def _commit(self, s: Settings):
        s = Settings.from_dict(asdict(s))       # clamp/validate
        self.app.update_settings(s)
        self._show_mode(s)
        return s

    def _changed(self, key, value):
        if self._loading:
            return
        s = self.app.settings.copy()
        setattr(s, key, value)
        self._commit(s)

    def _mapping_changed(self):
        if self._loading:
            return
        s = self.app.settings.copy()
        s.mapping = {p: v.get() for p, v in self._map_vars.items()}
        s.turbo = [p for p, v in self._turbo_vars.items() if v.get()]
        self._commit(s)

    def _preset(self, name):
        self.load_from(self._commit(apply_preset(self.app.settings, name)))

    def _layout(self, mapping):
        s = self.app.settings.copy()
        # Only the face buttons differ between layouts; keep the user's other choices.
        for phys in ("A", "B", "X", "Y"):
            s.mapping[phys] = mapping[phys]
        self.load_from(self._commit(s))

    def _reset_defaults(self):
        self.load_from(self._commit(Settings()))

    def _open_folder(self):
        folder = os.path.dirname(settings_path())
        try:
            os.makedirs(folder, exist_ok=True)
            os.startfile(folder)              # Windows only, like the rest of the app
        except (OSError, AttributeError):
            self.app._append_log(f"Settings folder: {folder}")

    def _recalibrate(self):
        self.app.processor.start_calibration()
        self.app._append_log("Recalibrating stick centers - leave the sticks at rest.")

    # ---- live view ----
    def _refresh(self):
        if not self.winfo_exists():
            return
        p = self.app.processor
        s = p.settings
        connected = self.app.state == "connected"

        buttons = p.raw_buttons if connected else 0
        for phys, (dot, item, lit) in self._indicators.items():
            on = bool(buttons & PHYSICAL_BUTTONS[phys])
            if on != lit:                      # only touch Tk when it changes
                dot.itemconfig(item, fill=PRESSED if on else IDLE)
                self._indicators[phys] = (dot, item, on)

        m, R = self.STICK_SIZE / 2, self.STICK_R
        for i, (c, items) in enumerate(self.stick_canvases):
            dz = (s.left_deadzone, s.right_deadzone)[i] * R
            c.coords(items["dz"], m - dz, m - dz, m + dz, m + dz)
            raw = p.raw_sticks[i] if connected else (0.0, 0.0)
            out = p.out_sticks[i] if connected else (0.0, 0.0)
            for key, (x, y), r in (("raw", raw, 5), ("out", out, 4)):
                x = max(-1.2, min(1.2, x))
                y = max(-1.2, min(1.2, y))
                px, py = m + x * R, m - y * R    # screen y grows downward
                c.coords(items[key], px - r, py - r, px + r, py + r)

        self._tick += 1
        if self._tick % 8 == 0:                  # ~4x per second is plenty for text
            snap = p.stats.snapshot() if connected else None
            if snap:
                self.readout["rate"].config(text=f"{snap['rate']:.0f} /s")
                self.readout["gap_avg"].config(text=f"{snap['gap_avg_ms']:.1f} ms")
                self.readout["gap_max"].config(text=f"{snap['gap_max_ms']:.1f} ms")
                self.readout["proc"].config(
                    text=f"{snap['proc_avg_us'] / 1000:.2f} ms avg, "
                         f"{snap['proc_max_us'] / 1000:.2f} ms max")
            else:
                for lbl in self.readout.values():
                    lbl.config(text="- (not connected)")
        self.after(33, self._refresh)


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"Switch 2 Pro — BLE Connector  v{updater.APP_VERSION}")
        self.geometry("640x420")
        self.minsize(460, 320)
        _apply_window_icon(self)

        self.events = queue.Queue()
        self.worker = None
        self.state = "stopped"
        self.settings_win = None
        self._save_job = None
        self._updating = False
        updater.cleanup_old()        # remove the exe a previous update replaced

        # One processor for the whole app run: it holds the settings, the stick
        # centers and the timing stats, and survives disconnect/reconnect.
        self.settings = load_settings()
        self.processor = InputProcessor(self.settings)
        self._startup_priority = (set_high_priority(True)
                                  if self.settings.high_priority else None)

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
        self.mode_lbl = ttk.Label(top, text="", foreground=ACCENT,
                                  font=("Segoe UI", 9, "bold"))
        self.mode_lbl.pack(side="right", padx=(0, 10))
        self._show_mode()

        # --- buttons ---
        btns = ttk.Frame(self, padding=(12, 0))
        btns.pack(fill="x")
        self.connect_btn = ttk.Button(btns, text="Connect", command=self.on_connect)
        self.connect_btn.pack(side="left")
        self.disconnect_btn = ttk.Button(btns, text="Disconnect",
                                         command=self.on_disconnect, state="disabled")
        self.disconnect_btn.pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="Clear log", command=self.on_clear).pack(side="right")
        ttk.Button(btns, text="Settings", command=self.on_settings).pack(
            side="right", padx=8)

        # --- log ---
        self.log = ScrolledText(self, height=14, state="disabled",
                                font=("Consolas", 9), background="#1e1e1e",
                                foreground="#d4d4d4", borderwidth=0)
        self.log.pack(fill="both", expand=True, padx=12, pady=10)

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self._poll_events)
        self.after(500, self._poll_rate)
        self._append_log("Welcome! Searching starts automatically - hold the controller's sync button.")
        if self._startup_priority is not None:
            self._append_log("High process priority " + ("enabled." if self._startup_priority
                                                         else "could not be set."))
        previous = updater.updated_from()
        if previous:
            self._append_log(f"Updated from v{previous} to v{updater.APP_VERSION}.")
        if self.settings.auto_update:
            self.after(1500, self.check_for_updates)
        # Start scanning right away instead of waiting for a Connect click. Done via
        # after() rather than calling on_connect() directly so the window is drawn
        # and mainloop is pumping events before the worker starts emitting them.
        self.after(200, self.on_connect)

    # --- actions ---
    def on_connect(self, mode=None):
        if self.worker:
            return
        choice = self.settings.connection
        if mode is None:
            if choice == "auto":
                mode = "usb" if usb.is_plugged_in() else "bluetooth"
            else:
                mode = choice
        if mode == "usb":
            self._append_log("Connection: USB cable (about 250 updates per second).")
            self.worker = UsbWorker(self.events, self.processor, auto=choice == "auto")
        else:
            self._append_log("Connection: Bluetooth" + (
                " - plug in the USB cable any time to switch." if choice == "auto"
                else "."))
            self.worker = Worker(self.events, self.processor, watch_usb=choice == "auto")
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
        self._save_now()
        if self.worker:
            self.worker.stop()
        self.after(300, self.destroy)

    def on_settings(self):
        if self.settings_win and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        self.settings_win = SettingsWindow(self)
        _apply_window_icon(self.settings_win)

    # --- updates ---
    def check_for_updates(self, manual=False):
        """Ask GitHub for a newer release in the background (never blocks the UI)."""
        if self._updating:
            return
        self._updating = True
        threading.Thread(target=self._update_thread, args=(manual,), daemon=True).start()

    def _update_thread(self, manual):
        emit = lambda *a: self.events.put(a)   # noqa: E731
        try:
            if manual:
                emit("log", ("Checking for updates...",))
            try:
                info = updater.check_latest()
            except updater.UpdateError as e:
                emit("log", (f"Update check failed: {e}" if manual else
                             "Couldn't check for updates (offline?) - continuing.",))
                return
            if info is None:
                if manual:
                    emit("log", (f"You have the latest version (v{updater.APP_VERSION}).",))
                return
            version = info["version"].lstrip("v")
            if not updater.is_frozen():
                emit("log", (f"Version {version} is available: {info['page']} - you're "
                             f"running from source, so update with 'git pull'.",))
                return
            emit("log", (f"Update available: v{updater.APP_VERSION} -> v{version}. "
                         f"Downloading...",))
            try:
                path = updater.download(info, os.path.dirname(sys.executable))
            except (updater.UpdateError, OSError) as e:
                emit("log", (f"Automatic update failed: {e}. Download it from "
                             f"{info['page']}",))
                return
            emit("update_ready", (path, version, info["page"]))
        finally:
            if not getattr(self, "_installing", False):
                self._updating = False

    def _install_update(self, path, version, page):
        self._installing = True
        self._append_log(f"Downloaded and verified v{version}. Installing and restarting...")
        self._save_now()
        if self.worker:
            self.worker.stop()

        def swap():
            try:
                exe = updater.install(path)
                updater.relaunch(exe)
            except OSError as e:
                self._append_log(f"Couldn't install the update ({e}). Download it from "
                                 f"{page}")
                self._installing = self._updating = False
                try:
                    os.remove(path)
                except OSError:
                    pass
                return
            self.destroy()

        self.after(800, swap)    # give the worker a moment to release the controller

    # --- settings ---
    def update_settings(self, new: Settings):
        """Apply new settings to the live controller right away; save shortly after."""
        old = self.settings
        self.settings = new
        self.processor.configure(new)
        if new.high_priority != old.high_priority:
            ok = set_high_priority(new.high_priority)
            if new.high_priority:
                self._append_log("High process priority " +
                                 ("enabled." if ok else "could not be set."))
        self._show_mode()
        # Sliders fire many times per second while dragged; write the file once
        # the user pauses instead of on every tiny movement.
        if self._save_job:
            self.after_cancel(self._save_job)
        self._save_job = self.after(500, self._save_now)

    def _save_now(self):
        if self._save_job:
            self.after_cancel(self._save_job)
            self._save_job = None
        try:
            save_settings(self.settings)
        except OSError as e:
            self._append_log(f"Could not save settings: {e}")

    def _show_mode(self):
        self.mode_lbl.config(text=f"{current_preset(self.settings)} mode")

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
                elif kind == "switch":
                    self.on_connect(args[0])
                elif kind == "update_ready":
                    self._install_update(*args)
        except queue.Empty:
            pass
        self.after(100, self._poll_events)

    def _poll_rate(self):
        snap = self.processor.stats.snapshot() if self.state == "connected" else None
        if snap:
            self.rate_lbl.config(text=f"{snap['rate']:.0f} updates/s · "
                                      f"avg {snap['gap_avg_ms']:.1f} ms · "
                                      f"worst {snap['gap_max_ms']:.0f} ms")
        else:
            self.rate_lbl.config(text="")
        self.after(500, self._poll_rate)


if __name__ == "__main__":
    App().mainloop()
