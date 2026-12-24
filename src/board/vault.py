"""Obsidian link. The vault is a plain folder of Markdown notes, so no account or key is needed.

The board writes only inside its own folder in the vault (default "Ringkeeper Board"):
- Debates/: one note per debate, rewritten after every turn, with the decision on top once it is done.
- Saved contexts/: one note per saved chat context, removed when the context is deleted.
- Notes/: notes a chat saved with save_note.
- Ringkeeper Board.md: an index linking all of them.

Chats can search and read the whole vault (Markdown only, never Obsidian's own settings folders), and a
debate can take vault notes as background. Writing to the vault never stops a debate: problems are logged."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from board.config import Settings
from board.engine import latest
from board.models import APP_LABELS, DISPLAY, Debate, Document, SavedContext
from board.store import Store
from board.transcript import STATUS_WORDS, blocked, render

MAX_NOTE = 100_000  # characters read from one note
MAX_NOTES_PER_DEBATE = 5
SKIP_DIRS = {".obsidian", ".trash", ".git"}


class VaultError(ValueError):
    """A plain-language problem the caller should show as is."""


def safe_title(title: str, limit: int = 90) -> str:
    """A file name Obsidian accepts on every system: no \\ / : * ? " < > | # ^ [ ]."""
    t = re.sub(r'[\\/:*?"<>|#^\[\]\x00-\x1f]+', " ", title)
    t = " ".join(t.split()).strip(" .")
    if len(t) > limit:
        t = t[:limit]
        if " " in t:
            t = t[:t.rfind(" ")]  # cut at a word break
        if t.count("(") > t.count(")"):
            t = t[:t.rfind("(")]  # no half-cut "(Dec"
        t = t.rstrip(" .,;-")
    return t or "Untitled"


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""


def _yaml(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def frontmatter(fields: dict[str, object]) -> str:
    lines = ["---"]
    for k, v in fields.items():
        if isinstance(v, list):
            lines.append(f"{k}: [{', '.join(_yaml(x) for x in v)}]")
        else:
            lines.append(f"{k}: {_yaml(v)}")
    return "\n".join(lines) + "\n---\n\n"


def strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4:].lstrip("\n")
    return text


@dataclass
class Hit:
    path: str  # relative to the vault, with forward slashes
    title: str
    snippet: str
    modified: float


