"""Concept art -> game assets. For each asset in a job file: isolate it from the concept image (image-to-image,
reference = the concept, plus the job's own "refs" images), build a low-poly textured model from that
(image-to-3d, Smart Topology), and for units rig and animate it. Jobs run a few at a time.
Run by .github/workflows/assets.yml; everything lands in OUT/<name>/, the animation library in OUT/library.json.

A job: name, isolate (prompt), polycount, refs [paths], concept (false = leave the concept image out),
rig (true = biped, or "quadruped"), height, anims: words, or {"as": "attack", "id": 123}, or
{"as": "attack", "match": ["slash", "attack"]} (first library action whose name holds one of the words).

    MESHY_KEY=... python tools/concept_assets.py JOBS.json CONCEPT.png OUT --cap 260
"""
from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import meshy  # noqa: E402

COST = {"isolate": 9, "model": 15, "rig": 5, "anim": 3}
WORKERS = 4
spent = 0
lock = threading.Lock()
_library: list = []


def wait(kind: str, task_id) -> dict:
    task_id = task_id["result"] if isinstance(task_id, dict) else task_id
    while True:
        task = meshy.call(f"/{kind}/{task_id}", method="GET")
        if task.get("status") in ("SUCCEEDED", "FAILED", "CANCELED"):
            if task["status"] != "SUCCEEDED":
                raise meshy.Refused(502, "task_failed", f"{kind}: {task.get('task_error')}")
            return task
        time.sleep(5)


def charge(task: dict, step: str) -> None:
    global spent
    with lock:
        spent += int(task.get("consumed_credits") or COST[step])


def save(url: str, path: str) -> None:
    with open(path, "wb") as f:
        f.write(meshy.download(url))


def library() -> list:
    if not _library:
        rows = meshy.call("/animations/library", method="GET")
        _library.extend(rows if isinstance(rows, list) else (rows.get("result") or rows.get("data") or []))
    return _library


def action(anim, rig_type: str) -> tuple[str, int]:
    """(file label, library action id) for one requested animation."""
    if isinstance(anim, dict) and "id" in anim:
        return anim["as"], int(anim["id"])
    label = anim["as"] if isinstance(anim, dict) else anim
    words = anim["match"] if isinstance(anim, dict) else [anim]
    for word in words:
        for row in library():
            if word in str(row.get("name", "")).lower() and str(row.get("rig_type", "biped")).lower() == rig_type:
                return label, int(row.get("action_id", row.get("id")))
    raise meshy.Refused(404, "no_action", f"{label}: nothing in the {rig_type} library matches {words}")


def data_uri(path: str) -> str:
    return "data:image/png;base64," + base64.b64encode(open(path, "rb").read()).decode()


def make(job: dict, style: str, concept: str, out: str) -> bool:
    here = os.path.join(out, job["name"])
    os.makedirs(here, exist_ok=True)
    rig_type = "quadruped" if job.get("rig") == "quadruped" else "biped"
    try:
        if job.get("rig_task"):                 # a rig Meshy still holds (they last ~3 days): clips only
            r = meshy.call(f"/rigging/{job['rig_task']}", method="GET")
            save(r["result"]["rigged_character_glb_url"], os.path.join(here, "rigged.glb"))
            return fetch_clips(job, here, rig_type, r["id"])
        if job.get("model"):                    # a model made in an earlier run: rig it again and add clips
            return clips(job, here, rig_type, {"model_url": model_uri(job["model"])})
        refs = ([concept] if job.get("concept", True) else []) + [data_uri(r) for r in job.get("refs", [])]
        t = wait("image-to-image", meshy.call("/image-to-image", {
            "ai_model": "gpt-image-2", "reference_image_urls": refs, "aspect_ratio": "1:1",
            "prompt": job["isolate"] + " " + style}))
        charge(t, "isolate")
        save(t["image_urls"][0], os.path.join(here, "isolated.png"))
        body = {"input_task_id": t["id"], "model_type": "smart-topology", "ai_model": "meshy-t2.5",
                "target_polycount": job.get("polycount", 6000), "should_texture": True,
                "target_formats": ["glb"], "multi_view_thumbnails": True}
        if job.get("rig") and rig_type == "biped":
            body["pose_mode"] = "a-pose"
        m = wait("image-to-3d", meshy.call("/image-to-3d", body))
        charge(m, "model")
        save(m["model_urls"]["glb"], os.path.join(here, "model.glb"))
        for side, url in (m.get("thumbnail_urls") or {}).items():
            save(url, os.path.join(here, f"view_{side}.png"))
        json.dump({"model_task": m["id"]}, open(os.path.join(here, "ids.json"), "w"))
        if job.get("rig"):
            return clips(job, here, rig_type, {"input_task_id": m["id"]})
        print(f"{job['name']}: ok ({spent} spent)", flush=True)
        return True
    except meshy.Refused as e:
        print(f"{job['name']}: FAILED {e.message} ({spent} spent)", flush=True)
        return False


def model_uri(path: str) -> str:
    return "data:model/gltf-binary;base64," + base64.b64encode(open(path, "rb").read()).decode()


