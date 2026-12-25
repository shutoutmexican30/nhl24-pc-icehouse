"""Mod packages (.cimspkg, "CIMSPKG1") into the game and out again.

A package holds only what differs from the game's own files: byte ranges for the big ones, whole files for the rest. Every file is
checked before anything is written, what gets replaced is kept in user\\cims_mod_backup, and every file is read back. That folder
has the same form as the one CIMS-Mod-Installer.exe makes, so either program can take out what the other put in.

Layout: magic | one raw deflate stream per file | file list as JSON | its length (8 bytes) | magic. Paths are relative to the folder
that holds `game`."""
import concurrent.futures
import datetime
import hashlib
import json
import os
import re
import shutil
import struct
import threading
import zipfile
import zlib

from . import config
from .download import Cancelled
from .install import Problem

EXT, MAGIC = ".cimspkg", b"CIMSPKG1"
BACKUP = os.path.join("user", "cims_mod_backup")
STORE = "IceHouseRatingsMods"               # where ICEHOUSE's roster tools keep what they changed, beside `game`
ACTIONS = ("patch", "add", "put", "delete")
PIECE = 4 * 1024 * 1024
SPARE = 256 * 1024 * 1024
MAX_LIST = 256 * 1024 * 1024
DEPTH = 2                                   # how many folders down packages are looked for
INCOMPLETE = "The mod package is incomplete. Download it again."


# ---- reading a package ---------------------------------------------------------------------------------------------
def _relative(path):
    """A path from a package or a backup, for this system. Anything that could leave the game's folder is refused."""
    parts = str(path or "").replace("\\", "/").split("/")
    if ":" in str(path) or any(p.strip(" .") == "" for p in parts) or [p.lower() for p in parts[:2]] == ["user", "cims_mod_backup"]:
        raise Problem(f"The mod package holds a file with a bad path: {path}")
    return os.path.join(*parts)


def _whole(n):
    return isinstance(n, int) and not isinstance(n, bool) and n >= 0


def _check_file(f, size):
    """One entry of the list makes sense and lies inside the package."""
    path, action = f.get("Path"), f.get("Action")
    _relative(path)
    if action not in ACTIONS:
        raise Problem(f"This mod package wants to \"{action}\" {path}. ICEHOUSE doesn't know that; it may need a newer ICEHOUSE.")
    if not all(_whole(f.get(k)) for k in ("StockSize", "ModSize", "BlobOffset", "BlobLength")) or f["BlobOffset"] + f["BlobLength"] > size:
        raise Problem(INCOMPLETE)
    at = 0
    for r in f.get("Ranges") or []:
        if len(r) != 2 or not _whole(r[0]) or not _whole(r[1]) or r[0] < at or r[0] + r[1] > f["ModSize"]:
            raise Problem(INCOMPLETE)
        at = r[0] + r[1]
    if action != "delete" and not f.get("ModSha256") or action in ("patch", "delete") and not f.get("StockSha256"):
        raise Problem(INCOMPLETE)


