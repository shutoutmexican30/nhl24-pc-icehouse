"""Mod packages (.cimspkg): made here the way the Center Ice packager makes them, in and out of a small made-up game."""
import hashlib
import json
import os
import random
import struct
import sys
import threading
import zlib

import pytest

from conftest import wait
from icehouse import api, config, install, mods, roster

HERE = os.path.dirname(os.path.abspath(__file__))
CAS, TOC, GONE, NEW, PUT = "game/Data/cas_01.cas", "game/Data/globals.toc", "game/Data/old.toc", "game/Data/sub/new.cas", "user/patches/nhl24.xml"


def quiet(*a):
    pass


def sha(b):
    return hashlib.sha256(b).hexdigest().upper()


def sfo(title="CUSA37933", version="01.60"):
    rows, keys, data, index = (("APP_VER", version), ("TITLE_ID", title)), b"", b"", b""
    for key, value in rows:
        index += struct.pack("<HHIII", len(keys), 0x0204, len(value) + 1, 16, len(data))
        keys += key.encode() + b"\0"
        data += value.encode().ljust(16, b"\0")
    return struct.pack("<4sIIII", b"\0PSF", 0x101, 52, 52 + len(keys), 2) + index + keys + data


def write(root, files):
    for name, data in files.items():
        path = os.path.join(root, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)


def tree(root):
    out = {}
    for at, _, files in os.walk(root):
        for name in files:
            path = os.path.join(at, name)
            with open(path, "rb") as f:
                out[os.path.relpath(path, root).replace(os.sep, "/")] = f.read()
    return out


def ranges(a, b, grain=512):
    out = []
    for at in range(0, len(b), grain):
        if a[at:at + grain][:len(b) - at] != b[at:at + grain]:
            n = min(grain, len(b) - at)
            if out and sum(out[-1]) == at:
                out[-1][1] += n
            else:
                out.append([at, n])
    return out


def package(path, stock, modded, version="1", puts=(PUT,), **more):
    files, blobs = [], mods.MAGIC
    for name in sorted({*stock, *modded}):
        a, b = stock.get(name), modded.get(name)
        if a == b and name not in puts:
            continue
        put = name in puts
        f = {"Path": name.replace("/", "\\"), "Action": "put" if put else "add" if a is None else "delete" if b is None else "patch",
             "StockSize": 0 if put else len(a or b""), "StockSha256": None if put or a is None else sha(a), "ModSize": len(b or b""),
             "ModSha256": None if b is None else sha(b), "BlobOffset": len(blobs), "BlobLength": 0, "Ranges": []}
        if b:
            f["Ranges"] = [[0, len(b)]] if put or a is None else ranges(a, b)
            z = zlib.compressobj(1, zlib.DEFLATED, -15)
            blob = z.compress(b"".join(b[at:at + n] for at, n in f["Ranges"])) + z.flush()
            blobs, f["BlobLength"] = blobs + blob, len(blob)
        files.append(f)
    listing = json.dumps({"Format": 1, "Name": "Test mod", "Version": version, "Created": f"2026-12-0{version} 10:00:00Z", "Notes": "",
                          "Requires": "NHL 24 1.60", "Files": files, **more}).encode()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(blobs + listing + struct.pack("<q", len(listing)) + mods.MAGIC)
    return str(path)


@pytest.fixture
def made(tmp_path, monkeypatch):
    """A game, and two packages for it."""
    monkeypatch.setattr(mods, "SPARE", 0)
    rnd = random.Random(24)
    stock = {"game/eboot.bin": b"\0" * 16, "game/sce_sys/param.sfo": sfo(), CAS: rnd.randbytes(900_000), TOC: rnd.randbytes(70_000), GONE: b"x" * 500}
    cas, toc = bytearray(stock[CAS]), bytearray(stock[TOC])
    cas[1000] ^= 1
    cas[700_000] ^= 1
    toc[9000] ^= 1
    one = {**stock, CAS: bytes(cas) + rnd.randbytes(50_000), TOC: bytes(toc), NEW: rnd.randbytes(1234), PUT: b"the mod's"}
    del one[GONE]
    cas = bytearray(stock[CAS])
    cas[5] ^= 7
    two = {**stock, CAS: bytes(cas), TOC: stock[TOC][:60_000], PUT: b"newer"}

    class Made:
        pass
    m = Made()
    m.home = tmp_path / "home"
    m.root = str(tmp_path / "NHL24PC")
    m.stock, m.one, m.two = {**stock, PUT: b"theirs"}, one, two
    m.p1 = package(str(m.home / "Downloads" / "Center Ice" / "in" / "one.cimspkg"), stock, one)
    m.p2 = package(str(tmp_path / "two.cimspkg"), stock, two, "2")
    write(m.root, m.stock)
    m.go = lambda path, out=None, say=quiet, stop=None: mods.install(m.root, path, out, say, stop or threading.Event())
    return m


