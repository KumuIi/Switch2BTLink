<div align="center">

<img src="assets/Switch2BTLink.png" alt="Switch2BTLink" width="180">

# Switch2BTLink

Use your Nintendo Switch 2 Pro Controller wirelessly on Windows — no app install on the controller side, no Windows pairing.

</div>

---

**What it does:** lets you use a Nintendo Switch 2 Pro Controller **wirelessly on Windows**. Windows can't do this natively — the controller speaks Bluetooth LE and never shows up as a gamepad. This tool connects to it directly over BLE and presents it to your games as a **virtual Xbox 360 controller**, so it works in Steam and everywhere else.

Comes with a small GUI: connection status, live input rate, activity log, one-click connect/disconnect.

## Setup — pick your style

Every variant needs the [ViGEmBus driver](https://github.com/nefarius/ViGEmBus/releases/latest) (creates the virtual controller). **The .exe now installs it for you** — the other paths use `setup.bat` or you do it by hand.

### 🟢 Easiest — just an .exe
1. Download `Switch2ProBLE.exe` from the [Releases](../../releases) page.
2. Run it. If the ViGEmBus driver isn't installed yet, the app offers to install it — click **Yes**, approve the Windows admin prompt, finish the setup wizard, and the app restarts itself.
3. Play. No Python, no separate downloads.

> **About that driver prompt:** the .exe carries the official ViGEmBus 1.22.0 installer, signed by its author (Nefarius, BSD-3-Clause) and bundled unmodified. CI downloads it and verifies the Authenticode signature at build time — see the [workflow](.github/workflows/build.yml). The app never installs anything silently: you get the real ViGEmBus wizard and Windows asks your permission, because a kernel driver can't be installed without it. Prefer to do it yourself? Click **No** and install [ViGEmBus](https://github.com/nefarius/ViGEmBus/releases/latest) manually.

> The .exe is built automatically by GitHub Actions from this exact source. Unsigned hobby executables sometimes trip generic antivirus heuristics — and an unsigned exe that launches a driver installer trips them a bit more readily. If in doubt, use one of the paths below and read the code yourself.

### 🟡 Mix — ZIP + auto-setup
1. Code → **Download ZIP**, extract.
2. Double-click **`setup.bat`** — checks/installs the driver, Python, and the two packages.
3. Double-click **`start_switch2pro.bat`** to launch.
4. Optional: double-click **`create_desktop_shortcut.bat`** to put a proper Switch2BTLink icon on your desktop instead of launching from the folder every time.

### 🔴 Full DIY — everything by hand
1. Install [ViGEmBus](https://github.com/nefarius/ViGEmBus/releases/latest), reboot.
2. Install [Python 3.10+](https://www.python.org/downloads/) (tick *"Add python.exe to PATH"*).
3. `pip install bleak vgamepad`
4. `python switch2pro_gui.py` — or `python switch2pro_ble.py` for the minimal console version.
5. Optional: build your own .exe with `pip install pyinstaller` then:

   ```
   pyinstaller --onefile --noconsole --name Switch2ProBLE ^
     --additional-hooks-dir pyinstaller_hooks ^
     switch2pro_gui.py
   ```

   `--additional-hooks-dir` is **required**. vgamepad loads `ViGEmClient.dll` through `ctypes` using a path built at runtime, so PyInstaller can't see it and silently omits it — the resulting exe dies at import. [`pyinstaller_hooks/hook-vgamepad.py`](pyinstaller_hooks/hook-vgamepad.py) collects it and fails the build if it can't. To also bundle the driver installer, drop `ViGEmBus_Setup.exe` in `vendor/` and add `--add-data "vendor/ViGEmBus_Setup.exe;vigem_driver"`.

## Desktop shortcut

The prebuilt `.exe` carries its own icon — drag it to your desktop, or right-click → *Send to* → *Desktop (create shortcut)*, and it looks right straight away.

Running from the ZIP or from source, you launch through `start_switch2pro.bat`, which would otherwise give you a generic script icon. Double-click **`create_desktop_shortcut.bat`** and it builds a proper shortcut using [`assets/Switch2BTLink.ico`](assets/Switch2BTLink.ico). The `.ico` is a normal multi-resolution icon (16→256 px), so feel free to point any shortcut of your own at it — right-click → *Properties* → *Change Icon*.

## Usage

1. Make sure the controller is **not** connected to your Switch 2 (console asleep / controller off).
2. Start the app — it begins searching for the controller right away (no need to press **Connect**; that button is only for restarting the search after a **Disconnect**).
3. **Hold the sync button** (small button on the controller's top edge) until the status turns green.
4. Play.

## Troubleshooting

- **First attempts fail with "services not ready"** — normal on Windows, the tool auto-retries. Keep holding sync.
- **Controller refuses to connect after several rapid attempts** — internal cooldown; wait ~2 minutes.
- **"Could not create virtual gamepad"** — ViGEmBus missing/broken. Reinstall [v1.22.0](https://github.com/nefarius/ViGEmBus/releases/tag/v1.22.0), reboot.
- **Driver setup finished but the app still says the driver is missing** — run the ViGEmBus setup a second time. This is a known quirk of the 1.22.0 release ("in-place upgrade doesn't work… you simply need to run the setup twice"). Reboot if that doesn't do it.
- **The .exe does nothing at all when double-clicked** — that was the v1.0 bug: the build was missing `ViGEmClient.dll`, and since it's built with `--noconsole` the crash was invisible. Fixed in v1.0.1; any failure now shows a dialog explaining itself. Grab the latest release.
- **Don't pair via Windows Bluetooth settings** — this tool connects directly; Windows pairing isn't needed and doesn't work.

## Limitations

No gyro, no rumble (a virtual Xbox pad can't express them), digital triggers. For gyro/mouse, see [joycon2cpp](https://github.com/TheFrano/joycon2cpp).

## Compatibility

**Tested on: Windows 10 (x64) with the Switch 2 Pro Controller only.**

Should theoretically also work on (untested — reports welcome):

- Windows 11 — same Bluetooth LE and ViGEm stack
- Windows 10 x86 / ARM64 — the ViGEmBus driver supports both
- Any Bluetooth 4.0+ adapter with BLE support

Not supported: Joy-Con 2 and NSO GameCube controllers (different data layout — use [joycon2cpp](https://github.com/TheFrano/joycon2cpp)), Windows versions older than 10, macOS/Linux (ViGEmBus is Windows-only).

## Questions / Issues

Found a bug or need help? Open a [GitHub issue](../../issues), DM me on Discord (**kumuii**), or mail me: [chripers08@gmail.com](mailto:chripers08@gmail.com)

## Credits

- BLE protocol reverse engineering: [@german77](https://github.com/german77)
- Prior art: [joycon2py](https://github.com/TheFrano/joycon2py) / [joycon2cpp](https://github.com/TheFrano/joycon2cpp) (MIT)
- Virtual gamepad: [ViGEmBus](https://github.com/nefarius/ViGEmBus) + [vgamepad](https://github.com/yannbouteiller/vgamepad)
- BLE stack: [bleak](https://github.com/hbldh/bleak)

## License

MIT — see [LICENSE](LICENSE).