def read(path):
    """The package's own list, checked. Raises Problem in plain words when the file isn't one."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(8)
        if head[:4] == b"\x7fCNT":
            raise Problem("This is a PS4 game or update, not a mod package. ICEHOUSE installs those from your PKG folder.")
        if head[:2] == b"PK":
            raise Problem(f"This is a zip without a {EXT} file in it.")
        if head != MAGIC:
            raise Problem(f"This isn't a mod package ({EXT}).")
        if size < 32:
            raise Problem(INCOMPLETE)
        f.seek(-16, os.SEEK_END)
        length, tail = struct.unpack("<q8s", f.read(16))
        if tail != MAGIC or not 0 < length <= min(size - 24, MAX_LIST):
            raise Problem(INCOMPLETE)
        f.seek(-16 - length, os.SEEK_END)
        try:
            m = json.loads(f.read(length).decode("utf-8-sig"))
            files = m["Files"]
            if m.get("Format") != 1:
                raise Problem("This mod package is of a newer kind than this ICEHOUSE knows. Update ICEHOUSE first.")
            for one in files:
                _check_file(one, size - 16 - length)
            if not files or len({one["Path"].replace("/", "\\").lower() for one in files}) != len(files):
                raise Problem(INCOMPLETE)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Problem(INCOMPLETE) from None
    return m


def _saved(f, size):
    """The parts of a file of this size that an install overwrites or cuts off."""
    if f["Action"] == "delete":
        return [(0, size)] if size else []
    out = [(a, min(a + n, size) - a) for a, n in f.get("Ranges") or [] if n and a < size]
    if f["ModSize"] < size:
        out.append((f["ModSize"], size - f["ModSize"]))
    return out


def need(m):
    """The most an install takes on the drive: what the files grow by, and what is kept of them."""
    return sum(max(0, f["ModSize"] - f["StockSize"]) + (sum(n for _, n in _saved(f, f["StockSize"])) if f["Action"] in ("patch", "delete") else 0)
               for f in m["Files"])


_facts = {}                                 # (path, size, time) -> what the page shows of it
_inside = {}                                # the same for the package in the game


def _zipped(path):
    """The largest package in a zip, or None."""
    try:
        with zipfile.ZipFile(path) as z:
            return max((i for i in z.infolist() if i.filename.lower().endswith(EXT)), key=lambda i: i.file_size, default=None)
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError):
        return None


def unzip(path, folder, say, stop):
    """The package out of a zip, into this folder. Its list is at its end, so it has to be whole before anything can be read."""
    one = _zipped(path)
    if not one:
        raise Problem(f"There is no {EXT} file in this zip.")
    os.makedirs(folder, exist_ok=True)
    free = shutil.disk_usage(folder).free
    if free < one.file_size + SPARE:
        raise Problem(f"Not enough space on the drive: unzipping the package needs {_gb(one.file_size + SPARE)}, {_gb(free)} are free.")
    out = os.path.join(folder, "from zip" + EXT)
    count = _Count(say, "Unzipping the package", one.file_size)
    try:
        with zipfile.ZipFile(path) as z, z.open(one) as src, open(out, "wb") as dst:
            while data := src.read(PIECE):
                if stop.is_set():
                    raise Cancelled
                dst.write(data)
                count(len(data))
    except BaseException as e:
        if os.path.exists(out):
            os.remove(out)
        if isinstance(e, (zipfile.BadZipFile, zlib.error, EOFError)):
            raise Problem("The zip is damaged. Download it again.") from e
        raise
    return out


def facts(path):
    """What the page shows of a package, or of a zip with one in it (of that only what its name says)."""
    at = os.stat(path)
    key = (path, at.st_size, at.st_mtime_ns)
    if key not in _facts and path.lower().endswith(".zip"):
        one = _zipped(path)
        if one:
            stem = one.filename.replace("\\", "/").split("/")[-1][:-len(EXT)]
            m = re.fullmatch(r"(.*?)[ _-]*v?(\d[\d.]*)", stem)
            version = m[2].strip(".") if m and m[1] else ""
            dated = re.fullmatch(r"(\d{4})\.(\d\d?)\.(\d\d?)", version)
            _facts[key] = {"file": path, "name": m[1] if version else stem, "version": version, "size": one.file_size, "zip": True, "notes": "",
                           "created": "{}-{:0>2}-{:0>2}".format(*dated.groups()) if dated else "", "requires": "", "files": 0, "need": 0}
        else:
            _facts[key] = None
    if key in _facts and _facts[key] is None:
        raise Problem(f"There is no {EXT} file in this zip.")
    if key not in _facts:
        m = read(path)
        _facts[key] = {"file": path, "name": str(m.get("Name") or "Mod"), "version": str(m.get("Version") or ""), "size": at.st_size,
                       "created": str(m.get("Created") or ""), "notes": str(m.get("Notes") or ""), "requires": str(m.get("Requires") or ""),
                       "files": len(m["Files"]), "need": need(m), "zip": False}
    return _facts[key]


def find(folder, depth=DEPTH):
    """The packages in a folder and a little below it, the newest first. Damaged ones are left out."""
    out, todo = [], [(folder, 0)]
    while todo:
        at, deep = todo.pop()
        try:
            with os.scandir(at) as entries:
                for e in entries:
                    if e.is_dir(follow_symlinks=False):
                        if deep < depth:
                            todo.append((e.path, deep + 1))
                    elif e.name.lower().endswith((EXT, ".zip")):
                        out.append(e.path)
        except OSError:
            continue
    good = []
    for path in out:
        try:
            good.append(facts(path))
        except (OSError, Problem):
            continue
    return in_order(good)


def in_order(packages):
    """The newest first; of the same one, a package before a zip."""
    return sorted(packages, key=lambda f: (_date(f["created"]).date(), f["version"], not f["zip"]), reverse=True)


def drives():
    """The PC's own drives."""
    if os.name != "nt":
        return []
    import ctypes
    k32 = ctypes.windll.kernel32
    return [f"{c}:\\" for i, c in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ") if k32.GetLogicalDrives() >> i & 1 and k32.GetDriveTypeW(f"{c}:\\") == 3]


def _date(text):
    try:
        return datetime.datetime.fromisoformat(text.strip().replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return datetime.datetime.min


# ---- what is in the game -------------------------------------------------------------------------------------------
def _state_file(root):
    return os.path.join(root, BACKUP, "state.json")


def _state(root):
    try:
        return config.read_json(_state_file(root))
    except FileNotFoundError:
        return None
    except ValueError:
        raise Problem(f"The list of what the mod changed can't be read ({_state_file(root)}).") from None


def inside(root):
    """The package in this game: {"name", "version", "whole", "files"}; None without one. Not whole: its install never ended."""
    try:
        at = os.stat(_state_file(root))
    except OSError:
        return None
    key = (root, at.st_size, at.st_mtime_ns)
    if _inside.get("key") != key:                          # the page asks all the time, and the list can be long
        _inside.update(key=key, answer=_read_inside(root))
    return _inside["answer"]


def _read_inside(root):
    try:
        s = _state(root)
    except (Problem, OSError):
        return {"name": "A mod package", "version": "", "whole": False, "files": []}
    return s and {"name": s.get("Name") or "Mod", "version": s.get("Version") or "", "whole": s.get("Status") == "installed",
                  "files": [e["Path"] for e in s.get("Entries") or []]}


def _hash(path, kind="sha256", offset=0, length=None, seen=lambda n: None, stop=None):
    h = hashlib.new(kind)
    with open(path, "rb", buffering=0) as f:
        f.seek(offset)
        while length is None or length > 0:
            if stop is not None and stop.is_set():
                raise Cancelled
            data = f.read(PIECE if length is None else min(PIECE, length))
            if not data:
                break
            h.update(data)
            seen(len(data))
            length = None if length is None else length - len(data)
    return h.hexdigest().upper()


def _roster_patches(root):
    """[(patch, file)] of everything on the list of ICEHOUSE's roster tools. They name files from the folder with the update when the
    game has one ("Patch/..." and "../game/Data/..."), else from `game`."""
    try:
        entries = config.read_json(os.path.join(root, STORE, "mods.json"))
    except FileNotFoundError:
        return []
    bases = [os.path.join(root, name) for name in ("game-UPDATE", "game") if os.path.isdir(os.path.join(root, name))]
    out = []
    for p in (p for e in entries for p in e.get("Patches") or []):
        places = [os.path.normpath(os.path.join(base, *p["File"].replace("\\", "/").split("/"))) for base in bases]
        out += [(p, path) for path in [next((x for x in places if os.path.isfile(x)), None)] if path]
    return out


def rosters_in(root):
    """ICEHOUSE's roster tools have changes in the game's files right now (its list also holds ones that were undone)."""
    return any(_hash(path, "sha1", p["Offset"], p["Length"]) == p["NewSha1"].upper()
               for p, path in _roster_patches(root) if not p.get("Append") and p.get("OldSha1") != p["NewSha1"])


def _roster_files(root):
    """The files that roster changes touch, as they are named in a package."""
    return {os.path.relpath(path, root).replace(os.sep, "\\").lower() for _, path in _roster_patches(root)}


def _forget_rosters(root):
    """The files under the undone roster changes are others now. Notes of how they were would put wrong bytes back later."""
    store = os.path.join(root, STORE)
    try:
        entries = config.read_json(os.path.join(store, "mods.json"))
    except FileNotFoundError:
        entries = []
    for name in [str(e.get("Id")) for e in entries] + ["original"]:
        if name not in ("", ".", "..") and os.path.basename(name) == name:
            shutil.rmtree(os.path.join(store, name), ignore_errors=True)
    for name in ("mods.json", "leftovers.json"):
        if os.path.exists(os.path.join(store, name)):
            os.remove(os.path.join(store, name))


# ---- checking ------------------------------------------------------------------------------------------------------
class _Count:
    """Bytes done, from several threads, for the page."""

    def __init__(self, say, text, total):
        self.say, self.text, self.total, self.done, self.lock = say, text, total, 0, threading.Lock()
        say(text, 0, total)

    def __call__(self, n):
        with self.lock:
            self.done += n
            self.say(self.text, min(self.done, self.total), self.total)


def _each(jobs, stop):
    """Run [(name, function)] four at a time and return {name: answer}. A disk and a CPU both like that better than one."""
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        waiting = {pool.submit(fn): name for name, fn in jobs}
        try:
            return {waiting[f]: f.result() for f in concurrent.futures.as_completed(waiting)}
        except BaseException:
            for f in waiting:
                f.cancel()
            raise


def _fits(root, package, files, before, say, stop):
    """-> (what can't be right, {path: (size, hash)} of files that are not the game's own but come out right all the same).

    A file that something else changed is fine when the package writes over every place that differs: roster tools leave data they no
    longer use at the end of the big files, for one. The sum of the finished file, worked out before anything is written, tells.
    `before` has the paths that the package now in the game puts back: those can only be looked at once it is out."""
    wrong, jobs, total = [], [], 0
    for f in files:
        path = os.path.join(root, _relative(f["Path"]))
        if f["Action"] in ("put", "add") or f["Path"].replace("/", "\\").lower() in before:
            continue                                       # written whole: a copy that is there is kept whole
        if not os.path.isfile(path):
            if f["Action"] == "patch":
                wrong.append((f["Path"], "missing"))
            continue
        jobs.append((f, path))
        total += os.path.getsize(path)
    if wrong:
        return wrong, {}
    count = _Count(say, "Checking your game's files", total)
    found = _each([(f["Path"], lambda p=path: _hash(p, seen=count, stop=stop)) for f, path in jobs], stop)
    odd = [(f, path) for f, path in jobs if found[f["Path"]] != f["StockSha256"].upper()]
    count = _Count(say, "Checking the files that something else changed", sum(f["ModSize"] for f, _ in odd))
    after = _each([(f["Path"], lambda f=f, p=path: f["Action"] == "delete" or _outcome(package, f, p, count, stop) == f["ModSha256"].upper())
                   for f, path in odd], stop)
    return ([(f["Path"], "changed by something else") for f, _ in odd if not after[f["Path"]]],
            {f["Path"]: (os.path.getsize(path), found[f["Path"]]) for f, path in odd})


def _outcome(package, f, path, count, stop):
    """The hash that this file would have with the package in it."""
    h = hashlib.sha256()
    with open(package, "rb") as p, open(path, "rb") as now:
        blob, at = _Blob(p, f["BlobOffset"], f["BlobLength"]), 0
        for start, n in [*(f.get("Ranges") or []), (f["ModSize"], 0)]:
            now.seek(at)
            for src, left in ((now, start - at), (blob, n)):
                while left > 0:
                    if stop.is_set():
                        raise Cancelled
                    data = src.read(min(PIECE, left))
                    if not data:
                        return None                        # shorter than the package counts on
                    h.update(data)
                    count(len(data))
                    left -= len(data)
            at = start + n
    return h.hexdigest().upper()


def _no_fit(m, wrong, done="Nothing was changed."):
    names = ", ".join(f"{path} ({why})" for path, why in wrong[:4])
    return Problem(f"{m.get('Name')} doesn't fit your game: {len(wrong)} of the files it changes would not work afterwards. {names}"
                   f"{' and more' if len(wrong) > 4 else ''}. It needs {m.get('Requires') or 'an unchanged NHL 24'}. {done}")


# ---- in and out ----------------------------------------------------------------------------------------------------
def _copy(src, dst, n):
    while n > 0:
        data = src.read(min(PIECE, n))
        if not data:
            raise OSError("A file ended too early.")
        dst.write(data)
        n -= len(data)


def own(path):
    """A file that is linked into another copy of the game gets its own bytes first, so only this game changes."""
    if os.path.isfile(path) and os.stat(path).st_nlink > 1:
        shutil.copy2(path, path + ".own")
        os.replace(path + ".own", path)


def _sync(f):
    f.flush()
    os.fsync(f.fileno())


class _Blob:
    """Reads one file's deflate stream out of the package."""

    def __init__(self, package, offset, length):
        self.f, self.left, self.z = package, length, zlib.decompressobj(-15)
        package.seek(offset)

    def read(self, n):
        while True:
            data = self.z.unconsumed_tail
            if not data and self.left:
                data = self.f.read(min(PIECE, self.left))
                self.left -= len(data)
                if not data:
                    return b""
            try:
                out = self.z.decompress(data, n)
            except zlib.error:
                raise Problem(INCOMPLETE) from None
            if out or not data:
                return out


def _write(root, package, f, stop, count):
    path, blob = os.path.join(root, _relative(f["Path"])), _Blob(package, f["BlobOffset"], f["BlobLength"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, {"add": "wb", "put": "wb"}.get(f["Action"], "r+b")) as out:
        for at, n in f.get("Ranges") or []:
            out.seek(at)
            while n > 0:
                if stop.is_set():
                    raise Cancelled
                data = blob.read(min(PIECE, n))
                if not data:
                    raise Problem(INCOMPLETE)
                out.write(data)
                n -= len(data)
                count(len(data))
        out.truncate(f["ModSize"])
        _sync(out)


def install(root, path, take_rosters_out, say, stop):
    """Put a package in, in place of the one that is in now. `take_rosters_out` undoes ICEHOUSE's roster changes: a package is made
    for the game's own files. When it doesn't fit, or anything goes wrong, the game's files are put back."""
    m, old = read(path), _state(root)
    before = {e["Path"].replace("/", "\\").lower() for e in (old or {}).get("Entries") or []}
    rosters, files, done = rosters_in(root), m["Files"], []
    if rosters or old:                                     # first what can be told without losing them
        skip = before | (_roster_files(root) if rosters else set())
        wrong, _ = _fits(root, path, files, skip, say, stop)
        if wrong:
            raise _no_fit(m, wrong)
    room = sum(max(0, f["ModSize"] - now) + (now if f["Action"] in ("put", "add") else sum(n for _, n in _saved(f, now)))
               for f in files for now in [_size(os.path.join(root, _relative(f["Path"])))])
    free = shutil.disk_usage(root).free + _size(os.path.join(root, BACKUP, "data.bin"))
    if free < room + SPARE:
        raise Problem(f"Not enough space on the drive: the package needs {_gb(room + SPARE)}, {_gb(free)} are free.")
    if rosters:
        take_rosters_out()
        done.append("Your ICEHOUSE roster changes were taken out.")
    if old:
        remove(root, None, say)
        done.append(f"{old.get('Name')} {old.get('Version')} was taken out.")
    wrong, odd = _fits(root, path, files, set(), say, stop)
    if wrong:
        raise _no_fit(m, wrong, " ".join(done) or "Nothing was changed.")
    _forget_rosters(root)
    _put_in(root, path, m, odd, say, stop)


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _gb(n):
    return f"{n / 1024 ** 3:.1f} GB"


def _put_in(root, path, m, odd, say, stop):
    files, state = m["Files"], {"Name": m.get("Name") or "Mod", "Version": m.get("Version") or "", "Status": "installing", "Entries": []}
    os.makedirs(os.path.join(root, BACKUP), exist_ok=True)
    config.write_json(_state_file(root), state)
    try:
        count = _Count(say, f"Putting {state['Name']} in your game", sum(n for f in files for _, n in f.get("Ranges") or []))
        with open(path, "rb") as package, open(os.path.join(root, BACKUP, "data.bin"), "wb") as kept:
            for f in files:
                if stop.is_set():
                    raise Cancelled
                target = os.path.join(root, _relative(f["Path"]))
                if f["Action"] == "delete" and not os.path.isfile(target):
                    continue
                size, was = odd.get(f["Path"], (f["StockSize"], f.get("StockSha256")))
                e = {"Path": f["Path"], "Action": f["Action"], "StockSize": size, "StockSha256": was, "Saved": []}
                parts = _saved(f, size) if f["Action"] in ("patch", "delete") else []
                if f["Action"] in ("put", "add"):
                    e["Action"] = "put"
                    if os.path.isfile(target):
                        e["StockSize"], e["StockSha256"] = os.path.getsize(target), _hash(target)
                        parts = [(0, e["StockSize"])]
                    else:
                        e["Action"] = "add"
                if parts:
                    with open(target, "rb") as src:
                        for at, n in parts:
                            e["Saved"].append([at, n, kept.tell()])
                            src.seek(at)
                            _copy(src, kept, n)
                    _sync(kept)
                state["Entries"].append(e)
                config.write_json(_state_file(root), state)      # before the file is touched, so putting back covers it
                if f["Action"] == "delete":
                    os.remove(target)
                    continue
                own(target)
                _write(root, package, f, stop, count)
        there = [f for f in files if f["Action"] != "delete"]
        count = _Count(say, "Reading every file back", sum(f["ModSize"] for f in there))
        found = _each([(f["Path"], lambda p=os.path.join(root, _relative(f["Path"])): _hash(p, seen=count, stop=stop)) for f in there], stop)
        bad = [f["Path"] for f in there if found[f["Path"]] != f["ModSha256"].upper()]
        if bad:
            raise Problem(f"{len(bad)} files were not right when they were read back, such as {bad[0]}. The package may be damaged: download it again.")
        config.write_json(_state_file(root), {**state, "Status": "installed"})
    except BaseException as e:
        try:
            remove(root, None, say)
        except Exception as again:
            raise Problem(f"The package did not go in ({str(e) or 'stopped'}), and your files could not all be put back ({again}). "
                          "Press Take it out on Updates before you play.") from e
        if isinstance(e, Problem):
            raise Problem(f"{e} Your game's files were put back.") from e
        raise


def remove(root, take_rosters_out, say):
    """Take the package out: every file as it was before it, and checked. This is never stopped halfway."""
    state = _state(root)
    if not state:
        raise Problem("There is no mod package in this game.")
    if take_rosters_out and rosters_in(root):
        take_rosters_out()
    entries, wrong = state.get("Entries") or [], []
    count = _Count(say, f"Taking {state.get('Name') or 'the mod'} out", sum(e["StockSize"] for e in entries if e["Action"] != "add"))
    data = os.path.join(root, BACKUP, "data.bin")
    if any(e.get("Saved") for e in entries) and not os.path.isfile(data):
        raise Problem(f"The kept files are gone ({data}). Your game has to be installed again.")
    kept = open(data, "rb") if os.path.isfile(data) else None
    try:
        for e in reversed(entries):
            path = os.path.join(root, _relative(e["Path"]))
            if e["Action"] == "add":
                if os.path.exists(path):
                    os.remove(path)
                continue
            own(path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "r+b" if os.path.exists(path) else "w+b") as out:
                for at, n, where in e.get("Saved") or []:
                    kept.seek(where)
                    out.seek(at)
                    _copy(kept, out, n)
                out.truncate(e["StockSize"])
                _sync(out)
            if e.get("StockSha256") and _hash(path, seen=count) != e["StockSha256"].upper():
                wrong.append(e["Path"])
    finally:
        if kept:
            kept.close()
    if wrong:
        raise Problem(f"{len(wrong)} files did not come back as they were, such as {wrong[0]}. What was kept of them is still in {os.path.join(root, BACKUP)}.")
    if take_rosters_out:
        _forget_rosters(root)
    shutil.rmtree(os.path.join(root, BACKUP))
