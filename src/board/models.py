"""Plain data records. The store turns them into rows and back."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from board.direct import Direct

Author = str  # a seat key: "claude", "gpt" or "grok" for a session's first seat of each app, "s2"... for more
Status = Literal["open", "running", "waiting_limit", "waiting_approval", "in_review", "flagged", "paused", "finalizing",
                 "done", "stopped", "failed"]
TurnKind = Literal["turn", "conclusion", "signoff", "task", "result", "review", "check", "question", "answer", "passed",
                   "test"]
SeatKind = Literal["chat", "code", "agent", "headless", "person"]

AUTHORS: tuple[str, ...] = ("claude", "gpt", "grok")
DISPLAY = {"claude": "Claude", "gpt": "ChatGPT", "grok": "Grok"}
# The apps the board can run itself (`claude -p`, `codex exec`): background debates, stand-ins, seats that run on
# their own. Not Grok: only the user's own Grok chats hold a Grok seat.
BACKGROUND_APPS: tuple[str, ...] = ("claude", "gpt")
# The author of the user's own pass or send-back from the board page (Accept anyway, Send back).
USER_KEY = "user"


def other(author: str) -> str:
    """The app of the other chat when the user names none: Claude and ChatGPT pick each other, Grok picks Claude."""
    return "gpt" if author == "claude" else "claude"


def is_grok(said: str) -> bool:
    """Whether an app's name for itself is Grok's. grok.com signs in as "Grok" (seen 2026-12-23)."""
    return bool(re.search(r"\b(grok|xai)\b", (said or "").lower()))


def or_list(names) -> str:
    """"ChatGPT or Grok"; "Claude, ChatGPT or Grok"."""
    names = list(names)
    return " or ".join(x for x in (", ".join(names[:-1]), names[-1]) if x) if names else ""


def key_name(key: str) -> str:
    """A seat's name for texts when no label is known: the app for "claude", "gpt" and "grok", otherwise the key."""
    return DISPLAY.get(key, key)


def partner_of(d) -> str:
    """The other debater, or the worker in a task session. Sessions from before multi-seat have none stored: then
    it is the other app."""
    partner = getattr(d, "partner", "") or ""
    if partner:
        return partner
    return "gpt" if d.origin == "claude" else "claude" if d.origin == "gpt" else ""


def opposite(d, key: str) -> str:
    """The other debater."""
    return partner_of(d) if key == d.origin else d.origin


@dataclass
class DebateSettings:
    max_rounds: int = 3
    time_limit_hours: float | None = None  # None = no time limit
    restart_at_turn: int = 0  # set when the debate is extended: only later turns decide what happens next
    restarted_at: float | None = None  # when it was extended; the time limit counts from here
    turn_interval: int = 15 * 60
    turn_timeout: int = 20 * 60
    claude_effort: str | None = None  # None = use the service default
    codex_effort: str | None = None
    # A task session whose tasks each have their own results, checks and approvals (threads.py). Sessions opened before that
    # have neither of these and go on in one line.
    per_task: bool | None = None
    # The most rounds of such a session (rounds.py); only the user changes it. max_rounds then counts the tasks of one
    # round.
    rounds: int | None = None
    # The user lets the lead approve publishing in this session (publish.py). Only the Owner turns it on, on the page.
    lead_publishes: bool | None = None
    # The project's saved texts (setup.py) as they were when the session started from them.
    setup: dict[str, str] | None = None

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}

    @classmethod
    def from_dict(cls, d: dict | None) -> DebateSettings:
        d = d or {}
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


@dataclass
class Decision:
    """The user's latest decision on a task result's steps: the result's turn id, approved or declined, and how
    many turns there were when they decided."""

    result_turn_id: int
    state: str  # approved | declined
    decided_turns: int


@dataclass
class Document:
    name: str
    content: str
    kind: str = "document"  # document: a file in docs/ | context: a saved chat context, shown inline


APP_LABELS = {**DISPLAY, "other": "another app"}


@dataclass
class SavedContext:
    """What a Claude, ChatGPT or Grok chat saved about itself, so a debate or the other apps can use it."""

    name: str
    app: str  # claude | gpt | grok | other: the app that saved it
    summary: str
    project: str = ""
    chat: str = ""
    key_points: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    documents: list[Document] = field(default_factory=list)
    created_at: float = 0.0
    updated_at: float = 0.0
    id: int | None = None
    client_id: int | None = None  # the board's client it belongs to; None: the Owner's only