def test_other_files_are_refused_in_plain_words(made, tmp_path):
    whole = open(made.p1, "rb").read()
    for data, word in ((b"\x7fCNT" + b"\0" * 40, "PS4"), (b"PK\3\4" + b"a" * 40, "zip"), (b"\0" * 40, "isn't a mod package"), (b"", "isn't a mod package"),
                       (whole[:-500], "incomplete"), (mods.MAGIC * 3, "incomplete")):
        path = tmp_path / "x.cimspkg"
        path.write_bytes(data)
        with pytest.raises(install.Problem, match=word):
            mods.read(str(path))
    with pytest.raises(install.Problem, match="newer"):
        mods.read(package(str(tmp_path / "f2.cimspkg"), {}, {"game/a": b"1"}, Format=2))


@pytest.mark.parametrize("bad", ["../out.txt", "/etc/x", "C:/x", "game/../../x", "game//x", "user/cims_mod_backup/state.json", "game/.. /x"])
def test_a_path_never_leaves_the_game(made, tmp_path, bad):
    with pytest.raises(install.Problem, match="bad path"):
        mods.read(package(str(tmp_path / "bad.cimspkg"), {}, {bad: b"1"}))


def test_in_and_out_again(made):
    said = []
    made.go(made.p1, say=lambda *a: said.append(a))
    state = json.load(open(os.path.join(made.root, "user", "cims_mod_backup", "state.json")))
    assert state["Status"] == "installed" and {e["Action"] for e in state["Entries"]} == {"patch", "add", "put", "delete"}
    now = tree(made.root)
    assert {k: v for k, v in now.items() if "cims_mod_backup" not in k} == made.one
    inside = mods.inside(made.root)
    assert (inside["name"], inside["version"], inside["whole"]) == ("Test mod", "1", True)
    assert all(done <= total for _, done, total in said) and any(done == total > 0 for _, done, total in said)
    mods.remove(made.root, None, quiet)
    assert tree(made.root) == made.stock and mods.inside(made.root) is None


def test_a_newer_one_goes_in_its_place(made):
    made.go(made.p1)
    made.go(made.p2)
    assert {k: v for k, v in tree(made.root).items() if "cims_mod_backup" not in k} == made.two
    mods.remove(made.root, None, quiet)
    assert tree(made.root) == made.stock


def test_a_game_that_does_not_fit_is_left_alone(made):
    made.go(made.p1)
    before = tree(made.root)
    other = {**made.stock, "game/more.toc": b"a" * 5000}
    other = package(made.p2, other, {**other, "game/more.toc": b"a" * 4999 + b"b"}, "3")
    write(made.root, {"game/more.toc": b"b" + b"a" * 4999})
    before = tree(made.root)
    with pytest.raises(install.Problem, match=r"more.toc \(changed by something else\).*Nothing was changed"):
        made.go(other)
    assert tree(made.root) == before
    os.remove(os.path.join(made.root, "game", "more.toc"))
    mods.remove(made.root, None, quiet)
    write(made.root, {CAS: b"\1" + made.stock[CAS][1:]})
    before = tree(made.root)
    with pytest.raises(install.Problem, match="cas_01.cas"):
        made.go(made.p1)
    assert tree(made.root) == before


def test_a_changed_game_is_fine_where_the_package_writes_over_it(made):
    """Data that roster tools left at the end of a big file, a change inside a place the package writes, and extra files."""
    cas = bytearray(made.stock[CAS])
    cas[1001] ^= 9
    for tail in (b"left" * 5000, b"left" * 50_000):             # shorter and longer than what the package adds
        mine = {**made.stock, CAS: bytes(cas) + tail, NEW: b"somebody's", "game/Data/mine.cas": b"mine", GONE: b"another"}
        write(made.root, mine)
        made.go(made.p1)
        now = {k: v for k, v in tree(made.root).items() if "cims_mod_backup" not in k}
        assert now == {**made.one, "game/Data/mine.cas": b"mine"}
        made.go(made.p1)                                        # the same again, over itself
        mods.remove(made.root, None, quiet)
        assert tree(made.root) == mine
    os.remove(os.path.join(made.root, *GONE.split("/")))        # it was to go anyway
    made.go(made.p1)
    mods.remove(made.root, None, quiet)
    assert GONE not in tree(made.root)


