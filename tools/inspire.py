"""Concept images for art direction, through Meshy's text-to-image — run by .github/workflows/inspire.yml.

    MESHY_KEY=... python tools/inspire.py tools/inspire_prompts.json OUT_DIR --cap 100

Each prompt is one image; the run stops before it would cross the credit cap.
"""
from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
import meshy  # noqa: E402

COST = {"nano-banana-2": 6, "nano-banana-pro": 9, "gpt-image-2": 9}


def main() -> int:
    prompts_file, out = sys.argv[1], sys.argv[2]
    cap = int(sys.argv[sys.argv.index("--cap") + 1]) if "--cap" in sys.argv else 100
    jobs = json.load(open(prompts_file, encoding="utf-8"))
    os.makedirs(out, exist_ok=True)
    spent, failed = 0, 0
    for job in jobs:
        model = job.get("model", "gpt-image-2")
        if spent + COST.get(model, 9) > cap:
            print(f"stop: cap {cap} reached"); break
        body = {"ai_model": model, "prompt": job["prompt"], "aspect_ratio": job.get("aspect", "9:16")}
        kind = "text-to-image"
        if job.get("reference"):                                      # image-to-image against a repo image
            import base64
            of = job["reference"]
            if of.startswith("@"):                                      # a picture this run has just made
                of = os.path.join(out, of[1:] + ".png")
            body["reference_image_urls"] = ["data:image/png;base64," + base64.b64encode(open(of, "rb").read()).decode()]
            kind = "image-to-image"
        try:
            task_id = meshy.call(f"/{kind}", body)["result"]
            while True:
                task = meshy.call(f"/{kind}/{task_id}", method="GET")
                if task.get("status") in ("SUCCEEDED", "FAILED", "CANCELED"):
                    break
                time.sleep(4)
            if task.get("status") != "SUCCEEDED":
                print(f"{job['name']}: {task.get('status')} {task.get('task_error')}"); failed += 1; continue
            for i, url in enumerate(task.get("image_urls") or []):
                with open(os.path.join(out, f"{job['name']}{'' if i == 0 else '_' + str(i)}.png"), "wb") as f:
                    f.write(meshy.download(url))
            spent += int(task.get("consumed_credits") or COST.get(model, 9))
            print(f"{job['name']}: ok ({spent} spent)")
        except meshy.Refused as e:
            print(f"{job['name']}: refused {e.message}"); failed += 1
        except Exception as e:                                        # one bad picture must not end the batch
            print(f"{job['name']}: error {type(e).__name__} {e}"); failed += 1
    print(f"spent {spent}")
    return 1 if failed == len(jobs) else 0


if __name__ == "__main__":
    raise SystemExit(main())
