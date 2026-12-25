"""Command line: `board debate start --brief brief.md`, plus status, show, comment and controls,
and `board run` for the background runner."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from board import action_runner, contexts, debates, worker
from board.agents import ClaudeAgent, CodexAgent
from board.brief import Brief, BriefError
from board.config import Settings
from board.engine import next_step
from board.models import Document
from board import notify
from board.notify import LogNotifier
from board.relay import Relay
from board.runner import Runner
from board.store import Store
from board.transcript import summary_line


def _store(s: Settings) -> Store:
    return Store(s.db_path)


def build_runner(s: Settings, store: Store) -> Runner:
    if s.live_only:  # the user's own chats take every turn: no model logins, no fresh copies
        return Runner(store, s, {}, notify.build(s))
    relay = None
    if s.tools_enabled:
        relay = Relay(store, s)
        relay.start_in_thread()
    agents = {"claude": ClaudeAgent(s), "gpt": CodexAgent(s)}
    return Runner(store, s, agents, notify.build(s), relay=relay)


def _read_brief(path: str) -> Brief:
    text = Path(path).read_text(encoding="utf-8")
    if path.endswith(".json"):
        return Brief.from_dict(json.loads(text))
    return Brief.from_markdown(text)


def _title_from(path: str) -> str:
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return Path(path).stem.replace("-", " ").replace("_", " ").capitalize()


def cmd_start(args, s: Settings) -> int:
    store = _store(s)
    docs = [Document(Path(p).name, Path(p).read_text(encoding="utf-8")) for p in args.doc or []]
    try:
        docs = contexts.for_debate(store, args.context) + docs
    except contexts.ContextError as e:
        print(e, file=sys.stderr)
        return 2
    try:
        d = debates.start_debate(
            store, s, title=args.title or _title_from(args.brief), brief=_read_brief(args.brief),
            origin=args.origin, client=args.client, focus=args.focus or "", documents=docs,
            max_rounds=args.max_rounds, turn_interval=args.interval, turn_timeout=args.timeout,
            claude_effort=args.claude_effort, codex_effort=args.codex_effort)
    except BriefError as e:
        print(e, file=sys.stderr)
        return 2
    except debates.DebateError as e:
        print(e, file=sys.stderr)
        return 2
    print(f"Started debate {d.id}: {d.title}")
    if args.no_wait:
        print("The background runner (`board run`) will pick it up.")
        return 0
    runner = build_runner(s, store)
    final = runner.run_until_done(d.id, on_event=lambda m: print(f"[{datetime.now():%H:%M}] {m}", flush=True))
    path = runner.write_transcript(d.id)
    print(f"\n{summary_line(final)}\nTranscript: {path.resolve()}")
    return 0 if final.status == "done" else 1


def cmd_status(args, s: Settings) -> int:
    store = _store(s)
    d = store.get_debate(args.id)
    if not d:
        print(f"There is no debate with id '{args.id}'.", file=sys.stderr)
        return 2
    turns = store.turns(d.id)
    st = None if d.settings.per_task else next_step(d, turns)
    print(f"{d.id}: {d.title}\nStatus: {summary_line(d)}")
    done = [t for t in turns if t.kind == "turn"]
    if done:
        last = done[-1]
        print(f"Latest: round {last.round}, {last.who} ({last.role}), agree: "
              f"{'yes' if last.agree else 'no'}")
        if last.open_issues:
            print("Open issues:\n" + "\n".join(f"- {i}" for i in last.open_issues))
    if st:
        print(f"Next: {d.name(st.author)} writes the {st.kind if st.kind != 'turn' else st.role + ' turn'}"
              f" (round {st.round}).")
    if d.settings.per_task:
        from board.threads import now_line

        print(now_line(store, d, turns))
    return 0


def cmd_list(args, s: Settings) -> int:
    for d in _store(s).list_debates(args.status):
        print(f"{d.id}  {d.status:<10}  {datetime.fromtimestamp(d.created_at):%Y-%m-%d %H:%M}  {d.title}")
    return 0


def cmd_show(args, s: Settings) -> int:
    store = _store(s)
    if not store.get_debate(args.id):
        print(f"There is no debate with id '{args.id}'.", file=sys.stderr)
        return 2
    runner = Runner(store, s, {}, LogNotifier(s.data_dir / "notifications.log", echo=False))
    print(runner.write_transcript(args.id).read_text(encoding="utf-8"))
    return 0


def _control(fn, message):
    def run(args, s: Settings) -> int:
        try:
            fn(_store(s), args.id, *([args.text] if hasattr(args, "text") else []))
        except debates.DebateError as e:
            print(e, file=sys.stderr)
            return 2
        print(message)
        return 0
    return run


def cmd_resume(args, s: Settings) -> int:
    rc = _control(debates.resume, "Resumed.")(args, s)
    if rc == 0 and args.wait:
        store = _store(s)
        build_runner(s, store).run_until_done(args.id, on_event=lambda m: print(f"[{datetime.now():%H:%M}] {m}"))
    return rc


def cmd_run(args, s: Settings) -> int:
    store = _store(s)
    runner = build_runner(s, store)
    print(f"Runner started. Checking for due debates every {args.poll} seconds. Data: {s.data_dir.resolve()}")
    runner.run_forever(poll=args.poll)
    return 0


def cmd_extend(args, s: Settings) -> int:
    try:
        d = debates.extend(_store(s), s, args.id, args.rounds, args.note)
    except debates.DebateError as e:
        print(e, file=sys.stderr)
        return 2
    print(f"Debate {d.id} now runs up to round {d.settings.max_rounds}. The background runner picks it up.")
    return 0


def cmd_notify_test(args, s: Settings) -> int:
    if not s.ntfy_topic:
        print("Phone notifications are off. Set BOARD_NTFY_TOPIC (see .env.example), then try again.",
              file=sys.stderr)
        return 2
    try:
        notify.NtfyNotifier(s.ntfy_server, s.ntfy_topic, s.ntfy_token).send(
            "Ringkeeper Board is connected",
            "You'll get a message here when a debate finishes or needs you.", link=s.public_url)
    except Exception as e:
        print(f"The test notification did not go through: {e}. Check BOARD_NTFY_SERVER and that this PC is "
              "online.", file=sys.stderr)
        return 1
    print("Sent. It should be on your phone now.")
    return 0


def cmd_serve(args, s: Settings) -> int:
    from board.server import serve

    serve(s)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="board", description="Ringkeeper Board")
    sub = p.add_subparsers(dest="cmd", required=True)

    dp = sub.add_parser("debate", help="start and manage debates").add_subparsers(dest="action", required=True)
    st = dp.add_parser("start", help="start a debate from a brief file (markdown or JSON)")
    st.add_argument("--brief", required=True)
    st.add_argument("--title")
    st.add_argument("--origin", choices=["claude", "gpt"], default="claude",
                    help="which model's chat the problem came from; it proposes first")
    st.add_argument("--client", help="Ringkeeper client whose data the models may read")
    st.add_argument("--focus")
    st.add_argument("--doc", action="append", help="attach a text document (repeatable)")
    st.add_argument("--context", action="append", help="name of a saved context both sides read (repeatable)")
    st.add_argument("--max-rounds", type=int)
    st.add_argument("--interval", type=int, help="seconds between turns")
    st.add_argument("--timeout", type=int, help="seconds one turn may take")
    st.add_argument("--claude-effort")
    st.add_argument("--codex-effort")
    st.add_argument("--no-wait", action="store_true", help="only create it; let `board run` drive it")
    st.set_defaults(fn=cmd_start)

    for name, fn in (("status", cmd_status), ("show", cmd_show)):
        x = dp.add_parser(name)
        x.add_argument("id")
        x.set_defaults(fn=fn)
    ls = dp.add_parser("list")
    ls.add_argument("--status")
    ls.set_defaults(fn=cmd_list)
    cm = dp.add_parser("comment", help="add a note the next turn will read")
    cm.add_argument("id")
    cm.add_argument("text")
    cm.set_defaults(fn=_control(debates.add_comment, "Comment added; the next turn will read it."))
    for name, fn, msg in (("pause", debates.pause, "Paused."), ("stop", debates.stop, "Stopped."),
                          ("finalize", debates.finalize_now, "The next step writes the conclusion.")):
        x = dp.add_parser(name)
        x.add_argument("id")
        x.set_defaults(fn=_control(fn, msg))
    ex = dp.add_parser("extend", help="give a debate more rounds; a finished one continues after its conclusion")
    ex.add_argument("id")
    ex.add_argument("--rounds", type=int, default=1)
    ex.add_argument("--note", default="", help="what the extra rounds should settle")
    ex.set_defaults(fn=cmd_extend)
    rs = dp.add_parser("resume")
    rs.add_argument("id")
    rs.add_argument("--wait", action="store_true", help="drive it here until it ends")
    rs.set_defaults(fn=cmd_resume)

    run = sub.add_parser("run", help="run the background runner only (no web page or chat tools)")
    run.add_argument("--poll", type=int, default=30)
    run.set_defaults(fn=cmd_run)

    sv = sub.add_parser("serve", help="run the board: web page, chat app tools and the runner")
    sv.set_defaults(fn=cmd_serve)

    nt = sub.add_parser("notify-test", help="send a test notification to your phone")
    nt.set_defaults(fn=cmd_notify_test)

    dk = sub.add_parser("desktop", help="run the desktop app: a live-only board on this PC, published with "
                                        "Tailscale (first run opens a setup page)")
    dk.add_argument("--no-tray", action="store_true", help="no tray icon; stop with Ctrl+C")
    dk.set_defaults(fn=lambda a, _s: __import__("board.desktop", fromlist=["main"]).main(
        ["--no-tray"] if a.no_tray else []))

    worker.add_commands(sub)
    action_runner.add_commands(sub)

    args = p.parse_args(argv)
    return args.fn(args, Settings.from_env())


if __name__ == "__main__":
    raise SystemExit(main())
