import pytest

from board.turnfmt import FormatError, parse_conclusion, parse_signoff, parse_turn

TURN = """## Position
Option B is the better choice for this team right now.

## Evidence
- Pricing page, checked today.

## Objections
- It needs a phone number port, which takes a week.
- Spanish support costs extra.

## Alternatives
- Option A, if budget grows.

## Open issues
- Who answers emergencies after midnight?

## Agree
no
"""


def test_valid_turn():
    p = parse_turn(TURN, "critic")
    assert p.agree is False
    assert p.open_issues == ["Who answers emergencies after midnight?"]
    assert set(p.sections) >= {"Position", "Evidence", "Objections", "Alternatives", "Open issues", "Agree"}


def test_fenced_and_bold_headings_are_accepted():
    text = "```markdown\n" + TURN.replace("## Agree", "## **Agree**") + "```"
    assert parse_turn(text, "proposer").agree is False


def test_empty_open_issues_and_none_mean_no_issues():
    for body in ("", "none", "- none", "None."):
        text = TURN.replace("- Who answers emergencies after midnight?", body).replace("\nno\n", "\nyes\n")
        p = parse_turn(text, "critic")
        assert p.open_issues == [] and p.agree is True


def test_missing_sections_and_bad_agree_are_reported():
    with pytest.raises(FormatError) as e:
        parse_turn("## Position\nSomething long enough to count.\n\n## Agree\nmaybe\n", "proposer")
    problems = " ".join(e.value.problems)
    assert "'Evidence' section is missing" in problems
    assert "'Agree' section must be just 'yes' or 'no'" in problems


def test_looks_good_is_not_a_turn():
    with pytest.raises(FormatError):
        parse_turn("Looks good to me.", "critic")


def test_critic_needs_two_concrete_points():
    one_point = TURN.replace("- Spanish support costs extra.\n", "").replace("- Option A, if budget grows.", "- none")
    with pytest.raises(FormatError) as e:
        parse_turn(one_point, "critic")
    assert "at least 2" in str(e.value)
    assert parse_turn(one_point, "proposer").agree is False  # the proposer has no minimum


def test_open_issues_must_be_a_list():
    with pytest.raises(FormatError):
        parse_turn(TURN.replace("- Who answers emergencies after midnight?", "Who answers emergencies?"), "critic")


def test_conclusion_and_signoff():
    c = parse_conclusion("## Decision\nPick option B and review in a month.\n\n## Reasoning\nx\n\n## Tradeoffs\nx\n\n"
                         "## Unresolved disagreements\nnone\n\n## Next steps\n- go\n")
    assert c.sections["Decision"].startswith("Pick")
    assert parse_signoff("## Verdict\nSign-off\n\n## Notes\nok\n").verdict == "sign-off"
    assert parse_signoff("## Verdict\ndissent\n\n## Notes\nno\n").verdict == "dissent"
    with pytest.raises(FormatError):
        parse_signoff("## Verdict\nmaybe\n\n## Notes\n")
