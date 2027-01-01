"""Parse what a model wrote. Turns, conclusions and sign-offs each have fixed markdown sections
so the runner can read them; anything that does not fit is rejected and retried once."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from board.revision import REVISION_RE

TURN_SECTIONS = ["Position", "Evidence", "Objections", "Alternatives", "Open issues", "Agree"]
CONCLUSION_SECTIONS = ["Decision", "Reasoning", "Tradeoffs", "Unresolved disagreements", "Next steps"]
SIGNOFF_SECTIONS = ["Verdict", "Notes"]

CRITIC_MIN_POINTS = 2

# Any turn may end with this section; it is required when a team comment is addressed to that side.
REPLIES = "Replies to comments"
REPLY_LINE = re.compile(r"^\s*(?:[-*+]\s+)?\**\[?c(\d+)\]?\**\s*[:\-\u2013\u2014]\s*(\S.{2,})$", re.I)

NONE_RE = re.compile(r"^\s*(none|none\.|nothing|n/a|no open issues\.?|-)\s*$", re.I)
NONE_LEAD_RE = re.compile(r"^\s*(none|nothing|n/a)\b(?!\s+of\b)", re.I)


class FormatError(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems))


@dataclass
class Parsed:
    sections: dict[str, str]
    agree: bool | None = None
    open_issues: list[str] = field(default_factory=list)
    verdict: str | None = None  # sign-off | dissent
    revision: str = ""  # a check: the version id it names in "Checked" ("" when it names none)


def _clean(text: str) -> str:
    text = text.strip().lstrip("﻿")
    # A model may wrap the whole answer in a code fence.
    m = re.match(r"^```[a-zA-Z]*\s*\n(.*)\n```\s*$", text, re.S)
    return m.group(1) if m else text


def split_sections(text: str, names: list[str]) -> dict[str, str]:
    wanted = {n.lower(): n for n in [*names, REPLIES]}
    found: dict[str, list[str]] = {}
    current: str | None = None
    for line in _clean(text).splitlines():
        m = re.match(r"^\s*#{1,4}\s+\**(.+?)\**\s*:?\s*$", line)
        if m and m.group(1).strip().lower() in wanted:
            current = wanted[m.group(1).strip().lower()]
            found.setdefault(current, [])
            continue
        if current is not None:
            found[current].append(line)
    return {k: "\n".join(v).strip() for k, v in found.items()}


def bullets(text: str) -> list[str]:
    items: list[str] = []
    for line in text.splitlines():
        m = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(.+)$", line)
        if m:
            item = m.group(1).strip()
            if not NONE_RE.match(item):
                items.append(item)
        elif items and line.startswith(("  ", "\t")) and line.strip():
            items[-1] += " " + line.strip()
    return items


def _missing(sections: dict[str, str], names: list[str]) -> list[str]:
    return [f"the '{n}' section is missing" for n in names if n not in sections]


def parse_turn(text: str, role: str) -> Parsed:
    sections = split_sections(text, TURN_SECTIONS)
    problems = _missing(sections, TURN_SECTIONS)
    agree: bool | None = None
    if "Agree" in sections:
        word = sections["Agree"].strip().strip("*`").split()[:1]
        answer = word[0].lower().strip(".:") if word else ""
        if answer in ("yes", "no"):
            agree = answer == "yes"
        else:
            problems.append("the 'Agree' section must be just 'yes' or 'no'")
    open_issues: list[str] = []
    if "Open issues" in sections:
        body = sections["Open issues"]
        open_issues = bullets(body)
        stray = [ln for ln in body.splitlines()
                 if ln.strip() and not NONE_RE.match(ln) and not re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", ln)
                 and not ln.startswith(("  ", "\t"))]
        if stray:
            problems.append("the 'Open issues' section must be a bullet list, or empty if there are none")
    if "Position" in sections and len(sections["Position"]) < 20:
        problems.append("the 'Position' section is empty or too short")
    if role == "critic" and not problems:
        points = len(bullets(sections.get("Objections", ""))) + len(bullets(sections.get("Alternatives", "")))
        if points < CRITIC_MIN_POINTS:
            problems.append(
                f"as the critic you must name at least {CRITIC_MIN_POINTS} concrete weaknesses, risks or better "
                "alternatives as bullet points under 'Objections' or 'Alternatives', each backed by evidence or "
                f"a specific example (found {points})"
            )
    if problems:
        raise FormatError(problems)
    return Parsed(sections=sections, agree=agree, open_issues=open_issues)


def parse_conclusion(text: str) -> Parsed:
    sections = split_sections(text, CONCLUSION_SECTIONS)
    problems = _missing(sections, CONCLUSION_SECTIONS)
    if "Decision" in sections and len(sections["Decision"]) < 20:
        problems.append("the 'Decision' section is empty or too short")
    if problems:
        raise FormatError(problems)
    return Parsed(sections=sections)


def parse_signoff(text: str) -> Parsed:
    sections = split_sections(text, SIGNOFF_SECTIONS)
    problems = _missing(sections, SIGNOFF_SECTIONS)
    verdict = None
    if "Verdict" in sections:
        v = sections["Verdict"].strip().strip("*`").lower()
        if v.startswith(("sign-off", "sign off", "signoff", "agree")):
            verdict = "sign-off"
        elif v.startswith(("dissent", "disagree")):
            verdict = "dissent"
        else:
            problems.append("the 'Verdict' section must be 'sign-off' or 'dissent'")
    if problems:
        raise FormatError(problems)
    return Parsed(sections=sections, verdict=verdict)


# --- task mode: one chat assigns and reviews, the other does the work -----------------------------

TASK_SECTIONS = ["Task", "Context", "Acceptance criteria", "Limits"]
# Publishing without the user (publish.py): the lead's decision in its review, and what the worker says came of it.
APPROVE = "Approve publishing"
PUBLISHED = "Published"
RESULT_SECTIONS = ["Result", PUBLISHED, "Evidence", "Artifacts", "Blockers", "Needs approval"]
REVIEW_SECTIONS = ["Verdict", "Notes", APPROVE, "Task", "Context", "Acceptance criteria", "Limits"]
REVIEW_VERDICTS = ("accept", "revise", "stop")


def parse_task(text: str) -> Parsed:
    sections = split_sections(text, TASK_SECTIONS)
    problems = _missing(sections, ["Task", "Acceptance criteria"])
    if "Task" in sections and len(sections["Task"]) < 20:
        problems.append("the 'Task' section is too short: say exactly what to do")
    if "Acceptance criteria" in sections and not bullets(sections["Acceptance criteria"]):
        problems.append("'Acceptance criteria' needs at least one bullet the result can be checked against")
    if problems:
        raise FormatError(problems)
    return Parsed(sections=sections)


def parse_result(text: str) -> Parsed:
    sections = split_sections(text, RESULT_SECTIONS)
    problems = _missing(sections, ["Result", "Needs approval"])
    if "Result" in sections and len(sections["Result"]) < 20:
        problems.append("the 'Result' section is too short: say what was done and what came out")
    if problems:
        raise FormatError(problems)
    # Anything listed under "Needs approval" waits for the user on the board page. A bullet that only says
    # "none", even with an explanation after it ("none (drafts only)"), asks for nothing.
    asks = [b for b in bullets(sections.get("Needs approval", "")) if not NONE_LEAD_RE.match(b)]
    return Parsed(sections=sections, open_issues=asks)


def parse_review(text: str) -> Parsed:
    sections = split_sections(text, REVIEW_SECTIONS)
    problems = _missing(sections, ["Verdict", "Notes"])
    verdict = None
    if "Verdict" in sections:
        word = sections["Verdict"].strip().strip("*`").split()[:1]
        verdict = word[0].lower().strip(".:") if word else ""
        if verdict not in REVIEW_VERDICTS:
            problems.append("'Verdict' must be accept, revise or stop")
    if verdict == "revise" and len(sections.get("Notes", "")) < 20:
        problems.append("a 'revise' verdict needs 'Notes' saying exactly what to change")
    if sections.get("Task") and verdict == "accept":
        try:
            parse_task(text_of(sections, TASK_SECTIONS))
        except FormatError as e:
            problems += [f"next task: {p}" for p in e.problems]
    if problems:
        raise FormatError(problems)
    return Parsed(sections=sections, verdict=verdict)


# --- the review flow: a seat that must pass results checks each result before the lead sees it ---------------

CHECK_SECTIONS = ["Checked", "Verdict", "Notes", "Changes"]
CHECK_VERDICTS = ("pass", "fix", "flag")


def parse_check(text: str) -> Parsed:
    """A checker's verdict: pass (it may go on), fix (exact changes), or flag (the user should look at it)."""
    sections = split_sections(text, CHECK_SECTIONS)
    problems = _missing(sections, ["Verdict", "Notes"])
    verdict = ""
    if "Verdict" in sections:
        v = sections["Verdict"].strip().strip("*`").lower()
        verdict = "flag" if v.startswith("flag") else (v.split() or [""])[0].strip(".:")
        if verdict not in CHECK_VERDICTS:
            problems.append("'Verdict' must be pass, fix or flag")
    revision = ""
    if sections.get("Checked", "").strip():
        m = REVISION_RE.search(sections["Checked"])
        if m:
            revision = m.group(0)
        else:
            problems.append("'Checked' must be the version id the board gave you, like v2-1a2b3c4d5e6f")
    if len(sections.get("Notes", "").strip()) < 10:
        problems.append("'Notes' must say what you checked and found")
    changes = bullets(sections.get("Changes", ""))
    if verdict == "fix" and not changes:
        problems.append("a 'fix' verdict needs 'Changes' with at least one exact change, one per line")
    if problems:
        raise FormatError(problems)
    sections.pop("Checked", None)
    return Parsed(sections={**sections, "Verdict": verdict}, verdict=verdict,
                  open_issues=changes if verdict == "fix" else [], revision=revision)


def text_of(sections: dict[str, str], names: list[str]) -> str:
    return "\n\n".join(f"## {n}\n{sections[n]}" for n in names if sections.get(n))


def replies_in(text: str) -> set[int]:
    """The comment ids a turn answered under "Replies to comments": one line each, like "- c12: the answer"."""
    body = split_sections(text, []).get(REPLIES, "")
    out: set[int] = set()
    for line in body.splitlines():
        m = REPLY_LINE.match(line)
        if m and not NONE_RE.match(m.group(2)):
            out.add(int(m.group(1)))
    return out
