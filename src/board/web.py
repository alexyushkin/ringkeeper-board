"""The board's web page: sign-in, the debate list, and a thread view that refreshes itself, with
comment, pause, resume, stop and finalize controls. Plain server-rendered HTML."""

from __future__ import annotations

import html
import re
from datetime import datetime

import markdown as md

from board.grants import env_changed, env_label, env_mismatch, scope_label, scope_means, stamp
from board.transcript import STATUS_WORDS, summary_line

STYLE = """
:root{--bg:#0b1020;--card:#141a2e;--text:#e8ecf7;--muted:#9aa4bf;--accent:#7c5cff;--cyan:#22d3ee;--line:#26304d}
@media (prefers-color-scheme: light){:root{--bg:#f6f7fb;--card:#fff;--text:#141a2e;--muted:#5b647d;--line:#e3e6ef}}
*{box-sizing:border-box}body{margin:0;font:16px/1.55 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--text)}
header{display:flex;align-items:center;gap:.75rem;padding:1rem 1.5rem;border-bottom:1px solid var(--line)}
header a{color:var(--text);text-decoration:none;font-weight:600}header .sp{flex:1}
main{max-width:56rem;margin:0 auto;padding:1.5rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.25rem;margin:0 0 1rem}
.muted{color:var(--muted)}.pill{display:inline-block;padding:.1rem .6rem;border-radius:99px;background:var(--line);font-size:.85rem}
a{color:var(--cyan)}table{border-collapse:collapse}td,th{border:1px solid var(--line);padding:.3rem .5rem}
input,select,textarea,button{font:inherit;border-radius:8px;border:1px solid var(--line);padding:.5rem .7rem;background:var(--bg);color:var(--text)}
button{background:var(--accent);border:0;color:#fff;cursor:pointer}button.secondary{background:var(--line);color:var(--text)}
textarea{width:100%;min-height:4.5rem}.row{display:flex;gap:.5rem;flex-wrap:wrap;align-items:center}
.what{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem;margin:.5rem 0}.what dt{color:var(--muted)}.what dd{margin:0}
button[disabled]{opacity:.45;cursor:not-allowed}.error{color:#f87171}
.thread h2{border-top:1px solid var(--line);padding-top:1rem;margin-top:1.5rem}details{margin:.5rem 0}
"""


def page(title: str, body: str, *, signed_in: bool = True, refresh_url: str | None = None) -> str:
    nav = ('<a href="/">Debates</a><a href="/approvals">Approvals</a><a href="/contexts">Saved contexts</a>'
           '<a class="muted" href="/logout">Sign out</a>') if signed_in else ""
    script = ""
    if refresh_url:
        script = f"""<script>
setInterval(async()=>{{try{{const r=await fetch("{refresh_url}",{{credentials:"same-origin"}});
if(r.ok){{const el=document.getElementById("live");const t=await r.text();if(el.innerHTML!==t)el.innerHTML=t;}}}}catch(e){{}}}},15000);
</script>"""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)} · Ringkeeper Board</title>
<link rel="icon" href="/static/favicon.svg"><link rel="icon" type="image/png" sizes="192x192" href="/static/icon-192.png">
<link rel="apple-touch-icon" href="/apple-touch-icon.png"><style>{STYLE}</style></head><body>
<header><img src="/static/favicon.svg" width="28" height="28" alt=""><a href="/">Ringkeeper Board</a>
<span class="sp"></span>{nav}</header><main>{body}</main>{script}</body></html>"""


def login_page(action: str, message: str, hidden: dict[str, str] | None = None, error: str = "") -> str:
    fields = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
                     for k, v in (hidden or {}).items())
    err = f'<p style="color:#f87171">{html.escape(error)}</p>' if error else ""
    return page("Sign in", f"""<div class="card" style="max-width:26rem;margin:3rem auto">
