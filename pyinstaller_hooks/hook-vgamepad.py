"""
PyInstaller hook for vgamepad.

vgamepad loads its native client library in vgamepad/win/vigem_client.py with:

    pathClient = Path(__file__).parent.absolute() / "vigem" / "client" / arch / "ViGEmClient.dll"
    vigemClient = CDLL(str(pathClient))

That path is built at runtime, so PyInstaller's static analyser never sees the
string and the DLL is silently left out of the bundle. The frozen exe then dies
at import with:

    FileNotFoundError: Could not find module '...\\_MEIxxxxx\\vgamepad\\win\\vigem\\client\\x64\\ViGEmClient.dll'

Collecting the DLLs as *datas* rather than *binaries* is deliberate: datas are
copied verbatim, whereas binaries go through PyInstaller's dependency scan and
path rewriting, which we neither need nor want for this library. Its only
dependencies are system DLLs that are excluded from bundling anyway.

The relative layout under the package is preserved by collect_data_files, so the
runtime path above resolves correctly inside the _MEIxxxxx extraction dir.
"""

from PyInstaller.utils.hooks import collect_data_files

# Both arches: vgamepad picks x64/x86 at runtime from platform.architecture().
datas = collect_data_files("vgamepad", includes=["**/*.dll"])

# The bundled ViGEmBusSetup_*.msi driver installers are intentionally NOT
# collected - they add ~2 MB and the end user installs the driver themselves.
# If you ever want the app to offer an in-app driver install, add:
#     datas += collect_data_files("vgamepad", includes=["**/*.msi"])
