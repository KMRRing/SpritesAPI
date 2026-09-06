"""SpritesAPI — text instructions in, pixel art sprites out, kept in a folder that travels.

Every sprite is one file: `<DATA>/sprites/<id>.json`, holding the prompt that made it, the settings, its
dimensions, what it cost, and the PNG itself as base64. One file per record because the sync is newest-wins
per file and never a merge — an index that every device rewrote would be the one thing two devices could
both lose. A name beginning with a dot never travels, which is how a device can keep a large set to itself.

The SpriteLab key is at `<DATA>/.spritelab-key` for the same reason: `datasync.travels()` refuses any file
whose name starts with a dot, so the key stays on the device it was typed into. Each device is keyed once.

Four ways in, all of them text:

    sprite   POST /generate   one sprite, 16-512px tall             1 CR epic / 6 CR mythic
    micro    POST /micro      an exact NxN icon, 16-64px            3 CR epic / 10 CR mythic
    pack     POST /pack       a whole grid of related sprites       2 CR epic / 9 CR mythic per grid
    unit     a run of /generate calls: one anchor, then the rest carrying its `style_reference_id`,
             so a cast of characters shares one palette, outline weight and proportions.

Retuning is free: `/resize` re-runs SpriteLab's local pipeline on a sprite it already holds, so the colour
count and outline can be changed after the fact without another model call or another credit.

`SPRITELAB_API` redirects the calls (the tests point it at a stub); `SPRITELAB_KEY` overrides the key file.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import struct
import threading
import time
import urllib.error
import urllib.request
import zipfile

import frame

API = (os.environ.get("SPRITELAB_API") or "https://spritelab.dev/api/v1").rstrip("/")
SPRITES = os.path.join(frame.DATA, "sprites")
KEY_FILE = os.path.join(frame.DATA, ".spritelab-key")          # the dot keeps it out of the sync
SETTINGS_FILE = os.path.join(frame.DATA, ".settings.json")     # per-device, so it does not travel either
TIMEOUT = 240                                                   # an 8x8 pack is the slow one
MAX_PROMPT = 2000
MAX_STATES = 16

make_server = frame.make_server                    # the iOS launcher runs the app inside its own process

#: mode -> (endpoint, cost per quality). The costs are SpriteLab's, shown before the button is pressed.
MODES = {
    "sprite": ("/generate", {"epic": 1, "mythic": 6}),
    "micro": ("/micro", {"epic": 3, "mythic": 10}),
    "pack": ("/pack", {"epic": 2, "mythic": 9}),
}
DIRECTIONS = ("auto", "front", "left", "right", "back", "top", "angled")
GRIDS = tuple(f"{n}x{n}" for n in range(2, 9))
VARIANCE = ("variants", "family", "wild")
NAME_OK = re.compile(r"[^A-Za-z0-9 _-]")
ID_OK = re.compile(r"[A-Za-z0-9._-]{1,80}")


# --------------------------------------------------------------------------------- the key, and only here
def key() -> str:
    if os.environ.get("SPRITELAB_KEY"):
        return os.environ["SPRITELAB_KEY"].strip()
    try:
        with open(KEY_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def set_key(value: str) -> None:
    value = value.strip()
    if not value:
        if os.path.exists(KEY_FILE):
            os.remove(KEY_FILE)
        return
    write_atomic(KEY_FILE, (value + "\n").encode("utf-8"))
    try:
        os.chmod(KEY_FILE, 0o600)
    except OSError:                                            # Windows and Pythonista shrug at this
        pass


def masked(value: str) -> str:
    return f"{value[:8]}\u2026{value[-4:]}" if len(value) > 14 else ("set" if value else "")


# --------------------------------------------------------------------------------- this device's choices
def settings() -> dict:
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            kept = json.load(f)
    except (OSError, ValueError):
        kept = {}
    return {"sync_sprites": bool(kept.get("sync_sprites", True))}


def save_settings(changes: dict) -> dict:
    now = {**settings(), **changes}
    write_atomic(SETTINGS_FILE, json.dumps(now, indent=1).encode("utf-8"))
    return now


# --------------------------------------------------------------------------------- files
def write_atomic(path: str, data: bytes) -> None:
    """Write `.tmp` then rename: a half-written sprite is never a sprite the sync can pick up."""
    os.makedirs(os.path.dirname(path) or frame.DATA, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def sprite_path(sprite_id: str) -> str:
    """Whichever of the two names this record already has, or the one this device's setting asks for.
    The dotted name is the same record kept off GitHub — `datasync.travels()` skips it by its leading dot."""
    travelling = os.path.join(SPRITES, f"{sprite_id}.json")
    private = os.path.join(SPRITES, f".{sprite_id}.json")
    if os.path.exists(private):
        return private
    if os.path.exists(travelling):
        return travelling
    return travelling if settings()["sync_sprites"] else private


def new_id(prefix: str = "s") -> str:
    """Sortable to the millisecond. `created_at` only has seconds, and a unit draws several sprites inside
    one of them, so the id is what puts them back in the order they were made."""
    at = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(at))
    return f"{prefix}{stamp}{int(at % 1 * 1000):03d}-{base64.b32encode(os.urandom(5)).decode().lower()}"


def save(record: dict) -> dict:
    path = sprite_path(record["id"])
    write_atomic(path, json.dumps(record, indent=1, sort_keys=True).encode("utf-8"))
    _summaries.pop(path, None)
    return record


def load(sprite_id: str) -> dict | None:
    if not ID_OK.fullmatch(sprite_id or ""):
        return None                                            # no path from the page ever reaches open()
    try:
        with open(sprite_path(sprite_id), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


_summaries: dict = {}                                          # path -> (mtime, size, summary)


def summary(record: dict) -> dict:
    """Everything but the pixels. The gallery reads hundreds of these; the PNG is fetched one at a time."""
    return {k: v for k, v in record.items() if k != "image_b64"}


def catalogue(include_deleted: bool = False) -> list:
    """Newest first. The directory is the index — there is no index file for two devices to fight over."""
    out = []
    for name in sorted(os.listdir(SPRITES)) if os.path.isdir(SPRITES) else []:
        if not name.endswith(".json"):
            continue
        path = os.path.join(SPRITES, name)
        try:
            stamp = os.stat(path)
        except OSError:
            continue
        cached = _summaries.get(path)
        if not cached or cached[0] != stamp.st_mtime or cached[1] != stamp.st_size:
            record = load(name[:-5].lstrip("."))
            if record is None:
                continue
            cached = (stamp.st_mtime, stamp.st_size, {**summary(record), "travels": not name.startswith(".")})
            _summaries[path] = cached
        if cached[2].get("deleted") and not include_deleted:
            continue
        out.append(cached[2])
    return sorted(out, key=lambda r: (r.get("created_at") or "", r.get("id") or ""), reverse=True)


def units(stored: list) -> list:
    """The gallery groups by unit, because a unit is what gets exported and dropped into the game."""
    seen: dict = {}
    for sprite in reversed(stored):                            # oldest first, so states list in draw order
        name = sprite.get("unit") or ""
        if not name:
            continue
        group = seen.setdefault(name, {"unit": name, "count": 0, "states": [], "at": ""})
        group["count"] += 1
        if sprite.get("state") and sprite["state"] not in group["states"]:
            group["states"].append(sprite["state"])
        group["at"] = max(group["at"], sprite.get("created_at") or "")
    return sorted(seen.values(), key=lambda g: g["at"], reverse=True)


def anchor() -> dict | None:
    """The one sprite every other sprite is matched to. Marked on the record, so there is no shared file."""
    marked = [s for s in catalogue() if s.get("anchor") and s.get("spritelab_id")]
    return marked[0] if marked else None


# --------------------------------------------------------------------------------- PNG
def png_size(data: bytes) -> tuple:
    """Width and height out of the IHDR chunk. He pads every frame to a square himself, so what came back
    is worth recording, and `/resize` needs the current dimensions to retune without changing them."""
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return 0, 0
    return struct.unpack(">II", data[16:24])


def png_of(value) -> str:
    """Both response shapes end as one base64 string: raw PNG bytes, a b64 field, or a data URL."""
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    text = str(value or "")
    return text.split(",", 1)[1] if text.startswith("data:") else text


def pixels(record: dict) -> bytes:
    try:
        return base64.b64decode(record.get("image_b64") or "")
    except (ValueError, TypeError):
        return b""


# --------------------------------------------------------------------------------- SpriteLab
class Refused(Exception):
    """SpriteLab said no, and said why. The code is stable; the message is for the page."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def call(path: str, body: dict | None = None, method: str = "POST") -> tuple:
    """One round trip. Returns (parsed body, headers) — /generate answers PNG bytes, the rest answer JSON."""
    token = key()
    if not token:
        raise Refused(401, "no_key", "No SpriteLab key on this device. Add one under Key.")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        API + path, data=data, method=method,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                 "Content-Type": "application/json", "User-Agent": f"spritesapi/{frame.version()}"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            raw, headers = response.read(), dict(response.headers)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            problem = json.loads(raw or b"{}")
        except ValueError:
            problem = {}
        raise Refused(e.code, problem.get("code") or "http_error",
                      problem.get("error") or f"SpriteLab answered {e.code}.") from None
    except (urllib.error.URLError, OSError) as e:
        raise Refused(503, "unreachable", f"Could not reach {API}: {e}") from None
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return raw, headers
    try:
        return json.loads(raw or b"{}"), headers
    except ValueError:
        raise Refused(502, "bad_response", "SpriteLab sent something that was neither JSON nor a PNG.") from None


