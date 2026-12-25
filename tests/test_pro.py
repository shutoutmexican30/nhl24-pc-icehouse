"""PS4 Pro mode: the bytes that ICEHOUSE's V3.2 changes, in a made-up eboot.bin."""
import os
import struct

import pytest

from icehouse import api, config, install, pro
from test_mods import sfo, write

SIZE = bytes.fromhex("0000803f0000803f0000000000000000"), bytes.fromhex("0000000000000000000f000070080000")
JUMP = bytes.fromhex("0080b86e01000000"), bytes.fromhex("0f85a1b2c3d4"), bytes.fromhex("31c048b905000000")


def program(size=(1920, 1080)):
    parts = [b"\x90" * 100, SIZE[0], struct.pack("<II", *size), SIZE[1]]
    for before, own, _, after in pro._DYNAMIC:
        parts += [b"\xcc" * 50, before, own, after]
    return b"".join([*parts, b"\n" * 9, *JUMP, b"end"])


@pytest.fixture
def page(root, tmp_path):
    """A game with its update beside it, and an engine of the player's with settings."""
    base = tmp_path / "NHL24PC"
    write(str(base), {"game/eboot.bin": b"old", "game/sce_sys/param.sfo": sfo(version="01.00"), "game-UPDATE/eboot.bin": program(),
                      "game-UPDATE/sce_sys/param.sfo": sfo(), "nhl24_new.exe": b"MZ", "user/config.json": b'{"General": {"extra_dmem_in_mbytes": 7}}'})
    exe = str(base / "nhl24_new.exe")
    config.update(root, game=str(base / "game"), engine=exe, engines=[{"kind": "icehouse", "exe": exe}])
    a = api.Api(root)
    a.file, a.settings = base / "game-UPDATE" / "eboot.bin", str(base / "user" / "config.json")
    yield a
    a._finish()


def changed(data):
    size, places, now = pro._look(data)
    return struct.unpack("<II", now), [there == ours for _, there, _, ours in places]


def test_on_and_off_again(page, root):
    assert page.set_engine("pro", True) == {}
    assert changed(str(page.file)) == ((3840, 2160), [True] * 5) and len(page.file.read_bytes()) == len(program())
    s = config.read_engine(page.settings)
    assert s["pro"] and s["memory"] == pro.MEMORY and page.state()["pro_size"] == "4K"
    assert page.set_pro_size("1440p") == {} and changed(str(page.file))[0] == (2560, 1440)
    assert page.set_engine("pro", True) == {}                                             # twice does no harm
    assert page.set_engine("pro", False) == {}
    s = config.read_engine(page.settings)
    assert page.file.read_bytes() == program() and not s["pro"] and s["memory"] == 7 and "pro_kept" not in config.load(root)


def test_a_game_that_v32_changed_keeps_its_own(page, root):
    now, write_it = pro.on(str(page.file), "1440p", None)
    write_it()
    before = page.file.read_bytes()
    assert page.set_engine("pro", True) == {} and page.set_engine("pro", False) == {}
    assert page.file.read_bytes() == before and now


@pytest.mark.parametrize("bad", [b"another program", program() + program(), program()[:-20]])
def test_another_program_is_left_alone(page, bad):
    page.file.write_bytes(bad)
    assert page.set_engine("pro", True) == {"error": pro.OTHER}
    assert page.file.read_bytes() == bad and not config.read_engine(page.settings)["pro"]


def test_play_puts_the_fix_in_a_game_that_was_installed_again(page, monkeypatch):
    assert page.set_engine("pro", True) == {}
    page.file.write_bytes(program())
    started = []
    monkeypatch.setattr(page._game, "start", lambda *a: started.append(changed(str(page.file))))
    assert page.play(True) == {} and started == [((3840, 2160), [True] * 5)]
    page.file.write_bytes(b"another program")
    assert page.play(True) == {"error": pro.OTHER} and len(started) == 1


def test_an_old_game_without_the_update_is_refused(tmp_path):
    write(str(tmp_path), {"game/eboot.bin": b""})
    with pytest.raises(install.Problem):
        pro.on(pro.eboot(os.path.join(str(tmp_path), "game")), "4K", None)
