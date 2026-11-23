"""The system's own tests: the three ways in, run for real.

A stub GitHub stands in for the real one — releases and the contents API, in memory — so the whole cycle can
be exercised end to end: the launcher finds a version, replaces itself, installs the code, pulls the data,
starts the app, and pushes what changed when the app stops.

Sections 1-6 are the delivery system, unchanged from Basis. Section 7 is SpritesAPI's own: a stub SpriteLab
stands in for the real one, so a prompt can be turned into a sprite on disk without spending a credit.

    python -m pytest test_system.py -q
"""
from __future__ import annotations

import base64
import http.server
import http.client
import io
import json
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
INFO = json.loads(open(os.path.join(HERE, "app", "appinfo.json"), encoding="utf-8").read())
SLUG, SIGN = INFO["slug"], INFO["name"]          # the tests follow a rename instead of breaking on it


# --------------------------------------------------------------------------------- a GitHub in a dict
class Hub:
    """Releases and a contents API. Enough for the launcher and for datasync."""

    conflicts_left = 0
    deleted: list = []
    conflict_suffix = ""                                       # "" = any write; "manifest.json" = only that one
    conflicted: list = []
    other_device_manifest = None

    def __init__(self, cert: tuple = ()):
        self.releases, self.contents, self.port, self._srv = [], {}, 0, None
        self.storage_port, self._storage = 0, None
        self.token = "t0k3n"                   # a private repository: the wrong token sees nothing
        self.leaked_token = False              # set if a request to storage carried an Authorization header
        self.cert = cert                       # (key, cert) files: serve HTTPS that no store trusts
        self.puts = []                         # (repo, path, branch, message) of every PUT, in order

    def add_release(self, tag: str, blob: bytes, source: bytes = b"", asset: bool = True):
        self.releases.append({"tag_name": tag, "zip": blob, "source": source or blob, "asset": asset})

    @property
    def api(self) -> str:
        return f"{'https' if self.cert else 'http'}://127.0.0.1:{self.port}"

    def start(self):
        hub = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def _send(self, code, body=b"", ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):                                  # noqa: N802
                if self.path.endswith("/releases/latest"):
                    if not hub.releases:
                        return self._send(404, b'{"message":"none"}')
                    rel = hub.releases[-1]
                    return self._send(200, json.dumps({
                        "tag_name": rel["tag_name"],
                        "zipball_url": f"{hub.api}/zip/{rel['tag_name']}",
                        "assets": ([{"name": f"{SLUG}-{rel['tag_name']}.zip",
                                     "url": f"{hub.api}/asset/{rel['tag_name']}"}] if rel["asset"] else [])
                        }).encode())
                if self.path.startswith("/asset/"):
                    # what GitHub really does: a redirect to a storage host that signs its own URLs
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{hub.storage_port}{self.path}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                m = re.match(r"^/(zip|asset)/(.+)$", self.path)
                if m:
                    rel = next(r for r in hub.releases if r["tag_name"] == m.group(2))
                    body = rel["source"] if m.group(1) == "zip" else rel["zip"]
                    return self._send(200, body, "application/octet-stream")
                m = re.match(r"^/repos/[^/]+/[^/]+/contents/([^?]+)", self.path)
                if m:
                    asked = urllib.parse.unquote(m.group(1)).rstrip("/")
                    if asked not in hub.contents:              # a folder: list what is under it, as GitHub does
                        under = sorted({k[len(asked) + 1:] for k in hub.contents if k.startswith(asked + "/")})
                        if not under:
                            return self._send(404, b'{"message":"Not Found"}')
                        entries, seen = [], set()
                        for rest in under:
                            head = rest.split("/", 1)[0]
                            if head in seen:
                                continue
                            seen.add(head)
                            entries.append({"name": head, "type": "dir" if "/" in rest else "file", "path": f"{asked}/{head}"})
                        return self._send(200, json.dumps(entries).encode())
                    body = hub.contents[urllib.parse.unquote(m.group(1))]
                    return self._send(200, json.dumps({"content": base64.b64encode(body).decode(),
                                                       "sha": f"sha-{len(body)}"}).encode())
                if re.match(r"^/repos/[^/]+/[^/]+$", self.path):
                    if self.headers.get("Authorization") not in (f"Bearer {hub.token}", "Bearer read-only"):
                        return self._send(404, b'{"message":"Not Found"}')
                    return self._send(200, b'{"full_name":"me/app"}')
                self._send(404, b'{"message":"?"}')

            def do_POST(self):                                 # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path.endswith("/git/blobs"):
                    if self.headers.get("Authorization") == f"Bearer {hub.token}":
                        return self._send(201, b'{"sha":"blob-sha"}')
                    if self.headers.get("Authorization") == "Bearer read-only":
                        return self._send(403, b'{"message":"Resource not accessible by personal access token"}')
                    return self._send(404, b'{"message":"Not Found"}')
                self._send(404, b'{"message":"?"}')

            def do_DELETE(self):                               # noqa: N802
                m = re.match(r"^/repos/[^/]+/[^/]+/contents/(.+)$", self.path)
                target = urllib.parse.unquote(m.group(1)) if m else ""
                if target in hub.contents:
                    del hub.contents[target]
                    hub.deleted.append(target)
                    return self._send(200, b'{"content":null}')
                self._send(404, b'{"message":"Not Found"}')

            def do_PUT(self):                                  # noqa: N802
                m = re.match(r"^/repos/([^/]+/[^/]+)/contents/(.+)$", self.path)
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.headers.get("Authorization") == "Bearer read-only":
                    return self._send(403, b'{"message":"Resource not accessible by personal access token"}')
                target = urllib.parse.unquote(m.group(2))
                if hub.conflicts_left > 0 and (not hub.conflict_suffix or target.endswith(hub.conflict_suffix)):
                    hub.conflicts_left -= 1
                    hub.conflicted.append(target)
                    if hub.other_device_manifest is not None and target.endswith("manifest.json"):
                        hub.contents[target] = hub.other_device_manifest      # what they wrote in the meantime
                    return self._send(409, b'{"message":"is at abc but expected def"}')
                hub.puts.append((m.group(1), target, body.get("branch"), body.get("message")))
                hub.contents[target] = base64.b64decode(body["content"])
                self._send(200, b'{"content":{}}')

        class Storage(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_GET(self):                                  # noqa: N802
                if self.headers.get("Authorization"):
                    hub.leaked_token = True                    # a signed URL rejects a second credential
                    self.send_response(400)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                rel = next(r for r in hub.releases if r["tag_name"] == self.path.rsplit("/", 1)[-1])
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(rel["zip"])))
                self.end_headers()
                self.wfile.write(rel["zip"])

        self._storage = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Storage)
        self.storage_port = self._storage.server_address[1]
        threading.Thread(target=self._storage.serve_forever, daemon=True).start()
        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        if self.cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(self.cert[1], self.cert[0])
            self._srv.socket = context.wrap_socket(self._srv.socket, server_side=True)
        self.port = self._srv.server_address[1]
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return self.api

    def stop(self):
        for server in (self._srv, self._storage):
            if server:
                server.shutdown()


# --------------------------------------------------------------------------------- fixtures and helpers
def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture()
def repo(tmp_path):
    """A copy of this repository to cut releases from, on its own port."""
    dest = tmp_path / "repo"
    shutil.copytree(HERE, dest, ignore=shutil.ignore_patterns("__pycache__", ".git", "*.zip", ".pytest_cache"))
    info = json.loads((dest / "app" / "appinfo.json").read_text())
    info.update(repo="me/app", port=free_port())
    (dest / "app" / "appinfo.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    return dest


@pytest.fixture()
def hub():
    h = Hub()
    h.start()
    yield h
    h.stop()


def build(repo_dir, tag: str, launcher_version: str = "", app_name: str = "") -> bytes:
    """Cut a release exactly as publish.py would, optionally with a newer launcher inside it."""
    (repo_dir / "app" / "VERSION").write_text(tag + "\n", encoding="utf-8")
    if launcher_version or app_name:
        text = (repo_dir / "launcher.py").read_text(encoding="utf-8")
        if launcher_version:
            text = re.sub(r'^LAUNCHER_VERSION = "[^"]+"', f'LAUNCHER_VERSION = "{launcher_version}"',
                          text, count=1, flags=re.M)
        if app_name:
            text = re.sub(r'^APP_NAME = "[^"]+"', f'APP_NAME = "{app_name}"', text, count=1, flags=re.M)
        (repo_dir / "launcher.py").write_text(text, encoding="utf-8", newline="\n")
    out = repo_dir / f"{SLUG}-{tag}.zip"
    subprocess.run([PY, "make_zip.py", str(out)], cwd=repo_dir, check=True, text=True, capture_output=True)
    blob = out.read_bytes()
    out.unlink()
    return blob


def zipball(repo_dir, tag: str) -> bytes:
    """What GitHub serves for a release with no zip attached: the repository itself, in a wrapper folder,
    with the app still under app/."""
    (repo_dir / "app" / "VERSION").write_text(tag + "\n", encoding="utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for base, dirs, names in os.walk(repo_dir):
            dirs[:] = [d for d in dirs if d not in {"__pycache__", ".pytest_cache", ".git"}]
            for n in names:
                if n.endswith((".pyc", ".zip")):
                    continue
                full = os.path.join(base, n)
                z.write(full, f"me-app-{tag}abc/" + os.path.relpath(full, repo_dir).replace("\\", "/"))
    return buf.getvalue()


def device_with(repo_dir, folder):
    """What a device actually holds before anything has run: one file."""
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy2(repo_dir / "launcher.py", folder / "launcher.py")
    return folder / "launcher.py"


def launch(launcher, home, *args, hub=None, name="laptop", token="t0k3n", ios=False, timeout=180,
           typed=None):
    env = {**os.environ, "DEVICE_NAME": name}
    if hub:
        env["GH_API"] = hub.api
    if ios:
        env["LAUNCHER_FORCE_IOS"] = "1"
    if token:
        home.mkdir(parents=True, exist_ok=True)
        (home / "token.txt").write_text(token + "\n", encoding="utf-8")
    return subprocess.run([PY, str(launcher), "--home", str(home), "--no-browser", *args],
                          text=True, capture_output=True, timeout=timeout, env=env, input=typed)


def installed(home) -> dict:
    return json.loads((home / "installed.json").read_text())


# --------------------------------------------------------------------------------- 1. the app on its own
def test_the_app_keeps_its_data_outside_the_code(repo, tmp_path):
    port = json.loads((repo / "app" / "appinfo.json").read_text())["port"]
    data = tmp_path / "data"
    proc = subprocess.Popen([PY, "app.py"], cwd=repo / "app",
                            env={**os.environ, "APP_DATA_DIR": str(data), "DEVICE_NAME": "solo"})
    try:
        for _ in range(80):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=1) as r:
                    state = json.load(r)
                break
            except Exception:                                  # noqa: BLE001
                time.sleep(0.25)
        else:
            raise AssertionError("the app never answered")
        assert state["data"] == str(data) and "solo" in state["devices"]
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", method="POST",
                                                          data=b"{}"), timeout=5)
        except (urllib.error.URLError, ConnectionError, http.client.RemoteDisconnected):
            pass                                               # the app may close the socket before it answers
    finally:
        proc.terminate()
    assert (data / "devices.json").exists(), "the only file it writes lands in the data folder"
    assert not (repo / "app" / "data").exists(), "and never beside the code"


def test_closing_the_page_stops_the_app(repo, tmp_path):
    """The heartbeat is what makes 'close the window' mean 'push the data'."""
    port = free_port()
    proc = subprocess.Popen([PY, "app.py"], cwd=repo / "app",
                            env={**os.environ, "APP_DATA_DIR": str(tmp_path / "d"), "APP_PORT": str(port),
                                 "APP_IDLE_SECONDS": "3"})
    try:
        for _ in range(80):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
                break
            except Exception:                                  # noqa: BLE001
                time.sleep(0.25)
        assert proc.poll() is None
        assert proc.wait(timeout=30) == 0, "it stops on its own once nothing is asking"
    finally:
        if proc.poll() is None:
            proc.terminate()


# --------------------------------------------------------------------------------- 2. GitHub, on a laptop
def test_github_transport_updates_the_launcher_the_code_and_the_data(repo, hub, tmp_path):
    hub.add_release("v0.1", build(repo, "v0.1"))
    launcher = device_with(repo, tmp_path / "laptop2")
    home = tmp_path / "home2"

    first = launch(launcher, home, "--smoke", hub=hub, name="laptop2")
    assert "smoke: serving" in first.stdout, first.stdout + first.stderr
    assert installed(home)["tag"] == "v0.1"
    assert (home / "versions" / "v0.1" / "app.py").exists()
    assert (home / "data" / "devices.json").exists(), "the app wrote into the launcher's data folder"
    assert "repo-data/devices.json" in hub.contents, "and step 5 put it on GitHub"
    assert b"laptop2" in hub.contents["repo-data/devices.json"]
    assert not hub.leaked_token, "the token is not forwarded to the host GitHub redirects the download to"

    # a second laptop, empty, gets the code from the release and the data from repo-data/
    other_launcher = device_with(repo, tmp_path / "laptop3")
    other_home = tmp_path / "home3"
    second = launch(other_launcher, other_home, "--smoke", hub=hub, name="laptop3")
    assert "smoke: serving" in second.stdout, second.stdout + second.stderr
    seen = json.loads((other_home / "data" / "devices.json").read_text())
    assert {"laptop2", "laptop3"} <= set(seen), "each device sees the others"

    # a release carrying a newer launcher, and a renamed app
    hub.add_release("v0.2", build(repo, "v0.2", launcher_version="9.9.9", app_name="Renamed"))
    before = launcher.read_text(encoding="utf-8")
    third = launch(launcher, home, "--smoke", hub=hub, name="laptop2")
    assert "smoke: serving" in third.stdout, third.stdout + third.stderr
    after = launcher.read_text(encoding="utf-8")
    assert 'LAUNCHER_VERSION = "9.9.9"' in after and after != before, "the launcher replaced itself"
    assert f'APP_NAME = "{SIGN}"' in after, "keeping this device's identity, so its data folder does not move"
    assert list(launcher.parent.glob("launcher.py.*.bak")), "the previous launcher is kept"
    assert installed(home)["tag"] == "v0.2" and installed(home)["previous"] == "v0.1"
    assert (home / "data" / "devices.json").exists(), "an update never touches the data folder"

    # forwards only, unless told otherwise
    back = launch(launcher, home, "--rollback", "--check", hub=hub, name="laptop2")
    assert "installed v0.1" in back.stdout, back.stdout


def test_pin_holds_a_version_through_a_newer_release(repo, hub, tmp_path):
    hub.add_release("v0.1", build(repo, "v0.1"))
    launcher = device_with(repo, tmp_path / "dev")
    home = tmp_path / "home"
    launch(launcher, home, "--smoke", hub=hub)
    hub.add_release("v0.2", build(repo, "v0.2"))
    launch(launcher, home, "--pin", "v0.1", "--smoke", hub=hub)
    assert (home / "versions" / "v0.1").is_dir(), "the pinned version survives the prune"
    run = launch(launcher, home, "--smoke", hub=hub)
    assert "running v0.1 (pinned)" in run.stdout, run.stdout
    launch(launcher, home, "--pin", "off", "--smoke", hub=hub)
    assert "running v0.2" in launch(launcher, home, "--smoke", hub=hub).stdout


