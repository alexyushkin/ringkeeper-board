"""Publishing without the user: the Owner lets the lead of one task session approve publishing by itself, with a button on
the board page ("Decide without me"). Pure functions with no storage; task_flow.py uses them when the lead accepts.

Only the Owner turns it on, per session or as the start value of new ones, and only on the page: no tool, post or comment
does. It covers publishing what the session builds and nothing else. A result that also asks for something else (money,
messages to people, deleting, access, real data) waits for the user as a whole, and so does the next publish after one
that failed. The board reads what the worker wrote, so it can't see what really gets published: the lead has to check.

The approval is a grant like any other, for one result version, with the lead's name on it and no user.

The cloud board has the same rules in cloud/src/publish.ts. Change both together."""

from __future__ import annotations

import re

from board.grants import Grant
from board.turnfmt import APPROVE, PUBLISHED, split_sections

# "Publish version 63 once, keeping sending off". Also "**Deploy** ..." and "- publish: ...".
_PUBLISH = re.compile(r"^[\W_]*(?:re-?)?(?:publish|deploy)\b", re.I)
_STEPS = (r"send|e-?mail|text|message|call|notify|invite|contact|announce|post|share|delete|remove|erase|wipe|drop|reset|clear|"
          r"pay|buy|purchase|order|charge|refund|subscribe|upgrade|renew|grant|revoke|allow|change|update|correct|fix|edit|set|"
          r"turn|switch|enable|disable|activate|start|launch|run|apply|create|add|insert|import|load|fill|seed|write|overwrite|"
          r"replace|merge|move|copy|sync|transfer|rotate")
# What it says it leaves alone isn't a step. "I will not press the button, fill the list" goes on over a comma; "without
# changing data", "keeping sending off" and "not version 2" end at one, so what comes after it is read.
_LEFT = re.compile(
    rf"\b(?:not|never|don't|doesn't|won't)\s+(?:{_STEPS}|press|click|touch|use|open)\b(?:(?!\b(?:and|then|but|also|plus)\b)[^;.])*"
    r"|\b(?:without|keeping|leaving|not|no|never|nothing|don't|doesn't|won't)\b(?:(?!\b(?:and|then|but|also|plus)\b)[^,;.])*",
    re.I)
# A second step in the same line that isn't publishing: "Publish version 3 and email the customers".
_ALSO = re.compile(
    rf"(?:\b(?:and|then|also|plus|but)\b|[,;.&+])\s*(?:(?:then|also|i|we|will|i'll|we'll)\s+)*(?:{_STEPS})\b"
    r"|\b(?:migrat|backfill)\w*", re.I)
# Publishing something to people is contacting them, not putting a version live: "Publish the newsletter".
_TO_PEOPLE = re.compile(r"^[\W_]*(?:re-?)?(?:publish|deploy)\w*[\W_]+(?:(?!version\b)[\w'-]+\s+){0,3}?(?:campaigns?|ads?|adverts?|"
                        r"newsletters?|e-?mails?|sms|messages?|posts?|listings?|announcements?)\s*(?:$|[,;.:!]|(?:to|on|in|for|"
                        r"now|once|today)\b)", re.I)

LEAD = ", the lead"


def is_publish(ask: str) -> bool:
    """Whether a line under "Needs approval" asks to publish, and for nothing else."""
    ask = ask.replace("\u2019", "'")
    return bool(_PUBLISH.search(ask)) and not _TO_PEOPLE.search(ask) and not _ALSO.search(_LEFT.sub(" ", ask))


def only_publishes(asks: list[str]) -> bool:
    return bool(asks) and all(is_publish(x) for x in asks)


def lead_name(name: str) -> str:
    """Who approved, as the record and the pages show it."""
    return f"{name}{LEAD}"


def by_lead(g: Grant) -> bool:
    """Whether the lead approved it, not a person."""
    return g.state == "granted" and g.granted_by_user is None and g.granted_by.endswith(LEAD)


def approve_in(text: str) -> bool | None:
    """The lead's decision under "Approve publishing": yes, ask the user, or None when it says neither."""
    from board.several import PLAN_SECTIONS
    from board.turnfmt import REVIEW_SECTIONS

    return _yes_no(split_sections(text, ["Reviewed", *REVIEW_SECTIONS, *PLAN_SECTIONS]).get(APPROVE, ""), "ask")


def published_in(text: str) -> bool | None:
    """What the worker says about the publish under "Published": yes, no, or None when it says neither."""
    from board.turnfmt import RESULT_SECTIONS

    return _yes_no(split_sections(text, RESULT_SECTIONS).get(PUBLISHED, ""), "no")


def _yes_no(words: str, no: str) -> bool | None:
    m = re.match(rf"[\W_]*(yes|{no})\b", words, re.I)
    return None if m is None else m[1].lower() == "yes"


def own_choice(source: str) -> bool:
    """Whether an answer's source is the two chats' own choice, which the user allows with the same button."""
    return bool(re.match(r"[\W_]*our own choice\b", source, re.I))


# --- what the chats read -----------------------------------------------------------------------------

APPROVE_FORMAT = f"""\
## {APPROVE}
(only with accept: yes, or "ask the user" and why)

"""

PUBLISHED_FORMAT = f"""\
## {PUBLISHED}
(yes or no: whether it is live now, and what you saw when you looked)

"""

FAILED_BEFORE = ("The last publish you approved didn't work, so this one waits for the user. Once they have approved it on the "
                 "board page, you can approve the next ones again.")
NOT_ONLY = ("It asks for more than publishing, or for a publish in words the board can't be sure of, so if you accept, the "
            "board asks the user about the whole list. To keep the publish from waiting, send it back and ask for the publish "
            "on a line of its own that starts with \"Publish\", with the rest left for a later result.")
PROGRAM = ("It asks to publish, but the worker program on the user's computer never publishes by itself, so if you accept, the "
           "board asks the user. To publish without them, give that as a task to a seat held by a chat that can do it.")
ASKS_YOU = ("It asks to publish this version, and the user lets you decide. If you accept, say under \"Approve publishing\" "
            "whether it goes live. With yes the worker publishes at once, without the user.")
NEEDS_ONE = (f"this result asks to publish, and the user lets you decide. Add \"## {APPROVE}\" with yes, or with \"ask the "
             "user\" and why")
NEEDS_REPORT = f"you had the OK to publish, so add \"## {PUBLISHED}\" with yes or no, and what you saw when you looked"

LEAD_RULE = ("The user turned on \"Decide without me\" for this session, so you approve publishing what it builds. Say yes "
             "only after you checked the result yourself, when the line asks for nothing but publishing it, and when there is a "
             "way back to the version before. Anything that spends money, contacts people, deletes, changes access or changes "
             "real data is the user's: answer \"ask the user\".")
WORKER_RULE = ("The user lets the lead approve publishing in this session, so a publish doesn't wait for the user. Put it "
               "under Needs approval as one line that starts with \"Publish\" and names the version. Don't mix it with "
               "anything else there: a list with another step in it waits for the user as a whole, so ask for the publish "
               "first and for the rest in a later result. Write only steps there, not what you leave alone.")
OWN_CHOICE = ("The user wants you two to decide how to build it. If the question is only about that, choose what fits the goal "
              "best, and write \"our own choice\" under Source. Pass on what only the user can know or decide: money, people, "
              "deleting, access, real data.")
