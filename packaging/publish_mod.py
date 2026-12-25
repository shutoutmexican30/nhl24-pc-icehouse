"""Put a mod package (.cimspkg) on GitHub, where every launcher finds it (icehouse/feed.py). GitHub sign-in: the one Git has on this
PC, never shown. Run it again after a break: parts that are there already are kept.
    python packaging/publish_mod.py <package.cimspkg>              upload as a draft, which nobody sees
    python packaging/publish_mod.py <package.cimspkg> --publish    the same, then every launcher gets it"""
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from icehouse import feed, mods  # noqa: E402

API = os.environ.get("ICEHOUSE_MOD_API") or feed.RELEASES.split("?")[0]
PART = int(os.environ.get("ICEHOUSE_MOD_PART") or 1900 * 1024 ** 2)      # GitHub takes files below 2 GiB
TRIES = 5


def key():
    if os.environ.get("GITHUB_TOKEN"):
        return os.environ["GITHUB_TOKEN"]
    said = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n", capture_output=True, text=True, check=True).stdout
    return dict(line.split("=", 1) for line in said.splitlines() if "=" in line)["password"]


class Piece:
    """A part of a file that urllib can send."""

    def __init__(self, f, at, size):
        self.f, self.left = f, size
        f.seek(at)

    def read(self, n=-1):
        data = self.f.read(self.left if n is None or n < 0 else min(n, self.left))
        self.left -= len(data)
        return data


def call(method, url, data=None, kind="application/json", size=None):
    if isinstance(data, dict):
        data = json.dumps(data).encode()
    head = {"Authorization": f"Bearer {KEY}", "Accept": "application/vnd.github+json", "User-Agent": "release-script", "Content-Type": kind}
    if size is not None:
        head["Content-Length"] = str(size)
    with urllib.request.urlopen(urllib.request.Request(url, data, head, method=method), timeout=3600) as r:
        body = r.read()
    return json.loads(body) if body else None


def digest(f, at, size):
    h, piece = hashlib.sha256(), Piece(f, at, size)
    while data := piece.read(4 * 1024 ** 2):
        h.update(data)
    return h.hexdigest()


def send(release, name, make, size, sha):
    """One file of the release, unless it is there and right."""
    for tried in range(TRIES):
        there = {a["name"]: a for a in call("GET", f"{API}/{release['id']}/assets?per_page=100")}
        if name in there:
            if there[name]["state"] == "uploaded" and there[name]["size"] == size and there[name].get("digest") == "sha256:" + sha:
                return print("  there:", name)
            call("DELETE", there[name]["url"])
        try:
            began = time.time()
            call("POST", release["upload_url"].split("{")[0] + "?name=" + urllib.parse.quote(name), make(), "application/octet-stream", size)
            print(f"  sent: {name}, {size / 1024 ** 2 / max(time.time() - began, .01):.0f} MB/s", flush=True)
        except (urllib.error.URLError, OSError) as e:
            print("  again:", name, e, flush=True)
            time.sleep(10 * (tried + 1))
    sys.exit(f"{name} could not be uploaded. Run this again to go on.")


def main(path, publish):
    facts, size = mods.facts(path), os.path.getsize(path)
    tag, base = "mod-" + facts["version"], feed.file_name(facts).replace(" ", "-")
    found = [r for r in call("GET", API + "?per_page=100") if r["tag_name"] == tag]
    if any(not r["draft"] for r in found):
        sys.exit(f"{tag} is published already. A changed package needs a new version.")
    release = found[0] if found else call("POST", API, {"tag_name": tag, "name": f"{facts['name']} {facts['version']}", "draft": True, "make_latest": "false",
                                                        "body": facts["notes"] or "The ICEHOUSE launcher downloads and installs this by itself."})
    parts = []
    with open(path, "rb") as f:
        for i, at in enumerate(range(0, size, PART), 1):
            n = min(PART, size - at)
            part = {"name": f"{base}.{i:03}", "size": n, "sha256": digest(f, at, n)}
            send(release, part["name"], lambda: Piece(f, at, n), n, part["sha256"])
            parts.append(part)
    listing = json.dumps({"format": feed.FORMAT, **{k: facts[k] for k in ("name", "version", "files", "need", "notes")}, "size": size, "parts": parts}, indent=1).encode()
    send(release, base.removesuffix(".cimspkg") + feed.LIST, lambda: listing, len(listing), hashlib.sha256(listing).hexdigest())
    if publish:
        release = call("PATCH", f"{API}/{release['id']}", {"draft": False, "make_latest": "false"})
        print("published:", release["html_url"])
    else:
        print("The draft is complete. Run it again with --publish to give it to every launcher.")


if __name__ == "__main__":
    files = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(files) != 1:
        sys.exit(__doc__)
    KEY = key()
    main(files[0], "--publish" in sys.argv)