# --------------------------------------------------------------------------------- 3. a zip, on a laptop
def test_zip_transport_takes_the_newest_zip_out_of_downloads(repo, tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / f"{SLUG}-v0.1.zip").write_bytes(build(repo, "v0.1"))
    (downloads / f"{SLUG}-v0.3.zip").write_bytes(build(repo, "v0.3"))
    launcher = device_with(repo, tmp_path / "laptop1")
    home = tmp_path / "home1"

    run = launch(launcher, home, "--source", "zip", "--downloads", str(downloads), "--smoke",
                 name="laptop1", token="")
    assert "smoke: serving" in run.stdout, run.stdout + run.stderr
    assert installed(home)["tag"] == "v0.3", "the newest zip wins, not the first one found"
    assert installed(home)["source"] == "zip"
    assert "not pushing" in run.stdout, "no token, no repository: nothing leaves this laptop"
    (home / "data" / "mine.txt").write_text("keep me", encoding="utf-8")

    # an older zip appears: it does not go backwards
    again = launch(launcher, home, "--source", "zip", "--downloads", str(downloads), "--smoke",
                   name="laptop1", token="")
    assert installed(home)["tag"] == "v0.3" and "found v0.3" in again.stdout

    # a zip that is not this app's is not this app's, whatever it is called
    with zipfile.ZipFile(downloads / f"{SLUG}-v9.8.zip", "w") as z:
        z.writestr("VERSION", "v9.8\n")
        z.writestr("app.py", "print('x')")
        z.writestr("appinfo.json", json.dumps({"name": "Other", "slug": "other", "port": 1, "entry": "app.py"}))
    foreign = launch(launcher, home, "--source", "zip", "--downloads", str(downloads), "--check",
                     name="laptop1", token="")
    assert f"not a {SIGN} release zip" in foreign.stdout, foreign.stdout
    assert "available v0.3" in foreign.stdout, "it stays on its own version"

    # one that is this app's, but broken, and reaching where it should not
    with zipfile.ZipFile(downloads / f"{SLUG}-v9.9.zip", "w") as z:
        z.writestr("VERSION", "v9.9\n")
        z.writestr("app.py", "raise SystemExit(1)")
        z.writestr("appinfo.json", json.dumps({**INFO, "port": 1}))
        z.writestr("data/mine.txt", "WIPED")
        z.writestr("../escaped.txt", "no")
    broken = launch(launcher, home, "--source", "zip", "--downloads", str(downloads), "--smoke",
                    name="laptop1", token="")
    assert (home / "data" / "mine.txt").read_text() == "keep me", "a zip never writes into the data folder"
    assert not (tmp_path / "escaped.txt").exists(), "and never outside its own folder"
    assert not (home / "versions" / "v9.9" / "data").exists()
    assert "did not start; falling back to v0.3" in broken.stdout, broken.stdout
    assert "smoke: serving" in broken.stdout, "the laptop is still working when the release is not"
    assert installed(home)["tag"] == "v0.3"

    # and it does not walk back into it on the next double-click
    after = launch(launcher, home, "--source", "zip", "--downloads", str(downloads), "--smoke",
                   name="laptop1", token="")
    assert "did not start last time" in after.stdout and "smoke: serving" in after.stdout, after.stdout


def test_a_zip_unpacked_by_hand_bootstraps_itself(repo, tmp_path):
    """The first time on a machine with no GitHub: unzip it anywhere, double-click Start-Offline."""
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    with zipfile.ZipFile(io.BytesIO(build(repo, "v0.4"))) as z:
        z.extractall(unpacked)
    assert (unpacked / "Start-Offline.bat").exists() and (unpacked / "launcher.py").exists()
    home = tmp_path / "home"
    run = launch(unpacked / "launcher.py", home, "--source", "zip", "--downloads", str(tmp_path / "none"),
                 "--smoke", name="laptop1", token="")
    assert "smoke: serving" in run.stdout, run.stdout + run.stderr
    assert installed(home)["tag"] == "v0.4" and installed(home)["source"] == "folder"


def test_the_zip_a_release_uploads_is_the_zip_a_laptop_installs(repo, hub, tmp_path):
    """One artifact, two transports: the same bytes serve the GitHub laptop and the offline one."""
    blob = build(repo, "v0.5")
    hub.add_release("v0.5", blob)
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / f"{SLUG}-v0.5.zip").write_bytes(blob)

    online = launch(device_with(repo, tmp_path / "a"), tmp_path / "home-a", "--smoke", hub=hub, name="online")
    offline = launch(device_with(repo, tmp_path / "b"), tmp_path / "home-b", "--source", "zip",
                     "--downloads", str(downloads), "--smoke", name="offline", token="")
    assert "smoke: serving" in online.stdout and "smoke: serving" in offline.stdout
    a = {p: (tmp_path / "home-a" / "versions" / "v0.5" / p).read_bytes()
         for p in ("app.py", "datasync.py", "launcher.py", "appinfo.json")}
    b = {p: (tmp_path / "home-b" / "versions" / "v0.5" / p).read_bytes() for p in a}
    assert a == b, "both laptops end up running byte-identical code"


# --------------------------------------------------------------------------------- 4. the phone
def test_ios_transport_runs_in_process_and_syncs(repo, hub, tmp_path):
    """Pythonista has no subprocesses: the app runs inside the launcher, and the web view is the window."""
    hub.add_release("v0.1", build(repo, "v0.1"))
    launcher = device_with(repo, tmp_path / "phone")
    home = tmp_path / "phone-home"

    run = launch(launcher, home, "--smoke", hub=hub, name="iphone", ios=True)
    assert "smoke: serving" in run.stdout, run.stdout + run.stderr
    assert installed(home)["tag"] == "v0.1"
    assert b"iphone" in hub.contents["repo-data/devices.json"], "the phone pushes what it did"
    seen = json.loads((home / "data" / "devices.json").read_text())
    assert seen["iphone"]["transport"] == "ios"

    # the phone updates itself too, in-process, with no exec
    hub.add_release("v0.2", build(repo, "v0.2", launcher_version="9.9.9"))
    second = launch(launcher, home, "--smoke", hub=hub, name="iphone", ios=True)
    assert "smoke: serving" in second.stdout, second.stdout + second.stderr
    assert 'LAUNCHER_VERSION = "9.9.9"' in launcher.read_text(encoding="utf-8")
    assert installed(home)["tag"] == "v0.2"


def test_a_laptop_and_the_phone_share_one_data_folder(repo, hub, tmp_path):
    hub.add_release("v0.1", build(repo, "v0.1"))
    launch(device_with(repo, tmp_path / "l"), tmp_path / "hl", "--smoke", hub=hub, name="laptop2")
    launch(device_with(repo, tmp_path / "p"), tmp_path / "hp", "--smoke", hub=hub, name="iphone", ios=True)
    back = launch(device_with(repo, tmp_path / "l2"), tmp_path / "hl2", "--smoke", hub=hub, name="laptop2b")
    assert "smoke: serving" in back.stdout, back.stdout
    seen = json.loads((tmp_path / "hl2" / "data" / "devices.json").read_text())
    assert {"laptop2", "iphone", "laptop2b"} <= set(seen)
    assert seen["iphone"]["transport"] == "ios" and seen["laptop2"]["transport"] == "github"


# --------------------------------------------------------------------------------- 5. nothing at all
def test_a_device_with_nothing_says_so_instead_of_crashing(repo, tmp_path):
    run = launch(device_with(repo, tmp_path / "bare"), tmp_path / "bare-home", "--offline", "--smoke",
                 name="bare", token="")
    assert run.returncode == 1 and "nothing installed" in run.stdout, run.stdout + run.stderr


# --------------------------------------------------------------------------------- 6. the app on top of it
def test_routes_added_to_the_app_are_actually_reachable(repo, tmp_path):
    """The trap this catches: a route written below the __main__ guard never registers, and the app answers
    404 with no error anywhere. Anything appended to app.py has to go above that line."""
    app_py = repo / "app" / "app.py"
    app_py.write_text(app_py.read_text(encoding="utf-8").replace(
        "# ---------------------------------------------------------------------------------------------------------\n"
        "# Routes go ABOVE",
        '@frame.route("GET", "/api/example")\n'
        'def example(request):\n'
        '    return {"ok": True, "where": frame.DATA}\n\n\n'
        '@frame.route("POST", "/api/example")\n'
        'def add_example(request):\n'
        '    if not (request.json.get("name") or "").strip():\n'
        '        return 400, {"error": "a name is needed"}\n'
        '    return {"added": request.json["name"]}\n\n\n'
        "# ---------------------------------------------------------------------------------------------------------\n"
        "# Routes go ABOVE", 1), encoding="utf-8")
    port = json.loads((repo / "app" / "appinfo.json").read_text())["port"]
    data = tmp_path / "data"
    proc = subprocess.Popen([PY, "app.py"], cwd=repo / "app",
                            env={**os.environ, "APP_DATA_DIR": str(data), "DEVICE_NAME": "dev"})
    try:
        for _ in range(80):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
                break
            except Exception:                                  # noqa: BLE001
                time.sleep(0.25)
        else:
            raise AssertionError("the app never answered")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/example", timeout=5) as r:
            assert json.load(r)["where"] == str(data), "an app route sees the shared data folder"
        post = urllib.request.Request(f"http://127.0.0.1:{port}/api/example", method="POST",
                                      data=b'{"name":"goblin"}', headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(post, timeout=5) as r:
            assert json.load(r)["added"] == "goblin"
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/api/example",
                                                          method="POST", data=b"{}"), timeout=5)
            raise AssertionError("a handler returning (400, ...) should be a 400")
        except urllib.error.HTTPError as e:
            assert e.code == 400
    finally:
        proc.terminate()


def test_no_route_is_stranded_below_the_main_guard(repo):
    """The same trap, checked by reading: this is what fails the build for a derived app."""
    text = (repo / "app" / "app.py").read_text(encoding="utf-8")
    guard = text.find('if __name__ == "__main__":')
    assert guard > 0, "app.py keeps its __main__ guard"
    assert "@frame.route" not in text[guard:], "a route below the guard never registers"


def test_a_release_with_nothing_attached_still_installs_and_runs(repo, hub, tmp_path):
    """Attaching the zip needs uploads.github.com, which is a different host from the API and is not always
    reachable. Without it GitHub serves the repository archive instead — app/ and all — and that has to work."""
    hub.add_release("v0.1", b"", source=zipball(repo, "v0.1"), asset=False)
    home = tmp_path / "home"
    run = launch(device_with(repo, tmp_path / "laptop"), home, "--smoke", hub=hub, name="laptop2")
    assert "smoke: serving" in run.stdout, run.stdout + run.stderr
    installed_dir = home / "versions" / "v0.1"
    assert (installed_dir / "app.py").exists(), "the app folder is flattened to the top, as in a release zip"
    assert (installed_dir / "appinfo.json").exists() and (installed_dir / "launcher.py").exists()
    assert not (installed_dir / "app").exists(), "and not left nested"
    assert (home / "data" / "devices.json").exists()


def test_the_first_run_asks_for_the_token_and_says_when_it_is_wrong(repo, hub, tmp_path):
    """What Korbi sees the very first time he double-clicks Start.bat on a laptop with nothing on it."""
    hub.add_release("v0.1", build(repo, "v0.1"))
    home = tmp_path / "home"
    launcher = device_with(repo, tmp_path / "laptop")
    run = launch(launcher, home, "--smoke", hub=hub, name="laptop2", token="",
                 typed="not-a-real-token\nt0k3n\n")
    assert "needs your GitHub token to download" in run.stdout, run.stdout
    assert "that token did not work" in run.stdout, "a bad paste is said out loud, not swallowed"
    assert "token accepted" in run.stdout and "smoke: serving" in run.stdout, run.stdout
    assert (home / "token.txt").read_text().strip() == "t0k3n"

    # and never again on that device
    again = launch(launcher, home, "--smoke", hub=hub, name="laptop2", token="")
    assert "needs your GitHub token" not in again.stdout and "smoke: serving" in again.stdout


def test_the_offline_launcher_never_asks_for_anything(repo, tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / f"{SLUG}-v0.1.zip").write_bytes(build(repo, "v0.1"))
    run = launch(device_with(repo, tmp_path / "laptop1"), tmp_path / "home", "--source", "zip",
                 "--downloads", str(downloads), "--smoke", name="laptop1", token="", typed="")
    assert "GitHub token for" not in run.stdout, "it never prompts on the offline path"
    assert "needs your GitHub token" not in run.stdout, run.stdout
    assert "smoke: serving" in run.stdout, run.stdout