def remaining_credits(answer, headers) -> object:
    left = headers.get("X-SpriteLab-Credits-Remaining")
    if left is None and isinstance(answer, dict):
        left = answer.get("credits_remaining")
    return left


def record_for(mode: str, sent: dict, image_b64: str, extra: dict) -> dict:
    width, height = png_size(base64.b64decode(image_b64 or "") if image_b64 else b"")
    return {"id": new_id(), "mode": mode, "prompt": sent.get("prompt", ""), "settings": sent,
            "image_b64": image_b64, "width": width, "height": height,
            "created_at": frame.datasync.now(), "device": frame.datasync.device(),
            "app_version": frame.version(), **extra}


# --------------------------------------------------------------------------------- reading the page's form
def whole(value, low: int, high: int, fallback):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return fallback


def one_of(value, allowed: tuple, fallback: str) -> str:
    value = str(value or "").strip().lower()
    return value if value in allowed else fallback


def tidy(value, limit: int = MAX_PROMPT) -> str:
    return " ".join(str(value or "").split())[:limit]


def clean_name(value: str, limit: int = 40) -> str:
    return NAME_OK.sub("", str(value or "")).strip()[:limit]


def prompt_from(request) -> str:
    text = tidy(request.json.get("prompt"))
    if not text:
        raise Refused(400, "bad_prompt", "A prompt is needed \u2014 say what to draw.")
    return text


