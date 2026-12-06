"""The handoff brief: what the calling chat (or the user) hands the debaters.

A thin brief makes for a shallow debate, so validation says exactly what is missing and how to fix
it. The calling chat model reads these messages and retries, so they are written for it."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

NONE_WORDS = {"none", "none yet", "nothing yet", "n/a", "no", "nothing"}

FIELDS = {
    "summary": "Summary",
    "goal": "Goal",
    "decisions_so_far": "Decisions so far",
    "open_questions": "Open questions",
    "constraints": "Constraints",
}

_ALIASES = {
    "summary": "summary", "context": "summary", "background": "summary",
    "goal": "goal", "goals": "goal", "objective": "goal",
    "decisions so far": "decisions_so_far", "decisions": "decisions_so_far",
    "decided so far": "decisions_so_far", "decisions_so_far": "decisions_so_far",
    "open questions": "open_questions", "questions": "open_questions", "open_questions": "open_questions",
    "constraints": "constraints", "limits": "constraints",
}

MIN_SUMMARY = 80
MIN_GOAL = 15


@dataclass
class Brief:
    summary: str = ""
    goal: str = ""
    decisions_so_far: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, data: dict) -> Brief:
        def as_list(v) -> list[str]:
            if v is None:
                return []
            if isinstance(v, str):
                return _items(v)
            return [str(x).strip() for x in v if str(x).strip()]

        norm = {(_ALIASES.get(str(k).strip().lower(), str(k))): v for k, v in (data or {}).items()}
        return cls(
            summary=str(norm.get("summary") or "").strip(),
            goal=str(norm.get("goal") or "").strip(),
            decisions_so_far=as_list(norm.get("decisions_so_far")),
            open_questions=as_list(norm.get("open_questions")),
            constraints=as_list(norm.get("constraints")),
        )

    @classmethod
    def from_markdown(cls, text: str) -> Brief:
        """Read a brief written as markdown with one heading per field."""
        sections: dict[str, list[str]] = {}
        current: str | None = None
        for line in text.splitlines():
            m = re.match(r"^\s*#{1,6}\s+(.+?)\s*:?\s*$", line)
            if m and m.group(1).strip().lower() in _ALIASES:
                current = _ALIASES[m.group(1).strip().lower()]
                sections.setdefault(current, [])
                continue
            if current:
                sections[current].append(line)
        data = {k: "\n".join(v).strip() for k, v in sections.items()}
        brief = cls.from_dict(data)
        brief.summary = data.get("summary", "").strip()
        brief.goal = data.get("goal", "").strip()
        return brief

    def problems(self) -> list[str]:
        """Everything that makes this brief too thin, in plain words. Empty means it is fine."""
        out: list[str] = []
        if not self.summary:
            out.append("summary is missing: describe the problem and what has happened so far, "
                       "in a few sentences, so someone new could follow it.")
        elif len(self.summary) < MIN_SUMMARY:
            out.append(f"summary is too short ({len(self.summary)} characters): give at least "
                       f"{MIN_SUMMARY} characters of background, including what the problem is and why it matters.")
        if not self.goal:
            out.append("goal is missing: say what the debate should decide or produce, in one or two sentences.")
        elif len(self.goal) < MIN_GOAL:
            out.append("goal is too vague: say what a good outcome looks like, for example "
                       "'Pick one of the three pricing options and explain why'.")
        if not self.open_questions or _only_none(self.open_questions):
            out.append("open questions are missing: list at least one question the debate should answer.")
        if not self.decisions_so_far:
            out.append("decisions so far are missing: list what is already settled and should not be "
                       "re-argued, or write 'none yet'.")
        if not self.constraints:
            out.append("constraints are missing: list limits the answer must respect (budget, deadline, "
                       "tools, policies), or write 'none'.")
        return out

    def to_markdown(self) -> str:
        def bullets(items: list[str]) -> str:
            return "\n".join(f"- {i}" for i in items) if items else "- none"

        return (
            f"### Summary\n\n{self.summary}\n\n### Goal\n\n{self.goal}\n\n"
            f"### Decisions so far\n\n{bullets(self.decisions_so_far)}\n\n"
            f"### Open questions\n\n{bullets(self.open_questions)}\n\n"
            f"### Constraints\n\n{bullets(self.constraints)}\n"
        )


def _items(text: str) -> list[str]:
    """Bullet or numbered lines become items; a plain paragraph becomes one item."""
    lines = [ln.rstrip() for ln in text.strip().splitlines() if ln.strip()]
    items: list[str] = []
    for ln in lines:
        m = re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$", ln)
        if m:
            items.append(m.group(1).strip())
        elif items and ln.startswith((" ", "\t")):
            items[-1] += " " + ln.strip()
        else:
            items.append(ln.strip())
    return [i for i in items if i]


def _only_none(items: list[str]) -> bool:
    return all(i.strip().strip(".").lower() in NONE_WORDS for i in items)


class BriefError(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__(format_problems(problems))


def format_problems(problems: list[str]) -> str:
    lines = ["The brief is too thin to start a good debate. Fix these and try again:"]
    lines += [f"- {p}" for p in problems]
    return "\n".join(lines)


def validate(brief: Brief) -> Brief:
    problems = brief.problems()
    if problems:
        raise BriefError(problems)
    return brief