def test_a_damaged_package_and_a_stop_put_everything_back(made, tmp_path):
    data = bytearray(open(made.p1, "rb").read())
    f = next(f for f in mods.read(made.p1)["Files"] if f["Action"] == "add")
    data[f["BlobOffset"] + 600] ^= 255
    (tmp_path / "hurt.cimspkg").write_bytes(data)
    with pytest.raises(install.Problem, match="put back"):
        made.go(str(tmp_path / "hurt.cimspkg"))
    assert tree(made.root) == made.stock
    stop = threading.Event()
    with pytest.raises(mods.Cancelled):
        made.go(made.p1, say=lambda text, done, total: "Putting" in text and done and stop.set(), stop=stop)
    assert tree(made.root) == made.stock


def test_the_pc_went_off_halfway(made, monkeypatch):
    """What is there then is an install that never ended: it can be taken out."""
    write_one, calls = mods._write, []

    def dies(*a):
        calls.append(a)
        if len(calls) == 3:
            raise KeyboardInterrupt
        write_one(*a)
    monkeypatch.setattr(mods, "_write", dies)
    monkeypatch.setattr(mods, "remove", lambda *a: None)
    with pytest.raises(KeyboardInterrupt):
        made.go(made.p1)
    monkeypatch.undo()
    assert mods.inside(made.root)["whole"] is False and tree(made.root) != made.stock
    mods.remove(made.root, None, quiet)
    assert tree(made.root) == made.stock


def test_a_linked_copy_of_the_game_does_not_change(made, tmp_path):
    other = tmp_path / "other.cas"
    os.link(os.path.join(made.root, *CAS.split("/")), other)
    made.go(made.p1)
    mods.remove(made.root, None, quiet)
    assert other.read_bytes() == made.stock[CAS]
    os.remove(os.path.join(made.root, *CAS.split("/")))
    os.link(other, os.path.join(made.root, *CAS.split("/")))
    made.go(made.p1)
    assert other.read_bytes() == made.stock[CAS]


def rosters(made, data=b"trade", name="Data/globals.toc"):
    """A roster change of ICEHOUSE's in the game: its bytes, and its list."""
    path = os.path.join(made.root, *TOC.split("/"))
    with open(path, "r+b") as f:
        f.seek(100)
        old = f.read(len(data))
        f.seek(100)
        f.write(data)
    h = lambda b: hashlib.sha1(b).hexdigest().upper()  # noqa: E731
    write(made.root, {"IceHouseRatingsMods/mods.json": json.dumps([{"Id": "a1", "Patches": [
        {"File": name, "Offset": 100, "Length": len(data), "OldSha1": h(old), "NewSha1": h(data), "Append": False}]}]).encode(),
        "IceHouseRatingsMods/a1/0.old": old, "IceHouseRatingsMods/original/files.json": b"{}"})

    def out():
        with open(path, "r+b") as f:
            f.seek(100)
            f.write(old)
    return out


def test_roster_changes_come_out_first(made):
    out = rosters(made)
    assert mods.rosters_in(made.root)
    called = []
    made.go(made.p1, lambda: (called.append(1), out()))
    assert called and not mods.rosters_in(made.root) and mods.inside(made.root)["whole"]
    assert not any("IceHouseRatingsMods" in name for name in tree(made.root))       # old notes would put wrong bytes back later
    out = rosters(made, b"line")
    mods.remove(made.root, out, quiet)
    assert tree(made.root) == made.stock


def test_roster_changes_stay_when_the_package_can_not_fit(made):
    rosters(made)
    write(made.root, {CAS: b"\1" + made.stock[CAS][1:]})
    before = tree(made.root)
    with pytest.raises(install.Problem, match="cas_01.cas"):
        made.go(made.p1, lambda: pytest.fail("they were taken out"))
    assert tree(made.root) == before


def test_roster_changes_named_from_the_updates_folder(made):
    """As in a real game with its 1.60 update beside it. The change is where the package does not write, so it has to come out."""
    os.makedirs(os.path.join(made.root, "game-UPDATE", "sce_sys"))
    out = rosters(made, name="../game/Data/globals.toc")
    path = os.path.join(made.root, *TOC.split("/"))
    with open(path, "ab") as f:
        f.write(b"tail")

    def cut():
        out()
        os.truncate(path, len(made.stock[TOC]))
    assert mods.rosters_in(made.root) and mods._roster_files(made.root) == {"game\\data\\globals.toc"}
    made.go(made.p1, cut)
    assert mods.inside(made.root)["whole"]
    mods.remove(made.root, None, quiet)
    assert tree(made.root) == made.stock