def tuning(source: dict) -> dict:
    """The two free-to-change fields worth setting up front. Both can also be redone later for nothing."""
    out = {}
    colours = whole(source.get("max_colours"), 2, 64, None)
    outline = whole(source.get("outline_thickness"), 0, 4, None)
    if colours is not None:
        out["max_colours"] = colours
    if outline is not None:
        out["outline_thickness"] = outline
    return out


def sprite_body(source: dict, prompt: str, reference: str = "") -> dict:
    """A /generate body. Width is never sent: with a matching height it forces the square canvas, which
    stretches anything that is not square. Direction is dropped when a reference is set, because SpriteLab
    ignores it there — a matched sprite's facing has to be carried by the wording of the prompt."""
    body = {"prompt": prompt,
            "quality": one_of(source.get("quality"), ("epic", "mythic"), "epic"),
            "height": whole(source.get("height"), 16, 512, 128),
            "detail": whole(source.get("detail"), 1, 3, 1),
            **tuning(source)}
    if source.get("isometric"):
        body["isometric"] = True
    if reference:
        body["style_reference_id"] = reference
    else:
        body["direction"] = one_of(source.get("direction"), DIRECTIONS, "right")
    notes = tidy(source.get("style_notes"), 400)
    if notes:
        body["style_notes"] = notes
    return body


def build_request(mode: str, request) -> dict:
    """The page's form, turned into exactly the fields SpriteLab documents for that mode."""
    prompt = prompt_from(request)
    if mode == "sprite":
        return sprite_body(request.json, prompt, str(request.json.get("style_reference_id") or "").strip())
    body = {"prompt": prompt, "quality": one_of(request.json.get("quality"), ("epic", "mythic"), "epic")}
    if mode == "micro":
        body["size"] = whole(request.json.get("size"), 16, 64, 32)
        body["detail"] = one_of(request.json.get("detail"), ("clean", "detailed"), "clean")
        notes = tidy(request.json.get("style_notes"), 400)
        if notes:
            body["style_notes"] = notes
        return body
    body["grid"] = one_of(request.json.get("grid"), GRIDS, "3x3")
    body["variance"] = one_of(request.json.get("variance"), VARIANCE, "family")
    return body


