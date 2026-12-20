"""Plain data records. The store turns them into rows and back."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Author = Literal["claude", "gpt"]
Status = Literal["open", "running", "waiting_limit", "waiting_approval", "paused", "finalizing", "done", "stopped", "failed"]
TurnKind = Literal["turn", "conclusion", "signoff", "task", "result", "review"]

AUTHORS: tuple[Author, Author] = ("claude", "gpt")
DISPLAY = {"claude": "Claude", "gpt": "ChatGPT"}


def other(author: str) -> Author:
    return "gpt" if author == "claude" else "claude"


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


APP_LABELS = {"claude": "Claude", "gpt": "ChatGPT", "other": "another app"}


@dataclass
class SavedContext:
    """What a Claude or ChatGPT chat saved about itself, so a debate or the other app can use it."""

    name: str
    app: str  # claude | gpt | other: the app that saved it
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
    """One side of a debate and the chat holding it: the opening chat (every mode) or the chat that joined
    (live debates and task sessions). The handle is the board-issued key the chat passes back on every call;
    it is what identifies the chat, since neither app tells the board which chat is calling."""

    debate_id: str
    author: str  # claude | gpt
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

    @property
    def joined(self) -> bool:
        return self.joined_at is not None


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
    addressed_to: str = "both"  # claude | gpt | both
    mentions: list[int] = field(default_factory=list)  # teammates it @mentions, by user id
    read_by: dict[str, int | None] = field(default_factory=lambda: {"claude": None, "gpt": None})
    answered_turn: int | None = None  # the turn that answered it under "Replies to comments"
    shown: dict[str, float | None] = field(default_factory=lambda: {"claude": None, "gpt": None})

    @property
    def ref(self) -> str:
        return f"c{self.id}"

    def for_side(self, side: str) -> bool:
        return self.addressed_to in ("both", side)

    def needs_reply_from(self, side: str) -> bool:
        """A person's comment addressed to this side (or to both) that no turn has answered yet."""
        return self.author_id is not None and self.answered_turn is None and self.for_side(side)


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
