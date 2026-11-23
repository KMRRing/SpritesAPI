"""The 3D ribbon's server half against a stub Meshy: every step, the credit guard, resume, sheets and the zip.

    python -m pytest test_meshy.py -q          (about a second; nothing leaves the machine)
"""
from __future__ import annotations

import base64
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import zipfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = tempfile.mkdtemp(prefix="spritesapi-3d-")
os.environ["APP_DATA_DIR"] = DATA
os.environ["MESHY_KEY"] = "msy_test_key_123456"
os.environ["MESHY_POLL"] = "0.01"
sys.path.insert(0, os.path.join(HERE, "app"))

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
GLB = b"glTF\x02\x00\x00\x00" + b"\x00" * 16


class Stub(http.server.BaseHTTPRequestHandler):
    tasks: dict = {}
    created: list = []
    fail_next: set = set()

    def log_message(self, *a):
        pass

    def reply(self, body, status=200, kind="application/json"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):  # noqa: N802
        assert self.headers["Authorization"] == "Bearer msy_test_key_123456"
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        kind = self.path.rsplit("/", 1)[-1]
        task_id = f"{kind}-{len(Stub.created)}"
        Stub.created.append((kind, body))
        Stub.tasks[task_id] = {"kind": kind, "polls": 0, "body": body}
        self.reply({"result": task_id})

    def do_GET(self):  # noqa: N802
        base = f"http://127.0.0.1:{self.server.server_port}"
        if self.path.endswith("/balance"):
            return self.reply({"balance": 3000, "monthly_credits": 3000, "permanent_credits": 0})
        if self.path.endswith("/animations/library"):
            return self.reply({"result": [{"action_id": 1, "name": "Idle", "rig_type": "biped"},
                                          {"action_id": 2, "name": "Walking", "rig_type": "biped"},
                                          {"action_id": 4, "name": "Attack", "rig_type": "biped"},
                                          {"action_id": 7, "name": "Hit Reaction", "rig_type": "biped"},
                                          {"action_id": 9, "name": "Dying", "rig_type": "biped"}]})
        if self.path.startswith("/files/"):
            return self.reply(PNG if self.path.endswith(".png") else GLB, kind="application/octet-stream")
        task_id = self.path.rsplit("/", 1)[-1]
        task = Stub.tasks[task_id]
        task["polls"] += 1
        if task["polls"] < 2:
            return self.reply({"status": "IN_PROGRESS", "progress": 50})
        if task["kind"] in Stub.fail_next:
            Stub.fail_next.discard(task["kind"])
            return self.reply({"status": "FAILED", "task_error": {"message": "pose estimation failed"}})
        done = {"status": "SUCCEEDED", "progress": 100}
        if task["kind"] == "text-to-image":
            done.update(image_urls=[f"{base}/files/a.png", f"{base}/files/b.png"], consumed_credits=6)
        elif task["kind"] == "multi-image-to-3d":
            done.update(model_urls={"glb": f"{base}/files/m.glb"}, thumbnail_url=f"{base}/files/t.png",
                        consumed_credits=30)
        elif task["kind"] == "rigging":
            done.update(result={"rigged_character_glb_url": f"{base}/files/r.glb"}, consumed_credits=5)
        elif task["kind"] == "animations":
            done.update(result={"animation_glb_url": f"{base}/files/a.glb"}, consumed_credits=3)
        self.reply(done)


@pytest.fixture(scope="module")
def meshy():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["MESHY_API"] = f"http://127.0.0.1:{server.server_port}/openapi/v1"
    import meshy as m
    m.API = os.environ["MESHY_API"]
    yield m
    server.shutdown()


def route(m, method, path, body=None, query=""):
    import frame
    return frame.ROUTES[(method, path)](frame.Request(method, path, query, json.dumps(body or {}).encode()))


def test_key_balance_and_bakeoff_price(meshy):
    assert route(meshy, "POST", "/api/3d/key/test")["balance"] == 3000
    answer = route(meshy, "POST", "/api/3d/bakeoff")
    assert len(answer["slugs"]) == 8
    # 3 units: 6+30+5 + 3 per anim (5, 6, 5 anims) ; 5 props: 6+30
    assert answer["estimate"]["total"] == 3 * 41 + 3 * 16 + 5 * 36


