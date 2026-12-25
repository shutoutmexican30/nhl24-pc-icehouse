import functools
import hashlib
import http.server
import json
import os
import subprocess
import threading
import time
import zipfile

import pytest

from icehouse import api, engines, install, mods

CSC = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.fixture(autouse=True)
def sealed():
    """No test sees the mod packages on this PC's drives, or those online."""
    with pytest.MonkeyPatch.context() as m:
        m.setattr(mods, "drives", lambda: [])
        m.setenv("ICEHOUSE_MOD_RELEASES", "http://127.0.0.1:9/")
        yield


@pytest.fixture(scope="session")
def fake_exe(tmp_path_factory):
    if not os.path.isfile(CSC):
        pytest.skip("needs the C# compiler of Windows' .NET Framework")
    out = tmp_path_factory.mktemp("fake") / "nhl24.exe"
    subprocess.run([CSC, "/nologo", f"/out:{out}", os.path.join(HERE, "fake_engine.cs")], check=True, capture_output=True)
    return out


@pytest.fixture(scope="session")
def engine_zip(fake_exe, tmp_path_factory):
    path = tmp_path_factory.mktemp("zip") / "NHL24-PC-v0.9.5.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.write(fake_exe, "nhl24-pc/nhl24.exe")
        z.writestr("nhl24-pc/README.txt", "new")
        z.writestr("nhl24-pc/user/config.json", b'\xef\xbb\xbf{"GPU": {"fsr_enabled": true}, "Odd": {"keep": 1}}')
        z.writestr("nhl24-pc/user/patches/nhl24.xml", "<Patch/>")
        z.writestr("nhl24-pc/user/input_config/default.ini", "cross = n")
    return path


@pytest.fixture
def server(engine_zip, monkeypatch, tmp_path):
    """GitHub's answer and the engine's zip, from this PC."""
    folder = tmp_path / "www"
    folder.mkdir()
    data = engine_zip.read_bytes()
    (folder / engine_zip.name).write_bytes(data)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(folder))
    handler.log_message = lambda *a: None
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{s.server_port}/"
    (folder / "latest.json").write_text(json.dumps({"tag_name": "v0.9.5", "assets": [
        {"name": "NHL24-PC-Linux-v0.9.5.tar.gz", "browser_download_url": base + "no", "digest": "sha256:" + "0" * 64},
        {"name": engine_zip.name, "browser_download_url": base + engine_zip.name, "size": len(data),
         "digest": "sha256:" + hashlib.sha256(data).hexdigest()}]}))
    monkeypatch.setenv("ICEHOUSE_RELEASES", base + "latest.json")
    monkeypatch.setenv("ICEHOUSE_OWN_RELEASES", base + "own.json")          # not there, as before our first release
    yield folder
    s.shutdown()


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(install, "SPARE", 0)
    r = tmp_path / "ICEHOUSE"
    r.mkdir()
    return str(r)


@pytest.fixture
def launcher(root, server):
    a = api.Api(root)
    yield a
    a._finish()
    if a._game.process and a._game.process.poll() is None:
        a._game.process.kill()


@pytest.fixture
def ready(launcher, root, engine_zip, tmp_path):
    """A launcher with the engine and the game installed."""
    engines.install(root, str(engine_zip), "0.9.5")
    folder = pkgs(tmp_path, base="CUSA37933 base 01.00 3", update="CUSA37933 patch 01.60 3")
    install.run(engines.main_exe(root), folder, os.path.join(root, "game"), lambda *a: None, threading.Event())
    return launcher


def pkgs(tmp_path, **files):
    folder = tmp_path / "my pkgs é"
    (folder / "sub").mkdir(parents=True, exist_ok=True)
    for i, (name, text) in enumerate(files.items()):
        (folder / ("sub" if i % 2 else "") / f"{name}.PKG").write_text(text)
    return str(folder)


def wait(until, seconds=20):
    end = time.time() + seconds
    while not until():
        assert time.time() < end, "waited too long"
        time.sleep(0.02)