<h1 style="font-size:1.3rem;margin-top:0">Ringkeeper Board</h1><p>{html.escape(message)}</p>{err}
<form method="post" action="{html.escape(action)}">{fields}
<label>Password<br><input type="password" name="password" autofocus required style="width:100%"></label>
<p><button>Continue</button></p></form></div>""", signed_in=False)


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


def list_page(debates, phone: str = "") -> str:
    if not debates:
        rows = ('<p class="muted">No debates yet. Start one from a Claude or ChatGPT chat: ask it to bring in '
                'the other model.</p>')
    else:
        rows = "".join(
            f'<div class="card"><a href="/d/{d.id}"><strong>{html.escape(d.title)}</strong></a><br>'
            f'<span class="pill">{STATUS_WORDS.get(d.status, d.status)}</span> '
            f'<span class="muted">{html.escape(summary_line(d))}</span></div>' for d in debates)
    return page("Debates", f"<h1>Debates</h1>{phone}{rows}")


def contexts_page(items) -> str:
    from board.contexts import where

    intro = ('<p class="muted">What your Claude and ChatGPT chats saved for each other. In a chat, say '
             '"save this chat to Ringkeeper Board"; in the other app, ask it to read that saved context or to '
             'start a debate with it as background.</p>')
    if not items:
        return page("Saved contexts", f"<h1>Saved contexts</h1>{intro}<p>Nothing has been saved yet.</p>")
    rows = "".join(
        f'<div class="card"><a href="/contexts/{c.id}"><strong>{html.escape(c.name)}</strong></a><br>'
        f'<span class="muted">From {html.escape(where(c))}, saved {datetime.fromtimestamp(c.updated_at):%b %d %H:%M}'
        f'</span><p>{html.escape(c.summary[:300])}{"…" if len(c.summary) > 300 else ""}</p></div>' for c in items)
    return page("Saved contexts", f"<h1>Saved contexts</h1>{intro}{rows}")


def context_page(c) -> str:
    from board.contexts import to_markdown

    body = md.markdown(to_markdown(c, "#"), extensions=["tables", "fenced_code"])
    delete = (f'<form method="post" action="/contexts/{c.id}/delete" '
              f'onsubmit="return confirm(\'Delete this saved context for good? Debates that already used it '
              f'keep their copy.\')"><button class="secondary">Delete</button></form>')
    return page(c.name, f'<div class="card thread">{body}</div>{delete}')


def thread_fragment(transcript_md: str, status_line: str) -> str:
    body = md.markdown(transcript_md, extensions=["tables", "fenced_code", "md_in_html"])
    return f'<p class="pill">{html.escape(status_line)}</p><div class="thread">{body}</div>'


def review_note(turns) -> str:
    """The lead's assessment, shown with an approval request."""
    last = turns[-1] if turns else None
    if last is None or last.kind != "review":
        return ""
    who = {"claude": "Claude", "gpt": "ChatGPT"}.get(last.author, last.author)
    notes = html.escape(" ".join(last.sections.get("Notes", "").split()))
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


def request_card(g, back: str) -> str:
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
<form method="post" action="/grants/{g.id}/approve"><input type="hidden" name="back" value="{e(back)}">
<div>{radios}</div>
<label>Your words, kept with the approval and quoted when a write is blocked (optional)<textarea name="note" maxlength="1000"></textarea></label>
<div class="row"><button{" disabled" if mismatch else ""}>Approve</button>
<button class="secondary" formaction="/grants/{g.id}/decline">Decline</button></div></form></div>"""


def _grant_state(g) -> str:
    if g.state == "pending":
        return "Waiting for you"
    if g.state == "declined":
        return f"Declined {stamp(g.granted_at or g.requested_at)}"
    if g.revoked_at is not None:
        return f"Revoked {stamp(g.revoked_at)}"
    if g.scope == "once" and g.used_at is not None:
        return f"Used {stamp(g.used_at)}"
    return "Active"


def grant_row(g, back: str, title: str = "") -> str:
    """One approval with its status and, while it still lets writes run, a Revoke button."""
    e = html.escape
    active = g.state == "granted" and g.revoked_at is None and not (g.scope == "once" and g.used_at is not None)
    when = (f" · {scope_label(g.scope)} · approved {stamp(g.granted_at or 0)}" if g.state == "granted"
            else f" · asked {stamp(g.requested_at)}")
    out = (f'<li><span class="pill">{e(_grant_state(g))}</span> <code>{e(g.action)}</code> on '
           f'{e(g.connection_name or g.connection)} · <strong>{e(env_label(g.environment))}</strong> · '
           f'{e(g.client)}{e(when)}')
    if title:
        out += f' · <a href="/d/{e(g.debate_id)}">{e(title)}</a>'
    if g.state == "granted" and g.scope == "once" and g.request_text:
        out += f'<div class="muted">For this call only: {e(g.request_text)}</div>'
    if g.note:
        out += f'<div class="muted">Your words: \'{e(g.note)}\'</div>'
    if active:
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


def approvals_page(grants, checks, key_made, titles, new_key: str = "", error: str = "") -> str:
    e = html.escape
    waiting = [g for g in grants if g.state == "pending"]
    rest = [g for g in grants if g.state != "pending"]
    if new_key:
        key = (f"<p><strong>Your new check key</strong> (shown only now; the old one stops working):</p>"
               f"<p><code>{e(new_key)}</code></p><p class=\"muted\">Put it in Ringkeeper Connect, with this board's "
               "address, where you turn on \"Ask the board before every write\".</p>")
    elif key_made:
        key = f'<p class="muted">A check key was made {e(stamp(key_made))}. Making a new one stops the old one.</p>'
    else:
        key = '<p class="muted">No check key yet. Ringkeeper Connect needs one to ask this board before a write.</p>'
    rows = ("<ul>" + "".join(grant_row(g, "/approvals", titles.get(g.debate_id, "")) for g in rest) + "</ul>"
            if rest else '<p class="muted">None yet.</p>')
    recent = "".join(_check_card(x) for x in checks) or '<p class="muted">No writes checked yet.</p>'
    err = f'<p class="error">{e(error)}</p>' if error else ""
    return page("Approvals", f"""<h1>Approvals</h1>{err}
