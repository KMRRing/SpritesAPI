"""datasync — where the app's data lives, and how it travels between devices.

The data folder is `APP_DATA_DIR` when a launcher sets it, otherwise `data/` beside the code. Nothing else in
the app needs to know where that is: `datasync.DATA` is the answer.

Travelling is `repo-data/` inside the repository: one file per data file, plus a manifest recording when each
was last written and by which device. Pull applies a remote file when it is newer than the local one; push
commits every local file whose contents differ from the manifest. Newest-wins per file, not a merge — one
owner at a time.

    python datasync.py pull      apply what is newer on GitHub
    python datasync.py push      commit what changed here
    python datasync.py status    what would move, in either direction

Token and repository come from GH_TOKEN and GH_REPO (every launcher sets both), or from `<data>/token.txt`
and `appinfo.json`.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import ssl
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.abspath(os.environ.get("APP_DATA_DIR") or os.path.join(ROOT, "data"))
REPO_DIR = "repo-data"                      # where the data lives inside the repository
API = os.environ.get("GH_API") or "https://api.github.com"
SKIP_SUFFIX = (".tmp", ".lock", ".log")     # never travels
SKIP_NAME = {"token.txt"}
TIMEOUT = 60

os.makedirs(DATA, exist_ok=True)


def device() -> str:
    return os.environ.get("DEVICE_NAME") or platform.node() or "device"


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def token() -> str:
    if os.environ.get("GH_TOKEN"):
        return os.environ["GH_TOKEN"]
    for p in (os.path.join(DATA, "token.txt"), os.path.join(os.path.dirname(DATA), "token.txt")):
        try:
            with open(p, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            continue
    return ""


RENAMED_OWNERS = {"KMRRingQA": "KMRRing"}                    # a GitHub account renamed


def fix_owner(name: str) -> str:
    owner, _, rest = (name or "").partition("/")
    return f"{RENAMED_OWNERS[owner]}/{rest}" if owner in RENAMED_OWNERS and rest else (name or "")


def repo() -> str:
    if os.environ.get("GH_REPO"):
        return fix_owner(os.environ["GH_REPO"])
    try:
        with open(os.path.join(ROOT, "appinfo.json"), encoding="utf-8") as f:
            return fix_owner(json.load(f).get("repo", ""))
    except (OSError, ValueError):
        return ""


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def travels(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return not (name.startswith(".") or name in SKIP_NAME or name.endswith(SKIP_SUFFIX))


def local_files() -> dict:
    """Every file under the data folder that travels: relative path -> bytes."""
    out = {}
    for base, _dirs, names in os.walk(DATA):
        for n in names:
            p = os.path.join(base, n)
            rel = os.path.relpath(p, DATA).replace("\\", "/")
            if not travels(rel):
                continue
            try:
                with open(p, "rb") as f:
                    out[rel] = f.read()
            except OSError:
                continue
    return out


# --------------------------------------------------------------------------------- this device's ledger
def state_path() -> str:
    return os.path.join(DATA, ".datasync.json")


def state() -> dict:
    try:
        with open(state_path(), encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    st.setdefault("files", {})
    return st


def save_state(st: dict) -> None:
    tmp = state_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, state_path())


# --------------------------------------------------------------------------------- GitHub
def ssl_context() -> ssl.SSLContext:
    """How this device verifies HTTPS: the app's setting in DATA/.settings.json, and any extra root at
    DATA/.ca-bundle.pem. The same rule the launcher and the app apply, read here too because the launcher
    runs this file as its own process. Both files begin with a dot, so neither travels."""
    context = ssl.create_default_context()
    try:
        with open(os.path.join(DATA, ".settings.json"), encoding="utf-8") as f:
            trusting = json.load(f).get("certificates") == "trust-network"
    except (OSError, ValueError):
        trusting = False
    if trusting:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return context
    bundle = os.path.join(DATA, ".ca-bundle.pem")
    if os.path.isfile(bundle):
        try:
            context.load_verify_locations(bundle)
        except (ssl.SSLError, OSError):
            pass
    return context


def gh(method: str, path: str, tok: str, body: dict | None = None):
    url = path if path.startswith("http") else API + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "datasync",
                                          "Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {tok}"} if tok else {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ssl_context()) as r:
            return json.load(r) if r.headers.get_content_type() == "application/json" else r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def fetch(tok: str, rp: str, path: str) -> bytes | None:
    doc = gh("GET", f"/repos/{rp}/contents/{REPO_DIR}/{path}", tok)
    if not isinstance(doc, dict) or "content" not in doc:
        return None
    return base64.b64decode(doc["content"])


class Contended(Exception):
    """GitHub kept answering 409 for one path: another device was writing at the same moment, every time."""


def put(tok: str, rp: str, path: str, data: bytes, message: str, merge=None) -> None:
    """Write one file. A 409 means the file or the branch moved under us — another device pushing at the
    same time — so read it again and write again; the newer write wins. `merge(remote_bytes) -> bytes` lets
    the manifest fold the other device's entries in instead of overwriting them."""
    for attempt in range(6):
        existing = gh("GET", f"/repos/{rp}/contents/{REPO_DIR}/{path}", tok)
        payload = data
        if merge is not None and isinstance(existing, dict) and existing.get("content"):
            try:
                payload = merge(base64.b64decode(existing["content"]))
            except Exception:                                  # noqa: BLE001  an unreadable remote: ours stands
                payload = data
        body = {"message": message, "content": base64.b64encode(payload).decode("ascii")}
        if isinstance(existing, dict) and existing.get("sha"):
            body["sha"] = existing["sha"]
        try:
            gh("PUT", f"/repos/{rp}/contents/{REPO_DIR}/{path}", tok, body)
            return
        except urllib.error.HTTPError as e:
            if e.code not in (409, 422) or attempt == 5:
                if e.code in (409, 422):
                    raise Contended(f"{path}: GitHub answered {e.code} six times — another device is pushing at the "
                                    f"same moment; try again in a minute") from None
                raise
            time.sleep(0.5 * (attempt + 1))


