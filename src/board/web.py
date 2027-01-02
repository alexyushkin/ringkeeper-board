"""The board's web page: sign-in, the debate list, and a thread view that refreshes itself, with
comment, pause, resume, stop and finalize controls. Plain server-rendered HTML."""

from __future__ import annotations

import html
import json
import re
import secrets
from datetime import datetime

import markdown as md
from markdown.treeprocessors import Treeprocessor

from board.grants import env_changed, env_label, env_mismatch, person, scope_label, scope_means, stamp
from board.models import DISPLAY
from board.now import STATE_WORDS
from board.projects import LIST_WORDS, PLACE_WORDS, lists_for
from board.setup import TEXT_WORDS, TEXTS
from board.transcript import STATUS_WORDS, summary_line

STYLE = """
:root{--bg:#0b1020;--card:#141a2e;--text:#e8ecf7;--muted:#9aa4bf;--accent:#7c5cff;--cyan:#22d3ee;--line:#26304d;--bad:#f87171}
@media (prefers-color-scheme: light){:root{--bg:#f6f7fb;--card:#fff;--text:#141a2e;--muted:#5b647d;--line:#e3e6ef;--cyan:#0e7490;--bad:#b42318}}
*{box-sizing:border-box}body{margin:0;font:16px/1.55 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--text)}
header{display:flex;flex-wrap:wrap;align-items:center;gap:.75rem;padding:1rem 1.5rem;border-bottom:1px solid var(--line)}
header a{color:var(--text);text-decoration:none;font-weight:600}header .sp{flex:1}
main{max-width:56rem;margin:0 auto;padding:1.5rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.25rem;margin:0 0 1rem}
.muted{color:var(--muted)}.pill{display:inline-block;padding:.1rem .6rem;border-radius:99px;background:var(--line);font-size:.85rem}
a{color:var(--cyan)}table{border-collapse:collapse}td,th{border:1px solid var(--line);padding:.3rem .5rem}
input,select,textarea,button{font:inherit;border-radius:8px;border:1px solid var(--line);padding:.5rem .7rem;background:var(--bg);color:var(--text)}
button{background:var(--accent);border:0;color:#fff;cursor:pointer}button.secondary{background:var(--line);color:var(--text)}input[type=file]::file-selector-button{font:inherit;background:var(--line);color:var(--text);border:0;border-radius:6px;padding:.3rem .7rem;margin-right:.6rem;cursor:pointer}
textarea{width:100%;min-height:4.5rem}.row{display:flex;gap:.5rem;flex-wrap:wrap;align-items:center}
.what{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem;margin:.5rem 0}.what dt{color:var(--muted)}.what dd{margin:0}
button[disabled]{opacity:.45;cursor:not-allowed}.error{color:var(--bad)}button.stop{background:var(--bad);color:var(--bg)}
.st{font-weight:600;font-size:.85rem;padding:.1rem .6rem;border-radius:99px;border:1px solid var(--line);white-space:nowrap}
.st.you{background:var(--accent);border-color:var(--accent);color:#fff}.st.working{border-color:var(--cyan)}
.st.other,.st.quiet,.st.stopped,.st.stopping{color:var(--muted)}code{word-break:break-all}
details.card>summary{cursor:pointer;font-weight:600}details.card[open]>summary{margin-bottom:.75rem}
ul.list{list-style:none;padding:0;margin:0}ul.list li{padding:.6rem 0;border-bottom:1px solid var(--line)}
.thread h2{border-top:1px solid var(--line);padding-top:1rem;margin-top:1.5rem}details{margin:.5rem 0}
.files{display:grid;grid-template-columns:repeat(auto-fill,minmax(11rem,1fr));gap:.75rem;margin:.5rem 0}
.file{border:1px solid var(--line);border-radius:10px;padding:.5rem}
.file img{display:block;width:100%;height:9rem;object-fit:contain;background:#fff;border-radius:6px}
.drop{border:2px dashed var(--line);border-radius:10px;padding:.75rem;margin:.5rem 0}.drop.over{border-color:var(--accent)}
"""

# The session page's Content-Security-Policy: pictures only from the board itself (the Files panel's thumbnails), no
# frames. The page's own small scripts are inline, so they are allowed; nothing else runs.
PAGE_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; "
            "img-src 'self'; form-action 'self'; frame-ancestors 'none'")
# A shared file opened on its own: nothing in it can run or load anything.
FILE_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"


H2 = '<h2 style="font-size:1.1rem;margin-top:0">'

# Which board this is ("this PC" on the desktop app), shown after the name on every page; set by build_app.
LABEL = ""


def page(title: str, body: str, *, signed_in: bool = True, refresh_url: str | None = None, owner: bool = True,
         scripts: tuple[str, ...] = ()) -> str:
    team = '<a href="/projects">Projects</a><a href="/team">Team</a>' if owner else ""
    nav = ('<a href="/">Debates</a><a href="/approvals">Approvals</a><a href="/contexts">Saved contexts</a>'
           f'{team}<a href="/me">Settings</a><a class="muted" href="/logout">Sign out</a>') if signed_in else ""
    script = ""
    if refresh_url:
        script = f"""<script>
setInterval(async()=>{{const live=document.getElementById("live");if(document.hidden||live&&(live.contains(document.activeElement)||[].some.call(live.querySelectorAll("textarea"),x=>x.value!==x.defaultValue)))return;try{{const r=await fetch("{refresh_url}",{{credentials:"same-origin"}});
if(r.ok){{const el=document.getElementById("live");const t=await r.text();if(el.innerHTML!==t)el.innerHTML=t;}}}}catch(e){{}}}},15000);
</script>"""
    script += "".join(f'<script src="{html.escape(src)}" defer></script>' for src in scripts)
    name = f"Ringkeeper Board ({LABEL})" if LABEL else "Ringkeeper Board"
    badge = f' <span class="pill">{html.escape(LABEL)}</span>' if LABEL else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)} · {html.escape(name)}</title>
<link rel="icon" href="/static/favicon.svg"><link rel="icon" type="image/png" sizes="192x192" href="/static/icon-192.png">
<link rel="apple-touch-icon" href="/apple-touch-icon.png"><style>{STYLE}</style></head><body>
<header><img src="/static/favicon.svg" width="28" height="28" alt=""><a href="/">Ringkeeper Board</a>{badge}
<span class="sp"></span>{nav}</header><main>{body}</main>{script}</body></html>"""


def login_page(action: str, message: str, hidden: dict[str, str] | None = None, error: str = "") -> str:
    fields = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
                     for k, v in (hidden or {}).items())
    err = f'<p style="color:#f87171">{html.escape(error)}</p>' if error else ""
    return page("Sign in", f"""<div class="card" style="max-width:26rem;margin:3rem auto">
<h1 style="font-size:1.3rem;margin-top:0">Ringkeeper Board</h1><p>{html.escape(message)}</p>{err}
<form method="post" action="{html.escape(action)}">{fields}
<label>Password<br><input type="password" name="password" autofocus required style="width:100%"></label>
<p><button>Continue</button></p></form>
<details><summary class="muted">On a client's team? Get a sign-in link by email</summary>
<form method="post" action="/login/link"><label>Your email<br><input type="email" name="email" required
style="width:100%"></label><p><button class="secondary">Email me a link</button></p></form></details></div>""",
                signed_in=False)


def phone_card(server: str, topic: str | None, sent: str = "") -> str:
    if not topic:
        return ""
    host = server.split("://", 1)[-1].rstrip("/")
    web_link = f"{server.rstrip('/')}/{topic}"
    note = f'<p class="pill">{html.escape(sent)}</p>' if sent else ""
    return f"""<details class="card"><summary><strong>Phone notifications</strong>
<span class="muted">: a message when a debate finishes or needs you</span></summary>{note}
<ol><li>Install the free <strong>ntfy</strong> app on your phone (App Store or Google Play).</li>
<li>Open this page on your phone and tap <a href="ntfy://{html.escape(host)}/{html.escape(topic)}">Subscribe in ntfy</a>.
If that doesn't open the app, add the topic <code>{html.escape(topic)}</code> by hand, or open
<a href="{html.escape(web_link)}">{html.escape(web_link)}</a> in a browser.</li>
<li>Keep the topic name private: anyone who has it can read these messages.</li></ol>
<form method="post" action="/notify-test"><button class="secondary">Send a test</button></form></details>"""


def list_page(debates, phone: str = "", owner: bool = True, clients=()) -> str:
    if not debates:
        rows = ('<p class="muted">No debates yet. Start one from a Claude, ChatGPT or Grok chat: ask it to '
                'bring in one of the others.</p>')
    else:
        rows = "".join(
            f'<div class="card"><a href="/d/{d.id}"><strong>{html.escape(d.title)}</strong></a><br>'
            f'<span class="pill">{STATUS_WORDS.get(d.status, d.status)}</span> '
            f'<span class="muted">{html.escape(summary_line(d))}</span></div>' for d in debates)
    intro = ""
    if not owner:
        names = ", ".join(f"{html.escape(c['name'])} ({html.escape(c['role'])})" for c in clients)
        intro = f'<p class="muted">You can see the sessions for: {names}.</p>'
        if not debates:
            rows = '<p class="muted">No sessions for your clients yet.</p>'
    return page("Debates", f"<h1>Debates</h1>{intro}{phone}{rows}", owner=owner)


def contexts_page(items, owner: bool = True) -> str:
    from board.contexts import where

    intro = ('<p class="muted">What your Claude, ChatGPT and Grok chats saved for each other. In a chat, say '
             '"save this chat to Ringkeeper Board"; in another app, ask it to read that saved context or to '
             'start a debate with it as background.</p>')
    if not items:
        return page("Saved contexts", f"<h1>Saved contexts</h1>{intro}<p>Nothing has been saved yet.</p>", owner=owner)
    rows = "".join(
        f'<div class="card"><a href="/contexts/{c.id}"><strong>{html.escape(c.name)}</strong></a><br>'
        f'<span class="muted">From {html.escape(where(c))}, saved {datetime.fromtimestamp(c.updated_at):%b %d %H:%M}'
        f'</span><p>{html.escape(c.summary[:300])}{"…" if len(c.summary) > 300 else ""}</p></div>' for c in items)
    return page("Saved contexts", f"<h1>Saved contexts</h1>{intro}{rows}", owner=owner)


class Kept:
    """The board's own HTML inside a session's text. It goes through the Markdown as a word nobody else can know, so HTML
    that a chat, a person or a file wrote is never taken for the board's."""

    def __init__(self) -> None:
        self.word, self.pieces = f"kept{secrets.token_hex(12)}n", []

    def __call__(self, piece: str) -> str:
        self.pieces.append(piece)
        return f"\n\n{self.word}{len(self.pieces) - 1}\n\n"

    def back(self, page_html: str) -> str:
        return re.sub(rf"<p>{self.word}(\d+)</p>", lambda m: self.pieces[int(m.group(1))], page_html)


class _SafeLinks(Treeprocessor):
    """A link only opens a web page, an email or a place on this board; anything else, such as javascript:, is dropped."""

    def run(self, root) -> None:
        for el in root.iter("a"):
            if not re.match(r"(https?://|mailto:|/(?!/)|#)", el.get("href", ""), re.I):
                el.attrib.pop("href", None)


def to_html(text: str) -> str:
    """Markdown from the chats, as HTML. HTML in it is shown as text and never run: it may come from a web page or a file
    that a chat read, and a script on this page could press the owner's buttons."""
    m = md.Markdown(extensions=["tables", "fenced_code"])
    m.preprocessors.deregister("html_block")
    m.inlinePatterns.deregister("html")
    m.treeprocessors.register(_SafeLinks(m), "safe_links", 5)
    return m.convert(text)


