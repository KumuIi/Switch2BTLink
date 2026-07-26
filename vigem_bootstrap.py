"""
vigem_bootstrap.py — turn a fatal `import vgamepad` failure into something the
user can actually act on, including installing the ViGEmBus driver in place.

Why this module exists
----------------------
vgamepad connects to the ViGEmBus driver at *import* time. In
vgamepad/win/virtual_gamepad.py:

    VBUS = VBus()                       # module level!

and VBus.__init__ runs check_err(vigem_connect(...)), which raises a bare
`Exception("VIGEM_ERROR_BUS_NOT_FOUND")` when the driver isn't installed. So a
missing driver is not a runtime error you can catch when the user clicks
Connect — it kills the process on the import line, before any window exists.

Combined with a --noconsole build, that means the exe appears to do nothing at
all when double-clicked. This module makes that case explain itself, and offers
to fix it using the MSI that vgamepad already ships (see pyinstaller_hooks/).

Three failure modes are distinguished, because they need different advice:

  driver   - VIGEM_ERROR_BUS_NOT_FOUND, or any other vgamepad connect error.
             Fixable in place: run the bundled ViGEmBus installer.
  dll      - ViGEmClient.dll missing from the bundle. A packaging bug on our
             side, not something the user can fix. (This was the v1.0 bug. Note
             PyInstallerImportError subclasses OSError, NOT ImportError.)
  deps     - plain ImportError: bleak/vgamepad not installed. Only reachable
             when running from source.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import platform

VIGEM_RELEASES_URL = "https://github.com/nefarius/ViGEmBus/releases/latest"

# Return values <= 32 from ShellExecuteW are error codes rather than an instance
# handle. 5 is ERROR_ACCESS_DENIED, which is what a declined UAC prompt gives.
_SE_ERR_MAX = 32
_ERROR_ACCESS_DENIED = 5
_SW_SHOWNORMAL = 1


def _arch():
    """Match vgamepad's own arch selection in vigem_client.py."""
    return "x64" if platform.architecture()[0] == "64bit" else "x86"


def _bundle_root():
    """
    Directory that mirrors site-packages layout for bundled data.

    In a PyInstaller onefile build this is the _MEIxxxxx extraction dir. Running
    from source we resolve vgamepad's location with find_spec, which does NOT
    import it - importing is exactly what just failed.
    """
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    import importlib.util

    spec = importlib.util.find_spec("vgamepad")
    if spec and spec.submodule_search_locations:
        # parent of the vgamepad package dir, so the join below matches both cases
        return os.path.dirname(str(spec.submodule_search_locations[0]))
    return None


def find_bundled_installer():
    """
    Absolute path to the bundled ViGEmBus installer, or None when running from
    source (only the prebuilt exe carries it).

    CI downloads the official ViGEmBus 1.22.0 installer, verifies its Authenticode
    signature, and adds it at vigem_driver/ - see .github/workflows/build.yml. One
    installer covers x64, x86 and arm64, so no arch juggling is needed here.

    Note we ignore the ViGEmBusSetup_*.msi that vgamepad ships at
    vgamepad/win/vigem/install/: those are version 1.17.333.0103 from 2020.
    """
    root = _bundle_root()
    if not root:
        return None
    installer = os.path.join(root, "vigem_driver", "ViGEmBus_Setup.exe")
    return installer if os.path.isfile(installer) else None


def classify(exc):
    """Return 'driver', 'dll' or 'deps' for an exception raised by `import vgamepad`."""
    text = "%s: %s" % (type(exc).__name__, exc)
    if "VIGEM_ERROR" in text or "ViGEmBus" in text:
        return "driver"
    # PyInstallerImportError (subclasses OSError) or a raw ctypes load failure.
    if "ViGEmClient.dll" in text or isinstance(exc, OSError):
        return "dll"
    if isinstance(exc, ImportError):
        return "deps"
    # Unknown vgamepad-side failure: the driver is by far the likeliest cause, and
    # offering the installer is harmless if it turns out not to be.
    return "driver"


