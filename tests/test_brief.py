import pytest

from board.brief import Brief, BriefError, validate
from conftest import GOOD_BRIEF


def test_good_brief_passes():
    assert validate(Brief.from_dict(GOOD_BRIEF)).goal.startswith("Choose")


def test_empty_brief_lists_every_missing_field():
    with pytest.raises(BriefError) as e:
        validate(Brief.from_dict({}))
    text = str(e.value)
    for field in ("summary is missing", "goal is missing", "open questions are missing",
                  "decisions so far are missing", "constraints are missing"):
        assert field in text
    assert text.startswith("The brief is too thin")


def test_short_summary_and_vague_goal_say_how_to_fix():
    b = Brief.from_dict(GOOD_BRIEF | {"summary": "Calls get missed.", "goal": "Decide"})
    problems = b.problems()
    assert any("summary is too short" in p for p in problems)
    assert any("goal is too vague" in p for p in problems)


def test_none_yet_is_an_acceptable_answer_for_decisions_and_constraints():
    b = Brief.from_dict(GOOD_BRIEF | {"decisions_so_far": "none yet", "constraints": ["none"]})
    assert b.problems() == []


def test_open_questions_cannot_be_none():
    b = Brief.from_dict(GOOD_BRIEF | {"open_questions": ["none"]})
    assert any("open questions" in p for p in b.problems())


def test_markdown_brief_and_aliases():
    md = """# After-hours calls

## Summary
Acme Plumbing misses after-hours calls; they go to voicemail and a third of callers never call back.

## Goal
Choose one after-hours answering approach.

## Decisions so far
- Budget is fixed

## Open questions
1. Answering service or AI voice agent?
2. Who handles emergencies?

## Constraints
- Under $500 a month
"""
    b = Brief.from_markdown(md)
    assert b.problems() == []
    assert b.open_questions == ["Answering service or AI voice agent?", "Who handles emergencies?"]
    assert Brief.from_dict({"Context": "x", "Questions": "- a\n- b"}).open_questions == ["a", "b"]
