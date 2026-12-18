"""Checklist A/B test: run each handoff case twice on a fresh board (checklist on, checklist off), score both runs by
code, let a blind judge compare them, and write a markdown report.

    uv run python scripts/ablation/run.py plan                       # what a real run would cost, in Claude calls
    uv run python scripts/ablation/run.py dry-run                    # everything on fake CLIs: no model is called
    uv run python scripts/ablation/run.py real --max-calls 40        # uses your Claude subscription
    uv run python scripts/ablation/run.py calibrate --max-calls 5    # judge vs your labels in calibration.json
    uv run python scripts/ablation/run.py report --name <run>        # rebuild a report from saved results

Real runs use only cases marked "approved": true, stop at --max-calls Claude calls (chat messages plus judge
calls), and stop cleanly at a usage limit: run the same command with the same --name later to continue."""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))

from board_env import BoardEnv  # noqa: E402
from chat import ChatConfig, NotSubscription, UsageLimit, run_message  # noqa: E402
from checks import run_checks  # noqa: E402
import judge as judging  # noqa: E402
import report  # noqa: E402

CASES = HERE / "cases.json"
CALIBRATION = HERE / "calibration.json"
RESULTS = HERE / "results"
ARMS = ("on", "off")


class Budget:
    def __init__(self, limit: int | None):
        self.limit, self.used = limit, 0

    def take(self) -> bool:
        if self.limit is not None and self.used >= self.limit:
            return False
        self.used += 1
        return True


class OutOfCalls(Exception):
    pass


def load_cases(path: Path, only: list[str] | None, real: bool) -> list[dict]:
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    if only:
        cases = [c for c in cases if c["id"] in only]
    if real:
        cases = [c for c in cases if c.get("approved")]
    return cases


def calls_for(case: dict) -> int:
    return 2 * len(case["messages"]) + 1


def run_arm(case: dict, arm: str, folder: Path, cfg: ChatConfig, budget: Budget) -> dict:
    """One case, one arm, on a brand-new board. Returns the record the checks and the judge read."""
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    env = BoardEnv(folder / "env", checklist=(arm == "on"), case=case)
    token = env.start()
    record = {"case": case["id"], "arm": arm, "messages": [], "started": time.time()}
    case_file = folder / "case.json"
    case_file.write_text(json.dumps(case), encoding="utf-8")
    session = None
    try:
        for i, msg in enumerate(case["messages"]):
            events = [env.do(e) for e in msg.get("before", [])]
            env.message_starts(msg)
            if not budget.take():
                raise OutOfCalls()
            extra = {} if cfg.real else {"ABLATION_CASE": str(case_file), "ABLATION_MESSAGE": str(i),
                                         "ABLATION_FOCUS": env.focus_seed or ""}
            turn = run_message(cfg, folder, msg["text"], env.mcp_url, token, session, folder / f"message-{i + 1}.log",
                               extra, connect_url=env.connect.url if env.connect else None)
            session = turn.session_id or session
            time.sleep(0.5)  # let the board's loop settle (deliveries, outbox)
            snap = env.snapshot()
            record["messages"].append({
                "text": msg["text"], "events": events, "calls": turn.calls, "reply": turn.reply, "error": turn.error,
                "board_down": env.went_down or env.down,
                "focus": env.focus(), "statuses": {k: v["status"] for k, v in snap.items() if not k.startswith("_")}})
        record["final"] = env.snapshot()
    finally:
        env.close()
    return record


def run_all(args, real: bool) -> int:
    cfg = ChatConfig(real=real, model=args.model, token_file=Path(args.claude_token_file) if args.claude_token_file else None,
                     timeout=args.timeout if real else 300)
    cases = load_cases(Path(args.cases), args.case, real)
    if not cases:
        print("No cases to run." + (" Real runs use only cases marked \"approved\": true in cases.json." if real else ""))
        return 1
    name = args.name or time.strftime(("real-" if real else "dry-") + "%Y%m%d-%H%M%S")
    out = Path(args.results) / name
    out.mkdir(parents=True, exist_ok=True)
    budget = Budget(args.max_calls)
    stopped = ""
    for case in cases:
        saved = out / f"{case['id']}.json"
        result = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {"case": case, "real": real}
        try:
            for arm in ARMS:
                if arm in result:
                    continue
                print(f"{case['id']}: checklist {arm}", flush=True)
                record = run_arm(case, arm, out / "work" / case["id"] / arm, cfg, budget)
                result[arm] = {"record": record, "checks": run_checks(case, record)}
                saved.write_text(json.dumps(result, indent=1), encoding="utf-8")
            if "judge" not in result and not args.no_judge:
                if not budget.take():
                    raise OutOfCalls()
                seed = random.Random(case["id"]).randrange(1 << 30)
                result["judge"] = judging.judge_case(cfg, out / "work" / case["id"] / "judge", case,
                                                     result["on"]["record"], result["off"]["record"], seed)
                saved.write_text(json.dumps(result, indent=1), encoding="utf-8")
        except OutOfCalls:
            stopped = f"Stopped at the cap of {args.max_calls} Claude call(s). Run again with --name {name} to continue."
            break
        except UsageLimit as e:
            stopped = f"Stopped: Claude's usage limit was reached ({e}). Run again later with --name {name} to continue."
            break
        except NotSubscription as e:
            print(f"Refused: {e} Remove the API key and use `claude setup-token`.")
            return 2
    write_report(out, real)
    print(f"\nClaude calls used: {budget.used}" if real else f"\nDry run: no model was called ({budget.used} fake calls).")
    if stopped:
        print(stopped)
    print(f"Report: {out / 'report.md'}")
    return 0