def test_run_refuses_a_stale_price_and_the_budget(meshy):
    status, body = route(meshy, "POST", "/api/3d/run", {"slugs": ["bake-rock"], "confirm_total": 1})
    assert status == 409 and body["code"] == "price_changed"
    meshy.set_budget(10)
    status, body = route(meshy, "POST", "/api/3d/run", {"slugs": ["bake-rock"], "confirm_total": 36})
    assert status == 402 and body["code"] == "budget"
    meshy.set_budget(500, reset_spent=True)


def test_a_unit_end_to_end_resumes_and_retries_a_failed_rig(meshy):
    Stub.fail_next = {"rigging"}
    meshy.run("bake-soldier")                                  # fails at the rig, keeps what it made
    item = meshy.load("bake-soldier")
    assert item["steps"]["concept"] == "done" and item["steps"]["model"] == "done"
    assert item["steps"]["rig"] == "failed" and "pose estimation" in item["error"]
    made = len(Stub.created)
    meshy.run("bake-soldier")                                  # resumes: no new concept, no new model
    kinds = [k for k, _ in Stub.created[made:]]
    assert kinds == ["rigging"] + ["animations"] * 5
    item = meshy.load("bake-soldier")
    assert all(item["steps"][s] == "done" for s in ["rig", "anim:idle", "anim:death"])
    assert item["actions"] == {"idle": 1, "walk": 2, "attack": 4, "hit": 7, "death": 9}
    assert item["spent"] == 6 + 30 + 5 + 5 * 3 and meshy.ledger()["spent"] == item["spent"]
    files = set(os.listdir(meshy.folder("bake-soldier")))
    assert {"concept_0.png", "model.glb", "rigged.glb", "anim_idle.glb", "anim_death.glb", "thumb.png"} <= files
    concept_call = next(b for k, b in Stub.created if k == "text-to-image")
    assert concept_call["generate_multi_view"] and concept_call["pose_mode"] == "a-pose"


def test_sheets_and_the_last_omen_zip(meshy):
    png = "data:image/png;base64," + base64.b64encode(PNG).decode()
    answer = route(meshy, "POST", "/api/3d/sheets", {"slug": "bake-soldier", "look": "Octopath Dusk",
                                                     "sheets": {"s_idle": png, "ne_attack": png, "../evil": png}})
    assert sorted(answer["written"]) == ["ne_attack", "s_idle"]
    raw = route(meshy, "GET", "/api/3d/omen.zip", query="slug=bake-soldier&look=Octopath Dusk")
    names = set(zipfile.ZipFile(io.BytesIO(raw.body)).namelist())
    assert names == {"sprite_assets/BakeSoldier/s_idle.png", "sprite_assets/BakeSoldier/front_idle.png",
                     "sprite_assets/BakeSoldier/ne_attack.png"}


def test_one_locked_look(meshy):
    route(meshy, "POST", "/api/3d/look", {"look": {"name": "Woodcut", "px": 64, "locked": True}})
    route(meshy, "POST", "/api/3d/look", {"look": {"name": "Ash", "px": 48, "locked": True}})
    locked = [l["name"] for l in meshy.looks() if l.get("locked")]
    assert locked == ["Ash"]


def test_files_cannot_escape_the_folder(meshy):
    status, _ = route(meshy, "GET", "/api/3d/file", query="slug=bake-soldier&name=../../.meshy-key")
    assert status == 404


def test_the_headless_runner_prices_refuses_and_runs(meshy, capsys):
    import meshy_cli
    meshy.set_budget(500, reset_spent=True)
    assert meshy_cli.main(["bake-brazier", "--budget", "10"]) == 1          # 36 > 10: refused, nothing made
    assert not meshy.load("bake-brazier")["tasks"]
    assert meshy_cli.main(["bake-brazier", "--budget", "100"]) == 0
    assert meshy.load("bake-brazier")["steps"] == {"concept": "done", "model": "done"}
    assert "price: 36 credits" in capsys.readouterr().out
