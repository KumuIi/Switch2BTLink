"""
Tests for switch2pro_core - no controller, Bluetooth or ViGEmBus needed.

Run:  python -m unittest test_switch2pro_core
"""

import os
import sys
import tempfile
import unittest

from switch2pro_core import (
    HIGH_PRIORITY_CLASS, NORMAL_PRIORITY_CLASS, PHYSICAL_BUTTONS, POSITIONAL_MAPPING,
    STICK_RANGE, USB_BUTTON_BITS, InputProcessor, Settings, apply_preset, current_preset,
    get_priority_class, load_settings, save_settings, set_high_priority, shape_stick,
    unpack_stick, write_gamepad,
)

XA, XB, XX, XY = 0x1000, 0x2000, 0x4000, 0x8000
XLS = 0x0040


def pack_stick(x, y):
    return bytes([x & 0xFF, ((x >> 8) & 0x0F) | ((y & 0x0F) << 4), y >> 4])


def packet(*buttons, left=(2048, 2048), right=(2048, 2048)):
    bits = 0
    for b in buttons:
        bits |= PHYSICAL_BUTTONS[b]
    data = bytearray(16)
    data[3:9] = bits.to_bytes(6, "big")
    data[10:13] = pack_stick(*left)
    data[13:16] = pack_stick(*right)
    return data


def raw_for(fraction_of_full_tilt):
    """Raw stick value that is the given fraction of full tilt from center."""
    return int(round(2048 + fraction_of_full_tilt * STICK_RANGE * 2048))


class StickMaths(unittest.TestCase):
    def test_unpack_roundtrip(self):
        for x, y in ((0, 0), (4095, 4095), (2048, 2048), (123, 3999)):
            self.assertEqual(unpack_stick(pack_stick(x, y)), (x, y))

    def test_inside_deadzone_is_zero(self):
        self.assertEqual(shape_stick(0.05, 0.05, 0.10, 0.0, 0.0, "linear"), (0.0, 0.0))

    def test_round_deadzone_keeps_diagonals(self):
        # A per-axis (square) deadzone would kill this: each axis is below 0.10,
        # but the stick is clearly pushed diagonally.
        x, y = shape_stick(0.09, 0.09, 0.10, 0.0, 0.0, "linear")
        self.assertGreater(x, 0)
        self.assertAlmostEqual(x, y)

    def test_output_is_continuous_at_deadzone_edge(self):
        x, _ = shape_stick(0.1001, 0.0, 0.10, 0.0, 0.0, "linear")
        self.assertLess(x, 0.01)   # no jump straight to 10%

    def test_full_tilt_and_outer_deadzone(self):
        self.assertAlmostEqual(shape_stick(1.0, 0, 0.1, 0.0, 0, "linear")[0], 1.0)
        self.assertAlmostEqual(shape_stick(0.95, 0, 0.1, 0.05, 0, "linear")[0], 1.0)

    def test_anti_deadzone_sets_minimum(self):
        x, _ = shape_stick(0.1001, 0.0, 0.10, 0.0, 0.25, "linear")
        self.assertAlmostEqual(x, 0.25, places=2)

    def test_curves(self):
        lin = shape_stick(0.5, 0, 0, 0, 0, "linear")[0]
        pre = shape_stick(0.5, 0, 0, 0, 0, "precise")[0]
        agg = shape_stick(0.5, 0, 0, 0, 0, "aggressive")[0]
        self.assertLess(pre, lin)
        self.assertGreater(agg, lin)


