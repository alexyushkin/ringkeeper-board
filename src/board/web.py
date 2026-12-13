"""The board's web page: sign-in, the debate list, and a thread view that refreshes itself, with
comment, pause, resume, stop and finalize controls. Plain server-rendered HTML."""

from __future__ import annotations

import html
import re
from datetime import datetime

import markdown as md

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
.thread h2{border-top:1px solid var(--line);padding-top:1rem;margin-top:1.5rem}details{margin:.5rem 0}
"""


def page(title: str, body: str, *, signed_in: bool = True, refresh_url: str | None = None) -> str:
    nav = ('<a href="/">Debates</a><a href="/contexts">Saved contexts</a>'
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


def thread_page(d, transcript_md: str, status_line: str, rounds_cap: int = 4, turns=None) -> str:
    from board.engine import waiting_for_approval

    ended = d.status in ("done", "stopped", "failed")
    controls = ""
    pending = waiting_for_approval(d, turns or []) if d.mode == "tasks" and d.status == "waiting_approval" else None
    if pending is not None:
        items = "".join(f"<li>{html.escape(x)}</li>" for x in pending.open_issues)
        controls += f"""<div class="card"><strong>Your approval is needed</strong>
<p>Your {html.escape({'claude': 'Claude', 'gpt': 'ChatGPT'}.get(pending.author, pending.author))} chat wants to:</p>
<ul>{items}</ul>{review_note(turns)}{full_report(pending.content)}<form method="post" action="/d/{d.id}/approve"><label>Note (optional)
<textarea name="text"></textarea></label><div class="row"><button>Approve</button>
<button class="secondary" formaction="/d/{d.id}/decline">Decline</button></div></form>
<p class="muted">Only you can approve these. The other chat cannot.</p></div>"""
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
