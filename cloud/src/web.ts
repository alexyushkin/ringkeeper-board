import { DISPLAY } from "./rules";
import { ENDED, STATUS_WORDS, offered } from "./transitions";
import type { DebateView, SavedContext } from "./board";

export const escape = (value: string) => String(value).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

const STYLE = `:root{--bg:#0b1020;--card:#141a2e;--text:#e8ecf7;--muted:#9aa4bf;--accent:#7c5cff;--cyan:#22d3ee;--line:#26304d;--bad:#f87171}
@media (prefers-color-scheme: light){:root{--bg:#f6f7fb;--card:#fff;--text:#141a2e;--muted:#5b647d;--line:#e3e6ef;--bad:#b42318}}
*{box-sizing:border-box}body{margin:0;font:16px/1.55 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--text)}
header{display:flex;align-items:center;gap:1rem;padding:1rem 1.5rem;border-bottom:1px solid var(--line)}
header a{color:var(--text);text-decoration:none;font-weight:600}header .sp{flex:1}
main{max-width:56rem;margin:0 auto;padding:1.5rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.25rem;margin:0 0 1rem}
.muted{color:var(--muted)}.pill{display:inline-block;padding:.1rem .6rem;border-radius:99px;background:var(--line);font-size:.85rem}
.error{color:var(--bad)}a{color:var(--cyan)}code{word-break:break-all}
input,textarea,button{font:inherit;border-radius:8px;border:1px solid var(--line);padding:.5rem .7rem;background:var(--bg);color:var(--text)}
button{background:var(--accent);border:0;color:#fff;cursor:pointer}button.secondary{background:var(--line);color:var(--text)}
textarea{width:100%;min-height:4.5rem}.row{display:flex;gap:.5rem;flex-wrap:wrap;align-items:center}
.turn{white-space:pre-wrap;overflow-wrap:anywhere}ul.list{list-style:none;padding:0;margin:0}ul.list li{padding:.6rem 0;border-bottom:1px solid var(--line)}`;

export function html(title: string, body: string, opts: { signedIn?: boolean; status?: number; headers?: Headers } = {}): Response {
  const headers = opts.headers ?? new Headers();
  headers.set("Content-Type", "text/html; charset=utf-8");
  headers.set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'");
  headers.set("X-Frame-Options", "DENY");
  headers.set("Referrer-Policy", "same-origin");
  headers.set("Cache-Control", "no-store");
  const nav = opts.signedIn ? `<a href="/">Debates</a><a href="/contexts">Saved contexts</a><a class="muted" href="/signout">Sign out</a>` : "";
  return new Response(
    `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">` +
      `<title>${escape(title)} · Ringkeeper Board</title><style>${STYLE}</style><script src="/app.js" defer></script></head><body>` +
      `<header><a href="/">Ringkeeper Board</a><span class="sp"></span>${nav}</header><main>${body}</main></body></html>`,
    { status: opts.status ?? 200, headers },
  );
}

/** Shows times in the reader's own time zone, and keeps a debate page up to date. */
export const APP_JS = `document.querySelectorAll("time[datetime]").forEach(function(t){t.textContent=new Date(t.getAttribute("datetime")).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});});
var live=document.getElementById("live");
if(live&&live.dataset.src){setInterval(function(){if(live.contains(document.activeElement))return;fetch(live.dataset.src,{credentials:"same-origin"}).then(function(r){return r.ok?r.text():null}).then(function(t){if(t!==null&&t!==live.innerHTML){live.innerHTML=t;live.querySelectorAll("time[datetime]").forEach(function(x){x.textContent=new Date(x.getAttribute("datetime")).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});});}}).catch(function(){});},10000);}`;

