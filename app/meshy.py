"""The 3D ribbon's server half: Meshy in, rigged and animated .glb files out, every credit counted.

One folder per model under `<DATA>/.3d/<slug>/` — the dot keeps it on this device, because a rigged .glb is
megabytes and the sync is for the library, not for build artefacts. In it: `item.json` (what it is, every
Meshy task id, the state of every step, what it cost), `concept_<n>.png`, `model.glb`, `rigged.glb` and one
`anim_<name>.glb` per animation. Looks (the render recipes) are small and DO travel: `<DATA>/looks/`.

The steps, each resumable — a task id is written down the moment Meshy hands it over, so a closed app picks
the same task up again instead of paying for a second one:

    concept   text-to-image, multi-view, A-pose            6 credits
    model     multi-image-to-3d from the concept, 2K tex   30 credits
    rig       rigging (biped / quadruped)                  5 credits      units only
    anim      one animation per action                     3 credits each units only

Nothing is spent without the page having been shown the price: /api/3d/run refuses unless the estimate it was
shown still matches, and refuses anything that would cross the budget. `MESHY_API` redirects every call (the
tests point it at a stub); `MESHY_KEY` overrides the key file.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import frame

API = (os.environ.get("MESHY_API") or "https://api.meshy.ai/openapi/v1").rstrip("/")
ROOT = os.path.join(frame.DATA, ".3d")
KEY_FILE = os.path.join(frame.DATA, ".meshy-key")
LEDGER = os.path.join(ROOT, "ledger.json")
LIBRARY = os.path.join(ROOT, "library.json")
LOOKS = os.path.join(frame.DATA, "looks")
POLL = float(os.environ.get("MESHY_POLL") or 5)
TIMEOUT = 120
DEFAULT_BUDGET = 500

COST = {"concept": 6, "model": 30, "rig": 5, "anim": 3}
ANIMS = ("idle", "walk", "attack", "hit", "death", "cast")
#: how each animation is found in Meshy's library — the first search that answers wins
SEARCH = {"idle": ("idle", "stand"), "walk": ("walk",), "attack": ("attack", "slash", "punch"),
          "hit": ("hit", "hurt", "impact", "react"), "death": ("death", "dying", "die", "fall"),
          "cast": ("cast", "spell", "magic")}
SLUG_OK = re.compile(r"[^a-z0-9_-]")
NAME_OK = re.compile(r"[^A-Za-z0-9 _-]")
CONCEPT_SUFFIX = (" Full body, A-pose, arms slightly away from the body, legs apart, facing the viewer, "
                  "plain neutral grey background, clear readable silhouette, stylised game character.")
PROP_SUFFIX = " A single game prop, whole object in view, plain neutral grey background, stylised."

before_call = lambda: None                                    # noqa: E731  app.py hands over its HTTPS setup
_lock = threading.RLock()
_running: dict = {}                                            # slug -> thread


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# --------------------------------------------------------------------------------- files
def write_atomic(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def read_json(path: str, fallback):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return fallback


def write_json(path: str, value) -> None:
    write_atomic(path, json.dumps(value, indent=1).encode("utf-8"))


def slug_of(name: str) -> str:
    return SLUG_OK.sub("", (name or "").strip().lower().replace(" ", "-"))[:40]


def folder(slug: str) -> str:
    return os.path.join(ROOT, slug)


# --------------------------------------------------------------------------------- the key
def key() -> str:
    if os.environ.get("MESHY_KEY"):
        return os.environ["MESHY_KEY"].strip()
    try:
        with open(KEY_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def set_key(value: str) -> None:
    value = (value or "").strip()
    if not value:
        if os.path.exists(KEY_FILE):
            os.remove(KEY_FILE)
        return
    write_atomic(KEY_FILE, (value + "\n").encode("utf-8"))


def masked(value: str) -> str:
    return f"{value[:6]}…{value[-4:]}" if len(value) > 12 else ("set" if value else "")


# --------------------------------------------------------------------------------- one round trip
def call(path: str, body: dict | None = None, method: str = "POST") -> dict:
    token = key()
    if not token:
        raise Refused(401, "no_key", "No Meshy key on this device. Add one under Keys.")
    before_call()
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(API + path, data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json",
        "User-Agent": f"spritesapi/{frame.version()}"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            problem = json.loads(raw or b"{}")
        except ValueError:
            problem = {}
        message = problem.get("message") or problem.get("error") or f"Meshy answered {e.code}."
        raise Refused(e.code, "meshy_" + str(e.code), str(message)) from None
    except (urllib.error.URLError, OSError) as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            raise Refused(503, "certificate", "This device cannot verify Meshy's HTTPS certificate — switch "
                          "on “Trust this network’s certificates” under Keys.") from None
        raise Refused(503, "unreachable", f"Could not reach Meshy: {e}") from None
    try:
        return json.loads(raw or b"{}")
    except ValueError:
        raise Refused(502, "bad_response", "Meshy sent something that was not JSON.") from None


def download(url: str) -> bytes:
    before_call()
    request = urllib.request.Request(url, headers={"User-Agent": f"spritesapi/{frame.version()}"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.read()
    except (urllib.error.URLError, OSError) as e:
        raise Refused(503, "download", f"Could not download {url[:80]}: {e}") from None


def balance() -> dict:
    return call("/balance", method="GET")


# --------------------------------------------------------------------------------- the ledger and budget
def ledger() -> dict:
    with _lock:
        return read_json(LEDGER, {"budget": DEFAULT_BUDGET, "spent": 0, "entries": []})


def charge(slug: str, step: str, credits: int) -> None:
    with _lock:
        book = ledger()
        book["spent"] = int(book.get("spent", 0)) + int(credits)
        book.setdefault("entries", []).append({"at": int(time.time()), "slug": slug, "step": step,
                                               "credits": int(credits)})
        book["entries"] = book["entries"][-500:]
        write_json(LEDGER, book)


def set_budget(budget: int, reset_spent: bool = False) -> dict:
    with _lock:
        book = ledger()
        book["budget"] = max(0, int(budget))
        if reset_spent:
            book["spent"] = 0
        write_json(LEDGER, book)
        return book


# --------------------------------------------------------------------------------- items
def new_item(name: str, kind: str, description: str, body: str = "biped", anims=None) -> dict:
    name = NAME_OK.sub("", name or "").strip()[:40]
    slug = slug_of(name)
    if not slug:
        raise Refused(400, "bad_name", "Give it a name (letters, digits, spaces).")
    if kind not in ("unit", "prop"):
        raise Refused(400, "bad_kind", "kind is unit or prop")
    if not (description or "").strip():
        raise Refused(400, "bad_description", "Describe it — the words are what Meshy draws.")
    if body not in ("biped", "quadruped"):
        body = "biped"
    chosen = [a for a in (anims or ("idle", "walk", "attack", "hit", "death")) if a in ANIMS]
    item = {"slug": slug, "name": name, "kind": kind, "description": description.strip()[:700], "body": body,
            "anims": chosen if kind == "unit" else [], "tasks": {}, "steps": {}, "spent": 0,
            "created": int(time.time())}
    with _lock:
        if os.path.exists(os.path.join(folder(slug), "item.json")):
            raise Refused(409, "exists", f"There is already a model called {name}.")
        write_json(os.path.join(folder(slug), "item.json"), item)
    return item


def load(slug: str) -> dict | None:
    return read_json(os.path.join(folder(slug_of(slug)), "item.json"), None)


def save(item: dict) -> None:
    with _lock:
        write_json(os.path.join(folder(item["slug"]), "item.json"), item)


def items() -> list:
    if not os.path.isdir(ROOT):
        return []
    found = []
    for slug in sorted(os.listdir(ROOT)):
        item = load(slug) if os.path.isdir(folder(slug)) else None
        if item:
            item["files"] = sorted(n for n in os.listdir(folder(slug)) if n.endswith((".glb", ".png")))
            item["running"] = slug in _running and _running[slug].is_alive()
            found.append(item)
    return found


def plan(item: dict) -> list:
    """The steps still to do, in order: (step name, credits)."""
    done = item.get("steps", {})
    todo = []
    if done.get("concept") != "done":
        todo.append(("concept", COST["concept"]))
    if done.get("model") != "done":
        todo.append(("model", COST["model"]))
    if item["kind"] == "unit":
        if done.get("rig") != "done":
            todo.append(("rig", COST["rig"]))
        for anim in item.get("anims", []):
            if done.get("anim:" + anim) != "done":
                todo.append(("anim:" + anim, COST["anim"]))
    return todo


def estimate(slugs: list) -> dict:
    lines, total = [], 0
    for slug in slugs:
        item = load(slug)
        if not item:
            continue
        steps = plan(item)
        cost = sum(c for s, c in steps if not item["tasks"].get(s))   # a task Meshy already has is paid for
        lines.append({"slug": item["slug"], "name": item["name"], "steps": [s for s, _ in steps], "credits": cost})
        total += cost
    book = ledger()
    return {"lines": lines, "total": total, "budget": book["budget"], "spent": book["spent"],
            "fits": book["spent"] + total <= book["budget"]}


# --------------------------------------------------------------------------------- the animation library
def library() -> list:
    cached = read_json(LIBRARY, None)
    if isinstance(cached, list) and cached:
        return cached
    answer = call("/animations/library", method="GET")
    rows = answer if isinstance(answer, list) else (answer.get("result") or answer.get("data")
                                                    or answer.get("animations") or [])
    write_json(LIBRARY, rows)
    return rows


def action_for(anim: str, body: str, overrides: dict | None = None) -> int:
    if overrides and str(overrides.get(anim, "")).isdigit():
        return int(overrides[anim])
    rows = library()
    want_rig = "quadruped" if body == "quadruped" else "biped"
    for word in SEARCH[anim]:
        for row in rows:
            name = str(row.get("name") or row.get("action_name") or "").lower()
            rig = str(row.get("rig_type") or "biped").lower()
            ident = row.get("action_id", row.get("id"))
            if word in name and rig == want_rig and ident is not None:
                return int(ident)
    raise Refused(404, "no_action", f"Meshy's library has no {want_rig} animation for “{anim}”. "
                  f"Pick one by number on the model's card.")


# --------------------------------------------------------------------------------- one step, start to file
def wait(kind: str, task_id: str, item: dict, step: str) -> dict:
    while True:
        task = call(f"/{kind}/{task_id}", method="GET")
        status = str(task.get("status") or "").upper()
        item["progress"] = {"step": step, "percent": int(task.get("progress") or 0)}
        save(item)
        if status == "SUCCEEDED":
            return task
        if status in ("FAILED", "CANCELED"):
            error = task.get("task_error") or {}
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise Refused(502, "task_failed", f"Meshy's {step} task failed: {message or status}.")
        time.sleep(POLL)


def start_or_resume(item: dict, step: str, kind: str, body: dict) -> str:
    task_id = item["tasks"].get(step)
    if not task_id:
        task_id = call(f"/{kind}", body)["result"]
        item["tasks"][step] = task_id
        item["steps"][step] = "running"
        save(item)
    return task_id


def finish(item: dict, step: str, credits) -> None:
    item["steps"][step] = "done"
    paid = int(credits) if isinstance(credits, (int, float)) else COST[step.split(":")[0]]
    item["spent"] = int(item.get("spent", 0)) + paid
    item.pop("error", None)
    save(item)
    charge(item["slug"], step, paid)


def do_step(item: dict, step: str) -> None:
    here = folder(item["slug"])
    if step == "concept":
        suffix = CONCEPT_SUFFIX if item["kind"] == "unit" else PROP_SUFFIX
        body = {"ai_model": "nano-banana-2", "prompt": (item["description"] + suffix)[:1800],
                "generate_multi_view": True}
        if item["kind"] == "unit":
            body["pose_mode"] = "a-pose"
        task = wait("text-to-image", start_or_resume(item, step, "text-to-image", body), item, step)
        for n, url in enumerate(task.get("image_urls") or []):
            write_atomic(os.path.join(here, f"concept_{n}.png"), download(url))
        finish(item, step, task.get("consumed_credits"))
    elif step == "model":
        body = {"input_task_id": item["tasks"]["concept"], "ai_model": "latest", "should_texture": True,
                "texture_resolution": "2k", "should_remesh": True, "topology": "triangle",
                "target_polycount": 20000, "target_formats": ["glb"]}
        if item["kind"] == "unit":
            body["pose_mode"] = "a-pose"
        task = wait("multi-image-to-3d", start_or_resume(item, step, "multi-image-to-3d", body), item, step)
        write_atomic(os.path.join(here, "model.glb"), download(task["model_urls"]["glb"]))
        if task.get("thumbnail_url"):
            write_atomic(os.path.join(here, "thumb.png"), download(task["thumbnail_url"]))
        finish(item, step, task.get("consumed_credits"))
    elif step == "rig":
        body = {"input_task_id": item["tasks"]["model"], "animation_type": item.get("body", "biped")}
        if item.get("body", "biped") == "biped":
            body["height_meters"] = 1.7
        task = wait("rigging", start_or_resume(item, step, "rigging", body), item, step)
        result = task.get("result") or {}
        write_atomic(os.path.join(here, "rigged.glb"), download(result["rigged_character_glb_url"]))
        finish(item, step, task.get("consumed_credits"))
    elif step.startswith("anim:"):
        anim = step.split(":", 1)[1]
        if not item["tasks"].get(step):
            item.setdefault("actions", {})[anim] = action_for(anim, item.get("body", "biped"),
                                                              item.get("action_overrides"))
            save(item)
        body = {"rig_task_id": item["tasks"]["rig"], "action_id": item["actions"][anim]}
        task = wait("animations", start_or_resume(item, step, "animations", body), item, step)
        result = task.get("result") if isinstance(task.get("result"), dict) else task
        write_atomic(os.path.join(here, f"anim_{anim}.glb"), download(result["animation_glb_url"]))
        finish(item, step, task.get("consumed_credits"))


def run(slug: str) -> None:
    item = load(slug)
    try:
        for step, credits in plan(item):
            book = ledger()
            if not item["tasks"].get(step) and book["spent"] + credits > book["budget"]:
                raise Refused(402, "budget", f"Stopped before {step}: it would cross the budget "
                              f"({book['spent']} + {credits} > {book['budget']}).")
            do_step(item, step)
        item.pop("progress", None)
        save(item)
    except Refused as e:
        item = load(slug) or item
        item["error"] = e.message
        for step, state in list(item.get("steps", {}).items()):
            if state == "running" and e.code in ("task_failed",):
                item["steps"][step] = "failed"
                item["tasks"].pop(step, None)                   # a failed task is retried as a new one
        save(item)
    except Exception as e:                                     # noqa: BLE001  the thread never dies silently
        item = load(slug) or item
        item["error"] = f"{type(e).__name__}: {e}"
        save(item)
    finally:
        _running.pop(slug, None)


def start(slugs: list) -> list:
    started = []
    with _lock:
        for slug in slugs:
            if slug in _running and _running[slug].is_alive():
                continue
            thread = threading.Thread(target=run, args=(slug,), daemon=True)
            _running[slug] = thread
            thread.start()
            started.append(slug)
    return started


# --------------------------------------------------------------------------------- the bake-off cast
BAKEOFF = [
    ("Bake Soldier", "unit", "biped", ("idle", "walk", "attack", "hit", "death"),
     "A grim low-fantasy foot soldier in dented iron cap, padded gambeson and a battered round shield, "
     "holding a short spear. Weathered, muted earthy colours."),
    ("Bake Mage", "unit", "biped", ("idle", "walk", "attack", "hit", "death", "cast"),
     "A hooded hedge mage in a long patched robe with a rope belt, carrying a gnarled staff topped with a "
     "faint ember crystal. Thin, stooped, muted earthy colours."),
    ("Bake Aeon", "unit", "biped", ("idle", "walk", "attack", "hit", "death"),
     "An ancient humanoid aeon-sentinel carved from weathered sandstone, broad shouldered, faint glowing "
     "glyphs along its arms, a heavy stone blade. Monumental, eroded."),
    ("Bake Rock", "prop", "biped", (), "A mossy weathered boulder, knee high."),
    ("Bake Ruin", "prop", "biped", (), "A broken fragment of an old stone wall with a crumbling arch."),
    ("Bake Banner", "prop", "biped", (), "A tattered war banner on a wooden pole stuck in the ground."),
    ("Bake Tree", "prop", "biped", (), "A small gnarled leafless dead tree."),
    ("Bake Brazier", "prop", "biped", (), "An iron brazier on three legs with burning coals."),
]


def ensure_bakeoff() -> list:
    made = []
    for name, kind, body, anims, words in BAKEOFF:
        if not load(slug_of(name)):
            new_item(name, kind, words, body, list(anims))
            made.append(slug_of(name))
    return [slug_of(n) for n, *_ in BAKEOFF]


# --------------------------------------------------------------------------------- looks and sheets
def looks() -> list:
    if not os.path.isdir(LOOKS):
        return []
    return [read_json(os.path.join(LOOKS, n), {}) for n in sorted(os.listdir(LOOKS)) if n.endswith(".json")]


def save_look(look: dict) -> dict:
    name = NAME_OK.sub("", str(look.get("name") or "")).strip()[:40]
    if not name:
        raise Refused(400, "bad_name", "Name the look.")
    look = {**look, "name": name, "slug": slug_of(name), "saved": int(time.time())}
    if look.get("locked"):
        for other in looks():
            if other.get("locked") and other.get("slug") != look["slug"]:
                other["locked"] = False
                write_json(os.path.join(LOOKS, other["slug"] + ".json"), other)
    write_json(os.path.join(LOOKS, look["slug"] + ".json"), look)
    return look


SHEET_OK = re.compile(r"^(n|ne|se|s|sw|nw)_(idle|walk|attack|hit|death|cast|still)$")
LEGACY = {"s": "front", "n": "back"}


def save_sheets(slug: str, look: str, sheets: dict) -> list:
    item = load(slug)
    if not item:
        raise Refused(404, "no_item", "No such model.")
    look = slug_of(look) or "look"
    out = os.path.join(folder(item["slug"]), "sheets", look)
    written = []
    for name, data_url in (sheets or {}).items():
        if not SHEET_OK.match(name) or not str(data_url).startswith("data:image/png;base64,"):
            continue
        png = base64.b64decode(str(data_url).split(",", 1)[1])
        write_atomic(os.path.join(out, name + ".png"), png)
        written.append(name)
    return written


def omen_zip(slug: str, look: str) -> bytes:
    """sprite_assets/<Unit>/ ready to drop into the Last Omen project: the six facings by compass, plus the
    names today's game reads (front_* from s_*, back_* from n_*) so it loads before the 6-facing build."""
    item = load(slug)
    if not item:
        raise Refused(404, "no_item", "No such model.")
    src = os.path.join(folder(item["slug"]), "sheets", slug_of(look))
    if not os.path.isdir(src):
        raise Refused(404, "no_sheets", "Render the sheets first.")
    unit = item["name"].replace(" ", "")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(os.listdir(src)):
            facing, _, anim = name[:-4].partition("_")
            with open(os.path.join(src, name), "rb") as f:
                png = f.read()
            z.writestr(f"sprite_assets/{unit}/{name}", png)
            if facing in LEGACY:
                z.writestr(f"sprite_assets/{unit}/{LEGACY[facing]}_{anim}.png", png)
    return buffer.getvalue()


