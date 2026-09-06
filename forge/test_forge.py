"""Forge without a GPU: the poses draw, the cleanup turns a green picture into a sprite, the server
answers as the app expects — all against the fake model.    python -m pytest forge/test_forge.py -q"""
from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cleanup  # noqa: E402
import pipeline  # noqa: E402
import poses  # noqa: E402
from pngio import png_decode, png_encode  # noqa: E402


# --------------------------------------------------------------------------------- poses
def test_the_poses_are_the_game_sheets_and_back_views_have_no_face():
    assert list(poses.POSES) == ["front_idle", "front_attack", "front_attack_diag", "front_death",
                                 "back_idle", "back_attack", "back_attack_diag", "back_death"]
    diag = poses.POSES["front_attack_diag"]
    assert diag["r_ear"] is None and diag["nose"][0] > 0.5, "three-quarter view: the far ear hidden, the nose toward the turn"
    assert poses.POSES["back_attack_diag"]["l_wrist"] is not None and poses.POSES["back_attack_diag"]["nose"] is None
    assert poses.POSES["back_attack_diag"]["r_wrist"][0] > 0.8, "turned away, still lunging toward the viewer's right"
    assert poses.pose_for("front_attack_side") is poses.POSES["front_attack_diag"]
    back = poses.POSES["back_idle"]
    assert all(back[k] is None for k in poses.FACE), "no face from behind"
    front = poses.POSES["front_idle"]
    assert back["l_wrist"][0] == round(1 - front["r_wrist"][0], 3), "sides swap when the body turns"
    assert poses.pose_for("front_swing") is poses.POSES["front_attack"], "a name maps by its words"
    assert poses.pose_for("back_death_2") is poses.POSES["back_death"]
    assert poses.pose_for("nonsense") is None, "a name that says nothing maps to nothing"
    assert poses.pose_for("idle") is poses.POSES["front_idle"] and poses.pose_for("back") is poses.POSES["back_idle"]


def test_a_rendered_pose_is_a_coloured_skeleton_on_black():
    rows = poses.render(poses.POSES["front_idle"], 128)
    lit = [(x, y) for y, row in enumerate(rows) for x in range(128) if row[4 * x] or row[4 * x + 1] or row[4 * x + 2]]
    assert 300 < len(lit) < 6000, f"a skeleton, not a blob: {len(lit)} lit pixels"
    xs, ys = [p[0] for p in lit], [p[1] for p in lit]
    assert min(ys) < 30 and max(ys) > 110, "head near the top, feet near the bottom"
    assert 30 < min(xs) and max(xs) < 100, "and inside the frame"
    colours = {tuple(rows[y][4 * x:4 * x + 3]) for x, y in lit}
    assert len(colours) >= 10, "OpenPose's per-limb colours, not one"
    png = poses.render_png(poses.POSES["back_attack"], 64)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and png_decode(png)[:2] == (64, 64)


def test_a_client_pose_is_checked_keypoint_by_keypoint():
    got = poses.from_json({"neck": [0.5, 0.2], "nose": [2, 2], "r_wrist": "no", "l_wrist": [0.1, 0.9]})
    assert got["neck"] == (0.5, 0.2) and got["nose"] is None and got["r_wrist"] is None and got["l_wrist"] == (0.1, 0.9)


# --------------------------------------------------------------------------------- cleanup
def green_picture(size: int = 64, figure=(120, 40, 200)) -> list:
    rows = [bytearray((*cleanup.KEY, 255) * size) for _ in range(size)]
    for y in range(20, 60):
        for x in range(24, 40):
            rows[y][4 * x:4 * x + 4] = (*figure, 255)
    rows[30][4 * 41:4 * 41 + 4] = (30, 250, 30, 255)            # a nearly-green pixel on the edge
    return rows


def test_the_cleanup_turns_a_green_picture_into_a_small_outlined_sprite():
    rows, w, h, palette = cleanup.sprite_from(green_picture(), 64, 64, height=16, max_colours=4, outline_thickness=1)
    assert (w, h) == (8, 16), f"16 tall on the outline's canvas, width from the figure: {w}x{h}"
    assert 1 <= len(palette) <= 4
    opaque = sum(1 for row in rows for i in range(3, 4 * w, 4) if row[i])
    assert opaque == w * h - 4, "figure plus a 4-connected outline: everything but the four corners"
    edge = tuple(rows[0][4:7])
    assert edge == (20, 16, 24), "the outline colour along the top edge (the corners stay clear)"
    inside = tuple(rows[8][4 * 4:4 * 4 + 3])
    assert inside in palette and abs(inside[0] - 120) < 40, "the figure's colour, palette-snapped"