def run_installer(installer_path):
    """
    Launch the bundled ViGEmBus installer elevated.

    Returns (ok, message). Installing a kernel-mode driver requires admin rights,
    so we ShellExecute with the "runas" verb to get a proper UAC prompt rather
    than failing obscurely partway through.

    The installer is copied out of the bundle first: in a onefile build _MEIPASS is
    deleted when this process exits, and the installer needs to outlive us. The copy
    is byte-for-byte - never rewrite a signed installer or its Authenticode
    signature breaks and SmartScreen gets much louder.
    """
    if sys.platform != "win32":
        return False, "The ViGEmBus driver is Windows-only."

    import ctypes

    try:
        staging = os.path.join(tempfile.gettempdir(), "Switch2ProBLE")
        os.makedirs(staging, exist_ok=True)
        staged = os.path.join(staging, os.path.basename(installer_path))
        shutil.copyfile(installer_path, staged)
    except OSError as exc:
        return False, "Could not unpack the installer: %s" % exc

    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    rc = shell32.ShellExecuteW(
        None,
        "runas",  # request elevation; driver install needs admin
        staged,
        None,  # no args: show the real setup wizard, see note below
        None,
        _SW_SHOWNORMAL,
    )
    rc = 0 if rc is None else int(rc)

    if rc == _ERROR_ACCESS_DENIED:
        return False, (
            "Installation was cancelled at the Windows administrator prompt.\n\n"
            "The ViGEmBus driver is a kernel driver, so Windows requires "
            "administrator approval to install it."
        )
    if rc <= _SE_ERR_MAX:
        return False, "Could not start the installer (ShellExecute error %d)." % rc

    # Deliberately showing the real ViGEmBus wizard rather than a silent install:
    # a background kernel-driver install from an unsigned exe is exactly what
    # malware looks like, and users should see whose driver they are installing.
    # It also means we cannot wait on a process handle here, so the caller prompts
    # the user to confirm completion instead.
    return True, "installer_launched"


def relaunch():
    """Start a fresh copy of this app and return True on success."""
    try:
        if getattr(sys, "frozen", False):
            subprocess.Popen([sys.executable])
        else:
            subprocess.Popen([sys.executable, os.path.abspath(sys.argv[0])])
        return True
    except OSError:
        return False


def handle_import_failure(exc):
    """
    Explain why `import vgamepad` failed and, for a missing driver, offer to fix
    it. Never returns - always exits the process.
    """
    import tkinter as tk
    from tkinter import messagebox as mb

    root = tk.Tk()
    root.withdraw()

    kind = classify(exc)
    detail = "%s: %s" % (type(exc).__name__, exc)

    if kind == "deps":
        mb.showerror(
            "Switch2ProBLE can't start",
            "A required Python package is missing:\n\n%s\n\nRun:\n    pip install bleak vgamepad" % detail,
        )
        sys.exit(1)

    if kind == "dll":
        mb.showerror(
            "Switch2ProBLE can't start",
            "This build is missing ViGEmClient.dll, which is a packaging bug rather "
            "than something wrong with your PC.\n\n%s\n\nPlease report this at:\n"
            "https://github.com/KumuIi/Switch2BTLink/issues" % detail,
        )
        sys.exit(1)

    # kind == "driver"
    installer = find_bundled_installer()
    if not installer:
        # Running from source, or a build where --add-data did not take effect.
        mb.showerror(
            "ViGEmBus driver not found",
            "Switch2ProBLE needs the ViGEmBus driver to create a virtual Xbox "
            "controller.\n\nInstall it from:\n%s\n\nThen reopen Switch2ProBLE.\n\nDetail: %s"
            % (VIGEM_RELEASES_URL, detail),
        )
        sys.exit(1)

    if not mb.askyesno(
        "Install ViGEmBus driver?",
        "Switch2ProBLE needs the ViGEmBus driver to create a virtual Xbox "
        "controller, and it isn't installed yet.\n\n"
        "ViGEmBus is an open-source driver by Nefarius (BSD-3-Clause). Version "
        "1.22.0 is included with this app - the official signed installer, "
        "unmodified.\n\n"
        "Install it now? Windows will ask for administrator permission, because "
        "ViGEmBus is a kernel driver.",
        icon="question",
    ):
        mb.showinfo(
            "Switch2ProBLE",
            "No problem. You can install the driver yourself from:\n%s\n\nThen reopen Switch2ProBLE."
            % VIGEM_RELEASES_URL,
        )
        sys.exit(1)

    ok, message = run_installer(installer)
    if not ok:
        mb.showerror(
            "Driver installation failed",
            "%s\n\nYou can install it manually from:\n%s" % (message, VIGEM_RELEASES_URL),
        )
        sys.exit(1)

    # vgamepad already failed to import in this process and creates its VBUS global
    # at import time, so there is nothing to retry in-place. Restart clean.
    #
    # The "run it twice" note is not us being unsure - it is a documented quirk of
    # the 1.22.0 release: "In-place upgrade doesn't work for some reason; looks like
    # you simply need to run the setup twice."
    mb.showinfo(
        "Finish the driver setup",
        "The ViGEmBus setup window should be open now.\n\n"
        "Complete it, then click OK - Switch2ProBLE will restart itself.\n\n"
        "If setup finishes but the driver still isn't detected, run it once more; "
        "ViGEmBus 1.22.0 sometimes needs a second pass when upgrading. A reboot "
        "helps if it still doesn't take.",
    )
    if relaunch():
        sys.exit(0)
    mb.showinfo("Switch2ProBLE", "Driver setup finished. Please reopen Switch2ProBLE.")
    sys.exit(0)
