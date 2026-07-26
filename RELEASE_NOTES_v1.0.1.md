# v1.0.1 — the .exe actually runs now (and installs the driver for you)

**If you downloaded v1.0 and nothing happened when you double-clicked it, that was a bug on my end, not your PC.** This release fixes it. Just download `Switch2ProBLE.exe` below and run it.

## Fixed: v1.0's .exe couldn't start at all

The v1.0 build was missing `ViGEmClient.dll`. vgamepad loads that DLL through `ctypes` using a path it assembles at runtime, which PyInstaller's analyzer can't see — so it was silently left out of the bundle, and the exe died the moment it started:

```
FileNotFoundError: Could not find module '...\_MEIxxxxx\vgamepad\win\vigem\client\x64\ViGEmClient.dll'
```

Because the exe is built with `--noconsole`, there was no window to show it in. The app just… didn't open.

Two fixes:

- The DLL is now collected by a PyInstaller hook, and **CI fails the build if it's missing** — this can't silently ship again.
- The error handler that was supposed to catch this now actually does. It was `except ImportError`, but PyInstaller raises `PyInstallerImportError`, which subclasses `OSError`, and a missing driver raises a plain `Exception`. Nothing matched, so nothing was caught. Any startup failure now shows a dialog that says what went wrong.

## New: the app installs the ViGEmBus driver for you

Previously you had to go install the driver separately before the exe would work. Now, if it's missing, the app offers to install it on first launch — click **Yes**, approve the Windows admin prompt, finish the wizard, and the app restarts itself and carries on.

Details, since it's a driver and you should know what you're running:

- It's the **official ViGEmBus 1.22.0 installer** by Nefarius (BSD-3-Clause), bundled **unmodified**.
- CI downloads it from the ViGEmBus releases page and **verifies its Authenticode signature** before it goes in the build. If the signature isn't valid, or isn't Nefarius's, the build fails.
- **Nothing is installed silently.** You get the real ViGEmBus wizard, and Windows asks your permission — a kernel driver can't be installed without it.
- Don't want it? Click **No** and install [ViGEmBus](https://github.com/nefarius/ViGEmBus/releases/latest) yourself. Already have it? You'll never see the prompt.

Heads up: an unsigned hobby exe that launches a driver installer makes antivirus a little jumpier than usual. The exe is built by GitHub Actions straight from this source — the [workflow](https://github.com/KumuIi/Switch2BTLink/blob/main/.github/workflows/build.yml) is right there, and so is [every line it builds](https://github.com/KumuIi/Switch2BTLink).

## New: it has a face now

The exe carries a proper icon, so it looks like an app in Explorer, the taskbar and Alt-Tab instead of a blank default. The GUI window uses it too.

Running from the ZIP or from source? There's a new **`create_desktop_shortcut.bat`** that builds a desktop shortcut pointing at `start_switch2pro.bat` with the right icon, plus a standalone multi-resolution `assets/Switch2BTLink.ico` you can point any shortcut of your own at.

## Also

- Startup failures now distinguish between a missing driver (fixable in place), a packaging bug (my problem — please file an issue), and missing Python packages (only reachable when running from source), and give the right advice for each.
- README documents the `--additional-hooks-dir` flag you need if you build the exe yourself. Without it you'll reproduce the v1.0 bug.
- If driver setup finishes but the driver still isn't detected, run the setup once more — a documented quirk of ViGEmBus 1.22.0.

## Install

Download `Switch2ProBLE.exe` and run it. No Python, no separate driver download.

Then: make sure the controller **isn't** connected to your Switch 2, press **Connect**, and hold the small sync button on the controller's top edge until the status goes green.

**Nothing changed in the BLE or controller code** — if v1.0 worked for you, this behaves identically. The only reason to update is if the exe wouldn't start.