def manifest(tok: str, rp: str) -> dict:
    raw = fetch(tok, rp, "manifest.json")
    if not raw:
        return {"version": 1, "files": {}}
    try:
        man = json.loads(raw.decode("utf-8"))
    except ValueError:
        return {"version": 1, "files": {}}
    man.setdefault("files", {})
    return man


def reachable(tok: str = "", rp: str = "") -> bool:
    tok, rp = tok or token(), rp or repo()
    if not rp:
        return False
    try:
        return gh("GET", f"/repos/{rp}", tok) is not None
    except Exception:                                          # noqa: BLE001
        return False


# --------------------------------------------------------------------------------- pull / push / status
def listed_in_repo(tok: str, rp: str) -> list:
    """Every travelling file actually in the repository's data folder, whether or not the manifest knows it
    — the manifest could be rewritten by a device that had not seen another's files, and for a while it
    was. One listing per folder; folders of a thousand files and more come back paged, which is beyond a
    sprite library."""
    found = []
    top = gh("GET", f"/repos/{rp}/contents/{REPO_DIR}", tok)
    for entry in top if isinstance(top, list) else []:
        if entry.get("type") == "file" and travels(entry["name"]) and entry["name"] != "manifest.json":
            found.append(entry["name"])
        elif entry.get("type") == "dir":
            inner = gh("GET", f"/repos/{rp}/contents/{REPO_DIR}/{entry['name']}", tok)
            for sub in inner if isinstance(inner, list) else []:
                if sub.get("type") == "file" and travels(sub["name"]):
                    found.append(f"{entry['name']}/{sub['name']}")
    return found


def pull(tok: str = "", rp: str = "") -> dict:
    tok, rp = tok or token(), rp or repo()
    if not rp:
        return {"error": "no repository", "applied": [], "kept_local": [], "unchanged": 0}
    man, st = manifest(tok, rp), state()
    applied, kept, unchanged, replaced = [], [], 0, []
    # a force push stamps the manifest with an epoch; a device that has not seen it takes the manifest whole:
    # every listed file, local newness ignored, and every travelling file it has that the manifest lacks
    # is moved aside into .replaced/<when>/ — kept on disk, out of the library, never pushed
    forced = int(man.get("epoch") or 0) > int(st.get("epoch") or 0)
    wanted = dict(man["files"])
    if not forced:
        try:                                                   # files in the repository the manifest forgot
            for path in listed_in_repo(tok, rp):
                if path not in wanted and not os.path.isfile(os.path.join(DATA, path)):
                    wanted[path] = {"sha256": "", "updated_at": "", "unlisted": True}
        except Exception:                                      # noqa: BLE001  the listing is a safety net, not the sync
            pass
    else:
        aside = os.path.join(DATA, ".replaced", now().replace(":", "-"))
        for path in list(local_files()):
            if path not in wanted:
                os.makedirs(os.path.dirname(os.path.join(aside, path)) or aside, exist_ok=True)
                os.replace(os.path.join(DATA, path), os.path.join(aside, path))
                st["files"].pop(path, None)
                replaced.append(path)
    for path, meta in wanted.items():
        if not travels(path):
            continue
        local = os.path.join(DATA, path)
        have = None
        if os.path.isfile(local):
            with open(local, "rb") as f:
                have = f.read()
        if have is not None and sha(have) == meta.get("sha256"):
            unchanged += 1
            continue
        mine = (st["files"].get(path) or {}).get("updated_at", "")
        if not forced and have is not None and mine and mine > (meta.get("updated_at") or ""):
            kept.append(path)                                  # written here later: it wins, and push will say so
            continue
        data = fetch(tok, rp, path)
        if data is None:
            continue
        os.makedirs(os.path.dirname(local) or DATA, exist_ok=True)
        with open(local, "wb") as f:
            f.write(data)
        st["files"][path] = {"sha256": sha(data), "updated_at": meta.get("updated_at") or now()}
        applied.append(path)
        if meta.get("unlisted"):                               # back into the manifest next push, from this device
            man["files"][path] = {"sha256": sha(data), "updated_at": now(), "device": device(), "bytes": len(data)}
    if forced:
        st["epoch"] = int(man.get("epoch") or 0)
    save_state(st)
    return {"applied": applied, "kept_local": kept, "unchanged": unchanged, "forced": forced, "replaced": replaced,
            "forced_by": man.get("forced_by", "") if forced else ""}