class Processing(unittest.TestCase):
    def test_default_mapping_matches_old_behaviour(self):
        out = InputProcessor().process(packet("A", "ZR", "Home"))
        self.assertEqual(out.buttons, XA | 0x0400)
        self.assertEqual(out.rt, 255)
        self.assertEqual(out.lt, 0)

    def test_back_buttons_unmapped_by_default_then_remapped(self):
        p = InputProcessor()
        self.assertEqual(p.process(packet("GL", "GR", "C", "Capture")).buttons, 0)
        s = Settings()
        s.mapping.update(GL="A", GR="LS", C="LT")
        p.configure(s)
        out = p.process(packet("GL", "GR", "C"))
        self.assertEqual(out.buttons, XA | XLS)
        self.assertEqual(out.lt, 255)

    def test_positional_layout_swaps_face_buttons(self):
        s = Settings()
        s.mapping = dict(POSITIONAL_MAPPING)
        p = InputProcessor(s)
        self.assertEqual(p.process(packet("A")).buttons, XB)
        self.assertEqual(p.process(packet("Y")).buttons, XX)

    def test_none_disables_button(self):
        s = Settings()
        s.mapping["A"] = "None"
        self.assertEqual(InputProcessor(s).process(packet("A")).buttons, 0)

    def test_turbo_toggles(self):
        s = Settings(turbo=["A"], turbo_rate_hz=10)   # 10 Hz -> 50 ms on, 50 ms off
        p = InputProcessor(s)
        on = p.process(packet("A"), now=100.01).buttons
        off = p.process(packet("A"), now=100.06).buttons
        self.assertEqual({on, off}, {XA, 0})

    def test_sticks_deadzone_and_invert(self):
        p = InputProcessor()
        out = p.process(packet(left=(raw_for(0.05), 2048)))
        self.assertEqual((out.lx, out.ly), (0, 0))        # inside 10% deadzone
        out = p.process(packet(left=(2048, raw_for(1.0))))
        self.assertGreater(out.ly, 32000)                 # full up
        p.configure(Settings(invert_left_y=True))
        out = p.process(packet(left=(2048, raw_for(1.0))))
        self.assertLess(out.ly, -32000)

    def test_swap_sticks(self):
        p = InputProcessor(Settings(swap_sticks=True))
        out = p.process(packet(left=(raw_for(1.0), 2048)))
        self.assertEqual(out.lx, 0)
        self.assertGreater(out.rx, 32000)

    def test_short_packet_ignored(self):
        self.assertIsNone(InputProcessor().process(bytearray(10)))

    def test_calibration_removes_drift(self):
        # A stick resting 3% off center would drift with a 2% deadzone...
        drift = (raw_for(0.03), 2048)
        p = InputProcessor(apply_preset(Settings(), "Fast"))
        s = p.settings.copy()
        s.left_deadzone = 0.02
        p.configure(s)
        self.assertNotEqual(p.process(packet(left=drift)).lx, 0)
        # ...until the resting point is measured.
        p.start_calibration()
        for _ in range(InputProcessor.CALIBRATION_SAMPLES):
            p.process(packet(left=drift))
        self.assertEqual(p.process(packet(left=drift)).lx, 0)
        self.assertIn("center measured", p.messages[0])

    def test_calibration_rejects_moving_stick(self):
        p = InputProcessor()
        p.start_calibration()
        for i in range(InputProcessor.CALIBRATION_SAMPLES):
            p.process(packet(left=(2048 + (i % 2) * 150, 2048)))
        self.assertEqual(p.centers[0], [2048, 2048])
        self.assertIn("moving", p.messages[0])


class SettingsFile(unittest.TestCase):
    def test_roundtrip_and_sanitize(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "settings.json")
            s = apply_preset(Settings(), "Fast")
            s.mapping["GL"] = "A"
            save_settings(s, path)
            loaded = load_settings(path)
            self.assertEqual(loaded, s)
            self.assertEqual(current_preset(loaded), "Fast")

            with open(path, "w") as f:
                f.write('{"left_deadzone": 9, "curve": "wobbly", '
                        '"mapping": {"GL": "Nope", "Foo": "A"}, "turbo": ["A", "Zz"]}')
            bad = load_settings(path)
            self.assertEqual(bad.left_deadzone, 0.5)
            self.assertEqual(bad.curve, "linear")
            self.assertEqual(bad.mapping["GL"], "None")
            self.assertNotIn("Foo", bad.mapping)
            self.assertEqual(bad.turbo, ["A"])

    def test_missing_or_broken_file_gives_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(load_settings(os.path.join(d, "none.json")), Settings())
            path = os.path.join(d, "broken.json")
            with open(path, "w") as f:
                f.write("{not json")
            self.assertEqual(load_settings(path), Settings())

    def test_presets(self):
        self.assertEqual(current_preset(Settings()), "Normal")
        fast = apply_preset(Settings(), "Fast")
        self.assertEqual(current_preset(fast), "Fast")
        fast.left_deadzone = 0.07
        self.assertEqual(current_preset(fast), "Custom")


def usb_packet(*buttons, left=(2048, 2048), right=(2048, 2048), report_id=0x09):
    """A USB input report 0x09 as the HID interface delivers it (ID in byte 0)."""
    data = bytearray(64)
    data[0] = report_id
    for b in buttons:
        index, mask = USB_BUTTON_BITS[b]
        data[index] |= mask
    data[6:9] = pack_stick(*left)
    data[9:12] = pack_stick(*right)
    return data


