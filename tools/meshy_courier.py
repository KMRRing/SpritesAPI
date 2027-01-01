#!/usr/bin/env python3
"""The courier: pictures in and out of the Meshy account through Meshy's own MCP server, with the
API key and no browser. Nothing here spends credits: it lists, reads, uploads and downloads.

    MESHY_KEY=... python tools/meshy_courier.py look               what the door offers, and what lies there
    MESHY_KEY=... python tools/meshy_courier.py images             the account's pictures
    MESHY_KEY=... python tools/meshy_courier.py fetch              what is finished, into inbox/
    MESHY_KEY=... python tools/meshy_courier.py carry FILE [...]   a file into the account's store
                                                                   (for a generation to use; it
                                                                   shows nowhere in the web app)
"""
import json, os, re, sys, urllib.error, urllib.parse, urllib.request

DOOR = "https://mcp.meshy.ai/mcp"
KEY = os.environ.get("MESHY_KEY", "")
session, asked = "", 0


def scrub(text):
    """These logs are public: no key, no address, and of a link only its host and path."""
    text = re.sub(r"msy[_-][A-Za-z0-9]+", "<key>", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "<mail>", text)
    return re.sub(r"(https?://[^\s\"'?<>]+)\?[^\s\"'<>]+", r"\1?...", text)


def say(*what):
    print(scrub(" ".join(str(w) for w in what)), flush=True)


def call(method, params=None, answer=True):
    global session, asked
    asked += 1
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if answer:
        body["id"] = asked
    head = {"Authorization": "Bearer " + KEY, "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
    if session:
        head["Mcp-Session-Id"] = session
    req = urllib.request.Request(DOOR, json.dumps(body).encode(), head, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            session = r.headers.get("Mcp-Session-Id") or session
            kind, text = r.headers.get("Content-Type", ""), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return {"error": "HTTP %s %s" % (e.code, e.read().decode("utf-8", "replace")[:400])}
    if not answer or not text.strip():
        return {}
    if "event-stream" in kind:
        rows = [json.loads(l[5:]) for l in text.splitlines() if l.startswith("data:") and l[5:].strip()]
        return next((r for r in rows if r.get("id") == asked), rows[-1] if rows else {})
    return json.loads(text)


def tool(name, **args):
    """A tool's answer: what it holds as data where it says so, else its words."""
    got = call("tools/call", {"name": name, "arguments": args})
    if "result" not in got:
        return got
    res = got["result"]
    if res.get("structuredContent"):
        return res["structuredContent"]
    words = "\n".join(c.get("text", "<%s>" % c.get("type")) for c in res.get("content", []))
    try:
        return json.loads(words)
    except ValueError:
        return {"words": words, "error": bool(res.get("isError"))}


def enter():
    hello = call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                "clientInfo": {"name": "last-omen-courier", "version": "1"}})
    say("door:", json.dumps(hello.get("result", hello).get("serverInfo", hello))[:400])
    call("notifications/initialized", answer=False)


def look():
    tools = call("tools/list").get("result", {}).get("tools", [])
    say("tools:", ", ".join(t["name"] for t in tools))
    for t in tools:
        if t["name"] in ("list_tasks", "get_task", "create_upload", "get_balance"):
            say("\n##", t["name"], "\n", t.get("description", "")[:1500], "\n", json.dumps(t.get("inputSchema", {}))[:2500])
    say("\nbalance:", json.dumps(tool("get_balance"))[:600])
    say("\ntasks:", json.dumps(tool("list_tasks"))[:3500])


def pictures(pages=1, size=20):
    """The account's pictures, newest first: made in the API, the web app or the Agent, or uploaded."""
    out = []
    for page in range(1, pages + 1):
        got = tool("list_tasks", kind="images", page=page, page_size=size)
        out += got.get("tasks", [])
        if "tasks" not in got:
            say("no list:", json.dumps(got)[:600])
        if len(got.get("tasks", [])) < size:
            break
    return out


def images():
    for t in pictures():
        say(json.dumps({k: (v if not isinstance(v, str) else v[:150]) for k, v in t.items()})[:900])
    first = pictures(1, 1)
    if first:
        say("\nthe newest, opened:", json.dumps(tool("get_task", task_id=first[0]["task_id"]))[:1500])


def fetch(folder="paintings"):
    """Brings home every picture on the list that the account now holds. jobs.json says what to look
    for: {"<file name>": "<words its prompt has and no other's>"}. The newest match is the one: painted
    again after it came home, it is fetched again (inbox/index.json keeps which one lies there)."""
    jobs = json.load(open(os.path.join(folder, "jobs.json")))
    inbox = os.path.join(folder, "inbox")
    kept = os.path.join(inbox, "index.json")
    here = json.load(open(kept)) if os.path.exists(kept) else {}
    lies = pictures(5, 100)
    for name, words in jobs.items():
        found = next((t for t in lies if words in t.get("prompt", "") and t.get("image_urls")
                      and t.get("status") == "SUCCEEDED"), None)
        if not found or here.get(name, {}).get("task") == found["task_id"]:
            continue
        with urllib.request.urlopen(urllib.request.Request(found["image_urls"][0], headers={
                "User-Agent": "Mozilla/5.0"}), timeout=180) as r:
            data = r.read()
        with open(os.path.join(inbox, name + ".png"), "wb") as f:
            f.write(data)
        here[name] = {"task": found["task_id"], "painted": found["created_at"]}
        say("home:", name, len(data), "bytes", data[:4])
    json.dump(here, open(kept, "w"), indent=1)
    say(len(jobs), "on the list,", len(here), "here")


def carry(files):
    """Each file is sent into the account's own store (nothing is made of it, nothing is spent)."""
    for path in files:
        name, kind = os.path.basename(path), os.path.splitext(path)[1][1:].lower()
        slot = tool("create_upload", purpose="image", format=kind, size_bytes=os.path.getsize(path))
        if "upload_url" not in slot:
            say("no upload for", name, json.dumps(slot)[:500])
            continue
        head = slot.get("upload_headers") or {}
        with open(path, "rb") as f:
            req = urllib.request.Request(slot["upload_url"], f.read(), head, method="PUT")
        with urllib.request.urlopen(req, timeout=120) as r:
            say("carried", name, "HTTP", r.status, json.dumps({k: v for k, v in slot.items() if k not in (
                "upload_url", "upload_headers")})[:500])


if __name__ == "__main__":
    if not KEY:
        sys.exit("MESHY_KEY is not set")
    enter()
    what = sys.argv[1] if len(sys.argv) > 1 else "look"
    {"look": look, "images": images, "fetch": fetch, "carry": lambda: carry(sys.argv[2:])}[what]()