def context_page(c, owner: bool = True) -> str:
    from board.contexts import to_markdown

    body = to_html(to_markdown(c, "#"))
    delete = (f'<form method="post" action="/contexts/{c.id}/delete" '
              f'onsubmit="return confirm(\'Delete this saved context for good? Debates that already used it '
              f'keep their copy.\')"><button class="secondary">Delete</button></form>') if owner else ""
    return page(c.name, f'<div class="card thread">{body}</div>{delete}', owner=owner)


def thread_fragment(transcript: str, status_line: str, tasks_html: str = "") -> str:
    """`transcript`: the session's text as HTML (to_html)."""
    return f'<p class="pill" style="white-space:pre-line">{html.escape(status_line)}</p>{tasks_html}<div class="thread">{transcript}</div>'


def review_note(who: str, notes: str) -> str:
    """The lead's assessment, shown with an approval request."""
    if not notes.strip():
        return ""
    who, notes = html.escape(who), html.escape(" ".join(notes.split()))
    return f'<p class="muted">Your {who} chat reviewed the result and accepted it: {notes}</p>'


def full_report(text: str) -> str:
    """The worker's whole result, so the user reads what will change before approving. Escaped, never run as
    markdown or HTML: it comes from a chat."""
    body = re.sub(r"^#{1,4}\s+(.+)$", r"<strong>\1</strong>", html.escape(text), flags=re.M)
    return ('<details open><summary><strong>What it did and what it will change</strong> '
            '<span class="muted">(its full report)</span></summary>'
            f'<div style="white-space:pre-wrap;overflow-wrap:anywhere;border-left:3px solid var(--line);'
            f'padding-left:.75rem">{body}</div></details>')


def _target(g) -> str:
    """Where a write goes, in plain words: client, connection, environment and action."""
    e = html.escape
    extra = (f' <span class="muted">({e(g.connection)})</span>'
             if g.connection_name and g.connection_name != g.connection else "")
    return (f'<dl class="what"><dt>Client</dt><dd>{e(g.client)}</dd><dt>Connection</dt>'
            f'<dd>{e(g.connection_name or g.connection)}{extra}</dd><dt>Environment</dt>'
            f'<dd><strong>{e(env_label(g.environment))}</strong></dd><dt>Action</dt><dd><code>{e(g.action)}</code></dd></dl>')


def request_card(g, back: str, can_approve: bool = True) -> str:
    """A blocked write waiting for the user: exactly what would be approved, what the chat said, and Approve (off
    when the words name another environment than the connection's) or Decline."""
    e = html.escape
    mismatch = env_mismatch(g)
    scopes = ("once", "until_revoked") if g.scope == "until_revoked" else ("once",)
    radios = "".join(f'<p style="margin:.25rem 0"><label><input type="radio" name="scope" value="{sc}"'
                     f'{" checked" if i == 0 else ""}> {e(scope_means(sc, g))}</label></p>'
                     for i, sc in enumerate(scopes))
    warn = f'<p class="error"><strong>{e(mismatch)}</strong></p>' if mismatch else ""
    if g.env_from:
        why = (f"<p><strong>{e(env_changed(g.env_from, g.environment))}.</strong> The board first saw this connection "
               f"as {e(g.env_from)}, and Ringkeeper Connect now says {e(g.environment)}. Approving accepts "
               f"{e(g.environment)} for this connection from now on.</p>")
    else:
        why = "<p>A chat tried this and the board blocked it, because nothing approves it. It runs only if you approve it here.</p>"
    return f"""<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">A write is waiting for your approval</h2>
{why}{_target(g)}
<p class="muted" style="margin-bottom:.25rem">What the chat said it is for (its own words, not checked):</p>
<div style="white-space:pre-wrap;border-left:3px solid var(--line);padding-left:.75rem">{e(g.request_text)}</div>{warn}
{_decide_form(g, back, radios, mismatch) if can_approve else WAIT_FOR_APPROVER}</div>"""


WAIT_FOR_APPROVER = ('<p class="muted">Only the Owner or this client\'s Approver can approve it. A comment saying '
                     '"approved" doesn\'t count.</p>')


def _decide_form(g, back: str, radios: str, mismatch: str) -> str:
    e = html.escape
    return f"""<form method="post" action="/grants/{g.id}/approve"><input type="hidden" name="back" value="{e(back)}">
<div>{radios}</div>
<label>Your words, kept with the approval and quoted when a write is blocked (optional)<textarea name="note" maxlength="1000"></textarea></label>
<div class="row"><button{" disabled" if mismatch else ""}>Approve</button>
<button class="secondary" formaction="/grants/{g.id}/decline">Decline</button></div></form>"""


def _grant_state(g) -> str:
    if g.state == "pending":
        return "Waiting for approval"
    if g.state == "declined":
        return f"Declined by {person(g.granted_by)} {stamp(g.granted_at or g.requested_at)}"
    if g.revoked_at is not None:
        return f"Revoked by {person(g.revoked_by)} {stamp(g.revoked_at)}"
    if g.scope == "once" and g.used_at is not None:
        return f"Used {stamp(g.used_at)}"
    return "Active"


def grant_row(g, back: str, title: str = "", can_revoke: bool = True) -> str:
    """One approval with its status and, while it still lets writes run, a Revoke button."""
    e = html.escape
    active = g.state == "granted" and g.revoked_at is None and not (g.scope == "once" and g.used_at is not None)
    when = (f" · {scope_label(g.scope)} · approved by {person(g.granted_by)} {stamp(g.granted_at or 0)}"
            if g.state == "granted" else f" · asked {stamp(g.requested_at)}")
    out = (f'<li><span class="pill">{e(_grant_state(g))}</span> <code>{e(g.action)}</code> on '
           f'{e(g.connection_name or g.connection)} · <strong>{e(env_label(g.environment))}</strong> · '
           f'{e(g.client)}{e(when)}')
    if title:
        out += f' · <a href="/d/{e(g.debate_id)}">{e(title)}</a>'
    if g.state == "granted" and g.scope == "once" and g.request_text:
        out += f'<div class="muted">For this call only: {e(g.request_text)}</div>'
    if g.note:
        out += f'<div class="muted">{e(person(g.granted_by))}\'s words: \'{e(g.note)}\'</div>'
    if g.revoke_reason:
        out += f'<div class="muted">{e(g.revoke_reason)}.</div>'
    if active and can_revoke:
        out += (f'<form method="post" action="/grants/{g.id}/revoke" style="margin:.25rem 0 0">'
                f'<input type="hidden" name="back" value="{e(back)}"><button class="secondary">Revoke</button></form>')
    return out + "</li>"


def ran_words(x) -> str:
    """Whether a write the board allowed actually ran, as Ringkeeper Connect reported it."""
    if not x.allowed:
        return "Didn't run"
    if x.result == "ok":
        return f"Ran {stamp(x.result_at or 0)}"
    if x.result == "failed":
        return f"Ran, but failed: {x.result_error or 'no reason given'}"
    return "No report from Ringkeeper Connect yet"


def _check_card(x) -> str:
    e = html.escape
    head = (f"{'Write allowed' if x.allowed else 'Write blocked'}: {x.action} on {x.connection} ({x.environment})"
            + (f" for {x.client}" if x.client else "")
            + (f" · approval #{x.grant_id}" if x.grant_id is not None else ""))
    ran = f' <span class="pill">{e(ran_words(x))}</span>' if x.allowed else ""
    return (f'<div class="card"><strong>{e(head)}</strong>{ran} <span class="muted">· {e(stamp(x.created_at))} · '
            f'{e(x.id)}</span><div class="muted" style="white-space:pre-wrap">{e(x.message)}</div></div>')


def approvals_page(grants, checks, titles, error: str = "", owner: bool = True, can_approve=lambda g: True,
                   actions=(), steps=()) -> str:
    """`steps`: approvals given in task sessions, such as publishing (approvals.steps_shown)."""
    e = html.escape
    waiting = [g for g in grants if g.state == "pending"]
    rest = [g for g in grants if g.state != "pending"]
    rows = ("<ul>" + "".join(grant_row(g, "/approvals", titles.get(g.debate_id, ""), can_approve(g)) for g in rest)
            + "</ul>" if rest else '<p class="muted">None yet. These come from Ringkeeper Connect.</p>')
    recent = ("".join(_check_card(x) for x in checks)
              or '<p class="muted">None yet. Only writes that go through Ringkeeper Connect are checked and listed here.</p>')
    done = "".join(step_row(x, True, owner) for x in steps if not x["waits"])
    done = f'<ul class="list">{done}</ul>' if done else '<p class="muted">None yet.</p>'
    err = f'<p class="error">{e(error)}</p>' if error else ""
    asked = "".join(action_card(x, "/approvals", owner) for x in actions if x["g"].state == "pending")
    decided = "".join(action_row(x, "/approvals", x["title"], owner) for x in actions if x["g"].state != "pending")
    if decided:
        decided = f'<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Project actions</h2><ul>{decided}</ul></div>'
    where = ' The check key for Ringkeeper Connect is in <a href="/me">Settings</a>.' if owner else ""
    return page("Approvals", f"""<h1>Approvals</h1>{err}
<p class="muted">What waits for you, and what was approved before. Nothing a chat or a comment says counts as your
approval.</p>{steps_waiting(steps)}{asked}{"".join(request_card(g, "/approvals", can_approve(g)) for g in waiting)}
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">In your sessions</h2><p class="muted">Publishing and other steps
the chats asked for.</p>{done}</div>{decided}
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Writes to clients' systems</h2><p class="muted">Every write needs an
approval from this page or a session page. Ringkeeper Connect asks the board right before each one. Revoke stops an approval for
every write that hasn't run yet.{where}</p>{rows}</div>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Recent checks</h2>{recent}</div>""", owner=owner)


def steps_waiting(steps) -> str:
    """One card for each result that waits. It is decided on the session's page, next to the full report."""
    e, by = html.escape, {}
    for x in steps:
        if x["waits"]:
            by.setdefault((x["g"].debate_id, x["g"].source), []).append(x)
    return "".join(
        '<div class="card" style="border-color:var(--accent)"><strong>Waiting for approval</strong>'
        f'<p>In <a href="/d/{e(xs[0]["g"].debate_id)}">{e(xs[0]["title"])}</a>:</p><ul style="overflow-wrap:anywhere">'
        + "".join(f'<li>{e(x["g"].action)}</li>' for x in reversed(xs))
        + f'</ul><p><a href="/d/{e(xs[0]["g"].debate_id)}">Read the report and decide</a></p></div>' for xs in by.values())


def step_row(x: dict, where: bool, owner: bool = True) -> str:
    """One step of a task session: what was approved, by whom and when, and for a publish how it went."""
    from board.publish import by_lead
    from board.revision import short_rev

    e, g = html.escape, x["g"]
    lead = by_lead(g)
    pill = {"granted": "Approved", "declined": "Declined"}.get(g.state, "Not decided")
    because = f", because {'you' if owner else 'the Owner'} turned on “Decide without me”" if lead else ""
    how = (f"{pill} by {person(g.granted_by)}{because}, "
           f"{stamp(g.granted_at or g.requested_at)}" if g.state != "pending" else
           f"Asked {stamp(g.requested_at)}. Its task or session ended first")
    went = {"ok": " It went live.", "failed": " It didn't go live."}.get(g.outcome, " No report on it yet." if lead else "")
    link = (f' · <a href="/d/{e(g.debate_id)}">{e(x["title"])}</a>' if x["title"] else " · a deleted session") if where else ""
    which = f' · result {e(short_rev(g.revision))}' if g.revision else ""
    note = f'<div class="muted">Note: {e(g.note)}</div>' if g.note else ""
    return (f'<li style="overflow-wrap:anywhere"><span class="pill">{pill}</span> {e(g.action)}<div class="muted">{e(how)}.{went}'
            f'{which}{link}</div>{note}</li>')