def test_nothing_but_green_is_reported_not_crashed():
    rows = [bytearray((*cleanup.KEY, 255) * 8) for _ in range(8)]
    out, w, h, why = cleanup.sprite_from(rows, 8, 8)
    assert out is None and "background" in why


def test_median_cut_finds_the_obvious_palette():
    colours = [(250, 10, 10)] * 50 + [(10, 10, 250)] * 50 + [(10, 250, 10)] * 50
    got = sorted(cleanup.refine(colours, cleanup.median_cut(list(colours), 3)))
    assert got == [(10, 10, 250), (10, 250, 10), (250, 10, 10)], "median cut alone splits at counts; refined, it is exact"
    assert len(cleanup.median_cut(list(colours), 64)) == 3, "never more colours than there are"


# --------------------------------------------------------------------------------- the server, fake model
def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture()
def forge(tmp_path):
    port = free_port()
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py"), "--port", str(port), "--model", "fake"],
                            env={**os.environ, "FORGE_OUT": str(tmp_path / "out"), "FORGE_LOG": str(tmp_path / "forge.log"),
                                 "FORGE_ADDRESS": str(tmp_path / "forge-address.txt")},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}/api/v1"
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"{base}/health", timeout=1) as r:
                if json.load(r).get("status") == "ready":
                    break
        except Exception:                                      # noqa: BLE001
            pass
        time.sleep(0.25)
    else:
        proc.terminate()
        raise AssertionError("Forge never became ready")
    yield base
    proc.terminate()


def call(url: str, body: dict | None = None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return r.status, dict(r.headers), (json.loads(raw) if r.headers.get_content_type() == "application/json" else raw)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), json.loads(e.read() or b"{}")


def test_the_service_answers_the_way_the_app_expects(forge):
    status, _, health = call(f"{forge}/health")
    assert status == 200 and health["ok"] and health["family"] == "fake" and "front_idle" in health["poses"]
    assert health["status"] == "ready" and health["selftest"]["ok"] is True, "it drew one sprite by itself"
    assert os.path.isfile(health["selftest"]["file"]) and os.path.isfile(health["log"])
    assert call(f"{forge}/credits")[2] == {"credits": "free", "tier": "forge"}
    assert set(call(f"{forge}/poses")[2]["poses"]) == set(poses.POSES)
    assert call(f"{forge}/poses/back_idle.png")[2][:8] == b"\x89PNG\r\n\x1a\n"
    assert call(f"{forge}/poses/nope.png")[0] == 404

    status, headers, png = call(f"{forge}/generate", {"prompt": "a knight", "pose": "front_attack", "height": 32,
                                                       "max_colours": 8, "seed": 7})
    assert status == 200 and png[:8] == b"\x89PNG\r\n\x1a\n", png[:80]
    w, h, rows = png_decode(png)
    assert h == 32 and 8 <= w <= 40, f"{w}x{h}"
    assert headers["X-Forge-Seed"] == "7" and headers["X-Forge-Sprite-Id"].startswith("f")
    assert headers["X-SpriteLab-Sprite-Id"] == headers["X-Forge-Sprite-Id"], "the app reads SpriteLab's header"
    again = call(f"{forge}/generate", {"prompt": "a knight", "pose": "front_attack", "height": 32, "max_colours": 8, "seed": 7})[2]
    assert again == png, "the same seed draws the same picture"

    status, _, back = call(f"{forge}/sprites/{headers['X-Forge-Sprite-Id']}/download")
    assert status == 200 and back == png

    status, _, body = call(f"{forge}/generate", {"prompt": "", "pose": "front_idle"})
    assert status == 400 and body["code"] == "bad_request"
    assert call(f"{forge}/generate", {"prompt": "x", "pose": "cartwheel"})[0] == 400


