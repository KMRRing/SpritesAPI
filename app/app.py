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

import frame

API = (os.environ.get("SPRITELAB_API") or "https://spritelab.dev/api/v1").rstrip("/")
SPRITES = os.path.join(frame.DATA, "sprites")
PRESETS = os.path.join(frame.DATA, "presets")                  # one file per preset; they travel
KEY_FILE = os.path.join(frame.DATA, ".spritelab-key")          # the dot keeps it out of the sync
RENAMED_OWNERS = {"KMRRingQA": "KMRRing"}                    # a GitHub account renamed: what devices remembered


def fix_owner(repo: str) -> str:
    owner, _, name = (repo or "").partition("/")
    return f"{RENAMED_OWNERS[owner]}/{name}" if owner in RENAMED_OWNERS and name else (repo or "")


SETTINGS_FILE = os.path.join(frame.DATA, ".settings.json")     # per-device, so it does not travel either
EDITOR_TOOLS = ("draw", "erase", "line", "rect", "fill", "pick", "replace", "pan", "mirror")
CA_FILE = os.path.join(frame.DATA, ".ca-bundle.pem")           # extra roots to trust, if this device needs them
TIMEOUT = 240                                                   # an 8x8 pack is the slow one
MAX_PROMPT = 500                                                # SpriteLab's cap: "Prompt too long (606 chars; max 500)"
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

#: The preset his game starts from: everything but the words. Built in, so it is there on every device
#: before anything has synced; a saved preset with the same name replaces it.
OMEN = {
    "slug": "omen", "name": "Omen", "builtin": True, "mode": "unit",
    "flow": "rotate",                                          # one rotation for the attacks, the idles merged from them
    "settings": {"height": 128, "detail": 2, "max_colours": 24, "outline_thickness": 1, "isometric": False,
                 "style_notes": "muted earthy palette, thick dark outline, flat shading, grim low-fantasy, "
                                "readable at small size"},
    "anchor_quality": "mythic", "match_anchor": True,
    "anchor_quality": "epic",
    "states": [
        # one /rotate: the attack, drawn once, in all eight facings — every facing is a state of its own
        {"name": "attack_S", "direction": "front", "source": "rotate:S", "line": ""},
        {"name": "attack_SW", "direction": "angled", "source": "rotate:SW", "line": ""},
        {"name": "attack_W", "direction": "left", "source": "rotate:W", "line": ""},
        {"name": "attack_NW", "direction": "angled", "source": "rotate:NW", "line": ""},
        {"name": "attack_N", "direction": "back", "source": "rotate:N", "line": ""},
        {"name": "attack_NE", "direction": "angled", "source": "rotate:NE", "line": ""},
        {"name": "attack_E", "direction": "right", "source": "rotate:E", "line": ""},
        {"name": "attack_SE", "direction": "angled", "source": "rotate:SE", "line": ""},
        # two /merge: the idles, transformed from the front (S) and the back (N) attack
        {"name": "front_idle", "direction": "front", "source": "attack_S",
         "line": "Standing at the ready, facing the viewer, idle (not attacking)."},
        {"name": "back_idle", "direction": "back", "source": "attack_N",
         "line": "Seen from directly behind, standing at the ready, idle (not attacking)."},
    ],
}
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


def looks_like_a_spritelab_key(value: str) -> str:
    """Empty when it does; otherwise why not. The Key field hides what was pasted, so the app has to say
    what it was handed — the GitHub token and the SpriteLab key live one dialog apart on the same page."""
    if value.startswith(("github_pat_", "ghp_", "gho_")):
        return (f"That is a GitHub token ({masked(value)}), not a SpriteLab key. SpriteLab keys start "
                "sl_live_ and are made at spritelab.dev/app \u2192 Account \u2192 API keys.")
    if not value.startswith("sl_live_"):
        return (f"SpriteLab keys start sl_live_; this one starts {value[:8]!r} ({len(value)} characters). "
                "Copy it again from spritelab.dev/app \u2192 Account \u2192 API keys.")
    return ""


# --------------------------------------------------------------------------------- this device's choices
def settings() -> dict:
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            kept = json.load(f)
    except (OSError, ValueError):
        kept = {}
    return {"sync_sprites": bool(kept.get("sync_sprites", True)),
            "certificates": "trust-network" if kept.get("certificates") == "trust-network" else "verify",
            "game_repo": fix_owner(str(kept.get("game_repo") or "")), "game_branch": str(kept.get("game_branch") or ""),
            "game_path": str(kept.get("game_path") or ""),
            "editor_keys": {str(k)[:1].lower(): v for k, v in (kept.get("editor_keys") or {}).items()
                            if isinstance(v, str) and v in EDITOR_TOOLS and str(k)}}


def save_settings(changes: dict) -> dict:
    before = settings()
    now = {**before, **changes}
    write_atomic(SETTINGS_FILE, json.dumps(now, indent=1).encode("utf-8"))
    connect_as_configured()
    if now["sync_sprites"] and not before["sync_sprites"]:
        now["moved"] = let_them_travel()                       # "push my sprites" means the ones already here too
    return now


def let_them_travel() -> int:
    """Rename every private record (`.<id>.json`) to its travelling name. The record is the same; only
    whether datasync will carry it changes."""
    moved = 0
    for name in sorted(os.listdir(SPRITES)) if os.path.isdir(SPRITES) else []:
        if name.startswith(".") and name.endswith(".json"):
            os.replace(os.path.join(SPRITES, name), os.path.join(SPRITES, name[1:]))
            _summaries.pop(os.path.join(SPRITES, name), None)
            moved += 1
    return moved


def sync_view() -> dict:
    """What this device would push, without asking GitHub: enough to answer 'where did my sprites go'."""
    travelling = private = 0
    for name in os.listdir(SPRITES) if os.path.isdir(SPRITES) else []:
        if name.endswith(".json"):
            private += name.startswith(".")
            travelling += not name.startswith(".")
    return {"linked": bool(frame.datasync.token() and frame.datasync.repo()), "repo": frame.datasync.repo(),
            "travelling": travelling, "private": private}


# --------------------------------------------------------------------------------- HTTPS on this machine
def ssl_context() -> ssl.SSLContext:
    """How this device verifies HTTPS. A corporate laptop usually sits behind a proxy that re-signs every
    connection with its own certificate; Windows trusts it, Python's OpenSSL often cannot build the chain,
    and every call fails with CERTIFICATE_VERIFY_FAILED. Two ways out, both per device: a PEM of extra
    roots at `.ca-bundle.pem`, or the switch that stops verifying — only on a network whose proxy you would
    trust with the key anyway, because that is exactly what it then sees."""
    return frame.datasync.ssl_context()                        # one rule, shared with datasync and the launcher


_connection: tuple = ()                                        # (mode, bundle mtime) the opener was built for


def connection_wanted() -> tuple:
    try:
        bundle = os.stat(CA_FILE).st_mtime
    except OSError:
        bundle = 0
    return settings()["certificates"], bundle


def connect_as_configured() -> None:
    """Install the context on urllib's global opener, so `datasync` — which runs inside this process when
    the page presses Sync — goes out the same way SpriteLab calls do. Public API, this process only. Rebuilt
    whenever the switch moves or a bundle file appears, so neither needs a restart."""
    global _connection
    wanted = connection_wanted()
    if wanted == _connection:
        return
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl_context())))
    _connection = wanted


connect_as_configured()

import meshy  # noqa: E402  the 3D ribbon's routes; it goes out over the same HTTPS setup as SpriteLab

meshy.before_call = connect_as_configured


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


def preset_path(slug: str) -> str:
    return os.path.join(PRESETS, f"{slug}.json")





OMEN_ROOTED = {
    **OMEN, "slug": "omen-rooted", "name": "Omen · rooted", "flow": "anchor",
    "states": [
        # no facings to rotate: the attack drawn from the words (the description holds the pose), the idle merged
        {"name": "attack_S", "direction": "front", "source": "", "line": ""},
        {"name": "front_idle", "direction": "front", "source": "attack_S",
         "line": "At rest, settled, seams closed, a faint haze of spores."},
    ],
}


def presets() -> list:
    """Built-ins first, then the saved ones, a saved one replacing a built-in of the same name."""
    builtins = {OMEN["slug"]: dict(OMEN), OMEN_ROOTED["slug"]: dict(OMEN_ROOTED)}
    found = dict(builtins)
    for name in sorted(os.listdir(PRESETS)) if os.path.isdir(PRESETS) else []:
        if not name.endswith(".json") or name.startswith("."):
            continue
        try:
            with open(os.path.join(PRESETS, name), encoding="utf-8") as f:
                kept = json.load(f)
        except (OSError, ValueError):
            continue
        key_ = kept.get("slug") or name[:-5]
        if key_ in builtins:                                   # a saved copy of a built-in sits beside it, never over it
            key_ = f"{key_}-saved"
            kept = {**kept, "slug": key_, "name": f"{kept.get('name') or key_} (saved)", "saved_copy_of": kept.get("slug")}
        if kept.get("deleted"):
            found.pop(key_, None)
            continue
        found[key_] = kept
    return sorted(found.values(), key=lambda p: (not p.get("builtin"), p.get("name", "").lower()))


FACING_WORDS = ("front", "back", "left", "right", "top", "angled")


def facing_from(name: str) -> str:
    low = (name or "").lower()
    return next((w for w in FACING_WORDS if w in low), "front")


def shared_prefix(texts: list) -> str:
    """The words every text starts with — a unit's base description, when the parts were not kept."""
    if not texts:
        return ""
    words = [t.split() for t in texts]
    keep = []
    for group in zip(*words):
        if len(set(group)) != 1:
            break
        keep.append(group[0])
    return " ".join(keep)


def preset_from(record: dict) -> dict:
    """Everything a sprite was made with, as a preset: its settings, and for a unit, every state of that
    unit with its own line and facing, and the id the rest were matched to."""
    stored = record.get("settings") or {}
    settings_ = {k: stored[k] for k in ("height", "detail", "max_colours", "outline_thickness", "isometric",
                                        "style_notes", "direction", "quality", "size", "grid", "variance")
                 if k in stored}
    unit = record.get("unit") or ""
    if not unit:
        return {"name": f"From {record.get('prompt', '')[:24]}".strip(), "transient": True,
                "mode": record.get("mode") if record.get("mode") in ("sprite", "micro", "pack") else "sprite",
                "settings": settings_, "reference_id": record.get("spritelab_id") or "",
                "prompt": record.get("prompt") or ""}
    siblings = sorted([s for s in catalogue() if s.get("unit") == unit], key=lambda s: s.get("id") or "")
    base = next((s.get("unit_prompt") for s in siblings if s.get("unit_prompt")), "") \
        or shared_prefix([s.get("prompt") or "" for s in siblings])
    states, seen = [], set()
    for s in siblings:
        name = s.get("state") or ""
        if not name or name in seen:
            continue
        seen.add(name)
        prompt = s.get("prompt") or ""
        line = s.get("state_line") or (prompt[len(base):].strip() if base and prompt.startswith(base) else prompt)
        states.append({"name": name, "line": line,
                       "direction": s.get("state_direction") or (s.get("settings") or {}).get("direction")
                       or facing_from(name)})
    first = next((s for s in siblings if not (s.get("settings") or {}).get("style_reference_id")), None)
    reference = (first or {}).get("spritelab_id") or record.get("spritelab_id") or ""
    return {"name": f"From {unit}", "transient": True, "mode": "unit", "settings": settings_, "states": states,
            "anchor_quality": (first or {}).get("settings", {}).get("quality") or "mythic",
            "match_anchor": False, "reference_id": reference, "unit": unit, "prompt": base}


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


# --------------------------------------------------------------------------------- reading and writing pixels
# The standard library has zlib and nothing else for images, and the offline laptop and the phone have no
# pip. So this is a PNG decoder: every non-interlaced colour type and bit depth, out to 8-bit RGBA rows.
PNG_SIG = b"\x89PNG\r\n\x1a\n"
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def _unfilter(kind: int, line: bytearray, prev: bytearray, bpp: int) -> None:
    """Undo one scanline's filter in place. `prev` is the previous unfiltered line (zeros on the first)."""
    if kind == 0:
        return
    if kind == 1:                                              # Sub
        for i in range(bpp, len(line)):
            line[i] = (line[i] + line[i - bpp]) & 255
    elif kind == 2:                                            # Up
        for i in range(len(line)):
            line[i] = (line[i] + prev[i]) & 255
    elif kind == 3:                                            # Average
        for i in range(len(line)):
            left = line[i - bpp] if i >= bpp else 0
            line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
    elif kind == 4:                                            # Paeth
        for i in range(len(line)):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
    else:
        raise ValueError(f"PNG filter type {kind}")


def _samples(line: bytes, depth: int, count: int) -> list:
    """The first `count` samples of a scanline as integers, whatever the bit depth (16-bit keeps the high byte)."""
    if depth == 8:
        return list(line[:count])
    if depth == 16:
        return list(line[0:2 * count:2])
    out, per, mask = [], 8 // depth, (1 << depth) - 1
    for byte in line:
        for k in range(per):
            out.append((byte >> (8 - depth * (k + 1))) & mask)
            if len(out) == count:
                return out
    return out