def publish_card(d, owner: bool, project) -> str:
    """Who approves publishing in this session. Only the Owner changes it, with one button."""
    if d.mode != "tasks" or not d.settings.per_task or project is not None or d.status in ("done", "stopped", "failed"):
        return ""
    on, lead = bool(d.settings.lead_publishes), html.escape(d.name(d.origin))
    if not owner:
        return (f'<div class="card"><strong>{lead} approves publishing here</strong><p class="muted" style="margin-bottom:0">The '
                'Owner turned that on.</p></div>') if on else ""
    if on:
        return (f'<div class="card"><strong>Publishing goes ahead without you</strong><p>The chats discuss it. {lead} checks each '
                'version and approves it, and it is published at once. You get a message each time.</p><p class="muted">They still '
                "ask you before they spend money, contact people, delete something, or change access or real data, and after a "
                f'publish that didn\'t work. What waits for you now still needs your answer.</p><form method="post" '
                f'action="/d/{d.id}/ask-me-again"><button class="secondary">Ask me again</button></form></div>')
    return (f'<div class="card"><strong>Publishing waits for you</strong><p>Each time a version is ready to go live, the chats stop '
            f'until you approve it. Or let {lead} check and approve it, so they publish and go on by themselves.</p>'
            f'<form method="post" action="/d/{d.id}/decide-without-me"><button>Decide without me</button></form><p class="muted" '
            'style="font-size:.85rem;margin-bottom:0">Only for publishing what they build here. Money, messages to people, '
            "deleting, access and real data still wait for you. You can change it at any time.</p></div>")


def publish_setting_card(on: bool) -> str:
    """Who approves publishing in new task sessions, on the Settings page."""
    def pick(value: str, words: str, now: bool) -> str:
        return (f'<p style="margin:.25rem 0"><label><input type="radio" name="who" value="{value}"{" checked" if now else ""}> '
                f'{words}</label></p>')

    return ('<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Publishing in new task sessions</h2><form method="post" '
            'action="/me/publishing">' + pick("me", "Ask me each time", not on)
            + pick("lead", "Decide without me: the chat that leads checks each version and approves it", on)
            + '<p class="muted">You can change it for one session on its page. Everything else that needs your approval still '
              'waits for you. In a project, its three lists decide.</p><p><button>Save</button></p></form></div>')


# --- projects: approvals of single actions, the three lists, the runner -------------------------------------------


def _action_target(g) -> str:
    """What exactly an approval of one action covers."""
    e = html.escape
    rows = (f"<li>Command: <code>{e(g.command)}</code></li><li>Commit: <code>{e(g.commit)}</code></li>" if g.command
            else "<li>Done by hand: the board can't check or stop this one itself.</li>")
    return f"<ul style=\"overflow-wrap:anywhere\">{rows}<li>Result version: <code>{e(g.revision)}</code></li></ul>"


def action_card(x: dict, back: str, owner: bool, result: str = "", title: str = "") -> str:
    """One action waiting for the Owner, with exactly what it is for."""
    e, g = html.escape, x["g"]
    if x["paused"]:
        buttons = '<p class="muted">Its session is paused, so this waits too. Resume the session, then decide.</p>'
    elif owner:
        runs = (" The runner runs it in your own account, with your sign-ins, and so does any code in that commit it "
                "starts." if g.command else "")
        buttons = (f'<form method="post" action="/grants/{g.id}/approve"><input type="hidden" name="back" value="{e(back)}">'
                   '<label>Optional note for the agent<textarea name="note" maxlength="1000"></textarea></label>'
                   f'<p class="row"><button{" disabled" if x["problem"] else ""}>Approve</button> <button class="secondary" '
                   f'formaction="/grants/{g.id}/decline">Decline</button></p></form><p class="muted">It works once, for this '
                   f'version only, and ends after 24 hours.{runs}</p>')
    else:
        buttons = ('<p class="muted">Only the Owner can approve this. A comment saying "approved" doesn\'t count.</p>')
    head = "Your approval is needed" if owner and not x["paused"] else "Waiting for approval"
    where = f'<p>In <a href="/d/{e(g.debate_id)}">{e(x["title"])}</a></p>' if back == "/approvals" else ""
    problem = (f'<p class="error"><strong>{e(x["problem"])}.</strong> Approve is off. Decline it, and let the chats ask '
               'again.</p>' if x["problem"] and not x["paused"] else "")
    return (f'<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">{e(title)}{head}: '
            f'{e(g.action)}</h2>{where}{_action_target(g)}{problem}{full_report(result) if result else ""}{buttons}</div>')


def action_row(x: dict, back: str, title: str, owner: bool) -> str:
    """One decided action: what happened to it and, while it wasn't used, Take it back."""
    e, g = html.escape, x["g"]
    is_open = g.state == "granted" and g.used_at is None and g.revoked_at is None
    pill = ("Declined" if g.state == "declined" else "Approved" if is_open and not x["problem"]
            else "Used" if g.used_at is not None else "Ended")
    link = f' · <a href="/d/{e(g.debate_id)}">{e(title)}</a>' if title else ""
    how = "" if g.state == "declined" else (f"; {e(x['problem'] or g.revoke_reason or x['words'])}"
                                            + (f" {stamp(g.finished_at)}" if g.finished_at else ""))
    what = f"<code>{e(g.command)}</code> at commit <code>{e(g.commit[:12])}</code>, " if g.command else ""
    note = f". Note: {e(g.note)}" if g.note else ""
    take = (f'<form method="post" action="/grants/{g.id}/revoke" style="margin:.25rem 0"><input type="hidden" name="back" '
            f'value="{e(back)}"><button class="secondary">Take it back</button></form>'
            if is_open and not x["problem"] and owner else "")
    return (f'<li><span class="pill">{pill}</span> <strong>{e(g.action)}</strong>{link}<div>'
            f'{"Declined" if g.state == "declined" else "Approved"} by {e(person(g.granted_by))} {stamp(g.granted_at or 0)}'
            f'{how}.</div><div class="muted" style="font-size:.9rem;overflow-wrap:anywhere">{what}for version '
            f'<code>{e(g.revision)}</code>{note}</div>{take}</li>')


def _ask_first(question: str) -> str:
    return f' onsubmit="return confirm({html.escape(json.dumps(question))})"'


def projects_page(projects, clients, error: str = "") -> str:
    """The Owner's projects."""
    e = html.escape
    rows = "".join(f'<li><a href="/projects/{p["id"]}"><strong>{e(p["name"])}</strong></a>'
                   + (f' <span class="muted">for {e(p["client"])}</span>' if p["client"] else "")
                   + f'<div class="muted">{p["sessions"]} session{"" if p["sessions"] == 1 else "s"} · {e(p["runner"])}</div>'
                     '</li>' for p in projects)
    err = f'<p class="error">{e(error)}</p>' if error else ""
    options = "".join(f'<option value="{c["id"]}">{e(c["name"])}</option>' for c in clients)
    return page("Projects", f"""<h1>Projects</h1>{err}<p class="muted">A project keeps its seats, your rules, and what an agent
may do by itself, what waits for your approval and what never happens. One sentence in a chat then starts a round.</p>
<div class="card">{f'<ul>{rows}</ul>' if rows else '<p class="muted">None yet.</p>'}</div>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">New project</h2><form method="post" action="/projects"><p class="row">
<input name="name" placeholder="Name" maxlength="80" required><select name="client" aria-label="Client"><option value="">No
client</option>{options}</select><button>Add</button></p></form></div>""")


def _list_part(v: dict, which: str, note: str) -> str:
    e, at, rows = html.escape, f"/projects/{v['project'].id}", []
    for a in v["actions"]:
        if a.list != which:
            continue
        command = f"<div><code>{e(a.command)}</code></div>" if a.command and a.command != a.name else ""
        off = (f'<div class="muted">The agent can\'t run it until you move it to "{LIST_WORDS["ahead"]}".</div>'
               if a.place == "agent" and which == "ask" else "")
        moves = "".join(f'<form method="post" action="{at}/action/{a.id}"><input type="hidden" name="list" value="{to}">'
                        f'<button class="secondary">Move to “{LIST_WORDS[to]}”</button></form>'
                        for to in lists_for(a.place) if to != which)
        out = "" if a.place == "runner" else (
            f'<form method="post" action="{at}/action/{a.id}/remove"'
            + _ask_first(f'Take "{a.name}" off the lists?') + '><button class="secondary">Take out</button></form>')
        rows.append(f'<li><strong>{e(a.name)}</strong> <span class="muted">{e(PLACE_WORDS[a.place])}</span>{command}{off}'
                    f'<div class="muted" style="font-size:.85rem">Set by {e(a.changed_by)}, {stamp(a.changed_at)}</div>'
                    f'<div class="row" style="margin-top:.25rem">{moves}{out}</div></li>')
    return (f'<h3 style="font-size:1rem">{LIST_WORDS[which]}</h3><p class="muted">{note}</p>'
            + (f'<ul class="list">{"".join(rows)}</ul>' if rows else '<p class="muted">Nothing here.</p>'))


TEXT_HINTS = {
    "rules": ("What every seat should keep to, and decisions already made. The lead answers questions from this.",
              "Prices are always shown with cents."),
    "test": ("How the lead tests the real product at the end of a round.",
             "Open the menu page, press Download, and check the file against the page."),
    "publish": ("How a finished change goes live, and who does it.",
                "The site: push main. The booking app: I publish it by hand."),
    "links": ("Where things are. One per line.", "Live site: https://harbor-bakery.example")}
HOLDERS = (("worker", "Claude Code on my computer (the worker)"), ("claude", "A Claude chat"), ("gpt", "A ChatGPT chat"),
           ("grok", "A Grok chat"), ("person", "Me, on the board page"))


def _seat_form(at: str, seat_id: str, s: dict) -> str:
    """The form for one saved seat; `s`: what it holds now, or what was typed when the board couldn't save it."""
    e, holder = html.escape, "worker" if s.get("worker", True) else s["app"]
    picks = "".join(f'<option value="{k}"{" selected" if k == holder else ""}>{words}</option>' for k, words in HOLDERS)
    wide = 'style="width:100%"'
    return f"""<form method="post" action="{at}/seat{f"/{e(seat_id)}" if seat_id else ""}"><p><label>Name<input name="label"
maxlength="60" required value="{e(s.get("label", ""))}" placeholder="Site code" {wide}></label></p>
<p><label>Who holds it<br><select name="app" {wide}>{picks}</select></label></p>
<p><label>Job, in your words<textarea name="job" maxlength="1400">{e(s.get("job", ""))}</textarea></label></p>
<p><label>What it may change<textarea name="may" maxlength="500" style="min-height:3rem"
placeholder="Only the export package, on its own branch">{e(s.get("may", ""))}</textarea></label></p>
<p><label>Your name for its folder (only for the worker)<input name="folder" maxlength="60" value="{e(s.get("folder", ""))}"
placeholder="export package" {wide}></label></p>
<p style="font-size:.9rem"><label><input type="checkbox" name="must_pass" value="1"{" checked" if s.get("must_pass") else ""}> Must
pass results (it checks the others' work and gets no tasks)</label></p><p><button>{"Save" if seat_id else "Add seat"}</button></p>
</form>"""