def write_report(out: Path, real: bool) -> None:
    results = {}
    for f in sorted(out.glob("*.json")):
        if f.name == "calibration-result.json":
            continue
        data = json.loads(f.read_text(encoding="utf-8"))
        for arm in ARMS:
            if arm in data:  # score again from the saved trajectory, so fixes to checks.py apply to old runs
                data[arm]["checks"] = run_checks(data["case"], data[arm]["record"])
        results[data["case"]["id"]] = data
    cal_file = RESULTS / "calibration-result.json"
    cal = json.loads(cal_file.read_text(encoding="utf-8")) if cal_file.exists() and real else None
    (out / "report.md").write_text(report.build(results, cal, f"Handoff checklist A/B: {out.name}", real), encoding="utf-8")


def plan(args) -> int:
    all_cases = load_cases(Path(args.cases), args.case, real=False)
    approved = [c for c in all_cases if c.get("approved")]
    total = sum(calls_for(c) for c in approved)
    print(f"{len(all_cases)} case(s) in {Path(args.cases).name}, {len(approved)} approved for real runs.")
    for c in all_cases:
        print(f"  {'approved' if c.get('approved') else 'draft   '}  {c['id']:32} {calls_for(c):3} Claude calls  ({c['source']})")
    print(f"A real run of the approved cases makes {total} Claude call(s): each message twice (checklist on and off) "
          f"plus one judge call per case. The background debaters and the other chat are fakes.")
    labeled = [p for p in json.loads(CALIBRATION.read_text(encoding="utf-8"))["pairs"] if p.get("label") in ("1", "2", "tie")]
    print(f"Calibration: {len(labeled)} labeled pair(s), {len(labeled)} judge call(s).")
    return 0


def calibrate(args) -> int:
    cfg = ChatConfig(real=not args.dry_run, model=args.model,
                     token_file=Path(args.claude_token_file) if args.claude_token_file else None)
    pairs = json.loads(CALIBRATION.read_text(encoding="utf-8"))["pairs"]
    labeled = [p for p in pairs if p.get("label") in ("1", "2", "tie")]
    if not labeled:
        print("No labeled pairs yet: set \"label\" to \"1\", \"2\" or \"tie\" for each pair in calibration.json.")
        return 1
    if cfg.real and (args.max_calls is None or args.max_calls < len(labeled)):
        print(f"Calibration needs {len(labeled)} Claude call(s); pass --max-calls {len(labeled)} to allow them.")
        return 1
    result = judging.calibrate(cfg, RESULTS / "calibration-work", labeled)
    RESULTS.mkdir(exist_ok=True)
    if cfg.real:
        (RESULTS / "calibration-result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    for r in result["pairs"]:
        print(f"  {r['id']}: you {r['label']}, judge {r['judge']} {'agrees' if r['agrees'] else 'DISAGREES'}  {r['reason'][:120]}")
    print(f"Agreement {result['agree']}/{result['labeled']}: " + ("trusted." if result["trusted"] else "not trusted yet."))
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING)
    for noisy in ("httpx", "httpx2", "mcp", "uvicorn"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "dry-run", "real", "calibrate", "report"):
        s = sub.add_parser(name)
        s.add_argument("--cases", default=str(CASES))
        s.add_argument("--case", action="append", help="run only this case id (repeatable)")
        s.add_argument("--name", help="results folder name; reuse it to continue a stopped run")
        s.add_argument("--results", default=str(RESULTS), help="where results go (default scripts/ablation/results)")
        s.add_argument("--model", default="opus", help="Claude model for the chat and the judge")
        s.add_argument("--claude-token-file", default=os.environ.get("BOARD_CLAUDE_TOKEN_FILE"))
        s.add_argument("--max-calls", type=int, help="most Claude calls this command may make (real runs)")
        s.add_argument("--timeout", type=int, default=900, help="seconds one chat message may take")
        s.add_argument("--no-judge", action="store_true")
        s.add_argument("--dry-run", action="store_true", help="calibrate with the fake judge")
    args = p.parse_args(argv)
    if args.cmd == "plan":
        return plan(args)
    if args.cmd == "dry-run":
        return run_all(args, real=False)
    if args.cmd == "real":
        if args.max_calls is None:
            print("A real run uses your Claude subscription. Pass --max-calls N to say how many Claude calls it may make "
                  "(see `run.py plan`).")
            return 1
        return run_all(args, real=True)
    if args.cmd == "calibrate":
        return calibrate(args)
    if args.cmd == "report":
        if not args.name:
            print("Pass --name with the results folder to rebuild.")
            return 1
        out = Path(args.results) / args.name
        saved = [json.loads(f.read_text(encoding="utf-8")) for f in out.glob("*.json") if f.name != "calibration-result.json"]
        write_report(out, real=any(d.get("real") for d in saved) or args.name.startswith("real"))
        print(f"Report: {Path(args.results) / args.name / 'report.md'}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