# --------------------------------------------------------------------------------- routes
def _ok(fn):
    def wrapped(request):
        try:
            return fn(request)
        except Refused as e:
            return e.status, {"error": e.message, "code": e.code}
    return wrapped


@frame.route("GET", "/api/3d/state")
@_ok
def _state(request):
    book = ledger()
    return {"key": masked(key()), "budget": book["budget"], "spent": book["spent"], "items": items(),
            "looks": looks(), "anims": list(ANIMS), "costs": COST}


@frame.route("POST", "/api/3d/key")
@_ok
def _key(request):
    set_key(request.json.get("key", ""))
    return {"ok": True, "key": masked(key())}


@frame.route("POST", "/api/3d/key/test")
@_ok
def _key_test(request):
    answer = balance()
    return {"ok": True, "balance": answer.get("balance"), "monthly": answer.get("monthly_credits"),
            "permanent": answer.get("permanent_credits")}


@frame.route("POST", "/api/3d/budget")
@_ok
def _budget(request):
    book = set_budget(int(request.json.get("budget", DEFAULT_BUDGET) or 0), bool(request.json.get("reset")))
    return {"ok": True, "budget": book["budget"], "spent": book["spent"]}


@frame.route("POST", "/api/3d/item")
@_ok
def _item(request):
    j = request.json
    return {"ok": True, "item": new_item(j.get("name", ""), j.get("kind", "unit"), j.get("description", ""),
                                         j.get("body", "biped"), j.get("anims"))}


