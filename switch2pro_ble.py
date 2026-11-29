"""
switch2pro_ble.py — Connect a Nintendo Switch 2 Pro Controller to Windows over Bluetooth LE
and expose it as a virtual Xbox 360 controller.

Every line of this file is readable — no compiled binary, nothing hidden.

How it works (the whole trick, in 4 steps):
  1. Scan for BLE advertisements with Nintendo's manufacturer ID (1363) and the
     Switch 2 controller data prefix (01 00 03 7E). No Windows pairing/bonding needed.
  2. Connect via GATT and subscribe to the input-report characteristic — the controller
     streams its full state as raw notifications - once per BLE connection event,
     which Windows 10 fixes at 60 ms (~17 Hz).
  3. Optionally write two small init commands (player LED pattern + enable extended reports).
  4. Parse each notification (button bitmap, 12-bit packed sticks), apply your
     settings (see switch2pro_core.py) and feed a virtual Xbox 360 pad created
     through the ViGEmBus driver.

Requirements (Windows 10/11):
  - Python 3.10+          https://python.org
  - pip install bleak vgamepad
  - ViGEmBus driver:      https://github.com/ViGEm/ViGEmBus/releases/latest
  - A Bluetooth 4.0+ adapter (BLE capable)

Usage:
  1. Make sure the controller is NOT connected to your Switch 2 (turn console off or
     put controller to sleep first).
  2. Run:  python switch2pro_ble.py
  3. When prompted, HOLD the small sync button on top of the controller until it connects.
  4. A virtual Xbox controller appears — use it in Steam or any game. Ctrl+C to quit.

Protocol knowledge credit: @german77's reverse-engineering work, and the open-source
joycon2py / joycon2cpp projects (MIT licensed) whose findings this is based on.
"""

import asyncio
import sys

try:
    from bleak import BleakScanner, BleakClient
    import vgamepad as vg
except ImportError:
    print("Missing dependencies. Run:  pip install bleak vgamepad")
    print("(vgamepad also needs the ViGEmBus driver installed — see header of this file)")
    sys.exit(1)

from switch2pro_core import (
    ENABLE_FULL_REPORTS_1, ENABLE_FULL_REPORTS_2, INPUT_REPORT_UUID,
    NINTENDO_MANUFACTURER_ID, SET_LED_P1, SWITCH2_DATA_PREFIX, WRITE_COMMAND_UUID,
    InputProcessor, current_preset, load_settings, make_handler, set_high_priority,
    settings_path,
)

# BLE identifiers, the button table and the stick maths live in switch2pro_core.py,
# shared with the GUI. Settings (deadzones, remapping, Fast mode) are edited in the
# GUI and saved to %APPDATA%\Switch2BTLink\settings.json; this console version
# reads the same file, so both behave the same.


async def find_controller():
    """Scan until a Switch 2 controller advertises (i.e. you hold its sync button)."""
    print("Scanning... HOLD the sync button (small button on top) on your controller.")
    found = asyncio.Event()
    result = []

    def on_advertisement(device, adv):
        data = adv.manufacturer_data.get(NINTENDO_MANUFACTURER_ID)
        if data and data.startswith(SWITCH2_DATA_PREFIX) and not result:
            result.append(device)
            found.set()

    scanner = BleakScanner(on_advertisement)
    await scanner.start()
    try:
        await found.wait()
    finally:
        await scanner.stop()

    device = result[0]
    print(f"Found: {device.name or 'Switch 2 controller'} ({device.address})")
    return device


async def run():
    settings = load_settings()
    print(f"Settings: {current_preset(settings)} mode ({settings_path()})")
    if settings.high_priority and set_high_priority(True):
        print("High process priority enabled.")
    processor = InputProcessor(settings)

    gamepad = vg.VX360Gamepad()   # creates the virtual Xbox pad (needs ViGEmBus)
    device = await find_controller()

    client = BleakClient(device.address)
    while True:
        try:
            if not client.is_connected:
                await client.connect()
                print("Connected. Initializing...")

                # Cosmetic + init writes. Not fatal if one fails on a firmware revision.
                try:
                    await client.write_gatt_char(WRITE_COMMAND_UUID, SET_LED_P1)
                    await client.write_gatt_char(WRITE_COMMAND_UUID, ENABLE_FULL_REPORTS_1)
                    await asyncio.sleep(0.5)
                    await client.write_gatt_char(WRITE_COMMAND_UUID, ENABLE_FULL_REPORTS_2)
                except Exception as e:
                    print(f"(init command failed, continuing anyway: {e})")

                if settings.auto_center:
                    processor.start_calibration()   # keep sticks still for a moment
                await client.start_notify(INPUT_REPORT_UUID, make_handler(processor, gamepad))
                print("Ready! Virtual Xbox 360 controller is live. Ctrl+C to quit.")

            while processor.messages:
                print(processor.messages.popleft())
            await asyncio.sleep(1)

        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"Connection lost ({e}). Hold sync button to reconnect...")
            try:
                if client.is_connected:
                    await client.disconnect()
            except Exception:
                pass
            await asyncio.sleep(3)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("\nBye!")