def _setup_part(v: dict, draft: dict) -> str:
    """The saved setup: the seats, each with its worker, and the user's own texts."""
    e, at, setup, rows = html.escape, f"/projects/{v['project'].id}", v["setup"], []
    typed = draft.get("seat")

    def button(action: str, label: str, ask: str = "", quiet: bool = True) -> str:
        return (f'<form method="post" action="{action}"{_ask_first(ask) if ask else ""}>'
                f'<button{" class=secondary" if quiet else ""}>{label}</button></form>')

    for s in setup.seats:
        here, words = f"{at}/seat/{s.id}", v["workers"].get(s.id, "")
        who = ("me, on the board page" if s.app == "person" else "Claude Code on my computer" if s.worker
               else f"{DISPLAY[s.app]} chat")
        key = now = ""
        if s.worker:
            now = f'<div style="font-size:.9rem">Now: {e(words or "not connected to your computer yet")}.</div>'
            key = '<div class="row" style="margin-top:.25rem">' + (
                button(f"{here}/worker", "New worker key",
                       f"Make a new worker key for {s.label}? The one it uses now stops working at once.")
                + button(f"{here}/worker/remove", "End its key", f"End the worker key of {s.label}? The worker on your computer "
                         "stops working this seat at once.")
                if words else button(f"{here}/worker", "Connect my computer", quiet=False)) + "</div>"
        change = typed if typed and typed["id"] == s.id else s.__dict__
        rows.append(
            f'<li><strong>{e(s.label)}</strong> <span class="muted">({e(who)}{f", in “{e(s.folder)}”" if s.folder else ""}'
            f'{", must pass results" if s.must_pass else ""})</span><div>'
            + (f"Job: “{e(s.job)}”" if s.job else '<span class="muted">No job set.</span>') + "</div>"
            + (f'<div class="muted" style="font-size:.9rem">May change: {e(s.may)}</div>' if s.may else "") + now + key
            + f'<details{" open" if change is typed else ""}><summary style="padding:.4rem 0">Change</summary>'
            + _seat_form(at, s.id, change)
            + button(f"{here}/remove", "Take it out", f"Take {s.label} out of the setup?"
                     + (" Its worker key stops working at once." if s.worker else "")) + "</details></li>")
    fresh = typed if typed and not typed["id"] else {}
    texts = "".join(
        f'<p><label><strong>{TEXT_WORDS[n]}</strong> <span class="muted">{TEXT_HINTS[n][0]}</span><textarea name="{n}" '
        f'placeholder="{e(TEXT_HINTS[n][1])}">{e((draft.get("texts") or setup.texts())[n])}</textarea></label></p>'
        for n in TEXTS)
    filled = ", ".join(TEXT_WORDS[n].lower() for n in TEXTS if getattr(setup, n))
    intro = (f'<p class="muted">Save the seats and your texts once. Then one sentence in a chat starts a round. '
             f'{e(v["cant_start"])}</p>' if v["cant_start"] else _how_to_start(v["project"].name))
    return f"""{intro}{f'<ul class="list">{"".join(rows)}</ul>' if rows else ""}
<details{" open" if fresh or not rows else ""}><summary style="padding:.4rem 0">Add a seat</summary><p class="muted"
style="font-size:.9rem">The chat that starts the round leads, so it needs no seat here. Neither does an app without agents, such as
a website builder: add what is done there under “Add something done by hand”.</p>{_seat_form(at, "", fresh)}</details>
<details{" open" if draft.get("texts") else ""}><summary style="padding:.4rem 0">What every round knows</summary><p class="muted"
style="font-size:.9rem">{f"Saved: {e(filled)}." if filled else "Nothing saved yet."} Every seat reads this, so leave out passwords
and keys. It guides the agents but doesn't stop them: the three lists do.</p><form method="post" action="{at}/setup">{texts}<p>
<button>Save</button></p></form></details><p class="muted" style="font-size:.85rem;margin-bottom:0">Only you can change this, here.
A session that goes on keeps what it started with.</p>"""


def _how_to_start(name: str) -> str:
    return (f"<p>To start a round, say in the chat that should lead it: <strong>“Start a round on {html.escape(name)}: …”</strong> "
            "and what you want.</p>")


def seat_key_card(v: dict, seat_id: str, key: str, base: str) -> str:
    """A saved seat's new worker key, shown once, with what to do with it."""
    e, s = html.escape, v["setup"].seat(seat_id)
    folder = f" (you call it “{e(s.folder)}”)" if s and s.folder else ""
    return f"""<div class="card" style="border-color:var(--accent)">{H2}Connect your computer to {e(s.label if s else "the seat")}</h2>
<p>On the computer with the project, in the Ringkeeper Board folder, run <code>uv run board worker add</code>. It asks for these
two, and for the folder the agent may work in{folder}:</p><p>Board address: <code>{e(base)}</code></p>
<p style="overflow-wrap:anywhere">Worker key (shown only now): <code>{e(key)}</code></p><p class="muted">Then start it with
<code>uv run board worker run</code>. You do this once: the key runs this seat in every round of this project, and nothing else. It
can't lead, approve or start a round.</p></div>"""


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def project_page(v: dict, error: str = "", top: str = "", opened: str = "", draft: dict | None = None) -> str:
    """One project: what goes on now, then its setup, its three lists, the runner, its approvals and every change, folded.
    `opened`: the folded part a button was in. `draft`: what was typed when the board couldn't save it."""
    e, p, draft = html.escape, v["project"], draft or {}
    at, has = f"/projects/{p.id}", v["has_runner"]

    def rows(items: list[str], none: str = "None yet.") -> str:
        return f'<ul class="list">{"".join(items)}</ul>' if items else f'<p class="muted">{none}</p>'

    def fold(name: str, title: str, hint: str, inner: str, is_open: bool = False) -> str:
        """What is set once and rarely looked at stays folded, with one line on how it stands."""
        return (f'<details class="card" id="{name}"{" open" if is_open or opened == name else ""}><summary>{title} <span '
                f'class="muted" style="font-weight:normal">{e(hint)}</span></summary>{inner}</details>')

    new_key = _ask_first("Make a new runner key? The one it uses now stops working at once.") if has else ""
    off = (f'<form method="post" action="{at}/runner/remove"{_ask_first("Turn the runner off? Its key stops working at once.")}>'
           '<button class="secondary">Turn it off</button></form>') if has else ""
    sessions = [f'<li><a href="/d/{e(x["id"])}">{e(x["title"])}</a> <span class="pill">{e(x["status"])}</span></li>'
                for x in v["sessions"]]
    approvals = [f'<li><span class="pill">Waiting for you</span> <a href="/d/{e(x["g"].debate_id)}">{e(x["g"].action)}</a></li>'
                 if x["g"].state == "pending" else action_row(x, at, x["title"], True) for x in v["approvals"]]
    waiting = sum(x["g"].state == "pending" for x in v["approvals"])
    changes = [f'<li>{e(x["what"])} <span class="muted">· {e(x["by"])}, {stamp(x["at"])}</span></li>' for x in v["changes"]]
    client = f'<p class="muted">For {e(v["client"])}</p>' if v["client"] else ""
    err = f'<p class="error">{e(error)}</p>' if error else ""
    seats = len(v["setup"].seats)
    lists = f"""{_list_part(v, "ahead", "The agent does these without asking, besides work on its own branch.")}
{_list_part(v, "ask", "Everything new starts here. Each approval is for one exact version and works once.")}
{_list_part(v, "never", "These can't be asked for or approved.")}
<h3 style="font-size:1rem">Add something done by hand</h3><p class="muted">For what a person or a chat does itself, such as
publishing on a website. The board records your approval but can't stop a click there. Commands are typed on your computer, not
here.</p><form method="post" action="{at}/add"><p class="row"><input name="name" placeholder="publish the site" maxlength="60"
required><button>Add</button></p></form>"""
    runner = f"""<p>Now: {e(v["runner"])}.</p><p class="muted">It runs the commands you approve, in your own account, where the agent
can't reach it. Your computer has to be on.</p><div class="row"><form method="post" action="{at}/runner"{new_key}><button
class="secondary">{"New runner key" if has else "Set up the runner"}</button></form>{off}</div>"""
    ask = sum(a.list == "ask" for a in v["actions"])
    start = (f'<div class="card">{_how_to_start(p.name)}</div>'
             if v["now"]["session"] is None and not v["cant_start"] else "")
    return page(p.name, f"""<h1 style="font-size:1.4rem">{e(p.name)}</h1>{client}{err}{top}
<div id="live">{project_live(v["now"])}</div>{start}
{fold("setup", "Setup", _count(seats, "seat") if seats else "nothing saved yet", _setup_part(v, draft), bool(v["cant_start"] or draft))}
{fold("lists", "What agents may do", f"{_count(ask, 'action')} waiting for your approval each time", lists)}
{fold("runner", "The runner", v["runner"], runner)}
{fold("sessions", "Sessions", _count(len(sessions), "session"), rows(sessions))}
{fold("approvals", "Approvals", f"{waiting} waiting for you" if waiting else _count(len(approvals), "approval"), rows(approvals))}
{fold("changes", "Changes", "to the setup and the lists", rows(changes))}""", refresh_url=f"{at}/live")


def _needs(p: dict, at: str) -> list[str]:
    """The cards of the project page that wait for the user, with their buttons."""
    v, e = p["session"], html.escape
    if v is None:
        return []
    d, views, rounds = v["debate"], v["views"], v["rounds"]
    several, asks = len(views) > 1, bool(rounds and rounds.asks)
    out = [round_card(d, rounds, True, at)]
    out += [question_card(d, x, True, at) for x in views if x.question is not None and x.question.passed is not None]
    for x in v["actions"]:
        if x["g"].state == "pending":
            t = next((t for t in views if t.approval and f"turn:{t.approval.turn_id}" == x["g"].source), None)
            out.append(action_card(x, at, True, t.approval.result if t else "", t.title if t and several else ""))
    out += [request_card(g, at, True) for g in v["requests"]]
    # A result other seats still check needs nobody yet; one that was flagged, or that the user checks, does.
    mine = {x.key for x in v["seats"] if x.kind == "person" and x.user_id == v["viewer"]}
    out += [review_card(d, x, v["seats"], v["viewer"], True, x.title if several else "", at) for x in views
            if x.question is None and not asks
            and (x.status == "flagged" or (x.status == "in_review" and mine & set(x.pending_checks)))]
    stuck = [x for x in p["seats"] if x["now"].ask]
    if stuck:
        out.append(f'<div class="card" style="border-color:var(--accent)">{H2}'
                   + ("A seat needs a hand" if len(stuck) == 1 else f"{len(stuck)} seats need a hand")
                   + '</h2><ul class="list" style="overflow-wrap:anywhere">'
                   + "".join(f'<li><strong>{e(x["name"])}</strong> <span class="muted">({e(x["who"])})</span>: '
                             f'{e(x["now"].words)}</li>' for x in stuck) + "</ul></div>")
    return [x for x in out if x]


