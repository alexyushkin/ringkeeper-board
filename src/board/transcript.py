"""Render a debate as one readable markdown file: brief, every turn with its tool calls, user notes,
and the conclusion with the other side's sign-off or dissent."""

from __future__ import annotations

import html
from datetime import datetime

from board.brief import Brief
from board.engine import current_result
from board.models import USER_KEY, Comment, Debate, ToolCall, Turn
from board.revision import short_rev
from board.transitions import STATUS_WORDS  # one list of status words, shared with the cloud board


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""


def summary_line(debate: Debate) -> str:
    if debate.status == "flagged":
        return "Waiting for you: " + (debate.wait_reason or "a checker flagged the latest result").rstrip(".")
    if debate.status in ("waiting_limit", "waiting_approval", "flagged") and debate.wait_reason:
        return debate.wait_reason.rstrip(".")  # e.g. "Waiting for the Claude usage limit, next try at 14:30"
    line = STATUS_WORDS.get(debate.status, debate.status)
    if debate.wait_reason and debate.status not in ("done", "stopped", "failed"):
        line += f". {debate.wait_reason}"
    return line


def blocked(store, debate_id: str) -> set[int]:
    """Comments some seat of this session may not read: the files the board writes on disk (the transcript, the Obsidian
    note) leave them out, because a seat can read those with its own tools. The board page shows them."""
    seats = store.bot_seats(debate_id)
    return {c.id for c in store.comments(debate_id) if any(c.is_held(k) for k in seats)}


def render(debate: Debate, turns: list[Turn], comments: list[Comment], calls: list[ToolCall], checks=(),
           notes=(), left_out=(), page=None, tasks=(), keep=str) -> str:
    """`notes` are the board's own lines, as (time, text): for now, "Paused while the PC was asleep". `left_out`:
    comments (by id) a file on disk doesn't repeat, see blocked(). `page`: for the board page, what comes under a
    comment (by id): its status, if not the usual one, and its HTML. `tasks`: the session's tasks, when each has its own line
    of work. `keep`: gets each piece of the board's own HTML, because the page shows all other HTML as plain text."""
    brief = Brief.from_dict(debate.brief)
    out = [f"# {debate.title}\n",
           f"- Status: {summary_line(debate)}",
           f"- Started from: {debate.name(debate.origin)}",
           f"- Client: {debate.client or 'none'}",
           f"- Rounds: up to {debate.settings.max_rounds}" if debate.mode != "tasks" else
           f"- Tasks: up to {debate.settings.max_rounds}"
           + (f" a round, at most {debate.settings.rounds} rounds" if debate.settings.rounds else ""),
           f"- Created: {_when(debate.created_at)}\n"]
    if debate.focus:
        out.append(f"**Focus:** {debate.focus}\n")
    out.append("## Brief\n\n" + brief.to_markdown())

    events: list[tuple[float, str]] = []
    # A result or check is "not current" when its own task has a newer version.
    newest: dict[int | None, str] = {}
    for own in {t.task_id for t in turns} if debate.mode == "tasks" else ():
        res = current_result([t for t in turns if not t.stale and t.task_id == own])
        newest[own] = res.revision if res is not None else ""
    for t in turns:
        current = newest.get(t.task_id, "")
        given = [x.n for x in tasks if x.turn_id == t.id]
        if t.kind == "turn":
            head = f"## Round {t.round}: {t.who} ({t.role})"
        elif t.kind == "conclusion":
            head = f"## Conclusion, written by {t.who}"
        elif t.kind == "signoff":
            head = f"## {t.who}'s sign-off"
        elif t.kind == "task":
            many = f"Tasks {', '.join(map(str, given))}" if given else "A change to the tasks"
            head = f"## {many if debate.settings.per_task and tasks and len(given) != 1 else f'Task {t.round}'}, from {t.who}"
        elif t.kind == "question":
            head = f"## {t.who}'s question in task {t.round}"
        elif t.kind == "answer":
            by = t.sections.get("By") or "You"
            head = (f"## {by} answered the question in task {t.round}" if t.author == USER_KEY
                    else f"## {t.who}'s answer in task {t.round}")
        elif t.kind == "passed":
            head = f"## {t.who} passed the question in task {t.round} to you"
        elif t.kind == "test":
            head = f"## {t.who} tested round {t.round}"
        elif t.kind == "result":
            head = (f"## {t.who}'s result for task {t.round}" + (f", version {short_rev(t.revision)}" if t.revision else "")
                    + (" (not current)" if t.revision and current and t.revision != current else ""))
        elif t.kind == "check":
            verdict = t.sections.get("Verdict", "")
            what = ({"pass": "accepted", "fix": "sent back"}.get(verdict, verdict) if t.author == USER_KEY
                    else {"pass": "passed", "fix": "fix on", "flag": "flagged"}.get(verdict, verdict))
            head = (f"## {t.who}: {what}" + (f" {short_rev(t.revision)}" if t.revision else "")
                    + (" anyway" if t.author == USER_KEY and verdict == "pass" else "")
                    + (" (not current)" if t.revision and current and t.revision != current else "")
                    + (" · checked an older version, so it doesn't count" if t.stale else ""))
        else:
            head = f"## {t.who}'s review of task {t.round}: {t.sections.get('Verdict', '')}"
        if t.superseded:
            head += " (superseded: the debate was extended after it)"
        body = [head, f"_{_when(t.finished_at)}_\n", t.content.strip()]
        mine = [c for c in calls if c.round == t.round and c.author == t.author
                and t.started_at <= c.created_at <= t.finished_at + 1]
        uses = [u for u in t.tool_log if not str(u.get("tool", "")).startswith("mcp__")]
        if mine or uses:
            body.append(keep("\n<details><summary>Tools used</summary>\n"))
            for c in mine:
                flag = "" if c.allowed else " (blocked)"
                body.append(f"- {c.client} / {c.tool}{flag}: {c.args_summary} → {c.result_summary}")
            for u in uses:
                body.append(f"- {u.get('tool')}: {u.get('input', '')}")
            body.append(keep("\n</details>"))
        events.append((t.finished_at, "\n".join(body) + "\n"))
    from board.team import comment_label, comment_status

    by_id = {t.id: t for t in turns}
    for c in comments:  # escaped: a teammate wrote it
        if c.id in left_out:
            continue
        status, under = (page or {}).get(c.id, ("", ""))
        if c.author_id is None:
            head = f"Note from the board ({_when(c.created_at)})"
        else:
            head = f"{comment_label(c)} · {status or comment_status(c, by_id, debate.name)}"
        text = html.escape(" ".join(c.text.split()))
        events.append((c.created_at, f"> **{html.escape(head)}**: {text}\n" + (f"\n{keep(under)}\n" if under else "")))
    for x in checks:  # every write check, allowed or blocked, with the grant it used (escaped: it quotes chats)
        head = (f"{'Write allowed' if x.allowed else 'Write blocked'}: {x.action} on {x.connection} ({x.environment})"
                + (f", approval #{x.grant_id}" if x.grant_id is not None else ""))
        events.append((x.created_at, f"> **{html.escape(head)}** ({_when(x.created_at)}, {x.id}): "
                                     f"{html.escape(x.message)}\n"))
    for at, text in notes:
        events.append((at, f"> _{text}_\n"))
    for _, text in sorted(events, key=lambda e: e[0]):
        out.append(text)
    return "\n".join(out)