def test_a_reference_image_carries_the_character_across_poses(forge):
    _, _, first = call(f"{forge}/generate", {"prompt": "a red knight", "pose": "front_idle", "height": 24, "seed": 1})
    _, _, second = call(f"{forge}/generate", {"prompt": "a red knight", "pose": "back_attack", "height": 24, "seed": 99,
                                              "reference_image_b64": base64.b64encode(first).decode()})
    def dominant(png):
        w, h, rows = png_decode(png)
        counts = {}
        for row in rows:
            for i in range(0, 4 * w, 4):
                c = tuple(row[i:i + 3])
                if row[i + 3] and c != (20, 16, 24):
                    counts[c] = counts.get(c, 0) + 1
        return max(counts, key=counts.get)
    close = lambda a, b: sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5
    _, _, unreferenced = call(f"{forge}/generate", {"prompt": "a red knight", "pose": "back_attack", "height": 24, "seed": 99})
    assert close(dominant(second), dominant(first)) < close(dominant(unreferenced), dominant(first)), \
        "with a reference the fake keeps its colour, as the IP-Adapter keeps the character; without one, a new reading"


def test_the_prompt_asks_for_a_keyable_background():
    first, second = pipeline.prompts_for("a knight", "thick outline")
    assert first.startswith("pixel art sprite of one character") and "magenta" in first and first.endswith("a knight")
    assert "thick outline" in second and "magenta" in second


def test_the_key_is_whatever_colour_the_model_actually_painted():
    """The first real self-test: bright green was asked for, a muted grey-green came back, and a fixed key
    missed it. The border says what the background is; the figure survives, pockets and halo do not."""
    def picture(bg, size=96):
        rows = [bytearray((*bg, 255) * size) for _ in range(size)]
        for y in range(20, 90):
            for x in range(36, 60):
                rows[y][4 * x:4 * x + 4] = (150, 150, 150, 255)          # grey armour
        for y in range(40, 50):
            for x in range(44, 52):
                rows[y][4 * x:4 * x + 4] = (*bg, 255)                    # a pocket of background inside the figure
        for y in range(60, 70):
            for x in range(40, 46):
                rows[y][4 * x:4 * x + 4] = (150, 200, 160, 255)          # a greenish highlight on the figure
        return rows
    for bg in ((115, 141, 125), (0, 255, 0), (255, 0, 255), (40, 40, 40)):
        rows = picture(bg)
        used = cleanup.chroma_key(rows, 96, 96)
        assert max(abs(a - b) for a, b in zip(used, bg)) <= 8, f"keyed on {used} for {bg}"
        assert rows[45][4 * 48 + 3] == 0, "the enclosed pocket is cleared"
        assert rows[65][4 * 42 + 3], "a greenish highlight on the figure stays"
        assert rows[30][4 * 48 + 3], "the armour stays"
        assert rows[5][4 * 5 + 3] == 0, "the background is gone"
    out, w, h, why = cleanup.sprite_from(picture((115, 141, 125)), 96, 96, height=16)
    assert out is not None and h == 16, why



# --------------------------------------------------------------------------------- the installer's reasoning
def test_the_installer_knows_which_pythons_torch_supports_and_what_a_proxy_looks_like():
    import doctor
    assert doctor.python_ok((3, 12)) == "" and doctor.python_ok((3, 10)) == ""
    assert "3.14" in doctor.python_ok((3, 14)) and "3.12" in doctor.python_ok((3, 14))
    assert "3.9" in doctor.python_ok((3, 9))
    reachable, trust, _ = doctor.probe("https://127.0.0.1:9/whl/torch/", timeout=2)
    assert (reachable, trust) == (False, False), "a dead address is not a proxy"



def test_a_model_that_will_not_load_leaves_the_server_up_and_honest(tmp_path):
    """The failsafe for a night nobody is watching: the server answers, says what failed, keeps trying."""
    port = free_port()
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py"), "--port", str(port), "--model", "sdxl"],
                            env={**os.environ, "FORGE_OUT": str(tmp_path / "out"), "FORGE_LOG": str(tmp_path / "forge.log"),
                                 "HF_HUB_OFFLINE": "1"},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}/api/v1"
    try:
        health = None
        for _ in range(120):
            try:
                with urllib.request.urlopen(f"{base}/health", timeout=1) as r:
                    health = json.load(r)
                if health["status"] == "retrying":
                    break
            except Exception:                                  # noqa: BLE001
                pass
            time.sleep(0.25)
        assert health and health["status"] == "retrying" and health["ok"] is False, health
        assert health["error"] and "next try" in health["stage"], health
        status, _, body = call(f"{base}/generate", {"prompt": "a knight"})
        assert status == 503 and body["code"] == "loading", body
        assert "load failed" in (tmp_path / "forge.log").read_text(encoding="utf-8")
    finally:
        proc.terminate()