def _last_test_card(p: dict) -> str:
    e, t = html.escape, p["last_test"]

    def listed(xs) -> str:
        return ('<ul style="overflow-wrap:anywhere">' + "".join(f"<li>{e(x)}</li>" for x in xs) + "</ul>") if xs else ""

    if t is None:
        return (f'<div class="card">{H2}Last test</h2><p class="muted" style="margin-bottom:0">Nothing was tested yet. The lead '
                "tests the real product once a round's tasks are done.</p></div>")
    test, v = t["test"], p["session"]
    where = "" if v is not None and v["debate"].id == t["id"] else f', in <a href="/d/{e(t["id"])}">{e(t["title"])}</a>'
    skipped = (f'<p class="muted" style="margin-bottom:.25rem">Not tested:</p>{listed(test.not_tested)}' if test.not_tested
               else "")
    tested = (f'<details><summary style="padding:.4rem 0">What was tested</summary>{_said(test.tested)}</details>'
              if test.tested else "")
    return (f'<div class="card">{H2}Last test</h2><p><strong>'
            f'{f"{len(test.failed)} failed" if test.failed else "Nothing failed"}</strong> <span class="muted">· round '
            f'{test.round}, {stamp(t["at"])}{where}</span></p>{listed(test.failed)}{skipped}{tested}</div>')


def _stop_card(p: dict, at: str, paused: bool) -> str:
    e, v = html.escape, p["session"]
    running = (f'<p><strong>Still running on your computer:</strong> {e(", ".join(p["running"]))}. You approved it and it '
               "already started, so Stop doesn't end it.</p>" if p["running"] else "")
    if v is None:
        return f'<div class="card">{running}</div>' if running else ""
    d, go = v["debate"], ""
    if paused:
        go = (f'<form method="post" action="{at}/go" style="margin:0"><input type="hidden" name="session" value="{e(d.id)}">'
              '<button style="width:100%;padding:.8rem">Resume all seats</button></form><p class="muted" '
              'style="font-size:.85rem;margin-bottom:0">Everything goes on where it stopped. To end the session for good, press '
              f'Stop on <a href="/d/{e(d.id)}">its own page</a>.</p>')
    stop = ""
    if not paused or any(x["status"] != STATUS_WORDS["paused"] for x in p["others"]):
        sure = _ask_first("Stop all seats? Runs on your computer end within about 15 seconds. The work stays in its folders, and "
                          "you can go on later.")
        stop = (f'<form method="post" action="{at}/stop" style="margin:0"{sure}><button class="stop" style="width:100%;'
                'padding:.8rem">Stop all seats</button></form><p class="muted" style="font-size:.85rem;margin-bottom:0">Runs on '
                "your computer end within about 15 seconds, and chats get no more work. The work stays, and you can go on "
                "later. A command you approved that already started still finishes.</p>")
    return f'<div class="card">{running}{go}{stop}</div>'


def project_live(p: dict) -> str:
    """The part of the project page that says how things stand, for a phone first: what needs the user, what each seat
    does, the last test, and Stop. It refreshes by itself."""
    e, at, v = html.escape, f"/projects/{p['project'].id}", p["session"]
    paused = v is not None and v["debate"].status == "paused"
    top, now = "", ""
    if v is None:
        x = p["last"]
        last = (f' The last session: <a href="/d/{e(x["id"])}">{e(x["title"])}</a> <span class="pill">{e(x["status"])}</span>'
                if x else "")
        now = f'<div class="card">{H2}Now</h2><p style="margin-bottom:0">Nothing is going on.{last}</p></div>'
    else:
        d, r, waiting = v["debate"], v["rounds"], _needs(p, at)
        head = (f"Needs you ({len(waiting)})" if waiting else "Everything is stopped" if paused
                else "Nothing needs you right now")
        top = f'<h2 id="needs-you" style="font-size:1.1rem;margin-top:0">{head}</h2>{"".join(waiting)}'
        seats = "".join(f'<li><div class="row"><strong>{e(x["name"])}</strong><span class="st {x["now"].state}">'
                        f'{STATE_WORDS[x["now"].state]}</span></div><div class="muted" style="font-size:.9rem;overflow-wrap:'
                        f'anywhere">{e(x["now"].words)}</div></li>' for x in p["seats"])
        lead = [x for x in v["views"] if x.question is not None and x.question.passed is None]
        asked = (f'<details><summary style="padding:.4rem 0">{_count(len(lead), "question")} the lead is looking at</summary>'
                 + "".join(question_card(d, x, True, at) for x in lead) + "</details>" if lead else "")
        others = ("<p>Also not finished: " + ", ".join(f'<a href="/d/{e(x["id"])}">{e(x["title"])}</a> ({e(x["status"])})'
                                                       for x in p["others"]) + ".</p>" if p["others"] else "")
        which = f": round {r.now} of at most {r.most}" if r is not None else ""
        now = (f'<div class="card">{H2}{"Stopped" if paused else "Now"}{which}</h2><p style="overflow-wrap:anywhere"><a '
               f'href="/d/{e(d.id)}">{e(d.title)}</a></p><ul class="list">{seats}</ul>{asked}{others}</div>')
    return f"{top}{now}{_last_test_card(p)}{_stop_card(p, at, paused)}"


def runner_key_card(key: str, base: str) -> str:
    """The runner's new key, shown once, with what to do with it."""
    e = html.escape
    return f"""<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">The runner is ready to
set up</h2><p>On your computer, in <strong>your own</strong> account (not the agent's), in the Ringkeeper Board folder, run
<code>uv run board runner add</code>. It asks for these two, for the project's folder, and for the commands you may want to
approve:</p><p>Board address: <code>{e(base)}</code></p><p style="overflow-wrap:anywhere">Runner key (shown only now):
<code>{e(key)}</code></p><p class="muted">Then start it with <code>uv run board runner run</code>. The key works for this project
only. It can't approve anything.</p></div>"""


def _project_card(d, project, projects, owner: bool, seats: int = 0) -> str:
    """The Owner puts a task session in a project."""
    e = html.escape
    if d.mode != "tasks" or (project is None and not owner):
        return ""
    now = pick = ""
    if project is not None:
        name = f'<a href="/projects/{project.id}">{e(project.name)}</a>' if owner else e(project.name)
        now = (f'<p>{name}. <span class="muted">Its lists decide what goes ahead, what waits for approval and what never '
               'happens. Seats, jobs and switches change only on this page.</span></p>')
    if owner and d.settings.setup is None and d.status not in ("done", "stopped", "failed"):
        options = "".join(f'<option value="{p.id}"{" selected" if project is not None and p.id == project.id else ""}>'
                          f'{e(p.name)}</option>' for p in projects)
        pick = (f'<form method="post" action="/d/{d.id}/project"><p class="row"><select name="project" aria-label="Project">'
                f'<option value="0">No project</option>{options}</select><button class="secondary">Save</button></p></form>'
                if options else '<p class="muted">Not in a project. <a href="/projects">Make one</a> to set what an agent may '
                                'do by itself and what waits for you.</p>')
    save = (f'<form method="post" action="/d/{d.id}/save-setup"'
            + _ask_first("Copy this session's seats and jobs into the project's setup? Seats there with the same name are changed.")
            + '><button class="secondary">Save these seats to the project\'s setup</button></form>') \
        if owner and project is not None and seats > 1 else ""
    return (f'<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Project</h2>{now}{pick}{save}</div>'
            if now or pick else "")


def _add_seat_form(d, owner: bool) -> str:
    """The Owner adds a seat on the page."""
    if d.mode != "tasks" or not owner or d.status in ("done", "stopped", "failed"):
        return ""
    return (f'<details><summary>Add a seat</summary><form method="post" action="/d/{d.id}/add-seat"><p class="row"><input '
            'name="label" placeholder="Name, such as Reviewer" maxlength="60" required><select name="app" aria-label="Who holds '
            'it"><option value="claude">Claude</option><option value="gpt">ChatGPT</option><option value="grok">Grok</option>'
            '<option value="person">Me, on this page</option></select></p>'
            '<label>Job, in your words<textarea name="job" maxlength="2000"></textarea></label>'
            '<p class="row" style="font-size:.9rem"><label><input type="checkbox" name="must_pass" value="1"> Must pass '
            'results</label><label><input type="checkbox" name="gives_out_work" value="1"> Gives out work</label></p>'
            '<p><button>Add seat</button></p></form></details>')


def check_key_card(key_made, new_key: str = "") -> str:
    """The key Ringkeeper Connect uses to ask this board before a write, on the Settings page."""
    e = html.escape
    if new_key:
        key = (f"<p><strong>Your new check key</strong> (shown only now; the old one stops working):</p>"
               f"<p><code>{e(new_key)}</code></p><p class=\"muted\">Put it in Ringkeeper Connect, with this board's "
               "address, where you turn on \"Ask the board before every write\".</p>")
    elif key_made:
        key = f'<p class="muted">A check key was made {e(stamp(key_made))}. Making a new one stops the old one.</p>'
    else:
        key = '<p class="muted">No check key yet. Ringkeeper Connect needs one to ask this board before a write.</p>'
    return f"""<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Ringkeeper Connect's check key</h2>{key}
<form method="post" action="/me/check-key"><button class="secondary">Make a new key</button></form></div>"""


def files_panel(debate_id: str, files, can_add: bool, image_mb: float = 5) -> str:
    """The session's Files panel: the latest version of each file, its older versions, and a place to drop or paste a
    new one."""
    from board.files import size_text, type_word

    e = html.escape
    by_name: dict[str, list] = {}
    for f in files:
        by_name.setdefault(f.name.lower(), []).append(f)
    cards = []
    for vs in by_name.values():
        f = vs[0]
        if f.kind == "image":
            show = f'<a href="/files/{f.id}"><img src="/files/{f.id}" alt="{e(f.name)}" loading="lazy"></a>'
        elif f.kind == "link":
            show = f'<p><a href="{e(f.url)}" rel="noreferrer noopener" target="_blank">Open the link</a></p>'
        else:
            show = ""
        older = " ".join(f'<a href="/files/{o.id}">v{o.version}</a>' for o in vs[1:])
        size = "" if f.kind == "link" else f", {e(size_text(f.size))}"
        src = f' · from "{e(f.from_context)}"' if f.from_context else ""
        links = ("" if f.kind == "link" else f'<a href="/files/{f.id}?download=1">Download</a>') + (
            f'<a href="/files/{f.id}">Open</a>' if f.kind == "text" else "") + (
            f'<span class="muted">Older: {older}</span>' if older else "")
        cards.append(f"""<div class="file">{show}<strong>{e(f.name)}</strong> <span class="pill">v{f.version}</span>
<div class="muted" style="font-size:.85rem">{e(type_word(f.kind, f.mime))}{size} · {e(f.created_by or "someone")} · {stamp(f.created_at)}{src}</div>
{f'<div style="font-size:.9rem">{e(f.note)}</div>' if f.note else ""}
<div class="row" style="font-size:.85rem">{links}</div></div>""")
    add = ""
    if can_add:
        add = f"""<form method="post" action="/d/{e(debate_id)}/files" enctype="multipart/form-data"><div class="drop" id="drop">
<p class="muted" style="margin:0 0 .4rem">Drop a file here, paste an image, or pick one. Images up to {image_mb:g} MB, text
files up to 1 MB. Every seat you can direct can read it.</p>
<p class="row" style="margin:0"><input type="file" name="file" required><input name="name" placeholder="Name (optional)"
maxlength="120"><input name="note" placeholder="Note (optional)" maxlength="500"><button>Add file</button></p></div></form>"""
    shown = (f'<div class="files">{"".join(cards)}</div>' if files else
             '<p class="muted">No files yet. A chat shares one with share_file, or add one here.</p>')
    return f'<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Files</h2>{shown}{add}</div>'


