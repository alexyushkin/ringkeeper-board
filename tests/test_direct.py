"""Who can direct a seat: the shared cases in shared/direct_cases.json must read the same here as on the cloud board
(cloud/test/direct.test.ts)."""

import json
from pathlib import Path

import pytest

from board.direct import Direct, can_direct, direct_words, held_words, is_stricter, parse_direct, read_tags

CASES = json.loads((Path(__file__).parent.parent / "shared" / "direct_cases.json").read_text(encoding="utf-8"))
TEAM = [{"user_id": p["id"], "name": p["name"], "role": p["role"]} for p in CASES["team"]]


@pytest.mark.parametrize("c", CASES["can_direct"], ids=str)
def test_can_direct(c):
    assert can_direct(c["person"], c["role"], Direct(c["mode"], c.get("people") or [])) is c["yes"]


@pytest.mark.parametrize("c", CASES["stricter"], ids=str)
def test_stricter(c):
    assert is_stricter(Direct(c["to"], c.get("to_people") or []), Direct(c["from"], c.get("from_people") or []),
                       [] if c.get("empty_team") else TEAM) is c["yes"]


@pytest.mark.parametrize("c", CASES["words"], ids=str)
def test_words(c):
    assert direct_words(Direct(c["mode"], [2]), "Alexey", c.get("people")) == c["words"]


@pytest.mark.parametrize("c", CASES["held"], ids=str)
def test_held(c):
    assert held_words("Claude Code", Direct(c["mode"], [2]), "Alexey", c.get("people") or [], c["allowed_now"]) == c["text"]


@pytest.mark.parametrize("c", CASES["ask"], ids=str)
def test_a_chat_asks(c):
    got, problem = parse_direct(c["text"], "Alexey", TEAM)
    if c.get("problem"):
        assert got is None and c["problem"] in problem
    else:
        assert (got.mode, got.people) == (c["mode"], c.get("people") or [])


@pytest.mark.parametrize("c", CASES["tags"], ids=str)
def test_tags(c):
    to, mentions, problem = read_tags(c["text"], TEAM, [(s["key"], s["label"]) for s in CASES["tag_seats"]])
    if c.get("problem"):
        assert c["problem"] in problem
    else:
        assert (to, mentions, problem) == (c["to"], c["mentions"], "")