def test_a_refused_port_is_stepped_past(tmp_path):
    """A socket already holds the wanted port; Forge takes the next of its own and says which."""
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    wanted = blocker.getsockname()[1]
    address = tmp_path / "forge-address.txt"
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "server.py"), "--port", str(wanted), "--model", "fake"],
                            env={**os.environ, "FORGE_OUT": str(tmp_path / "out"), "FORGE_LOG": str(tmp_path / "forge.log"),
                                 "FORGE_ADDRESS": str(address)},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        url = ""
        for _ in range(80):
            if address.is_file():
                url = address.read_text(encoding="utf-8").strip()
                break
            time.sleep(0.25)
        assert url.startswith("http://127.0.0.1:") and not url.endswith(f":{wanted}/api/v1"), url
        assert call(f"{url}/credits")[0] == 200
        assert f"port {wanted} refused" in (tmp_path / "forge.log").read_text(encoding="utf-8")
    finally:
        proc.terminate()
        blocker.close()


def test_a_sheet_draws_the_poses_together_and_splits_them(forge):
    """His three constraints — a back that does not contradict the front, attacks consistent with their
    idles — are what drawing the four together buys: one image, one character, four cells."""
    status, _, made = call(f"{forge}/sheet", {"prompt": "a red knight", "height": 32, "seed": 3,
                                              "poses": ["front_idle", "front_attack", "back_idle", "back_attack"]})
    assert status == 200, made
    assert made["id"].startswith("s") and made["seed"] == 3 and made["canvas"] == [256, 256]
    assert [c["pose"] for c in made["cells"]] == ["front_idle", "front_attack", "back_idle", "back_attack"]
    for cell in made["cells"]:
        assert "id" in cell, cell
        png = base64.b64decode(cell["image_b64"])
        w, h, rows = png_decode(png)
        assert h == 32 and 8 <= w <= 40 and png[:8] == b"\x89PNG\r\n\x1a\n"
    assert len({c["id"] for c in made["cells"]}) == 4
    two = call(f"{forge}/sheet", {"prompt": "a red knight", "height": 24, "poses": ["front_idle", "back_idle"]})[2]
    assert two["canvas"] == [256, 128] and len(two["cells"]) == 2, "two side by side on a wide canvas"
    three = call(f"{forge}/sheet", {"prompt": "a red knight", "height": 24,
                                    "poses": ["front_idle", "front_attack", "front_attack_diag"]})[2]
    w, h = three["canvas"]
    assert abs(w - 3 * h) <= 3 and [c["pose"] for c in three["cells"]][2] == "front_attack_diag", "three in a row"
    assert call(f"{forge}/sheet", {"prompt": "x", "poses": ["front_idle"]})[0] == 400
    assert call(f"{forge}/sheet", {"prompt": "x", "poses": ["front_idle", "cartwheel"]})[0] == 400