def thread_page(d, transcript: str, status_line: str, rounds_cap: int = 4, requests=(),
                grants=(), role: str = "Owner", files=(), image_mb: float = 5, error: str = "", seats=(),
                viewer_id: int | None = None, headless_reason: str = "", views=(), rounds=None, may_answer=(),
                top: str = "", workers: dict | None = None, direct: dict | None = None,
                crew=(), project=None, projects=(), actions=(), steps=()) -> str:
    """`views`: a task session's lines of work (threads.view_of); `may_answer`: the seats whose questions this person may
    answer."""
    from board.team import CAN, COMMENT_HINT

    ended = d.status in ("done", "stopped", "failed")
    back = f"/d/{d.id}"
    owner = role == "Owner"
    can_approve, can_control, can_comment = role in CAN["approve"], role in CAN["control"], role in CAN["comment"]
    several = len(views) > 1
    controls = round_card(d, rounds, owner) + "".join(request_card(g, back, can_approve) for g in requests)
    controls += "".join(question_card(d, v, v.seat in may_answer) for v in
                        sorted((v for v in views if v.question), key=lambda v: v.question.passed is None))
    controls += "".join(review_card(d, v, list(seats), viewer_id, can_approve, v.title if several else "") for v in views
                        if v.status in ("in_review", "flagged") and v.question is None)
    for x in actions:
        if x["g"].state == "pending":
            v = next((v for v in views if v.approval and f"turn:{v.approval.turn_id}" == x["g"].source), None)
            controls += action_card(x, back, owner, v.approval.result if v else "", v.title if v and several else "")
    decided = "".join(action_row(x, back, "", owner) for x in actions if x["g"].state != "pending")
    for v in views if project is None else ():  # in a project each action is approved by itself, above
        if v.approval is None:
            continue
        title, items = v.title if several else "", "".join(f"<li>{html.escape(x)}</li>" for x in v.approval.asks)
        if not can_approve:
            controls += (f'<div class="card"><strong>{title}Waiting for approval</strong><ul>{items}</ul>'
                         f'{full_report(v.approval.result)}{WAIT_FOR_APPROVER}</div>')
            continue
        about = f'<input type="hidden" name="task" value="{v.n}">' if v.n else ""
        controls += f"""<div class="card"><strong>{title}Your approval is needed</strong>
<p>Your {html.escape(d.name(v.approval.by))} chat wants to:</p>
<ul>{items}</ul>{review_note(d.name(d.origin), v.approval.lead_notes)}{full_report(v.approval.result)}<form method="post" action="/d/{d.id}/approve">{about}<label>Note (optional)
<textarea name="text"></textarea></label><div class="row"><button>Approve</button>
<button class="secondary" formaction="/d/{d.id}/decline">Decline</button></div></form>
<p class="muted">Only the Owner or this client's Approver can approve these. The chats cannot, and a comment
saying "approved" doesn't count.</p></div>"""
    controls += publish_card(d, owner, project)
    if steps:
        controls += (f'<div class="card"><strong>{"Approved without you" if owner else "Approved by the lead"}</strong><ul class="list">'
                     + "".join(step_row(x, False, owner) for x in reversed(steps)) + "</ul></div>")
    if grants:
        controls += ('<div class="card"><strong>Approved writes in this session</strong><ul>'
                     + "".join(grant_row(g, back, "", can_approve) for g in grants) + "</ul></div>")
    if decided:
        controls += ('<div class="card"><h2 style="font-size:1.05rem;margin-top:0">Actions you decided on</h2><ul>'
                     f'{decided}</ul></div>')
    if d.status == "done" and d.mode != "tasks" and can_control:
        options = "".join(f'<option value="{n}">{n} more round{"s" if n > 1 else ""}</option>'
                          for n in range(1, rounds_cap + 1))
        controls += f"""<div class="card"><strong>Continue the debate</strong>
<p class="muted">Both sides read the conclusion and any dissent, debate what is still open, then write a new
conclusion.</p><form method="post" action="/d/{d.id}/extend"><div class="row">
<select name="rounds">{options}</select><button>Continue</button></div>
<label>What should they settle? (optional)<textarea name="text"></textarea></label></form></div>"""
    if not ended and not can_control and can_comment:
        controls += comment_box(d.id, COMMENT_HINT)
    elif not ended and not can_control:
        controls += f'<div class="card muted">You are a {html.escape(role)} here: you can read this session.</div>'
    if not ended and can_control:
        from board.transitions import TRIGGERS

        def offered(trigger: str) -> bool:  # only the buttons the status table allows right now
            t = TRIGGERS[trigger]
            return d.status in t["from"] and d.mode in t["modes"]

        buttons = [(a, label, c) for trigger, a, label, c in (
            ("user_resume", "resume", "Resume", ""), ("user_pause", "pause", "Pause", "secondary"),
            ("user_finalize", "finalize", "Finalize now", "secondary"), ("user_stop", "stop", "Stop", "secondary"),
        ) if offered(trigger)]
        btns = "".join(f'<form method="post" action="/d/{d.id}/{a}"><button class="{c}">{label}</button></form>'
                       for a, label, c in buttons)
        controls += f"""<div class="card"><div class="row">{btns}</div>{comment_form(d.id, COMMENT_HINT)}</div>"""
    live = thread_fragment(transcript, status_line, tasks_card(d, views))
    err = f'<p class="error">{html.escape(error)}</p>' if error else ""
    panel = files_panel(d.id, list(files), can_comment, image_mb)
    if seats:
        panel = seats_panel(d, list(seats), owner, headless_reason, workers, direct, crew, project is not None,
                            {v.seat for v in views if v.n}) + panel
    panel = rounds_panel(d, rounds, owner) + _project_card(d, project, projects, owner, len(seats)) + panel
    delete = (f'<form method="post" action="/d/{d.id}/delete" onsubmit="return confirm(\'Delete this session for good, '
              f'with its files? Approvals stay on record.\')"><p><button class="secondary">Delete this session</button> '
              f'<span class="muted">Deletes its turns, comments, documents and files. Approvals stay on record.</span>'
              f'</p></form>') if ended and owner else ""
    return page(d.title, f'{err}{top}{controls}<div id="live">{live}</div>{panel}{delete}',
                refresh_url=None if ended else f"/d/{d.id}/live", owner=owner, scripts=("/static/files.js",))


SWITCH_LABELS = [("gives_work", "gives_out_work", "Gives out work"), ("must_pass", "must_pass", "Must pass results"),
                 ("sees_every_version", "every_version", "Must see every version"),
                 ("runs_headless", "runs_on_its_own", "Runs on its own")]


def _said(text: str) -> str:
    """What a chat wrote, escaped, with its headings in bold."""
    body = re.sub(r"^#{1,4}\s+(.+)$", r"<strong>\1</strong>", html.escape(text), flags=re.M)
    return ('<div style="white-space:pre-wrap;overflow-wrap:anywhere;border-left:3px solid var(--line);'
            f'padding-left:.75rem">{body}</div>')


def tasks_card(d, views) -> str:
    """The session's tasks, each with who does it and where it stands."""
    from board.revision import short_rev

    if len(views) < 2:
        return ""
    e, rows, later, before = html.escape, [], any(v.round > 1 for v in views), 0
    for v in views:
        if later and v.round != before:
            rows.append(f"<li><strong>Round {v.round}</strong></li>")
        before = v.round
        text = v.thread.task.text
        what = " ".join(re.split(r"^#", re.sub(r"^#.*$", "", text, count=1, flags=re.M), flags=re.M)[0].split())
        name = d.name(v.seat)
        words = v.words.removeprefix(f"{name}: ")
        rows.append(f"<li><details><summary><strong>Task {v.n}</strong>: {e(what[:100])}{'…' if len(what) > 100 else ''}<br>"
                    f'<span class="muted">{e(name)}{f" · {e(short_rev(v.revision))}" if v.revision else ""} · {e(words)}</span>'
                    f"</summary>{_said(text)}</details></li>")
    return (f'<div class="card"><strong>Tasks</strong><ul style="overflow-wrap:anywhere">{"".join(rows)}</ul></div>')


def _back(back: str) -> str:
    """A button pressed on the project page comes back to it."""
    return f'<input type="hidden" name="back" value="{html.escape(back)}">' if back else ""


def round_card(d, r, owner: bool, back: str = "") -> str:
    """After the last round something still failed: the Owner decides."""
    from board.rounds import things

    if r is None or not r.asks or r.test is None:
        return ""

    def listed(xs) -> str:
        return ('<ul style="overflow-wrap:anywhere">' + "".join(f"<li>{html.escape(x)}</li>" for x in xs) + "</ul>")

    def button(choice: str, label: str, attrs: str = "", cls: str = "") -> str:
        return (f'<form method="post" action="/d/{d.id}/round"{attrs}>{_back(back)}<input type="hidden" name="round" value="{r.now}">'
                f'<input type="hidden" name="choice" value="{choice}"><button class="{cls}">{label}</button></form>')

    n = len(r.test.failed)
    left = (f'<p class="muted" style="margin-bottom:.25rem">Not tested:</p>{listed(r.test.not_tested)}'
            if r.test.not_tested else "")
    if owner:
        sure = _ask_first(f"Finish now, although {things(n)} still {'fails' if n == 1 else 'fail'}? A finished session can't be "
                          "opened again.")
        end = (f'<div class="row">{button("more", "One more round") if r.can_add else ""}'
               f'{button("finish", "Finish", sure, "secondary")}</div><p class="muted" style="font-size:.85rem">'
               + ("In one more round the lead gives out tasks for what failed, and tests again." if r.can_add else
                  "This session has had all the rounds or tasks it can. Finish it, and open a new one for the rest.") + "</p>")
    else:
        end = '<p class="muted">The Owner decides: one more round, or finish.</p>'
    return (f'<div class="card" style="border-color:var(--accent)"><strong>Round {r.now} is done, and {things(n)} still '
            f'failed</strong>{listed(r.test.failed)}{left}{end}</div>')


def rounds_panel(d, r, owner: bool) -> str:
    """Which round it is, what the last test found, and the number of rounds, which only the Owner changes."""
    if r is None or d.status in ("done", "stopped", "failed"):
        return ""
    last = ("Once every task of a round is finished, the lead tests the real product. What fails becomes the next round."
            if r.test is None else f"The test of round {r.test.round}: "
            + (f"{len(r.test.failed)} failed." if r.test.failed else "nothing failed."))
    form = ""
    if owner:
        options = "".join(f'<option value="{n}"{" selected" if n == r.most else ""}>{n}</option>'
                          for n in range(r.now, r.max + 1))
        form = (f'<form method="post" action="/d/{d.id}/rounds" class="row"><label>Most rounds <select name="rounds">{options}'
                '</select></label><button class="secondary">Save</button></form><p class="muted" style="font-size:.85rem;'
                'margin-bottom:0">The session ends sooner when nothing fails. Only you can change this number.</p>')
    return f'<div class="card"><strong>Round {r.now} of at most {r.most}</strong><p class="muted">{last}</p>{form}</div>'


def question_card(d, v, may: bool, back: str = "") -> str:
    """A question a task waits for. The user can answer it at any time: it needs them only once the lead passed it on."""
    e, q = html.escape, v.question
    who, lead, mine = e(d.name(v.seat)), e(d.name(d.origin)), q.passed is not None
    head = (f"{who} asked a question" if not mine else f"{who} has a question for you" if may
            else f"{who}'s question waits for an answer")
    has_it = ("" if mine else f'<p class="muted">{lead} has it now and answers it, or passes it to you.'
              + (" You can also answer it here." if may else "") + "</p>")
    passed = (f'<p class="muted" style="margin-bottom:.25rem">{lead} couldn\'t answer it:</p>{_said(q.passed)}'
              if q.passed else "")
    if may:
        form = (f'<form method="post" action="/d/{d.id}/answer">{_back(back)}<input type="hidden" name="task" value="{v.n}"><input '
                f'type="hidden" name="question" value="{q.n}"><label style="display:block;margin-top:1rem">Your answer'
                '<textarea name="text" required maxlength="4000"></textarea></label><p><button>Send the answer</button></p>'
                '</form><p class="muted" style="font-size:.85rem">Only this task waits for it. An answer approves nothing: '
                "approvals have their own buttons. Don't write passwords or keys here.</p>")
    else:
        form = f'<p class="muted">Only the Owner, or an Approver who can direct {who}, can answer it.</p>'
    accent = ' style="border-color:var(--accent)"' if mine else ""
    return (f'<div class="card"{accent}><strong>Task {v.n}: {head}</strong>{has_it}{_said(q.text)}<p class="muted" '
            f'style="margin-bottom:.25rem">Why it matters:</p>{_said(q.why)}{passed}{form}</div>')


