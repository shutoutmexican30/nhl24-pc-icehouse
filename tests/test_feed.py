"""Mod packages online: put there by packaging/publish_mod.py, found, asked about, downloaded and put in. GitHub is a small server here."""
import functools
import hashlib
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import zipfile

import pytest

from conftest import wait
from icehouse import config, feed, install, mods
from test_mods import made, page, quiet, tree  # noqa: F401

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class GitHub(http.server.BaseHTTPRequestHandler):
    releases, files, breaks, asked = [], {}, [], []

    def log_message(self, *a):
        pass

    def answer(self, data, code=200, **head):
        data = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        for k, v in {"Content-Length": len(data), **head}.items():
            self.send_header(k.replace("_", "-"), str(v))
        self.end_headers()
        return data

    def do_GET(self):
        base = f"http://127.0.0.1:{self.server.server_port}"
        if m := re.fullmatch(r"/file/(.+)", self.path):
            data, at = self.files[m[1]], int((self.headers.get("Range") or "bytes=0-")[6:-1])
            self.asked.append((m[1], at))
            whole = self.answer(data[at:], 206 if at else 200)
            if self.breaks and self.breaks[0] < len(whole):
                self.wfile.write(whole[:self.breaks.pop(0)])
                return self.connection.close()
            return self.wfile.write(whole)
        if m := re.fullmatch(r"/r/(\d+)/assets\?.*", self.path):
            return self.wfile.write(self.answer(self.releases[int(m[1])]["assets"]))
        self.wfile.write(self.answer([{**r, "upload_url": f"{base}/up/{r['id']}{{?name}}"} for r in self.releases]))

    def do_POST(self):
        base, data = f"http://127.0.0.1:{self.server.server_port}", self.rfile.read(int(self.headers["Content-Length"]))
        if m := re.fullmatch(r"/up/(\d+)\?name=(.+)", self.path):
            self.files[m[2]] = data
            self.releases[int(m[1])]["assets"].append({"name": m[2], "size": len(data), "state": "uploaded", "browser_download_url": f"{base}/file/{m[2]}",
                                                       "digest": "sha256:" + hashlib.sha256(data).hexdigest(), "url": base + "/a"})
            return self.wfile.write(self.answer({}))
        r = {**json.loads(data), "id": len(self.releases), "assets": [], "html_url": "x"}
        self.releases.append(r)
        self.wfile.write(self.answer({**r, "upload_url": f"{base}/up/{r['id']}{{?name}}"}))

    def do_PATCH(self):
        r = self.releases[int(self.path.split("/")[-1])]
        r.update(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.wfile.write(self.answer(r))


@pytest.fixture
def github(monkeypatch):
    class Mine(GitHub):
        releases, files, breaks, asked = [], {}, [], []
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mine)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setenv("ICEHOUSE_MOD_RELEASES", f"http://127.0.0.1:{s.server_port}/r?per_page=30")
    monkeypatch.setenv("ICEHOUSE_MOD_API", f"http://127.0.0.1:{s.server_port}/r")
    monkeypatch.setattr(feed, "WAIT_S", 0.01)
    monkeypatch.setattr(feed, "PIECE", 4096)
    yield Mine
    s.shutdown()


def publish(path, *more):
    env = {**os.environ, "GITHUB_TOKEN": "x", "ICEHOUSE_MOD_PART": "10000"}
    return subprocess.run([sys.executable, os.path.join(ROOT, "packaging", "publish_mod.py"), path, *more], env=env, capture_output=True, text=True, check=True).stdout


def test_a_package_goes_up_in_parts_and_comes_down_whole(github, made, tmp_path):  # noqa: F811
    publish(made.p1)
    assert feed.newest() is None                                              # a draft is nobody's
    assert "there:" in publish(made.p1, "--publish")                          # goes on: nothing is sent twice
    one = feed.newest()
    assert (one["name"], one["version"], one["size"]) == ("Test mod", "1", os.path.getsize(made.p1)) and len(one["parts"]) > 2
    github.breaks += [100, 5_000, 7]
    said = []
    path = feed.fetch(str(tmp_path / "in"), one, lambda *a: said.append(a), threading.Event())
    assert open(path, "rb").read() == open(made.p1, "rb").read() and said[-1] == (one["size"], one["size"]) and not github.breaks
    publish(made.p2, "--publish")
    assert feed.newest()["version"] == "2" and feed.newer(feed.newest(), one) and not feed.newer(one, feed.newest())


def test_a_download_goes_on_after_a_start_and_finds_damage(github, made, tmp_path):  # noqa: F811
    publish(made.p1, "--publish")
    one, folder, stop = feed.newest(), str(tmp_path / "in"), threading.Event()
    with pytest.raises(feed.Cancelled):
        feed.fetch(folder, one, lambda done, total: done >= 15_000 and stop.set(), stop)
    part = os.path.join(folder, feed.file_name(one) + ".part")
    assert os.path.getsize(part) >= 10_000
    with open(part, "r+b") as f:                                              # what is there of the first part is wrong
        f.write(b"\xff" * 10)
    github.asked.clear()
    assert open(feed.fetch(folder, one, quiet, threading.Event()), "rb").read() == open(made.p1, "rb").read()
    assert github.asked[0][1] == 0
    github.files["Test-mod-1.cimspkg.001"] = b"x" * 10_000
    with pytest.raises(install.Problem, match="damaged"):
        feed.fetch(str(tmp_path / "two"), one, quiet, threading.Event())