def _to_rgba(line: bytes, width: int, ctype: int, depth: int, plte: bytes, trns: bytes) -> bytearray:
    out = bytearray(4 * width)
    if ctype == 6:
        return bytearray(line[:4 * width]) if depth == 8 else bytearray(line[0:8 * width:2][:4 * width])
    if ctype == 4:
        pairs = line[:2 * width] if depth == 8 else line[0:4 * width:2][:2 * width]
        for x in range(width):
            out[4 * x:4 * x + 4] = (pairs[2 * x], pairs[2 * x], pairs[2 * x], pairs[2 * x + 1])
        return out
    if ctype == 2:
        rgb = line[:3 * width] if depth == 8 else line[0:6 * width:2][:3 * width]
        key = (trns[1], trns[3], trns[5]) if len(trns) >= 6 and depth == 8 else \
              (trns[0], trns[2], trns[4]) if len(trns) >= 6 else None
        for x in range(width):
            r, g, b = rgb[3 * x:3 * x + 3]
            out[4 * x:4 * x + 4] = (r, g, b, 0 if (r, g, b) == key else 255)
        return out
    if ctype == 3:
        for x, index in enumerate(_samples(line, depth, width)):
            out[4 * x:4 * x + 3] = plte[3 * index:3 * index + 3] if 3 * index + 3 <= len(plte) else b"\0\0\0"
            out[4 * x + 3] = trns[index] if index < len(trns) else 255
        return out
    if ctype == 0:
        scale = 255 // ((1 << depth) - 1) if depth < 8 else 1
        key = (trns[1] if depth <= 8 else trns[0]) if len(trns) >= 2 else None
        for x, grey in enumerate(_samples(line, depth, width)):
            level = grey * scale
            out[4 * x:4 * x + 4] = (level, level, level, 0 if grey == key else 255)
        return out
    raise ValueError(f"PNG colour type {ctype}")


def png_decode(data: bytes) -> tuple:
    """(width, height, rows) with every row a bytearray of RGBA."""
    if data[:8] != PNG_SIG:
        raise ValueError("not a PNG")
    pos, header, idat, plte, trns = 8, None, [], b"", b""
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        tag, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif tag == b"PLTE":
            plte = body
        elif tag == b"tRNS":
            trns = body
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"IEND":
            break
    if header is None:
        raise ValueError("PNG without a header")
    width, height, depth, ctype, _compression, _filter, interlace = header
    if interlace:
        raise ValueError("interlaced PNG")                   # SpriteLab does not make these; refuse honestly
    bits = CHANNELS[ctype] * depth
    stride, bpp = (width * bits + 7) // 8, max(1, bits // 8)
    raw = zlib.decompress(b"".join(idat))
    rows, prev, at = [], bytearray(stride), 0
    for _ in range(height):
        line = bytearray(raw[at + 1:at + 1 + stride])
        _unfilter(raw[at], line, prev, bpp)
        rows.append(_to_rgba(line, width, ctype, depth, plte, trns))
        prev, at = line, at + 1 + stride
    return width, height, rows


def png_encode(width: int, height: int, rows: list) -> bytes:
    """8-bit RGBA, unfiltered scanlines. Pixel art compresses well enough without the filter guesswork."""
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    return (PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def squared(data: bytes, at_least: int = 0) -> tuple:
    """The frame the game wants: a square whose side is the sprite's height, the art centred left-to-right
    with its lowest opaque pixel on the bottom edge. Wider only when the art is wider than it is tall, so
    nothing is ever clipped; `at_least` pads to a bigger cell, which is how a unit's sheets are made the
    same size. Returns (png bytes, side), or (None, why) when there is nothing to place."""
    width, height, rows = png_decode(data)
    top = bottom = left = right = None
    for y, row in enumerate(rows):
        alpha = row[3::4]
        if not any(alpha):
            continue
        xs = [x for x, a in enumerate(alpha) if a]
        top = y if top is None else top
        bottom = y
        left = xs[0] if left is None else min(left, xs[0])
        right = xs[-1] if right is None else max(right, xs[-1])
    if top is None:
        return None, "nothing opaque in it"
    art_w, art_h = right - left + 1, bottom - top + 1
    side = max(height, art_w, at_least)
    x0, y0 = (side - art_w) // 2, side - art_h
    canvas = [bytearray(4 * side) for _ in range(side)]
    for y in range(art_h):
        canvas[y0 + y][4 * x0:4 * (x0 + art_w)] = rows[top + y][4 * left:4 * (right + 1)]
    return png_encode(side, side, canvas), side


def crop_record(record: dict) -> tuple:
    """Square the stored pixels in place, and remember that it was done so a retune keeps it."""
    data = pixels(record)
    if not data:
        return None, "no pixels"
    made, side = squared(data)
    if made is None:
        return None, side
    return save({**record, "image_b64": png_of(made), "width": side, "height": side, "cropped": True,
                 "cropped_at": frame.datasync.now()}), side


# --------------------------------------------------------------------------------- the play repository
GAME = {"repo": "KMRRing/tlo-play", "branch": "gh-pages", "path": "sprites"}     # overridable per device
GAME_SHEETS = ("front_idle", "back_idle", "attack_S", "attack_SW", "attack_W", "attack_NW", "attack_N", "attack_NE",
               "attack_E", "attack_SE", "front_death", "back_death")
OLD_SHEET_NAMES = {"front_attack": "attack_S", "back_attack": "attack_N", "front_attack_diag": "attack_SW",
                   "back_attack_diag": "attack_NW"}           # sprites drawn before the compass names still push
GAME_FRAMES = (1, 2, 3, 4, 6, 8)
GAME_TOKEN_FILE = os.path.join(frame.DATA, ".game-token")     # per device, never travels; GH_TOKEN if absent


def game() -> dict:
    kept = settings()
    return {"repo": kept.get("game_repo") or GAME["repo"], "branch": kept.get("game_branch") or GAME["branch"],
            "path": (kept.get("game_path") or GAME["path"]).strip("/")}


def game_token() -> str:
    try:
        with open(GAME_TOKEN_FILE, encoding="utf-8") as f:
            return f.read().strip() or frame.datasync.token()
    except OSError:
        return frame.datasync.token()


def set_game_token(value: str) -> None:
    value = value.strip()
    if not value:
        if os.path.exists(GAME_TOKEN_FILE):
            os.remove(GAME_TOKEN_FILE)
        return
    write_atomic(GAME_TOKEN_FILE, (value + "\n").encode("utf-8"))


def sheet_of(state: str) -> tuple:
    """(sheet, frames) for a state name the game reads — `front_idle`, or `front_idle@4` — else (None, why)."""
    name, _, count = (state or "").partition("@")
    name = OLD_SHEET_NAMES.get(name, name)
    if name not in GAME_SHEETS:
        return None, f"{state!r} is not one of the sheets the game reads"
    frames = int(count) if count.isdigit() else 1
    if frames not in GAME_FRAMES:
        return None, f"{state!r}: a strip can have 2, 3, 4, 6 or 8 frames"
    return name, frames


def game_gh(method: str, rel: str, body: dict | None = None):
    """A contents-API call on the play repository, on its branch, with ids URL-encoded — `Axe Warrior` has
    a space in it, and unencoded it is a path GitHub cannot find."""
    g = game()
    quoted = urllib.parse.quote(f"{g['path']}/{rel}".strip("/"), safe="/")
    path = f"/repos/{g['repo']}/contents/{quoted}"
    if method == "GET":
        path += f"?ref={urllib.parse.quote(g['branch'])}"
    return frame.datasync.gh(method, path, game_token(), body)


def game_read(rel: str) -> bytes | None:
    doc = game_gh("GET", rel)
    if not isinstance(doc, dict) or "content" not in doc:
        return None
    return base64.b64decode(doc["content"])


def game_write(rel: str, data: bytes, message: str) -> None:
    doc = game_gh("GET", rel)
    body = {"message": message, "content": base64.b64encode(data).decode("ascii"), "branch": game()["branch"]}
    if isinstance(doc, dict) and doc.get("sha"):
        body["sha"] = doc["sha"]
    game_gh("PUT", rel, body)


def game_ids() -> list:
    raw = game_read("UNIT_IDS.txt")
    return [line.strip() for line in (raw or b"").decode("utf-8", "replace").splitlines() if line.strip()]


def game_manifest() -> list:
    raw = game_read("manifest.json")
    try:
        found = json.loads(raw or b"[]")
    except ValueError:
        found = []
    return [str(x) for x in found] if isinstance(found, list) else []


def in_version(sprite: dict, batch: str, version) -> bool:
    if not batch:
        return True
    return sprite.get("batch") == batch and (version is None or sprite.get("version") in (version, None))


def game_sheets(unit: str, batch: str = "", version=None) -> list:
    """The unit's sprites that map onto sheets the game reads, newest per sheet, with the pixels squared to
    one cell size for the whole unit — or only one version of the unit, when asked. Returns
    [{sheet, frames, filename, record, png, side}], and the names it had to leave out."""
    chosen, left_out = {}, []
    for sprite in catalogue():                                 # newest first, so the first of a name wins
        if sprite.get("unit") != unit or not sprite.get("state") or not in_version(sprite, batch, version):
            continue
        sheet, frames = sheet_of(sprite["state"])
        if sheet is None:
            left_out.append(frames)
            continue
        chosen.setdefault(sprite["state"], sprite)
    # a unit with no idle is invisible in the game: the attack on that facing stands in, and the check says so
    for idle, attack in (("front_idle", "attack_S"), ("back_idle", "attack_N")):
        if not any(sheet_of(s)[0] == idle for s in chosen) and attack in chosen:
            chosen[idle] = {**chosen[attack], "state": idle, "stand_in": attack}
    cells = []
    for state, sprite in chosen.items():
        record = load(sprite["id"])
        data = pixels(record) if record else b""
        if not data:
            continue
        sheet, frames = sheet_of(state)
        if frames > 1:
            try:
                squares = strip_frames(data, frames)
            except Exception as e:                             # noqa: BLE001
                left_out.append(f"{state!r}: {e}")
                continue
            strip = stitch(squares)
            cells.append({"sheet": sheet, "frames": frames, "filename": f"{sheet}@{frames}.png", "record": record,
                          "png": strip, "side": png_size(strip)[1]})
            continue
        made, side = squared(data)
        if made is None:
            left_out.append(f"{state!r}: {side}")
            continue
        cells.append({"sheet": sheet, "frames": frames, "filename": f"{sheet}.png", "record": record, "stand_in": sprite.get("stand_in", ""),
                      "png": made, "side": side})
    cells.sort(key=lambda c: GAME_SHEETS.index(c["sheet"]))   # the game's own order, for the eye
    common = max((c["side"] for c in cells), default=0)
    for cell in cells:
        if cell["side"] != common and cell["frames"] == 1:      # pad the smaller ones up: one cell size per unit
            cell["png"], cell["side"] = squared(pixels(cell["record"]), at_least=common)
        elif cell["side"] != common:
            cell["png"] = stitch([squared(f, at_least=common)[0] for f in strip_frames(pixels(cell["record"]), cell["frames"])])
            cell["side"] = common
    return cells, left_out


def game_check(unit: str, batch: str = "", version=None) -> dict:
    """Everything that can go wrong, found before a single file is written."""
    g = game()
    out = {"unit": unit, "repo": g["repo"], "branch": g["branch"], "path": g["path"], "problems": [],
           "batch": batch, "version": version}
    if not game_token():
        out["problems"].append("no token for the play repository \u2014 add one under Key, or link this device")
        return out
    try:
        ids = game_ids()
    except Exception as e:                                     # noqa: BLE001
        out["problems"].append(f"could not read {g['repo']}: {e}")
        return out
    out["ids_known"] = len(ids)
    if not ids:
        out["problems"].append(f"{g['path']}/UNIT_IDS.txt is missing or empty on {g['branch']}")
    elif unit not in ids:
        near = [i for i in ids if i.lower().replace(" ", "") == unit.lower().replace(" ", "")]
        words = [w for w in unit.lower().split() if len(w) > 3 and w != "the"]
        near = near or [i for i in ids if any(w in i.lower() for w in words)][:5]
        out["problems"].append(
            f"{unit!r} is not in {g['path']}/UNIT_IDS.txt on {g['branch']} of {g['repo']} ({len(ids)} ids)"
            + (f" \u2014 did you mean {near}? Rename the unit to match." if near
               else " \u2014 the game has to add it there before its sheets can be read."))
    cells, left_out = game_sheets(unit, batch, version)
    out["sheets"] = [{"filename": c["filename"], "side": c["side"], "id": c["record"]["id"],
                      **({"stand_in": c["stand_in"]} if c.get("stand_in") else {})} for c in cells]
    out["missing"] = [s for s in GAME_SHEETS if s not in {c["sheet"] for c in cells}]
    out["left_out"] = left_out
    out["cell"] = max((c["side"] for c in cells), default=0)
    if not cells:
        out["problems"].append("no sprite of this unit has a state the game reads")
    try:
        out["in_manifest"] = unit in game_manifest()
    except Exception as e:                                     # noqa: BLE001
        out["problems"].append(f"could not read manifest.json: {e}")
    return out


# --------------------------------------------------------------------------------- files on disk, for the game
def home_dir() -> str:
    """The launcher's home: `<home>/data` is DATA, `<home>/token.txt` is the token. Every launcher names it."""
    return os.environ.get(f"{frame.INFO['slug'].upper()}_HOME") or os.path.dirname(frame.DATA)


EXPORTS = os.path.join(home_dir(), "exports")


def slug(text: str) -> str:
    return (re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-") or "sprite")[:40]


def export_names(stored: list) -> list:
    """(sprite, path inside the export) — units as `<Unit>/<state>.png`, the rest under sprites/. The newest
    of a repeated state keeps the clean name; older ones get a number, so a re-roll never silently drops one."""
    used: dict = {}
    out = []
    for sprite in stored:                                      # newest first
        if sprite.get("unit"):
            base = f"{sprite['unit']}/{sprite.get('state') or sprite['id']}"
        else:
            base = f"sprites/{slug(sprite.get('prompt'))}-{sprite['id'][-8:]}"
        used[base] = used.get(base, 0) + 1
        out.append((sprite, f"{base}{'' if used[base] == 1 else f'-{used[base]}'}.png"))
    return out


def looks_like_a_record(path: str) -> bool:
    try:
        with open(path, encoding="utf-8") as f:
            head = f.read(4000)
        return '"image_b64"' in head or '"prompt"' in head
    except OSError:
        return False


def stray_folders() -> list:
    """Every place a sprites/ folder could have been written by mistake: the app started without the
    launcher writes `data/` beside its own code; a launcher run under another Windows account writes to
    that account's LOCALAPPDATA. Returns [{folder, records}], the real folder excluded."""
    home = home_dir()
    candidates = [os.path.join(home, "versions")]
    for name in ("Downloads", "Desktop", "Documents"):
        candidates.append(os.path.join(os.path.expanduser("~"), name))
    users = os.path.dirname(os.path.expanduser("~"))
    try:
        for user in os.listdir(users):
            candidates.append(os.path.join(users, user, "AppData", "Local", frame.INFO["name"], "data"))
    except OSError:
        pass
    found, real = [], os.path.normcase(os.path.abspath(SPRITES))
    for root in candidates:
        if not os.path.isdir(root):
            continue
        depth = root.rstrip(os.sep).count(os.sep)
        for base, dirs, names in os.walk(root):
            if base.count(os.sep) - depth >= 4:
                dirs[:] = []
            dirs[:] = [d for d in dirs if d not in ("node_modules", ".git", "__pycache__", "static", "templates")]
            if os.path.basename(base) == "sprites" and os.path.normcase(os.path.abspath(base)) != real:
                records = [n for n in names if n.endswith(".json") and looks_like_a_record(os.path.join(base, n))]
                if records:
                    found.append({"folder": base, "records": len(records)})
                dirs[:] = []
    return found


def adopt(folder: str) -> dict:
    """Copy every record from a stray folder into the real one. Copies, never moves; a record whose id is
    already here is left alone, whichever of the two names it carries."""
    folder = os.path.abspath(folder)
    if os.path.basename(folder) != "sprites" or not os.path.isdir(folder):
        return {"error": "not a sprites folder", "code": "bad_folder"}
    os.makedirs(SPRITES, exist_ok=True)
    taken, skipped = 0, 0
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".json") or not looks_like_a_record(os.path.join(folder, name)):
            continue
        sprite_id = name[:-5].lstrip(".")
        if load(sprite_id) is not None:
            skipped += 1
            continue
        with open(os.path.join(folder, name), "rb") as f:
            write_atomic(sprite_path(sprite_id), f.read())
        taken += 1
    return {"folder": folder, "adopted": taken, "already_here": skipped}


def reveal(path: str) -> str:
    """Open a folder in this device's file manager. Empty when it worked, otherwise why not."""
    if frame.transport() == "ios" or sys.platform == "ios":
        return "the phone has no folder to open; use the download links"
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)                                 # noqa: S606  the whole point
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return ""
    except Exception as e:                                     # noqa: BLE001
        return f"could not open the folder: {e}"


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
        raise Refused(401, "no_key", "No SpriteLab key on this device. Add one under Keys.")
    connect_as_configured()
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
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            raise Refused(503, "certificate",
                          "This device cannot verify SpriteLab's HTTPS certificate \u2014 usually a corporate proxy "
                          "that re-signs traffic. Under Key, switch on \u201cTrust this network\u2019s certificates\u201d, "
                          "or drop the proxy's root certificate at .ca-bundle.pem in the data folder.") from None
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