# --------------------------------------------------------------------------------- 7. SpritesAPI itself
def png_bytes(w: int = 4, h: int = 4) -> bytes:
    """A real PNG without a library: the app checks the magic number to tell the two response shapes apart."""
    raw = b"".join(b"\x00" + bytes((200, 40, 40, 255)) * w for _ in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


def _png_strip(rows: list) -> bytes:
    """Encode RGBA rows as a PNG, the plain way: one filter byte per row, zlib, four chunks."""
    width, height = len(rows[0]) // 4, len(rows)
    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class Lab:
    """A SpriteLab in a dict: both response shapes, a wrong key, and a refusal with a stable code."""

    def __init__(self):
        self.calls, self.port, self._srv = [], 0, None
        self.key, self.credits = "sl_live_correct_key_value", 400
        self.refuse_on = "empty the bucket"          # any prompt containing this is answered 402
        self.polls = 0
        self.png = png_bytes()                        # what every drawing comes back as

    def strip(self) -> bytes:
        """Three 5x8 frames side by side, the middle one lower: an animation strip as SpriteLab returns one."""
        rows = [bytearray() for _ in range(8)]
        for i in range(3):
            for y in range(8):
                filled = (2 <= y <= 7) if i == 1 else (1 <= y <= 6)
                rows[y] += bytes((60 + 60 * i, 40, 40, 255) if filled else (0, 0, 0, 0)) * 5
        return _png_strip(rows)

    def sent(self, endpoint: str) -> list:
        return [body for path, body in self.calls if path.endswith(endpoint)]

    @property
    def api(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/v1"

    def start(self):
        lab = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json", extra=None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _authed(self) -> bool:
                return self.headers.get("Authorization") == f"Bearer {lab.key}"

            def do_GET(self):                                  # noqa: N802
                if not self._authed():
                    return self._send(401, b'{"error":"the key is wrong","code":"auth_invalid"}')
                if self.path.endswith("/credits"):
                    return self._send(200, json.dumps({"credits": lab.credits, "tier": "ranger"}).encode())
                if self.path.endswith("/sprites/sl-one/download"):
                    return self._send(200, png_bytes(), "image/png")
                if "/sprites/rot-8/download" in self.path and "kind=sheet" in self.path:
                    rows = [bytearray() for _ in range(8)]                   # eight 5x8 cells side by side, each a colour
                    for i in range(8):
                        for y in range(8):
                            rows[y] += bytes((30 * i, 40, 40, 255) if 1 <= y <= 6 else (0, 0, 0, 0)) * 5
                    return self._send(200, _png_strip(rows), "image/png")
                if self.path.endswith("/openapi.json"):
                    return self._send(200, json.dumps({"paths": {
                        "/generate": {"post": {"summary": "One sprite"}}, "/animate": {"post": {"summary": "Animate"}},
                        "/transform": {"post": {"summary": "Not in the docs"}}}}).encode())
                if "/jobs/" in self.path:
                    lab.polls += 1
                    if lab.polls < 2:
                        return self._send(200, b'{"job_id":"anim-1","status":"running"}')
                    strip = b"".join(row for row in [])  # placeholder, built below
                    return self._send(200, json.dumps({"job_id": "anim-1", "status": "succeeded", "id": "sl-anim",
                                                       "sheet_b64": base64.b64encode(lab.strip()).decode(),
                                                       "frame_count": 3, "fps": 8}).encode())
                return self._send(404, b'{"error":"no such path","code":"not_found"}')

            def do_POST(self):                                 # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                lab.calls.append((self.path, body))
                if not self._authed():
                    return self._send(401, b'{"error":"the key is wrong","code":"auth_invalid"}')
                if self.path.endswith("/animate"):
                    lab.credits -= 20
                    return self._send(202, b'{"job_id":"anim-1","status":"queued"}')
                if self.path.endswith("/rotate"):
                    n = int(body.get("directions") or 4)
                    lab.credits -= {4: 4, 8: 6}[n] if body.get("quality", "epic") == "epic" else {4: 12, 8: 16}[n]
                    dirs = ["S", "E", "N", "W"] if n == 4 else ["S", "SE", "E", "NE", "N", "NW", "W", "SW"]
                    return self._send(200, json.dumps({"id": "sl-rot", "mode": "rotation", "cost": 6 if n == 8 else 4,
                                                       "credits_remaining": lab.credits, "directions": n,
                                                       "frames": [{"dir": d, "image_b64": base64.b64encode(png_bytes(4 + i, 6)).decode()}
                                                                  for i, d in enumerate(dirs)],
                                                       "sheet_b64": base64.b64encode(png_bytes()).decode()}).encode())
                if self.path.endswith("/merge") or self.path.endswith("/reskin"):
                    n = int(body.get("variants") or 2)
                    lab.credits -= 2 * n
                    kind = "merge" if self.path.endswith("/merge") else "reskin"
                    return self._send(200, json.dumps({"id": f"sl-{kind}", "mode": kind, "cost": 2 * n,
                                                       "credits_remaining": lab.credits,
                                                       "variants": [{"image_b64": base64.b64encode(png_bytes(4 + i, 6)).decode()}
                                                                    for i in range(n)]}).encode())
                if self.path.endswith("/resize"):
                    return self._send(200, lab.png, "image/png",
                                      {"X-SpriteLab-Credits-Remaining": str(lab.credits)})
                if self.path.endswith("/generate"):
                    if lab.refuse_on in (body.get("prompt") or ""):
                        return self._send(402, b'{"error":"Top-up balance is empty.",'
                                               b'"code":"insufficient_purchased_credits"}')
                    lab.credits -= 1
                    return self._send(200, lab.png, "image/png",
                                      {"X-SpriteLab-Sprite-Id": "sl-one",
                                       "X-SpriteLab-Credits-Remaining": str(lab.credits)})
                if self.path.endswith("/pack"):
                    lab.credits -= 2
                    return self._send(200, json.dumps({
                        "id": "sl-pack", "cost": 2, "credits_remaining": lab.credits,
                        "cells": [{"index": i, "image_b64": base64.b64encode(png_bytes()).decode()}
                                  for i in range(4)]}).encode())
                return self._send(404, b'{"error":"no such path","code":"not_found"}')

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self._srv.server_address[1]
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return self.api

    def stop(self):
        if self._srv:
            self._srv.shutdown()


@pytest.fixture()
def lab():
    stub = Lab()
    stub.start()
    yield stub
    stub.stop()


class Running:
    """The app, up, with somewhere to keep its data and a SpriteLab to talk to."""

    def __init__(self, repo_dir, data_dir, api: str, extra_env: dict | None = None):
        self.repo, self.data, self.api = repo_dir, str(data_dir), api
        self.port = json.loads((repo_dir / "app" / "appinfo.json").read_text())["port"]
        self.proc, self.extra_env = None, extra_env or {}

    def __enter__(self):
        self.proc = subprocess.Popen(
            [PY, "app.py"], cwd=self.repo / "app",
            env={**os.environ, "APP_DATA_DIR": self.data, "DEVICE_NAME": "drawing-laptop",
                 "SPRITELAB_API": self.api, **self.extra_env})
        for _ in range(80):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=1)
                return self
            except Exception:                                  # noqa: BLE001
                time.sleep(0.25)
        raise AssertionError("the app never answered")

    def __exit__(self, *exc):
        self.proc.terminate()

    def ask(self, path: str, body=None, method: str = "GET"):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", method="POST" if body is not None else method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=120) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if r.headers.get_content_type() == "application/json"
                                  else raw)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")


def test_a_prompt_becomes_one_file_per_sprite_in_the_data_folder(repo, lab, tmp_path):
    """The whole app in one pass: a key, a prompt, a sprite on disk, and the pixels served back."""
    data = tmp_path / "data"
    with Running(repo, data, lab.api) as app:
        assert app.ask("/api/key", {"key": lab.key})[1]["keyed"] is True

        status, made = app.ask("/api/generate", {"prompt": "  a knight   in blue ", "height": 9999,
                                                 "quality": "nonsense"})
        assert status == 200, made
        sent = lab.calls[-1][1]
        assert sent["prompt"] == "a knight in blue", "the prompt is tidied before it is billed"
        assert sent["height"] == 512 and sent["quality"] == "epic", "out-of-range settings are clamped"

        assert app.ask("/api/generate", {"mode": "pack", "prompt": "fantasy potions", "grid": "2x2"})[0] == 200
        files = sorted(p.name for p in (data / "sprites").glob("*.json"))
        assert len(files) == 5, "one sprite, then four pack cells — one file each, never one index"

        status, listing = app.ask("/api/sprites")
        assert listing["count"] == 5 and listing["keyed"] is True
        assert all("image_b64" not in s for s in listing["sprites"]), "the gallery is served without pixels"
        assert listing["sprites"][0]["prompt"], "and with the prompt that made each one"

        code, blob = app.ask(f"/api/sprite.png?id={listing['sprites'][0]['id']}")
        assert code == 200 and blob[:8] == b"\x89PNG\r\n\x1a\n", "the stored sprite comes back as a PNG"
        assert app.ask("/api/sprite.png?id=../../../etc/passwd")[0] == 404, "an id is not a path"


def test_the_spritelab_key_stays_on_the_device_it_was_typed_into(repo, lab, tmp_path):
    """The key is a secret in a folder that syncs. The leading dot is what keeps it out of the repository."""
    data = tmp_path / "data"
    with Running(repo, data, lab.api) as app:
        assert app.ask("/api/key", {"key": "sl_live_wrong"})[0] == 401, "a bad paste is refused"
        assert not (data / ".spritelab-key").exists(), "and never written"
        assert app.ask("/api/key", {"key": lab.key})[1]["keyed"] is True
        assert app.ask("/api/generate", {"prompt": "a goblin"})[0] == 200

    assert (data / ".spritelab-key").read_text().strip() == lab.key, "it is on this device"
    out = subprocess.run([PY, "datasync.py", "status"], cwd=repo / "app", text=True, capture_output=True,
                         env={**os.environ, "APP_DATA_DIR": str(data), "DEVICE_NAME": "drawing-laptop"})
    travelling = json.loads(out.stdout)["to_push"]
    assert any(p.startswith("sprites/") for p in travelling), "the sprites travel"
    assert not any("spritelab-key" in p for p in travelling), "the key does not"


def test_spritelab_saying_no_is_passed_on_rather_than_swallowed(repo, lab, tmp_path):
    """Credits are money. A refusal has to reach the page with the code SpriteLab used, not a blank sprite."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        status, body = app.ask("/api/generate", {"prompt": "a knight"})
        assert (status, body["code"]) == (401, "no_key"), "nothing is drawn before a key is set"

        app.ask("/api/key", {"key": lab.key})
        status, body = app.ask("/api/generate", {"prompt": "empty the bucket"})
        assert status == 402 and body["code"] == "insufficient_purchased_credits", body
        assert app.ask("/api/generate", {"prompt": "   "})[1]["code"] == "bad_prompt"
        assert not list((tmp_path / "data" / "sprites").glob("*.json")), "a refused call stores nothing"


def test_deleting_a_sprite_leaves_a_tombstone_the_sync_can_carry(repo, lab, tmp_path):
    """Removing the file would only mean the next pull fetched it back. The record is rewritten instead."""
    data = tmp_path / "data"
    with Running(repo, data, lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        app.ask("/api/generate", {"prompt": "a goblin"})
        sprite = app.ask("/api/sprites")[1]["sprites"][0]
        assert app.ask("/api/sprite/delete", {"id": sprite["id"]})[0] == 200

        assert app.ask("/api/sprites")[1]["count"] == 0, "it is gone from the gallery"
        kept = json.loads((data / "sprites" / f"{sprite['id']}.json").read_text())
        assert kept["deleted"] is True and "image_b64" not in kept, "the record stays, the pixels do not"
        assert app.ask(f"/api/sprite.png?id={sprite['id']}")[0] == 404


# --------------------------------------------------------------------------------- 8. a unit at a time
SOLDIER = {
    "unit": "Soldier",
    "prompt": "A rank-and-file imperial foot soldier of a grim medieval legion.",
    "height": 128, "detail": 2, "outline_thickness": 1, "max_colours": 24,
    "style_notes": "muted earthy palette, thick dark outline",
    "anchor_quality": "mythic",
    "states": [
        {"name": "front_idle", "direction": "front", "line": "Standing at the ready, shield up."},
        {"name": "front_attack", "direction": "front", "line": "Lunging forward mid-thrust."},
        {"name": "back_idle", "direction": "back", "line": "Seen from directly behind, sword lowered."},
    ],
}


def finished(app, started, tries: int = 720) -> dict:
    for _ in range(tries):
        job = app.ask(f"/api/job?id={started['id']}")[1]
        if job["done"]:
            return job
        time.sleep(0.25)
    raise AssertionError("the run never finished")


def test_a_unit_is_drawn_anchor_first_and_the_rest_matched_to_it(repo, lab, tmp_path):
    """The whole point of a unit: one sprite is drawn properly and the others are told to look like it, so
    ninety of these end up looking like one game rather than ninety separate commissions."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        status, started = app.ask("/api/unit", SOLDIER)
        assert status == 200 and started["cost"] == 6 + 2, "one mythic anchor, two epic after it"
        job = finished(app, started)
        assert not job["error"] and [s["status"] for s in job["steps"]] == ["drawn"] * 3, job

        first, *rest = lab.sent("/generate")
        assert first["quality"] == "mythic" and "style_reference_id" not in first
        assert first["direction"] == "front" and first["height"] == 128
        assert (first["detail"], first["max_colours"], first["outline_thickness"]) == (2, 24, 1)
        assert all(b["style_reference_id"] == "sl-one" and b["quality"] == "epic" for b in rest), rest
        assert all("direction" not in b for b in rest), "SpriteLab ignores direction beside a reference"
        assert all("width" not in b for b in lab.sent("/generate")), "width would force the square canvas"
        assert lab.sent("/generate")[2]["prompt"].endswith("Seen from directly behind, sword lowered.")

        drawn = app.ask("/api/sprites")[1]
        assert [s["state"] for s in drawn["sprites"]][::-1] == ["front_idle", "front_attack", "back_idle"]
        assert drawn["units"] == [{"unit": "Soldier", "count": 3,
                                   "states": ["front_idle", "front_attack", "back_idle"],
                                   "at": drawn["units"][0]["at"]}]
        assert drawn["anchor"]["state"] == "front_idle", "the first sprite becomes the style anchor"
        assert drawn["sprites"][0]["width"] == 4, "the PNG's own dimensions are read out of it and kept"


def test_a_unit_comes_out_as_a_folder_of_pngs_in_a_zip(repo, lab, tmp_path):
    """What the game asked for: Soldier/front_idle.png and friends, ready to drop into sprite_assets/."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        finished(app, app.ask("/api/unit", SOLDIER)[1])
        code, blob = app.ask("/api/unit.zip?unit=Soldier")
        assert code == 200
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            assert sorted(z.namelist()) == ["Soldier/back_idle.png", "Soldier/front_attack.png",
                                            "Soldier/front_idle.png"]
            assert z.read("Soldier/front_idle.png")[:8] == b"\x89PNG\r\n\x1a\n"
        assert app.ask("/api/unit.zip?unit=Nobody")[0] == 404


def test_a_state_that_fails_stops_the_run_instead_of_spending_the_rest(repo, lab, tmp_path):
    """Credits are money. A refusal halfway through must not be followed by two more calls."""
    lab.refuse_on = "Lunging forward"
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        job = finished(app, app.ask("/api/unit", SOLDIER)[1])
        assert job["code"] == "insufficient_purchased_credits", job
        assert [s["status"] for s in job["steps"]] == ["drawn", "failed", "waiting"]
        assert len(lab.sent("/generate")) == 2, "it stopped at the refusal"
        assert app.ask("/api/sprites")[1]["count"] == 1, "and kept the one that worked"


def test_retuning_a_sprite_costs_nothing_and_replaces_its_pixels(repo, lab, tmp_path):
    """/resize re-runs SpriteLab's own pipeline: no model call, no credit. The dimensions go back unchanged
    so the colour count and outline can be argued with after the fact, for free."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        app.ask("/api/generate", {"prompt": "a goblin", "height": 128})
        sprite = app.ask("/api/sprites")[1]["sprites"][0]

        status, done = app.ask("/api/retune", {"id": sprite["id"], "max_colours": 12,
                                               "outline_thickness": 2})
        assert status == 200 and done["max_colours"] == 12, done
        asked = lab.sent("/resize")[0]
        assert asked["sprite_id"] == "sl-one" and (asked["width"], asked["height"]) == (4, 4)

        after = app.ask("/api/sprites")[1]["sprites"][0]
        assert after["settings"]["max_colours"] == 12 and after["settings"]["outline_thickness"] == 2
        assert after["retuned_at"], "and the record says it was redone"