class UsbReports(unittest.TestCase):
    def test_every_button_maps_to_its_bluetooth_bit(self):
        self.assertEqual(set(USB_BUTTON_BITS), set(PHYSICAL_BUTTONS))
        p = InputProcessor()
        for name in USB_BUTTON_BITS:
            p.process_usb(usb_packet(name))
            self.assertEqual(p.raw_buttons, PHYSICAL_BUTTONS[name], name)

    def test_all_buttons_at_once(self):
        p = InputProcessor()
        p.process_usb(usb_packet(*USB_BUTTON_BITS))
        expected = 0
        for m in PHYSICAL_BUTTONS.values():
            expected |= m
        self.assertEqual(p.raw_buttons, expected)

    def test_same_output_as_bluetooth(self):
        s = Settings()
        s.mapping.update(GL="A", GR="LT")
        ble, usb = InputProcessor(s), InputProcessor(s)
        stick = dict(left=(raw_for(0.5), raw_for(-0.3)), right=(raw_for(0.9), 2048))
        a = ble.process(packet("A", "ZR", "GL", "Up", "GR", **stick), now=1.0)
        b = usb.process_usb(usb_packet("A", "ZR", "GL", "Up", "GR", **stick), now=1.0)
        self.assertEqual(a, b)

    def test_usb_common_report_0x05(self):
        # After Steam re-initialises the controller it streams 0x05 over USB:
        # report ID + the Bluetooth payload. Same input -> same output.
        stick = dict(left=(raw_for(0.5), raw_for(-0.3)), right=(raw_for(0.9), 2048))
        ble = packet("A", "GL", "ZR", **stick)
        a = InputProcessor().process(ble, now=1.0)
        b = InputProcessor().process_usb(bytes([0x05]) + bytes(ble), now=1.0)
        self.assertEqual(a, b)

    def test_rejects_other_reports_and_says_so_once(self):
        p = InputProcessor()
        self.assertIsNone(p.process_usb(usb_packet(report_id=0x30)))
        self.assertIsNone(p.process_usb(usb_packet(report_id=0x30)))
        self.assertEqual(len(p.messages), 1)
        self.assertIn("0x30", p.messages[0])
        self.assertIsNone(p.process_usb(bytearray(8)))

    def test_connection_setting_sanitized(self):
        self.assertEqual(Settings.from_dict({"connection": "usb"}).connection, "usb")
        self.assertEqual(Settings.from_dict({"connection": "wifi"}).connection, "auto")

    def test_start_commands_are_well_formed(self):
        # Header byte 5 is the payload length: total = 8 + payload.
        from switch2pro_usb import START_COMMANDS
        for label, hexbytes in START_COMMANDS:
            data = bytes.fromhex(hexbytes)
            self.assertEqual(data[1:3], b"\x91\x00", label)   # USB command marker
            self.assertEqual(len(data), 8 + data[5], label)

    def test_guid_parse(self):
        from switch2pro_usb import GUID
        g = GUID.parse("{4D1E55B2-F16F-11CF-88CB-001111000030}")
        self.assertEqual((g.Data1, g.Data2, g.Data3), (0x4D1E55B2, 0xF16F, 0x11CF))
        self.assertEqual(bytes(g.Data4), bytes.fromhex("88CB001111000030"))


