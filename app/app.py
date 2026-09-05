"""SpritesAPI — text instructions in, pixel art sprites out, kept in a folder that travels.

Every sprite is one file: `<DATA>/sprites/<id>.json`, holding the prompt that made it, the settings, what it
cost, and the PNG itself as base64. One file per record because the sync is newest-wins per file and never a
merge — an index that every device rewrote would be the one thing two devices could both lose.

The SpriteLab key is the exception. It lives at `<DATA>/.spritelab-key`, and the leading dot is load-bearing:
`datasync.travels()` refuses any file whose name starts with one, so the key stays on the device it was typed
into and never reaches the repository. Each device is keyed once, by hand.

Three modes, all of them text in:

    sprite   POST /generate   one sprite, 16-512px tall            1 CR epic / 6 CR mythic
    micro    POST /micro      an exact NxN icon, 16-64px           3 CR epic / 10 CR mythic
    pack     POST /pack       a whole grid of related sprites      2 CR epic / 9 CR mythic, per grid

`SPRITELAB_API` redirects the calls (the tests point it at a stub); `SPRITELAB_KEY` overrides the key file.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request

import frame

API = (os.environ.get("SPRITELAB_API") or "https://spritelab.dev/api/v1").rstrip("/")
SPRITES = os.path.join(frame.DATA, "sprites")
KEY_FILE = os.path.join(frame.DATA, ".spritelab-key")          # the dot keeps it out of the sync
TIMEOUT = 240                                                   # an 8x8 pack is the slow one
MAX_PROMPT = 2000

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
    return os.path.join(SPRITES, f"{sprite_id}.json")


def new_id(prefix: str = "s") -> str:
    return f"{prefix}{time.strftime('%Y%m%d-%H%M%S')}-{base64.b32encode(os.urandom(5)).decode().lower()}"


def save(record: dict) -> dict:
    write_atomic(sprite_path(record["id"]), json.dumps(record, indent=1, sort_keys=True).encode("utf-8"))
    _summaries.pop(sprite_path(record["id"]), None)
    return record


def load(sprite_id: str) -> dict | None:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", sprite_id or ""):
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
            record = load(name[:-5])
            if record is None:
                continue
            cached = (stamp.st_mtime, stamp.st_size, summary(record))
            _summaries[path] = cached
        if cached[2].get("deleted") and not include_deleted:
            continue
        out.append(cached[2])
    return sorted(out, key=lambda r: r.get("created_at") or "", reverse=True)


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
        raise Refused(401, "no_key", "No SpriteLab key on this device. Add one below.")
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


def png_of(value) -> str:
    """Both response shapes end as one base64 string: raw PNG bytes, a b64 field, or a data URL."""
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    text = str(value or "")
    return text.split(",", 1)[1] if text.startswith("data:") else text


def record_for(mode: str, sent: dict, image_b64: str, extra: dict) -> dict:
    return {"id": new_id(), "mode": mode, "prompt": sent.get("prompt", ""), "settings": sent,
            "image_b64": image_b64, "created_at": frame.datasync.now(), "device": frame.datasync.device(),
            "app_version": frame.version(), **extra}


# --------------------------------------------------------------------------------- reading the page's form
def whole(value, low: int, high: int, fallback: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return fallback


def one_of(value, allowed: tuple, fallback: str) -> str:
    value = str(value or "").strip().lower()
    return value if value in allowed else fallback


def prompt_from(request) -> str:
    text = " ".join(str(request.json.get("prompt") or "").split())
    if not text:
        raise Refused(400, "bad_prompt", "A prompt is needed \u2014 say what to draw.")
    return text[:MAX_PROMPT]


def build_request(mode: str, request) -> dict:
    """The page's form, turned into exactly the fields SpriteLab documents for that mode."""
    body = {"prompt": prompt_from(request),
            "quality": one_of(request.json.get("quality"), ("epic", "mythic"), "epic")}
    if mode == "sprite":
        body["height"] = whole(request.json.get("height"), 16, 512, 128)
        body["detail"] = whole(request.json.get("detail"), 1, 3, 1)
        reference = str(request.json.get("style_reference_id") or "").strip()
        if request.json.get("isometric"):
            body["isometric"] = True
        if reference:
            body["style_reference_id"] = reference             # a whole cast in one palette
        else:
            body["direction"] = one_of(request.json.get("direction"), DIRECTIONS, "right")
    elif mode == "micro":
        body["size"] = whole(request.json.get("size"), 16, 64, 32)
        body["detail"] = one_of(request.json.get("detail"), ("clean", "detailed"), "clean")
    else:
        body["grid"] = one_of(request.json.get("grid"), GRIDS, "3x3")
        body["variance"] = one_of(request.json.get("variance"), VARIANCE, "family")
    notes = " ".join(str(request.json.get("style_notes") or "").split())
    if notes and mode != "pack":
        body["style_notes"] = notes[:400]
    return body


def refusal(e: Refused) -> tuple:
    return e.status, {"error": e.message, "code": e.code}


def remaining_credits(answer, headers) -> object:
    left = headers.get("X-SpriteLab-Credits-Remaining")
    if left is None and isinstance(answer, dict):
        left = answer.get("credits_remaining")
    return left


# ---------------------------------------------------------------------------------------------------------
# The routes.
# ---------------------------------------------------------------------------------------------------------
@frame.route("GET", "/api/sprites")
def list_sprites(request):
    stored = catalogue()
    return {"sprites": stored, "count": len(stored), "keyed": bool(key()), "key": masked(key()),
            "api": API, "modes": {m: {"endpoint": e, "cost": c} for m, (e, c) in MODES.items()}}


@frame.route("GET", "/api/sprite")
def one_sprite(request):
    record = load(request.query.get("id", ""))
    if record is None:
        return 404, {"error": "no such sprite", "code": "not_found"}
    return record


@frame.route("GET", "/api/sprite.png")
def sprite_png(request):
    record = load(request.query.get("id", ""))
    if record is None or not record.get("image_b64"):
        return 404, {"error": "no such sprite", "code": "not_found"}
    try:
        return frame.raw(base64.b64decode(record["image_b64"]), "image/png")
    except (ValueError, TypeError):
        return 500, {"error": "the stored image is not readable", "code": "bad_record"}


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