def test_a_fix_copied_over_a_failing_file_is_picked_up_on_the_next_attempt(tmp_path):
    """The failure on his box was one line of code; the answer is a file copied over the old one. The
    loader re-reads the code between attempts, so that copy is enough — no restart."""
    import shutil
    folder = tmp_path / "forge"
    shutil.copytree(HERE, folder, ignore=shutil.ignore_patterns("__pycache__", "forge-out", "*.log", ".venv"))
    good = (folder / "pipeline.py").read_text(encoding="utf-8")
    broken = good.replace("class Fake:", "class Fake:\n    def __init__(self, *_, **__):\n        raise RuntimeError('a bug in the code')\n\nclass _Unused:", 1)
    (folder / "pipeline.py").write_text(broken, encoding="utf-8")
    port = free_port()
    proc = subprocess.Popen([sys.executable, str(folder / "server.py"), "--port", str(port), "--model", "fake"],
                            env={**os.environ, "FORGE_OUT": str(tmp_path / "out"), "FORGE_LOG": str(tmp_path / "forge.log"),
                                 "FORGE_ADDRESS": str(tmp_path / "addr"), "FORGE_RETRY": "2"},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    base = f"http://127.0.0.1:{port}/api/v1"
    try:
        for _ in range(80):
            try:
                with urllib.request.urlopen(f"{base}/health", timeout=1) as r:
                    if json.load(r)["status"] == "retrying":
                        break
            except Exception:                                  # noqa: BLE001
                pass
            time.sleep(0.25)
        else:
            raise AssertionError("never saw it retrying")
        (folder / "pipeline.py").write_text(good, encoding="utf-8")          # the fix, copied over
        for _ in range(200):
            with urllib.request.urlopen(f"{base}/health", timeout=1) as r:
                health = json.load(r)
            if health["status"] == "ready":
                break
            time.sleep(0.25)
        assert health["status"] == "ready" and health["attempts"] >= 2, health
        assert "a bug in the code" in (tmp_path / "forge.log").read_text(encoding="utf-8")
    finally:
        proc.terminate()


def test_long_descriptions_are_split_so_every_word_reaches_an_encoder():
    """CLIP reads 77 tokens and drops the rest — Krieg's run had its background and sheet instructions cut
    off entirely. Now the structure leads, the description is cut at a sentence, and the second encoder
    gets the remainder with the style line."""
    class Tok:                                                 # a tokenizer that counts words, for a deterministic test
        def __call__(self, text, add_special_tokens=False):
            class R: pass
            r = R(); r.input_ids = text.replace(",", " ,").split()
            return r
    desc = ". ".join(f"sentence {i} with seven words in it here" for i in range(12)) + "."
    first, second = pipeline.prompts_for(desc, "thick outline, flat shading", 3, Tok())
    assert first.startswith("pixel art character sheet, the same single character drawn 3 times")
    assert "magenta" in first and "magenta" in second
    assert len(Tok()(first).input_ids) <= 77 and len(Tok()(second).input_ids) <= 77
    assert "sentence 0" in first and "sentence 11" not in first, "cut at a sentence, not mid-way"
    n_first = max(int(w) for w in first.replace(",", " ").split() if w.isdigit())
    assert f"sentence {n_first + 1}" in second, "the second encoder carries on where the first stopped"
    assert "thick outline" in second, "and gets the style line"
    one, _ = pipeline.prompts_for("a knight", "", 1, Tok())
    assert one.startswith("pixel art sprite of one character")


def test_a_job_answers_at_once_and_is_polled_to_its_result(forge):
    """SpritesAPI gave up after ten minutes while Forge was still drawing, and the picture was lost. Now a
    request with wait:false gets a job back in milliseconds; the job says how far it is and hands over
    the result when done."""
    status, _, job = call(f"{forge}/sheet", {"prompt": "a red knight", "height": 24, "seed": 5, "wait": False,
                                             "poses": ["front_idle", "back_idle"]})
    assert status == 202 and job["status"] in ("queued", "running") and job["id"].startswith("j"), job
    for _ in range(200):
        status, _, view = call(f"{forge}/jobs/{job['id']}")
        if view["status"] == "done":
            break
        time.sleep(0.1)
    assert view["status"] == "done" and view["seconds"] >= 0, view
    assert [c["pose"] for c in view["result"]["cells"]] == ["front_idle", "back_idle"]
    assert "body" not in view, "the request body is not echoed back"

    status, _, job = call(f"{forge}/generate", {"prompt": "a goblin", "height": 24, "wait": False})
    assert status == 202
    for _ in range(200):
        view = call(f"{forge}/jobs/{job['id']}")[2]
        if view["status"] == "done":
            break
        time.sleep(0.1)
    png = base64.b64decode(view["result"]["png_b64"])
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and view["result"]["headers"]["X-Forge-Seed"]

    bad = call(f"{forge}/sheet", {"prompt": "", "wait": False, "poses": ["front_idle", "back_idle"]})[2]
    for _ in range(100):
        view = call(f"{forge}/jobs/{bad['id']}")[2]
        if view["status"] == "failed":
            break
        time.sleep(0.1)
    assert view["status"] == "failed" and view["code"] == "bad_request"
    assert call(f"{forge}/jobs/nope")[0] == 404