def clips(job: dict, here: str, rig_type: str, source: dict) -> bool:
    """Rig a model (a task of this run, or a file from an earlier one) and fetch its animation clips."""
    r = wait("rigging", meshy.call("/rigging", {**source, "animation_type": rig_type,
                                                "height_meters": job.get("height", 1.7)}))
    charge(r, "rig")
    save(r["result"]["rigged_character_glb_url"], os.path.join(here, "rigged.glb"))
    json.dump({"rig_task": r["id"]}, open(os.path.join(here, "rig.json"), "w"))
    return fetch_clips(job, here, rig_type, r["id"])


def fetch_clips(job: dict, here: str, rig_type: str, rig_task: str) -> bool:
    for anim in job.get("anims", []):
        label, action_id = action(anim, rig_type)
        a = wait("animations", meshy.call("/animations", {"rig_task_id": rig_task, "action_id": action_id}))
        charge(a, "anim")
        res = a.get("result") if isinstance(a.get("result"), dict) else a
        save(res["animation_glb_url"], os.path.join(here, f"anim_{label}.glb"))
    print(f"{job['name']}: ok ({spent} spent)", flush=True)
    return True


def recover(hours: float, out: str) -> int:
    """Every finished picture, model, rig and clip of the last `hours`, by its task's id, beside an
    index of what was made from what. Nothing is spent."""
    since = (time.time() - hours * 3600) * 1000
    index = []
    for kind in ("image-to-image", "image-to-3d", "rigging", "animations"):
        try:
            rows = meshy.call(f"/{kind}?page_size=50&sort_by=-created_at", method="GET")
        except meshy.Refused as e:
            print(f"{kind}: {e.message}", flush=True)
            continue
        rows = rows if isinstance(rows, list) else (rows.get("result") or rows.get("data") or [])
        for row in rows:
            if float(row.get("created_at") or 0) < since:
                continue
            task = meshy.call(f"/{kind}/{row['id']}", method="GET")
            res = task.get("result") if isinstance(task.get("result"), dict) else {}
            urls = {"png": (task.get("image_urls") or [None])[0], "glb": (task.get("model_urls") or {}).get("glb")
                    or res.get("rigged_character_glb_url") or res.get("animation_glb_url")
                    or task.get("animation_glb_url")}
            told = {k: task.get(k) for k in ("id", "status", "created_at", "consumed_credits", "input_task_id",
                                             "rig_task_id", "action_id", "prompt", "task_error")}
            told["kind"] = kind
            told["prompt"] = str(told.get("prompt") or "")[:160]
            for ending, url in urls.items():
                if url:
                    name = f"{kind}_{row['id']}.{ending}"
                    try:
                        save(url, os.path.join(out, name))
                        told["file"] = name
                    except Exception as e:  # a link that has run out is told, and the rest goes on
                        told["lost"] = str(e)[:120]
            index.append(told)
            print(json.dumps(told)[:400], flush=True)
    json.dump(index, open(os.path.join(out, "index.json"), "w"), indent=1)
    return 0


def main() -> int:
    jobs_file, concept_path, out = sys.argv[1], sys.argv[2], sys.argv[3]
    cap = int(sys.argv[sys.argv.index("--cap") + 1]) if "--cap" in sys.argv else 260
    jobs = json.load(open(jobs_file, encoding="utf-8"))
    os.makedirs(out, exist_ok=True)
    if jobs.get("list"):                        # free: what tasks does the account still hold?
        for kind in jobs["list"]:
            for query in ("?page_size=50&sort_by=-created_at", ""):
                try:
                    rows = meshy.call(f"/{kind}{query}", method="GET")
                except meshy.Refused as e:
                    print(f"{kind}{query}: {e.message}", flush=True); continue
                rows = rows if isinstance(rows, list) else (rows.get("result") or rows.get("data") or [rows])
                print(f"{kind}: {len(rows)} tasks", flush=True)
                for row in rows:
                    print("  ", json.dumps({k: row.get(k) for k in ("id", "status", "created_at", "expires_at",
                                                                      "name", "prompt", "type")})[:300], flush=True)
                json.dump(rows, open(os.path.join(out, f"tasks_{kind.replace('/', '_')}.json"), "w"), indent=1)
                break
        return 0
    if jobs.get("recover"):                     # free: fetch again what a run made and could not keep
        return recover(float(jobs["recover"]["hours"]), out)
    json.dump(library(), open(os.path.join(out, "library.json"), "w", encoding="utf-8"), indent=1)
    planned, todo = 0, []
    for job in jobs.get("assets", []):       # the cap is checked on the plan, before anything is spent
        if job.get("rig_task"):
            need = COST["anim"] * len(job.get("anims", []))
            if planned + need > cap:
                print(f"stop before {job['name']}: cap {cap}"); break
            planned += need; todo.append(job); continue
        need = (0 if job.get("model") else COST["isolate"] + COST["model"]) + (COST["rig"] + COST["anim"] * len(job.get("anims", []))
                                                  if job.get("rig") else 0)
        if planned + need > cap:
            print(f"stop before {job['name']}: cap {cap}"); break
        planned += need
        todo.append(job)
    concept = data_uri(concept_path)
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda job: make(job, jobs["style"], concept, out), todo))
    print(f"spent {spent}")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
