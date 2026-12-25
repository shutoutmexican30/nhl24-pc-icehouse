"""Center Ice packages online: which one is the newest, and getting it.

A package is far larger than the 2 GB that GitHub takes for one file, so packaging/publish_mod.py puts it there in parts, with a small
list (<name>.cimspkg.json) that has the size and SHA-256 of each. The parts go one after another into one file here. That can take
hours: it goes on after a break, and every part is checked as soon as it is there."""
import hashlib
import http.client
import json
import os
import re
import urllib.error

from . import download
from .download import Cancelled
from .install import Problem

RELEASES = "https://api.github.com/repos/shutoutmexican30/nhl24-pc-icehouse/releases?per_page=30"
LIST, FORMAT = ".cimspkg.json", 1
MAX_LIST = 1024 * 1024
TRIES, WAIT_S = 30, 10                      # how often a broken connection is tried again without getting anywhere
PIECE = 1024 * 1024


def number(version):
    """"2026.12.22" -> (2026, 12, 22)."""
    return tuple(int(n) for n in re.findall(r"\d+", str(version))[:6])


def _package(data, assets):
    """The list of a release -> {name, version, size, need, files, notes, parts: [{url, size, sha256}]}. ValueError when it makes no sense."""
    if data.get("format") != FORMAT:
        raise ValueError("newer kind")
    parts = [{"url": assets[p["name"]], "size": p["size"], "sha256": p["sha256"].lower()} for p in data["parts"]]
    good = parts and all(isinstance(p["size"], int) and p["size"] > 0 and re.fullmatch(r"[0-9a-f]{64}", p["sha256"]) for p in parts)
    if not good or sum(p["size"] for p in parts) != data["size"] or not number(data["version"]):
        raise ValueError("wrong list")
    return {"name": str(data["name"]), "version": str(data["version"]), "size": data["size"], "need": int(data.get("need") or 0),
            "files": int(data.get("files") or 0), "notes": str(data.get("notes") or ""), "parts": parts}


def newest():
    """The newest package that is online, or None. Raises when there is no connection."""
    found = []
    try:
        releases = download.answer(os.environ.get("ICEHOUSE_MOD_RELEASES") or RELEASES)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    for r in releases:
        assets = {a["name"]: a["browser_download_url"] for a in r.get("assets") or []}
        name = next((n for n in assets if n.endswith(LIST)), None)
        if name and not r.get("draft") and not r.get("prerelease"):
            try:
                with download.open_url(assets[name]) as f:
                    found.append(_package(json.loads(f.read(MAX_LIST).decode("utf-8")), assets))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return max(found, key=lambda p: number(p["version"]), default=None)


def newer(package, now):
    """This package is an update of the one in the game."""
    return bool(package and now and package["name"] == now["name"] and number(package["version"]) > number(now["version"]))


def file_name(package):
    return re.sub(r"[^\w .-]", "_", f"{package['name']} {package['version']}").strip(" .") + ".cimspkg"


def fetch(folder, package, say, stop):
    """Get the package into this folder; returns its path. What is there of it already is checked and kept."""
    os.makedirs(folder, exist_ok=True)
    final = os.path.join(folder, file_name(package))
    if os.path.isfile(final) and os.path.getsize(final) == package["size"]:
        return final
    part = final + ".part"
    have = os.path.getsize(part) if os.path.isfile(part) else 0
    done = 0
    with open(part, "r+b" if have else "wb") as f:
        for p in package["parts"]:
            _part(f, p, done, min(max(have - done, 0), p["size"]), lambda n: say(n, package["size"]), stop)
            done += p["size"]
        f.truncate(done)
    os.replace(part, final)
    return final


def _part(f, p, at, have, say, stop):
    """One part, from byte `at` of the file on. `have` bytes of it are there from an earlier time."""
    left, damaged = TRIES, False
    while True:
        h = hashlib.sha256()
        f.seek(at)
        got = 0
        while got < have:
            if stop.is_set():
                raise Cancelled
            data = f.read(min(PIECE, have - got))
            if not data:
                break
            h.update(data)
            got += len(data)
        f.seek(at + got)
        while got < p["size"]:
            before = got
            try:
                with download.open_url(p["url"], got) as r:
                    if got and r.status != 206:                    # the server sent all of it
                        got, h = 0, hashlib.sha256()
                        f.seek(at)
                    while got < p["size"] and (data := r.read(min(PIECE, p["size"] - got))):
                        if stop.is_set():
                            raise Cancelled
                        f.write(data)
                        h.update(data)
                        got += len(data)
                        say(at + got)
                if got < p["size"]:
                    raise ConnectionError
            except (urllib.error.URLError, ConnectionError, TimeoutError, http.client.HTTPException) as e:
                if isinstance(e, urllib.error.HTTPError) and e.code < 500 and e.code != 429:
                    raise
                left = TRIES if got > before else left - 1
                if left <= 0:
                    raise ConnectionError from None
                if stop.wait(WAIT_S):
                    raise Cancelled from None
        if h.hexdigest() == p["sha256"]:
            f.flush()
            return
        if damaged:
            raise Problem("The mod package was damaged on its way twice. Try again later.")
        damaged, have = True, 0


def tidy(folder, keep=None):
    """Packages that were downloaded for an install are gone once it is done: they are as large as half the game."""
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if name.endswith((".cimspkg", ".cimspkg.part")) and name.removesuffix(".part") != keep:
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass
