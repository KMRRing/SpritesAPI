#!/usr/bin/env python3
"""What the Meshy account holds and what it has made, read-only: the credit balance, and the
finished tasks of the last DAYS days by source (api, web, agent). With --fetch DIR, every
finished model or picture of the chosen sources is downloaded into DIR as <task_id>.glb /
.png beside an index.json, so work done in Meshy's own Agent can be brought into the studio
branch. Nothing here spends credits.

    MESHY_KEY=... python tools/meshy_ledger.py --days 2 --sources agent,web [--fetch DIR]
"""
import argparse, json, os, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.meshy.ai/openapi"
KEY = os.environ.get("MESHY_KEY", "")
# the get route of each kind of task
ROUTES = {
    "image-to-3d": "v1/image-to-3d", "multi-image-to-3d": "v1/multi-image-to-3d",
    "text-to-3d": "v2/text-to-3d", "text-to-3d-preview": "v2/text-to-3d",
    "text-to-3d-refine": "v2/text-to-3d", "remesh": "v1/remesh", "retexture": "v1/retexture",
    "rig": "v1/rigging", "animate": "v1/animations", "text-to-image": "v1/text-to-image",
    "image-to-image": "v1/image-to-image", "convert": "v1/convert",
}


def get(path, params=None):
    url = "%s/%s" % (API, path)
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + KEY})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        return e.code, {"error": body}


def shape(value, depth=0):
    """The keys of a reply without its secrets: links are shown as their host only."""
    if isinstance(value, dict):
        return {k: shape(v, depth + 1) for k, v in list(value.items())[:40]}
    if isinstance(value, list):
        return [shape(v, depth + 1) for v in value[:3]] + (["... %d in all" % len(value)] if len(value) > 3 else [])
    if isinstance(value, str) and value.startswith("http"):
        return "<link %s>" % urllib.parse.urlparse(value).netloc
    if isinstance(value, str) and len(value) > 160:
        return value[:160] + "..."
    return value


def tasks(days, sources):
    start = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out, page = [], 1
    while page <= 20:
        params = {"page_size": 100, "page_num": page, "start_time": start}
        if sources:
            params["sources"] = sources
        code, body = get("v1/usage/tasks", params)
        if code != 200:
            print("usage list (sources=%s): HTTP %s %s" % (sources, code, body))
            return out
        rows = body.get("result", body.get("data", body.get("tasks", body if isinstance(body, list) else [])))
        if page == 1:
            print("usage list (sources=%s): HTTP 200, reply keys %s" % (sources, list(body.keys()) if isinstance(body, dict) else "list"))
        if not rows:
            break
        out += rows
        if len(rows) < 100:
            break
        page += 1
    return out


def download(url, path):
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=300) as r, open(path, "wb") as f:
        f.write(r.read())
    return os.path.getsize(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=2)
    ap.add_argument("--sources", default="agent,web")
    ap.add_argument("--fetch", default="")
    a = ap.parse_args()
    if not KEY:
        sys.exit("MESHY_KEY is not set")
    for version in ("v2", "v1"):
        code, body = get("%s/balance" % version)
        print("balance %s: HTTP %s %s" % (version, code, body))
    seen = {}
    for src in ["api"] + [s for s in a.sources.split(",") if s]:
        rows = tasks(a.days, src)
        kinds = {}
        for r in rows:
            kinds[r.get("endpoint", "?")] = kinds.get(r.get("endpoint", "?"), 0) + 1
        spent = sum(int(r.get("consumed_credits", 0) or 0) for r in rows)
        print("SOURCE %s: %d finished tasks in %.1f days, %d credits, by kind %s" % (src, len(rows), a.days, spent, kinds))
        if rows:
            print("  a record looks like:", shape(rows[0]))
        if src != "api":
            for r in rows:
                seen[r.get("task_id")] = dict(r, source=src)
    index, tried = [], 0
    for task_id, r in seen.items():
        if r.get("status") != "SUCCEEDED":
            continue
        route = ROUTES.get(r.get("endpoint", ""))
        if not route:
            print("  %s %s: no get route known" % (task_id, r.get("endpoint")))
            continue
        code, body = get("%s/%s" % (route, task_id))
        tried += 1
        if tried <= 3 or code != 200:
            print("  GET %s/%s: HTTP %s %s" % (route, task_id, code, shape(body)))
        if code != 200 or not a.fetch:
            continue
        os.makedirs(a.fetch, exist_ok=True)
        entry = {"task_id": task_id, "endpoint": r.get("endpoint"), "source": r.get("source"),
                 "created_at": r.get("created_at"), "credits": r.get("consumed_credits"),
                 "prompt": body.get("prompt", ""), "files": []}
        glb = (body.get("model_urls") or {}).get("glb") or body.get("rigged_character_glb_url") \
            or ((body.get("result") or {}).get("rigged_character_glb_url")) \
            or ((body.get("result") or {}).get("animation_glb_url"))
        wanted = [("glb", glb), ("png", body.get("thumbnail_url"))]
        for i, link in enumerate(body.get("image_urls") or []):
            wanted.append(("img%d.png" % i, link))
        for ext, link in wanted:
            if not link:
                continue
            name = "%s.%s" % (task_id, ext)
            try:
                size = download(link, os.path.join(a.fetch, name))
                entry["files"].append({"name": name, "bytes": size})
            except Exception as e:  # one bad link must not lose the rest
                print("  %s: download failed: %s" % (name, e))
        index.append(entry)
        time.sleep(0.2)
    if a.fetch and index:
        json.dump(index, open(os.path.join(a.fetch, "index.json"), "w"), indent=1)
        print("FETCHED %d tasks into %s" % (len(index), a.fetch))


if __name__ == "__main__":
    main()
