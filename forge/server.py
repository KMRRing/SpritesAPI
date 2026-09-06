"""Forge — SpritesAPI's own sprite service. Standard-library HTTP, the model behind one module.

    GET  /api/v1/health                 what is loaded, on what
    GET  /api/v1/credits                {"credits": "free", "tier": "forge"}  (so the app's key test passes)
    GET  /api/v1/poses                  the pose templates, as keypoints
    GET  /api/v1/poses/<name>.png       one template drawn, to look at
    POST /api/v1/generate               a sprite: PNG bytes back, ids and the seed in headers
    POST /api/v1/sheet                  two to four poses of one character drawn together; JSON of cells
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
import queue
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

VERSION = "0.4.0"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.environ.get("FORGE_OUT") or os.path.join(HERE, "forge-out")
LOG_FILE = os.environ.get("FORGE_LOG") or os.path.join(HERE, "forge.log")
MODEL = None
LOCK = threading.Lock()                                        # one generation at a time on one GPU
RETRY = [60, 120, 300, 600, 900]                                # seconds between load attempts, then every 15 min
if os.environ.get("FORGE_RETRY"):                              # the tests wait seconds, not minutes
    RETRY = [int(os.environ["FORGE_RETRY"])]
#: Windows keeps ranges of ports for Hyper-V and WSL and refuses a bind inside them (WinError 10013), and
#: 5040 has been seen inside one. These are spread across the space so one of them is outside any range.
PORTS = [5040, 5041, 5047, 5140, 5540, 6040, 6540, 7040, 7540, 8040, 8540, 9040, 9540, 10040]
ADDRESS_FILE = os.environ.get("FORGE_ADDRESS") or os.path.join(HERE, "forge-address.txt")


def log(text: str) -> None:
    """The console scrolls away; the file stays. Both get every line."""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {text}"
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


class Loader:
    """Loads the model in the background and keeps trying. The server answers from the first second:
    /health says what stage it is at, and /generate says 'still loading' rather than nothing."""

    def __init__(self, kind: str, kwargs: dict):
        self.kind, self.kwargs = kind, kwargs
        self.status, self.stage, self.error, self.attempts = "loading", "starting", "", 0
        self.model = None
        self.selftest = {}
        threading.Thread(target=self.run, daemon=True).start()

    def run(self) -> None:
        while self.model is None:
            self.attempts += 1
            self.status, self.stage, self.error = "loading", f"attempt {self.attempts}", ""
            if self.attempts > 1:
                self.reload_code()                             # a fix dropped into the folder counts on the next try
            try:
                log(f"loading the model ({self.kind}) — attempt {self.attempts}")
                self.model = pipeline.load(self.kind, log=self.step, **self.kwargs)
            except Exception as e:                             # noqa: BLE001
                self.error = f"{type(e).__name__}: {e}"
                wait = RETRY[min(self.attempts - 1, len(RETRY) - 1)]
                self.status, self.stage = "retrying", f"failed: {self.error} — next try in {wait // 60} min"
                log(f"  load failed: {self.error}")
                log("".join(traceback.format_exception(e)).rstrip())
                time.sleep(wait)
        status = self.model.status()
        log(f"  {status['family']} on {status['device']}" + (f", {status['vram_gb']} GB" if status.get("vram_gb") else "")
            + (f" — features {status['features']}" if status.get("features") else ""))
        self.status, self.stage = "testing", "loaded; drawing one sprite to prove the path"
        self.self_test()
        self.status, self.stage = "ready", "loaded and self-tested"

    def reload_code(self) -> None:
        """Re-read pipeline.py, cleanup.py and poses.py from disk. When a load keeps failing on a line of
        code, the fix is a file copied over the old one — and this makes the next attempt use it, without
        anyone restarting anything. A file that will not import is logged and the old one kept."""
        import importlib
        for module in (pipeline, cleanup, poses):
            try:
                importlib.reload(module)
            except Exception as e:                             # noqa: BLE001
                log(f"  {module.__name__}.py did not reload ({type(e).__name__}: {e}); keeping the loaded one")

    def step(self, text: str) -> None:
        self.stage = text
        log("  " + text)

    def self_test(self) -> None:
        """One small sprite, unprompted, so the log holds proof the whole path works — or the exact error —
        by the time anyone looks."""
        started = time.time()
        try:
            png, headers = generate({"prompt": "a knight in dented plate armour", "pose": "front_idle", "height": 64,
                                     "max_colours": 16, "seed": 1, "steps": 12})
            with open(os.path.join(OUT, "selftest-front_idle.png"), "wb") as f:
                f.write(png)
            self.selftest = {"ok": True, "size": headers["X-Forge-Size"], "seconds": round(time.time() - started, 1),
                             "file": os.path.join(OUT, "selftest-front_idle.png")}
            log(f"self-test: OK, {headers['X-Forge-Size']} in {self.selftest['seconds']}s → {self.selftest['file']}")
        except Exception as e:                                 # noqa: BLE001
            self.selftest = {"ok": False, "error": f"{type(e).__name__}: {e}", "seconds": round(time.time() - started, 1)}
            log(f"self-test: FAILED after {self.selftest['seconds']}s: {self.selftest['error']}")
            log("".join(traceback.format_exception(e)).rstrip())

    def health(self) -> dict:
        base = {"ok": self.status == "ready", "forge": VERSION, "status": self.status, "stage": self.stage,
                "error": self.error, "attempts": self.attempts, "selftest": self.selftest, "poses": list(poses.POSES),
                "log": LOG_FILE}
        if self.model is not None:
            base.update(self.model.status())
        else:
            base.update(device="?", family=self.kind, models=[], vram_gb=0)
        return base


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


class Busy(Exception):
    pass


_stamps: dict = {}


def refresh_code() -> None:
    """cleanup.py and poses.py are re-read when they change on disk, so tuning the key, the palette or a
    skeleton takes effect on the next request — the model stays loaded, nothing restarts."""
    import importlib
    for module in (cleanup, poses):
        path = module.__file__
        try:
            stamp = os.stat(path).st_mtime
        except OSError:
            continue
        if _stamps.get(path) is None:
            _stamps[path] = stamp
        elif stamp != _stamps[path]:
            try:
                importlib.reload(module)
                _stamps[path] = stamp
                log(f"  {os.path.basename(path)} changed on disk: reloaded")
            except Exception as e:                             # noqa: BLE001
                log(f"  {os.path.basename(path)} changed but did not reload ({type(e).__name__}: {e})")


def generate(body: dict, progress=None) -> tuple:
    """(png bytes, headers dict) or raises ValueError with the reason."""
    refresh_code()
    prompt = " ".join(str(body.get("prompt") or "").split())
    if not prompt:
        raise ValueError("a prompt is needed")
    pose = body.get("pose") or "front_idle"
    template = poses.from_json(pose) if isinstance(pose, dict) else poses.pose_for(str(pose))
    if template is None:
        raise ValueError(f"no pose called {pose!r}; one of {', '.join(poses.POSES)}")
    if MODEL.model is None:
        raise Busy(f"Forge is still loading ({MODEL.stage})")
    model = MODEL.model
    pose_size = 768 if getattr(model, "size", 1024) >= 1024 else 512    # 128px sprites do not need a 1024 canvas
    pose_rows = poses.render(template, pose_size, real(body.get("pose_scale"), 0.4, 1.0, 0.92))
    reference = None
    if body.get("reference_image_b64"):
        text = str(body["reference_image_b64"])
        reference = base64.b64decode(text.split(",", 1)[1] if text.startswith("data:") else text)
        if reference[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("reference_image_b64 is not a PNG")
    seed = whole(body.get("seed"), 0, 2 ** 31 - 1, random.randrange(2 ** 31))
    first, second = pipeline.prompts_for(prompt, str(body.get("style_notes") or ""), 1,
                                         getattr(model, "tokenizer", None))
    with LOCK:
        rows, w, h = model.generate(first, pose_rows, pose_size, reference, seed, prompt_2=second, progress=progress,
                                    steps=whole(body.get("steps"), 4, 80, 24),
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


def sheet(body: dict, progress=None) -> dict:
    """Two to four poses of one character drawn together in one image, split into cells, each cleaned as a
    sprite. Drawn together, the figures share their details: the model invents the character once."""
    refresh_code()
    prompt = " ".join(str(body.get("prompt") or "").split())
    if not prompt:
        raise ValueError("a prompt is needed")
    names = [str(n) for n in (body.get("poses") or [])][:4]
    if len(names) < 2:
        raise ValueError("a sheet needs two to four poses")
    for n in names:
        if n not in poses.POSES and poses.pose_for(n) is None:
            raise ValueError(f"no pose called {n!r}; one of {', '.join(poses.POSES)}")
    if MODEL.model is None:
        raise Busy(f"Forge is still loading ({MODEL.stage})")
    model = MODEL.model
    canvas = 896 if getattr(model, "size", 1024) >= 1024 else 512     # 448px cells: 3.5x the sprite, and faster
    pose_rows, pw, ph, cells = poses.render_sheet(names, canvas, real(body.get("pose_scale"), 0.4, 1.0, 0.82))
    reference = None
    if body.get("reference_image_b64"):
        text = str(body["reference_image_b64"])
        reference = base64.b64decode(text.split(",", 1)[1] if text.startswith("data:") else text)
        if reference[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("reference_image_b64 is not a PNG")
    seed = whole(body.get("seed"), 0, 2 ** 31 - 1, random.randrange(2 ** 31))
    first, second = pipeline.prompts_for(prompt, str(body.get("style_notes") or ""), len(names),
                                         getattr(model, "tokenizer", None))
    with LOCK:
        rows, w, h = model.generate(first, pose_rows, canvas, reference, seed, width=pw, height=ph, prompt_2=second,
                                    progress=progress,
                                    steps=whole(body.get("steps"), 4, 80, 24),
                                    guidance=real(body.get("guidance"), 1.0, 15.0, 6.5),
                                    control=real(body.get("control"), 0.0, 1.5, 0.8),
                                    reference_strength=real(body.get("reference_strength"), 0.0, 1.0, 0.6))
    sheet_id = new_id().replace("f", "s", 1)
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, f"{sheet_id}.png"), "wb") as f:
        f.write(png_encode(w, h, rows))
    sx, sy = w / pw, h / ph                                    # the model may have drawn at another size
    out = []
    for name, (cx, cy, cw, ch) in zip(names, cells):
        x0, y0 = int(cx * sx), int(cy * sy)
        x1, y1 = int((cx + cw) * sx), int((cy + ch) * sy)
        cell = [bytearray(row[4 * x0:4 * x1]) for row in rows[y0:y1]]
        touched = any(row[3] and row[-1] for row in cell)      # opaque on both edges: it crossed the line
        made, mw, mh, palette = cleanup.sprite_from(cell, x1 - x0, y1 - y0,
                                                    height=whole(body.get("height"), 16, 512, 128),
                                                    max_colours=whole(body.get("max_colours"), 2, 64, 24),
                                                    outline_thickness=whole(body.get("outline_thickness"), 0, 3, 1))
        if made is None:
            out.append({"pose": name, "error": f"nothing drawn in that cell ({palette})"})
            continue
        png = png_encode(mw, mh, made)
        sprite_id = new_id()
        with open(os.path.join(OUT, f"{sprite_id}.png"), "wb") as f:
            f.write(png)
        out.append({"pose": name, "id": sprite_id, "width": mw, "height": mh, "colours": len(palette),
                    "image_b64": base64.b64encode(png).decode("ascii"),
                    **({"touched_edge": True} if touched else {})})
    return {"id": sheet_id, "seed": seed, "cells": out, "canvas": [w, h]}


# --------------------------------------------------------------------------------- jobs: answer now, draw later
JOBS: dict = {}
QUEUE: "queue.Queue" = queue.Queue()
JOBS_LOCK = threading.Lock()


def submit(kind: str, body: dict) -> dict:
    job = {"id": new_id().replace("f", "j", 1), "kind": kind, "status": "queued", "step": 0, "steps": 0,
           "started": 0.0, "seconds": 0.0, "eta": None, "error": "", "code": ""}
    with JOBS_LOCK:
        JOBS[job["id"]] = {**job, "body": body}
        stale = sorted((j for j in JOBS.values() if j["status"] in ("done", "failed")), key=lambda j: j["started"])
        for old in stale[:-50]:                                # keep the last fifty finished ones
            JOBS.pop(old["id"], None)
    QUEUE.put(job["id"])
    return job


def job_view(job_id: str) -> dict | None:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if job is None:
            return None
        view = {k: v for k, v in job.items() if k not in ("body", "result")}
        if job["status"] == "running" and job["step"] and job["steps"]:
            elapsed = time.time() - job["started"]
            view["seconds"] = round(elapsed, 1)
            view["eta"] = round(elapsed / job["step"] * (job["steps"] - job["step"]), 1)
        if job["status"] == "done":
            view["result"] = job["result"]
        return view


def worker() -> None:
    """One job at a time, in order — a GPU is one card. Progress is written where /jobs/<id> reads it."""
    while True:
        job_id = QUEUE.get()
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job is None:
                continue
            job.update(status="running", started=time.time())

        def progress(step, steps, job_id=job_id):
            with JOBS_LOCK:
                if job_id in JOBS:
                    JOBS[job_id].update(step=step, steps=steps)

        try:
            if job["kind"] == "sheet":
                result = sheet(job["body"], progress)
            else:
                png, headers = generate(job["body"], progress)
                result = {"png_b64": base64.b64encode(png).decode("ascii"), "headers": headers}
            with JOBS_LOCK:
                JOBS[job_id].update(status="done", result=result, seconds=round(time.time() - job["started"], 1))
        except Busy as e:
            with JOBS_LOCK:
                JOBS[job_id].update(status="failed", error=str(e), code="loading")
        except ValueError as e:
            with JOBS_LOCK:
                JOBS[job_id].update(status="failed", error=str(e), code="bad_request")
        except Exception as e:                                 # noqa: BLE001
            log(f"job {job_id} failed: {type(e).__name__}: {e}")
            log("".join(traceback.format_exception(e)).rstrip())
            with JOBS_LOCK:
                JOBS[job_id].update(status="failed", error=f"the model failed: {type(e).__name__}: {e}", code="pipeline")


threading.Thread(target=worker, daemon=True).start()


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
            return self.json(200, MODEL.health())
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
        if path.startswith("/api/v1/jobs/"):
            view = job_view(path[len("/api/v1/jobs/"):])
            if view is None:
                return self.json(404, {"error": "no such job", "code": "not_found"})
            return self.json(200, view)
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
        if path in ("/api/v1/generate", "/api/v1/sheet") and body.get("wait") is False:
            if MODEL.model is None:
                return self.json(503, {"error": f"Forge is still loading ({MODEL.stage})", "code": "loading"})
            return self.json(202, submit("sheet" if path.endswith("/sheet") else "generate", body))
        if path == "/api/v1/generate":
            try:
                png, headers = generate(body)
            except Busy as e:
                return self.json(503, {"error": str(e), "code": "loading"})
            except ValueError as e:
                return self.json(400, {"error": str(e), "code": "bad_request"})
            except Exception as e:                             # noqa: BLE001  a model failure is reported, not hidden
                log(f"generate failed: {type(e).__name__}: {e}")
                log("".join(traceback.format_exception(e)).rstrip())
                return self.json(500, {"error": f"the model failed: {type(e).__name__}: {e}", "code": "pipeline"})
            return self.send(200, png, "image/png", headers)
        if path == "/api/v1/sheet":
            try:
                return self.json(200, sheet(body))
            except Busy as e:
                return self.json(503, {"error": str(e), "code": "loading"})
            except ValueError as e:
                return self.json(400, {"error": str(e), "code": "bad_request"})
            except Exception as e:                             # noqa: BLE001
                log(f"sheet failed: {type(e).__name__}: {e}")
                log("".join(traceback.format_exception(e)).rstrip())
                return self.json(500, {"error": f"the model failed: {type(e).__name__}: {e}", "code": "pipeline"})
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
    os.makedirs(OUT, exist_ok=True)
    log(f"Forge {VERSION} starting; log at {LOG_FILE}")
    server, port = None, a.port
    for port in [a.port] + [p for p in PORTS if p != a.port]:
        try:
            server = ThreadingHTTPServer((a.host, port), Handler)
            break
        except OSError as e:
            log(f"  port {port} refused ({e}); trying another")
    if server is None:
        log("no port would bind; run Start-Forge with --port <number> and tell SpritesAPI that address")
        return 1
    url = f"http://{a.host}:{port}/api/v1"
    with open(ADDRESS_FILE, "w", encoding="utf-8") as f:
        f.write(url + "\n")
    log(f"Forge is at {url} — SpritesAPI finds it by itself on this machine; elsewhere, put that under Keys → Forge. "
        f"The model loads in the background; /health says how far it is.")
    MODEL = Loader(kind, kwargs)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
