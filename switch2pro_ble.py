"""
switch2pro_ble.py — Connect a Nintendo Switch 2 Pro Controller to Windows over Bluetooth LE
and expose it as a virtual Xbox 360 controller.

Every line of this file is readable — no compiled binary, nothing hidden.

How it works (the whole trick, in 4 steps):
  1. Scan for BLE advertisements with Nintendo's manufacturer ID (1363) and the
     Switch 2 controller data prefix (01 00 03 7E). No Windows pairing/bonding needed.
  2. Connect via GATT and subscribe to the input-report characteristic — the controller
     streams its full state (~120Hz) as raw notifications.
  3. Optionally write two small init commands (player LED pattern + enable extended reports).
  4. Parse each notification (button bitmap, 12-bit packed sticks) and feed a virtual
     Xbox 360 pad created through the ViGEmBus driver.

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

# ---------------------------------------------------------------------------
# BLE identifiers (from reverse-engineered Switch 2 controller protocol)
# ---------------------------------------------------------------------------

NINTENDO_MANUFACTURER_ID = 1363              # Company ID in the BLE advertisement
SWITCH2_DATA_PREFIX = bytes([0x01, 0x00, 0x03, 0x7E])  # Marks Switch 2 controllers

# GATT characteristics on the controller
INPUT_REPORT_UUID = "ab7de9be-89fe-49ad-828f-118f09df7fd2"   # notifies input state
WRITE_COMMAND_UUID = "649d4ac9-8eb7-4e6c-af44-1ea54fe5f005"  # accepts commands (LEDs etc.)

# Command to light up the player-1 LED (cosmetic, also confirms the write channel works)
# Format: cmd(0x09) 91 01 subcmd(0x07=set LEDs) 00 len 00 00 + 8-byte payload
SET_LED_P1 = bytes([0x09, 0x91, 0x01, 0x07, 0x00, 0x08, 0x00, 0x00,
                    0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])

# Two writes that switch the controller into extended (full) report mode.
ENABLE_FULL_REPORTS_1 = bytes([0x0C, 0x91, 0x01, 0x02, 0x00, 0x04, 0x00, 0x00,
                               0x2F, 0x00, 0x00, 0x00])
ENABLE_FULL_REPORTS_2 = bytes([0x0C, 0x91, 0x01, 0x04, 0x00, 0x04, 0x00, 0x00,
                               0x2F, 0x00, 0x00, 0x00])

# ---------------------------------------------------------------------------
# Input-report layout (Pro Controller 2)
#   bytes 3..8   : 48-bit button bitmap (read big-endian below)
#   bytes 10..12 : left stick,  12-bit X + 12-bit Y packed into 3 bytes
#   bytes 13..15 : right stick, same packing
# ---------------------------------------------------------------------------

BUTTON_MASKS = {
    0x000800000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_A,
    0x000400000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_B,
    0x000200000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_X,
    0x000100000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_Y,
    0x004000000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_SHOULDER,   # R
    0x000000400000: vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_SHOULDER,    # L
    0x000000020000: vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_UP,
    0x000000040000: vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_RIGHT,
    0x000000010000: vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_DOWN,
    0x000000080000: vg.XUSB_BUTTON.XUSB_GAMEPAD_DPAD_LEFT,
    0x000010000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_GUIDE,            # Home
    0x000001000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_BACK,             # Minus
    0x000002000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_START,            # Plus
    0x000004000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_RIGHT_THUMB,      # R-stick click
    0x000008000000: vg.XUSB_BUTTON.XUSB_GAMEPAD_LEFT_THUMB,       # L-stick click
}
MASK_ZL = 0x000000800000
MASK_ZR = 0x008000000000

STICK_DEADZONE = 0.08
STICK_SCALE = 1.7   # Switch sticks don't reach the full 12-bit range; stretch to edges


def decode_stick(b: bytes) -> tuple[int, int]:
    """3 packed bytes -> (x, y) in Xbox range -32768..32767, centered & deadzoned."""
    if len(b) != 3:
        return 0, 0
    raw_x = ((b[1] & 0x0F) << 8) | b[0]          # low 12 bits
    raw_y = (b[2] << 4) | ((b[1] & 0xF0) >> 4)   # high 12 bits
    x = (raw_x - 2048) / 2048.0
    y = (raw_y - 2048) / 2048.0
    if abs(x) < STICK_DEADZONE and abs(y) < STICK_DEADZONE:
        return 0, 0
    x = max(-1.0, min(1.0, x * STICK_SCALE))
    y = max(-1.0, min(1.0, y * STICK_SCALE))
    return int(x * 32767), int(y * 32767)


def make_notification_handler(gamepad: "vg.VX360Gamepad"):
    """Returns a callback that translates each BLE notification into gamepad state."""

    def handle(_sender, data: bytearray):
        if len(data) < 16:
            return  # short/partial report, ignore

        buttons = int.from_bytes(data[3:9], byteorder="big")

        for mask, xusb_button in BUTTON_MASKS.items():
            if buttons & mask:
                gamepad.press_button(xusb_button)
            else:
                gamepad.release_button(xusb_button)

        gamepad.left_trigger(255 if buttons & MASK_ZL else 0)
        gamepad.right_trigger(255 if buttons & MASK_ZR else 0)

        lx, ly = decode_stick(data[10:13])
        rx, ry = decode_stick(data[13:16])
        gamepad.left_joystick(x_value=lx, y_value=ly)
        gamepad.right_joystick(x_value=rx, y_value=ry)

        gamepad.update()

    return handle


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

                await client.start_notify(INPUT_REPORT_UUID, make_notification_handler(gamepad))
                print("Ready! Virtual Xbox 360 controller is live. Ctrl+C to quit.")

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