def test_lists_that_make_no_sense_are_left_out(github, made):  # noqa: F811
    publish(made.p1, "--publish")
    good = json.loads(github.files["Test-mod-1.cimspkg.json"])
    for change in ({"format": 2}, {"size": 5}, {"parts": []}, {"version": "x"}, {"parts": [{"name": "other", "size": 1, "sha256": "0" * 64}]}):
        github.files["Test-mod-1.cimspkg.json"] = json.dumps({**good, **change}).encode()
        assert feed.newest() is None


def there(page, version):  # noqa: F811
    wait(lambda: (page.state()["mod"]["in"] or {}).get("version") == version and not page.state()["job"] and not page.state()["mod_get"])
    assert page.state()["mod_get_problem"] is None and page.state()["problem"] is None


def test_the_pop_up_decides(github, page, made, root, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mods, "find", lambda *a: [])
    assert page.state()["mod"]["ask"] is None
    publish(made.p1, "--publish")
    page._online = feed.newest()
    ask = page.state()["mod"]["ask"]
    assert ask["id"] == "Test mod 1" and ask["online"] and mods.inside(made.root) is None and not github.asked[1:]
    assert page.mod_answer("Test mod 1", "later") == {} and page.state()["mod"]["ask"] is None and "mod_skip" not in config.load(root)
    page._not_now.clear()
    with monkeypatch.context() as m:                                          # the game runs: it is not asked, and nothing goes in
        m.setattr(page._game, "mine", lambda: True)
        assert page.state()["mod"]["ask"] is None
    monkeypatch.setattr(mods, "SPARE", 0)
    assert page.mod_answer("Test mod 1", "yes") == {}
    there(page, "1")
    assert os.listdir(os.path.join(root, "mods")) == [] and "mod_get" not in config.load(root)
    assert page.state()["mod"]["ask"] is None                                 # the same one is not offered again
    monkeypatch.setattr(feed, "newest", lambda: page._online)
    page._online = {**page._online, "version": "2"}
    assert "You have 1." in page.state()["mod"]["ask"]["text"]
    assert page.mod_answer("Test mod 2", "skip") == {} and page.state()["mod"]["ask"] is None and config.load(root)["mod_skip"] == "Test mod 2"
    assert page.mod_answer("Test mod 2", "yes")["error"]


def test_it_waits_for_the_game_to_close(github, page, made, monkeypatch):  # noqa: F811
    monkeypatch.setattr(mods, "find", lambda *a: [])
    publish(made.p1, "--publish")
    page._online = feed.newest()
    playing = [False]
    monkeypatch.setattr(page._game, "mine", lambda: playing[0])
    fetch = feed.fetch
    monkeypatch.setattr(feed, "fetch", lambda *a: (playing.__setitem__(0, True), fetch(*a))[1])
    assert page.mod_answer("Test mod 1", "yes") == {}
    wait(lambda: "Downloaded" in (page.state()["mod_get"] or {}).get("text", ""))
    assert mods.inside(made.root) is None
    playing[0] = False
    there(page, "1")


def test_every_drive_is_looked_at(page, made, tmp_path, monkeypatch):  # noqa: F811
    os.makedirs(tmp_path / "drive" / "Center Ice" / "Center Ice")
    monkeypatch.setattr(mods, "find", functools.partial(lambda find, folder, depth: find(folder, depth) if "drive" in folder else [], mods.find))
    os.replace(made.p2, tmp_path / "drive" / "Center Ice" / "Center Ice" / "two.cimspkg")
    monkeypatch.setattr(mods, "drives", lambda: [str(tmp_path / "drive")])
    page._packages = (None, None, [])
    wait(lambda: (page.state()["mod"]["ask"] or {}).get("id") == "Test mod 2")


def test_a_zip_on_this_pc(page, made, tmp_path):  # noqa: F811
    os.remove(made.p1)
    with zipfile.ZipFile(made.home / "Downloads" / "Center Ice.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.write(made.p2, "Center Ice/Test mod 2026.12.22.cimspkg")
        z.writestr("Center Ice/guide.txt", "x")
    zipfile.ZipFile(made.home / "Downloads" / "other.zip", "w").close()
    wait(lambda: page.state()["mod"]["new"])
    ask = page.state()["mod"]["ask"]
    assert ask["id"] == "Test mod 2026.12.22" and not ask["online"] and page.state()["mod"]["new"]["zip"]
    assert page.mod_answer(ask["id"], "yes") == {}
    there(page, "2")
    assert {k: v for k, v in tree(made.root).items() if "cims_mod_backup" not in k} == made.two and os.listdir(os.path.join(page._root, "mods")) == []


def test_the_engine_is_checked_without_the_feed(page, monkeypatch):  # noqa: F811
    monkeypatch.setattr(page, "_check", lambda: None)
    assert page.check_engine() == {}                                          # nothing answers at the packages' address