@dataclass
class Seat:
    """One seat in a session and who holds it: a chat window, Claude Code or another agent, a CLI the board runs
    itself (the Docker board only), or a person on the board page. Each seat has its own id and a key ("claude", "gpt"
    and "grok" for a session's first seat of each app, so older sessions keep theirs; "s2", "s3"... for more). The handle
    is the board-issued key the chat passes back on every call; it is what identifies the chat, since neither app
    tells the board which chat is calling."""

    debate_id: str
    key: str
    id: int | None = None
    app: str = ""  # claude | gpt | grok | person
    kind: str = "chat"  # chat | code | agent | headless | worker (the program on the user's computer) | person
    label: str = ""
    job: str = ""  # the user's instructions for this seat, in their exact words
    job_by: str = ""  # who set it ("the Claude chat, quoting the Owner")
    job_at: float | None = None
    job_undo: str | None = None  # what it was before another seat changed it (JSON), for Undo on the page
    gives_work: bool = False  # the four switches: the only things the board itself acts on
    must_pass: bool = False
    runs_headless: bool = False
    sees_every_version: bool = False
    user_id: int | None = None  # a person seat: who fills it
    joined_at: float | None = None  # None: that chat hasn't joined yet
    last_seen: float | None = None  # its last wait_for_turn or post_turn
    project: str = ""
    chat: str = ""
    link: str = ""
    stand_in: bool = False  # a fresh copy is taking this side's turns while the chat is away
    nudged_for: int = -1  # turn count when the user was last reminded about this chat
    handle: str = ""  # board-issued key for this chat; empty until the side is taken
    openai_session: str = ""  # ChatGPT's x-openai-session when the side was taken: an extra check only
    session_mismatches: int = 0  # calls whose x-openai-session differed (logged, never refused)
    # A seat the board runs on its own: failed tries in a row, usage-limit waits, and when it may try again.
    failures: int = 0
    limit_waits: int = 0
    next_try_at: float = 0.0
    wait_reason: str = ""
    created_at: float = 0.0
    direct: Direct = field(default_factory=Direct)  # whose messages reach this seat (direct.py)
    saved_seat: str = ""  # the seat of the project's saved setup it was made from (setup.py)

    def __post_init__(self):
        if not self.app:
            self.app = self.key if self.key in AUTHORS else "claude"
        if not self.label:
            self.label = key_name(self.key)

    @property
    def author(self) -> str:
        return self.key

    @property
    def joined(self) -> bool:
        return self.joined_at is not None

    @property
    def headless(self) -> bool:
        return self.kind == "headless" and self.runs_headless


@dataclass
class Turn:
    debate_id: str
    round: int
    author: Author
    role: str  # proposer | critic | writer | reviewer
    kind: TurnKind
    content: str
    agree: bool | None = None
    open_issues: list[str] = field(default_factory=list)
    sections: dict[str, str] = field(default_factory=dict)
    tool_log: list[dict] = field(default_factory=list)
    log_path: str | None = None
    started_at: float = 0.0
    finished_at: float = 0.0
    superseded: bool = False  # an earlier conclusion or sign-off, replaced when the user extended the debate
    id: int | None = None
    seat_id: int | None = None  # the seat that posted it (none for the user's own check from the board page)
    name: str = ""  # the seat's label when it was read ("Claude", "Claude Code", "Fact-checker")
    revision: str = ""  # a result: its version id; a check: the version it checked
    files: list = field(default_factory=list)  # a result: the files its version covers (FileRef), as posted
    stale: bool = False  # a check on a version that was no longer current: kept and shown, never counted
    task_id: int | None = None  # the task it belongs to, in a session with a line of work per task

    @property
    def who(self) -> str:
        return self.name or key_name(self.author)