def tidy(value, limit: int = 4000) -> str:
    """Whitespace collapsed. The cut at `limit` is only a guard against nonsense; SpriteLab's real cap is
    checked separately, before anything is spent, because cutting silently would take the state line off
    the end of a unit's prompt — the part that says what the sprite is doing."""
    return " ".join(str(value or "").split())[:limit]


def too_long(text: str, what: str = "The prompt") -> str:
    """Empty when it fits, otherwise the sentence for the page."""
    over = len(text) - MAX_PROMPT
    return "" if over <= 0 else f"{what} is {len(text)} characters; SpriteLab allows {MAX_PROMPT}. Cut {over}."


def clean_name(value: str, limit: int = 40) -> str:
    return NAME_OK.sub("", str(value or "")).strip()[:limit]


def prompt_from(request) -> str:
    text = tidy(request.json.get("prompt"))
    if not text:
        raise Refused(400, "bad_prompt", "A prompt is needed \u2014 say what to draw.")
    if too_long(text):
        raise Refused(400, "prompt_too_long", too_long(text))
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
                       "direction": one_of(raw.get("direction"), DIRECTIONS, "front"),
                       "source": (str((raw or {}).get("source") or "").strip() if str((raw or {}).get("source") or "").startswith("rotate:")
                                  else clean_name((raw or {}).get("source")).replace(" ", "_")),
                       "instruction": tidy((raw or {}).get("instruction"), 400)})
    if not states:
        raise Refused(400, "bad_states", "A unit needs at least one state.")
    worded = [s for s in states if not s.get("source")]       # only these go to /generate with the description
    oversize = [(s["name"], len(f"{base} {s['line']}".strip())) for s in worded
                if len(f"{base} {s['line']}".strip()) > MAX_PROMPT]
    if oversize:                                               # checked here, before the anchor is paid for
        worst = max(n for _, n in oversize)
        raise Refused(400, "prompt_too_long",
                      f"With the description, {', '.join(f'{n} would be {c} characters' for n, c in oversize)}; "
                      f"SpriteLab allows {MAX_PROMPT}. Cut the description by {worst - MAX_PROMPT}, or the lines.")
    existing = str(request.json.get("anchor_id") or "").strip()
    names = {s["name"] for s in states}
    for s in states:
        if s["source"].startswith("rotate:"):
            facing = s["source"][7:].upper()
            if facing not in ROTATE_DIRS:
                raise Refused(400, "bad_states", f"{s['name']}: {facing!r} is not a facing; one of {', '.join(ROTATE_DIRS)}.")
            s["source"] = f"rotate:{facing}"
            continue
        if s["source"] and s["source"] not in names:
            raise Refused(400, "bad_states", f"{s['name']} says it comes from {s['source']!r}, which is not a state here.")
        if s["source"] == s["name"]:
            raise Refused(400, "bad_states", f"{s['name']} cannot come from itself.")
    return {"unit": unit, "prompt": base, "states": states, "anchor_id": existing,
            "versions": whole(request.json.get("versions"), 1, 4, 1),
            "anchor_quality": one_of(request.json.get("anchor_quality"), ("epic", "mythic"), "mythic"),
            "shared": {k: request.json.get(k) for k in
                       ("height", "detail", "max_colours", "outline_thickness", "style_notes", "isometric")}}


ROTATE_DIRS = ("S", "SE", "E", "NE", "N", "NW", "W", "SW")
ROTATE_COST = {4: {"epic": 4, "mythic": 12}, 8: {"epic": 6, "mythic": 16}}


def derived_states(plan: dict) -> list:
    return [s for s in plan["states"] if s.get("source") and not s["source"].startswith("rotate:")]


def rotate_states(plan: dict) -> list:
    return [s for s in plan["states"] if (s.get("source") or "").startswith("rotate:")]


def text_states(plan: dict) -> list:
    return [s for s in plan["states"] if not s.get("source")]


def rotate_directions(plan: dict) -> int:
    """8 when any facing asked for is a diagonal, else 4 (front, right, back, left)."""
    facings = {s["source"][7:] for s in rotate_states(plan)}
    return 8 if any(len(f) == 2 for f in facings) else 4


def variant_cost(quality: str, count: int) -> int:
    return (2 if quality == "epic" else 6) * count


def plan_cost(plan: dict) -> int:
    per_anchor = MODES["sprite"][1][plan["anchor_quality"]]
    if rotate_states(plan):                                    # one rotation, as many versions as asked
        return ROTATE_COST[rotate_directions(plan)][plan["anchor_quality"]] * plan.get("versions", 1) + len(text_states(plan))
    if derived_states(plan):                                   # the anchor flow: versions of the first state now
        return per_anchor * plan.get("versions", 1) + max(0, len(text_states(plan)) - 1)
    if plan["anchor_id"]:
        return len(plan["states"])
    return per_anchor + max(0, len(plan["states"]) - 1)


def run_unit(job_id: str, plan: dict) -> None:
    """Sequential on purpose: the anchor has to come back before anything can reference it, and stopping at
    the first refusal is what keeps a bad key or an empty balance from spending three more calls."""
    if rotate_states(plan):
        return run_unit_rotate(job_id, plan)
    if derived_states(plan):
        return run_unit_anchor(job_id, plan)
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
                                  "unit": plan["unit"], "state": state["name"], "batch": job_id,
                                  "unit_prompt": plan["prompt"], "state_line": state["line"],
                                  "state_direction": state["direction"],
                                  **({"anchor": True} if first and not anchor() else {})}))
        if first and sprite_id:
            reference = sprite_id
        with JOBS_LOCK:
            JOBS[job_id]["steps"][index].update(status="drawn", id=record["id"], anchor=first)
            JOBS[job_id]["credits_remaining"] = remaining_credits(answer, headers)
    with JOBS_LOCK:
        JOBS[job_id].update(done=True)


def run_unit_anchor(job_id: str, plan: dict) -> None:
    """The anchor flow: the source-less states are drawn from the words — the first of them `versions` times,
    so there is something to choose from — and each record carries the plan for the rest, which Create
    variants runs from whichever version is chosen. Nothing derived is spent until then."""
    drawn = text_states(plan)
    if not drawn:
        with JOBS_LOCK:
            JOBS[job_id].update(done=True, error="every state comes from another; one must come from the words",
                                code="bad_states")
        return
    first = drawn[0]
    index_of = {s["name"]: i for i, s in enumerate(plan["states"])}
    versions_made = []
    for version in range(plan.get("versions", 1)):
        i = index_of[first["name"]]
        with JOBS_LOCK:
            JOBS[job_id]["steps"][i]["status"] = f"drawing version {version + 1}" if plan.get("versions", 1) > 1 else "drawing"
        source = {**plan["shared"], "direction": first["direction"], "quality": plan["anchor_quality"]}
        try:
            body = sprite_body(source, f"{plan['prompt']} {first['line']}".strip(), plan["anchor_id"])
            answer, headers = call("/generate", body)
        except Refused as e:
            with JOBS_LOCK:
                JOBS[job_id]["steps"][i].update(status="failed", error=e.message, code=e.code)
                JOBS[job_id].update(done=True, error=e.message, code=e.code)
            return
        image = png_of(answer if isinstance(answer, (bytes, bytearray)) else (answer or {}).get("image_b64"))
        sprite_id = (headers.get("X-SpriteLab-Sprite-Id", "") if isinstance(answer, (bytes, bytearray))
                     else (answer or {}).get("id", ""))
        record = save(record_for("sprite", body, image, {
            "spritelab_id": sprite_id, "cost": MODES["sprite"][1][body["quality"]],
            "unit": plan["unit"], "state": first["name"], "unit_prompt": plan["prompt"], "batch": job_id,
            "state_line": first["line"], "state_direction": first["direction"],
            "version": version + 1, "variants_plan": {"states": plan["states"], "shared": plan["shared"],
                                                       "quality": plan["anchor_quality"], "prompt": plan["prompt"]}}))
        versions_made.append(record)
        with JOBS_LOCK:
            JOBS[job_id]["steps"][i].update(status=f"drawn ×{len(versions_made)}" if plan.get("versions", 1) > 1 else "drawn",
                                            id=record["id"], anchor=True)
            JOBS[job_id]["credits_remaining"] = remaining_credits(answer, headers)
    for extra_state in drawn[1:]:                               # other text states, matched to the first version
        i = index_of[extra_state["name"]]
        with JOBS_LOCK:
            JOBS[job_id]["steps"][i]["status"] = "drawing"
        source = {**plan["shared"], "direction": extra_state["direction"], "quality": "epic"}
        try:
            body = sprite_body(source, f"{plan['prompt']} {extra_state['line']}".strip(), versions_made[0].get("spritelab_id", ""))
            answer, headers = call("/generate", body)
        except Refused as e:
            with JOBS_LOCK:
                JOBS[job_id]["steps"][i].update(status="failed", error=e.message, code=e.code)
                JOBS[job_id].update(done=True, error=e.message, code=e.code)
            return
        image = png_of(answer if isinstance(answer, (bytes, bytearray)) else (answer or {}).get("image_b64"))
        record = save(record_for("sprite", body, image, {"spritelab_id": headers.get("X-SpriteLab-Sprite-Id", ""),
                                                          "cost": 1, "unit": plan["unit"], "state": extra_state["name"], "batch": job_id,
                                                          "unit_prompt": plan["prompt"], "state_line": extra_state["line"],
                                                          "state_direction": extra_state["direction"]}))
        with JOBS_LOCK:
            JOBS[job_id]["steps"][i].update(status="drawn", id=record["id"])
    with JOBS_LOCK:
        for s in derived_states(plan):
            JOBS[job_id]["steps"][index_of[s["name"]]].update(status="waits for Create variants")
    if plan.get("auto_variants") and derived_states(plan) and versions_made:
        return run_variants(job_id, load(versions_made[0]["id"]) or versions_made[0],
                            {"states": plan["states"], "shared": plan["shared"], "quality": plan["anchor_quality"],
                             "prompt": plan["prompt"]}, 1)
    with JOBS_LOCK:
        JOBS[job_id].update(done=True)