@frame.route("POST", "/api/3d/item/update")
@_ok
def _item_update(request):
    item = load(request.json.get("slug", ""))
    if not item:
        raise Refused(404, "no_item", "No such model.")
    overrides = request.json.get("action_overrides")
    if isinstance(overrides, dict):
        item["action_overrides"] = {k: v for k, v in overrides.items() if k in ANIMS}
    redo = request.json.get("redo")                            # forget a step (and what depends on it)
    if redo in ("concept", "model", "rig") or (isinstance(redo, str) and redo.startswith("anim:")):
        order = ["concept", "model", "rig"]
        drop = [s for s in list(item["steps"]) if s == redo or (redo in order and (
            s.startswith("anim:") or (s in order and order.index(s) >= order.index(redo))))]
        for s in drop:
            item["steps"].pop(s, None)
            item["tasks"].pop(s, None)
    save(item)
    return {"ok": True, "item": item}


@frame.route("POST", "/api/3d/delete")
@_ok
def _delete(request):
    slug = slug_of(request.json.get("slug", ""))
    here = folder(slug)
    if slug and os.path.isdir(here):
        for base, dirs, names in os.walk(here, topdown=False):
            for n in names:
                os.remove(os.path.join(base, n))
            for d in dirs:
                os.rmdir(os.path.join(base, d))
        os.rmdir(here)
    return {"ok": True}