def review_card(d, v, seats, viewer_id: int | None, can_approve: bool, title: str = "",
                back_to: str = "") -> str:
    """A result being checked, or flagged for the user: Accept anyway, Send back, and a person seat's own check. Each
    button names the version it was pressed on; the board refuses it if a newer version arrived meanwhile."""
    from board.revision import short_rev

    e, pending, revision, version_lines = html.escape, v.pending_checks, v.revision, v.version_lines
    which = f" · version {e(short_rev(revision))}" if revision else ""
    rev = f'{_back(back_to)}<input type="hidden" name="revision" value="{e(revision)}">'
    lines = ('<ul class="muted" style="font-size:.9rem">' + "".join(f"<li>{e(x)}</li>" for x in version_lines)
             + "</ul>") if version_lines else ""
    flagged = v.status == "flagged"
    mine = next((x for x in seats if x.kind == "person" and x.user_id == viewer_id and x.key in pending), None)
    names = " and ".join(d.name(k) for k in pending) or "the checkers"
    head = title + (f"Waiting for you: {e((v.reason or 'a checker wants you to look at the latest result').rstrip('.'))}"
                    if flagged else f"Being checked by {e(names)}") + which
    buttons = ""
    if can_approve:
        back = (f' <button class="secondary" formaction="/d/{d.id}/send-back">Send back</button>' if flagged else "")
        buttons = (f'<form method="post" action="/d/{d.id}/accept-anyway">{rev}<label>Optional note<textarea name="note" '
                   f'maxlength="1000"></textarea></label><p class="row"><button>Accept anyway</button>{back}</p></form>'
                   '<p class="muted" style="font-size:.85rem">Accept anyway gives the result to the lead now and is '
                   f'logged. Send back returns it to the worker with your note.{"" if back_to else " Stop is below."}</p>')
    check = ""
    if mine is not None:
        check = (f'<form method="post" action="/d/{d.id}/check">{rev}<h3 style="font-size:1rem">Your check, as '
                 f'{e(mine.label)}{which}</h3><p class="row"><label><input type="radio" name="verdict" value="pass" required> '
                 'Pass</label><label><input type="radio" name="verdict" value="fix"> Fix</label><label><input '
                 'type="radio" name="verdict" value="flag"> Flag for me later</label></p><label>Notes<textarea '
                 'name="notes" required maxlength="4000"></textarea></label><label>Changes (for fix, one per line)'
                 '<textarea name="changes" maxlength="4000"></textarea></label><p><button>Post my check</button></p>'
                 '</form>')
    return (f'<div class="card" style="border-color:var(--accent)"><strong>{head}</strong>{lines}{buttons}{check}</div>')


def _worker_forms(d, x) -> str:
    """Give a Claude seat of a task session to the worker program, or take it back."""
    if d.mode != "tasks" or x.app != "claude" or x.key == d.origin or x.kind in ("person", "headless"):
        return ""
    at, label = f"/d/{d.id}/seat/{html.escape(x.key)}/worker", x.label

    def form(action: str, button: str, ask: str = "") -> str:
        sure = f' onsubmit="return confirm({html.escape(json.dumps(ask))})"' if ask else ""
        return (f'<form method="post" action="{action}"{sure} style="margin:.25rem 0"><button class="secondary">{button}'
                '</button></form>')

    if x.saved_seat:
        return (form(f"{at}/remove", "Take it back from the worker", f"Take {label} back from the worker for this session? The "
                     "seat then waits for a chat.") if x.kind == "worker" else "") + (
            f'<p class="muted" style="font-size:.9rem">Its worker key is on the <a href="/projects/{d.project_id}">project '
            'page</a>.</p>' if x.kind == "worker" else "")
    if x.kind == "worker":
        return (form(at, "New worker key", f"Make a new worker key for {label}? The one it uses now stops working at once.")
                + form(f"{at}/remove", "Take it back from the worker", f"Take {label} back from the worker? Its key stops "
                       "working at once, and the seat waits for a chat."))
    return form(at, "Run it with the worker on my computer",
                f"Give {label} to the worker? The chat that holds it now loses the seat." if x.joined else "")


def worker_key_card(label: str, key: str, base: str) -> str:
    """The new worker key, shown once, with what to do with it."""
    e = html.escape
    return f"""<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">
{e(label)} is ready for the worker</h2><p>On the computer with the project, in the Ringkeeper Board folder, run
<code>uv run board worker add</code>. It asks for these two, and for the folder the agent may work in:</p>
<p>Board address: <code>{e(base)}</code></p><p>Worker key (shown only now): <code>{e(key)}</code></p>
<p class="muted">Then start it with <code>uv run board worker run</code>. The key runs this one seat of this one session
and nothing else: it can't lead, approve or read other sessions.</p></div>"""


def held_count(n: int) -> str:
    """At the top of the session: how many messages a seat didn't get. HTML that the thread's markdown passes through."""
    if not n:
        return ""
    return (f'<p><strong>{n} message{"" if n == 1 else "s"} held</strong> <span class="muted">See below which seat didn\'t '
            "get it, and why.</span></p>\n\n")


def held_under(debate_id: str, comment_id: int, x: dict) -> str:
    """Under a message: the seats it wasn't sent to and why, with Send it on, and the seats someone sent it on to."""
    e = html.escape
    out = []
    for h in x["held"]:
        send = (f'<form method="post" action="/d/{e(debate_id)}/comment/{comment_id}/send"><input type="hidden" '
                f'name="seat" value="{e(h["key"])}"><button class="secondary">Send it on</button></form>'
                if h["can_send"] else "")
        out.append(f'<div class="row" style="margin:0 0 .5rem 40px"><span class="muted" style="flex:1 1 14rem">'
                   f'{e(h["why"])}</span>{send}</div>')
    out += [f'<div class="muted" style="margin:0 0 .5rem 40px">Sent on to {e(p["label"])} by {e(p["name"])}, '
            f'{datetime.fromtimestamp(p["at"]):%b %d %H:%M}.</div>' for p in x["sent_on"]]
    return f'<div>{"".join(out)}</div>'


DIRECT_CHOICES = [("everyone", "Everyone in the session (me, and this client's Commenters and Approvers)"),
                  ("approvers", "Me and Approvers"), ("owner", "Only me"), ("custom", "People I pick:")]


def _direct_form(d, x, crew) -> str:
    """The Owner chooses who can direct a seat."""
    e = html.escape
    picks = "".join(
        f'<label style="display:block;margin-left:1.5rem"><input type="checkbox" name="person" value="{m["user_id"]}"'
        f'{" checked" if x.direct.mode == "custom" and m["user_id"] in x.direct.people else ""}> {e(m["name"])} '
        f'<span class="muted">({e(m["role"])})</span></label>' for m in crew) or (
        '<div class="muted" style="margin-left:1.5rem">No Commenters or Approvers on this client\'s team yet.</div>')
    modes = "".join(
        f'<label style="display:block"><input type="radio" name="mode" value="{mode}"'
        f'{" checked" if x.direct.mode == mode else ""}{" disabled" if mode == "custom" and not crew else ""}> {words}'
        '</label>' for mode, words in DIRECT_CHOICES)
    return (f'<form method="post" action="/d/{d.id}/seat/{e(x.key)}/direct"><fieldset style="border:1px solid var(--line);'
            'border-radius:8px;margin:.5rem 0;min-width:0"><legend>Who can direct this seat</legend>'
            f'{modes}{picks}<p class="muted" style="font-size:.85rem">Messages from anyone else stay on this page until '
            'you press Send it on. You can always direct every seat. Directing never approves anything.</p>'
            '<p><button>Save who can direct it</button></p></fieldset></form>')


def seats_panel(d, seats, owner: bool, headless_reason: str = "", workers: dict | None = None,
                direct: dict | None = None, crew=(), in_project: bool = False, working=()) -> str:
    """Each seat with its job and switches; the Owner can change them, and undo a change another seat made. `working`: the
    seats that have or had a task."""
    from board.models import DISPLAY, partner_of
    from board.seats import NO_HEADLESS_GROK

    e = html.escape
    ended = d.status in ("done", "stopped", "failed")
    rows = []
    for x in seats:
        not_alone = NO_HEADLESS_GROK if x.app == "grok" else headless_reason
        kind = ("person on the board page" if x.kind == "person" else "runs on its own" if x.kind == "headless"
                else "Claude Code" if x.kind == "code" else "Claude Code, run by the worker on your computer"
                if x.kind == "worker" else f"{DISPLAY.get(x.app, 'Claude')} chat")
        role = ("lead" if d.mode == "tasks" else "opened it") if x.key == d.origin else (
            ("does the work" if d.mode == "tasks" else "other side") if x.key == partner_of(d) else "does the work" if x.key in working
            else "")
        on = ", ".join(label for k, _, label in SWITCH_LABELS if getattr(x, k))
        when = f", {datetime.fromtimestamp(x.job_at):%b %d %H:%M}" if x.job_at else ""
        view = (f'<strong>{e(x.label)}</strong> <span class="muted">({e(kind)}{", " + role if role else ""})</span>'
                f'<div>{f"Job: &ldquo;{e(x.job)}&rdquo;" if x.job else "<span class=muted>No job set.</span>"}'
                f'{f" <span class=muted>· set by {e(x.job_by)}{when}</span>" if x.job_by else ""}</div>'
                + (f'<div class="muted" style="font-size:.9rem">{e(on)}</div>' if on else "")
                + (f'<div class="muted" style="font-size:.9rem">Who can direct this seat: {e(direct[x.key])}</div>'
                   if x.key in (direct or {}) else "")
                + (f'<div class="muted" style="font-size:.9rem">{e(x.wait_reason)}</div>' if x.wait_reason else "")
                + (f'<div style="font-size:.9rem">Now: {e((workers or {}).get(x.key, ""))}.</div>'
                   if x.kind == "worker" else ""))
        if not owner or ended:
            rows.append(f"<li>{view}</li>")
            continue
        if d.mode not in ("live", "tasks"):  # a background debate: its two sides have no jobs or switches
            rows.append(f"<li>{view}<details><summary>Change</summary>{_direct_form(d, x, crew)}</details></li>")
            continue
        off = f' disabled title="{e(not_alone)}"'
        boxes = "".join(
            f'<label style="margin-right:.75rem"><input type="checkbox" name="{name}" value="1"'
            + (" checked" if getattr(x, k) else "")
            + (off if name == "runs_on_its_own" and not_alone and not x.runs_headless else "")
            + f'> {label}</label>' for k, name, label in SWITCH_LABELS)
        undo = (f'<form method="post" action="/d/{d.id}/seat/{e(x.key)}/undo" style="margin:.25rem 0"><button '
                f'class="secondary">Undo the last change</button></form>' if x.job_undo is not None else "")
        free = (f'<form method="post" action="/d/{d.id}/seat/{e(x.key)}/free" style="margin:.25rem 0"'
                + _ask_first(f"Let another chat take {x.label}? The chat that holds it now loses the seat.")
                + '><button class="secondary">Let another chat take it</button></form>'
                if in_project and x.key != d.origin and x.joined and x.kind in ("chat", "code", "agent") else "")
        why = f'<p class="muted" style="font-size:.85rem">{e(not_alone)}</p>' if not_alone else ""
        rows.append(f'<li>{view}<details><summary>Change</summary><form method="post" action="/d/{d.id}/seat/{e(x.key)}">'
                    f'<label>Job, in your words<textarea name="job" maxlength="2000">{e(x.job)}</textarea></label>'
                    f'<p class="row" style="font-size:.9rem">{boxes}</p>{why}<p><button>Save</button></p></form>'
                    f'{"" if x.kind == "person" else _direct_form(d, x, crew)}{undo}{free}'
                    f'{_worker_forms(d, x)}</details></li>')
    return ('<div class="card"><strong>Seats</strong><ul>' + "".join(rows) + f'</ul>{_add_seat_form(d, owner)}<p class="muted" '
            'style="font-size:.85rem;margin-bottom:0">'
            + ("This session is in a project, so seats, jobs and switches change only here." if in_project else
               'Tell a chat its job in your words ("your job here is to fact-check every claim"), or ask the lead to bring '
               "in another seat.") + ' A job never approves anything or changes access.</p></div>')