def refusal(e: Refused) -> tuple:
    return e.status, {"error": e.message, "code": e.code}


# --------------------------------------------------------------------------------- a unit, state by state
JOBS: dict = {}
JOBS_LOCK = threading.Lock()


def plan_from(request) -> dict:
    """A unit: one base description, and a line per state appended to it. The first state is the anchor
    unless an existing one is named, and every state after it carries that anchor's SpriteLab id."""
    unit = clean_name(request.json.get("unit"))
    base = tidy(request.json.get("prompt"))
    if not unit:
        raise Refused(400, "bad_unit", "The unit needs a name \u2014 it becomes the folder.")
    if not base:
        raise Refused(400, "bad_prompt", "The unit needs a base description.")
    states = []
    for raw in (request.json.get("states") or [])[:MAX_STATES]:
        name = clean_name((raw or {}).get("name")).replace(" ", "_")
        if not name:
            continue
        states.append({"name": name, "line": tidy(raw.get("line"), 600),
                       "direction": one_of(raw.get("direction"), DIRECTIONS, "front")})
    if not states:
        raise Refused(400, "bad_states", "A unit needs at least one state.")
    existing = str(request.json.get("anchor_id") or "").strip()
    return {"unit": unit, "prompt": base, "states": states, "anchor_id": existing,
            "anchor_quality": one_of(request.json.get("anchor_quality"), ("epic", "mythic"), "mythic"),
            "shared": {k: request.json.get(k) for k in
                       ("height", "detail", "max_colours", "outline_thickness", "style_notes", "isometric")}}


def plan_cost(plan: dict) -> int:
    per_anchor = MODES["sprite"][1][plan["anchor_quality"]]
    if plan["anchor_id"]:
        return len(plan["states"])
    return per_anchor + max(0, len(plan["states"]) - 1)


def run_unit(job_id: str, plan: dict) -> None:
    """Sequential on purpose: the anchor has to come back before anything can reference it, and stopping at
    the first refusal is what keeps a bad key or an empty balance from spending three more calls."""
    reference = plan["anchor_id"]
    for index, state in enumerate(plan["states"]):
        first = index == 0 and not plan["anchor_id"]
        prompt = f"{plan['prompt']} {state['line']}".strip()
        source = {**plan["shared"], "direction": state["direction"],
                  "quality": plan["anchor_quality"] if first else "epic"}
        with JOBS_LOCK:
            JOBS[job_id]["steps"][index]["status"] = "drawing"
        try:
            body = sprite_body(source, prompt, "" if first else reference)
            answer, headers = call("/generate", body)
        except Refused as e:
            with JOBS_LOCK:
                JOBS[job_id]["steps"][index].update(status="failed", error=e.message, code=e.code)
                JOBS[job_id].update(done=True, error=e.message, code=e.code)
            return
        image = png_of(answer if isinstance(answer, (bytes, bytearray)) else (answer or {}).get("image_b64"))
        sprite_id = (headers.get("X-SpriteLab-Sprite-Id", "")
                     if isinstance(answer, (bytes, bytearray)) else (answer or {}).get("id", ""))
        record = save(record_for("sprite", body, image,
                                 {"spritelab_id": sprite_id, "cost": MODES["sprite"][1][body["quality"]],
                                  "unit": plan["unit"], "state": state["name"],
                                  **({"anchor": True} if first and not anchor() else {})}))
        if first and sprite_id:
            reference = sprite_id
        with JOBS_LOCK:
            JOBS[job_id]["steps"][index].update(status="drawn", id=record["id"], anchor=first)
            JOBS[job_id]["credits_remaining"] = remaining_credits(answer, headers)
    with JOBS_LOCK:
        JOBS[job_id].update(done=True)


def job_snapshot(job_id: str) -> dict | None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        return json.loads(json.dumps(job)) if job else None


def a_job_is_running() -> bool:
    with JOBS_LOCK:
        return any(not j["done"] for j in JOBS.values())


# ---------------------------------------------------------------------------------------------------------
# The routes.
# ---------------------------------------------------------------------------------------------------------
@frame.route("GET", "/api/sprites")
def list_sprites(request):
    stored = catalogue()
    return {"sprites": stored, "count": len(stored), "units": units(stored), "anchor": anchor(),
            "keyed": bool(key()), "key": masked(key()), "api": API, "settings": settings(),
            "modes": {m: {"endpoint": e, "cost": c} for m, (e, c) in MODES.items()}}


