# Switch2BTLink — Switch 2 Pro Controller over Bluetooth on PC

**What it does:** lets you use a Nintendo Switch 2 Pro Controller **wirelessly on Windows**. Windows can't do this natively — the controller speaks Bluetooth LE and never shows up as a gamepad. This tool connects to it directly over BLE and presents it to your games as a **virtual Xbox 360 controller**, so it works in Steam and everywhere else.

Comes with a small GUI: connection status, live input rate, activity log, one-click connect/disconnect.

## Setup — pick your style

Every variant needs the [ViGEmBus driver](https://github.com/nefarius/ViGEmBus/releases/latest) (creates the virtual controller). `setup.bat` can install it for you.

### 🟢 Easiest — just an .exe
1. Download `Switch2ProBLE.exe` from the [Releases](../../releases) page.
2. Download and run [`setup.bat`](setup.bat) once (installs the driver), or install [ViGEmBus](https://github.com/nefarius/ViGEmBus/releases/latest) yourself. Reboot.
3. Run the .exe. Done — no Python needed.

> The .exe is built automatically by GitHub Actions from this exact source — see the [workflow](.github/workflows/build.yml). Unsigned hobby executables sometimes trip generic antivirus heuristics; if in doubt, use one of the paths below and read the code yourself.

### 🟡 Mix — ZIP + auto-setup
1. Code → **Download ZIP**, extract.
2. Double-click **`setup.bat`** — checks/installs the driver, Python, and the two packages.
3. Double-click **`start_switch2pro.bat`** to launch.

### 🔴 Full DIY — everything by hand
1. Install [ViGEmBus](https://github.com/nefarius/ViGEmBus/releases/latest), reboot.
2. Install [Python 3.10+](https://www.python.org/downloads/) (tick *"Add python.exe to PATH"*).
3. `pip install bleak vgamepad`
4. `python switch2pro_gui.py` — or `python switch2pro_ble.py` for the minimal console version.
5. Optional: build your own .exe with `pip install pyinstaller` then `pyinstaller --onefile --noconsole --name Switch2ProBLE switch2pro_gui.py`.

## Usage

1. Make sure the controller is **not** connected to your Switch 2 (console asleep / controller off).
2. Press **Connect** in the GUI.
3. **Hold the sync button** (small button on the controller's top edge) until the status turns green.
4. Play.

## Troubleshooting

- **First attempts fail with "services not ready"** — normal on Windows, the tool auto-retries. Keep holding sync.
- **Controller refuses to connect after several rapid attempts** — internal cooldown; wait ~2 minutes.
- **"Could not create virtual gamepad"** — ViGEmBus missing/broken. Reinstall [v1.22.0](https://github.com/nefarius/ViGEmBus/releases/tag/v1.22.0), reboot.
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
