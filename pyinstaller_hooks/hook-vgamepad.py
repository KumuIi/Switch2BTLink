"""
PyInstaller hook for vgamepad.

Collects win/vigem/client/<arch>/ViGEmClient.dll, which PyInstaller's static
analyser cannot see. vgamepad's vigem_client.py builds the path at runtime -

    pathClient = Path(__file__).parent.absolute() / "vigem" / "client" / arch / "ViGEmClient.dll"
    vigemClient = CDLL(str(pathClient))

so the analyser never sees the string and the DLL is left out of the bundle.
v1.0 shipped without it and died at import with:

    FileNotFoundError: Could not find module '...\\_MEIxxxxx\\vgamepad\\win\\vigem\\client\\x64\\ViGEmClient.dll'

Note what this deliberately does NOT collect: vgamepad also ships driver
installers at win/vigem/install/<arch>/ViGEmBusSetup_<arch>.msi, but those are
ViGEmBus 1.17.333.0103 from 2020. The app bundles the official 1.22.0 installer
instead, fetched and signature-checked in CI and added via --add-data (see
.github/workflows/build.yml and vigem_bootstrap.py). Bundling both would ship two
installers of different vintages, so the stale MSI is left out.

Why this walks the package by hand instead of calling collect_data_files:

  collect_data_files() unconditionally appends '**/*<suffix>' to its exclude list
  for every suffix in PyInstaller.compat.ALL_SUFFIXES, and excludes override
  includes. ALL_SUFFIXES is platform-dependent (importlib.machinery.all_suffixes()),
  so whether a passed-in includes=['**/*.dll'] survives depends on the interpreter
  it runs under. Too subtle a thing to hang a release on. An explicit walk has no
  hidden filter behaviour, and the assertions below fail the build loudly.

Collected as *datas* rather than *binaries* deliberately: datas are copied
verbatim, whereas binaries go through PyInstaller's dependency scan and path
rewriting, which we neither need nor want here. ViGEmClient.dll's only
dependencies are system DLLs that are excluded from bundling anyway, and an MSI
must not be touched at all or its signature breaks.

Note on CI safety: get_package_paths resolves a top-level package via
importlib.util.find_spec, which does NOT import it. That matters, because
importing vgamepad opens the ViGEmBus device and raises
VIGEM_ERROR_BUS_NOT_FOUND on a build runner with no driver installed.
"""

import os

from PyInstaller.utils.hooks import get_package_paths

_pkg_base, _pkg_dir = get_package_paths("vgamepad")

# Relative layout must be preserved exactly - vigem_client.py rebuilds its path at
# runtime relative to its own __file__ inside the _MEIxxxxx extraction dir.
_client_root = os.path.join(_pkg_dir, "win", "vigem", "client")

datas = []
for _dirpath, _dirnames, _filenames in os.walk(_client_root):
    for _name in _filenames:
        if _name.lower().endswith(".dll"):
            # dest is a directory relative to the bundle root, e.g.
            # vgamepad/win/vigem/client/x64
            datas.append((os.path.join(_dirpath, _name), os.path.relpath(_dirpath, _pkg_base)))

# Fail the build here, not in a user's hands. v1.0 shipped a DLL-less exe because
# nothing checked; an empty collection now stops the build with a readable reason.
if not datas:
    raise SystemExit(
        "hook-vgamepad.py: found no ViGEmClient.dll under {!r}.\n"
        "vgamepad's layout may have changed, or the package was installed without its "
        "package_data. Expected e.g. vgamepad/win/vigem/client/x64/ViGEmClient.dll".format(_client_root)
    )

print("hook-vgamepad.py: collecting {} DLL(s):".format(len(datas)))
for _src, _dest in datas:
    print("  {} -> {}".format(os.path.basename(_src), _dest))
