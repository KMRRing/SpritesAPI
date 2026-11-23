"""Concept art -> game assets. For each asset in a job file: isolate it from the concept image (image-to-image,
reference = the concept), build a low-poly textured model from that (image-to-3d, Smart Topology), and for units rig
and animate it. Run by .github/workflows/assets.yml; everything lands in OUT/<name>/.

    MESHY_KEY=... python tools/concept_assets.py JOBS.json CONCEPT.png OUT --cap 260
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import meshy  # noqa: E402

COST = {"isolate": 9, "model": 15, "rig": 5, "anim": 3}
spent = 0


def wait(kind: str, task_id) -> dict:
    task_id = task_id["result"] if isinstance(task_id, dict) else task_id
    while True:
        task = meshy.call(f"/{kind}/{task_id}", method="GET")
        if task.get("status") in ("SUCCEEDED", "FAILED", "CANCELED"):
            if task["status"] != "SUCCEEDED":
                raise meshy.Refused(502, "task_failed", f"{kind}: {task.get('task_error')}")
            return task
        time.sleep(5)


def charge(task: dict, step: str, cap: int) -> None:
    global spent
    spent += int(task.get("consumed_credits") or COST[step])


def save(url: str, path: str) -> None:
    with open(path, "wb") as f:
        f.write(meshy.download(url))


def library_id(word: str) -> int:
    rows = meshy.call("/animations/library", method="GET")
    rows = rows if isinstance(rows, list) else (rows.get("result") or rows.get("data") or [])
    for row in rows:
        if word in str(row.get("name", "")).lower() and str(row.get("rig_type", "biped")).lower() == "biped":
            return int(row.get("action_id", row.get("id")))
    raise meshy.Refused(404, "no_action", word)


def main() -> int:
    jobs_file, concept, out = sys.argv[1], sys.argv[2], sys.argv[3]
    cap = int(sys.argv[sys.argv.index("--cap") + 1]) if "--cap" in sys.argv else 260
    jobs = json.load(open(jobs_file, encoding="utf-8"))
    ref = "data:image/png;base64," + base64.b64encode(open(concept, "rb").read()).decode()
    style = jobs["style"]
    failed = 0
    for job in jobs["assets"]:
        need = COST["isolate"] + COST["model"] + (COST["rig"] + COST["anim"] * len(job.get("anims", []))
                                                  if job.get("rig") else 0)
        if spent + need > cap:
            print(f"stop before {job['name']}: cap {cap}"); break
        here = os.path.join(out, job["name"])
        os.makedirs(here, exist_ok=True)
        try:
            t = wait("image-to-image", meshy.call("/image-to-image", {
                "ai_model": "gpt-image-2", "reference_image_urls": [ref], "aspect_ratio": "1:1",
                "prompt": job["isolate"] + " " + style}))
            charge(t, "isolate", cap)
            save(t["image_urls"][0], os.path.join(here, "isolated.png"))
            body = {"input_task_id": t["id"], "model_type": "smart-topology", "ai_model": "meshy-t2.5",
                    "target_polycount": job.get("polycount", 6000), "should_texture": True,
                    "target_formats": ["glb"], "multi_view_thumbnails": True}
            if job.get("rig"):
                body["pose_mode"] = "a-pose"
            m = wait("image-to-3d", meshy.call("/image-to-3d", body))
            charge(m, "model", cap)
            save(m["model_urls"]["glb"], os.path.join(here, "model.glb"))
            for side, url in (m.get("thumbnail_urls") or {}).items():
                save(url, os.path.join(here, f"view_{side}.png"))
            if job.get("rig"):
                r = wait("rigging", meshy.call("/rigging", {"input_task_id": m["id"], "animation_type": "biped",
                                                            "height_meters": job.get("height", 1.7)}))
                charge(r, "rig", cap)
                save(r["result"]["rigged_character_glb_url"], os.path.join(here, "rigged.glb"))
                for anim in job.get("anims", []):
                    a = wait("animations", meshy.call("/animations", {"rig_task_id": r["id"],
                                                                      "action_id": library_id(anim)}))
                    charge(a, "anim", cap)
                    res = a.get("result") if isinstance(a.get("result"), dict) else a
                    save(res["animation_glb_url"], os.path.join(here, f"anim_{anim}.glb"))
            print(f"{job['name']}: ok ({spent} spent)")
        except meshy.Refused as e:
            print(f"{job['name']}: FAILED {e.message} ({spent} spent)"); failed += 1
    print(f"spent {spent}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
