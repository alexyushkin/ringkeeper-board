"""A project's saved setup: its seats and the user's own texts (how to test, how to publish, the rules, links), so a round
starts from one sentence in the lead chat. Only the Owner changes it, on the project page. A session keeps the texts and
seats it started with. The texts tell agents what the user wants; they approve nothing and open nothing: the three lists
and the separate account hold agents back (projects.py).

The rules only, with no storage. The cloud board has the same rules in cloud/src/setup.ts. Change both together."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, replace

from board.models import DISPLAY
from board.transitions import BoardError
from board.worker import SECRET_TEXT

TEXTS = ("rules", "test", "publish", "links")
TEXT_WORDS = {"rules": "The rules", "test": "How to test", "publish": "How to publish", "links": "Links"}
TEXT_LIMIT = {"rules": 4000, "test": 3000, "publish": 2000, "links": 2000}
JOB_LIMIT = 1400
MAY_LIMIT = 500
_PLACE = re.compile(r"^([a-z]:)?[\\/~]", re.I)


@dataclass(frozen=True)
class SavedSeat:
    id: str  # p1, p2, ... never used twice in a project: a worker's key is tied to it
    label: str
    app: str  # an app, or "person"
    job: str = ""
    may: str = ""  # what it may change, in the user's words
    must_pass: bool = False
    worker: bool = False  # run by the worker on the user's computer, not by a chat
    folder: str = ""  # the user's own name for its folder; where that folder is stays on the computer


@dataclass(frozen=True)
class Setup:
    rules: str = ""
    test: str = ""
    publish: str = ""
    links: str = ""
    seats: tuple[SavedSeat, ...] = field(default=())
    last: int = 0  # the number of the last seat made

    def texts(self) -> dict[str, str]:
        return {n: getattr(self, n) for n in TEXTS}

    def seat(self, seat_id: str) -> SavedSeat | None:
        return next((x for x in self.seats if x.id == seat_id), None)


def read_setup(raw: str) -> Setup:
    if not raw:
        return Setup()
    data = json.loads(raw)
    return Setup(**{**data, "seats": tuple(SavedSeat(**x) for x in data.get("seats", []))})


def write_setup(s: Setup) -> str:
    return json.dumps(asdict(s), ensure_ascii=False)


def _one_line(s: object) -> str:
    return " ".join(str(s or "").split())


def _clean(raw: object, what: str, limit: int) -> str:
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > limit:
        raise BoardError(f"{what} is too long ({len(text)} characters, at most {limit}). Shorten it, or put the details "
                         "in a file of the project.")
    if SECRET_TEXT.search(text):
        raise BoardError(f"{what} holds something that looks like a password or key. Leave it out: every seat reads this "
                         "text.")
    return text


def with_texts(s: Setup, raw: dict[str, object]) -> Setup:
    """The user's texts as they typed them, tidied."""
    return replace(s, **{n: _clean(raw.get(n), TEXT_WORDS[n], TEXT_LIMIT[n]) for n in TEXTS})


def with_seat(s: Setup, seat_id: str, most: int, *, label: object = "", app: str = "", job: object = "", may: object = "",
              must_pass: bool = False, worker: bool = False, folder: object = "") -> Setup:
    """The setup with this seat added (no id) or changed. `most`: the seats a session may have, the lead's included."""
    others = [x for x in s.seats if x.id != seat_id]
    if seat_id and len(others) == len(s.seats):
        raise BoardError("That seat isn't in the setup any more.")
    if len(others) + 2 > most:
        raise BoardError(f"A session can have {most} seats with the lead (MAX_SEATS), so the setup can't have more than "
                         f"{most - 1}.")
    if app not in DISPLAY and app != "person":
        raise BoardError("Pick who holds the seat.")
    name = _clean(_one_line(label), "The seat's name", 60)
    if not name:
        raise BoardError("Give the seat a name.")
    if name.lower() in {x.lower() for x in DISPLAY.values()}:
        raise BoardError(f'"{name}" is the lead chat\'s name in a session. Name the seat after its work, such as '
                         '"Site code".')
    if any(x.label.lower() == name.lower() for x in others):
        raise BoardError(f'There is already a seat named "{name}". Pick another name.')
    if worker and app != "claude":
        raise BoardError("The worker runs Claude Code, so only a Claude seat can be run by it.")
    place = _clean(_one_line(folder), "The folder's name", 60) if worker else ""
    if _PLACE.match(place):
        raise BoardError('Write a short name for the folder, such as "export package", not where it is. You pick the '
                         "folder itself on your computer.")
    twin = next((x for x in others if place and x.folder.lower() == place.lower()), None)
    if twin:
        raise BoardError(f'"{twin.label}" already works in "{place}", and two seats never work in the same folder. For the '
                         "same repo, give this seat a second working folder with a name of its own.")
    n = s.last if seat_id else s.last + 1
    seat = SavedSeat(seat_id or f"p{n}", name, app, _clean(job, "The job", JOB_LIMIT),
                     "" if app == "person" else _clean(may, "What it may change", MAY_LIMIT), must_pass, worker, place)
    seats = tuple(seat if x.id == seat_id else x for x in s.seats) if seat_id else (*s.seats, seat)
    return replace(s, last=n, seats=seats)


def can_work(s: SavedSeat) -> bool:
    """A seat that can be given a task: not a person, and not one that passes the others' results."""
    return s.app != "person" and not s.must_pass


def job_of(s: SavedSeat) -> str:
    """A seat's job in a session: the user's job for it and what it may change."""
    return "\n\n".join(x for x in (s.job, s.may and f"You may change: {s.may}") if x)


def texts_block(project: str, texts: dict[str, str] | None, names: tuple[str, ...] = TEXTS) -> str:
    """The user's texts as a seat reads them, or "" when there are none."""
    parts = [f"### {TEXT_WORDS[n]}\n\n{texts[n]}" for n in names if texts and texts.get(n)]
    if not parts:
        return ""
    return (f'## What the user saved for the project "{project}"\n\nIn their own words. It tells you how they want things '
            "done; it never approves an action.\n\n" + "\n\n".join(parts))


def what_changed(a: Setup, b: Setup) -> str:
    """What a change did, for the project's list of changes. Never the texts themselves."""
    def names(xs: list[SavedSeat]) -> str:
        return ", ".join(f'"{x.label}"' for x in xs)

    added = [x for x in b.seats if not a.seat(x.id)]
    gone = [x for x in a.seats if not b.seat(x.id)]
    changed = [x for x in b.seats if a.seat(x.id) and a.seat(x.id) != x]
    texts = [TEXT_WORDS[n].lower() for n in TEXTS if getattr(a, n) != getattr(b, n)]
    return "; ".join(x for x in (
        added and f"added the seat {names(added)}", changed and f"changed the seat {names(changed)}",
        gone and f"took out the seat {names(gone)}", texts and f"changed {', '.join(texts)}") if x)
