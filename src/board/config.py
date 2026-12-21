"""Settings, read once from the environment. Every value has a safe default for local use."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def _mb(name: str, default: float) -> float:
    """A size in MB from BOARD_<name> or <name> (the cloud board's name); anything not above 0 means the default."""
    raw = (os.environ.get(f"BOARD_{name}") or os.environ.get(name) or "").strip()
    try:
        value = float(raw) if raw else 0
    except ValueError:
        raise SystemExit(f"{name} must be a number of MB, for example 5.") from None
    return value if value > 0 else default


def _list(name: str) -> list[str]:
    return [x.strip() for x in os.environ.get(name, "").split(",") if x.strip()]


def _map(name: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in _list(name):
        if "=" in pair:
            k, v = pair.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _json_object(name: str) -> dict:
    import json

    raw = os.environ.get(name, "").strip()
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise SystemExit(f"{name} must be a JSON object, for example {{\"channel\": \"telegram\", \"to\": \"12345\"}}.")
    return value


def _seats() -> int:
    raw = (os.environ.get("BOARD_MAX_SEATS") or os.environ.get("MAX_SEATS") or "").strip()
    try:
        n = int(raw) if raw else 4
    except ValueError:
        n = 4
    return min(max(n, 2), 12)


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path("data"))

    # Debate defaults (each debate can override).
    max_rounds: int = 3  # default when the chat doesn't say
    rounds_cap: int = 4  # the most rounds any debate may have
    debate_hours: float = 6  # after this long a debate moves to its conclusion, whatever happens
    live_wait: int = 15 * 60  # live debates: a fresh copy stands in for a chat silent this long
    live_nudge: int = 3 * 60  # live debates: remind the user when a chat stops checking this long
    turn_interval: int = 15 * 60  # seconds between turns
    turn_timeout: int = 20 * 60  # seconds a single CLI run may take
    failure_retry_delay: int = 5 * 60
    max_failures: int = 3
    live_wait_window: int = 2 * 60 * 60

    # Claude Code headless.
    claude_bin: str | list[str] = "claude"
    claude_model: str = "opus"
    claude_effort: str = "max"
    claude_token_file: Path | None = None  # file holding the `claude setup-token` token
    claude_max_turns: int = 40

    # Codex CLI.
    codex_bin: str | list[str] = "codex"
    codex_model: str | None = None
    codex_effort: str = "max"
    codex_sandbox: str = "read-only"
    codex_home: Path | None = None

    # Ringkeeper gateway (read-only client tools during debates).
    gateway_url: str | None = None  # e.g. http://gateway:8100
    gateway_pass: str | None = None  # an `rkp_...` pass; never shown to the models
    gateway_services: list[str] = field(default_factory=list)  # e.g. ["airtable", "n8n"]
    client_projects: dict[str, str] = field(default_factory=dict)  # client slug -> Ringkeeper project
    relay_host: str = "127.0.0.1"
    relay_port: int = 8799

    # The board's own web page and MCP endpoint.
    # Live-only: only the user's own chats take turns (live debates and task sessions). No model logins, no
    # fresh copies in the background or standing in for a quiet chat. The desktop app runs this way.
    live_only: bool = False
    # Send the handoff checklist (docs/HANDOFF-CHECKLIST.md) to the chats with the board's instructions. On unless
    # BOARD_CHECKLIST=off: the A/B test showed it helps.
    checklist: bool = True
    public_url: str = "http://localhost:8780"  # what Claude and ChatGPT connect to (the HTTPS tunnel URL)
    password: str = ""  # one password for the web page and for connecting the chat apps
    host: str = "0.0.0.0"
    port: int = 8780
    runner_workers: int = 2
    follow_wait: int = 50  # seconds follow_debate waits before answering "still waiting"

    # Obsidian: the board files every debate and saved context as notes here, and chats can read the vault.
    vault_dir: Path | None = None  # the vault's root folder; None turns this off
    vault_folder: str = "Ringkeeper Board"  # the only folder the board writes to, inside the vault

    # Phone notifications through ntfy (free, no account). The topic works like a password.
    ntfy_server: str = "https://ntfy.sh"
    ntfy_topic: str | None = None
    ntfy_token: str | None = None  # only for a self-hosted ntfy that requires sign-in

    # Email for team rooms (invites, sign-in links, @mentions, approvals waiting, sessions done). Off without a host:
    # the Team page then shows each link to copy and send yourself. Any SMTP server works, e.g. a Gmail app password.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None  # never logged, never shown in an error
    smtp_from: str | None = None
    smtp_security: str = "starttls"  # starttls | ssl | none

    # How many days the board keeps what could hold Google Workspace content (raw CLI logs, old backups, and, once
    # Ringkeeper tags tool results, Workspace content in transcripts). At most 30; see docs/WORKSPACE.md.
    retention_days: int = 30

    # A webhook when a debate or task session is done, for an always-on agent (e.g. OpenClaw's /hooks/agent) that
    # tells the user. Off without a URL. Like every notification it carries the title, status and link only, never
    # the conclusion: an agent with an agent key reads that with get_conclusion.
    webhook_url: str | None = None
    webhook_token: str | None = None  # sent as "Authorization: Bearer ..."; never logged
    webhook_fields: dict = field(default_factory=dict)  # extra JSON fields, e.g. {"channel": "telegram", "to": "..."}

    # Which board this is, for someone (or a chat) with more than one: shown after the name, e.g. "Ringkeeper Board
    # (this PC)" on the desktop app. BOARD_LABEL on Docker; none by default. on_this_pc also tells the chats this board
    # works only while the computer is on, so they use an online board when the user has one.
    board_label: str = ""
    on_this_pc: bool = False

    # Shared files and images (share_file, the session page's Files panel): each image at most this many MB, and all
    # files on the board together at most this many. Text files are at most 1 MB each.
    max_image_mb: float = 5
    max_files_mb: float = 1024

    # Seats a session may have (the lead, the worker, checkers...), from BOARD_MAX_SEATS or MAX_SEATS. At least 2.
    max_seats: int = 4

    @property
    def db_path(self) -> Path:
        return self.data_dir / "board.db"

    @property
    def debates_dir(self) -> Path:
        return self.data_dir / "debates"

    @property
    def claude_config_dir(self) -> Path:
        return self.data_dir / "claude-config"

    @property
    def tools_enabled(self) -> bool:
        return bool(self.gateway_url and self.gateway_pass and self.gateway_services)

    @classmethod
    def from_env(cls) -> Settings:
        token_file = os.environ.get("BOARD_CLAUDE_TOKEN_FILE")
        codex_home = os.environ.get("CODEX_HOME")
        return cls(
            data_dir=Path(os.environ.get("BOARD_DATA_DIR", "data")),
            max_rounds=_int("BOARD_MAX_ROUNDS", 3),
            rounds_cap=_int("BOARD_ROUNDS_CAP", 4),
            debate_hours=float(os.environ.get("BOARD_DEBATE_HOURS", "").strip() or 6),
            live_wait=_int("BOARD_LIVE_WAIT_MINUTES", 15) * 60,
            turn_interval=_int("BOARD_TURN_INTERVAL", 15 * 60),
            turn_timeout=_int("BOARD_TURN_TIMEOUT", 20 * 60),
            claude_bin=os.environ.get("BOARD_CLAUDE_BIN", "claude"),
            claude_model=os.environ.get("BOARD_CLAUDE_MODEL", "opus"),
            claude_effort=os.environ.get("BOARD_CLAUDE_EFFORT", "max"),
            claude_token_file=Path(token_file) if token_file else None,
            codex_bin=os.environ.get("BOARD_CODEX_BIN", "codex"),
            codex_model=os.environ.get("BOARD_CODEX_MODEL") or None,
            codex_effort=os.environ.get("BOARD_CODEX_EFFORT", "max"),
            codex_sandbox=os.environ.get("BOARD_CODEX_SANDBOX", "read-only"),
            codex_home=Path(codex_home) if codex_home else None,
            gateway_url=os.environ.get("RINGKEEPER_GATEWAY_URL") or None,
            gateway_pass=os.environ.get("RINGKEEPER_PASS") or None,
            gateway_services=_list("RINGKEEPER_SERVICES"),
            client_projects=_map("BOARD_CLIENT_PROJECTS"),
            relay_host=os.environ.get("BOARD_RELAY_HOST", "127.0.0.1"),
            relay_port=_int("BOARD_RELAY_PORT", 8799),
            live_only=os.environ.get("BOARD_LIVE_ONLY", "").strip().lower() in ("1", "true", "yes", "on"),
            checklist=os.environ.get("BOARD_CHECKLIST", "").strip().lower() not in ("0", "false", "no", "off"),
            public_url=os.environ.get("BOARD_PUBLIC_URL", "http://localhost:8780").rstrip("/"),
            password=os.environ.get("BOARD_PASSWORD", ""),
            host=os.environ.get("BOARD_HOST", "0.0.0.0"),
            port=_int("BOARD_PORT", 8780),
            runner_workers=_int("BOARD_RUNNER_WORKERS", 2),
            vault_dir=Path(os.environ["BOARD_VAULT_DIR"]) if os.environ.get("BOARD_VAULT_DIR") else None,
            vault_folder=os.environ.get("BOARD_VAULT_FOLDER", "Ringkeeper Board").strip() or "Ringkeeper Board",
            ntfy_server=os.environ.get("BOARD_NTFY_SERVER", "https://ntfy.sh").strip() or "https://ntfy.sh",
            ntfy_topic=os.environ.get("BOARD_NTFY_TOPIC", "").strip() or None,
            ntfy_token=os.environ.get("BOARD_NTFY_TOKEN", "").strip() or None,
            smtp_host=os.environ.get("BOARD_SMTP_HOST", "").strip() or None,
            smtp_port=_int("BOARD_SMTP_PORT", 587),
            smtp_user=os.environ.get("BOARD_SMTP_USER", "").strip() or None,
            smtp_password=os.environ.get("BOARD_SMTP_PASSWORD") or None,
            smtp_from=os.environ.get("BOARD_SMTP_FROM", "").strip() or None,
            smtp_security=(os.environ.get("BOARD_SMTP_SECURITY", "").strip().lower() or "starttls"),
            retention_days=_int("BOARD_RETENTION_DAYS", 30),
            webhook_url=os.environ.get("BOARD_WEBHOOK_URL", "").strip() or None,
            webhook_token=os.environ.get("BOARD_WEBHOOK_TOKEN", "").strip() or None,
            webhook_fields=_json_object("BOARD_WEBHOOK_FIELDS"),
            board_label=" ".join(os.environ.get("BOARD_LABEL", "").split())[:30],
            max_image_mb=_mb("MAX_IMAGE_MB", 5),
            max_files_mb=_mb("MAX_FILES_MB", 1024),
            max_seats=_seats(),
        )