def test_a_device_can_keep_its_sprites_off_github(repo, lab, tmp_path):
    """Ninety units is 360 files and 360 commits on every push. A leading dot is what datasync already
    refuses to carry, so the same record kept under a dotted name simply stays here."""
    data = tmp_path / "data"
    with Running(repo, data, lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        app.ask("/api/generate", {"prompt": "one that travels"})
        assert app.ask("/api/settings", {"sync_sprites": False})[1]["sync_sprites"] is False
        app.ask("/api/generate", {"prompt": "one that stays here"})

        listed = app.ask("/api/sprites")[1]["sprites"]
        assert {s["prompt"]: s["travels"] for s in listed} == {"one that travels": True,
                                                               "one that stays here": False}
        assert app.ask("/api/unit.zip?unit=Soldier")[0] == 404

    out = subprocess.run([PY, "datasync.py", "status"], cwd=repo / "app", text=True, capture_output=True,
                         env={**os.environ, "APP_DATA_DIR": str(data), "DEVICE_NAME": "drawing-laptop"})
    travelling = json.loads(out.stdout)["to_push"]
    assert sum(p.startswith("sprites/") for p in travelling) == 1, travelling
    assert not any("/." in p for p in travelling), "the dotted record is not carried"


# --------------------------------------------------------------------------------- 9. files for the game
def png_with_margin(width: int = 6, height: int = 10) -> bytes:
    """A 2-wide, 4-tall red block with three empty rows under it and unequal room to the sides."""
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
    rows = b""
    for y in range(height):
        row = bytearray(4 * width)
        for x in range(width):
            if 1 <= x <= 2 and 3 <= y <= 6:
                row[4 * x:4 * x + 4] = (200, 30, 30, 255)
        rows += b"\x00" + bytes(row)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def alpha_rows(png: bytes) -> list:
    """Which pixels are opaque, row by row, read back through the app's own decoder."""
    import tempfile
    with tempfile.TemporaryDirectory() as scratch:           # importing app makes its data folder exist
        out = subprocess.run([PY, "-c", "import sys, json, app; w, h, rows = app.png_decode(sys.stdin.buffer.read());"
                              " print(json.dumps([[bool(a) for a in r[3::4]] for r in rows]))"],
                             cwd=os.path.join(HERE, "app"), input=png, capture_output=True, check=True,
                             env={**os.environ, "APP_DATA_DIR": scratch})
    return json.loads(out.stdout)


def test_cropping_puts_the_feet_on_the_floor_of_a_square(repo, lab, tmp_path):
    """The frame the game wants: square, side = the sprite's height, art centred, lowest pixel on the
    bottom edge. Three empty rows under the feet go away; the art moves down, nothing is clipped."""
    lab.png = png_with_margin()
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        app.ask("/api/generate", {"prompt": "a goblin", "height": 10})
        before = app.ask("/api/sprites")[1]["sprites"][0]
        assert (before["width"], before["height"]) == (6, 10) and not before.get("cropped")

        status, done = app.ask("/api/crop", {})
        assert status == 200 and [c["side"] for c in done["cropped"]] == [10], done
        after = app.ask("/api/sprites")[1]["sprites"][0]
        assert (after["width"], after["height"]) == (10, 10) and after["cropped"] is True

        grid = alpha_rows(app.ask(f"/api/sprite.png?id={after['id']}")[1])
        assert len(grid) == 10 and all(len(r) == 10 for r in grid)
        assert grid[9] == [False] * 4 + [True] * 2 + [False] * 4, "feet on the bottom row, centred"
        assert grid[6] == grid[9] and not any(grid[5]), "four rows of art, nothing above it"
        assert app.ask("/api/crop", {})[1]["cropped"] == [], "a second pass finds nothing left to do"

        # a retune fetches SpriteLab's full canvas again; the crop is put back
        app.ask("/api/retune", {"id": after["id"], "max_colours": 8})
        again = app.ask("/api/sprites")[1]["sprites"][0]
        assert (again["width"], again["height"]) == (10, 10) and again["cropped"] is True


def test_export_writes_the_game_folder_and_a_zip_beside_the_data(repo, lab, tmp_path):
    """Soldier/front_idle.png on disk where the file manager can open it — beside data/, never inside it,
    because PNG files in the data folder would sync as binaries. The zip holds the same tree."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        finished(app, app.ask("/api/unit", SOLDIER)[1])
        app.ask("/api/generate", {"prompt": "a loose goblin"})
        finished(app, app.ask("/api/unit", {**SOLDIER, "states": SOLDIER["states"][:1]})[1])  # re-roll

        status, out = app.ask("/api/export", {"kind": "folder", "open": False})
        assert status == 200 and out["folder"] == str(tmp_path / "exports"), out
        written = sorted(str(p.relative_to(tmp_path / "exports")) for p in (tmp_path / "exports").rglob("*.png"))
        assert written[:2] == ["Soldier/back_idle.png", "Soldier/front_attack.png"], written
        assert "Soldier/front_idle.png" in written and "Soldier/front_idle-2.png" in written, \
            "a re-rolled state keeps the clean name for the newest and numbers the older one"
        assert any(w.startswith("sprites/a-loose-goblin-") for w in written), written
        assert not list((tmp_path / "data").rglob("*.png")), "nothing binary lands in the synced folder"

        status, out = app.ask("/api/export", {"kind": "zip", "open": False})
        assert status == 200 and out["zip"].startswith(str(tmp_path / "exports"))
        with zipfile.ZipFile(out["zip"]) as z:
            assert sorted(z.namelist()) == sorted(written)


# --------------------------------------------------------------------------------- 9. a laptop behind a proxy
def self_signed(tmp_path) -> tuple:
    """A certificate no store trusts — which is what a corporate proxy's re-signed GitHub looks like to
    Python on the laptop it was pushed to."""
    key_file, cert_file = str(tmp_path / "key.pem"), str(tmp_path / "cert.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key_file,
                    "-out", cert_file, "-days", "2", "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
    return key_file, cert_file


@pytest.fixture()
def https_lab(tmp_path):
    """The same stub SpriteLab, served over HTTPS with a certificate the app has no reason to trust."""
    stub = Lab()
    stub.start()
    key_file, cert_file = self_signed(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    stub._srv.socket = context.wrap_socket(stub._srv.socket, server_side=True)
    stub.cert_file = cert_file
    yield stub
    stub.stop()


def test_a_corporate_proxy_is_named_and_can_be_worked_around_per_device(repo, https_lab, tmp_path):
    """Korbi's laptop: CERTIFICATE_VERIFY_FAILED on every call. The app says what that is and where the
    switch is, the switch fixes it on that device only, and a CA file is the clean alternative."""
    data = tmp_path / "data"
    api = f"https://127.0.0.1:{https_lab.port}/api/v1"
    with Running(repo, data, api) as app:
        status, body = app.ask("/api/key", {"key": https_lab.key})
        assert (status, body["code"]) == (503, "certificate"), body
        assert "Trust this network" in body["error"] and ".ca-bundle.pem" in body["error"]
        assert not (data / ".spritelab-key").exists(), "a key that could not be checked is not kept"

        assert app.ask("/api/settings", {"certificates": "trust-network"})[1]["certificates"] == "trust-network"
        status, body = app.ask("/api/key", {"key": https_lab.key})
        assert status == 200 and body["credits"] == 400, body
        assert app.ask("/api/generate", {"prompt": "a knight"})[0] == 200, "and the sprite comes through"

        assert app.ask("/api/settings", {"certificates": "verify"})[1]["certificates"] == "verify"
        assert app.ask("/api/credits")[0] == 503, "back to verifying, back to failing"
        shutil.copy(https_lab.cert_file, data / ".ca-bundle.pem")
        assert app.ask("/api/credits")[1]["credits"] == 399, "the proxy's root in .ca-bundle.pem is enough"

    kept = json.loads((data / ".settings.json").read_text())
    assert kept["certificates"] == "verify"
    out = subprocess.run([PY, "datasync.py", "status"], cwd=repo / "app", text=True, capture_output=True,
                         env={**os.environ, "APP_DATA_DIR": str(data), "DEVICE_NAME": "drawing-laptop"})
    travelling = json.loads(out.stdout)["to_push"]
    assert not any(p.startswith(".") for p in travelling), "neither the setting nor the bundle travels"


def test_the_key_panel_says_what_it_was_handed(repo, lab, tmp_path):
    """The field hides the paste. A GitHub token in it, or a stale SpriteLab key, has to be named as such —
    "Invalid or revoked API key" on its own sent Korbi to check the wrong website."""
    data = tmp_path / "data"
    with Running(repo, data, lab.api) as app:
        status, body = app.ask("/api/key", {"key": "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuv"})
        assert status == 400 and body["code"] == "not_a_spritelab_key"
        assert "GitHub token" in body["error"] and "sl_live_" in body["error"], body
        assert not lab.calls, "nothing that is not shaped like a key is sent anywhere"

        status, body = app.ask("/api/key", {"key": "sl_live_0000000000000000000000000000dead"})
        assert status == 401 and body["code"] == "auth_invalid"
        assert "sl_live_…dead" in body["error"] and "40 characters" in body["error"], body
        assert not (data / ".spritelab-key").exists(), "a rejected key is not kept"

        assert app.ask("/api/key", {"key": lab.key})[1]["keyed"] is True


# --------------------------------------------------------------------------------- 10. desktop 2, behind a proxy
def test_a_laptop_behind_a_proxy_can_take_the_switch_and_reach_github(repo, tmp_path):
    """Korbi's second desktop: every GitHub call died on CERTIFICATE_VERIFY_FAILED before the token was
    even looked at. The launcher now says what that is, offers the switch, and — taken — downloads the
    release, syncs the data through datasync's own process, and never asks again."""
    hub = Hub(cert=self_signed(tmp_path))
    hub.start()
    try:
        hub.add_release("v0.1", build(repo, "v0.1"), asset=False)
        device = device_with(repo, tmp_path / "laptop2")
        home = tmp_path / "home"

        # first run: the token is right, the network is not; answered "yes" to the offer
        run = launch(device, home, "--smoke", hub=hub, token="", typed="t0k3n\nyes\n")
        assert "cannot verify" in run.stdout, run.stdout
        assert "token accepted" in run.stdout and "found v0.1 from GitHub" in run.stdout, run.stdout
        assert "smoke: serving" in run.stdout, run.stdout
        assert json.loads((home / "data" / ".settings.json").read_text())["certificates"] == "trust-network"
        assert (home / "token.txt").read_text().strip() == "t0k3n", "and the token is kept"
        assert "repo-data/devices.json" in hub.contents, "the push at the end went through datasync's process"

        # second run: nothing to ask, nothing to explain
        again = launch(device, home, "--smoke", hub=hub, token="")
        assert "cannot verify" not in again.stdout and "GitHub token for" not in again.stdout, again.stdout
        assert "smoke: serving" in again.stdout, again.stdout

        # the switch and the token stay on the device: neither is in what travelled
        assert not any(name.startswith("repo-data/.") for name in hub.contents), sorted(hub.contents)
    finally:
        hub.stop()


def test_declining_the_switch_leaves_the_laptop_exactly_as_before(repo, tmp_path):
    """"No" means the old behaviour: no token kept, no setting written, the zip in Downloads runs."""
    hub = Hub(cert=self_signed(tmp_path))
    hub.start()
    try:
        hub.add_release("v0.1", build(repo, "v0.1"), asset=False)
        downloads = tmp_path / "Downloads"
        downloads.mkdir()
        (downloads / f"{SLUG}-v0.1.zip").write_bytes(build(repo, "v0.1"))
        home = tmp_path / "home"
        run = launch(device_with(repo, tmp_path / "laptop2"), home, "--smoke", "--downloads", str(downloads),
                     hub=hub, token="", typed="t0k3n\nno\n\n")
        assert "cannot verify" in run.stdout and "carrying on without GitHub" in run.stdout, run.stdout
        assert f"found v0.1 from {SLUG}-v0.1.zip" in run.stdout and "smoke: serving" in run.stdout, run.stdout
        assert not (home / "data" / ".settings.json").exists() and not (home / "token.txt").exists()
    finally:
        hub.stop()


# --------------------------------------------------------------------------------- 11. presets, and the page itself
def test_a_preset_is_everything_but_the_words(repo, lab, tmp_path):
    """Omen is built in; a tab's settings can be saved under a name; a saved one travels; a deleted one is
    a tombstone. Drawing from a preset goes through the same routes as drawing by hand."""
    data = tmp_path / "data"
    with Running(repo, data, lab.api) as app:
        listed = app.ask("/api/presets")[1]["presets"]
        assert [p["name"] for p in listed] == ["Omen", "Omen · rooted"] and listed[0]["builtin"] and listed[0]["mode"] == "unit"
        assert [s["name"] for s in listed[0]["states"]] == ["attack_S", "attack_SW", "attack_W", "attack_NW", "attack_N",
                                                             "attack_NE", "attack_E", "attack_SE", "front_idle", "back_idle"], \
            "ten: eight facings by compass, two idles"

        status, body = app.ask("/api/presets", {"name": "Goblins", "mode": "sprite",
                                                "settings": {"height": 64, "max_colours": 16, "quality": "epic",
                                                             "direction": "front", "bogus": 1}})
        assert status == 200 and body["preset"]["slug"] == "goblins", body
        assert body["preset"]["settings"] == {"height": 64, "max_colours": 16, "quality": "epic", "direction": "front"}
        assert [p["name"] for p in body["presets"]] == ["Omen", "Omen · rooted", "Goblins"], "built-ins first, then saved"
        assert (data / "presets" / "goblins.json").exists(), "one file per preset"

        assert app.ask("/api/presets", {"name": "Empty unit", "mode": "unit", "states": []})[0] == 400
        assert app.ask("/api/presets", {"name": "", "mode": "sprite"})[0] == 400

        app.ask("/api/key", {"key": lab.key})
        request = {"mode": "sprite", "prompt": "a goblin", **body["preset"]["settings"]}
        assert app.ask("/api/generate", request)[0] == 200
        sent = lab.sent("/generate")[-1]
        assert (sent["height"], sent["max_colours"], sent["direction"]) == (64, 16, "front")

        assert [p["name"] for p in app.ask("/api/presets/delete", {"slug": "goblins"})[1]["presets"]] == ["Omen", "Omen · rooted"]
        kept = json.loads((data / "presets" / "goblins.json").read_text())
        assert kept["deleted"] is True, "a tombstone, so the next pull does not bring it back"

    out = subprocess.run([PY, "datasync.py", "status"], cwd=repo / "app", text=True, capture_output=True,
                         env={**os.environ, "APP_DATA_DIR": str(data), "DEVICE_NAME": "drawing-laptop"})
    assert "presets/goblins.json" in json.loads(out.stdout)["to_push"], "presets travel"


def test_turning_the_sync_on_carries_the_sprites_already_here(repo, lab, tmp_path):
    """Laptop 3: sprites drawn with the switch off are private files. 'Push my sprites' has to mean those."""
    data = tmp_path / "data"
    with Running(repo, data, lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        app.ask("/api/settings", {"sync_sprites": False})
        for prompt in ("a goblin", "a knight"):
            app.ask("/api/generate", {"prompt": prompt})
        view = app.ask("/api/sprites")[1]["sync"]
        assert (view["travelling"], view["private"], view["linked"]) == (0, 2, False)

        body = app.ask("/api/settings", {"sync_sprites": True})[1]
        assert body["moved"] == 2, body
        view = app.ask("/api/sprites")[1]["sync"]
        assert (view["travelling"], view["private"]) == (2, 0)
        assert all(s["travels"] for s in app.ask("/api/sprites")[1]["sprites"])
        assert not any(n.startswith(".") for n in os.listdir(data / "sprites") if n.endswith(".json"))


NODE = shutil.which("node")
JSDOM = NODE and subprocess.run([NODE, "-e", "require('jsdom')"], capture_output=True,
                                cwd=os.path.dirname(os.path.abspath(__file__))).returncode == 0


@pytest.mark.skipif(not JSDOM, reason="node with jsdom is not installed on this machine")
def test_the_page_boots_and_lists_what_is_on_disk(repo, lab, tmp_path):
    """v0.2 shipped a page whose startup threw before it ever asked for the sprites, so every laptop showed
    'Nothing drawn yet' over a folder full of them. This boots the real page in jsdom against the app and
    clicks through every tab, the View ribbon, a tile, and the preset flow. Any uncaught error fails it."""
    data = tmp_path / "data"
    with Running(repo, data, lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        app.ask("/api/generate", {"prompt": "a soldier"})
        app.ask("/api/generate", {"prompt": "a goblin"})
        goblin = app.ask("/api/sprites")[1]["sprites"][0]
        app.ask("/api/sprite/rename", {"id": goblin["id"], "unit": "Goblin", "state": "attack_S"})   # one unit, one version
        run = subprocess.run([NODE, os.path.join(HERE, "tests", "page_boot.js"),
                              f"http://127.0.0.1:{app.port}", "--walk"],
                             text=True, capture_output=True, timeout=120, cwd=HERE)
        assert run.returncode == 0, run.stdout + run.stderr
        report = json.loads(run.stdout.strip().splitlines()[-1])
        assert report["errors"] == [], report
        assert report["tiles"] == 2 and report["empty_shown"] is False, report
        assert report["draw_label"] == "Draw it 1 CR" and report["unit_draw"] == "Draw the unit 9 CR", report
        assert report["tabs"] == ["sprite", "micro", "pack", "unit", "preset"] and report["ribbons"] == ["spritelab", "studio", "view"]
        assert "a unit of 10 states" in report["preset_says"], report["preset_says"]
        assert report["sheet_open"] and report["sheet_closed"], report
        assert any(p.startswith("Goblins") for p in report["presets"]), report["presets"]
        assert report["omen_rows"] == 10 and report["omen_colours"] == "24", report
        assert report["extracted"]["prompt"] == "A huge ogre with a club — big, and mean." and \
            report["extracted"]["rows"] == ["attack_S:front", "attack_SW:angled", "attack_W:left", "attack_NW:angled",
                                            "attack_N:back", "attack_NE:angled", "attack_E:right", "attack_SE:angled",
                                            "front_idle:front"], report["extracted"]
        assert report["ref_draw"] == "Draw the rotation 6 CR", report   # eight facings at epic, the Omen default
        assert report["from_sprite"]["mode"] == "preset" and report["from_sprite"]["picked"] == "unsaved", report
        assert report["rotation_no_cap"] == {"count": "495 characters", "draw_disabled": False}, \
            "in the rotation flow the description stands alone: no cap, nothing disabled"
        assert report["over"]["draw_disabled"] and "over" in report["over"]["count"], "a plain sprite still has the cap"
        assert report["rows"] == ["Goblin", "Other"] and report["search_tiles"] == 1, report
        assert report["editor_open"] and report["editor_cell"] == [8, 8] and report["editor_undo"] == [4, 4], report
        assert report["editor_saved"] == "Saved." and report["editor_closed"], report
        assert report["pick_returns"] == {"bound": "pick", "during": "pick", "after": "erase",
                                          "colour": [200, 40, 40, 255]}, report["pick_returns"]
        assert report["rotation_rows"] == ["attack_S<-rotate:S", "attack_SW<-rotate:SW", "attack_W<-rotate:W",
                                           "attack_NW<-rotate:NW", "attack_N<-rotate:N", "attack_NE<-rotate:NE",
                                           "attack_E<-rotate:E", "attack_SE<-rotate:SE",
                                           "front_idle<-attack_S", "back_idle<-attack_N"], report["rotation_rows"]
        assert report["rotation_draw"].startswith("Draw the rotation"), report["rotation_draw"]
        assert report["rotation_count"].endswith(" characters") and "/" not in report["rotation_count"], report["rotation_count"]
        assert report["panel_docked"] is True, "the panel sits inside the version's row"
        assert report["hash_import"] == {"rows": 1, "view_open": True, "box_open": True, "ticked": [True]}, report["hash_import"]
        assert len(report["rotation_rows"]) == 10, "a pasted attack_S lands on the attack_S row, not beside it"
        assert not report["under"]["draw_disabled"] and report["under"]["count"] == "24 characters", report["under"]


# --------------------------------------------------------------------------------- 12. finding what went missing
def test_records_written_beside_the_code_are_found_and_adopted(repo, lab, tmp_path, monkeypatch):
    """The app started without the launcher writes data/ beside its own code. 'Find sprites' has to name
    that folder, and Adopt has to copy the records into the real one without touching the originals."""
    home = tmp_path / "home"
    stray = home / "versions" / "v0.5" / "data" / "sprites"
    stray.mkdir(parents=True)
    (stray / "s20260906-120000000-strayaaa.json").write_text(json.dumps(
        {"id": "s20260906-120000000-strayaaa", "prompt": "a lost soldier", "mode": "sprite",
         "image_b64": base64.b64encode(png_bytes()).decode(), "created_at": "2026-09-06T12:00:00",
         "settings": {}, "width": 4, "height": 4}))
    (stray / "not-a-record.json").write_text('{"nothing": true}')
    data = home / "data"
    with Running(repo, data, lab.api) as app:
        found = app.ask("/api/find")[1]
        assert found["here"] == 0 and found["folder"] == str(data / "sprites")
        assert [(os.path.normpath(f["folder"]), f["records"]) for f in found["elsewhere"]] == [(str(stray), 1)]

        done = app.ask("/api/adopt", {"folder": str(stray)})[1]
        assert (done["adopted"], done["already_here"]) == (1, 0), done
        assert app.ask("/api/sprites")[1]["sprites"][0]["prompt"] == "a lost soldier"
        assert (stray / "s20260906-120000000-strayaaa.json").exists(), "copied, not moved"
        assert app.ask("/api/adopt", {"folder": str(stray)})[1]["already_here"] == 1, "a second adopt is a no-op"
        assert app.ask("/api/adopt", {"folder": str(tmp_path)})[0] == 400


def test_pngs_and_spritelab_ids_come_in_as_records(repo, lab, tmp_path):
    """The two other ways back: PNG files from anywhere, and ids SpriteLab still holds."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        done = app.ask("/api/import", {"unit": "Soldier", "files": [
            {"name": "front_idle.png", "b64": base64.b64encode(png_bytes()).decode()},
            {"name": "notes.txt", "b64": base64.b64encode(b"hello").decode()}]})[1]
        assert [s["state"] for s in done["sprites"]] == ["front_idle"] and done["refused"] == ["notes"]
        assert app.ask("/api/unit.zip?unit=Soldier")[0] == 200, "an imported unit exports like a drawn one"

        assert app.ask("/api/fetch", {"ids": ["sl-one"]})[1]["failed"][0]["why"].startswith("No SpriteLab key")
        app.ask("/api/key", {"key": lab.key})
        done = app.ask("/api/fetch", {"ids": ["sl-one", "../x"]})[1]
        assert [s["spritelab_id"] for s in done["sprites"]] == ["sl-one"], done
        assert done["failed"] == [{"id": "../x", "why": "not a SpriteLab id"}]


# --------------------------------------------------------------------------------- 13. a preset from a sprite
def test_a_unit_can_be_turned_back_into_a_preset(repo, lab, tmp_path):
    """Use as preset: everything the unit was made with — each state's own line and facing, the anchor's
    id to match, the base description — even though the records carry the joined prompt."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        finished(app, app.ask("/api/unit", SOLDIER)[1])
        any_state = next(s for s in app.ask("/api/sprites")[1]["sprites"] if s["state"] == "back_idle")
        got = app.ask(f"/api/preset-from?id={any_state['id']}")[1]["preset"]
        assert got["mode"] == "unit" and got["unit"] == "Soldier" and got["transient"] is True
        assert got["prompt"] == SOLDIER["prompt"]
        assert [(s["name"], s["direction"], s["line"]) for s in got["states"]] == [
            (s["name"], s["direction"], s["line"]) for s in SOLDIER["states"]]
        assert got["reference_id"] == "sl-one", "the id of the anchor, not of the sprite pressed"
        assert got["anchor_quality"] == "mythic"
        assert (got["settings"]["max_colours"], got["settings"]["outline_thickness"]) == (24, 1)

        saved = app.ask("/api/presets", {**got, "name": "Legion"})[1]["preset"]
        assert saved["reference_id"] == "sl-one" and saved["match_anchor"] is False
        assert [s["name"] for s in saved["states"]] == ["front_idle", "front_attack", "back_idle"]

        # a saved Omen sits beside the built-in as "Omen (saved)"; deleting it leaves the built-in alone
        app.ask("/api/presets", {**got, "name": "Omen"})
        names = [p["name"] for p in app.ask("/api/presets")[1]["presets"]]
        assert "Omen (saved)" in names and [p for p in app.ask("/api/presets")[1]["presets"] if p["name"] == "Omen"][0]["builtin"]
        app.ask("/api/presets/delete", {"slug": "omen-saved"})
        assert "Omen (saved)" not in [p["name"] for p in app.ask("/api/presets")[1]["presets"]]



# --------------------------------------------------------------------------------- 14. updating from the page
def test_the_page_can_see_a_newer_release_and_ask_the_launcher_to_start_again(repo, lab, tmp_path):
    """The launcher installs releases at start, so the page can only look, then leave the flag and stop."""
    hub = Hub()
    hub.start()
    try:
        hub.add_release("v0.1", build(repo, "v0.1"))
        hub.add_release("v9.9", build(repo, "v9.9"))
        (repo / "app" / "VERSION").write_text("v0.1\n", encoding="utf-8")
        home = tmp_path / "home"
        linked = {"GH_API": hub.api, "GH_TOKEN": hub.token, "GH_REPO": "me/app", "APP_TRANSPORT": "github",
                  f"{SLUG.upper()}_HOME": str(home)}
        with Running(repo, home / "data", lab.api, linked) as app:
            seen = app.ask("/api/update-check")[1]
            assert (seen["installed"], seen["latest"], seen["newer"]) == ("v0.1", "v9.9", True), seen
            status, body = app.ask("/api/restart", {})
            assert status == 200 and body["restarting"] is True
            app.proc.wait(timeout=20)
        assert (home / "restart.flag").exists(), "the flag is what the launcher acts on"

        with Running(repo, tmp_path / "data2", lab.api, {"APP_TRANSPORT": "direct"}) as app:
            assert app.ask("/api/update-check")[1]["code"] == "not_linked"
            assert app.ask("/api/restart", {})[1]["code"] == "no_launcher", "nothing would come back up"
    finally:
        hub.stop()


def test_the_launcher_starts_again_when_the_page_left_the_flag(repo, tmp_path):
    hub = Hub()
    hub.start()
    try:
        hub.add_release("v0.1", build(repo, "v0.1"))
        home = tmp_path / "home"
        home.mkdir()
        (home / "restart.flag").write_text("the page asked\n")
        run = launch(device_with(repo, tmp_path / "laptop"), home, "--smoke", hub=hub)
        assert run.stdout.count("[1/5]") == 2, "one run, then the restart, then nothing more: " + run.stdout
        assert "starting again" in run.stdout and run.stdout.count("smoke: serving") == 2, run.stdout
        assert not (home / "restart.flag").exists(), "consumed, so a bad run cannot loop"
    finally:
        hub.stop()


# --------------------------------------------------------------------------------- 15. SpriteLab's 500 characters
def test_a_prompt_over_the_cap_is_refused_before_anything_is_spent(repo, lab, tmp_path):
    """"Prompt too long (606 chars; max 500)" came back after the anchor had been paid for. Now the arithmetic
    is done here first — for a unit, description plus each state's line — and nothing is sent."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        status, body = app.ask("/api/generate", {"prompt": "x" * 501})
        assert (status, body["code"]) == (400, "prompt_too_long") and "501 characters" in body["error"], body
        assert app.ask("/api/generate", {"prompt": "x" * 500})[0] == 200, "500 itself is fine"

        base = "A towering champion. " * 22                    # 462 characters after tidying
        status, body = app.ask("/api/unit", {**SOLDIER, "prompt": base, "states": [
            {"name": "front_idle", "direction": "front", "line": "short"},
            {"name": "back_attack", "direction": "back", "line": "Seen from directly behind, a long line " * 2}]})
        assert (status, body["code"]) == (400, "prompt_too_long"), body
        assert "back_attack would be" in body["error"] and "front_idle" not in body["error"], body["error"]
        assert "Cut the description by" in body["error"]
        assert len(lab.sent("/generate")) == 1, "only the 500-character sprite above was ever sent"

        # in the anchor flow only the worded state counts: a long line on a derived state is a merge instruction
        status, body = app.ask("/api/unit", {**SOLDIER, "prompt": base, "states": [
            {"name": "front_attack", "direction": "front", "source": "", "line": "short"},
            {"name": "back_attack", "direction": "back", "source": "front_attack",
             "line": "Seen from directly behind, a long line " * 2}]})
        assert status == 200, body



# --------------------------------------------------------------------------------- 16. pushing to the play repository
def test_a_unit_is_pushed_to_the_play_repo_as_the_game_reads_it(repo, lab, tmp_path):
    """Six sheet names, an id that must exist in UNIT_IDS.txt, one cell size for the whole unit, and the
    manifest touched only when the id is new — all against a stub GitHub standing in for tlo-play."""
    hub = Hub()
    hub.start()
    try:
        hub.contents["sprites/UNIT_IDS.txt"] = b"Axe Warrior\nKrieg\nSoldier\nThe Spinneret\n"
        hub.contents["sprites/manifest.json"] = b'["Soldier"]'
        linked = {"GH_API": hub.api, "GH_TOKEN": hub.token, "GH_REPO": "me/app", "APP_TRANSPORT": "github"}
        with Running(repo, tmp_path / "data", lab.api, linked) as app:
            app.ask("/api/key", {"key": lab.key})
            app.ask("/api/settings", {"game_repo": "me/tlo-play", "game_branch": "gh-pages", "game_path": "sprites"})

            # a unit whose id the game does not know is refused with the nearest ids
            finished(app, app.ask("/api/unit", {**SOLDIER, "unit": "krieg"})[1])
            status, body = app.ask("/api/game/push", {"unit": "krieg"})
            assert status == 400 and "did you mean ['Krieg']" in body["error"], body
            assert not hub.puts, "nothing written when the check fails"

            # the right id, with a state the game does not read and a sprite wider than tall in the mix
            finished(app, app.ask("/api/unit", {**SOLDIER, "unit": "Krieg", "states": SOLDIER["states"] + [
                {"name": "victory_dance", "direction": "front", "line": "Dancing."}]})[1])
            check = app.ask("/api/game/check?unit=Krieg")[1]
            assert check["problems"] == [] and check["in_manifest"] is False, check
            assert [s["filename"] for s in check["sheets"]] == ["front_idle.png", "back_idle.png", "attack_S.png"], \
                "an old front_attack pushes under its compass name"
            assert check["missing"] == ["attack_SW", "attack_W", "attack_NW", "attack_N", "attack_NE", "attack_E", "attack_SE",
                                        "front_death", "back_death"]
            assert check["left_out"] == ["'victory_dance' is not one of the sheets the game reads"]

            done = app.ask("/api/game/push", {"unit": "Krieg"})[1]
            assert done["pushed"] == ["Krieg/front_idle.png", "Krieg/back_idle.png", "Krieg/attack_S.png"]

            # push all: Krieg goes again, a unit the game does not know is skipped with the reason, nothing stops
            app.ask("/api/sprite/rename", {"id": app.ask("/api/sprites")[1]["sprites"][-1]["id"], "unit": "Nobody", "state": "attack_S"})
            started = app.ask("/api/game/push-all", {})[1]
            job = finished(app, started)
            by = {s["name"]: s for s in job["steps"]}
            assert by["Krieg"]["status"] == "pushed 3", by
            assert by["Nobody"]["status"] == "skipped" and "UNIT_IDS.txt" in by["Nobody"]["error"], by
            assert done["manifest_added"] is True and done["cell"] == 4
            assert done["folder_url"].endswith("/me/tlo-play/tree/gh-pages/sprites/Krieg")
            assert {r for r, _, _, _ in hub.puts} == {"me/tlo-play"}, "the play repo, not the app's own"
            assert all(b == "gh-pages" for _, _, b, _ in hub.puts)
            assert json.loads(hub.contents["sprites/manifest.json"]) == ["Soldier", "Krieg"]
            png = hub.contents["sprites/Krieg/front_idle.png"]
            assert png[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", png[16:24]) == (4, 4)

            # a second push of the same unit rewrites the sheets and leaves the manifest alone
            hub.puts.clear()
            done = app.ask("/api/game/push", {"unit": "Krieg"})[1]
            assert done["manifest_added"] is False and len(hub.puts) == 3

            # an id with a space is encoded on the wire and lands under the plain name
            finished(app, app.ask("/api/unit", {**SOLDIER, "unit": "Axe Warrior", "states": SOLDIER["states"][:1]})[1])
            done = app.ask("/api/game/push", {"unit": "Axe Warrior"})[1]
            assert done["pushed"] == ["Axe Warrior/front_idle.png"]
            assert "sprites/Axe Warrior/front_idle.png" in hub.contents

            # the game token: refused unless it can see the play repo; the SpriteLab key is named as such
            assert app.ask("/api/game/token", {"token": "sl_live_x"})[1]["code"] == "not_a_github_token"
            assert app.ask("/api/game/token", {"token": "wrong"})[1]["code"] == "game_token_refused"
            assert app.ask("/api/game/token", {"token": hub.token})[1]["own_token"] is True
    finally:
        hub.stop()


# --------------------------------------------------------------------------------- 17. the three keys, tested for real
def test_each_key_is_tested_for_what_it_will_actually_be_asked_to_do(repo, lab, tmp_path):
    """A GitHub token that can read a repository but not write to it passes the launcher's check and then
    fails every push with a 403. The Keys panel tests writing too, with a dangling blob that leaves nothing
    in the repository, and says which of the two a token can do."""
    hub = Hub()
    hub.start()
    try:
        hub.contents["sprites/UNIT_IDS.txt"] = b"Krieg\\n"
        hub.contents["sprites/manifest.json"] = b"[]"
        home = tmp_path / "home"
        linked = {"GH_API": hub.api, "GH_TOKEN": "read-only", "GH_REPO": "me/app", "APP_TRANSPORT": "github",
                  f"{SLUG.upper()}_HOME": str(home)}
        with Running(repo, home / "data", lab.api, linked) as app:
            app.ask("/api/settings", {"game_repo": "me/tlo-play"})
            seen = app.ask("/api/keys")[1]
            assert seen["spritelab"]["set"] is False and seen["github"]["source"] == "session"
            assert seen["game"]["own"] is False and seen["game"]["repo"] == "me/tlo-play"

            r = app.ask("/api/keys/test", {"which": "spritelab"})[1]
            assert r["ok"] is False and r["code"] == "no_key"
            app.ask("/api/key", {"key": lab.key})
            r = app.ask("/api/keys/test", {"which": "spritelab"})[1]
            assert r["ok"] is True and r["credits"] == 400 and r["tier"] == "ranger"

            r = app.ask("/api/keys/test", {"which": "github"})[1]
            assert (r["sees"], r["writes"], r["ok"]) == (True, False, False), r
            assert "cannot write" in r["error"] or "not write" in r["error"], r["error"]

            status, body = app.ask("/api/keys/github", {"token": "read-only"})
            assert status == 400 and body["writes"] is False, "a read-only token is not accepted as a fix"
            assert app.ask("/api/keys/github", {"token": "sl_live_x"})[1]["code"] == "not_a_github_token"
            body = app.ask("/api/keys/github", {"token": hub.token})[1]
            assert (body["set"], body["sees"], body["writes"]) == (True, True, True), body
            assert (home / "token.txt").read_text().strip() == hub.token, "where the launcher reads it next start"
            r = app.ask("/api/keys/test", {"which": "github"})[1]
            assert r["ok"] is True, "and this session uses it at once"
            assert app.ask("/api/sync/push", {})[0] == 200, "so the sync that was 403 now goes"

            r = app.ask("/api/keys/test", {"which": "game"})[1]
            assert r["ok"] is True and r["ids_known"] == 1 and r["manifest"] == 0, r

            app.ask("/api/keys/github", {"token": ""})
            assert app.ask("/api/keys")[1]["github"]["set"] is False and not (home / "token.txt").exists()
    finally:
        hub.stop()


# --------------------------------------------------------------------------------- 18. the editor's back end
def rgba_of(app, sprite_id: str) -> tuple:
    body = app.ask(f"/api/sprite/pixels?id={sprite_id}")[1]
    return body, base64.b64decode(body["rgba_b64"])


def test_pixels_go_out_raw_and_come_back_as_the_sprite(repo, lab, tmp_path):
    """The browser edits RGBA; this end is the codec. Save keeps the sprite, Save as new makes a sibling,
    Retune refuses to throw edits away, Revert fetches SpriteLab's copy back."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        finished(app, app.ask("/api/unit", {**SOLDIER, "states": SOLDIER["states"][:1]})[1])
        sprite = app.ask("/api/sprites")[1]["sprites"][0]

        meta, raw = rgba_of(app, sprite["id"])
        assert (meta["width"], meta["height"], len(raw)) == (4, 4, 64) and meta["revertable"] is True
        assert raw[:4] == bytes((200, 40, 40, 255)), "the stub's red pixel, as RGBA"

        edited = bytearray(raw)
        edited[0:4] = (0, 0, 255, 255)                          # top-left goes blue
        status, body = app.ask("/api/sprite/pixels", {"id": sprite["id"], "width": 4, "height": 4,
                                                      "rgba_b64": base64.b64encode(bytes(edited)).decode()})
        assert status == 200 and body["sprite"]["edited"] is True and body["as_new"] is False, body
        meta, back = rgba_of(app, sprite["id"])
        assert back[:4] == bytes((0, 0, 255, 255)) and meta["edited"] is True
        assert app.ask(f"/api/sprite.png?id={sprite['id']}")[1][:8] == b"\x89PNG\r\n\x1a\n"

        status, body = app.ask("/api/sprite/pixels", {"id": sprite["id"], "width": 4, "height": 4, "rgba_b64": "AAAA"})
        assert status == 400 and body["code"] == "bad_pixels"

        status, body = app.ask("/api/retune", {"id": sprite["id"], "max_colours": 8})
        assert (status, body["code"]) == (409, "edited"), "retune would discard the edit — refused"
        assert app.ask("/api/retune", {"id": sprite["id"], "max_colours": 8, "discard_edits": True})[0] == 200
        assert app.ask("/api/sprites")[1]["sprites"][0].get("edited") is None, "and the edit flag is gone"

        body = app.ask("/api/sprite/pixels", {"id": sprite["id"], "width": 4, "height": 4,
                                              "rgba_b64": base64.b64encode(bytes(edited)).decode(),
                                              "as_new": True, "state": "front_idle_v2"})[1]
        assert body["as_new"] is True and body["sprite"]["state"] == "front_idle_v2"
        assert body["sprite"]["edited_from"] == sprite["id"] and body["sprite"]["unit"] == "Soldier"
        assert app.ask("/api/sprites")[1]["count"] == 2

        app.ask("/api/sprite/pixels", {"id": sprite["id"], "width": 4, "height": 4,
                                       "rgba_b64": base64.b64encode(bytes(edited)).decode()})
        body = app.ask("/api/sprite/revert", {"id": sprite["id"]})[1]
        assert body["sprite"].get("edited") is None and body["sprite"]["reverted_at"]
        _, back = rgba_of(app, sprite["id"])
        assert back[:4] == bytes((200, 40, 40, 255)), "SpriteLab's copy again"

        # an imported sprite has no SpriteLab copy: the first edit keeps the original for Revert
        made = app.ask("/api/import", {"files": [{"name": "loose.png", "b64": base64.b64encode(png_bytes()).decode()}]})[1]
        loose = made["sprites"][0]["id"]
        assert rgba_of(app, loose)[0]["revertable"] is False
        app.ask("/api/sprite/pixels", {"id": loose, "width": 4, "height": 4,
                                       "rgba_b64": base64.b64encode(bytes(edited)).decode()})
        assert rgba_of(app, loose)[0]["revertable"] is True
        app.ask("/api/sprite/revert", {"id": loose})
        assert rgba_of(app, loose)[1][:4] == bytes((200, 40, 40, 255))



@pytest.mark.skipif(not NODE, reason="node is not installed on this machine")
def test_every_editor_operation_holds_on_a_tiny_document():
    """The pixel model — pencil, brush, mirror, line, rect, fill, replace, flips, rotation, nudge, bounds,
    feet-on-floor, recanvas, palette, base64 — checked headless; the canvas only paints what this computes."""
    run = subprocess.run([NODE, os.path.join(HERE, "tests", "pixels_test.js")], text=True, capture_output=True,
                         timeout=60, cwd=HERE)
    assert run.returncode == 0 and "pixels: ok" in run.stdout, run.stdout + run.stderr


# --------------------------------------------------------------------------------- 20. transforms of an anchor
def test_an_instruction_against_an_anchor_goes_through_the_route_chosen(repo, lab, tmp_path):
    """Three SpriteLab routes take an image and words; which one is 'smart transform' is what these find
    out. Each lands its results under the anchor's unit with the state name given; animate lands a strip
    the game can read plus its frames."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        finished(app, app.ask("/api/unit", {**SOLDIER, "states": SOLDIER["states"][:1]})[1])
        anchor_sprite = app.ask("/api/sprites")[1]["sprites"][0]

        started = app.ask("/api/transform", {"id": anchor_sprite["id"], "instruction": "Change pose: mid-swing",
                                             "method": "animate", "state": "front_attack", "frames": 3})[1]
        assert started["cost"] == 20
        job = finished(app, started)
        assert not job["error"], job
        sent = lab.sent("/animate")[0]
        assert sent["prompt"] == "Change pose: mid-swing" and sent["frames"] == 3 and sent["image_b64"]
        made = {s["state"]: s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("transform") == "animate"}
        assert set(made) == {"front_attack@3", "front_attack", "front_attack_f2", "front_attack_f3"}, set(made)
        strip = made["front_attack@3"]
        assert strip["frames"] == 3 and strip["width"] == strip["height"] * 3, "square cells, width = height x frames"
        assert all(made[k]["transform_of"] == anchor_sprite["id"] for k in made)

        started = app.ask("/api/transform", {"id": anchor_sprite["id"], "instruction": "Change pose: lunging",
                                             "method": "merge", "state": "front_lunge", "variants": 2})[1]
        assert started["cost"] == 4
        finished(app, started)
        sent = lab.sent("/merge")[0]
        assert sent["apply_as"] == "custom" and sent["instructions"] == "Change pose: lunging" and sent["target_b64"] == sent["donor_b64"]
        lunges = [s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("state") == "front_lunge"]
        assert len(lunges) == 2 and all(s["transform"] == "merge" for s in lunges)

        started = app.ask("/api/transform", {"id": anchor_sprite["id"], "instruction": "same knight, kneeling",
                                             "method": "reskin", "state": "kneel", "variants": 1})[1]
        finished(app, started)
        assert lab.sent("/reskin")[0]["themes"] == ["same knight, kneeling"]

        check = app.ask("/api/game/check?unit=Soldier")
        routes = app.ask("/api/spritelab/routes")[1]
        assert routes["count"] == 3 and any(r["path"] == "/transform" for r in routes["routes"]), "undocumented routes show up"


# --------------------------------------------------------------------------------- 21. the anchor flow
KRIEG_FLOW = {
    "unit": "Krieg", "prompt": "A towering war-champion.", "anchor_quality": "mythic", "versions": 2,
    "height": 128, "detail": 2, "outline_thickness": 1, "max_colours": 24,
    "states": [
        {"name": "front_attack", "direction": "front", "source": "", "line": "mid-swing"},
        {"name": "front_idle", "direction": "front", "source": "front_attack", "line": "standing at the ready"},
        {"name": "back_attack", "direction": "back", "source": "front_attack", "line": "seen from behind, swinging"},
        {"name": "back_idle", "direction": "back", "source": "back_attack", "line": "seen from behind, standing"},
    ],
}


def test_the_anchor_is_drawn_from_the_words_and_the_rest_transformed_from_it(repo, lab, tmp_path):
    """His flow: one attack from the words (two versions to pick from), nothing else spent; then Create
    variants on the chosen one turns it into every other state through /merge, at the unit's quality,
    each from the state it is meant to come from."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        started = app.ask("/api/unit", KRIEG_FLOW)[1]
        assert started["cost"] == 12, "two mythic anchors, nothing else yet"
        job = finished(app, started)
        assert not job["error"], job
        assert [s["status"] for s in job["steps"]] == ["drawn ×2", "waits for Create variants",
                                                        "waits for Create variants", "waits for Create variants"]
        assert len(lab.sent("/generate")) == 2 and all(b["quality"] == "mythic" for b in lab.sent("/generate"))
        assert not lab.sent("/merge"), "nothing derived is spent before a version is chosen"
        anchors = sorted([s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Krieg"], key=lambda s: s["id"])
        assert [s["version"] for s in anchors] == [1, 2] and all(s["variants_plan"] for s in anchors)

        chosen = anchors[1]
        started = app.ask("/api/variants", {"id": chosen["id"]})[1]
        assert started["cost"] == 18, "three merges at mythic, the unit's quality"
        job = finished(app, started)
        assert not job["error"] and [s["status"] for s in job["steps"]] == ["drawn"] * 3, job
        merges = lab.sent("/merge")
        assert [m["instructions"] for m in merges] == ["Change pose: standing at the ready", "Change pose: seen from behind, swinging",
                                                       "Change pose: seen from behind, standing"]
        assert all(m["apply_as"] == "custom" and m["quality"] == "mythic" and m["variants"] == 1 for m in merges)
        assert merges[0]["target_b64"] == merges[1]["target_b64"], "front idle and back attack both start from the anchor"
        assert merges[2]["target_b64"] != merges[0]["target_b64"], "back idle starts from the back attack"

        krieg = {s["state"]: s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Krieg" and s.get("transform")}
        assert set(krieg) == {"front_idle", "back_attack", "back_idle"}
        assert all(v["variant_of"] == chosen["id"] and v["transform"] == "merge" for v in krieg.values())
        assert krieg["back_idle"]["transform_of"] == krieg["back_attack"]["id"]

        assert app.ask("/api/variants", {"id": krieg["front_idle"]["id"]})[1]["code"] == "no_plan"

        omen = next(p for p in app.ask("/api/presets")[1]["presets"] if p["slug"] == "omen")
        assert omen["flow"] == "rotate"
        assert app.ask("/api/unit", {**KRIEG_FLOW, "states": [{"name": "a", "source": "b", "line": "x"}]})[1]["code"] == "bad_states"



# --------------------------------------------------------------------------------- 22. the rotation flow
ROTATE_FLOW = {
    "unit": "Soldier", "prompt": "A rank-and-file foot soldier.", "anchor_quality": "epic", "versions": 1,
    "height": 128, "detail": 2, "outline_thickness": 1, "max_colours": 24, "style_notes": "thick outline",
    "states": [
        {"name": "attack_S", "direction": "front", "source": "rotate:S", "line": "lunging mid-thrust"},
        {"name": "attack_N", "direction": "back", "source": "rotate:N", "line": ""},
        {"name": "attack_SW", "direction": "angled", "source": "rotate:SW", "line": ""},
        {"name": "attack_NW", "direction": "angled", "source": "rotate:NW", "line": ""},
        {"name": "front_idle", "direction": "front", "source": "attack_S", "line": "standing at the ready"},
        {"name": "back_idle", "direction": "back", "source": "attack_N", "line": "seen from behind, standing"},
    ],
}


def test_the_first_request_is_one_rotation_and_the_idles_are_merged_from_it(repo, lab, tmp_path):
    """His first request: front, back, back-attacking-top-left, front-attacking-bottom-left — one /rotate
    with 8 facings, one character. The four facings asked for become those states, the other four are
    kept by compass point, and Create variants merges the idles from the attacks."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        started = app.ask("/api/unit", ROTATE_FLOW)[1]
        assert started["cost"] == 6, "one 8-facing rotation at epic"
        job = finished(app, started)
        assert not job["error"], job
        assert [s["status"] for s in job["steps"]] == ["drawn"] * 4 + ["waits for Create variants"] * 2
        sent = lab.sent("/rotate")[0]
        assert sent["directions"] == 8 and sent["prompt"] == "A rank-and-file foot soldier. lunging mid-thrust", \
            "a line on a rotation state still goes in; the built-in has none"

        # a rotation whose own line is empty gets the description alone — never an idle's line
        bare = {**ROTATE_FLOW, "unit": "Bare", "states": [{**s, "line": "" if s["source"].startswith("rotate:") else s["line"]}
                                                           for s in ROTATE_FLOW["states"]]}
        finished(app, app.ask("/api/unit", bare)[1])
        assert lab.sent("/rotate")[-1]["prompt"] == "A rank-and-file foot soldier."
        assert (sent["height"], sent["detail"], sent["max_colours"], sent["outline_thickness"]) == (128, 2, 24, 1)
        assert sent["style_notes"] == "thick outline" and "mirror_sides" not in sent
        assert not lab.sent("/generate") and not lab.sent("/merge")

        soldier = {s["state"]: s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier"}
        assert set(soldier) == {f"attack_{d}" for d in ("S", "SE", "E", "NE", "N", "NW", "W", "SW")}, set(soldier)
        assert soldier["attack_S"]["facing"] == "S" and soldier["attack_SW"]["facing"] == "SW"
        assert soldier["attack_NW"]["facing"] == "NW" and soldier["attack_S"]["anchor"] is True
        assert len({s["rotation_id"] for s in soldier.values()}) == 1

        started = app.ask("/api/variants", {"id": soldier["attack_SW"]["id"]})[1]
        assert started["cost"] == 4, "two merges at epic, from any frame of the rotation"
        job = finished(app, started)
        assert not job["error"] and [s["status"] for s in job["steps"]] == ["drawn", "drawn"], job
        merges = lab.sent("/merge")
        assert [m["instructions"] for m in merges] == ["Change pose: standing at the ready", "Change pose: seen from behind, standing"]
        after = {s["state"]: s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier"}
        assert after["front_idle"]["transform_of"] == soldier["attack_S"]["id"], "the front idle from the S attack"
        assert after["back_idle"]["transform_of"] == soldier["attack_N"]["id"], "the back idle from the N attack"

        four = {**ROTATE_FLOW, "unit": "Grunt", "states": [s for s in ROTATE_FLOW["states"] if s["source"] in ("rotate:S", "rotate:N")]}
        started = app.ask("/api/unit", four)[1]
        assert started["cost"] == 4 and finished(app, started)["error"] == ""
        assert lab.sent("/rotate")[-1]["directions"] == 4 and lab.sent("/rotate")[-1]["mirror_sides"] is True

        omen = next(p for p in app.ask("/api/presets")[1]["presets"] if p["slug"] == "omen")
        assert omen["flow"] == "rotate" and omen["anchor_quality"] == "epic"
        assert [s["source"] for s in omen["states"]][:8] == [f"rotate:{d}" for d in ("S", "SW", "W", "NW", "N", "NE", "E", "SE")]
        assert [s["source"] for s in omen["states"]][8:] == ["attack_S", "attack_N"]

        # the built-in as it is: one rotation of eight, then two merges — ten sprites, ten credits at epic
        plan = {"unit": "Soldier", "prompt": "A foot soldier.", "anchor_quality": "epic", "versions": 1,
                "height": 128, "states": [{**s} for s in omen["states"]]}
        started = app.ask("/api/unit", plan)[1]
        assert started["cost"] == 6 and len(started["steps"]) == 10
        job = finished(app, started)
        assert [s["status"] for s in job["steps"]] == ["drawn"] * 8 + ["waits for Create variants"] * 2, job
        eight = [s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier" and s.get("batch") == started["id"]]
        assert len(eight) == 8 and {s["state"] for s in eight} == {s["name"] for s in omen["states"][:8]}
        front = next(s for s in eight if s["state"] == "attack_S")
        started = app.ask("/api/variants", {"id": front["id"]})[1]
        assert started["cost"] == 4
        finished(app, started)
        ten = [s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier" and s.get("batch") == front["batch"]]
        assert len(ten) == 10 and {s["state"] for s in ten} >= {"front_idle", "back_idle"}


# --------------------------------------------------------------------------------- 23. versions of a unit
def test_each_run_of_a_unit_is_its_own_version_and_saved_presets_sit_beside_built_ins(repo, lab, tmp_path):
    """Two runs of Soldier are two versions: every record carries its run's batch, the variants inherit
    the anchor's, and the game push and the zip can take one version. A preset saved as 'Omen' no longer
    hides the built-in Omen — it lists beside it as 'Omen (saved)'."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        first = finished(app, app.ask("/api/unit", ROTATE_FLOW)[1])
        second = finished(app, app.ask("/api/unit", ROTATE_FLOW)[1])
        soldier = [s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier"]
        batches = {s["batch"] for s in soldier}
        assert len(batches) == 2 and all(s.get("batch") for s in soldier), "one batch per run"
        newest = max(batches, key=lambda b: min(s["id"] for s in soldier if s["batch"] == b))
        anchor_new = next(s for s in soldier if s["batch"] == newest and s["state"] == "attack_S")
        finished(app, app.ask("/api/variants", {"id": anchor_new["id"]})[1])
        idles = [s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier" and s.get("transform")]
        assert idles and all(s["batch"] == newest for s in idles), "variants belong to the version they came from"

        with zipfile.ZipFile(io.BytesIO(app.ask(f"/api/unit.zip?unit=Soldier&batch={newest}")[1])) as z:
            names = sorted(z.namelist())
            assert "Soldier/front_idle.png" in names and "Soldier/attack_E.png" in names
        older = (batches - {newest}).pop()
        with zipfile.ZipFile(io.BytesIO(app.ask(f"/api/unit.zip?unit=Soldier&batch={older}")[1])) as z:
            assert "Soldier/front_idle.png" not in z.namelist(), "the older version has no idles"

        app.ask("/api/presets", {"name": "Omen", "mode": "unit", "states": [{"name": "front_idle", "line": "x"}]})
        names = [p["name"] for p in app.ask("/api/presets")[1]["presets"]]
        assert names[0] == "Omen" and "Omen (saved)" in names, names
        assert next(p for p in app.ask("/api/presets")[1]["presets"] if p["name"] == "Omen")["flow"] == "rotate", "the built-in stays"
        app.ask("/api/presets/delete", {"slug": "omen-saved"})
        assert "Omen (saved)" not in [p["name"] for p in app.ask("/api/presets")[1]["presets"]]



def test_a_version_of_a_unit_can_be_deleted_whole(repo, lab, tmp_path):
    """delete next to zip and → game on a version row: every sprite of that run, tombstoned, the other
    version untouched."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        first = app.ask("/api/unit", ROTATE_FLOW)[1]; finished(app, first)
        second = app.ask("/api/unit", ROTATE_FLOW)[1]; finished(app, second)
        assert len([s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier"]) == 16
        done = app.ask("/api/version/delete", {"unit": "Soldier", "batch": first["id"]})[1]
        assert done["count"] == 8
        left = [s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier"]
        assert len(left) == 8 and all(s["batch"] == second["id"] for s in left)
        assert app.ask("/api/version/delete", {"unit": "", "batch": first["id"]})[0] == 400


# --------------------------------------------------------------------------------- 24. fixing a rotation by hand
def test_rename_and_save_as_new_keep_the_sprite_in_its_version(repo, lab, tmp_path):
    """A rotation's facing under the wrong tag is renamed on the spot; a flipped copy saved as the missing
    facing lands in the same version row, and so does a transform."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        run = app.ask("/api/unit", ROTATE_FLOW)[1]; finished(app, run)
        soldier = {s["state"]: s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier"}

        done = app.ask("/api/sprite/rename", {"id": soldier["attack_SW"]["id"], "state": "attack_S"})[1]
        assert done["sprite"]["state"] == "attack_S" and done["sprite"]["batch"] == run["id"] and done["sprite"]["version"] == 1
        assert app.ask("/api/sprite/rename", {"id": soldier["attack_E"]["id"], "state": ""})[1]["code"] == "bad_name"
        assert app.ask("/api/sprite/rename", {"id": soldier["attack_E"]["id"], "unit": "Bowman"})[1]["sprite"]["unit"] == "Bowman"

        meta, raw = rgba_of(app, soldier["attack_E"]["id"])
        copy = app.ask("/api/sprite/pixels", {"id": soldier["attack_E"]["id"], "width": meta["width"], "height": meta["height"],
                                              "rgba_b64": base64.b64encode(raw).decode(), "as_new": True, "state": "attack_W"})[1]["sprite"]
        assert (copy["state"], copy["batch"], copy["version"]) == ("attack_W", run["id"], 1), "same version row"


def test_transform_and_replace_swaps_the_names(repo, lab, tmp_path):
    """Transform and replace: the result takes the sprite's name, the sprite steps aside as _v2 (then _v3),
    both in the same version row."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        run = app.ask("/api/unit", ROTATE_FLOW)[1]; finished(app, run)
        old = next(s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("state") == "attack_N")
        started = app.ask("/api/transform", {"id": old["id"], "instruction": "Change pose: bow drawn", "method": "merge",
                                             "variants": 3, "replace": True})[1]
        assert started["cost"] == 2, "replace draws one variant"
        finished(app, started)
        names = {s["id"]: s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier"}
        assert names[old["id"]]["state"] == "attack_N_v2"
        fresh = next(s for s in names.values() if s.get("replaces") == old["id"])
        assert fresh["state"] == "attack_N" and fresh["batch"] == run["id"] and fresh["version"] == 1
        again = app.ask("/api/transform", {"id": fresh["id"], "instruction": "again", "method": "merge", "replace": True})[1]
        finished(app, again)
        states = sorted(s["state"] for s in app.ask("/api/sprites")[1]["sprites"]
                        if s.get("state") in ("attack_N", "attack_N_v2", "attack_N_v3"))
        assert states == ["attack_N", "attack_N_v2", "attack_N_v3"]


def test_regenerate_missing_picks_the_best_source_and_merges_the_rest(repo, lab, tmp_path):
    """A version missing states: each is proposed from the best sprite it has — the attack on the same
    facing for an idle, the mirror or a neighbour for an attack — with an instruction that names the
    facing; the user's edits are what is sent; the results join the version."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        four = {**ROTATE_FLOW, "states": [s for s in ROTATE_FLOW["states"]
                                          if s["source"] in ("rotate:S", "rotate:N") or s["name"].endswith("_idle")]}
        run = app.ask("/api/unit", four)[1]; finished(app, run)        # S, E, N, W drawn; the idles wait
        got = app.ask(f"/api/version/missing?unit=Soldier&batch={run['id']}")[1]
        assert got["have"] == ["attack_E", "attack_N", "attack_S", "attack_W"]
        by = {m["state"]: m for m in got["missing"]}
        assert set(by) == {"front_idle", "back_idle", "attack_NE", "attack_NW", "attack_SE", "attack_SW"}
        assert by["front_idle"]["source_state"] == "attack_S" and by["back_idle"]["source_state"] == "attack_N"
        assert by["attack_NE"]["source_state"] in ("attack_N", "attack_E"), "no mirror there: a 45-degree neighbour"
        assert by["attack_SW"]["source_state"] in ("attack_S", "attack_W")
        assert by["front_idle"]["instruction"] == "Change pose: standing at the ready", "the unit's own idle line"
        assert "north-east" in by["attack_NE"]["instruction"]

        items = [{"state": "front_idle", "source_id": by["front_idle"]["source_id"], "instruction": "Change pose: at ease"},
                 {"state": "attack_NE", "source_id": by["attack_NE"]["source_id"], "instruction": by["attack_NE"]["instruction"]}]
        started = app.ask("/api/version/regenerate", {"unit": "Soldier", "quality": "mythic", "items": items})[1]
        assert started["cost"] == 12
        job = finished(app, started)
        assert not job["error"] and [s["status"] for s in job["steps"]] == ["drawn", "drawn"], job
        sent = lab.sent("/merge")
        assert sent[0]["instructions"] == "Change pose: at ease" and sent[0]["quality"] == "mythic" and sent[0]["variants"] == 1
        made = {s["state"]: s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("regenerated")}
        assert set(made) == {"front_idle", "attack_NE"} and all(s["batch"] == run["id"] for s in made.values())
        after = app.ask(f"/api/version/missing?unit=Soldier&batch={run['id']}")[1]
        assert {m["state"] for m in after["missing"]} == {"back_idle", "attack_NW", "attack_SE", "attack_SW"}
        assert app.ask("/api/version/regenerate", {"unit": "Soldier", "items": []})[1]["code"] == "empty"



# --------------------------------------------------------------------------------- 25. two devices pushing at once
def test_a_push_that_meets_another_device_retries_and_the_manifests_merge(repo, lab, tmp_path):
    """GitHub answers 409 when the file or the branch moved between the read and the write. The write is
    tried again on a fresh read — the new sprite wins — and the manifest takes the other device's entries
    in rather than wiping them out."""
    hub = Hub()
    hub.start()
    try:
        hub.add_release("v0.1", build(repo, "v0.1"))
        other = {"version": 1, "files": {"sprites/theirs.json": {"sha256": "x", "updated_at": "2026-09-07T00:00:00Z",
                                                                  "device": "other", "bytes": 3}}}
        hub.other_device_manifest = json.dumps(other).encode()
        hub.conflicts_left, hub.conflict_suffix = 1, "manifest.json"   # the manifest write meets the other device
        linked = {"GH_API": hub.api, "GH_TOKEN": hub.token, "GH_REPO": "me/store", "APP_TRANSPORT": "github",
                  f"{SLUG.upper()}_HOME": str(tmp_path / "home")}
        with Running(repo, tmp_path / "home" / "data", lab.api, linked) as app:
            app.ask("/api/key", {"key": lab.key})
            app.ask("/api/generate", {"prompt": "a goblin", "mode": "sprite"})
            status, body = app.ask("/api/sync/push", {})
            assert status == 200 and body["pushed"], body
            assert hub.conflicted, "the hub did refuse"
            man = json.loads(hub.contents["repo-data/manifest.json"])
            assert "sprites/theirs.json" in man["files"], "the other device's entry survived the merge"
            assert any(p.startswith("sprites/") and p != "sprites/theirs.json" for p in man["files"]), "and ours is in"
        hub.conflicts_left, hub.conflict_suffix = 99, ""        # every write refused: after six tries, said plainly
        linked2 = {**linked, f"{SLUG.upper()}_HOME": str(tmp_path / "home2")}
        with Running(repo, tmp_path / "home2" / "data", lab.api, linked2) as app:
            app.ask("/api/key", {"key": lab.key})
            app.ask("/api/generate", {"prompt": "a goblin", "mode": "sprite"})
            status, body = app.ask("/api/sync/push", {})
            assert status == 502 and "another device is pushing" in body["error"], body
    finally:
        hub.stop()



# --------------------------------------------------------------------------------- 26. a forgotten manifest
def test_a_pull_takes_what_the_repository_has_even_when_the_manifest_forgot_it(repo, lab, tmp_path):
    """The desktop pushed Archer and Krieg, then the laptop's push rewrote the manifest without them; the
    files sat in the repository, unlisted, and no pull fetched them. Pull now lists the folder itself."""
    hub = Hub()
    hub.start()
    try:
        hub.add_release("v0.1", build(repo, "v0.1"))
        record = json.dumps({"id": "s20260907-000000000-archer01", "unit": "Archer", "state": "attack_S",
                             "prompt": "an archer", "image_b64": base64.b64encode(png_bytes()).decode(),
                             "width": 4, "height": 4}).encode()
        hub.contents["repo-data/sprites/s20260907-000000000-archer01.json"] = record          # in the repo…
        hub.contents["repo-data/manifest.json"] = json.dumps({"version": 1, "files": {}}).encode()   # …not in the index
        linked = {"GH_API": hub.api, "GH_TOKEN": hub.token, "GH_REPO": "me/store", "APP_TRANSPORT": "github",
                  f"{SLUG.upper()}_HOME": str(tmp_path / "home")}
        with Running(repo, tmp_path / "home" / "data", lab.api, linked) as app:
            body = app.ask("/api/sync/pull", {})[1]
            assert "sprites/s20260907-000000000-archer01.json" in body["applied"], body
            assert [s["unit"] for s in app.ask("/api/sprites")[1]["sprites"]] == ["Archer"]
            app.ask("/api/sync/push", {})
        man = json.loads(hub.contents["repo-data/manifest.json"])
        assert "sprites/s20260907-000000000-archer01.json" in man["files"], "and it is back in the index"
    finally:
        hub.stop()



def test_the_rooted_preset_draws_one_sprite_and_merges_its_idle(repo, lab, tmp_path):
    """A unit with no facings: the attack from the words, the idle from it — 1 + 2 CR at epic."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        rooted = next(p for p in app.ask("/api/presets")[1]["presets"] if p["slug"] == "omen-rooted")
        plan = {"unit": "Spore Bloater", "prompt": "A rooted fungal sac, swollen to bursting.", "anchor_quality": "epic",
                "versions": 1, "height": 128, "states": [{**s} for s in rooted["states"]]}
        started = app.ask("/api/unit", plan)[1]
        assert started["cost"] == 1 and finished(app, started)["error"] == ""
        assert lab.sent("/generate")[-1]["prompt"] == "A rooted fungal sac, swollen to bursting."
        pulse = next(s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Spore Bloater")
        assert pulse["state"] == "attack_S"
        started = app.ask("/api/variants", {"id": pulse["id"]})[1]
        assert started["cost"] == 2 and finished(app, started)["error"] == ""
        assert {s["state"] for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Spore Bloater"} == {"attack_S", "front_idle"}


def test_the_match_list_offers_only_what_spritelab_can_match_against(repo, lab, tmp_path):
    """A rotation frame's SpriteLab id is the rotation's; a merge's is its own. Neither works as a
    style_reference_id — SpriteLab answers 'Reference sprite has no image saved' — so the Match list
    carries only sprites drawn with /generate."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        app.ask("/api/generate", {"prompt": "a goblin", "mode": "sprite"})
        finished(app, app.ask("/api/unit", ROTATE_FLOW)[1])
        sprites = app.ask("/api/sprites")[1]["sprites"]
        matchable = [s for s in sprites if s.get("spritelab_id") and s.get("mode") == "sprite" and not s.get("rotation_id") and not s.get("transform")]
        assert len(matchable) == 1 and matchable[0]["prompt"] == "a goblin"
        assert sum(1 for s in sprites if s.get("rotation_id")) == 8, "the eight frames exist but are not offered"


def test_regenerate_deletes_the_version_and_draws_the_whole_unit_again(repo, lab, tmp_path):
    """The version's plan is read back for editing; regenerate deletes its sprites whole and runs the
    rotation and then the merges as one job, with the edited words — a complete new version."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        run = app.ask("/api/unit", ROTATE_FLOW)[1]; finished(app, run)
        before = [s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier"]
        assert len(before) == 8

        plan = app.ask(f"/api/version/plan?unit=Soldier&batch={run['id']}")[1]
        assert plan["prompt"] == "A rank-and-file foot soldier." and plan["count"] == 8 and plan["quality"] == "epic"
        assert {s["name"] for s in plan["states"]} >= {"attack_S", "front_idle", "back_idle"}
        assert plan["shared"]["style_notes"] == "thick outline"

        states = [{**s, "line": "at ease, arms folded"} if s["name"] == "front_idle" else s for s in plan["states"]]
        started = app.ask("/api/version/regenerate-all", {"unit": "Soldier", "batch": run["id"], "prompt": "A grizzled foot soldier.",
                                                          "states": states, "anchor_quality": "epic", **plan["shared"]})[1]
        assert started["replaced"] == 8 and started["cost"] == 6 + 2 * 2 and len(started["steps"]) == 6
        job = finished(app, started)
        assert not job["error"] and [s["status"] for s in job["steps"]] == ["drawn"] * 6, job
        assert lab.sent("/rotate")[-1]["prompt"].startswith("A grizzled foot soldier."), "the edited words"
        assert lab.sent("/merge")[-2]["instructions"] == "Change pose: at ease, arms folded", "and the edited line"
        after = [s for s in app.ask("/api/sprites")[1]["sprites"] if s.get("unit") == "Soldier"]
        assert len(after) == 10 and all(s["batch"] == started["id"] for s in after), "one new version, the old one gone"
        assert {s["state"] for s in after} >= {"attack_S", "attack_N", "attack_SW", "attack_NW", "front_idle", "back_idle"}



def test_a_rotation_made_in_the_app_is_fetched_by_id_and_cut_into_facings(repo, lab, tmp_path):
    """The API cannot list what the web app made, but a rotation's sheet can be downloaded by id; it comes
    in rotation order and is cut into the eight facings as a version of the unit named."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        done = app.ask("/api/fetch-rotation", {"id": "rot-8", "unit": "Archer", "directions": 8})[1]
        assert len(done["sprites"]) == 8 and done["unit"] == "Archer"
        states = [s["state"] for s in done["sprites"]]
        assert states == ["attack_S", "attack_SE", "attack_E", "attack_NE", "attack_N", "attack_NW", "attack_W", "attack_SW"]
        assert all(s["batch"] == done["batch"] and s["rotation_id"] == "rot-8" and s["width"] == 5 for s in done["sprites"])
        assert done["sprites"][0]["anchor"] is True and done["sprites"][0]["variants_plan"]
        assert app.ask("/api/fetch-rotation", {"id": "rot-8", "unit": "", "directions": 8})[1]["code"] == "bad_unit"
        assert app.ask("/api/fetch-rotation", {"id": "no", "unit": "Archer"})[1]["code"] == "bad_id"


def test_spritelab_history_pasted_as_html_lists_its_rotations(repo, lab, tmp_path):
    with Running(repo, tmp_path / "data", lab.api) as app:
        grid = ('<div class="history-grid"><div class="history-card is-rotation" data-key="1ff65ced070a4c24b2638bf588274f63">'
                '<div class="history-card-img"><img src="/sprites/1ff65ced070a4c24b2638bf588274f63/sheet"></div>'
                '<div class="history-card-prompt" data-tooltip="x">Ash-black imp, mid-attack.</div><div class="history-card-time">7 Sept, 22:45</div></div>'
                '<div class="history-card is-animation" data-key="c159c230d3674ca5ba48c318421d9923"><div class="history-card-prompt">idle</div></div></div>')
        got = app.ask("/api/history/parse", {"text": grid})[1]
        assert got["rotations"] == 1 and got["cards"][0] == {"id": "1ff65ced070a4c24b2638bf588274f63", "kind": "rotation",
                                                             "prompt": "Ash-black imp, mid-attack.", "time": "7 Sept, 22:45",
                                                             "known": False}
        assert got["cards"][1]["kind"] == "animation"
        plain = app.ask("/api/history/parse", {"text": "/sprites/2d7ed0895fc5437cb8aec4f9106e15e1/sheet 626a0c9c72bf4367a12dd8bd6f80f1bf"})[1]
        assert [c["id"] for c in plain["cards"]] == ["2d7ed0895fc5437cb8aec4f9106e15e1", "626a0c9c72bf4367a12dd8bd6f80f1bf"]



def test_create_variants_takes_instructions_and_a_fetched_rotation_has_neutral_defaults(repo, lab, tmp_path):
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/key", {"key": lab.key})
        done = app.ask("/api/fetch-rotation", {"id": "rot-8", "unit": "Archer", "directions": 8})[1]
        anchor_sprite = done["sprites"][0]
        lines = {s["name"]: s["line"] for s in anchor_sprite["variants_plan"]["states"] if s["name"].endswith("_idle")}
        assert lines == {"front_idle": "Standing at the ready, facing the viewer, idle (not attacking).",
                         "back_idle": "Seen from directly behind, standing at the ready, idle (not attacking)."}
        finished(app, app.ask("/api/variants", {"id": anchor_sprite["id"]})[1])
        assert lab.sent("/merge")[0]["instructions"] == "Change pose: Standing at the ready, facing the viewer, idle (not attacking)."
        finished(app, app.ask("/api/variants", {"id": anchor_sprite["id"], "lines": {"front_idle": "bow slung, arms crossed", "back_idle": ""}})[1])
        assert lab.sent("/merge")[-2]["instructions"] == "Change pose: bow slung, arms crossed", "the written line"
        assert lab.sent("/merge")[-1]["instructions"].endswith("idle (not attacking)."), "an empty line keeps the default"


def test_a_renamed_github_owner_is_mended_wherever_a_device_remembered_it(repo, lab, tmp_path):
    """The account was renamed. GitHub redirects reads under the old name, not the sync's writes, so the
    old owner is mended the moment it is read: the game repo setting, the sync repo, the launcher's conf."""
    with Running(repo, tmp_path / "data", lab.api) as app:
        app.ask("/api/settings", {"game_repo": "KMRRingQA/tlo-play"})
        assert app.ask("/api/keys")[1]["game"]["repo"] == "KMRRing/tlo-play"
    seen = subprocess.run([PY, "-c", "import datasync; print(datasync.repo())"], cwd=str(repo / "app"), text=True,
                          capture_output=True, timeout=60,
                          env={**os.environ, "GH_REPO": "KMRRingQA/SpritesAPI", "APP_DATA_DIR": str(tmp_path / "d2")})
    assert seen.stdout.strip() == "KMRRing/SpritesAPI", seen.stdout + seen.stderr
    launcher = (repo / "launcher.py").read_text(encoding="utf-8")
    assert 'DEFAULT_REPO = "KMRRing/SpritesAPI"' in launcher and "KMRRingQA" in launcher, "mended, and remembered as old"



# --------------------------------------------------------------------------------- 27. force push
def test_force_push_makes_one_laptop_the_library_and_the_other_takes_it_whole(repo, lab, tmp_path):
    """Two laptops that drifted. Force push on A: every file written, strays deleted on GitHub, an epoch
    stamped. B's next pull takes the manifest whole — A's sprites in, B's own moved aside, not deleted."""
    hub = Hub()
    hub.start()
    try:
        hub.add_release("v0.1", build(repo, "v0.1"))
        env_a = {"GH_API": hub.api, "GH_TOKEN": hub.token, "GH_REPO": "me/store", "APP_TRANSPORT": "github",
                 f"{SLUG.upper()}_HOME": str(tmp_path / "a"), "DEVICE_NAME": "laptop-a"}
        env_b = {**env_a, f"{SLUG.upper()}_HOME": str(tmp_path / "b"), "DEVICE_NAME": "laptop-b"}
        with Running(repo, tmp_path / "a" / "data", lab.api, env_a) as a:
            a.ask("/api/key", {"key": lab.key})
            a.ask("/api/generate", {"prompt": "only on a"})
            a.ask("/api/sync/push", {})
        with Running(repo, tmp_path / "b" / "data", lab.api, env_b) as b:
            b.ask("/api/key", {"key": lab.key})
            b.ask("/api/sync/pull", {})
            b.ask("/api/generate", {"prompt": "only on b"})
            b.ask("/api/sync/push", {})                      # both know both, normally
        hub.contents["repo-data/sprites/stray.json"] = b'{"id":"stray","prompt":"nobody has this"}'
        with Running(repo, tmp_path / "a" / "data", lab.api, env_a) as a:
            up = a.ask("/api/sync/push", {"force": True})[1]
            assert up["forced"] and up["epoch"] == 1 and up["pushed"], up
            assert "sprites/stray.json" in up["removed"], "a stray on GitHub is removed"
            names_a = {s["prompt"] for s in a.ask("/api/sprites")[1]["sprites"]}
        man = json.loads(hub.contents["repo-data/manifest.json"])
        assert man["epoch"] == 1 and man["forced_by"] == "laptop-a"
        assert "repo-data/sprites/stray.json" not in hub.contents
        with Running(repo, tmp_path / "b" / "data", lab.api, env_b) as b:
            down = b.ask("/api/sync/pull", {})[1]
            assert down["forced"] and down["forced_by"] == "laptop-a", down
            names_b = {s["prompt"] for s in b.ask("/api/sprites")[1]["sprites"]}
            assert names_b == names_a, "B is A now"
            assert any(p.startswith("sprites/") for p in down["replaced"]), "B's own sprite moved aside"
            again = b.ask("/api/sync/pull", {})[1]
            assert again["forced"] is False, "the epoch is remembered: taken once"
        aside = list((tmp_path / "b" / "data" / ".replaced").rglob("*.json"))
        assert aside, "moved aside, not deleted"
    finally:
        hub.stop()



def test_a_unit_without_idles_pushes_its_attacks_as_its_idles(repo, lab, tmp_path):
    """The Toll-Keeper went to the game with eight attacks and no idle, and a unit with no idle sheet is
    invisible there. attack_S stands in for front_idle, attack_N for back_idle, and the check says so."""
    hub = Hub()
    hub.start()
    try:
        hub.add_release("v0.1", build(repo, "v0.1"))
        hub.contents["sprites/UNIT_IDS.txt"] = b"Soldier\n"
        hub.contents["sprites/manifest.json"] = b"[]"
        linked = {"GH_API": hub.api, "GH_TOKEN": hub.token, "GH_REPO": "me/app", "APP_TRANSPORT": "github",
                  f"{SLUG.upper()}_HOME": str(tmp_path / "home")}
        with Running(repo, tmp_path / "home" / "data", lab.api, linked) as app:
            app.ask("/api/key", {"key": lab.key})
            app.ask("/api/settings", {"game_repo": "me/tlo-play"})
            finished(app, app.ask("/api/unit", ROTATE_FLOW)[1])           # attacks only, no Create variants
            check = app.ask("/api/game/check?unit=Soldier")[1]
            names = {s["filename"]: s for s in check["sheets"]}
            assert names["front_idle.png"]["stand_in"] == "attack_S" and names["back_idle.png"]["stand_in"] == "attack_N"
            assert "front_idle" not in check["missing"] and "back_idle" not in check["missing"]
            done = app.ask("/api/game/push", {"unit": "Soldier"})[1]
            assert "Soldier/front_idle.png" in done["pushed"] and "Soldier/back_idle.png" in done["pushed"]
            assert hub.contents["sprites/Soldier/front_idle.png"] == hub.contents["sprites/Soldier/attack_S.png"]
            assert hub.contents["sprites/Soldier/back_idle.png"] == hub.contents["sprites/Soldier/attack_N.png"]
            assert len(done["pushed"]) == 10
    finally:
        hub.stop()