@frame.route("POST", "/api/3d/estimate")
@_ok
def _estimate(request):
    return estimate([slug_of(s) for s in request.json.get("slugs", [])])


@frame.route("POST", "/api/3d/run")
@_ok
def _run(request):
    slugs = [slug_of(s) for s in request.json.get("slugs", [])]
    shown = estimate(slugs)
    if int(request.json.get("confirm_total", -1)) != shown["total"]:
        raise Refused(409, "price_changed", f"The price is now {shown['total']} credits — check and press again.")
    if not shown["fits"]:
        raise Refused(402, "budget", f"{shown['total']} credits would cross the budget "
                      f"({shown['spent']} of {shown['budget']} spent). Raise the budget first.")
    return {"ok": True, "started": start(slugs), "estimate": shown}


@frame.route("POST", "/api/3d/bakeoff")
@_ok
def _bakeoff(request):
    slugs = ensure_bakeoff()
    return {"ok": True, "slugs": slugs, "estimate": estimate(slugs)}


@frame.route("GET", "/api/3d/file")
@_ok
def _file(request):
    slug = slug_of(request.query.get("slug", ""))
    name = os.path.basename(request.query.get("name", ""))
    path = os.path.join(folder(slug), name)
    if not slug or not name.endswith((".glb", ".png")) or not os.path.isfile(path):
        raise Refused(404, "no_file", "No such file.")
    with open(path, "rb") as f:
        body = f.read()
    return frame.raw(body, "model/gltf-binary" if name.endswith(".glb") else "image/png")


@frame.route("GET", "/api/3d/looks")
@_ok
def _looks(request):
    return {"looks": looks()}


@frame.route("POST", "/api/3d/look")
@_ok
def _look(request):
    return {"ok": True, "look": save_look(request.json.get("look") or {})}


@frame.route("POST", "/api/3d/sheets")
@_ok
def _sheets(request):
    j = request.json
    return {"ok": True, "written": save_sheets(j.get("slug", ""), j.get("look", ""), j.get("sheets") or {})}


@frame.route("GET", "/api/3d/omen.zip")
@_ok
def _omen(request):
    return frame.raw(omen_zip(request.query.get("slug", ""), request.query.get("look", "")), "application/zip")
