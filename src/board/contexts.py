"""Saved contexts: a Claude, ChatGPT or Grok chat saves what it knows (summary, key points, decisions, open
questions, documents) under a name. The other apps can then read it, and a debate can take it as shared
background, so both models start from what the user already discussed in any of them.

The board cannot read the apps' chat histories itself: each chat saves its own context through the
save_context tool when the user asks."""

from __future__ import annotations

from datetime import datetime

from board.models import APP_LABELS, Document, SavedContext
from board.store import Store

MIN_SUMMARY = 80
MAX_NAME = 80
MAX_CHARS = 100_000  # one saved context, documents included
MAX_PER_DEBATE = 5


class ContextError(ValueError):
    """A plain-language problem the caller should show as is."""


def _items(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = value.splitlines()
    return [" ".join(str(v).split()).lstrip("-• ").strip() for v in value if str(v).strip()]


def build(*, name: str, app: str | None, summary: str, project: str = "", chat: str = "",
          key_points=None, decisions=None, open_questions=None, documents=None) -> SavedContext:
    """Check what a chat sent and turn it into a SavedContext, or raise ContextError listing every fix."""
    name = " ".join((name or "").split())
    problems = []
    if len(name) < 2:
        problems.append("name is missing: give it a short name the user will recognize, e.g. "
                        "\"pricing plan for the spring launch\".")
    elif len(name) > MAX_NAME:
        problems.append(f"name is too long: keep it under {MAX_NAME} characters.")
    summary = (summary or "").strip()
    if len(summary) < MIN_SUMMARY:
        problems.append(f"summary is too short ({len(summary)} characters, at least {MIN_SUMMARY}): say what "
                        "this chat is about and what has been worked out, with the key facts and numbers. "
                        "The reader has not seen this chat.")
    docs = [Document(str(d.get("name") or f"document-{i + 1}.txt").strip(), str(d.get("content") or ""))
            for i, d in enumerate(documents or []) if str(d.get("content") or "").strip()]
    ctx = SavedContext(name=name, app=app if app in APP_LABELS else "other", summary=summary,
                       project=" ".join((project or "").split()), chat=" ".join((chat or "").split()),
                       key_points=_items(key_points), decisions=_items(decisions),
                       open_questions=_items(open_questions), documents=docs)
    size = len(to_markdown(ctx))
    if size > MAX_CHARS:
        problems.append(f"it is too long ({size:,} characters, at most {MAX_CHARS:,}): shorten the summary or "
                        "send only the documents that matter.")
    if problems:
        raise ContextError("The context was not saved. Fix these and try again:\n"
                           + "\n".join(f"- {p}" for p in problems))
    return ctx


def where(ctx: SavedContext) -> str:
    """'Claude, project Business, chat "Spring launch"'"""
    parts = [APP_LABELS.get(ctx.app, ctx.app)]
    if ctx.project:
        parts.append(f"project {ctx.project}")
    if ctx.chat:
        parts.append(f'chat "{ctx.chat}"')
    return ", ".join(parts)


def _when(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%b %d, %H:%M") if ts else "now"


def to_markdown(ctx: SavedContext, heading: str = "##") -> str:
    out = [f"{heading} {ctx.name}", f"Saved from {where(ctx)}, {_when(ctx.updated_at)}.", "", ctx.summary.strip()]
    for title, items in (("Key points", ctx.key_points), ("Decisions so far", ctx.decisions),
                         ("Open questions", ctx.open_questions)):
        if items:
            out += ["", f"**{title}**", *[f"- {i}" for i in items]]
    for d in ctx.documents:
        out += ["", f"**Document: {d.name}**", "", d.content.strip()]
    return "\n".join(out) + "\n"


def line(ctx: SavedContext) -> str:
    gist = " ".join(ctx.summary.split())
    gist = gist[:160] + ("…" if len(gist) > 160 else "")
    return f'- "{ctx.name}" (from {where(ctx)}, saved {_when(ctx.updated_at)}): {gist}'


def search(store: Store, words: str = "", app: str | None = None) -> list[SavedContext]:
    """Every word must appear in the name, project, chat or summary (any case)."""
    terms = [w for w in (words or "").lower().split() if len(w) > 1]
    found = []
    for ctx in store.list_contexts():
        if app and ctx.app != app:
            continue
        hay = " ".join([ctx.name, ctx.project, ctx.chat, ctx.summary, APP_LABELS.get(ctx.app, "")]).lower()
        if all(t in hay for t in terms):
            found.append(ctx)
    return found


def find(store: Store, name: str, app: str | None = None) -> list[SavedContext]:
    """Exact name first (from either app unless one is given); otherwise a word search."""
    exact = [c for c in store.contexts_named(name) if not app or c.app == app]
    return exact or search(store, name, app)


def for_debate(store: Store, names: list[str] | None) -> list[Document]:
    """Snapshot the named contexts for a debate, so later edits or deletes do not change it."""
    names = [n for n in (names or []) if str(n).strip()]
    if len(names) > MAX_PER_DEBATE:
        raise ContextError(f"A debate can take at most {MAX_PER_DEBATE} saved contexts.")
    docs, missing = [], []
    for n in names:
        exact = store.contexts_named(n)
        if not exact:
            missing.append(n)
        for ctx in exact:
            docs.append(Document(f"{ctx.name} ({APP_LABELS.get(ctx.app, ctx.app)})", to_markdown(ctx, "###"),
                                 "context"))
    if missing:
        known = store.list_contexts()
        hint = ("Saved contexts: " + "; ".join(f'"{c.name}"' for c in known[:15]) + "."
                if known else "Nothing has been saved yet: ask the user to open that chat and say "
                "\"save this chat to the board\".")
        raise ContextError("No saved context is named " + ", ".join(f'"{m}"' for m in missing)
                           + f". Call list_contexts to find the right name. {hint}")
    return docs