<p class="muted">Every write to a client's system needs an approval from this page or a session page. Ringkeeper Connect
asks the board right before each write, and nothing a chat says counts as approval. Revoke stops an approval for every
write that hasn't run yet.</p>{"".join(request_card(g, "/approvals") for g in waiting)}
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">All approvals</h2>{rows}</div>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Recent checks</h2>{recent}</div>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Ringkeeper Connect's check key</h2>{key}
<form method="post" action="/approvals/key"><button class="secondary">Make a new key</button></form></div>""")


def thread_page(d, transcript_md: str, status_line: str, rounds_cap: int = 4, turns=None, requests=(),
                grants=()) -> str:
    from board.engine import waiting_for_approval

    ended = d.status in ("done", "stopped", "failed")
    back = f"/d/{d.id}"
    controls = "".join(request_card(g, back) for g in requests)
    pending = waiting_for_approval(d, turns or []) if d.mode == "tasks" and d.status == "waiting_approval" else None
    if pending is not None:
        items = "".join(f"<li>{html.escape(x)}</li>" for x in pending.open_issues)
        controls += f"""<div class="card"><strong>Your approval is needed</strong>
<p>Your {html.escape({'claude': 'Claude', 'gpt': 'ChatGPT'}.get(pending.author, pending.author))} chat wants to:</p>
<ul>{items}</ul>{review_note(turns)}{full_report(pending.content)}<form method="post" action="/d/{d.id}/approve"><label>Note (optional)
<textarea name="text"></textarea></label><div class="row"><button>Approve</button>
<button class="secondary" formaction="/d/{d.id}/decline">Decline</button></div></form>
<p class="muted">Only you can approve these. The other chat cannot.</p></div>"""
    if grants:
        controls += ('<div class="card"><strong>Approved writes in this session</strong><ul>'
                     + "".join(grant_row(g, back) for g in grants) + "</ul></div>")
    if d.status == "done" and d.mode != "tasks":
        options = "".join(f'<option value="{n}">{n} more round{"s" if n > 1 else ""}</option>'
                          for n in range(1, rounds_cap + 1))
        controls += f"""<div class="card"><strong>Continue the debate</strong>
<p class="muted">Both sides read the conclusion and any dissent, debate what is still open, then write a new
conclusion.</p><form method="post" action="/d/{d.id}/extend"><div class="row">
<select name="rounds">{options}</select><button>Continue</button></div>
<label>What should they settle? (optional)<textarea name="text"></textarea></label></form></div>"""
    if not ended:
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
        controls += f"""<div class="card"><div class="row">{btns}</div>
<form method="post" action="/d/{d.id}/comment" style="margin-top:.75rem">
<label>Add a note for the next turn<textarea name="text" required></textarea></label>
<p><button>Add note</button></p></form></div>"""
    live = thread_fragment(transcript_md, status_line)
    return page(d.title, f'{controls}<div id="live">{live}</div>',
                refresh_url=None if ended else f"/d/{d.id}/live")


FAVICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><defs><linearGradient id="g" x1="0" x2="1">
<stop offset="0" stop-color="#22d3ee"/><stop offset="1" stop-color="#a855f7"/></linearGradient></defs>
<rect width="64" height="64" rx="14" fill="#0b1a4a"/><circle cx="32" cy="32" r="21" fill="none" stroke="url(#g)" stroke-width="6"/>
<rect x="17" y="20" width="18" height="12" rx="4" fill="#fff"/><rect x="29" y="27" width="18" height="12" rx="4" fill="#a855f7"/></svg>"""