@frame.route("GET", "/api/sprite")
def one_sprite(request):
    record = load(request.query.get("id", ""))
    if record is None:
        return 404, {"error": "no such sprite", "code": "not_found"}
    return record


@frame.route("GET", "/api/sprite.png")
def sprite_png(request):
    record = load(request.query.get("id", ""))
    body = pixels(record) if record else b""
    if not body:
        return 404, {"error": "no such sprite", "code": "not_found"}
    return frame.raw(body, "image/png")


@frame.route("GET", "/api/unit.zip")
def unit_zip(request):
    """A unit as the game wants it: one folder, one PNG per state, named after the state."""
    wanted = clean_name(request.query.get("unit", ""))
    frames = [s for s in catalogue() if (s.get("unit") or "") == wanted and wanted]
    if not frames:
        return 404, {"error": "no such unit", "code": "not_found"}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for order, sprite in enumerate(reversed(frames)):       # frames arrive newest first
            record = load(sprite["id"])
            body = pixels(record) if record else b""
            if not body:
                continue
            name = sprite.get("state") or f"frame_{order + 1}"
            z.writestr(f"{wanted}/{name}.png", body)
    return frame.raw(buffer.getvalue(), "application/zip")


@frame.route("POST", "/api/generate")
def generate(request):
    """Text in, sprites out. A pack answers with a whole grid, so this always returns a list."""
    mode = one_of(request.json.get("mode"), tuple(MODES), "sprite")
    endpoint, costs = MODES[mode]
    try:
        sent = build_request(mode, request)
        answer, headers = call(endpoint, sent)
    except Refused as e:
        return refusal(e)

    made = []
    if mode == "pack":
        cells = answer.get("cells") if isinstance(answer, dict) else None
        if not cells:
            return 502, {"error": "SpriteLab returned a pack with no cells.", "code": "bad_response"}
        for cell in cells:
            made.append(save(record_for(mode, sent, png_of(cell.get("image_b64")),
                                        {"spritelab_id": answer.get("id", ""), "cost": answer.get("cost"),
                                         "cell": cell.get("index"), "grid": sent.get("grid")})))
    else:
        as_png = isinstance(answer, (bytes, bytearray))
        image = png_of(answer if as_png else answer.get("image_b64"))
        if not image:
            return 502, {"error": "SpriteLab returned no image.", "code": "bad_response"}
        extra = {"spritelab_id": headers.get("X-SpriteLab-Sprite-Id", "") if as_png else answer.get("id", ""),
                 "cost": costs.get(sent["quality"]) if as_png else answer.get("cost")}
        if mode == "micro":
            extra["size"] = sent.get("size")
        made.append(save(record_for(mode, sent, image, extra)))

    return {"sprites": [summary(r) for r in made], "credits_remaining": remaining_credits(answer, headers)}


@frame.route("POST", "/api/unit")
def draw_unit(request):
    """Starts the run and answers at once: four mythic calls can take minutes, and a page waiting on a
    single fetch with nothing to show is how a person ends up pressing the button twice."""
    if a_job_is_running():
        return 409, {"error": "a unit is already being drawn", "code": "busy"}
    try:
        plan = plan_from(request)
    except Refused as e:
        return refusal(e)
    job_id = new_id("j")
    with JOBS_LOCK:
        JOBS.clear()                                           # one at a time; the sprites are the record
        JOBS[job_id] = {"id": job_id, "unit": plan["unit"], "cost": plan_cost(plan), "done": False,
                        "error": "", "credits_remaining": None,
                        "steps": [{"name": s["name"], "status": "waiting"} for s in plan["states"]]}
    threading.Thread(target=run_unit, args=(job_id, plan), daemon=True).start()
    return job_snapshot(job_id)


@frame.route("GET", "/api/job")
def job(request):
    found = job_snapshot(request.query.get("id", ""))
    if found is None:
        return 404, {"error": "no such run", "code": "not_found"}
    return found