class Updater(unittest.TestCase):
    """switch2pro_update - everything except real network and process starts."""

    def setUp(self):
        import switch2pro_update as up
        self.up = up
        self.payload = b"pretend this is an exe" * 1000
        import hashlib
        self.info = {
            "asset_url": f"https://github.com/{up.REPO}/releases/download/v9.9.9/"
                         f"{up.ASSET_NAME}",
            "size": len(self.payload),
            "sha256": hashlib.sha256(self.payload).hexdigest(),
        }

    def fake_urlopen(self, body):
        import contextlib
        import io as _io

        @contextlib.contextmanager
        def urlopen(req, timeout=None):
            yield _io.BytesIO(body)
        return urlopen

    def download(self, body, **overrides):
        from unittest import mock
        info = dict(self.info, **overrides)
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(self.up.urllib.request, "urlopen", self.fake_urlopen(body)):
            try:
                path = self.up.download(info, d)
                with open(path, "rb") as f:
                    return f.read()
            finally:
                self.leftovers = os.listdir(d)

    def test_versions(self):
        p = self.up.parse_version
        self.assertEqual(p("v1.0.4"), (1, 0, 4))
        self.assertEqual(p("1.1"), (1, 1, 0))
        self.assertTrue(self.up.is_newer("v1.0.10", "1.0.9"))
        self.assertFalse(self.up.is_newer("v1.0.4", "1.1.0"))
        self.assertFalse(self.up.is_newer("v1.1.0", "1.1.0"))

    def test_release_info_from_github_json(self):
        info = self.up.release_info({
            "tag_name": "v1.2.0", "html_url": "https://example/rel",
            "assets": [{"name": "other.zip"},
                       {"name": self.up.ASSET_NAME, "size": 10,
                        "browser_download_url": "https://x/y",
                        "digest": "sha256:ABCDEF"}]})
        self.assertEqual((info["version"], info["size"], info["sha256"]),
                         ("v1.2.0", 10, "abcdef"))
        self.assertIsNone(self.up.release_info({"assets": []})["sha256"])

    def test_download_verified(self):
        self.assertEqual(self.download(self.payload), self.payload)

    def test_download_rejects_wrong_checksum(self):
        with self.assertRaisesRegex(self.up.UpdateError, "checksum"):
            self.download(self.payload[:-1] + b"X")
        self.assertEqual(self.leftovers, [])          # bad file deleted

    def test_download_rejects_wrong_size(self):
        with self.assertRaises(self.up.UpdateError):
            self.download(self.payload + b"extra")
        with self.assertRaises(self.up.UpdateError):
            self.download(self.payload[:100])
        self.assertEqual(self.leftovers, [])

    def test_download_refuses_without_digest_or_foreign_url(self):
        with self.assertRaisesRegex(self.up.UpdateError, "checksum"):
            self.download(self.payload, sha256=None)
        with self.assertRaises(self.up.UpdateError):
            self.download(self.payload, asset_url="https://evil.example/Switch2ProBLE.exe")

    def test_install_swaps_and_keeps_old(self):
        with tempfile.TemporaryDirectory() as d:
            target, new = os.path.join(d, "App.exe"), os.path.join(d, "new.download")
            for path, text in ((target, "old"), (new, "new")):
                with open(path, "w") as f:
                    f.write(text)
            self.up.install(new, target)
            with open(target) as f:
                self.assertEqual(f.read(), "new")
            with open(target + ".old") as f:
                self.assertEqual(f.read(), "old")
            self.up.cleanup_old(target)
            self.assertFalse(os.path.exists(target + ".old"))

    def test_install_rolls_back_if_new_file_missing(self):
        with tempfile.TemporaryDirectory() as d:
            target = os.path.join(d, "App.exe")
            with open(target, "w") as f:
                f.write("old")
            with self.assertRaises(OSError):
                self.up.install(os.path.join(d, "missing.download"), target)
            with open(target) as f:
                self.assertEqual(f.read(), "old")   # original put back

    def test_updated_from_flag(self):
        self.assertEqual(self.up.updated_from(["app.exe", "--updated-from=1.0.4"]), "1.0.4")
        self.assertIsNone(self.up.updated_from(["app.exe"]))

    def test_auto_update_setting(self):
        self.assertTrue(Settings().auto_update)
        self.assertFalse(Settings.from_dict({"auto_update": False}).auto_update)


@unittest.skipUnless(sys.platform == "win32", "Windows-only API")
class ProcessPriority(unittest.TestCase):
    def test_set_and_restore_high_priority(self):
        # Regression: without ctypes signatures the 64-bit pseudo-handle was
        # truncated and SetPriorityClass always failed.
        try:
            self.assertTrue(set_high_priority(True))
            self.assertEqual(get_priority_class(), HIGH_PRIORITY_CLASS)
        finally:
            self.assertTrue(set_high_priority(False))
        self.assertEqual(get_priority_class(), NORMAL_PRIORITY_CLASS)


class FakeGamepad:
    """Mimics the parts of vgamepad.VX360Gamepad that write_gamepad uses."""

    class Report:
        wButtons = 0

    def __init__(self):
        self.report = self.Report()
        self.calls = {}
        self.updates = 0

    def left_trigger(self, v): self.calls["lt"] = v
    def right_trigger(self, v): self.calls["rt"] = v
    def left_joystick(self, x_value, y_value): self.calls["l"] = (x_value, y_value)
    def right_joystick(self, x_value, y_value): self.calls["r"] = (x_value, y_value)
    def update(self): self.updates += 1


class GamepadOutput(unittest.TestCase):
    def test_write_gamepad(self):
        pad = FakeGamepad()
        out = InputProcessor().process(packet("A", "ZL", left=(2048, raw_for(1.0))))
        write_gamepad(pad, out)
        self.assertEqual(pad.report.wButtons, XA)
        self.assertEqual(pad.calls["lt"], 255)
        self.assertGreater(pad.calls["l"][1], 32000)
        self.assertEqual(pad.updates, 1)


if __name__ == "__main__":
    unittest.main()
