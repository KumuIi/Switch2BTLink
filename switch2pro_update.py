"""
switch2pro_update.py — app version and self-update from GitHub Releases.

On start the GUI asks GitHub for the latest release of this repository. If it is
newer than APP_VERSION:
  * running the .exe   -> download the new Switch2ProBLE.exe, verify it, swap it in
                          place of the running exe and restart into it;
  * running from source -> only tell the user (git pull / download it yourself).

Safety rules, because an updater downloads and runs code:
  * only HTTPS, only this repository's GitHub API, only an asset named exactly
    ASSET_NAME;
  * the download must match the size AND the SHA-256 digest GitHub reports for that
    asset, or it is thrown away. A release without a digest is never auto-installed;
  * the old exe is kept as <name>.old until the new one has started, and is put back
    if the swap fails half way.

Standard library only, so it works in the frozen build without extra packages.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

APP_VERSION = "1.1.0"   # must match the release tag (CI checks this on tag builds)
REPO = "KumuIi/Switch2BTLink"
ASSET_NAME = "Switch2ProBLE.exe"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
USER_AGENT = f"Switch2BTLink-updater/{APP_VERSION}"
UPDATED_FLAG = "--updated-from="


class UpdateError(Exception):
    pass


def parse_version(text: str) -> tuple:
    """'v1.0.4' / '1.1' -> (1, 0, 4) / (1, 1, 0). Non-numeric parts sort as 0."""
    parts = []
    for p in text.strip().lstrip("vV").split("-")[0].split("."):
        parts.append(int(p) if p.isdigit() else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def is_newer(remote: str, local: str | None = None) -> bool:
    # local is looked up at call time: a default of APP_VERSION would be frozen
    # when the module loads.
    return parse_version(remote) > parse_version(local or APP_VERSION)


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _get_json(url: str, timeout: float):
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def release_info(data: dict) -> dict:
    """Pick what we need out of a GitHub 'release' JSON object."""
    asset = next((a for a in data.get("assets", []) if a.get("name") == ASSET_NAME), None)
    digest = (asset or {}).get("digest") or ""
    return {
        "version": data.get("tag_name", ""),
        "name": data.get("name") or data.get("tag_name", ""),
        "page": data.get("html_url", f"https://github.com/{REPO}/releases/latest"),
        "notes": data.get("body") or "",
        "asset_url": (asset or {}).get("browser_download_url"),
        "size": (asset or {}).get("size"),
        "sha256": digest[7:].lower() if digest.startswith("sha256:") else None,
        "draft": data.get("draft", False),
        "prerelease": data.get("prerelease", False),
    }


def check_latest(timeout: float = 6.0) -> dict | None:
    """Latest release info if it is newer than this app, else None.

    Raises UpdateError when GitHub can't be reached (offline, rate limit...).
    """
    try:
        info = release_info(_get_json(LATEST_URL, timeout))
    except Exception as e:  # noqa: BLE001 - network errors come in many types
        raise UpdateError(f"couldn't reach GitHub ({e})") from e
    if info["draft"] or info["prerelease"] or not is_newer(info["version"]):
        return None
    return info


def download(info: dict, dest_dir: str, progress=None, timeout: float = 30.0) -> str:
    """Download and verify the release exe. Returns the verified file's path."""
    url, size, sha = info.get("asset_url"), info.get("size"), info.get("sha256")
    if not url or not url.startswith(f"https://github.com/{REPO}/releases/download/"):
        raise UpdateError("the release has no Switch2ProBLE.exe from this repository")
    if not sha or not size:
        raise UpdateError("GitHub reported no checksum for the download - not "
                          "installing it automatically")
    os.makedirs(dest_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="Switch2ProBLE-", suffix=".download", dir=dest_dir)
    h, done = hashlib.sha256(), 0
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with os.fdopen(fd, "wb") as f, urllib.request.urlopen(req, timeout=timeout) as r:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                done += len(chunk)
                if done > size:
                    raise UpdateError("download is larger than GitHub said it would be")
                f.write(chunk)
                h.update(chunk)
                if progress:
                    progress(done, size)
        if done != size:
            raise UpdateError(f"download incomplete ({done} of {size} bytes)")
        if h.hexdigest() != sha:
            raise UpdateError("download checksum doesn't match GitHub's - discarded")
        return tmp
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def install(new_exe: str, target: str | None = None) -> str:
    """
    Put new_exe where target (default: the running exe) is. Returns target.

    Windows won't let a running exe be overwritten, but it does let it be
    renamed. So: running.exe -> running.exe.old, new -> running.exe. If the second
    step fails the first is undone, so the user is never left without an exe.
    """
    target = target or sys.executable
    old = target + ".old"
    try:
        if os.path.exists(old):
            os.remove(old)
    except OSError:
        pass
    os.replace(target, old)
    try:
        os.replace(new_exe, target)
    except OSError:
        os.replace(old, target)
        raise
    return target


def relaunch(exe: str, previous_version: str | None = None) -> None:
    """Start the (new) exe as an independent process."""
    previous_version = previous_version or APP_VERSION
    env = dict(os.environ)
    # A PyInstaller onefile app started from another one would otherwise think it is
    # a child of the old bundle and reuse the old, deleted unpack directory.
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    for key in [k for k in env if k.startswith("_PYI") or k == "_MEIPASS2"]:
        env.pop(key, None)
    subprocess.Popen([exe, UPDATED_FLAG + previous_version], env=env,
                     close_fds=True, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))


def updated_from(argv=None) -> str | None:
    """The version we were updated from, if this start came from an update."""
    for a in (argv if argv is not None else sys.argv)[1:]:
        if a.startswith(UPDATED_FLAG):
            return a[len(UPDATED_FLAG):]
    return None


def cleanup_old(target: str | None = None) -> None:
    """Delete <exe>.old left by the previous update (it may still be exiting)."""
    if not is_frozen() and target is None:
        return
    old = (target or sys.executable) + ".old"
    try:
        if os.path.exists(old):
            os.remove(old)
    except OSError:
        pass   # still locked by the old process; next start will get it
