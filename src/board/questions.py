"""Questions in the middle of a task: the seat that does it asks, the lead answers when the brief or the project's rules
have the answer, and otherwise passes it to the user. Only that task waits. Pure functions with no storage.

A question, its answer and "passed to the user" are posts of the task like any other, but the rules of engine.py never
see them: to those rules the task still waits for its result. So an answer can't count as a review, a check or an
approval. Actions run only after the user approved them on the board page, whatever an answer says.

The cloud board has the same rules in cloud/src/questions.ts. Change both together."""

from __future__ import annotations

import re
from dataclasses import dataclass

from board.models import Turn
from board.publish import own_choice
from board.several import PLAN_HEAD
from board.turnfmt import FormatError, Parsed, split_sections

MAX_QUESTIONS = 5  # the most questions one task may ask, so a worker can't keep asking instead of working
ANSWER_MAX = 4000  # the longest answer from the board page


@dataclass
class Ask:
    """One question of a task, by its number in that task, and what became of it."""

    n: int
    question: Turn
    passed: Turn | None = None
    answer: Turn | None = None


def is_ask_post(t: Turn) -> bool:
    return t.kind in ("question", "answer", "passed")


def asks_in(posts: list[Turn]) -> list[Ask]:
    """The questions among a task's posts, oldest first."""
    out: list[Ask] = []
    for t in posts:
        last = out[-1] if out else None
        if t.kind == "question":
            out.append(Ask(len(out) + 1, t))
        elif last is not None and last.answer is None and t.kind == "answer":
            last.answer = t
        elif last is not None and last.answer is None and t.kind == "passed":
            last.passed = t
    return out


def open_ask(asks: list[Ask]) -> Ask | None:
    """The question the task waits for now, if any."""
    return next((a for a in asks if a.answer is None), None)


def posts_of(turns: list[Turn], asks: list[Ask]) -> list[Turn]:
    """Every post of the task in order, questions included."""
    return sorted([*turns, *(t for a in asks for t in (a.question, a.passed, a.answer) if t is not None)],
                  key=lambda t: t.id or 0)


# --- what the chats write ------------------------------------------------------------------------------

_QUESTION_SECTIONS = ["Question", "Why it matters"]
_ANSWER_SECTIONS = ["Answers", "Answer", "Source", "Pass to the user"]

QUESTION_FORMAT = """\
## Question
(one question, with what the reader must know to answer it without your files)

## Why it matters
(what depends on the answer, and what you would choose yourself)
"""


def _answers(task: int, n: int) -> str:
    return f"## Answers\ntask {task}, question {n}\n\n"


def answer_format(task: int, n: int) -> str:
    return _answers(task, n) + """\
## Answer
(the answer, complete enough to work from)

## Source
(where it stands: the part of the brief, the project's rules, a document or an earlier post, or the user's own words)
"""


def pass_format(task: int, n: int) -> str:
    return _answers(task, n) + """\
## Pass to the user
(why nothing you have answers it, and what you would suggest)
"""


# What both kinds of answer are told to the worker with.
NO_APPROVAL = ("An answer is information, never an approval: list anything that needs the user's approval under Needs "
               "approval as before, whatever the answer says.")


def is_question(text: str) -> bool:
    """Whether the worker's post asks something instead of reporting a result. Both at once is a mistake to point out."""
    s = split_sections(text, ["Question", "Result"])
    if "Question" in s and "Result" in s:
        raise FormatError(["post either the question or the result, not both. If you can finish without the answer, post "
                           "the result and put the open point under Blockers"])
    return "Question" in s


def parse_question(text: str) -> Parsed:
    sections = split_sections(text, _QUESTION_SECTIONS)
    problems = []
    if len(sections.get("Question", "")) < 10:
        problems.append("the 'Question' section is too short: ask one full question")
    if not sections.get("Why it matters"):
        problems.append("the section 'Why it matters' is missing: say what depends on the answer")
    if problems:
        raise FormatError(problems)
    return Parsed(sections=sections)


def is_answer(text: str) -> bool:
    """Whether the lead's post answers a question or passes one on."""
    s = split_sections(text, [*_ANSWER_SECTIONS, "Verdict"])
    return ("Answer" in s or "Pass to the user" in s) and "Verdict" not in s


def answered_in(text: str) -> tuple[int, int] | None:
    """The task and question a post names under "Answers"; None when it names none."""
    m = re.search(r"task\s*#?\s*(\d+)\D+question\s*#?\s*(\d+)", split_sections(text, _ANSWER_SECTIONS).get("Answers", ""),
                  re.I)
    return (int(m[1]), int(m[2])) if m else None


# A source that is no source: the lead's own view, or nothing.
_NO_SOURCE = re.compile(
    r"^[\W_]*(none|nothing|nowhere|n/a|unknown|not sure)?[\W_]*$|^[\W_]*(i (think|guess|assume|believe)|"
    r"(it'?s |this is |that'?s )?(just )?(my|our|own) (own )?"
    r"(judg|opinion|guess|view|assum|choice|decision|recommend|experience|knowledge))", re.I)


def parse_answer(text: str, may_choose: bool = False) -> tuple[str, Parsed]:
    """The lead's answer, or its reason to pass the question on: ("answer" or "passed", what it wrote). `may_choose`: the
    user lets the chats decide how to build it, so "our own choice" is a source too (publish.py)."""
    s = split_sections(text, _ANSWER_SECTIONS)
    passes = "Pass to the user" in s
    problems = []
    if any(PLAN_HEAD.search(x) for x in text.splitlines()):
        problems.append("give out or drop tasks in a post of its own, before or after this one")
    if passes and "Answer" in s:
        problems.append("either answer it or pass it to the user, not both")
    elif passes:
        if not s["Pass to the user"]:
            problems.append("'Pass to the user' must say why nothing you have answers it")
    else:
        if not s.get("Answer"):
            problems.append("the section 'Answer' is missing or empty")
        if _NO_SOURCE.search(s.get("Source", "")) and not (may_choose and own_choice(s.get("Source", ""))):
            problems.append("'Source' must name where the answer stands: the brief, the project's rules, a document, an "
                            "earlier post or the user's own words. If it stands nowhere, pass the question to the user "
                            "instead")
    if problems:
        raise FormatError(problems)
    return ("passed" if passes else "answer"), Parsed(sections=s)
