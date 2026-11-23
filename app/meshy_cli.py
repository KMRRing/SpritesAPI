"""Headless Meshy runs — what the 3D ribbon's buttons do, for GitHub Actions (.github/workflows/studio.yml).

    APP_DATA_DIR=... MESHY_KEY=... python meshy_cli.py bake-aeon,bake-soldier,bake-rock --budget 200

Creates any bake-off cast member named that does not exist yet, prices what is left, refuses if it would cross
the budget, then runs the models one after another. Resumable: task ids are on disk, so a re-run of the same
data folder never pays twice for a task Meshy already has. Prints one line per model and exits 1 on any error.
"""
from __future__ import annotations

import argparse
import json
import sys

import meshy


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("slugs", help="comma-separated, e.g. bake-aeon,bake-soldier,bake-rock")
    p.add_argument("--budget", type=int, default=200, help="hard cap on credits spent by this data folder")
    a = p.parse_args(argv)
    slugs = [meshy.slug_of(s) for s in a.slugs.split(",") if s.strip()]
    cast = {meshy.slug_of(n): (n, kind, body, anims, words) for n, kind, body, anims, words in meshy.BAKEOFF}
    for slug in slugs:
        if not meshy.load(slug):
            if slug not in cast:
                print(f"{slug}: not a bake-off model and not on disk", file=sys.stderr)
                return 1
            name, kind, body, anims, words = cast[slug]
            meshy.new_item(name, kind, words, body, list(anims))
    meshy.set_budget(a.budget)
    est = meshy.estimate(slugs)
    print(f"price: {est['total']} credits (spent so far {est['spent']}, budget {est['budget']})")
    if not est["fits"]:
        print("refused: over budget", file=sys.stderr)
        return 1
    failed = False
    for slug in slugs:
        meshy.run(slug)
        item = meshy.load(slug)
        print(json.dumps({"slug": slug, "steps": item["steps"], "spent": item.get("spent", 0),
                          "error": item.get("error")}))
        failed = failed or bool(item.get("error"))
    print(f"spent total: {meshy.ledger()['spent']}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