def comment_form(debate_id: str, hint: str) -> str:
    return f"""<form method="post" action="/d/{debate_id}/comment" style="margin-top:.75rem">
<label>Add a comment for the next turn<textarea name="text" required maxlength="4000"></textarea></label>
<p class="muted" style="margin:.25rem 0">{html.escape(hint)}</p>
<p><button>Add comment</button></p></form>"""


def comment_box(debate_id: str, hint: str) -> str:
    return f'<div class="card">{comment_form(debate_id, hint)}</div>'


def link_box(label: str, url: str, note: str = "") -> str:
    e = html.escape
    return (f'<div class="card" style="border-color:var(--accent)"><strong>{e(label)}</strong>'
            f'<p><input readonly value="{e(url)}" style="width:100%" onclick="this.select()"></p>'
            f'<p class="muted">{e(note)}</p></div>')


ROLE_HELP = {"Viewer": "reads the sessions", "Commenter": "reads and comments",
             "Approver": "reads, comments, and approves or revokes this client's writes and task steps"}


def team_home(clients, me: dict, error: str = "", notice: str = "") -> str:
    e = html.escape
    rows = "".join(f'<li><a href="/team/{c["id"]}">{e(c["name"])}</a> <span class="muted">· {c["people"]} '
                   f'teammate(s)</span></li>' for c in clients) or '<li class="muted">No clients yet.</li>'
    err = f'<p class="error">{e(error)}</p>' if error else ""
    ok = f'<p class="pill">{e(notice)}</p>' if notice else ""
    return page("Team", f"""<h1>Team</h1>{err}{ok}
<p class="muted">Bring teammates into one client's sessions. They sign in with a one-time link, see only the clients you
invite them to, and use this web page only (the chat tools stay yours). Viewer reads; Commenter also comments; Approver
also approves and revokes that client's writes and task steps. A comment is never an approval.</p>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Clients</h2><ul>{rows}</ul>
<form method="post" action="/team/clients" class="row"><input name="name" placeholder="Client name" required maxlength="120">
<button class="secondary">Add a client</button></form>
<p class="muted">A session belongs to a client when the chat opened it with that client's name.</p></div>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">You</h2>
<form method="post" action="/me"><div class="row"><label>Your name, shown on your comments and approvals<br>
<input name="name" value="{e(me.get('name') or '')}" maxlength="80"></label>
<label>Your email, for team emails (optional)<br><input type="email" name="email" value="{e(me.get('email') or '')}"></label>
</div><p><button class="secondary">Save</button></p></form></div>""")


def team_page(client: dict, members, invites, links=(), error: str = "", notice: str = "", email_on: bool = False) -> str:
    e = html.escape
    err = f'<p class="error">{e(error)}</p>' if error else ""
    ok = f'<p class="pill">{e(notice)}</p>' if notice else ""
    shown = "".join(link_box(*x) for x in links)

    def role_select(current: str) -> str:
        return "".join(f'<option value="{r}"{" selected" if r == current else ""}>{r}</option>' for r in ROLE_HELP)

    people = "".join(
        f"""<li><strong>{e(m['name'] or m['email'])}</strong> <span class="muted">{e(m['email'])} · {e(m['role'])}</span>
<form method="post" action="/team/{client['id']}/people/{m['user_id']}" class="row" style="margin:.25rem 0">
<select name="role">{role_select(m['role'])}</select><button class="secondary" name="do" value="role">Change role</button>
<button class="secondary" name="do" value="signin">Sign-in link</button>
<button class="secondary" name="do" value="remove" onclick="return confirm('Remove {e(m['name'] or m['email'])}? They are signed
out at once, and approvals they gave for this client stop working.')">Remove</button></form></li>""" for m in members) \
        or '<li class="muted">Nobody yet.</li>'
    waiting = "".join(f'<li>{e(i["email"])} · {e(i["role"])} <span class="muted">· invited, link valid until '
                      f'{datetime.fromtimestamp(i["expires_at"]):%b %d %H:%M}</span></li>' for i in invites)
    connect = (f'<p class="muted">Ringkeeper Connect calls this client <code>{e(client["connect_id"])}</code>. That only '
               "labels it: access comes from this team list alone.</p>" if client.get("connect_id") else "")
    how = ("The board emails the link, and shows it here too." if email_on else
           "This board has no email settings, so copy the link and send it yourself.")
    return page(f"Team: {client['name']}", f"""<h1>Team: {e(client['name'])}</h1>{err}{ok}{shown}
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">People</h2><ul>{people}</ul>
{f'<p class="muted">Invited, not joined yet:</p><ul>{waiting}</ul>' if waiting else ''}{connect}</div>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Invite someone</h2>
<form method="post" action="/team/{client['id']}/invite"><div class="row">
<input name="name" placeholder="Name" required maxlength="80"><input type="email" name="email" placeholder="Email" required>
<select name="role">{role_select('Commenter')}</select><button>Invite</button></div></form>
<p class="muted">The invite link works once, for 7 days. {how} Viewer {ROLE_HELP['Viewer']}; Commenter
{ROLE_HELP['Commenter']}; Approver {ROLE_HELP['Approver']}.</p></div>
<div class="card"><form method="post" action="/team/{client['id']}/rename" class="row">
<input name="name" value="{e(client['name'])}" maxlength="120"><button class="secondary">Rename the client</button></form></div>""")


def agent_keys_card(keys: list[dict], public_url: str, new_key: str = "", new_side: str = "", error: str = "") -> str:
    """Keys for always-on agents (OpenClaw and other MCP clients that can't open the chat apps' sign-in page)."""
    e = html.escape
    sides = {"claude": "Claude", "gpt": "ChatGPT"}
    shown = ""
    if new_key:
        snippet = ('{\n  "mcp": {\n    "servers": {\n      "ringkeeper-board": {\n'
                   f'        "url": "{public_url}/agent/mcp",\n        "transport": "streamable-http",\n'
                   f'        "headers": {{ "Authorization": "Bearer {new_key}" }},\n'
                   '        "requestTimeoutMs": 120000\n      }\n    }\n  }\n}')
        shown = (f'<p><strong>The new key</strong> (shown only now; copy it before you leave this page):</p>'
                 f'<p><code>{e(new_key)}</code></p><p>It plays the <strong>{e(sides.get(new_side, new_side))}</strong> '
                 f'side. Give your agent this address and the key:</p><p><code>{e(public_url)}/agent/mcp</code></p>'
                 f'<details><summary>For OpenClaw: add this to <code>openclaw.json</code></summary>'
                 f'<pre style="white-space:pre-wrap">{e(snippet)}</pre></details>')
    rows = "".join(
        f'<li>{e(k["name"])} <span class="muted">({e(sides.get(k["side"], k["side"]))} side, made {e(stamp(k["created_at"]))}'
        f'{", last used " + e(stamp(k["last_used_at"])) if k.get("last_used_at") else ", not used yet"})</span> '
        f'<form method="post" action="/me/agent-keys/{int(k["id"])}/revoke" style="display:inline">'
        f'<button class="secondary">Revoke</button></form></li>' for k in keys)
    listed = f"<ul>{rows}</ul>" if rows else '<p class="muted">No agent keys yet.</p>'
    err = f'<p class="error">{e(error)}</p>' if error else ""
    return f"""<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Agent keys</h2>
<p class="muted">For an always-on agent, such as OpenClaw, that takes part in debates without a chat window. Each key
plays one side and can do what your Claude and ChatGPT chats can do on this board, so keep it private. Revoke a key you no
longer use.</p>{err}{shown}{listed}
<form method="post" action="/me/agent-keys" class="row"><input name="name" placeholder="Name, e.g. OpenClaw" maxlength="60" required>
<select name="side"><option value="claude">Claude side</option><option value="gpt">ChatGPT side</option></select>
<button>Make a key</button></form></div>"""


def settings_page(me: dict, owner: bool, notice: str = "", keys: str = "") -> str:
    e = html.escape
    ok = f'<p class="pill">{e(notice)}</p>' if notice else ""
    opts = {"all": "Everything: mentions, approvals waiting (Approvers), sessions done",
            "mentions": "Only when someone @mentions me", "none": "No email"}
    radios = "".join(f'<p style="margin:.25rem 0"><label><input type="radio" name="notify" value="{k}"'
                     f'{" checked" if (me.get("notify") or "all") == k else ""}> {e(v)}</label></p>' for k, v in opts.items())
    return page("Settings", f"""<h1>Settings</h1>{ok}<div class="card"><form method="post" action="/me">
<p><strong>Email from the board</strong>{'' if me.get('email') else ' <span class="muted">(add your email on the Team page first)</span>'}</p>
{radios}<p class="muted">Emails only say what happened and link here. They never quote a comment or a session.</p>
<p><button>Save</button></p></form></div>{keys}""", owner=owner)


def link_page(info: dict, action: str, error: str = "") -> str:
    e = html.escape
    if error:
        return page("Sign in", f'<div class="card" style="max-width:30rem;margin:3rem auto"><p class="error">{e(error)}</p>'
                               '<p><a href="/login">Go to the sign-in page</a></p></div>', signed_in=False)
    what = (f"Join {e(info['client'])} on Ringkeeper Board as {e(info['role'])}" if info["kind"] == "invite"
            else "Sign in to Ringkeeper Board")
    hello = f"Hello {e(info['name'])}. " if info.get("name") else ""
    return page("Sign in", f"""<div class="card" style="max-width:30rem;margin:3rem auto"><h1 style="font-size:1.3rem;margin-top:0">
{what}</h1><p>{hello}This link works once.</p><form method="post" action="{e(action)}"><button>Continue</button></form></div>""",
                signed_in=False)


FAVICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><defs><linearGradient id="g" x1="0" x2="1">
<stop offset="0" stop-color="#22d3ee"/><stop offset="1" stop-color="#a855f7"/></linearGradient></defs>
<rect width="64" height="64" rx="14" fill="#0b1a4a"/><circle cx="32" cy="32" r="21" fill="none" stroke="url(#g)" stroke-width="6"/>
<rect x="17" y="20" width="18" height="12" rx="4" fill="#fff"/><rect x="29" y="27" width="18" height="12" rx="4" fill="#a855f7"/></svg>"""
