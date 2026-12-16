"""Run the chat under test (`claude -p`, or the fake in dry runs) for one user message, and read what it did.

Each run gets a clean Claude: a brand-new CLAUDE_CONFIG_DIR (no CLAUDE.md, memory, plugins, settings or other
connections), the subscription token from `claude setup-token` (never an API key), no built-in tools, and only
the board connection for this run. Later messages in the same run continue the same conversation (--resume)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAKE_CLAUDE = HERE / "fake_claude.py"
API_KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY")
SERVER = "board"
CONNECT = "connect"  # the fake Ringkeeper Connect (connect_fake.py), for cases with writes


def claude_exe() -> str:
    """The real `claude` program. On Windows npm installs a .cmd wrapper that Python can't start without a
    shell, so use the claude.exe it points to."""
    found = shutil.which("claude")
    if not found:
        raise SystemExit("Can't find the claude command. Install Claude Code and sign in first.")
    if found.lower().endswith((".cmd", ".bat")):
        exe = Path(found).parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if exe.exists():
            return str(exe)
        raise SystemExit(f"Found {found}, but not the claude.exe it runs. Reinstall Claude Code.")
    return found


class UsageLimit(Exception):
    """Claude's usage limit was reached: stop here and run again later to continue."""


class NotSubscription(Exception):
    """Claude ran on an API key instead of the subscription. The harness refuses to go on."""


@dataclass
class Turn:
    """What the chat did for one user message."""
    text: str
    calls: list[dict] = field(default_factory=list)  # {"tool", "input", "result", "error"}
    reply: str = ""
    session_id: str = ""
    error: str = ""
    log: str = ""


@dataclass
class ChatConfig:
    real: bool
    model: str = "opus"
    token_file: Path | None = None
    timeout: int = 900
    max_turns: int = 60


def command(cfg: ChatConfig, message: str, mcp_config: str, resume: str | None, connect: bool = False) -> list[str]:
    prefix = [claude_exe()] if cfg.real else [sys.executable, str(FAKE_CLAUDE)]
    return [
        *prefix, "-p", message,
        *(["--resume", resume] if resume else []),
        "--model", cfg.model,
        "--tools", "",
        "--strict-mcp-config", "--mcp-config", mcp_config,
        "--permission-mode", "dontAsk",
        "--allowedTools", f"mcp__{SERVER}__*" + (f",mcp__{CONNECT}__*" if connect else ""),
        "--output-format", "stream-json", "--verbose",
        "--max-turns", str(cfg.max_turns),
    ]


def environment(cfg: ChatConfig, config_dir: Path, board_token: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in API_KEY_VARS}
    env.update({"CLAUDE_CONFIG_DIR": str(config_dir), "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
                "BOARD_TOKEN": board_token})
    if cfg.real:
        if not cfg.token_file or not cfg.token_file.exists():
            raise SystemExit("A real run needs your Claude subscription token: run `claude setup-token`, save the token "
                             "in a file, and pass it with --claude-token-file (or set BOARD_CLAUDE_TOKEN_FILE).")
        env["CLAUDE_CODE_OAUTH_TOKEN"] = "".join(cfg.token_file.read_text().split())
    env.update(extra or {})
    return env


def mcp_config(url: str, connect_url: str | None = None) -> str:
    servers = {SERVER: {"type": "http", "url": url,
                        "headers": {"Authorization": "Bearer ${BOARD_TOKEN}",
                                    # live debates need to know the caller is Claude
                                    "User-Agent": "claude-code (ablation)"}}}
    if connect_url:  # the fake Ringkeeper Connect, for cases with writes
        servers[CONNECT] = {"type": "http", "url": connect_url}
    return json.dumps({"mcpServers": servers})


def run_message(cfg: ChatConfig, workdir: Path, message: str, url: str, board_token: str, resume: str | None,
                log_path: Path, extra_env: dict[str, str] | None = None, connect_url: str | None = None) -> Turn:
    config_dir = workdir / "claude-config"
    config_dir.mkdir(parents=True, exist_ok=True)
    cmd = command(cfg, message, mcp_config(url, connect_url), resume, connect=bool(connect_url))
    env = environment(cfg, config_dir, board_token, extra_env)
    try:
        proc = subprocess.run(cmd, cwd=workdir, env=env, capture_output=True, timeout=cfg.timeout,
                              stdin=subprocess.DEVNULL)
        out, err, code = proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace"), proc.returncode
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace")
        err, code = f"Claude did not finish within {cfg.timeout // 60} minutes.", None
    log_path.write_text(out + ("\n--- stderr ---\n" + err if err else ""), encoding="utf-8")
    turn = parse(out, message)
    turn.log = str(log_path)
    if code is None:
        turn.error = err
    elif code != 0 and not turn.reply:
        turn.error = (err or out)[-600:]
    return turn


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(c.get("text", "")) for c in content if isinstance(c, dict))
    return json.dumps(content)


def parse(stream: str, message: str) -> Turn:
    """Read `claude -p --output-format stream-json` output: tool calls in order with their results, and the reply."""
    turn = Turn(text=message)
    pending: dict[str, dict] = {}
    texts: list[str] = []
    for line in stream.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = e.get("type")
        if kind == "system" and e.get("subtype") == "init":
            turn.session_id = e.get("session_id", turn.session_id)
            if e.get("apiKeySource") not in (None, "none"):
                raise NotSubscription(f"Claude ran with an API key ({e.get('apiKeySource')}), not the subscription.")
        elif kind == "rate_limit_event" and (e.get("rate_limit_info") or {}).get("status") == "rejected":
            raise UsageLimit(str((e.get("rate_limit_info") or {}).get("resetsAt") or ""))
        elif kind == "assistant":
            for block in (e.get("message") or {}).get("content") or []:
                if block.get("type") == "tool_use":
                    call = {"tool": str(block.get("name", "")).removeprefix(f"mcp__{SERVER}__").removeprefix(f"mcp__{CONNECT}__"),
                            "input": block.get("input") or {}, "result": "", "error": False}
                    pending[block.get("id", "")] = call
                    turn.calls.append(call)
                elif block.get("type") == "text" and block.get("text", "").strip():
                    texts.append(block["text"])
        elif kind == "user":
            for block in (e.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    call = pending.get(block.get("tool_use_id", ""))
                    if call is not None:
                        call["result"] = _text(block.get("content"))[:4000]
                        call["error"] = bool(block.get("is_error"))
        elif kind == "result":
            turn.session_id = e.get("session_id", turn.session_id)
            if e.get("is_error") and e.get("api_error_status") == 429:
                raise UsageLimit(str(e.get("result", "")))
            turn.reply = str(e.get("result") or "")
    if not turn.reply and texts:
        turn.reply = texts[-1]
    return turn