@pytest.fixture
def page(made, root, tmp_path, monkeypatch):
    monkeypatch.setattr(os.path, "expanduser", lambda p: p.replace("~", str(made.home)))
    config.update(root, game=os.path.join(made.root, "game"))
    a = api.Api(root)
    yield a
    a._finish()


def done(a):
    wait(lambda: not a.state()["job"])
    assert a.state()["problem"] is None


def test_the_updates_tab(page, made, root):
    wait(lambda: page.state()["mod"]["new"])
    mod = page.state()["mod"]
    assert mod["in"] is None and mod["new"]["name"] == "Test mod" and mod["new"]["file"] == "one.cimspkg" and not mod["new"]["same"]
    assert "changes 5 files" in page.mod_install()["ask"] and mods.inside(made.root) is None
    assert page.mod_install(True) == {}
    done(page)
    mod = page.state()["mod"]
    assert mod["in"] == {"name": "Test mod", "version": "1", "whole": True} and mod["new"]["same"]
    config.update(root, mod=made.p2)
    wait(lambda: page.state()["mod"]["new"]["version"] == "2")
    assert page.state()["mod"]["new"]["version"] == "2" and "in the place of Test mod 1" in page.mod_install()["ask"]
    assert page.mod_install(True) == {}
    done(page)
    assert "before Test mod" in page.mod_remove()["ask"] and page.mod_remove(True) == {}
    done(page)
    assert tree(made.root) == made.stock and page.mod_remove() == {"error": "There is no mod package in this game."}


def test_the_games_folder_engine_has_the_mods_patches(page, made, root):
    page.mod_install()
    page.mod_install(True)
    done(page)
    assert not page.state()["mod"]["other_engine"]
    write(made.root, {"nhl24_new.exe": b"MZ"})
    assert page.state()["mod"]["other_engine"] and page.mod_engine() == {}
    s = page.state()
    assert s["engine"]["exe"] == os.path.join(made.root, "nhl24_new.exe") and not s["mod"]["other_engine"]


def test_half_a_package_keeps_the_game_and_the_tools_closed(page, made, root):
    write(made.root, {"user/cims_mod_backup/state.json": b'{"Name": "Test mod", "Version": "1", "Status": "installing", "Entries": []}', "nhl24_new.exe": b"MZ"})
    config.update(root, engines=[{"kind": "icehouse", "exe": os.path.join(made.root, "nhl24_new.exe")}], engine=os.path.join(made.root, "nhl24_new.exe"))
    assert page.play() == {"error": api.HALF} and page.tools_open() == {"error": api.HALF}


def test_the_window_stays_while_files_change(page, monkeypatch):
    said, go = [], threading.Event()
    monkeypatch.setattr(api, "_box", lambda text, kind: said.append(text))
    page._start_job("mod", "Checking", lambda: go.wait(10))
    assert page._may_close() is False and said == [api.CHANGING]
    go.set()
    wait(lambda: not page.state()["job"])
    assert page._may_close()


def test_the_page_puts_the_rosters_back_itself(page, made, monkeypatch, tmp_path):
    out = rosters(made)
    undo = tmp_path / "undo.py"
    undo.write_text(open(os.path.join(HERE, "fake_helper.py"), encoding="utf-8").read().replace(
        '    if name == "answer":\n', '''    if name == "undo_saves":
        answers["q"] = threading.Event()
        push(question={"id": 7, "title": "Put it back?"})
        answers["q"].wait()
        push(question=None)
        open(sys.argv[1], "w").write("undone")
    if name == "answer":\n'''), encoding="utf-8")
    start, flag = roster.Tools.start, tmp_path / "flag.txt"
    monkeypatch.setattr(roster.Tools, "start", lambda self, home: start(self, home, [sys.executable, str(undo), str(flag)]))
    real = mods.rosters_in
    monkeypatch.setattr(mods, "rosters_in", lambda root: (out() if flag.exists() else None, real(root))[1])
    assert "roster changes" in page.mod_install()["ask"]
    assert page.mod_install(True) == {}
    done(page)
    assert flag.read_text() == "undone" and mods.inside(made.root)["whole"] and not page._tools.alive()