@frame.route("POST", "/api/retune")
def retune(request):
    """Free: /resize re-runs SpriteLab's own pipeline on a sprite it already holds. No model call, no credit.
    The dimensions go back unchanged, so this only moves the colour count and the outline."""
    record = load(str(request.json.get("id") or ""))
    if record is None:
        return 404, {"error": "no such sprite", "code": "not_found"}
    if not record.get("spritelab_id"):
        return 400, {"error": "this sprite has no SpriteLab id to retune", "code": "no_spritelab_id"}
    width, height = record.get("width") or 0, record.get("height") or 0
    if not (width and height):
        return 400, {"error": "this sprite's dimensions were not recorded", "code": "no_size"}
    asked = tuning(request.json)
    if not asked:
        return 400, {"error": "nothing to change", "code": "bad_request"}
    try:
        answer, _ = call("/resize", {"sprite_id": record["spritelab_id"], "width": width,
                                     "height": height, **asked})
    except Refused as e:
        return refusal(e)
    image = png_of(answer if isinstance(answer, (bytes, bytearray)) else (answer or {}).get("image_b64"))
    if not image:
        return 502, {"error": "SpriteLab returned no image.", "code": "bad_response"}
    save({**record, "image_b64": image, "settings": {**(record.get("settings") or {}), **asked},
          "retuned_at": frame.datasync.now()})
    return {"ok": True, "id": record["id"], **asked}


@frame.route("POST", "/api/enhance")
def enhance(request):
    """Free: a rough instruction rewritten into a fuller one. Nothing is stored."""
    try:
        answer, _ = call("/enhance-prompt", {"prompt": prompt_from(request)})
    except Refused as e:
        return refusal(e)
    return {"enhanced": (answer or {}).get("enhanced", "") if isinstance(answer, dict) else ""}


@frame.route("GET", "/api/credits")
def credits(request):
    try:
        answer, _ = call("/credits", method="GET")
    except Refused as e:
        return refusal(e)
    answer = answer if isinstance(answer, dict) else {}
    return {"credits": answer.get("credits"), "tier": answer.get("tier", "")}


@frame.route("POST", "/api/key")
def save_key(request):
    """Checked against /credits before it is kept, so a bad paste is said out loud rather than stored."""
    given = str(request.json.get("key") or "").strip()
    if not given:
        set_key("")
        return {"keyed": False, "key": ""}
    previous = key()
    set_key(given)
    try:
        answer, _ = call("/credits", method="GET")
    except Refused as e:
        set_key(previous)
        return refusal(e)
    answer = answer if isinstance(answer, dict) else {}
    return {"keyed": True, "key": masked(given), "credits": answer.get("credits"),
            "tier": answer.get("tier", "")}


@frame.route("POST", "/api/settings")
def change_settings(request):
    """Whether this device's sprites go to GitHub. Ninety units is 360 files, each its own commit on every
    push — worth turning off on a device that is only making them."""
    return save_settings({"sync_sprites": bool(request.json.get("sync_sprites"))})


@frame.route("POST", "/api/anchor")
def set_anchor(request):
    """One sprite is the army's style. Marked on the records themselves, so there is no shared index file
    for two devices to overwrite in the same minute."""
    wanted = str(request.json.get("id") or "")
    for sprite in catalogue():
        if sprite.get("anchor") and sprite["id"] != wanted:
            record = load(sprite["id"])
            if record:
                save({k: v for k, v in record.items() if k != "anchor"})
    if not wanted:
        return {"anchor": None}
    record = load(wanted)
    if record is None:
        return 404, {"error": "no such sprite", "code": "not_found"}
    if not record.get("spritelab_id"):
        return 400, {"error": "this sprite has no SpriteLab id to match against", "code": "no_spritelab_id"}
    return {"anchor": summary(save({**record, "anchor": True}))}


@frame.route("POST", "/api/sprite/delete")
def delete_sprite(request):
    """A tombstone, not a deletion: removing the file only means the next pull fetches it back. Rewriting the
    record without its pixels is the one form of forgetting this sync understands."""
    record = load(str(request.json.get("id") or ""))
    if record is None:
        return 404, {"error": "no such sprite", "code": "not_found"}
    save({**summary(record), "deleted": True, "deleted_at": frame.datasync.now(),
          "deleted_by": frame.datasync.device()})
    return {"ok": True, "id": record["id"]}


# ---------------------------------------------------------------------------------------------------------
# Routes go ABOVE this line. Anything written below it is never reached, because main() does not return
# until the app stops. test_system.py fails the build if a route ends up down here.
# ---------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    raise SystemExit(frame.main())
