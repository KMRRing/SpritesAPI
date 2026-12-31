"""Concept images for art direction, through Meshy's text-to-image — run by .github/workflows/inspire.yml.

    MESHY_KEY=... python tools/inspire.py tools/inspire_prompts.json OUT_DIR --cap 100

Each prompt is one image; several are made at once, and none is begun that could cross the credit cap.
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

COST = {"nano-banana-2": 6, "nano-banana-pro": 9, "gpt-image-2": 9}
AT_ONCE = 5


def paint(job: dict, out: str) -> int:
    """One picture; the credits it took."""
    model = job.get("model", "gpt-image-2")
    body = {"ai_model": model, "prompt": job["prompt"], "aspect_ratio": job.get("aspect", "9:16")}
    kind = "text-to-image"
    if job.get("reference"):                                      # image-to-image against a repo image
        body["reference_image_urls"] = []                         # (or several, in the order the prompt names them)
        for of in [job["reference"]] if isinstance(job["reference"], str) else job["reference"]:
            if of.startswith("@"):                                # or one this run has just made
                of = os.path.join(out, of[1:] + ".png")
            with open(of, "rb") as f:
                body["reference_image_urls"].append("data:image/png;base64," + base64.b64encode(f.read()).decode())
        kind = "image-to-image"
    task_id = meshy.call(f"/{kind}", body)["result"]
    while True:
        task = meshy.call(f"/{kind}/{task_id}", method="GET")
        if task.get("status") in ("SUCCEEDED", "FAILED", "CANCELED"):
            break
        time.sleep(4)
    if task.get("status") != "SUCCEEDED":
        raise RuntimeError(f"{task.get('status')} {task.get('task_error')}")
    for i, url in enumerate(task.get("image_urls") or []):
        with open(os.path.join(out, f"{job['name']}{'' if i == 0 else '_' + str(i)}.png"), "wb") as f:
            f.write(meshy.download(url))
    return int(task.get("consumed_credits") or COST.get(model, 9))


def chains(jobs: list) -> list:
    """The jobs in rows: a picture made from another of this run ("@name") stands behind it."""
    rows, row_of = [], {}
    for job in jobs:
        of = job.get("reference") or []
        made = [r[1:] for r in ([of] if isinstance(of, str) else of) if r.startswith("@")]
        row = row_of.get(made[0]) if made else None
        if row is None:
            row = []
            rows.append(row)
        row.append(job)
        row_of[job["name"]] = row
    return rows


def main() -> int:
    prompts_file, out = sys.argv[1], sys.argv[2]
    cap = int(sys.argv[sys.argv.index("--cap") + 1]) if "--cap" in sys.argv else 100
    with open(prompts_file, encoding="utf-8") as f:
        jobs = json.load(f)
    os.makedirs(out, exist_ok=True)
    held, spent, failed = 0, 0, 0
    lock = threading.Lock()

    def go(row: list) -> None:
        nonlocal held, spent, failed
        for job in row:
            price = COST.get(job.get("model", "gpt-image-2"), 9)
            with lock:
                if held + price > cap:
                    print(f"stop: cap {cap} reached before {job['name']}", flush=True)
                    return
                held += price
            try:
                took = paint(job, out)
                with lock:
                    spent += took
                    print(f"{job['name']}: ok ({spent} spent)", flush=True)
            except Exception as e:                                # one bad picture ends only its own row
                with lock:
                    failed += 1
                    print(f"{job['name']}: {type(e).__name__} {getattr(e, 'message', e)}", flush=True)
                return

    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        list(pool.map(go, chains(jobs)))
    print(f"spent {spent}")
    return 1 if failed == len(jobs) else 0


if __name__ == "__main__":
    raise SystemExit(main())