def delete_remote(tok: str, rp: str, path: str, message: str) -> None:
    existing = gh("GET", f"/repos/{rp}/contents/{REPO_DIR}/{path}", tok)
    if isinstance(existing, dict) and existing.get("sha"):
        gh("DELETE", f"/repos/{rp}/contents/{REPO_DIR}/{path}", tok, {"message": message, "sha": existing["sha"]})


def push(tok: str = "", rp: str = "", message: str = "", force: bool = False) -> dict:
    """Push what differs. `force`: this device's library becomes the library — every file written whether
    or not it differs, every file in the repository this device lacks deleted there, and the manifest
    stamped with a new epoch, which makes every other device take it whole on its next pull."""
    tok, rp = tok or token(), rp or repo()
    if not rp:
        return {"error": "no repository", "pushed": [], "unchanged": 0}
    man, st = manifest(tok, rp), state()
    pushed, skipped, removed = [], 0, []
    mine = local_files()
    if force:
        try:
            for path in listed_in_repo(tok, rp):
                if path not in mine:
                    delete_remote(tok, rp, path, f"{device()}: force push removed {path}")
                    removed.append(path)
        except Exception as e:                                 # noqa: BLE001  the strays are not worth the push
            removed.append(f"(could not list or delete strays: {e})")
        man["files"] = {}
    for path, data in mine.items():
        digest = sha(data)
        known = man["files"].get(path) or {}
        if not force and known.get("sha256") == digest:
            st["files"][path] = {"sha256": digest, "updated_at": known.get("updated_at") or now()}
            skipped += 1
            continue
        put(tok, rp, path, data, message or f"{device()}: {path}")
        stamp = now()
        man["files"][path] = {"sha256": digest, "updated_at": stamp, "device": device(), "bytes": len(data)}
        st["files"][path] = {"sha256": digest, "updated_at": stamp}
        pushed.append(path)
    if force:
        epoch = max(int(man.get("epoch") or 0), int(st.get("epoch") or 0)) + 1
        man.update(version=1, generated=now(), device=device(), epoch=epoch, forced_by=device(), forced_at=now())
        put(tok, rp, "manifest.json", json.dumps(man, indent=1).encode(), f"{device()}: force push manifest")
        st["epoch"] = epoch
        save_state(st)
        return {"pushed": pushed, "unchanged": 0, "removed": removed, "forced": True, "epoch": epoch}
    if pushed:
        man.update(version=1, generated=now(), device=device())

        def merged(remote: bytes) -> bytes:
            """The other device's entries and ours, the newer of any shared path; what we just pushed is ours."""
            try:
                theirs = json.loads(remote.decode("utf-8"))
            except ValueError:
                theirs = {}
            files = dict((theirs or {}).get("files") or {})
            for path, entry in man["files"].items():
                have = files.get(path) or {}
                if path in pushed or (entry.get("updated_at") or "") >= (have.get("updated_at") or ""):
                    files[path] = entry
            epoch = max(int((theirs or {}).get("epoch") or 0), int(man.get("epoch") or 0))
            return json.dumps({**(theirs or {}), **man, "files": files, "epoch": epoch}, indent=1).encode()

        put(tok, rp, "manifest.json", json.dumps(man, indent=1).encode(), f"{device()}: manifest", merge=merged)
    save_state(st)
    return {"pushed": pushed, "unchanged": skipped}


def status(tok: str = "", rp: str = "") -> dict:
    tok, rp = tok or token(), rp or repo()
    man = manifest(tok, rp) if (rp and tok) else {"files": {}}
    local = local_files()
    ahead = [p for p, d in local.items() if (man["files"].get(p) or {}).get("sha256") != sha(d)]
    behind = [p for p, m in man["files"].items() if p not in local or sha(local[p]) != m.get("sha256")]
    return {"data": DATA, "repo": rp, "linked": bool(rp and tok), "local_files": len(local),
            "to_push": sorted(ahead), "to_pull": sorted(behind)}


def main(argv=None) -> int:
    argv = list(argv if argv is not None else sys.argv[1:])
    what = argv[0] if argv else "status"
    if what == "pull":
        r = pull()
        print(r.get("error") or f"data pull: {len(r['applied'])} applied, "
                                f"{len(r['kept_local'])} kept local, {r['unchanged']} unchanged")
    elif what == "push":
        r = push()
        print(r.get("error") or (f"data push: {len(r['pushed'])} files"
                                 + (f" - {', '.join(r['pushed'][:6])}" if r["pushed"] else " (nothing changed)")))
    else:
        print(json.dumps(status(), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