def run_unit_rotate(job_id: str, plan: dict) -> None:
    """The first request as he described it: one /rotate with the attack, one character drawn once and
    returned in every facing. The facings the states ask for become those states; the other facings are
    kept as extra states named by compass point, so nothing paid for is thrown away. The idles wait for
    Create variants, which merges them from the attacks."""
    wanted = rotate_states(plan)
    index_of = {s["name"]: i for i, s in enumerate(plan["states"])}
    by_facing = {s["source"][7:]: s for s in wanted}
    line = next((s["line"] for s in wanted if s["line"]), "")   # the rotation's own line, or nothing — never an idle's
    directions = rotate_directions(plan)
    quality = plan["anchor_quality"]
    for version in range(plan.get("versions", 1)):
        with JOBS_LOCK:
            for s in wanted:
                JOBS[job_id]["steps"][index_of[s["name"]]]["status"] = f"rotating · version {version + 1}" if plan.get("versions", 1) > 1 else "rotating"
        shared = plan["shared"]
        body = {"prompt": f"{plan['prompt']} {line}".strip(), "quality": quality, "directions": directions,
                "height": whole(shared.get("height"), 16, 512, 128), "detail": whole(shared.get("detail"), 1, 3, 1),
                **tuning(shared)}
        if directions == 4:
            body["mirror_sides"] = True
        if tidy(shared.get("style_notes"), 400):
            body["style_notes"] = tidy(shared.get("style_notes"), 400)
        try:                                                   # no length check here: SpriteLab's own answer decides
            answer, headers = call("/rotate", body)
        except Refused as e:
            with JOBS_LOCK:
                for s in wanted:
                    JOBS[job_id]["steps"][index_of[s["name"]]].update(status="failed", error=e.message, code=e.code)
                JOBS[job_id].update(done=True, error=e.message, code=e.code)
            return
        answer = answer if isinstance(answer, dict) else {}
        frames = answer.get("frames") or []
        if not frames:
            with JOBS_LOCK:
                JOBS[job_id].update(done=True, error="SpriteLab returned a rotation with no frames.", code="bad_response")
            return
        rotation_id = answer.get("id", "")
        made = {}
        for frame in frames:
            facing = str(frame.get("dir") or "").upper()
            state = by_facing.get(facing)
            name = state["name"] if state else f"attack_{facing}"
            record = save(record_for("rotation", {**body, "facing": facing}, png_of(frame.get("image_b64")), {
                "spritelab_id": rotation_id, "rotation_id": rotation_id, "facing": facing, "cost": answer.get("cost") if facing == "S" else 0,
                "unit": plan["unit"], "state": name, "unit_prompt": plan["prompt"], "state_line": line if facing == "S" else "",
                "state_direction": (state or {}).get("direction", ""), "version": version + 1, "batch": job_id,
                "variants_plan": {"states": plan["states"], "shared": plan["shared"], "quality": quality, "prompt": plan["prompt"]},
                **({"anchor": True} if facing == "S" and version == 0 and not anchor() else {})}))
            made[facing] = record
        with JOBS_LOCK:
            for s in wanted:
                facing = s["source"][7:]
                if facing in made:
                    JOBS[job_id]["steps"][index_of[s["name"]]].update(
                        status=f"drawn ×{version + 1}" if plan.get("versions", 1) > 1 else "drawn", id=made[facing]["id"])
                else:
                    JOBS[job_id]["steps"][index_of[s["name"]]].update(status="failed", error=f"the rotation had no {facing} facing")
            JOBS[job_id]["credits_remaining"] = answer.get("credits_remaining")
    with JOBS_LOCK:
        for s in text_states(plan):
            JOBS[job_id]["steps"][index_of[s["name"]]].update(status="waits for Create variants (from the words)")
        for s in derived_states(plan):
            JOBS[job_id]["steps"][index_of[s["name"]]].update(status="waits for Create variants")
    if plan.get("auto_variants") and derived_states(plan) and "S" in made:
        return run_variants(job_id, load(made["S"]["id"]) or made["S"],
                            {"states": plan["states"], "shared": plan["shared"], "quality": quality, "prompt": plan["prompt"]}, 1)
    with JOBS_LOCK:
        JOBS[job_id].update(done=True)


def variant_order(states: list, have: set) -> list:
    """Derived states in an order where every source exists first — the anchor, or one made earlier."""
    pending = [s for s in states if s.get("source")]
    ordered = []
    while pending:
        ready = [s for s in pending if s["source"] in have]
        if not ready:
            break                                              # a cycle, or a source that is not there: left out
        for s in ready:
            ordered.append(s)
            have.add(s["name"])
            pending.remove(s)
    return ordered


