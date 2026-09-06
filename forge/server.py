"""Forge — SpritesAPI's own sprite service. Standard-library HTTP, the model behind one module.

    GET  /api/v1/health                 what is loaded, on what
    GET  /api/v1/credits                {"credits": "free", "tier": "forge"}  (so the app's key test passes)
    GET  /api/v1/poses                  the pose templates, as keypoints
    GET  /api/v1/poses/<name>.png       one template drawn, to look at
    POST /api/v1/generate               a sprite: PNG bytes back, ids and the seed in headers
    GET  /api/v1/sprites/<id>/download  a sprite made earlier

/generate takes JSON: prompt (required), pose (a template name, or keypoints), height (16–512, default 128),
max_colours (2–64, default 24), outline_thickness (0–3, default 1), style_notes, reference_image_b64 (a PNG
of the character to keep — the IP-Adapter's input), reference_strength (0–1), seed (default random),
steps, guidance, control (ControlNet weight). Every result is cleaned the same way: keyed, cropped, scaled
to a pixel grid, palette-snapped, outlined.

    python server.py                    port 5040, model chosen by what is installed
    FORGE_MODEL=fake python server.py   the stand-in, for the app's tests
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import random
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cleanup  # noqa: E402
import pipeline  # noqa: E402
import poses  # noqa: E402
from pngio import png_decode, png_encode  # noqa: E402

VERSION = "0.1.0"
OUT = os.environ.get("FORGE_OUT") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "forge-out")
MODEL = None
LOCK = threading.Lock()                                        # one generation at a time on one GPU


def whole(value, low, high, fallback):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return fallback


def real(value, low, high, fallback):
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return fallback


def new_id() -> str:
    return f"f{time.strftime('%Y%m%d-%H%M%S')}{int(time.time() % 1 * 1000):03d}-{random.randrange(16 ** 6):06x}"


def generate(body: dict) -> tuple:
    """(png bytes, headers dict) or raises ValueError with the reason."""
    prompt = " ".join(str(body.get("prompt") or "").split())
    if not prompt:
        raise ValueError("a prompt is needed")
    pose = body.get("pose") or "front_idle"
    template = poses.from_json(pose) if isinstance(pose, dict) else poses.pose_for(str(pose))
    if template is None:
        raise ValueError(f"no pose called {pose!r}; one of {', '.join(poses.POSES)}")
    pose_size = 1024 if getattr(MODEL, "size", 1024) >= 1024 else 512
    pose_rows = poses.render(template, pose_size, real(body.get("pose_scale"), 0.4, 1.0, 0.92))
    reference = None
    if body.get("reference_image_b64"):
        text = str(body["reference_image_b64"])
        reference = base64.b64decode(text.split(",", 1)[1] if text.startswith("data:") else text)
        if reference[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("reference_image_b64 is not a PNG")
    seed = whole(body.get("seed"), 0, 2 ** 31 - 1, random.randrange(2 ** 31))
    with LOCK:
        rows, w, h = MODEL.generate(pipeline.prompt_for(prompt, str(body.get("style_notes") or "")),
                                    pose_rows, pose_size, reference, seed,
                                    steps=whole(body.get("steps"), 4, 80, 28),
                                    guidance=real(body.get("guidance"), 1.0, 15.0, 6.5),
                                    control=real(body.get("control"), 0.0, 1.5, 0.8),
                                    reference_strength=real(body.get("reference_strength"), 0.0, 1.0, 0.6))
    rows, w, h, palette = cleanup.sprite_from(rows, w, h, height=whole(body.get("height"), 16, 512, 128),
                                              max_colours=whole(body.get("max_colours"), 2, 64, 24),
                                              outline_thickness=whole(body.get("outline_thickness"), 0, 3, 1))
    if rows is None:
        raise ValueError(f"the model drew {palette}")
    png = png_encode(w, h, rows)
    sprite_id = new_id()
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, f"{sprite_id}.png"), "wb") as f:
        f.write(png)
    return png, {"X-Forge-Sprite-Id": sprite_id, "X-Forge-Seed": str(seed), "X-Forge-Size": f"{w}x{h}",
                 "X-Forge-Colours": str(len(palette)), "X-SpriteLab-Sprite-Id": sprite_id,
                 "X-SpriteLab-Credits-Remaining": "free"}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):                          # noqa: N802
        sys.stdout.write(f"{time.strftime('%H:%M:%S')}  {fmt % args}\n")
        sys.stdout.flush()

    def send(self, code: int, body: bytes, ctype: str = "application/json", extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def json(self, code: int, doc: dict, extra: dict | None = None):
        self.send(code, json.dumps(doc).encode("utf-8"), extra=extra)

    def do_GET(self):                                          # noqa: N802
        path = urllib.parse.urlsplit(self.path).path.rstrip("/")
        if path in ("/api/v1/health", "/health"):
            return self.json(200, {"ok": True, "forge": VERSION, **MODEL.status(), "poses": list(poses.POSES)})
        if path == "/api/v1/credits":
            return self.json(200, {"credits": "free", "tier": "forge"})
        if path == "/api/v1/poses":
            return self.json(200, {"poses": {k: poses.as_json(v) for k, v in poses.POSES.items()},
                                   "keypoints": list(poses.KEYPOINTS)})
        if path.startswith("/api/v1/poses/") and path.endswith(".png"):
            name = path[len("/api/v1/poses/"):-4]
            if name not in poses.POSES:
                return self.json(404, {"error": f"no pose {name!r}", "code": "not_found"})
            return self.send(200, poses.render_png(poses.POSES[name], 512), "image/png")
        if path.startswith("/api/v1/sprites/") and path.endswith("/download"):
            sprite_id = path[len("/api/v1/sprites/"):-len("/download")]
            file = os.path.join(OUT, f"{sprite_id}.png")
            if not (sprite_id.startswith("f") and "/" not in sprite_id and os.path.isfile(file)):
                return self.json(404, {"error": "no such sprite", "code": "not_found"})
            with open(file, "rb") as f:
                return self.send(200, f.read(), "image/png")
        return self.json(404, {"error": "no such path", "code": "not_found"})

    def do_POST(self):                                         # noqa: N802
        path = urllib.parse.urlsplit(self.path).path.rstrip("/")
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self.json(400, {"error": "the body is not JSON", "code": "bad_json"})
        if path == "/api/v1/generate":
            try:
                png, headers = generate(body)
            except ValueError as e:
                return self.json(400, {"error": str(e), "code": "bad_request"})
            except Exception as e:                             # noqa: BLE001  a model failure is reported, not hidden
                traceback.print_exc()
                return self.json(500, {"error": f"the model failed: {e}", "code": "pipeline"})
            return self.send(200, png, "image/png", headers)
        if path == "/api/v1/enhance-prompt":                   # kept for the app's Fill out; nothing clever
            return self.json(200, {"enhanced": str(body.get("prompt") or "")})
        return self.json(404, {"error": "no such path", "code": "not_found"})


def main(argv=None) -> int:
    global MODEL
    ap = argparse.ArgumentParser(description="Forge, the local sprite service")
    ap.add_argument("--port", type=int, default=int(os.environ.get("FORGE_PORT") or 5040))
    ap.add_argument("--host", default=os.environ.get("FORGE_HOST") or "127.0.0.1")
    ap.add_argument("--model", default=os.environ.get("FORGE_MODEL") or "auto", help="auto, fake, sdxl, sd15")
    ap.add_argument("--lora", default=os.environ.get("FORGE_LORA"), help="a LoRA repo or file; '' for none")
    a = ap.parse_args(argv)
    kind = a.model
    kwargs = {}
    if kind in ("sdxl", "sd15"):
        kwargs["family"] = kind
        kind = "diffusion"
    if a.lora is not None:
        kwargs["lora"] = a.lora
    print(f"Forge {VERSION}: loading the model ({a.model}) …", flush=True)
    MODEL = pipeline.load(kind, **kwargs)
    status = MODEL.status()
    print(f"  {status['family']} on {status['device']}" + (f", {status['vram_gb']} GB" if status["vram_gb"] else ""), flush=True)
    server = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"Forge is at http://{a.host}:{a.port}/api/v1  — point SpritesAPI's Keys → Forge at it", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
