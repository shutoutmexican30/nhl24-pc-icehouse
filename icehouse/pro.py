"""PS4 Pro mode. Switched on in the engine alone, NHL 24 goes black after about a minute: its dynamic resolution doesn't work there.
ICEHOUSE's V3.2 package runs it because it changes a few bytes of the 1.60 eboot.bin first, and so do we: dynamic resolution off, the
size of the picture that the game draws, and a jump that keeps it from freezing.

The places are found by the bytes around them. Every one must be there exactly once, or nothing is written. The bytes before are
known, so switching it off puts the file back as it was."""
import mmap
import os
import re
import struct

from . import mods
from .install import Problem

SIZES = {"1080p": (1920, 1080), "1440p": (2560, 1440), "4K": (3840, 2160)}
STOCK, USUAL = "1080p", "4K"                # the game's own size, and the one a PS4 Pro has
MEMORY = 3500                               # MB more for the game: larger pictures don't fit in a PS4's memory
MAX = 1024 ** 3

_SIZE = re.compile(re.escape(bytes.fromhex("0000803f0000803f0000000000000000")) + b"(.{8})"
                   + re.escape(bytes.fromhex("0000000000000000000f000070080000")), re.S)
# before, the game's own bytes, ours, after
_DYNAMIC = [tuple(bytes.fromhex(x) for x in row) for row in (
    ("6601000000000000", "c6836e01000001", "c6836e01000000", "c5f8138b70010000"),
    ("c5fa1187c4000000", "8a866e010000", "31c090909090", "88876e0100008b46"),
    ("000088886d010000", "0fb68b6e010000", "31c90f1f440000", "88886e0100000fb6"),
    ("48837f0800", "74", "eb", "48"))]                      # not the resolution: V3.2's fix for a freeze, which it always has with it
_JUMP = re.compile(re.escape(bytes.fromhex("0080b86e01000000")) + b"(\x0f\x85.{4}|" + re.escape(bytes.fromhex("660f1f440000")) + b")"
                   + re.escape(bytes.fromhex("31c048b905000000")), re.S)
_NO_JUMP = bytes.fromhex("660f1f440000")
OTHER = "PS4 Pro mode needs NHL 24's own 1.60 update. ICEHOUSE doesn't know this eboot.bin, so nothing was changed."


def eboot(game):
    """The program that runs: the update's, when it lies beside the game."""
    update = os.path.join(game + "-UPDATE", "eboot.bin")
    return update if os.path.isfile(update) else os.path.join(game, "eboot.bin")


def _once(found):
    found = list(found)
    if len(found) != 1:
        raise Problem(OTHER)
    return found[0]


def _places(data):
    """-> (where the size is, [(where, the bytes there now, ours)] of the rest)."""
    out = []
    for before, own, ours, after in _DYNAMIC:
        m = _once(re.finditer(re.escape(before) + b"(" + re.escape(own) + b"|" + re.escape(ours) + b")" + re.escape(after), data))
        out.append((m.start(1), own, ours))
    m = _once(_JUMP.finditer(data))
    out.append((m.start(1), m[1], _NO_JUMP))
    return _once(_SIZE.finditer(data)).start(1), out


def _look(path):
    if not os.path.isfile(path) or not 0 < os.path.getsize(path) < MAX:
        raise Problem(OTHER)
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        size, places = _places(data)
        return size, [(at, bytes(data[at:at + len(ours)]), own, ours) for at, own, ours in places], bytes(data[size:size + 8])


def _write(path, changes):
    if not changes:
        return
    mods.own(path)
    with open(path, "r+b") as f:
        for at, new in changes:
            f.seek(at)
            f.write(new)
        f.flush()
        os.fsync(f.fileno())


def on(path, size, kept):
    """Make this eboot.bin fit for PS4 Pro mode. Returns what `off` needs; `kept` is what an earlier call returned."""
    where, places, now = _look(path)
    kept = dict(kept or {})
    changes = []
    for i, (at, there, own, ours) in enumerate(places):
        if there != ours:
            kept[str(i)] = there.hex()                     # the jump's target is only in the game's own bytes
            changes.append((at, ours))
    new = struct.pack("<II", *SIZES[size])
    if now != new:
        kept.setdefault("size", now.hex())
        changes.append((where, new))
    return kept, lambda: _write(path, changes)


def off(path, kept):
    """Put back what `on` changed, and nothing that was so before it."""
    where, places, now = _look(path)
    changes = [(at, bytes.fromhex(kept[str(i)])) for i, (at, there, own, ours) in enumerate(places)
               if there == ours and len(kept.get(str(i), "")) == 2 * len(ours)]
    if len(kept.get("size", "")) == 16 and now.hex() != kept["size"]:
        changes.append((where, bytes.fromhex(kept["size"])))
    _write(path, changes)