@dataclass
class Comment:
    """A comment on a session: the Owner's or a teammate's, or a note the board added itself (no author). A comment
    is input for the models to weigh, never an approval and never permission for more tools."""

    debate_id: str
    text: str
    created_at: float
    used_in_turn: int | None = None  # the first turn, from either side, that read it
    id: int | None = None
    author_id: int | None = None  # None: a note the board added (an extension, a decision)
    author: str = ""  # the person's name, filled in when read
    author_role: str = ""  # Owner | Viewer | Commenter | Approver, when it was posted
    addressed_to: str = "both"  # a seat key (claude, gpt, s3...) or both (every seat)
    mentions: list[int] = field(default_factory=list)  # teammates it @mentions, by user id
    read_by: dict[str, int | None] = field(default_factory=dict)  # seat key -> the turn that read it
    answered_turn: int | None = None  # the turn that answered it under "Replies to comments" (0: needs no answer)
    shown: dict[str, float | None] = field(default_factory=dict)  # seat key -> when it was put in front of it
    via: str = ""  # posted by a chat quoting the user (post_as_me): "the Claude chat"
    # That chat's seat key: it never has to answer words it posted itself. "file:<id>": the message goes with a file a
    # teammate put in the Files panel.
    via_seat: str = ""
    held: dict[str, float] = field(default_factory=dict)  # seat key -> when the board held it: its sender can't direct it
    sent_on: dict[str, dict] = field(default_factory=dict)  # seat key -> who sent it on after that: by, name, at
    to_name: str = ""  # the name of the one seat it is addressed to

    @property
    def ref(self) -> str:
        return f"c{self.id}"

    def for_side(self, side: str) -> bool:
        return self.addressed_to in ("both", side)

    def is_held(self, side: str) -> bool:
        """Held for this seat: nothing the seat reads may show it, and it counts for nothing there."""
        return side in self.held and side not in self.sent_on

    def needs_reply_from(self, side: str) -> bool:
        """A person's comment addressed to this side (or to both) that no turn has answered yet, unless this side
        posted it itself, quoting the user."""
        return (self.author_id is not None and self.answered_turn is None and self.for_side(side)
                and self.via_seat != side)


@dataclass
class ToolCall:
    debate_id: str
    round: int
    author: str
    client: str
    tool: str
    args_summary: str
    result_summary: str
    allowed: bool
    created_at: float
    id: int | None = None


@dataclass
class Debate:
    id: str
    title: str
    status: Status
    origin: Author
    mode: str  # handoff | live | tasks
    brief: dict
    focus: str = ""
    client: str | None = None
    settings: DebateSettings = field(default_factory=DebateSettings)
    client_id: int | None = None  # the board's client (team rooms): who besides the Owner may see it
    next_run_at: float = 0.0
    wait_reason: str = ""
    failures: int = 0
    limit_waits: int = 0
    last_error: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    outcome: str = ""  # task sessions, once done: accepted | stopped | task_limit
    # Task sessions: the user's latest decision on the steps a result asked for, from the grants table.
    decision: Decision | None = None
    # Seconds the board was asleep or not running since the debate started (or was extended): its time limit
    # counts awake time only. Filled in from the sleeps table when the debate is read.
    asleep: float = 0.0
    project_id: int | None = None  # the project a task session belongs to (projects.py)
    # The other debater, or the worker (a seat key). Sessions from before multi-seat have none stored: see partner_of.
    partner: str = ""
    # Task sessions: the seats that must pass results besides the lead and the worker, as (key, sees every version).
    checkers: list[tuple[str, bool]] = field(default_factory=list)
    # Each seat's label by key, and the user's own name under USER_KEY; filled in when the debate is read.
    labels: dict[str, str] = field(default_factory=dict)

    def name(self, key: str) -> str:
        """How texts name a seat: its label ("Claude", "Claude Code", "Fact-checker"), or the app for older ones."""
        if key == USER_KEY:
            return self.labels.get(USER_KEY) or "the Owner"
        return self.labels.get(key) or key_name(key)


@dataclass
class SharedFile:
    """One version of a file shared in a session or saved context: text and images are stored on the board (their
    bytes in file_blobs), a Google file only as its link."""

    id: int
    owner_kind: str  # debate | context
    owner_id: str  # the debate id, or the saved context's id
    name: str
    version: int
    kind: str  # text | image | link
    mime: str  # image/png, text/markdown, ...; "google" or "url" for a link
    size: int
    url: str = ""
    created_by: str = ""
    created_at: float = 0.0
    note: str = ""
    from_context: str = ""  # copied from this saved context when the session was opened with it
    sha256: str = ""  # of the bytes (a link: of its address); "" for a file from before version 9 until it is needed
