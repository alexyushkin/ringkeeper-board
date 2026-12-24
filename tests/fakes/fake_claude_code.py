"""A stand-in for Claude Code as the worker runs it (`claude -p --resume ... --restricted`). It never calls a model.

FAKE_CC names a folder: script.json holds the next actions (script-<name>.json those for runs in the working folder of that
name, so runs at the same time don't take each other's), calls.jsonl records each run, sessions/ holds the
conversations, so a missing one fails and two runs on one conversation at once are caught, as with the real program.
Actions: {"do": "ok", "text": "...", "write": {"file": "text"}, "seconds": 0} | {"do": "limit", "resets_at": 0}
         | {"do": "crash"} | {"do": "apikey"} | {"do": "ok", "near_limit": <reset time>}  -> paid extra usage is on"""

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

RESULT = "## Result\nSix items with prices and allergy notes, ready to paste.\n\n## Needs approval\n- none\n"


def main() -> int:
    args = sys.argv[1:]
    if args == ["--version"]:
        print("2.1.325 (Claude Code)")
        return 0
    base = Path(os.environ["FAKE_CC"])
    (base / "sessions").mkdir(exist_ok=True)
    text = sys.stdin.buffer.read().decode("utf-8")
    file = base / f"script-{Path.cwd().name}.json"
    file = file if file.exists() else base / "script.json"
    script = json.loads(file.read_text("utf-8")) if file.exists() else []
    action = script.pop(0) if script else {"do": "ok"}
    file.write_text(json.dumps(script), "utf-8")
    option = lambda name: args[args.index(name) + 1] if name in args else ""  # noqa: E731
    with open(base / "calls.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"args": args, "prompt": text, "cwd": os.getcwd(), "env": dict(os.environ),
                            "settings": json.loads(Path(option("--settings")).read_text("utf-8")),
                            "action": action["do"]}) + "\n")
    old = option("--resume")
    if old and not (base / "sessions" / old).exists():
        print(f"No conversation found with session ID: {old}", file=sys.stderr)
        return 1
    session = str(uuid.uuid4()) if "--fork-session" in args else old or option("--session-id")
    busy = base / "sessions" / f"{session}.busy"
    if busy.exists():
        (base / "two-at-once").write_text(session)
    busy.write_text(str(os.getpid()))
    (base / "sessions" / session).write_text("known")
    print(json.dumps({"type": "system", "subtype": "init", "session_id": session,
                      "apiKeySource": "ANTHROPIC_API_KEY" if action["do"] == "apikey" else "none"}), flush=True)
    if action.get("child"):  # a program the agent started, which must end with it
        subprocess.Popen([sys.executable, "-c", f"import time\nfor _ in range(100):\n open({action['child']!r},'a')."
                          "write('x'); time.sleep(0.1)"])
    time.sleep(action.get("seconds", 0))
    for name, content in (action.get("write") or {}).items():
        Path(name).write_text(content, "utf-8")
    busy.unlink()
    if action["do"] == "limit":
        if action.get("resets_at"):
            print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected",
                                                                              "resetsAt": action["resets_at"]}}))
        print(json.dumps({"type": "result", "is_error": True, "result": "You've hit your session limit · resets 3:45pm"}))
        return 1
    if action["do"] == "crash":
        print(json.dumps({"type": "result", "is_error": True, "result": action.get("text", "Something broke")}))
        return 1
    if action.get("near_limit"):
        print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {
            "status": "allowed_warning", "overageEnabled": True, "resetsAt": action["near_limit"]}}))
    asked = re.search(r"pass, fix or flag", text)
    default = "## Verdict\npass\n\n## Notes\nChecked every item; all hold.\n" if asked else RESULT
    print(json.dumps({"type": "result", "is_error": False, "result": action.get("text", default)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