class Vault:
    def __init__(self, root: Path, folder: str = "Ringkeeper Board", public_url: str = ""):
        self.root = Path(root)
        self.folder = safe_title(folder) if folder else "Ringkeeper Board"
        self.public_url = public_url

    @property
    def base(self) -> Path:
        return self.root / self.folder

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _write(self, path: Path, text: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)  # Obsidian never sees a half-written note
        return path

    # --- debates ------------------------------------------------------------------------

    def debate_path(self, d: Debate) -> Path:
        day = datetime.fromtimestamp(d.created_at).strftime("%Y-%m-%d")
        return self.base / "Debates" / f"{day} {safe_title(d.title, 70)} ({d.id}).md"

    def write_debate(self, store: Store, debate_id: str) -> Path:
        d = store.get_debate(debate_id)
        turns = store.turns(debate_id)
        body = render(d, turns, store.comments(debate_id), store.tool_calls(debate_id), store.checks(debate_id),
                  store.sleep_notes(debate_id), left_out=blocked(store, debate_id))
        conclusion = latest(turns, "conclusion")
        signoff = latest(turns, "signoff")
        top = ""
        if conclusion and d.status == "done":
            decision = conclusion.sections.get("Decision", "").strip() or conclusion.content.strip()[:2000]
            verdict = signoff.sections.get("Verdict", "") if signoff else ""
            agreed = ("Both sides agree." if verdict == "sign-off" else
                      f"{signoff.who} dissented: see the end." if signoff else "")
            top = f"> [!summary] Decision\n> " + "\n> ".join(decision.splitlines()) + (
                f"\n>\n> {agreed}" if agreed else "") + "\n\n"
        fm = frontmatter({
            "board_id": d.id, "status": STATUS_WORDS.get(d.status, d.status),
            "started_from": DISPLAY.get(d.origin, d.origin), "created": _when(d.created_at),
            "updated": _when(d.updated_at), "board_link": f"{self.public_url}/d/{d.id}",
            "tags": ["ringkeeper-board", "debate"]})
        path = self.debate_path(d)
        self._write(path, fm + top + body)
        self.write_index()
        return path

    # --- saved contexts -----------------------------------------------------------------

    def context_path(self, ctx: SavedContext) -> Path:
        return self.base / "Saved contexts" / f"{safe_title(ctx.name, 70)} ({APP_LABELS.get(ctx.app, ctx.app)}).md"

    def write_context(self, ctx: SavedContext) -> Path:
        from board.contexts import to_markdown

        fm = frontmatter({"saved_from": APP_LABELS.get(ctx.app, ctx.app), "project": ctx.project, "chat": ctx.chat,
                          "updated": _when(ctx.updated_at), "tags": ["ringkeeper-board", "saved-context"]})
        path = self._write(self.context_path(ctx), fm + to_markdown(ctx, "#"))
        self.write_index()
        return path

    def delete_context(self, ctx: SavedContext) -> None:
        self.context_path(ctx).unlink(missing_ok=True)
        self.write_index()

    # --- notes a chat saves -------------------------------------------------------------

    def save_note(self, title: str, content: str, app: str | None) -> tuple[Path, bool]:
        title = " ".join((title or "").split())
        if len(title) < 2:
            raise VaultError("The note needs a short title.")
        if not (content or "").strip():
            raise VaultError("The note is empty.")
        if len(content) > MAX_NOTE:
            raise VaultError(f"The note is too long ({len(content):,} characters, at most {MAX_NOTE:,}).")
        path = self.base / "Notes" / f"{safe_title(title)}.md"
        existed = path.exists()
        fm = frontmatter({"saved_from": APP_LABELS.get(app or "other", "another app"),
                          "updated": _when(datetime.now().timestamp()), "tags": ["ringkeeper-board", "note"]})
        self._write(path, fm + f"# {title}\n\n{content.strip()}\n")
        self.write_index()
        return path, existed

    # --- index ---------------------------------------------------------------------------

    def write_index(self) -> None:
        parts = [f"# {self.folder}\n", "Written by Ringkeeper Board. Debates update after every turn.\n"]
        for name in ("Debates", "Saved contexts", "Notes"):
            folder = self.base / name
            files = sorted(folder.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True) if folder.exists() else []
            parts.append(f"## {name}\n")
            parts += [f"- [[{self.folder}/{name}/{f.stem}|{f.stem}]]" for f in files] or ["- none yet"]
            parts.append("")
        self._write(self.base / f"{self.folder}.md", "\n".join(parts))

    # --- reading the vault ---------------------------------------------------------------

    def notes(self):
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            for f in filenames:
                if f.endswith(".md"):
                    yield Path(dirpath) / f

    def search(self, query: str, limit: int = 20) -> list[Hit]:
        terms = [t for t in (query or "").lower().split() if len(t) > 1]
        hits: list[tuple[int, Hit]] = []
        for path in self.notes():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")[:MAX_NOTE]
            except OSError:
                continue
            rel = self.rel(path)
            hay_title, hay = rel.lower(), text.lower()
            if terms and not all(t in hay_title or t in hay for t in terms):
                continue
            score = sum(3 for t in terms if t in hay_title) + sum(hay.count(t) > 0 for t in terms)
            body = strip_frontmatter(text)
            first = min((body.lower().find(t) for t in terms if t in body.lower()), default=0)
            start = max(first - 80, 0)
            snippet = " ".join(body[start:start + 240].split())
            hits.append((score, Hit(rel, path.stem, snippet, path.stat().st_mtime)))
        hits.sort(key=lambda h: (h[0], h[1].modified), reverse=True)
        return [h for _, h in hits[:limit]]

    def resolve(self, note: str) -> Path:
        """A note by vault path ("Projects/Plan.md"), by path without .md, or by its exact title."""
        raw = (note or "").strip().strip("/").replace("\\", "/")
        if raw.startswith("[[") and raw.endswith("]]"):
            raw = raw[2:-2].split("|")[0]
        if not raw:
            raise VaultError("Say which note: its path in the vault or its title.")
        candidate = raw if raw.lower().endswith(".md") else raw + ".md"
        path = (self.root / candidate).resolve()
        root = self.root.resolve()
        if root not in path.parents:
            raise VaultError("That note is outside the vault.")
        if any(part in SKIP_DIRS or part.startswith(".") for part in path.relative_to(root).parts[:-1]):
            raise VaultError("That folder is Obsidian's own settings, not notes.")
        if path.is_file():
            return path
        matches = [p for p in self.notes() if p.stem.lower() == Path(raw).stem.lower()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise VaultError("Several notes have that title: " + "; ".join(self.rel(p) for p in matches[:10])
                             + ". Use the full path.")
        raise VaultError(f'There is no note "{raw}" in the vault. Call search_notes to find it.')

    def read(self, note: str) -> tuple[str, str]:
        path = self.resolve(note)
        text = path.read_text(encoding="utf-8", errors="replace")
        if len(text) > MAX_NOTE:
            text = text[:MAX_NOTE] + "\n\n[cut here: the note is longer]"
        return self.rel(path), text

    def for_debate(self, notes: list[str] | None) -> list[Document]:
        notes = [n for n in (notes or []) if str(n).strip()]
        if len(notes) > MAX_NOTES_PER_DEBATE:
            raise VaultError(f"A debate can take at most {MAX_NOTES_PER_DEBATE} vault notes.")
        docs = []
        for n in notes:
            rel, text = self.read(n)
            docs.append(Document(f"Obsidian note: {rel}", f"### Obsidian note: {rel}\n\n{strip_frontmatter(text)}",
                                 "context"))
        return docs


def from_settings(s: Settings) -> Vault | None:
    return Vault(s.vault_dir, s.vault_folder, s.public_url) if s.vault_dir else None


def sync_debate(store: Store, s: Settings, debate_id: str) -> None:
    v = from_settings(s)
    if v is None:
        return
    try:
        v.write_debate(store, debate_id)
    except Exception as e:  # never let Obsidian stop a debate
        print(f"Could not write debate {debate_id} to the Obsidian vault: {e!r}", flush=True)


def sync_context(s: Settings, ctx: SavedContext, deleted: bool = False) -> None:
    v = from_settings(s)
    if v is None:
        return
    try:
        v.delete_context(ctx) if deleted else v.write_context(ctx)
    except Exception as e:
        print(f"Could not update saved context {ctx.name!r} in the Obsidian vault: {e!r}", flush=True)


def sync_all(store: Store, s: Settings) -> int:
    """File every debate and saved context, e.g. at start-up, so nothing saved earlier is missing."""
    if from_settings(s) is None:
        return 0
    n = 0
    for d in store.list_debates():
        sync_debate(store, s, d.id)
        n += 1
    for ctx in store.list_contexts():
        sync_context(s, ctx)
        n += 1
    return n