/** A turn's text, escaped, with its markdown headings shown in bold. */
const body = (text: string) => escape(text).replace(/^#{1,4}\s+(.+)$/gm, "<strong>$1</strong>");

const time = (ms: number) => `<time datetime="${new Date(ms).toISOString()}">${new Date(ms).toISOString().replace("T", " ").slice(0, 16)} UTC</time>`;

/** The board page's sign-in. next is the page to open afterwards (already checked with safeNext). */
export function signInPage(error = "", status = 200, next = ""): Response {
  return html("Sign in", `<div class="card" style="max-width:26rem;margin:3rem auto">
<h1 style="font-size:1.3rem;margin-top:0">Sign in</h1><p>Type your board password to ${next && next !== "/" ? "open this page" : "see your debates"}.</p>
${error ? `<p class="error">${escape(error)}</p>` : ""}
<form method="post" action="/signin">${next && next !== "/" ? `<input type="hidden" name="next" value="${escape(next)}">` : ""}<input type="password" name="password" autocomplete="current-password" autofocus required style="width:100%">
<p><button>Sign in</button></p></form></div>`, { status });
}

export function listPage(base: string, rows: { id: string; title: string; mode: string; status: string; createdAt: number }[], topic: string, notice = ""): Response {
  const list = rows.length
    ? `<ul class="list">${rows.map((d) => `<li><a href="/d/${escape(d.id)}">${escape(d.title)}</a> <span class="muted">· ${d.mode === "tasks" ? "task session · " : ""}${escape(d.status)} · started ${time(d.createdAt)} · ${escape(d.id)}</span></li>`).join("")}</ul>`
    : `<p class="muted">No debates yet. In a Claude or ChatGPT chat, say "use Ringkeeper Board to discuss this with ChatGPT" (or Claude).</p>`;
  return html("Debates", `${notice ? `<p class="pill">${escape(notice)}</p>` : ""}<div class="card"><h1 style="font-size:1.3rem;margin-top:0">Debates</h1>${list}</div>
${phoneCard(topic)}
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Connect a chat app</h2>
<p>Connector address: <code>${escape(base)}/mcp</code></p>
<p class="muted">Claude: Settings › Connectors › Add custom connector. ChatGPT: on chatgpt.com, Plugins › Add › Add custom MCP server. Sign in with your board password. In Claude, set the connector's tools to Always allow, or Claude asks before every turn.</p></div>`, { signedIn: true });
}

function phoneCard(topic: string): string {
  const web = `https://ntfy.sh/${topic}`;
  return `<details class="card"><summary><strong>Phone notifications</strong> <span class="muted">: a message when a debate finishes, a chat stops, or something needs your approval</span></summary>
<ol><li>Install the free <strong>ntfy</strong> app on your phone (App Store or Google Play). No account needed.</li>
<li>Open this page on your phone and tap <a href="ntfy://ntfy.sh/${escape(topic)}">Subscribe in ntfy</a>. If that doesn't open the app, add the topic <code>${escape(topic)}</code> in the app by hand, or open <a href="${escape(web)}">${escape(web)}</a> in a browser.</li>
<li>Keep the topic name private: anyone who has it can read these messages.</li></ol>
<form method="post" action="/notify-test"><button class="secondary">Send a test</button></form></details>`;
}

export function contextsPage(items: SavedContext[], notice = ""): Response {
  const app = (a: string) => ({ claude: "Claude", gpt: "ChatGPT" } as Record<string, string>)[a] ?? "another app";
  const list = items.length
    ? items.map((c) => `<div class="card"><h2 style="font-size:1.05rem;margin-top:0">${escape(c.name)}</h2>
<p class="muted">From ${escape([app(c.app), c.project && `project ${c.project}`, c.chat && `chat "${c.chat}"`].filter(Boolean).join(", "))} · saved ${time(c.updatedAt)}</p>
<details><summary>Show</summary><div class="turn">${escape(c.summary)}</div>
${[["Key points", c.keyPoints], ["Decisions so far", c.decisions], ["Open questions", c.openQuestions]].filter(([, xs]) => (xs as string[]).length).map(([t, xs]) => `<h3 style="font-size:1rem">${t}</h3><ul>${(xs as string[]).map((x) => `<li>${escape(x)}</li>`).join("")}</ul>`).join("")}
${c.documents.map((d) => `<h3 style="font-size:1rem">${escape(d.name)}</h3><div class="turn">${escape(d.content)}</div>`).join("")}</details>
<form method="post" action="/contexts/${c.id}/delete"><p style="margin-bottom:0"><button class="secondary">Delete</button></p></form></div>`).join("")
    : `<p class="muted">Nothing saved yet. In a Claude or ChatGPT chat, say "save this chat to Ringkeeper Board".</p>`;
  return html("Saved contexts", `<h1 style="font-size:1.4rem">Saved contexts</h1>${notice ? `<p class="pill">${escape(notice)}</p>` : ""}
<p class="muted">What your chats saved about themselves, so the other app can read it and debates can use it as background. Debates keep their own copy, so deleting here doesn't change them.</p>${list}`, { signedIn: true });
}

function heading(t: { kind: string; round: number; author: "claude" | "gpt"; role: string; agree: boolean | null; sections: Record<string, string> }): string {
  const who = DISPLAY[t.author];
  switch (t.kind) {
    case "turn": return `Round ${t.round}: ${who} (${t.role})${t.agree ? " · agrees" : ""}`;
    case "conclusion": return `Conclusion, written by ${who}`;
    case "signoff": return `${who}'s sign-off: ${t.sections.Verdict ?? ""}`;
    case "task": return `Task ${t.round}, from ${who}`;
    case "result": return `${who}'s result for task ${t.round}`;
    default: return `${who}'s review of task ${t.round}: ${t.sections.Verdict ?? ""}`;
  }
}

/** The part of a debate page that refreshes itself. */
export function thread(v: DebateView): string {
  const d = v.debate;
  const turns = v.turns.map((t) => {
    const head = heading(t) + (t.superseded ? " (superseded: the debate was extended after it)" : "");
    return { at: t.finishedAt, html: `<div class="card"><h2 style="font-size:1.05rem;margin-top:0">${escape(head)} <span class="muted" style="font-weight:normal">· ${time(t.finishedAt)}</span></h2><div class="turn">${body(t.content)}</div></div>` };
  });
  const notes = v.comments.map((c) => ({ at: c.createdAt, html: `<div class="card"><strong>Your note</strong> <span class="muted">· ${time(c.createdAt)}</span><div class="turn">${escape(c.text)}</div></div>` }));
  const events = [...turns, ...notes].sort((a, b) => a.at - b.at).map((e) => e.html).join("");
  const seats = v.seats.map((s) => {
    const where = [s.project && `project ${s.project}`, s.chat && `chat "${s.chat}"`].filter(Boolean).join(", ");
    const state = s.joinedAt == null ? "not joined yet" : s.lastSeen ? `last checked ${time(s.lastSeen)}` : "joined";
    return `<li>${escape(DISPLAY[s.app])}${where ? ` (${escape(where)})` : ""}: ${state}</li>`;
  }).join("");
  const ended = ENDED.includes(d.status);
  const reason = d.status === "failed" ? d.waitReason : ended ? "" : v.now;
  const approval = v.approval
    ? `<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">Your approval is needed</h2>
<p>Your ${escape(DISPLAY[v.approval.by])} chat wants to:</p><ul>${v.approval.asks.map((x) => `<li>${escape(x)}</li>`).join("")}</ul>
${v.approval.leadNotes ? `<p class="muted">Your ${escape(DISPLAY[d.origin])} chat reviewed the result and accepted it: ${escape(v.approval.leadNotes)}</p>` : ""}
<details open><summary><strong>What it did and what it will change</strong> <span class="muted">(its full report)</span></summary><div class="turn" style="border-left:3px solid var(--line);padding-left:.75rem">${body(v.approval.result)}</div></details>
<form method="post" action="/d/${escape(d.id)}/approve"><label>Optional note for the chats<textarea name="note" maxlength="1000"></textarea></label>
<p class="row"><button>Approve</button> <button class="secondary" formaction="/d/${escape(d.id)}/decline">Decline</button></p></form></div>`
    : "";
  const word = d.mode === "tasks" && d.status === "running" ? "Working" : STATUS_WORDS[d.status];
  return `${approval}<div class="card"><p style="margin-top:0"><span class="pill">${escape(word)}</span> ${escape(reason)}</p>
${v.outcome && d.status === "done" ? `<p><strong>${escape(v.outcome)}</strong></p>` : ""}
<ul>${seats}</ul><p class="muted">${d.mode === "tasks" ? `Task session, up to ${d.settings.maxRounds} task(s)` : `Up to ${d.settings.maxRounds} round(s)`}. Started ${time(d.createdAt)} from ${escape(DISPLAY[d.origin])}.</p>
${ended ? "" : `<p class="muted">If a chat stopped (its reply ended or you closed it), open it and say "continue the board debate ${escape(d.id)}".</p>`}</div>
${events || `<p class="muted">No turns yet.</p>`}`;
}

/** Only the buttons the shared status table allows right now. */
function buttons(d: DebateView["debate"]): string {
  const all: [string, string, string, string][] = [
    ["user_resume", "resume", "Resume", ""], ["user_pause", "pause", "Pause", "secondary"],
    ["user_finalize", "finalize", "Finalize now", "secondary"], ["user_stop", "stop", "Stop", "secondary"],
  ];
  const shown = all.filter(([trigger]) => offered(trigger, d.status, d.mode));
  if (!shown.length) return "";
  return `<p class="row" style="margin:0">${shown.map(([, action, label, cls]) => `<form method="post" action="/d/${escape(d.id)}/${action}" style="margin:0"><button class="${cls}">${label}</button></form>`).join("")}<span class="muted">Stop ends it for good; both chats are told.</span></p>`;
}

export function debatePage(v: DebateView, error = ""): Response {
  const d = v.debate;
  const b = d.brief;
  const list = (xs: string[]) => (xs.length ? `<ul>${xs.map((x) => `<li>${escape(x)}</li>`).join("")}</ul>` : "<p>none</p>");
  const ended = ENDED.includes(d.status);
  const docs = v.documents.length
    ? `<details><summary>Documents (${v.documents.length})</summary>${v.documents.map((x) => `<h3 style="font-size:1rem">${escape(x.name)}</h3><div class="turn">${escape(x.content)}</div>`).join("")}</details>`
    : "";
  const controls = ended ? "" : `<div class="card"><form method="post" action="/d/${escape(d.id)}/note"><label>Add a note for the next turn<textarea name="text" maxlength="4000" required></textarea></label>
<p class="row"><button>Add note</button></p></form>
${buttons(d)}</div>`;
  return html(d.title, `<h1 style="font-size:1.4rem">${escape(d.title)}</h1>
${error ? `<p class="error">${escape(error)}</p>` : ""}
<div id="live" data-src="/d/${escape(d.id)}/live">${thread(v)}</div>
${controls}
<div class="card"><details><summary>Brief</summary><h3 style="font-size:1rem">Summary</h3><div class="turn">${escape(b.summary)}</div>
<h3 style="font-size:1rem">Goal</h3><div class="turn">${escape(b.goal)}</div><h3 style="font-size:1rem">Decisions so far</h3>${list(b.decisions_so_far)}
<h3 style="font-size:1rem">Open questions</h3>${list(b.open_questions)}<h3 style="font-size:1rem">Constraints</h3>${list(b.constraints)}
${d.focus ? `<h3 style="font-size:1rem">Focus</h3><div class="turn">${escape(d.focus)}</div>` : ""}</details>${docs}</div>`, { signedIn: true });
}