def run_variants(job_id: str, anchor_record: dict, plan: dict, per_state: int) -> None:
    """Create variants: every derived state as a /merge with the instruction — "Change pose: …" — against
    the picture it comes from, at the unit's quality. A state that comes from a derived state waits for
    that one; all of it stays one character because all of it starts from the one that was approved."""
    quality = plan.get("quality") or "epic"
    made_by_state = {anchor_record.get("state"): anchor_record}
    if anchor_record.get("rotation_id"):                       # the whole rotation is the starting set
        for sibling in catalogue():
            if sibling.get("rotation_id") == anchor_record["rotation_id"] and sibling.get("version") == anchor_record.get("version"):
                record = load(sibling["id"])
                if record:
                    made_by_state[record.get("state")] = record
    index_of = {s["name"]: i for i, s in enumerate(JOBS[job_id]["steps"])}
    for state in variant_order(plan["states"], set(made_by_state)):
        source_record = made_by_state.get(state["source"])
        i = index_of[state["name"]]
        if source_record is None:
            with JOBS_LOCK:
                JOBS[job_id]["steps"][i].update(status="failed", error=f"no {state['source']} to start from")
            continue
        with JOBS_LOCK:
            JOBS[job_id]["steps"][i]["status"] = f"transforming from {state['source']}"
        instruction = state.get("instruction") or f"Change pose: {state['line']}"
        image = base64.b64encode(pixels(source_record)).decode("ascii")
        try:
            answer, _ = call("/merge", {"target_b64": image, "donor_b64": image, "apply_as": "custom",
                                        "instructions": instruction, "variants": per_state, "quality": quality})
        except Refused as e:
            with JOBS_LOCK:
                JOBS[job_id]["steps"][i].update(status="failed", error=e.message, code=e.code)
                JOBS[job_id].update(done=True, error=e.message, code=e.code)
            return
        answer = answer if isinstance(answer, dict) else {}
        pngs = [base64.b64decode(png_of(v.get("image_b64"))) for v in answer.get("variants") or []]
        if not pngs:
            with JOBS_LOCK:
                JOBS[job_id]["steps"][i].update(status="failed", error="SpriteLab returned no variants")
                JOBS[job_id].update(done=True, error="SpriteLab returned no variants", code="bad_response")
            return
        made = transform_records(source_record, state["name"], pngs, {
            "spritelab_id": answer.get("id", ""), "cost": answer.get("cost"), "transform": "merge",
            "instruction": instruction, "state_line": state["line"], "state_direction": state["direction"],
            "variant_of": anchor_record["id"]})
        for m in made:
            m["unit"] = anchor_record.get("unit", "")
            m["unit_prompt"] = anchor_record.get("unit_prompt", "")
            m["batch"] = anchor_record.get("batch", "")        # the variants belong to the anchor's version
            m["version"] = anchor_record.get("version")
            save(m)
        made_by_state[state["name"]] = made[0]
        with JOBS_LOCK:
            JOBS[job_id]["steps"][i].update(status="drawn", id=made[0]["id"], ids=[m["id"] for m in made])
            JOBS[job_id]["credits_remaining"] = answer.get("credits_remaining")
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
    connect_as_configured()                                    # the page loads before any call: a fresh bundle counts
    stored = catalogue()
    return {"sprites": stored, "count": len(stored), "units": units(stored), "anchor": anchor(),
            "presets": presets(), "sync": sync_view(), "folder": SPRITES, "max_prompt": MAX_PROMPT,
            "keyed": bool(key()), "key": masked(key()), "api": API, "settings": settings(),
            "exports": EXPORTS, "transport": frame.transport(),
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
    batch = request.query.get("batch", "")
    version = request.query.get("version")
    version = int(version) if (version or "").isdigit() else None
    frames = [s for s in catalogue() if (s.get("unit") or "") == wanted and wanted and in_version(s, batch, version)]
    if not frames:
        return 404, {"error": "no such unit", "code": "not_found"}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for sprite, name in export_names(frames):              # newest per state keeps the clean name
            record = load(sprite["id"])
            body = pixels(record) if record else b""
            if body:
                z.writestr(name, body)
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


@frame.route("POST", "/api/variants")
def create_variants(request):
    """From a chosen anchor, the rest of its unit — the plan the anchor was drawn with."""
    if a_job_is_running():
        return 409, {"error": "something is already being drawn", "code": "busy"}
    anchor_record = load(str(request.json.get("id") or ""))
    if anchor_record is None or not pixels(anchor_record):
        return 404, {"error": "no such sprite", "code": "not_found"}
    plan = anchor_record.get("variants_plan")
    if not plan or not any(s.get("source") and not s["source"].startswith("rotate:") for s in plan.get("states", [])):
        return 400, {"error": "this sprite has no variants planned \u2014 draw it as the anchor of a unit first",
                     "code": "no_plan"}
    quality = one_of(request.json.get("quality"), ("epic", "mythic"), "") or \
        (anchor_record.get("settings") or {}).get("quality") or plan.get("quality") or "epic"
    lines = request.json.get("lines") if isinstance(request.json.get("lines"), dict) else {}
    states = [{**s, "line": tidy(lines[s["name"]], 400)} if s.get("name") in lines and tidy(lines[s["name"]], 400) else s
              for s in plan["states"]]
    plan = {**plan, "quality": quality, "states": states}
    per_state = whole(request.json.get("variants"), 1, 3, 1)
    derived = [s for s in plan["states"] if s.get("source") and not s["source"].startswith("rotate:")]
    job_id = new_id("j")
    with JOBS_LOCK:
        JOBS.clear()
        JOBS[job_id] = {"id": job_id, "unit": anchor_record.get("unit") or "", "done": False, "error": "",
                        "cost": variant_cost(quality, per_state) * len(derived), "credits_remaining": None,
                        "steps": [{"name": s["name"], "status": "waiting"} for s in derived]}
    threading.Thread(target=run_variants, args=(job_id, anchor_record, plan, per_state), daemon=True).start()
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
    if record.get("edited") and not request.json.get("discard_edits"):
        return 409, {"error": "this sprite has hand edits; retuning re-runs SpriteLab on its own copy and would "
                              "throw them away", "code": "edited"}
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
    redone = save({**{k: v for k, v in record.items() if k not in ("edited", "edited_at", "image_original_b64")},
                   "image_b64": image, "settings": {**(record.get("settings") or {}), **asked},
                   "retuned_at": frame.datasync.now()})
    if record.get("cropped"):
        crop_record(redone)                                    # SpriteLab sends the full canvas back
    return {"ok": True, "id": record["id"], **asked}


@frame.route("GET", "/api/sprite/pixels")
def sprite_pixels(request):
    """The stored PNG as raw RGBA rows for the editor. The browser never decodes a PNG; this file does."""
    record = load(request.query.get("id", ""))
    data = pixels(record) if record else b""
    if not data:
        return 404, {"error": "no such sprite", "code": "not_found"}
    try:
        width, height, rows = png_decode(data)
    except (ValueError, zlib.error, KeyError, struct.error) as e:
        return 500, {"error": f"the stored image could not be read: {e}", "code": "bad_record"}
    return {"id": record["id"], "width": width, "height": height, "unit": record.get("unit") or "",
            "state": record.get("state") or "", "prompt": record.get("prompt") or "",
            "spritelab_id": record.get("spritelab_id") or "", "edited": bool(record.get("edited")),
            "cropped": bool(record.get("cropped")), "revertable": bool(record.get("spritelab_id")
                                                                       or record.get("image_original_b64")),
            "rgba_b64": base64.b64encode(b"".join(bytes(r) for r in rows)).decode("ascii")}


@frame.route("POST", "/api/sprite/pixels")
def save_pixels(request):
    """Raw RGBA back from the editor, encoded here, kept as the sprite's pixels — or as a new sprite beside
    it. The first edit of a sprite SpriteLab does not hold keeps the original, so Revert has something."""
    record = load(str(request.json.get("id") or ""))
    if record is None:
        return 404, {"error": "no such sprite", "code": "not_found"}
    width, height = whole(request.json.get("width"), 1, 2048, 0), whole(request.json.get("height"), 1, 2048, 0)
    try:
        raw = base64.b64decode(str(request.json.get("rgba_b64") or ""))
    except (ValueError, TypeError):
        raw = b""
    if not (width and height) or len(raw) != width * height * 4:
        return 400, {"error": f"expected {width}x{height}x4 = {width * height * 4} bytes, got {len(raw)}",
                     "code": "bad_pixels"}
    png = png_encode(width, height, [bytearray(raw[y * width * 4:(y + 1) * width * 4]) for y in range(height)])
    now = frame.datasync.now()
    if request.json.get("as_new"):
        made = save(record_for("edit", {"prompt": record.get("prompt", "")}, png_of(png),
                               {"spritelab_id": "", "cost": 0, "unit": record.get("unit") or "",
                                "state": clean_name(request.json.get("state")).replace(" ", "_")
                                or record.get("state") or "", "edited": True, "edited_at": now,
                                "edited_from": record["id"], "image_original_b64": png_of(png),
                                "batch": record.get("batch", ""), "version": record.get("version")}))   # same version row
        return {"sprite": summary(made), "as_new": True}
    keep = {k: v for k, v in record.items() if k not in ("cropped", "cropped_at")}
    if not record.get("spritelab_id") and not record.get("image_original_b64"):
        keep["image_original_b64"] = record.get("image_b64", "")
    made = save({**keep, "image_b64": png_of(png), "width": width, "height": height,
                 "edited": True, "edited_at": now, "edited_by": frame.datasync.device()})
    return {"sprite": summary(made), "as_new": False}


@frame.route("POST", "/api/sprite/revert")
def revert_sprite(request):
    """Back to what SpriteLab drew (a free download of its copy), or to the original kept at the first edit
    for a sprite SpriteLab never held. Edits are gone; a crop that was on the record is redone."""
    record = load(str(request.json.get("id") or ""))
    if record is None:
        return 404, {"error": "no such sprite", "code": "not_found"}
    if record.get("spritelab_id"):
        try:
            answer, _ = call(f"/sprites/{record['spritelab_id']}/download", method="GET")
        except Refused as e:
            return refusal(e)
        image = png_of(answer if isinstance(answer, (bytes, bytearray)) else (answer or {}).get("image_b64"))
        if not image:
            return 502, {"error": "SpriteLab returned no image.", "code": "bad_response"}
    elif record.get("image_original_b64"):
        image = record["image_original_b64"]
    else:
        return 400, {"error": "nothing to revert to: not SpriteLab's, and no original was kept", "code": "no_original"}
    width, height = png_size(base64.b64decode(image))
    clean = {k: v for k, v in record.items()
             if k not in ("edited", "edited_at", "edited_by", "cropped", "cropped_at")}
    made = save({**clean, "image_b64": image, "width": width, "height": height,
                 "reverted_at": frame.datasync.now()})
    if record.get("cropped"):
        crop_record(made)
    return {"sprite": summary(load(record["id"]) or made)}


@frame.route("POST", "/api/crop")
def crop(request):
    """Square every sprite, or one: feet on the bottom edge, centred, side = the sprite's height."""
    wanted = str(request.json.get("id") or "")
    targets = [load(wanted)] if wanted else [load(s["id"]) for s in catalogue() if not s.get("cropped")]
    done, skipped = [], []
    for record in targets:
        if record is None:
            continue
        made, why = crop_record(record)
        (done if made else skipped).append({"id": record["id"], "side": why} if made
                                           else {"id": record["id"], "why": why})
    if wanted and not targets[0]:
        return 404, {"error": "no such sprite", "code": "not_found"}
    return {"cropped": done, "skipped": skipped}


@frame.route("POST", "/api/export")
def export(request):
    """Every sprite as a PNG file on this device — a folder, or one zip — and the folder opened afterwards.
    Written beside the data folder, not in it: PNG files under DATA would sync as binaries, one commit each,
    and these are only ever a copy of what the records already hold."""
    kind = one_of(request.json.get("kind"), ("folder", "zip"), "folder")
    stored = catalogue()
    if not stored:
        return 404, {"error": "nothing to export yet", "code": "empty"}
    os.makedirs(EXPORTS, exist_ok=True)
    named = [(load(s["id"]), name) for s, name in export_names(stored)]
    named = [(r, name) for r, name in named if r and r.get("image_b64")]
    result = {"kind": kind, "folder": EXPORTS, "files": len(named)}
    if kind == "zip":
        target = os.path.join(EXPORTS, f"spritesapi-sprites-{time.strftime('%Y%m%d-%H%M%S')}.zip")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
            for record, name in named:
                z.writestr(name, pixels(record))
        write_atomic(target, buffer.getvalue())
        result["zip"] = target
    else:
        for record, name in named:
            write_atomic(os.path.join(EXPORTS, *name.split("/")), pixels(record))
    if request.json.get("open", True):
        why = reveal(EXPORTS)
        result.update(opened=not why, why=why)
    return result


# --------------------------------------------------------------------------------- transforms of an anchor
def strip_frames(data: bytes, frames: int) -> list:
    """A horizontal strip cut into equal frames, each squared to one common cell with the feet on the
    floor — the game's rule for every sheet, animated or not."""
    width, height, rows = png_decode(data)
    frames = max(1, min(frames, width // max(1, height // 4)))
    fw = width // frames
    cells = []
    for i in range(frames):
        cell = [bytearray(row[4 * i * fw:4 * (i + 1) * fw]) for row in rows]
        cells.append(png_encode(fw, height, cell))
    sides = []
    for png in cells:
        made, side = squared(png)
        sides.append(side if made else 0)
    common = max(sides) or height
    out = []
    for png in cells:
        made, side = squared(png, at_least=common)
        out.append(made if made else png)
    return out


def stitch(frames: list) -> bytes:
    """Square frames side by side into one strip: width = height × frames, the game's animation format."""
    decoded = [png_decode(f) for f in frames]
    side = max(h for _, h, _ in decoded)
    rows = [bytearray() for _ in range(side)]
    for w, h, frows in decoded:
        for y in range(side):
            rows[y] += frows[y] if y < h else bytearray(4 * w)
    return png_encode(side * len(frames), side, rows)


def transform_records(anchor_record: dict, state: str, pngs: list, extra: dict) -> list:
    made = []
    for png in pngs:
        made.append(save(record_for("transform", {"prompt": anchor_record.get("prompt", "")}, png_of(png), {
            "unit": anchor_record.get("unit", ""), "state": state, "unit_prompt": anchor_record.get("unit_prompt", ""),
            "transform_of": anchor_record["id"], "cost": extra.pop("cost", None),
            "batch": anchor_record.get("batch", ""), "version": anchor_record.get("version"), **extra})))
    return made


def run_transform(job_id: str, plan: dict) -> None:
    """One instruction against one anchor, through whichever SpriteLab route was chosen. Everything that
    comes back is saved under the anchor's unit with the state name given."""
    anchor_record = plan["anchor"]
    image = base64.b64encode(pixels(anchor_record)).decode("ascii")
    method, instruction, state = plan["method"], plan["instruction"], plan["state"]
    with JOBS_LOCK:
        JOBS[job_id]["steps"][0]["status"] = "sending"
    try:
        if method == "animate":
            answer, _ = call("/animate", {"image_b64": image, "prompt": instruction, "frames": plan["frames"]})
            job = (answer or {}).get("job_id") if isinstance(answer, dict) else None
            if not job:
                raise Refused(502, "bad_response", "SpriteLab did not give an animation job back.")
            started = time.time()
            while True:
                time.sleep(4)
                with JOBS_LOCK:
                    JOBS[job_id]["steps"][0]["status"] = f"animating · {int(time.time() - started)}s"
                view, _ = call(f"/jobs/{job}", method="GET")
                view = view if isinstance(view, dict) else {}
                if view.get("status") == "succeeded":
                    break
                if view.get("status") == "failed":
                    raise Refused(502, "pipeline", "SpriteLab's animation failed" + (" and was refunded" if view.get("refunded") else ""))
                if time.time() - started > 900:
                    raise Refused(504, "timeout", "SpriteLab's animation took more than fifteen minutes")
            sheet = base64.b64decode(png_of(view.get("sheet_b64")))
            count = int(view.get("frame_count") or plan["frames"])
            frames = strip_frames(sheet, count)
            made = transform_records(anchor_record, f"{state}@{len(frames)}", [stitch(frames)],
                                     {"spritelab_id": view.get("id", ""), "cost": 20, "transform": "animate",
                                      "instruction": instruction, "frames": len(frames), "fps": view.get("fps")})
            made += transform_records(anchor_record, state, frames[:1], {"spritelab_id": view.get("id", ""),
                                      "transform": "animate", "instruction": instruction, "frame_of": made[0]["id"]})
            for i, frame_png in enumerate(frames[1:], start=2):
                made += transform_records(anchor_record, f"{state}_f{i}", [frame_png], {"spritelab_id": view.get("id", ""),
                                          "transform": "animate", "instruction": instruction, "frame_of": made[0]["id"]})
        elif method == "merge":
            answer, _ = call("/merge", {"target_b64": image, "donor_b64": image, "apply_as": "custom",
                                        "instructions": instruction, "variants": plan["variants"],
                                        "quality": plan["quality"]})
            answer = answer if isinstance(answer, dict) else {}
            pngs = [base64.b64decode(png_of(v.get("image_b64"))) for v in answer.get("variants") or []]
            if not pngs:
                raise Refused(502, "bad_response", "SpriteLab returned no variants.")
            made = transform_records(anchor_record, state, pngs, {"spritelab_id": answer.get("id", ""),
                                     "cost": answer.get("cost"), "transform": "merge", "instruction": instruction})
        else:
            answer, _ = call("/reskin", {"image_b64": image, "themes": [instruction], "variants": plan["variants"],
                                         "quality": plan["quality"], "match_silhouette": False})
            answer = answer if isinstance(answer, dict) else {}
            pngs = [base64.b64decode(png_of(v.get("image_b64"))) for v in answer.get("variants") or []]
            if not pngs:
                raise Refused(502, "bad_response", "SpriteLab returned no variants.")
            made = transform_records(anchor_record, state, pngs, {"spritelab_id": answer.get("id", ""),
                                     "cost": answer.get("cost"), "transform": "reskin", "instruction": instruction})
    except Refused as e:
        with JOBS_LOCK:
            JOBS[job_id]["steps"][0].update(status="failed", error=e.message, code=e.code)
            JOBS[job_id].update(done=True, error=e.message, code=e.code)
        return
    if plan.get("replace") and made:
        # the anchor steps aside under the next free _vN in its version; the first result takes its name
        siblings = {s.get("state") for s in catalogue()
                    if s.get("unit") == anchor_record.get("unit") and in_version(s, anchor_record.get("batch", ""), anchor_record.get("version"))}
        n = 2
        while f"{state}_v{n}" in siblings:
            n += 1
        save({**load(anchor_record["id"]), "state": f"{state}_v{n}", "renamed_at": frame.datasync.now(),
              "replaced_by": made[0]["id"]})
        for i, m in enumerate(made):
            fresh = load(m["id"]) or m
            save({**fresh, "state": state if i == 0 else f"{state}_alt{i + 1}", "replaces": anchor_record["id"]})
    with JOBS_LOCK:
        JOBS[job_id]["steps"][0].update(status="drawn", id=made[0]["id"], ids=[m["id"] for m in made])
        JOBS[job_id].update(done=True, credits_remaining=(answer or {}).get("credits_remaining") if isinstance(answer, dict) else None)


@frame.route("POST", "/api/transform")
def transform(request):
    """An instruction against a chosen anchor, through /animate, /merge (custom) or /reskin — the three
    SpriteLab routes that take an image and words. Which of them is 'smart transform' is what these find out."""
    if a_job_is_running():
        return 409, {"error": "something is already being drawn", "code": "busy"}
    anchor_record = load(str(request.json.get("id") or ""))
    if anchor_record is None or not pixels(anchor_record):
        return 404, {"error": "no such sprite", "code": "not_found"}
    instruction = tidy(request.json.get("instruction"), 400)
    if not instruction:
        return 400, {"error": "say what to change", "code": "bad_prompt"}
    method = one_of(request.json.get("method"), ("animate", "merge", "reskin"), "animate")
    replace = bool(request.json.get("replace")) and method != "animate"      # a strip cannot take a still's place
    state = (anchor_record.get("state") or "sprite") if replace else \
        (clean_name(request.json.get("state")).replace(" ", "_") or f"{anchor_record.get('state') or 'sprite'}_x")
    plan = {"anchor": anchor_record, "instruction": instruction, "method": method, "state": state, "replace": replace,
            "frames": whole(request.json.get("frames"), 2, 8, 6),
            "variants": 1 if replace else whole(request.json.get("variants"), 1, 6, 2),
            "quality": one_of(request.json.get("quality"), ("epic", "mythic"), "epic")}
    cost = {"animate": 20, "merge": (2 if plan["quality"] == "epic" else 6) * plan["variants"],
            "reskin": (2 if plan["quality"] == "epic" else 6) * plan["variants"]}[method]
    job_id = new_id("j")
    with JOBS_LOCK:
        JOBS.clear()
        JOBS[job_id] = {"id": job_id, "unit": anchor_record.get("unit") or state, "cost": cost, "done": False,
                        "error": "", "credits_remaining": None,
                        "steps": [{"name": f"{method}: {state}", "status": "waiting"}]}
    threading.Thread(target=run_transform, args=(job_id, plan), daemon=True).start()
    return job_snapshot(job_id)


@frame.route("GET", "/api/spritelab/routes")
def spritelab_routes(request):
    """Every route the API actually serves, from its own OpenAPI spec — documented or not."""
    try:
        answer, _ = call("/openapi.json", method="GET")
    except Refused as e:
        return refusal(e)
    paths = (answer or {}).get("paths") if isinstance(answer, dict) else None
    if not isinstance(paths, dict):
        return 502, {"error": "the spec had no paths in it", "code": "bad_response"}
    out = []
    for path, ops in sorted(paths.items()):
        for verb, op in (ops or {}).items():
            if isinstance(op, dict):
                out.append({"method": verb.upper(), "path": path, "summary": op.get("summary") or op.get("description", "")[:120]})
    return {"routes": out, "count": len(out)}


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
    wrong = looks_like_a_spritelab_key(given)
    if wrong:
        return 400, {"error": wrong, "code": "not_a_spritelab_key"}
    previous = key()
    set_key(given)
    try:
        answer, _ = call("/credits", method="GET")
    except Refused as e:
        set_key(previous)
        if e.code == "auth_invalid":
            e.message = (f"SpriteLab rejected the key it was sent \u2014 {masked(given)}, {len(given)} "
                         f"characters. If that is not the current one under Account \u2192 API keys, make a "
                         f"fresh key there and paste it; a key revoked or regenerated in the app stops working "
                         f"at once.")
        return refusal(e)
    answer = answer if isinstance(answer, dict) else {}
    return {"keyed": True, "key": masked(given), "credits": answer.get("credits"),
            "tier": answer.get("tier", "")}


def ver_key(tag: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", tag or "")) or (0,)


# --------------------------------------------------------------------------------- the three keys
def home_token_file() -> str:
    return os.path.join(home_dir(), "token.txt")


def github_token_source() -> str:
    if os.environ.get("GH_TOKEN"):
        return "session"
    return "file" if os.path.isfile(home_token_file()) else "none"


def gh_error(e: Exception) -> str:
    """GitHub's own sentence out of an HTTPError, which for a 403 is the diagnosis."""
    if isinstance(e, urllib.error.HTTPError):
        try:
            said = json.loads(e.read() or b"{}").get("message", "")
        except ValueError:
            said = ""
        return f"{e.code}: {said or e.reason}"
    return str(e)


def probe_github(repo_name: str, tok: str) -> dict:
    """Can this token see the repository, and can it write to it? Writing is checked with a git blob —
    a dangling object GitHub keeps no reference to and collects — so nothing appears in the repository."""
    out = {"repo": repo_name, "sees": False, "writes": False, "error": ""}
    if not tok:
        out["error"] = "no token"
        return out
    if not repo_name:
        out["error"] = "no repository"
        return out
    try:
        seen = frame.datasync.gh("GET", f"/repos/{repo_name}", tok)
        out["sees"] = isinstance(seen, dict) and bool(seen.get("full_name"))
        if not out["sees"]:
            out["error"] = f"404: the token cannot see {repo_name} (or it does not exist)"
            return out
    except Exception as e:                                     # noqa: BLE001
        out["error"] = gh_error(e)
        return out
    try:
        made = frame.datasync.gh("POST", f"/repos/{repo_name}/git/blobs",
                                 tok, {"content": "SpritesAPI write check", "encoding": "utf-8"})
        out["writes"] = isinstance(made, dict) and bool(made.get("sha"))
    except Exception as e:                                     # noqa: BLE001
        out["error"] = gh_error(e)
    return out


def keys_view() -> dict:
    g = game()
    return {
        "spritelab": {"set": bool(key()), "masked": masked(key())},
        "github": {"set": bool(frame.datasync.token()), "masked": masked(frame.datasync.token()),
                   "source": github_token_source(), "repo": frame.datasync.repo()},
        "game": {"set": bool(game_token()), "masked": masked(game_token()), "own": os.path.exists(GAME_TOKEN_FILE),
                 "repo": g["repo"], "branch": g["branch"], "path": g["path"]},
    }


@frame.route("GET", "/api/keys")
def keys_route(request):
    return keys_view()


@frame.route("POST", "/api/keys/test")
def keys_test(request):
    """One key, tried for real: SpriteLab's balance, or a GitHub repository seen and written to."""
    which = one_of(request.json.get("which"), ("spritelab", "github", "game"), "spritelab")
    if which == "spritelab":
        try:
            answer, _ = call("/credits", method="GET")
        except Refused as e:
            return {"which": which, "ok": False, "error": e.message, "code": e.code}
        answer = answer if isinstance(answer, dict) else {}
        return {"which": which, "ok": True, "credits": answer.get("credits"), "tier": answer.get("tier", "")}
    if which == "github":
        result = probe_github(frame.datasync.repo(), frame.datasync.token())
    else:
        result = probe_github(game()["repo"], game_token())
        if result["sees"]:
            try:
                result["ids_known"] = len(game_ids())
                result["manifest"] = len(game_manifest())
            except Exception as e:                             # noqa: BLE001
                result["error"] = result["error"] or gh_error(e)
    result["ok"] = result["sees"] and result["writes"]
    if result["sees"] and not result["writes"]:
        result["error"] = (f"the token can read {result['repo']} but not write to it \u2014 it needs Contents: "
                           f"Read and write" + (f" ({result['error']})" if result["error"] else ""))
    return {"which": which, **result}


@frame.route("POST", "/api/keys/github")
def keys_github(request):
    """The launcher's token, replaced from the page: written where the launcher reads it, and used by this
    session from now on. Checked for reading and writing first; a read-only token is the usual 403."""
    given = str(request.json.get("token") or "").strip()
    if not given:
        if os.path.exists(home_token_file()):
            os.remove(home_token_file())
        os.environ.pop("GH_TOKEN", None)
        return {"set": False, "masked": ""}
    if given.startswith("sl_live_"):
        return 400, {"error": "that is the SpriteLab key; this wants a GitHub token", "code": "not_a_github_token"}
    result = probe_github(frame.datasync.repo(), given)
    if not (result["sees"] and result["writes"]):
        return 400, {"error": result["error"] or "the token cannot write to the repository", "code": "token_refused",
                     **result}
    write_atomic(home_token_file(), (given + "\n").encode("utf-8"))
    os.environ["GH_TOKEN"] = given
    return {"set": True, "masked": masked(given), "source": "session", **result}


@frame.route("GET", "/api/game")
def game_status(request):
    g = game()
    return {**g, "sheets": list(GAME_SHEETS), "frames": list(GAME_FRAMES), "token": masked(game_token()),
            "own_token": os.path.exists(GAME_TOKEN_FILE)}


@frame.route("POST", "/api/game/token")
def game_token_route(request):
    """Checked against the play repository before it is kept: the launcher's token is scoped to this app's
    own repository, so pushing art needs one that can see the play repository too."""
    given = str(request.json.get("token") or "").strip()
    if not given:
        set_game_token("")
        return {"own_token": False, "token": masked(game_token())}
    if given.startswith("sl_live_"):
        return 400, {"error": "that is the SpriteLab key; this wants a GitHub token", "code": "not_a_github_token"}
    previous = game_token() if os.path.exists(GAME_TOKEN_FILE) else ""
    set_game_token(given)
    try:
        seen = frame.datasync.gh("GET", f"/repos/{game()['repo']}", given)
        if not isinstance(seen, dict) or not seen.get("full_name"):
            raise ValueError(f"the token cannot see {game()['repo']}")
        if not (seen.get("permissions") or {}).get("push", True):
            raise ValueError(f"the token can read {game()['repo']} but not write to it")
    except Exception as e:                                     # noqa: BLE001
        set_game_token(previous)
        return 400, {"error": f"{e}", "code": "game_token_refused"}
    return {"own_token": True, "token": masked(given), "repo": game()["repo"]}


@frame.route("GET", "/api/game/check")
def game_check_route(request):
    unit = clean_name(request.query.get("unit", ""))
    if not unit:
        return 400, {"error": "which unit?", "code": "bad_unit"}
    version = request.query.get("version")
    return game_check(unit, request.query.get("batch", ""), int(version) if (version or "").isdigit() else None)


def push_unit(unit: str, batch: str = "", version=None) -> tuple:
    """(status, body): the checks, then one file per sheet, then the manifest only if the id is new to it."""
    check = game_check(unit, batch, version) if unit else {"problems": ["which unit?"]}
    if check["problems"]:
        return 400, {"error": "; ".join(check["problems"]), "code": "not_pushable", "check": check}
    cells, _ = game_sheets(unit, batch, version)
    pushed = []
    try:
        for cell in cells:
            rel = f"{unit}/{cell['filename']}"
            game_write(rel, cell["png"], f"{unit}: {cell['filename']} ({cell['side']}px) from SpritesAPI")
            pushed.append(rel)
        listed = game_manifest()
        if unit not in listed:
            listed.append(unit)
            game_write("manifest.json", (json.dumps(listed, indent=1) + "\n").encode("utf-8"),
                       f"manifest: add {unit}")
            added = True
        else:
            added = False
    except Exception as e:                                     # noqa: BLE001
        return 502, {"error": f"GitHub refused while pushing: {e}", "code": "push_failed", "pushed": pushed}
    g = game()
    return 200, {"unit": unit, "pushed": pushed, "cell": check["cell"], "manifest_added": added,
                 "folder_url": f"https://github.com/{g['repo']}/tree/{g['branch']}/{g['path']}/"
                               + urllib.parse.quote(unit)}


@frame.route("POST", "/api/game/push")
def game_push(request):
    """Validated first, then one file per sheet, then the manifest only if the id is new to it."""
    unit = clean_name(request.json.get("unit"))
    batch = str(request.json.get("batch") or "")
    version = request.json.get("version") if isinstance(request.json.get("version"), int) else None
    status, body = push_unit(unit, batch, version)
    return (status, body) if status != 200 else body


def run_push_all(job_id: str, units: list) -> None:
    """Every unit in turn: checked, pushed if it can be, the reason kept if it cannot. One refusal does not
    stop the rest; a GitHub failure on one unit does not either."""
    for i, unit in enumerate(units):
        with JOBS_LOCK:
            JOBS[job_id]["steps"][i]["status"] = "checking"
        status, body = push_unit(unit)
        with JOBS_LOCK:
            if status == 200:
                JOBS[job_id]["steps"][i].update(status=f"pushed {len(body['pushed'])}", pushed=body["pushed"])
            else:
                JOBS[job_id]["steps"][i].update(status="skipped" if status == 400 else "failed", error=body.get("error", ""))
    with JOBS_LOCK:
        JOBS[job_id].update(done=True)


@frame.route("POST", "/api/game/push-all")
def game_push_all(request):
    """Push all: every unit in the library, newest of each state, checked against the game and pushed when
    it passes. Answers at once with a job; the steps say which went and why the others did not."""
    if a_job_is_running():
        return 409, {"error": "something is already being drawn", "code": "busy"}
    units = sorted({s["unit"] for s in catalogue() if s.get("unit") and s.get("state")})
    if not units:
        return 400, {"error": "no units to push", "code": "empty"}
    job_id = new_id("j")
    with JOBS_LOCK:
        JOBS.clear()
        JOBS[job_id] = {"id": job_id, "unit": "everything", "cost": 0, "done": False, "error": "", "credits_remaining": None,
                        "steps": [{"name": u, "status": "waiting"} for u in units]}
    threading.Thread(target=run_push_all, args=(job_id, units), daemon=True).start()
    return job_snapshot(job_id)


@frame.route("GET", "/api/update-check")
def update_check(request):
    """Is there a newer release than the one running? Asked of GitHub with this device's token, through this
    device's certificate setting. The launcher is what installs it; this only looks."""
    tok, rp = frame.datasync.token(), frame.datasync.repo()
    if not (tok and rp):
        return 400, {"error": "not linked to GitHub in this session \u2014 no token reached the app",
                     "code": "not_linked"}
    try:
        latest = frame.datasync.gh("GET", f"/repos/{rp}/releases/latest", tok)
    except Exception as e:                                     # noqa: BLE001  the message is the answer
        return 503, {"error": f"GitHub did not answer: {e}", "code": "unreachable"}
    tag = (latest or {}).get("tag_name", "") if isinstance(latest, dict) else ""
    if not tag:
        return 404, {"error": "no release found", "code": "not_found"}
    return {"installed": frame.version(), "latest": tag, "newer": ver_key(tag) > ver_key(frame.version()),
            "notes": ((latest.get("body") or "")[:600]), "transport": frame.transport()}


@frame.route("POST", "/api/restart")
def restart_for_update(request):
    """Leave the flag the launcher looks for, then stop exactly as Stop does. The launcher pushes the data,
    runs itself again, finds the newest release, installs it, and the page reloads onto it."""
    if frame.transport() == "direct":
        return 400, {"error": "this app was started without the launcher, so there is nothing to restart it",
                     "code": "no_launcher"}
    flag = os.path.join(home_dir(), "restart.flag")
    write_atomic(flag, b"the page asked\n")
    frame._quit(request)
    return {"ok": True, "restarting": True, "flag": flag}


@frame.route("GET", "/api/find")
def find_sprites(request):
    """Where else on this machine sprite records have ended up, so 'they are gone' becomes a folder."""
    return {"folder": SPRITES, "here": len(catalogue(include_deleted=True)), "elsewhere": stray_folders()}


@frame.route("POST", "/api/adopt")
def adopt_sprites(request):
    done = adopt(str(request.json.get("folder") or ""))
    return (400, done) if "error" in done else done


@frame.route("POST", "/api/open-folder")
def open_folder(request):
    os.makedirs(SPRITES, exist_ok=True)
    why = reveal(SPRITES)
    return {"folder": SPRITES, "opened": not why, "why": why}


@frame.route("POST", "/api/import")
def import_pngs(request):
    """PNG files from anywhere — the SpriteLab web app's downloads, an old export — as records. No SpriteLab
    id, so no retune or style matching, but crop, export and the unit zip all work on them."""
    made, refused = [], []
    for item in (request.json.get("files") or [])[:200]:
        name = clean_name(os.path.splitext(str((item or {}).get("name") or ""))[0]) or "imported"
        image = png_of((item or {}).get("b64"))
        try:
            raw = base64.b64decode(image or "")
        except (ValueError, TypeError):
            raw = b""
        if raw[:8] != b"\x89PNG\r\n\x1a\n":
            refused.append(name)
            continue
        unit = clean_name(request.json.get("unit"))
        extra = {"spritelab_id": "", "cost": 0, "imported_from": name}
        if unit:
            extra.update(unit=unit, state=name.replace(" ", "_"))
        made.append(save(record_for("import", {"prompt": name}, image, extra)))
    return {"sprites": [summary(r) for r in made], "refused": refused}


def history_cards(text: str) -> list:
    """SpriteLab's history grid, pasted as HTML: every card's id, kind, prompt and time. Cards look like
    <div class="history-card is-rotation" data-key="<32 hex>" …> … <div class="history-card-prompt" …>the
    prompt</div><div class="history-card-time">7 Sept, 22:45</div>. Bare ids and /sprites/<id>/ links in
    plain text are read too, as rotations of unknown prompt."""
    import html as html_
    found, seen = [], set()
    try:                                                       # the bookmarklet sends the cards as JSON already
        given = json.loads(text)
        if isinstance(given, list):
            for c in given:
                cid = str((c or {}).get("id") or "")
                if re.fullmatch(r"[0-9a-f]{16,64}", cid) and cid not in seen:
                    seen.add(cid)
                    found.append({"id": cid, "kind": str(c.get("kind") or "rotation"), "prompt": str(c.get("prompt") or "").strip()[:400],
                                  "time": str(c.get("time") or "").strip()[:40]})
            return found
    except ValueError:
        pass
    for card in re.split(r'(?=<div class="history-card[ "])', text)[1:]:      # not -prompt, -time, -img
        key = re.search(r'data-key="([0-9a-f]{16,64})"', card)
        if not key or key.group(1) in seen:
            continue
        seen.add(key.group(1))
        kind = "rotation" if "is-rotation" in card[:200] else "animation" if "is-animation" in card[:200] else "sprite"
        prompt = re.search(r'class="history-card-prompt"[^>]*>(.*?)</div>', card, re.S)
        when = re.search(r'class="history-card-time"[^>]*>(.*?)</div>', card, re.S)
        found.append({"id": key.group(1), "kind": kind,
                      "prompt": html_.unescape(re.sub(r"<[^>]+>", "", prompt.group(1))).strip() if prompt else "",
                      "time": html_.unescape(when.group(1)).strip() if when else ""})
    if not found:                                              # not the grid: any ids or links in the text
        for m in re.finditer(r"(?:/sprites/)?([0-9a-f]{32})\b", text):
            if m.group(1) not in seen:
                seen.add(m.group(1))
                found.append({"id": m.group(1), "kind": "rotation", "prompt": "", "time": ""})
    return found


@frame.route("POST", "/api/history/parse")
def parse_history(request):
    cards = history_cards(str(request.json.get("text") or "")[:2_000_000])
    known = {s.get("rotation_id") or s.get("spritelab_id") for s in catalogue()}
    for c in cards:
        c["known"] = c["id"] in known                         # already in the library: unticked by default
    return {"cards": cards, "rotations": sum(1 for c in cards if c["kind"] == "rotation")}


@frame.route("POST", "/api/fetch-rotation")
def fetch_rotation(request):
    """A rotation made in SpriteLab's own app, by its id: the stitched sheet is the one download the API
    offers for it (…/download?kind=sheet), and it comes in rotation order — S,SE,E,NE,N,NW,W,SW for eight,
    S,E,N,W for four — so it is cut into facings and saved as a version of the unit named, with the plan
    Omen uses, so Create variants and regenerate missing work on it like any other."""
    rotation_id = str(request.json.get("id") or "").strip()
    unit = clean_name(request.json.get("unit"))
    directions = 4 if str(request.json.get("directions")) == "4" else 8
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", rotation_id):
        return 400, {"error": "not a SpriteLab id", "code": "bad_id"}
    if not unit:
        return 400, {"error": "which unit?", "code": "bad_unit"}
    try:
        answer, _ = call(f"/sprites/{rotation_id}/download?kind=sheet", method="GET")
    except Refused as e:
        return refusal(e)
    sheet = png_of(answer if isinstance(answer, (bytes, bytearray)) else (answer or {}).get("image_b64"))
    if not sheet:
        return 502, {"error": "no sheet came back", "code": "bad_response"}
    width, height, rows = png_decode(base64.b64decode(sheet))
    if width % directions:
        return 400, {"error": f"the sheet is {width} wide, not a multiple of {directions}; try the other count",
                     "code": "bad_sheet"}
    order = ["S", "SE", "E", "NE", "N", "NW", "W", "SW"] if directions == 8 else ["S", "E", "N", "W"]
    cell = width // directions
    batch = new_id("j")
    plan = {"states": [{**s} for s in OMEN["states"]], "shared": {"height": height}, "quality": "epic", "prompt": ""}
    made = []
    for i, facing in enumerate(order):
        frame_rows = [bytearray(row[4 * i * cell:4 * (i + 1) * cell]) for row in rows]
        if not any(any(row[3::4]) for row in frame_rows):
            continue                                           # an empty column: a facing the sheet does not have
        made.append(save(record_for("rotation", {"facing": facing, "height": height}, png_of(png_encode(cell, height, frame_rows)), {
            "spritelab_id": rotation_id, "rotation_id": rotation_id, "facing": facing, "cost": 0, "fetched": True,
            "unit": unit, "state": f"attack_{facing}", "version": 1, "batch": batch, "variants_plan": plan,
            **({"anchor": True} if facing == "S" and not anchor() else {})})))
    return {"sprites": [summary(r) for r in made], "unit": unit, "batch": batch}


@frame.route("POST", "/api/fetch")
def fetch_by_id(request):
    """Sprites SpriteLab still holds, by id: the one retrieval the API offers. Free, owner-only."""
    made, failed = [], []
    for sprite_id in [str(x).strip() for x in (request.json.get("ids") or [])][:50]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,80}", sprite_id):
            failed.append({"id": sprite_id, "why": "not a SpriteLab id"})
            continue
        try:
            answer, headers = call(f"/sprites/{sprite_id}/download", method="GET")
        except Refused as e:
            failed.append({"id": sprite_id, "why": e.message})
            if e.code in ("no_key", "unreachable", "certificate", "auth_invalid"):
                break
            continue
        image = png_of(answer if isinstance(answer, (bytes, bytearray)) else (answer or {}).get("image_b64"))
        if not image:
            failed.append({"id": sprite_id, "why": "no image came back"})
            continue
        made.append(save(record_for("sprite", {"prompt": f"fetched {sprite_id}"}, image,
                                    {"spritelab_id": sprite_id, "cost": 0, "fetched": True})))
    return {"sprites": [summary(r) for r in made], "failed": failed}


@frame.route("GET", "/api/preset-from")
def preset_from_sprite(request):
    record = load(request.query.get("id", ""))
    if record is None:
        return 404, {"error": "no such sprite", "code": "not_found"}
    return {"preset": preset_from(summary(record))}


@frame.route("GET", "/api/presets")
def list_presets(request):
    return {"presets": presets()}


@frame.route("POST", "/api/presets")
def save_preset(request):
    """The whole of a Create tab except the words, under a name. One file per preset; it travels."""
    name = clean_name(request.json.get("name"))
    if not name:
        return 400, {"error": "a preset needs a name", "code": "bad_name"}
    mode = one_of(request.json.get("mode"), ("sprite", "micro", "pack", "unit"), "sprite")
    kept = {"slug": slug(name), "name": name, "mode": mode, "saved_at": frame.datasync.now(),
            "device": frame.datasync.device(),
            "settings": {k: v for k, v in (request.json.get("settings") or {}).items()
                         if k in ("height", "detail", "max_colours", "outline_thickness", "isometric",
                                  "style_notes", "direction", "quality", "size", "grid", "variance")}}
    if mode == "unit":
        kept["anchor_quality"] = one_of(request.json.get("anchor_quality"), ("epic", "mythic"), "mythic")
        kept["match_anchor"] = bool(request.json.get("match_anchor", True))
        kept["states"] = [{"name": clean_name(s.get("name")).replace(" ", "_"), "line": tidy(s.get("line"), 600),
                           "direction": one_of(s.get("direction"), DIRECTIONS, "front"),
                           "source": (str((s or {}).get("source") or "").strip() if str((s or {}).get("source") or "").startswith("rotate:")
                                      else clean_name((s or {}).get("source")).replace(" ", "_")),
                           "instruction": tidy((s or {}).get("instruction"), 400)}
                          for s in (request.json.get("states") or [])[:MAX_STATES] if clean_name(s.get("name"))]
        kept["flow"] = ("rotate" if any(s["source"].startswith("rotate:") for s in kept["states"])
                        else "anchor" if any(s["source"] for s in kept["states"]) else "matched")
        kept["versions"] = whole(request.json.get("versions"), 1, 4, 1)
        if not kept["states"]:
            return 400, {"error": "a unit preset needs at least one state", "code": "bad_states"}
    reference = str(request.json.get("reference_id") or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{4,80}", reference):
        kept["reference_id"] = reference               # a saved preset can carry the id its sprites match
    write_atomic(preset_path(kept["slug"]), json.dumps(kept, indent=1, sort_keys=True).encode("utf-8"))
    return {"preset": kept, "presets": presets()}


@frame.route("POST", "/api/presets/delete")
def delete_preset(request):
    """A tombstone, for the same reason a sprite's is: a removed file comes back on the next pull."""
    wanted = slug(request.json.get("slug") or request.json.get("name"))
    if not wanted:
        return 400, {"error": "which preset?", "code": "bad_name"}
    if wanted.endswith("-saved"):
        wanted = wanted[:-6]                                   # the file is the built-in's name; the listing renamed it
    write_atomic(preset_path(wanted), json.dumps({"slug": wanted, "deleted": True,
                                                  "deleted_at": frame.datasync.now()}).encode("utf-8"))
    return {"presets": presets()}


@frame.route("POST", "/api/settings")
def change_settings(request):
    """Whether this device's sprites go to GitHub. Ninety units is 360 files, each its own commit on every
    push — worth turning off on a device that is only making them."""
    changes = {}
    if "sync_sprites" in request.json:
        changes["sync_sprites"] = bool(request.json["sync_sprites"])
    if "certificates" in request.json:
        changes["certificates"] = one_of(request.json["certificates"], ("verify", "trust-network"), "verify")
    for key_ in ("game_repo", "game_branch", "game_path"):
        if key_ in request.json:
            changes[key_] = tidy(request.json[key_], 200).rstrip("/")
    if isinstance(request.json.get("editor_keys"), dict):
        changes["editor_keys"] = {str(k)[:1].lower(): v for k, v in request.json["editor_keys"].items()
                                  if isinstance(v, str) and v in EDITOR_TOOLS and str(k).strip()}
    return save_settings(changes)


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


@frame.route("POST", "/api/sprite/rename")
def rename_sprite(request):
    """A new state name and/or unit for one sprite — the fix when a rotation's facing came back under the
    wrong tag. Everything else about the record, its version included, stays."""
    record = load(str(request.json.get("id") or ""))
    if record is None:
        return 404, {"error": "no such sprite", "code": "not_found"}
    changes = {}
    if "state" in request.json:
        state = clean_name(request.json.get("state")).replace(" ", "_")
        if not state:
            return 400, {"error": "a state needs a name", "code": "bad_name"}
        changes["state"] = state
    if "unit" in request.json:
        changes["unit"] = clean_name(request.json.get("unit"))
    if not changes:
        return 400, {"error": "nothing to rename", "code": "bad_request"}
    return {"sprite": summary(save({**record, **changes, "renamed_at": frame.datasync.now()}))}


UNIT_STATES = ("front_idle", "back_idle", "attack_S", "attack_SW", "attack_W", "attack_NW", "attack_N", "attack_NE",
               "attack_E", "attack_SE")
FACING_WORDS = {"N": "directly away from the viewer (north)", "S": "the viewer (south)",
                "E": "the viewer's right (east)", "W": "the viewer's left (west)",
                "NE": "away from the viewer and to the right (north-east)", "NW": "away from the viewer and to the left (north-west)",
                "SE": "toward the viewer and to the right (south-east)", "SW": "toward the viewer and to the left (south-west)"}
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
MIRROR = {"E": "W", "W": "E", "NE": "NW", "NW": "NE", "SE": "SW", "SW": "SE"}


def source_preference(state: str) -> list:
    """The states to make `state` from, best first: the most information about the same view, so the
    transform has the least to invent. A missing attack: its mirror, then its neighbours at 45°, then the
    idle of its half, then 90°, 135°, the opposite. A missing idle: the attack on its own facing outward."""
    if state == "front_idle":
        return ["attack_S", "attack_SE", "attack_SW", "attack_E", "attack_W", "attack_NE", "attack_NW", "attack_N", "back_idle"]
    if state == "back_idle":
        return ["attack_N", "attack_NE", "attack_NW", "attack_E", "attack_W", "attack_SE", "attack_SW", "attack_S", "front_idle"]
    facing = state[len("attack_"):]
    i = COMPASS.index(facing)
    ring = lambda k: [f"attack_{COMPASS[(i + k) % 8]}", f"attack_{COMPASS[(i - k) % 8]}"]
    idle = "back_idle" if facing in ("N", "NE", "NW") else "front_idle" if facing in ("S", "SE", "SW") else ""
    if facing in ("E", "W"):                                   # his order: the mirror, ±45°, ±135°, then N and S
        out = [f"attack_{MIRROR[facing]}"] + ring(1) + ring(3) + ring(2) + ["front_idle", "back_idle"]
    else:
        out = ([f"attack_{MIRROR[facing]}"] if facing in MIRROR else []) + ring(1) + ([idle] if idle else []) \
            + ring(2) + ring(3) + [f"attack_{COMPASS[(i + 4) % 8]}"] + [n for n in ("front_idle", "back_idle") if n != idle]
    seen, ordered = set(), []
    for n in out:
        if n not in seen:
            seen.add(n); ordered.append(n)
    return ordered


def missing_instruction(state: str, source_state: str, plan: dict | None) -> str:
    """What to tell the merge: the state's own line when the unit's plan has one, else the facing spelled out."""
    lines = {s["name"]: s.get("line", "") for s in (plan or {}).get("states", [])}
    if state in ("front_idle", "back_idle"):
        if lines.get(state):
            return f"Change pose: {lines[state]}"
        return ("Change pose: standing at the ready, facing the viewer, idle (not attacking)." if state == "front_idle"
                else "Change pose: seen from directly behind, standing at the ready, idle (not attacking).")
    facing = state[len("attack_"):]
    if source_state in ("front_idle", "back_idle"):
        return f"Change pose: attacking, mid-strike, facing {FACING_WORDS[facing]}."
    return f"Change pose: the same attack, turned to face {FACING_WORDS[facing]}."


def version_missing(unit: str, batch: str, version) -> dict:
    have = {}
    for sprite in catalogue():                                 # newest first
        if sprite.get("unit") == unit and in_version(sprite, batch, version) and sprite.get("state") in UNIT_STATES:
            have.setdefault(sprite["state"], sprite)
    plan = next((load(s["id"]).get("variants_plan") for s in have.values() if load(s["id"]) and load(s["id"]).get("variants_plan")), None)
    items = []
    for state in UNIT_STATES:
        if state in have:
            continue
        chain = [n for n in source_preference(state) if n in have]
        if not chain:
            continue
        items.append({"state": state, "source_state": chain[0], "source_id": have[chain[0]]["id"],
                      "alternatives": [{"state": n, "id": have[n]["id"]} for n in chain],
                      "instruction": missing_instruction(state, chain[0], plan)})
    return {"unit": unit, "batch": batch, "version": version, "have": sorted(have), "missing": items}


@frame.route("GET", "/api/version/missing")
def version_missing_route(request):
    unit = clean_name(request.query.get("unit", ""))
    if not unit:
        return 400, {"error": "which unit?", "code": "bad_unit"}
    version = request.query.get("version")
    return version_missing(unit, request.query.get("batch", ""), int(version) if (version or "").isdigit() else None)


def run_regenerate(job_id: str, items: list, quality: str) -> None:
    """Each missing state as one /merge from the sprite chosen for it, with the instruction as edited."""
    for i, item in enumerate(items):
        source_record = load(item["source_id"])
        with JOBS_LOCK:
            JOBS[job_id]["steps"][i]["status"] = f"from {item['source_state']}"
        if source_record is None or not pixels(source_record):
            with JOBS_LOCK:
                JOBS[job_id]["steps"][i].update(status="failed", error="the source sprite is gone")
            continue
        image = base64.b64encode(pixels(source_record)).decode("ascii")
        try:
            answer, _ = call("/merge", {"target_b64": image, "donor_b64": image, "apply_as": "custom",
                                        "instructions": item["instruction"], "variants": 1, "quality": quality})
        except Refused as e:
            with JOBS_LOCK:
                JOBS[job_id]["steps"][i].update(status="failed", error=e.message, code=e.code)
                JOBS[job_id].update(done=True, error=e.message, code=e.code)
            return
        answer = answer if isinstance(answer, dict) else {}
        pngs = [base64.b64decode(png_of(v.get("image_b64"))) for v in answer.get("variants") or []]
        if not pngs:
            with JOBS_LOCK:
                JOBS[job_id]["steps"][i].update(status="failed", error="SpriteLab returned no variant")
            continue
        made = transform_records(source_record, item["state"], pngs[:1], {
            "spritelab_id": answer.get("id", ""), "cost": answer.get("cost"), "transform": "merge",
            "instruction": item["instruction"], "regenerated": True})
        with JOBS_LOCK:
            JOBS[job_id]["steps"][i].update(status="drawn", id=made[0]["id"], ids=[made[0]["id"]])
            JOBS[job_id]["credits_remaining"] = answer.get("credits_remaining")
    with JOBS_LOCK:
        JOBS[job_id].update(done=True)


@frame.route("POST", "/api/version/regenerate")
def version_regenerate(request):
    """Regenerate missing: the states a version lacks, each merged from the sprite chosen for it with the
    instruction as the user left it, at the quality picked."""
    if a_job_is_running():
        return 409, {"error": "something is already being drawn", "code": "busy"}
    unit = clean_name(request.json.get("unit"))
    quality = one_of(request.json.get("quality"), ("epic", "mythic"), "epic")
    items = []
    for raw in (request.json.get("items") or [])[:len(UNIT_STATES)]:
        state = clean_name((raw or {}).get("state")).replace(" ", "_")
        source = load(str((raw or {}).get("source_id") or ""))
        instruction = tidy((raw or {}).get("instruction"), 400)
        if state in UNIT_STATES and source is not None and instruction:
            items.append({"state": state, "source_id": source["id"], "source_state": source.get("state", ""),
                          "instruction": instruction})
    if not unit or not items:
        return 400, {"error": "nothing to regenerate", "code": "empty"}
    job_id = new_id("j")
    with JOBS_LOCK:
        JOBS.clear()
        JOBS[job_id] = {"id": job_id, "unit": unit, "done": False, "error": "", "credits_remaining": None,
                        "cost": variant_cost(quality, 1) * len(items),
                        "steps": [{"name": it["state"], "status": "waiting"} for it in items]}
    threading.Thread(target=run_regenerate, args=(job_id, items, quality), daemon=True).start()
    return job_snapshot(job_id)


@frame.route("GET", "/api/version/plan")
def version_plan(request):
    """What a version was drawn from: the description, the states with their lines and sources, the
    settings and quality — read off the records it carries — so it can be edited and drawn again."""
    unit = clean_name(request.query.get("unit", ""))
    batch = request.query.get("batch", "")
    version = request.query.get("version")
    version = int(version) if (version or "").isdigit() else None
    members = [s for s in catalogue() if s.get("unit") == unit and in_version(s, batch, version)]
    if not members:
        return 404, {"error": "no such version", "code": "not_found"}
    plan = next((s["variants_plan"] for s in members if s.get("variants_plan")), None)
    if plan:
        states, shared = plan["states"], plan.get("shared") or {}
        quality, prompt = plan.get("quality") or "epic", plan.get("prompt") or ""
    else:                                                      # older records: what they still say about themselves
        states = [{"name": s["state"], "line": s.get("state_line", ""), "direction": s.get("state_direction") or "front",
                   "source": ""} for s in sorted(members, key=lambda s: s["id"]) if s.get("state")]
        first = load(members[0]["id"]) or {}
        shared, quality = first.get("settings") or {}, (first.get("settings") or {}).get("quality") or "epic"
        prompt = members[0].get("unit_prompt") or members[0].get("prompt") or ""
    return {"unit": unit, "batch": batch, "version": version, "prompt": prompt, "states": states,
            "shared": {k: shared[k] for k in ("height", "detail", "max_colours", "outline_thickness", "style_notes") if k in shared},
            "quality": quality, "count": len(members)}


@frame.route("POST", "/api/version/regenerate-all")
def version_regenerate_all(request):
    """Regenerate: the version is deleted whole and drawn again from the (edited) plan, as one job that
    runs the rotation or anchor and then the merges, so what comes back is a complete new version."""
    if a_job_is_running():
        return 409, {"error": "something is already being drawn", "code": "busy"}
    unit = clean_name(request.json.get("unit"))
    batch = str(request.json.get("batch") or "")
    version = request.json.get("version") if isinstance(request.json.get("version"), int) else None
    if not unit:
        return 400, {"error": "which unit?", "code": "bad_unit"}
    try:
        plan = plan_from(type("R", (), {"json": {**request.json, "unit": unit, "versions": 1}})())
    except Refused as e:
        return refusal(e)
    gone = 0
    for sprite in catalogue():
        if sprite.get("unit") == unit and (in_version(sprite, batch, version) if batch else not sprite.get("batch")):
            record = load(sprite["id"])
            if record:
                save({**summary(record), "deleted": True, "deleted_at": frame.datasync.now(), "deleted_by": frame.datasync.device()})
                gone += 1
    plan["auto_variants"] = True
    job_id = new_id("j")
    with JOBS_LOCK:
        JOBS.clear()
        cost = plan_cost(plan) + variant_cost(plan["anchor_quality"], 1) * len(derived_states(plan))
        JOBS[job_id] = {"id": job_id, "unit": unit, "cost": cost, "done": False, "error": "", "credits_remaining": None,
                        "replaced": gone, "steps": [{"name": s["name"], "status": "waiting"} for s in plan["states"]]}
    threading.Thread(target=run_unit, args=(job_id, plan), daemon=True).start()
    return job_snapshot(job_id)


@frame.route("POST", "/api/version/delete")
def delete_version(request):
    """Every sprite of one version of a unit — the run's batch (and version within it) — tombstoned the same
    way a single deletion is, so the sync forgets them everywhere."""
    unit = clean_name(request.json.get("unit"))
    batch = str(request.json.get("batch") or "")
    version = request.json.get("version") if isinstance(request.json.get("version"), int) else None
    if not unit:
        return 400, {"error": "which unit?", "code": "bad_unit"}
    gone = []
    for sprite in catalogue():
        if sprite.get("unit") != unit:
            continue
        if batch and not in_version(sprite, batch, version):
            continue
        if not batch and sprite.get("batch"):                  # no batch given: only the run-less leftovers
            continue
        record = load(sprite["id"])
        if record:
            save({**summary(record), "deleted": True, "deleted_at": frame.datasync.now(),
                  "deleted_by": frame.datasync.device()})
            gone.append(sprite["id"])
    return {"ok": True, "deleted": gone, "count": len(gone)}


# ---------------------------------------------------------------------------------------------------------
# Routes go ABOVE this line. Anything written below it is never reached, because main() does not return
# until the app stops. test_system.py fails the build if a route ends up down here.
# ---------------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    raise SystemExit(frame.main())
