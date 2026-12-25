"""Our newest release on GitHub, the engine inside our exe, and downloads that are always checked (SHA-256) and can go on
after a break."""
import errno
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

from . import __version__

RELEASES = "https://api.github.com/repos/HajDEO/nhl24pc/releases/latest"
OURS = "https://api.github.com/repos/MatusRiedl/nhl24-pc-icehouse/releases/latest"
ASSET = re.compile(r"NHL24-PC-v([\d.]+\d)(-icehouse)?\.zip")        # -icehouse: the same source, built by us
LAUNCHER = re.compile(r"NHL-24-Icehouse\.exe")                         # the only file on our releases; the tag is its version
MAX_BYTES = 1024 ** 3
TIMEOUT = 20
BLOCKED = ("Your antivirus blocked {}, so nothing was installed. The name of what it found is in its history "
           "(Windows Security, Protection history).")


class Cancelled(Exception):
    pass


def open_url(url, start=0, accept="application/octet-stream"):
    headers = {"User-Agent": f"ICEHOUSE-launcher/{__version__}", "Accept": accept}       # nothing about the player
    if start:
        headers["Range"] = f"bytes={start}-"
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT)


def release(data, asset=ASSET):
    """GitHub's answer -> {version, name, url, size, sha256}. ValueError when it has no Windows zip with a checksum."""
    for a in data.get("assets") or []:
        digest, name = a.get("digest") or "", asset.fullmatch(a.get("name") or "")
        if name and re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest):
            return {"version": name[1] if name.re.groups else str(data.get("tag_name") or "").lstrip("v"), "name": a["name"],
                    "url": a["browser_download_url"], "size": int(a.get("size") or 0), "sha256": digest[7:].lower()}
    raise ValueError("The newest nhl24pc release has no Windows zip with a checksum.")


def answer(url):
    with open_url(url, accept="application/vnd.github+json") as r:
        return json.loads(r.read(2 * 1024 * 1024).decode("utf-8"))


def ours():
    """Our own newest release; None when there is none (or no launcher in it)."""
    try:
        return release(answer(os.environ.get("ICEHOUSE_OWN_RELEASES") or OURS), LAUNCHER)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    except ValueError:
        pass
    return None


def latest():
    """HajDEO's newest engine: only for a launcher that has none inside, which is one run from source."""
    return release(answer(os.environ.get("ICEHOUSE_RELEASES") or RELEASES))


def packed_engine():
    """(path, version) of the engine zip inside our own exe (packaging/build.ps1), else None. Players only ever get this one:
    antivirus programs flag the launcher.exe in HajDEO's zip, and his build has no DLSS. A newer one comes with a new exe."""
    folder = getattr(sys, "_MEIPASS", None)
    for name in os.listdir(folder) if folder else ():
        if m := ASSET.fullmatch(name):
            return os.path.join(folder, name), m[1]
    return None


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def blocked(e):
    """Whether antivirus stopped this. Windows says 225 or 226; Python's own open() only passes on "Invalid argument"."""
    return isinstance(e, OSError) and (getattr(e, "winerror", None) in (225, 226) or e.errno == errno.EINVAL)


def fetch(folder, info, progress=None, cancel=None):
    """Download info["url"] into folder; returns the path. A broken connection leaves <name>.<sha>.part to go on from; a
    wrong checksum leaves nothing."""
    os.makedirs(folder, exist_ok=True)
    final = os.path.join(folder, os.path.basename(info["name"]))
    if os.path.isfile(final):
        if sha256(final) == info["sha256"]:
            return final
        os.remove(final)
    part = f"{final}.{info['sha256'][:12]}.part"
    start = os.path.getsize(part) if os.path.isfile(part) else 0
    try:
        r = open_url(info["url"], start)
    except urllib.error.HTTPError as e:
        if not start or e.code != 416:
            raise
        start, r = 0, open_url(info["url"])
    with r:
        if start and r.status != 206:                          # the server sent the whole file
            start = 0
        done = start
        total = info["size"] or start + int(r.headers.get("Content-Length") or 0)
        with open(part, "ab" if start else "wb") as f:
            while chunk := r.read(256 * 1024):
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                done += len(chunk)
                if done > MAX_BYTES:
                    raise ValueError("The download is larger than it should be.")
                f.write(chunk)
                if progress:
                    progress(done, total)
    if total and done < total:
        raise ConnectionError("The connection dropped. Try again, it goes on from here.")
    try:
        good = sha256(part) == info["sha256"]
        if good:
            os.replace(part, final)
    except OSError as e:
        if blocked(e) or not os.path.exists(part):
            raise ValueError(BLOCKED.format(os.path.basename(final))) from e
        raise
    if not good:
        os.remove(part)
        raise ValueError("The download was damaged. Try again.")
    return final
