"""Interactive terminal client for the Agentic API (what a chat widget would do).

    python -m scripts.chat --order ORD-100001 --email jordan.lee@example.com
    python -m scripts.chat --base-url http://localhost:8100 --order ORD-100010 --email sofia.ramirez@example.com
    python -m scripts.chat --order ORD-100001 --email jordan.lee@example.com --model gpt-6.2-sol

Signs in with order number + checkout email (ACCT-001), then chats. When the agent proposes an action
you are asked to confirm it, which calls the confirm/decline endpoints. Type 'trace' to print the
last run's execution steps, 'models' to list the models you can choose, 'model <id>' to switch,
'quit' to exit.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid

import httpx


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://localhost:8100")
    ap.add_argument("--order", required=True)
    ap.add_argument("--email", required=True)
    ap.add_argument("--session", default=None)
    ap.add_argument("--model", default=None, help="catalog model id (default: the server's default model)")
    args = ap.parse_args()

    api = httpx.Client(base_url=args.base_url.rstrip("/") + "/api/v1", timeout=180)
    r = api.post("/auth/token", json={"order_number": args.order, "email": args.email})
    if r.status_code != 200:
        print("Sign-in failed:", r.json().get("error", {}).get("message"), file=sys.stderr)
        return 1
    auth = {"Authorization": f"Bearer {r.json()['access_token']}"}
    customer = r.json()["customer_id"]
    session = args.session or f"CLI{uuid.uuid4().hex[:12]}"
    model = args.model
    print(f"Signed in as {customer}. Session {session}. Model {model or '(default)'}. "
          "Type 'quit' to exit, 'trace' for the last run, 'models' to list models.\n")
    last_run = None

    def show(d: dict) -> None:
        nonlocal last_run
        last_run = d["run_id"]
        print(f"\nassistant> {d['reply']}\n")
        meta = []
        if d.get("model"):
            meta.append(f"model={d['model']} iterations={d.get('iterations')} stop={d.get('stop_reason')}")
        if d.get("intent"):
            meta.append(f"intent={d['intent']['name']}")
        if d.get("tools_used"):
            meta.append("tools=" + ",".join(t["name"] for t in d["tools_used"]))
        if d.get("citations"):
            meta.append("policies=" + ",".join(c["policy_id"] for c in d["citations"]))
        meta.append(f"status={d['status']} {d['latency_ms']}ms")
        print("  [" + " | ".join(meta) + "]\n")

    while True:
        try:
            text = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if not text:
            continue
        if text in ("quit", "exit"):
            return 0
        if text == "models":
            for m in api.get("/agent/models", headers=auth).json():
                print(f"  {m['id']:<20} {m['label']:<20} {m['provider']}{'  (default)' if m['default'] else ''}")
            continue
        if text.startswith("model "):
            model = text.split(maxsplit=1)[1].strip()
            print(f"  model set to {model}")
            continue
        if text == "trace" and last_run:
            steps = api.get(f"/agent/runs/{last_run}/steps", headers=auth).json()
            for s in steps:
                print(f"  {s['seq']:>2} {s['step_type']:<13} {s['name']:<28} {s['status']:<8} {s['summary'] or ''}")
            continue
        body = {"customer_id": customer, "session_id": session, "message": text}
        if model:
            body["model"] = model
        r = api.post("/agent/chat", headers=auth, json=body)
        if r.status_code != 200:
            print("error:", json.dumps(r.json().get("error"), indent=2))
            continue
        d = r.json()
        show(d)
        conf = d.get("requires_confirmation")
        if conf:
            print(f"  Proposed action: {conf['summary']}")
            answer = input("  Confirm? [y/N] ").strip().lower()
            path = conf["confirm_url"] if answer in ("y", "yes") else conf["decline_url"]
            r = api.post(path.removeprefix("/api/v1"), headers=auth)
            if r.status_code == 200:
                show(r.json())
            else:
                print("error:", r.json().get("error"))


if __name__ == "__main__":
    raise SystemExit(main())
