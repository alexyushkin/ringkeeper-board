"""A stand-in for `claude -p` and `codex exec` in tests. It never calls a model.

Usage: python fake_cli.py claude|codex <the real CLI's arguments>
It pops the next scripted action for this agent from the JSON file named by FAKE_SCRIPT, writes
canned output the same way the real CLI would (Claude: stream-json on stdout and turn.md in the
working folder; Codex: JSONL on stdout and the -o file), and records the call in FAKE_CALLS.

Actions: {"do": "turn", "agree": true, "issues": [], "points": 2}
         {"do": "bad"}      -> an answer without the required sections
         {"do": "limit", "reset": "3:33 PM"}  -> a usage-limit error
         {"do": "crash"}    -> exit 1 with an error and no turn
         {"do": "hang", "seconds": 5}
         {"do": "apikey"}   -> Claude reports it is using an API key
         {"do": "check", "verdict": "pass" | "fix" | "flag"}  -> a checker's verdict (a seat that runs on its own)
         {"do": "say", "text": "..."}  -> exactly this answer
Check steps (CONTEXT.md asks for "pass, fix or flag") are answered with a pass unless the action says otherwise;
task steps are answered with a task, a result or an accepting review.
Conclusion and sign-off steps are detected from CONTEXT.md and answered correctly unless the
next action is "bad", "limit", "crash" or "hang".
Team comments the turn must answer are answered under "Replies to comments" (quoting each comment's words, so a test
can see the answer used them), unless the action has "replies": false.
"""

import json
import os
import re
import sys
import time
from pathlib import Path


def pop_action(agent: str) -> dict:
    path = Path(os.environ["FAKE_SCRIPT"])
    script = json.loads(path.read_text())
    queue = script.get(agent, [])
    action = queue.pop(0) if queue else {"do": "turn", "agree": True, "issues": []}
    path.write_text(json.dumps(script))
    return action


def turn_text(action: dict) -> str:
    points = action.get("points", 2)
    objections = "\n".join(f"- Weakness {i + 1}: concrete risk with an example." for i in range(points))
    issues = "\n".join(f"- {x}" for x in action.get("issues", [])) or ""
    return (f"## Position\nWe should pick option B because it is cheaper and simpler to run.\n\n"
            f"## Evidence\n- Cost data from docs/brief.\n\n## Objections\n{objections}\n\n"
            f"## Alternatives\n- none\n\n## Open issues\n{issues}\n\n## Agree\n"
            f"{'yes' if action.get('agree') else 'no'}\n")


CONCLUSION = ("## Decision\nPick option B and review it after one month of real use.\n\n## Reasoning\nCheaper.\n\n"
              "## Tradeoffs\nLess flexible.\n\n## Unresolved disagreements\nnone\n\n## Next steps\n- Do it.\n")
SIGNOFF = "## Verdict\nsign-off\n\n## Notes\nFair summary.\n"


def replies(action: dict, context: str) -> str:
    m = re.search(r"Answer these: (.+?)\. Say what you did", context)
    if not m or action.get("replies") is False:
        return ""
    lines = []
    for ref in re.findall(r"\b(c\d+) \(", m.group(1)):
        said = re.search(r"\[" + ref + r"\][^\n]*?\):\s(.+)", context)
        lines.append(f"- {ref}: Noted and applied: {said.group(1).strip() if said else 'your comment'}")
    return "\n## Replies to comments\n" + "\n".join(lines) + "\n"


def answer(action: dict, context: str) -> str:
    return base_answer(action, context) + ("" if action.get("do") == "bad" else replies(action, context))


CHECKS = {
    "pass": "## Verdict\npass\n\n## Notes\nChecked every claim against the brief and the sources; all hold.\n",
    "fix": "## Verdict\nfix\n\n## Notes\nOne price doesn't match the brief.\n\n## Changes\n- Make the croissant $3.50\n",
    "flag": "## Verdict\nflag\n\n## Notes\nA health claim can't be checked; the user should decide.\n",
}
TASK_RESULT = ("## Result\nVersion from the board's own seat: six items with prices and allergy notes.\n\n"
               "## Needs approval\n- none\n")


def base_answer(action: dict, context: str) -> str:
    if action.get("do") == "bad":
        return "Looks good to me."
    if action.get("do") == "say":
        return action["text"]
    if action.get("do") == "check" or "pass, fix or flag" in context:
        return CHECKS[action.get("verdict", "pass")]
    if "Report in exactly this format" in context:
        return TASK_RESULT
    if "Write the final conclusion" in context:
        return CONCLUSION
    if "sign off; if not, dissent" in context:
        return SIGNOFF if action.get("verdict", "sign-off") == "sign-off" else \
            "## Verdict\ndissent\n\n## Notes\nThe conclusion skips the cost risk.\n"
    return turn_text(action)


def main() -> int:
    agent, args = sys.argv[1], sys.argv[2:]
    cwd = Path.cwd()
    context = (cwd / "CONTEXT.md").read_text(encoding="utf-8") if (cwd / "CONTEXT.md").exists() else ""
    stdin_text = sys.stdin.read() if agent == "codex" else ""
    action = pop_action(agent)
    calls = os.environ.get("FAKE_CALLS")
    if calls:
        with open(calls, "a", encoding="utf-8") as f:
            f.write(json.dumps({"agent": agent, "action": action, "args": args, "cwd": str(cwd),
                                "context": context,
                                "env_has_api_key": any(k in os.environ for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")),
                                "relay_token": os.environ.get("BOARD_RELAY_TOKEN"), "stdin": stdin_text}) + "\n")
    do = action.get("do", "turn")
    if do == "hang":
        time.sleep(action.get("seconds", 5))
    if agent == "claude":
        print(json.dumps({"type": "system", "subtype": "init", "model": "claude-opus-5-5",
                          "apiKeySource": "ANTHROPIC_API_KEY" if do == "apikey" else "none"}))
        if do == "limit":
            print(json.dumps({"type": "rate_limit_event", "rate_limit_info": {
                "status": "rejected", "resetsAt": action.get("resets_at", time.time() + 3600)}}))
            print(json.dumps({"type": "result", "is_error": True, "result": "You've hit your session limit"}))
            return 1
        if do == "crash":
            print(json.dumps({"type": "result", "is_error": True, "result": "Something broke"}))
            return 1
        print(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "WebSearch", "input": {"query": "option B pricing"}}]}}))
        (cwd / "turn.md").write_text(answer(action, context), encoding="utf-8")
        print(json.dumps({"type": "result", "is_error": False, "result": "Wrote turn.md"}))
        return 0
    # codex
    out = Path(args[args.index("-o") + 1])
    print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
    print(json.dumps({"type": "turn.started"}))
    if do == "limit":
        msg = f"You’ve hit your usage limit. Try again at {action.get('reset', '3:33 PM')}."
        print(json.dumps({"type": "error", "message": msg}))
        print(json.dumps({"type": "turn.failed", "error": {"message": msg}}))
        return 1
    if do == "crash":
        print(json.dumps({"type": "error", "message": "stream disconnected"}))
        return 1
    print(json.dumps({"type": "item.completed", "item": {"type": "web_search", "query": "option B pricing"}}))
    out.write_text(answer(action, context), encoding="utf-8")
    print(json.dumps({"type": "turn.completed"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
