import { DISPLAY, isApp } from "./rules";
import { shortRev } from "./revision";
import { ENDED, STATUS_WORDS, offered } from "./transitions";
import type { DebateView, SavedContext } from "./board";
import type { ActionCard, ProjectNow, ProjectView, SharedFile, StepShown, TaskView } from "./core";
import { byLead } from "./publish";
import { STATE_WORDS } from "./now";
import { LIST_WORDS, PLACE_WORDS, listsFor } from "./projects";
import type { Listed } from "./projects";
import { TEXTS, TEXT_WORDS } from "./setup";
import type { SavedSeat, SetupTexts } from "./setup";
import type { App } from "./rules";
import { sizeText, typeWord } from "./files";
import { envChanged, envLabel, envMismatch, person, scopeLabel, scopeMeans } from "./grants";
import { CAN, COMMENT_HINT, ROLES } from "./team";
import type { Role } from "./team";
import { commentLabel } from "./rules";
import { canDirect } from "./direct";
import type { Check, Grant } from "./grants";

export const escape = (value: string) => String(value).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

const STYLE = `:root{--bg:#0b1020;--card:#141a2e;--text:#e8ecf7;--muted:#9aa4bf;--accent:#7c5cff;--cyan:#22d3ee;--line:#26304d;--bad:#f87171}
@media (prefers-color-scheme: light){:root{--bg:#f6f7fb;--card:#fff;--text:#141a2e;--muted:#5b647d;--line:#e3e6ef;--bad:#b42318;--cyan:#0e7490}}
*{box-sizing:border-box}body{margin:0;font:16px/1.55 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--text)}
header{display:flex;flex-wrap:wrap;align-items:center;gap:.5rem 1rem;padding:1rem 1.5rem;border-bottom:1px solid var(--line)}
header a{color:var(--text);text-decoration:none;font-weight:600}header .sp{flex:1}
main{max-width:56rem;margin:0 auto;padding:1.5rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.25rem;margin:0 0 1rem}
.muted{color:var(--muted)}.pill{display:inline-block;padding:.1rem .6rem;border-radius:99px;background:var(--line);font-size:.85rem}
.error{color:var(--bad)}a{color:var(--cyan)}code{word-break:break-all}
input,select,textarea,button{font:inherit;border-radius:8px;border:1px solid var(--line);padding:.5rem .7rem;background:var(--bg);color:var(--text)}
button{background:var(--accent);border:0;color:#fff;cursor:pointer}button.secondary{background:var(--line);color:var(--text)}input[type=file]::file-selector-button{font:inherit;background:var(--line);color:var(--text);border:0;border-radius:6px;padding:.3rem .7rem;margin-right:.6rem;cursor:pointer}
textarea{width:100%;min-height:4.5rem}h2{font-size:1.1rem;margin-top:0}details.card>summary{cursor:pointer;font-weight:600}details.card[open]>summary{margin-bottom:.75rem}
.st{font-weight:600;font-size:.85rem;padding:.1rem .6rem;border-radius:99px;border:1px solid var(--line);white-space:nowrap}.st.you{background:var(--accent);border-color:var(--accent);color:#fff}.st.working{border-color:var(--cyan)}.st.other,.st.quiet,.st.stopped,.st.stopping{color:var(--muted)}.row{display:flex;gap:.5rem;flex-wrap:wrap;align-items:center}
.what{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem;margin:.5rem 0}.what dt{color:var(--muted)}.what dd{margin:0}
button.stop{background:var(--bad);color:var(--bg)}button[disabled]{opacity:.45;cursor:not-allowed}
.turn{white-space:pre-wrap;overflow-wrap:anywhere}
.files{display:grid;grid-template-columns:repeat(auto-fill,minmax(11rem,1fr));gap:.75rem;margin:.5rem 0}.file{border:1px solid var(--line);border-radius:10px;padding:.5rem}
.file img{display:block;width:100%;height:9rem;object-fit:contain;background:#fff;border-radius:6px}.drop{border:2px dashed var(--line);border-radius:10px;padding:.75rem;margin:.5rem 0}.drop.over{border-color:var(--accent)}ul.list{list-style:none;padding:0;margin:0}ul.list li{padding:.6rem 0;border-bottom:1px solid var(--line)}`;

/** The board's icon in the browser tab and on a phone's home screen (served by index.ts). */
export const ICON_LINKS = `<link rel="icon" href="/favicon.svg" type="image/svg+xml"><link rel="icon" href="/favicon.ico" sizes="any"><link rel="apple-touch-icon" href="/apple-touch-icon.png">`;

export function html(title: string, body: string, opts: { signedIn?: boolean; status?: number; headers?: Headers; owner?: boolean } = {}): Response {
  const headers = opts.headers ?? new Headers();
  headers.set("Content-Type", "text/html; charset=utf-8");
  headers.set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self'; frame-ancestors 'none'");
  headers.set("X-Frame-Options", "DENY");
  headers.set("Referrer-Policy", "same-origin");
  headers.set("Cache-Control", "no-store");
  const team = opts.owner === false ? "" : `<a href="/projects">Projects</a><a href="/team">Team</a>`;
  const nav = opts.signedIn ? `<a href="/">Debates</a><a href="/approvals">Approvals</a><a href="/contexts">Saved contexts</a>${team}<a href="/me">Settings</a><a class="muted" href="/signout">Sign out</a>` : "";
  return new Response(
    `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">` +
      `<title>${escape(title)} · Ringkeeper Board (online)</title>${ICON_LINKS}<style>${STYLE}</style><script src="/app.js" defer></script></head><body>` +
      `<header><a href="/">Ringkeeper Board</a> <span class="pill">online</span><span class="sp"></span>${nav}</header><main>${body}</main></body></html>`,
    { status: opts.status ?? 200, headers },
  );
}

/** Shows times in the reader's own time zone, and keeps a debate page up to date. */
export const APP_JS = `document.addEventListener("submit",function(ev){var b=ev.submitter,q=b&&b.getAttribute("data-confirm")||ev.target.getAttribute("data-confirm");if(q&&!window.confirm(q))ev.preventDefault();});
var drop=document.getElementById("drop");
if(drop){var inp=drop.querySelector("input[type=file]"),frm=drop.closest("form");var put=function(files){if(!files||!files.length)return;var dt=new DataTransfer();dt.items.add(files[0]);inp.files=dt.files;frm.submit();};
["dragenter","dragover"].forEach(function(e){drop.addEventListener(e,function(ev){ev.preventDefault();drop.classList.add("over");});});
["dragleave","drop"].forEach(function(e){drop.addEventListener(e,function(ev){ev.preventDefault();drop.classList.remove("over");});});
drop.addEventListener("drop",function(ev){put(ev.dataTransfer&&ev.dataTransfer.files);});
document.addEventListener("paste",function(ev){var t=ev.target;if(t&&(t.tagName==="TEXTAREA"||t.tagName==="INPUT"))return;var f=ev.clipboardData&&ev.clipboardData.files;if(f&&f.length){ev.preventDefault();put(f);}});}
document.querySelectorAll("time[datetime]").forEach(function(t){t.textContent=new Date(t.getAttribute("datetime")).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});});
var live=document.getElementById("live");
if(live&&live.dataset.src){setInterval(function(){if(document.hidden||live.contains(document.activeElement)||[].some.call(live.querySelectorAll("textarea"),function(x){return x.value!==x.defaultValue}))return;fetch(live.dataset.src,{credentials:"same-origin"}).then(function(r){return r.ok?r.text():null}).then(function(t){if(t!==null&&t!==live.innerHTML){live.innerHTML=t;live.querySelectorAll("time[datetime]").forEach(function(x){x.textContent=new Date(x.getAttribute("datetime")).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});});}}).catch(function(){});},10000);}`;

/** A turn's text, escaped, with its markdown headings shown in bold. */
const body = (text: string) => escape(text).replace(/^#{1,4}\s+(.+)$/gm, "<strong>$1</strong>");

const time = (ms: number) => `<time datetime="${new Date(ms).toISOString()}">${new Date(ms).toISOString().replace("T", " ").slice(0, 16)} UTC</time>`;

/** The board page's sign-in. next is the page to open afterwards (already checked with safeNext). */
export function signInPage(error = "", status = 200, next = ""): Response {
  return html("Sign in", `<div class="card" style="max-width:26rem;margin:3rem auto">
<h1 style="font-size:1.3rem;margin-top:0">Sign in</h1><p>Type your board password to ${next && next !== "/" ? "open this page" : "see your debates"}.</p>
${error ? `<p class="error">${escape(error)}</p>` : ""}
<form method="post" action="/signin">${next && next !== "/" ? `<input type="hidden" name="next" value="${escape(next)}">` : ""}<input type="password" name="password" autocomplete="current-password" autofocus required style="width:100%">
<p><button>Sign in</button></p></form>
<details><summary class="muted">On a client's team? Get a sign-in link by email</summary><form method="post" action="/signin/link">
<input type="email" name="email" required style="width:100%" placeholder="Your email"><p><button class="secondary">Email me a link</button></p></form></details></div>`, { status });
}

/** A short message page (a link that didn't work, a sign-in link on its way). */
export function messagePage(title: string, message: string, status = 200, error = false): Response {
  return html(title, `<div class="card" style="max-width:30rem;margin:3rem auto"><p${error ? ' class="error"' : ""}>${escape(message)}</p><p><a href="/">Go to the board</a></p></div>`, { status });
}

/** Before a one-time link is used: a mail scanner opening the link mustn't use it up, so it takes a button. */
export function linkPage(info: { kind: string; client: string; role: string; name: string }, action: string): Response {
  const what = info.kind === "invite" ? `Join ${escape(info.client)} on Ringkeeper Board as ${escape(info.role)}` : "Sign in to Ringkeeper Board";
  return html("Sign in", `<div class="card" style="max-width:30rem;margin:3rem auto"><h1 style="font-size:1.3rem;margin-top:0">${what}</h1>
<p>${info.name ? `Hello ${escape(info.name)}. ` : ""}This link works once.</p><form method="post" action="${escape(action)}"><button>Continue</button></form></div>`);
}

export function teammateList(rows: { id: string; title: string; mode: string; status: string; createdAt: number }[], clients: { name: string; role: string }[]): Response {
  const list = rows.length
    ? `<ul class="list">${rows.map((d) => `<li><a href="/d/${escape(d.id)}">${escape(d.title)}</a> <span class="muted">· ${d.mode === "tasks" ? "task session · " : ""}${escape(d.status)} · started ${time(d.createdAt)}</span></li>`).join("")}</ul>`
    : `<p class="muted">No sessions for your clients yet.</p>`;
  return html("Debates", `<div class="card"><h1 style="font-size:1.3rem;margin-top:0">Debates</h1>
<p class="muted">You can see the sessions for: ${clients.map((c) => `${escape(c.name)} (${escape(c.role)})`).join(", ")}.</p>${list}</div>`, { signedIn: true, owner: false });
}

export function listPage(base: string, rows: { id: string; title: string; mode: string; status: string; createdAt: number }[], topic: string, notice = ""): Response {
  const list = rows.length
    ? `<ul class="list">${rows.map((d) => `<li><a href="/d/${escape(d.id)}">${escape(d.title)}</a> <span class="muted">· ${d.mode === "tasks" ? "task session · " : ""}${escape(d.status)} · started ${time(d.createdAt)} · ${escape(d.id)}</span></li>`).join("")}</ul>`
    : `<p class="muted">No debates yet. In a Claude, ChatGPT or Grok chat, say "use Ringkeeper Board to discuss this with ChatGPT" (or Claude, or Grok).</p>`;
  return html("Debates", `${notice ? `<p class="pill">${escape(notice)}</p>` : ""}<div class="card"><h1 style="font-size:1.3rem;margin-top:0">Debates</h1>${list}</div>
${phoneCard(topic)}
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Connect a chat app</h2>
<p>Connector address: <code>${escape(base)}/mcp</code></p>
<p class="muted">Claude: Settings › Connectors › Add custom connector. ChatGPT: on chatgpt.com, Plugins › Add › Add custom MCP server. Grok: on grok.com/connectors, New Connector › Custom. Sign in with your board password. In Claude, set the connector's tools to Always allow, or Claude asks before every turn. What a session holds (its brief, messages and files) goes to the company behind each app that joins it: Anthropic, OpenAI or xAI.</p></div>`, { signedIn: true });
}

function phoneCard(topic: string): string {
  const web = `https://ntfy.sh/${topic}`;
  return `<details class="card"><summary><strong>Phone notifications</strong> <span class="muted">: a message when a debate finishes, a chat stops, or something needs your approval</span></summary>
<ol><li>Install the free <strong>ntfy</strong> app on your phone (App Store or Google Play). No account needed.</li>
<li>Open this page on your phone and tap <a href="ntfy://ntfy.sh/${escape(topic)}">Subscribe in ntfy</a>. If that doesn't open the app, add the topic <code>${escape(topic)}</code> in the app by hand, or open <a href="${escape(web)}">${escape(web)}</a> in a browser.</li>
<li>Keep the topic name private: anyone who has it can read these messages.</li></ol>
<form method="post" action="/notify-test"><button class="secondary">Send a test</button></form></details>`;
}

export function contextsPage(items: SavedContext[], notice = "", owner = true): Response {
  const app = (a: string) => (isApp(a) ? DISPLAY[a] : "another app");
  const list = items.length
    ? items.map((c) => `<div class="card"><h2 style="font-size:1.05rem;margin-top:0">${escape(c.name)}</h2>
<p class="muted">From ${escape([app(c.app), c.project && `project ${c.project}`, c.chat && `chat "${c.chat}"`].filter(Boolean).join(", "))} · saved ${time(c.updatedAt)}</p>
<details><summary>Show</summary><div class="turn">${escape(c.summary)}</div>
${[["Key points", c.keyPoints], ["Decisions so far", c.decisions], ["Open questions", c.openQuestions]].filter(([, xs]) => (xs as string[]).length).map(([t, xs]) => `<h3 style="font-size:1rem">${t}</h3><ul>${(xs as string[]).map((x) => `<li>${escape(x)}</li>`).join("")}</ul>`).join("")}
${c.documents.map((d) => `<h3 style="font-size:1rem">${escape(d.name)}</h3><div class="turn">${escape(d.content)}</div>`).join("")}</details>
${owner ? `<form method="post" action="/contexts/${c.id}/delete" data-confirm="${escape(`Delete the saved context "${c.name}" for good? Debates that already used it keep their copy.`)}"><p style="margin-bottom:0"><button class="secondary">Delete</button></p></form>` : ""}</div>`).join("")
    : `<p class="muted">Nothing saved yet. In a Claude, ChatGPT or Grok chat, say "save this chat to Ringkeeper Board".</p>`;
  return html("Saved contexts", `<h1 style="font-size:1.4rem">Saved contexts</h1>${notice ? `<p class="pill">${escape(notice)}</p>` : ""}
<p class="muted">What your chats saved about themselves, so your other apps can read it and debates can use it as background. Debates keep their own copy, so deleting here doesn't change them.</p>${list}`, { signedIn: true, owner });
}

function heading(t: { kind: string; round: number; author: string; role: string; agree: boolean | null; sections: Record<string, string>; revision?: string }, name: (k: string) => string, current = ""): string {
  const who = name(t.author);
  const v = t.revision ? shortRev(t.revision) : "";
  switch (t.kind) {
    case "check": {
      const verdict = t.sections.Verdict ?? "";
      const what = t.author === "user" ? (verdict === "pass" ? "accepted" : "sent back") : ({ pass: "passed", fix: "fix on", flag: "flagged" } as Record<string, string>)[verdict] ?? verdict;
      return `${who}: ${what}${v ? ` ${v}` : ""}${t.author === "user" && verdict === "pass" ? " anyway" : ""}${t.revision && current && t.revision !== current ? " (not current)" : ""}`;
    }
    case "turn": return `Round ${t.round}: ${who} (${t.role})${t.agree ? " · agrees" : ""}`;
    case "conclusion": return `Conclusion, written by ${who}`;
    case "signoff": return `${who}'s sign-off: ${t.sections.Verdict ?? ""}`;
    case "task": return `Task ${t.round}, from ${who}`;
    case "result": return `${who}'s result for task ${t.round}${v ? `, version ${v}` : ""}${t.revision && current && t.revision !== current ? " (not current)" : ""}`;
    case "question": return `${who}'s question in task ${t.round}`;
    case "answer": return t.author === "user" ? `${(t.sections.By || "you").replace(/^\w/, (c) => c.toUpperCase())} answered the question in task ${t.round}` : `${who}'s answer in task ${t.round}`;
    case "passed": return `${who} passed the question in task ${t.round} to you`;
    case "test": return `${who} tested round ${t.round}`;
    default: return `${who}'s review of task ${t.round}: ${t.sections.Verdict ?? ""}`;
  }
}

/** Where a write goes, in plain words: client, connection, environment and action. */
function target(g: Grant): string {
  return `<dl class="what"><dt>Client</dt><dd>${escape(g.client)}</dd><dt>Connection</dt><dd>${escape(g.connectionName || g.connection)}${g.connectionName && g.connectionName !== g.connection ? ` <span class="muted">(${escape(g.connection)})</span>` : ""}</dd>` +
    `<dt>Environment</dt><dd><strong>${escape(envLabel(g.environment))}</strong></dd><dt>Action</dt><dd><code>${escape(g.action)}</code></dd></dl>`;
}

/** A blocked write waiting for the user: exactly what would be approved, what the chat said, and Approve
 * (off when the words name another environment than the connection's) or Decline. */
export function requestCard(g: Grant, back: string, canApprove = true): string {
  const mismatch = envMismatch(g);
  const scopes = g.scope === "until_revoked" ? (["once", "until_revoked"] as const) : (["once"] as const);
  const why = g.envFrom
    ? `<p><strong>${escape(envChanged(g.envFrom, g.environment))}.</strong> The board first saw this connection as ${escape(g.envFrom)}, and Ringkeeper Connect now says ${escape(g.environment)}. Approving accepts ${escape(g.environment)} for this connection from now on.</p>`
    : `<p>A chat tried this and the board blocked it, because nothing approves it. It runs only if you approve it here.</p>`;
  return `<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">A write is waiting for your approval</h2>
${why}${target(g)}
<p class="muted" style="margin-bottom:.25rem">What the chat said it is for (its own words, not checked):</p><div class="turn" style="border-left:3px solid var(--line);padding-left:.75rem">${escape(g.requestText)}</div>
${mismatch ? `<p class="error"><strong>${escape(mismatch)}</strong></p>` : ""}
${canApprove ? `<form method="post" action="/grants/${g.id}/approve"><input type="hidden" name="back" value="${escape(back)}">
<div>${scopes.map((sc, i) => `<p style="margin:.25rem 0"><label><input type="radio" name="scope" value="${sc}"${i === 0 ? " checked" : ""}> ${escape(scopeMeans(sc, g))}</label></p>`).join("")}</div>
<label>Your words, kept with the approval and quoted when a write is blocked (optional)<textarea name="note" maxlength="1000"></textarea></label>
<p class="row"><button${mismatch ? " disabled" : ""}>Approve</button> <button class="secondary" formaction="/grants/${g.id}/decline">Decline</button></p></form>` : WAIT_FOR_APPROVER}</div>`;
}

const WAIT_FOR_APPROVER = `<p class="muted">Only the Owner or this client's Approver can approve it. A comment saying "approved" doesn't count.</p>`;

function grantState(g: Grant): string {
  if (g.state === "pending") return "Waiting for approval";
  if (g.state === "declined") return `Declined by ${escape(person(g.grantedBy))} ${time(g.grantedAt ?? g.requestedAt)}`;
  if (g.revokedAt != null) return `Revoked by ${escape(person(g.revokedBy))} ${time(g.revokedAt)}`;
  if (g.scope === "once" && g.usedAt != null) return `Used ${time(g.usedAt)}`;
  return "Active";
}

/** One approval with its status and, while it still lets writes run, a Revoke button. */
export function grantRow(g: Grant, back: string, title = "", canRevoke = true): string {
  const active = canRevoke && g.state === "granted" && g.revokedAt == null && !(g.scope === "once" && g.usedAt != null);
  return `<li><span class="pill">${grantState(g)}</span> <code>${escape(g.action)}</code> on ${escape(g.connectionName || g.connection)} · <strong>${escape(envLabel(g.environment))}</strong> · ${escape(g.client)}` +
    (g.state === "granted" ? ` · ${escape(scopeLabel(g.scope))} · approved by ${escape(person(g.grantedBy))} ${time(g.grantedAt ?? 0)}` : ` · asked ${time(g.requestedAt)}`) +
    (title ? ` · <a href="/d/${escape(g.debateId)}">${escape(title)}</a>` : "") +
    (g.state === "granted" && g.scope === "once" && g.requestText ? `<div class="muted">For this call only: ${escape(g.requestText)}</div>` : "") +
    (g.note ? `<div class="muted">${escape(person(g.grantedBy))}'s words: '${escape(g.note)}'</div>` : "") +
    (g.revokeReason ? `<div class="muted">${escape(g.revokeReason)}.</div>` : "") +
    (active ? `<form method="post" action="/grants/${g.id}/revoke" style="margin:.25rem 0 0"><input type="hidden" name="back" value="${escape(back)}"><button class="secondary">Revoke</button></form>` : "") + `</li>`;
}

/** Whether a write the board allowed actually ran, as Ringkeeper Connect reported it. */
export function ranWords(c: Pick<Check, "allowed" | "result" | "resultError" | "resultAt">): string {
  if (!c.allowed) return "Didn't run";
  if (c.result === "ok") return `Ran ${time(c.resultAt ?? 0)}`;
  if (c.result === "failed") return `Ran, but failed: ${c.resultError || "no reason given"}`;
  return "No report from Ringkeeper Connect yet";
}

function checkEvent(c: Check): { at: number; html: string } {
  const head = `${c.allowed ? "Write allowed" : "Write blocked"}: ${c.action} on ${c.connection} (${c.environment})${c.client ? ` for ${c.client}` : ""}${c.grantId != null ? ` · approval #${c.grantId}` : ""}`;
  const ran = c.allowed ? ` <span class="pill">${escape(ranWords(c))}</span>` : "";
  return { at: c.createdAt, html: `<div class="card"><strong>${escape(head)}</strong>${ran} <span class="muted">· ${time(c.createdAt)} · ${escape(c.id)}</span><div class="turn muted">${escape(c.message)}</div></div>` };
}

/** What a card on the page is about: one task, or the whole session when its tasks have no lines of their own. */
type Piece = Pick<TaskView, "status" | "reason" | "revision" | "versionLines" | "pendingChecks" | "approval"> & { n: number; title: string };

function pieces(v: DebateView): Piece[] {
  const several = (v.tasks?.length ?? 0) > 1;
  return v.tasks?.map((t) => ({ ...t, title: several ? `Task ${t.n}: ` : "" })) ??
    [{ status: v.debate.status, reason: v.debate.waitReason, revision: v.revision, versionLines: v.versionLines, pendingChecks: v.pendingChecks, approval: v.approval, n: 0, title: "" }];
}

/** The session's tasks, each with who does it and where it stands. */
function tasksCard(v: DebateView, name: (k: string) => string): string {
  if ((v.tasks?.length ?? 0) < 2) return "";
  const what = (t: TaskView) => { const s = t.text.replace(/^#.*$/m, "").split(/^#/m)[0].replace(/\s+/g, " ").trim(); return s.length > 100 ? `${s.slice(0, 100)}…` : s; };
  const later = v.tasks!.some((t) => t.round > 1);
  const rows = v.tasks!.map((t, i) => `${later && t.round !== v.tasks![i - 1]?.round ? `<li><strong>Round ${t.round}</strong></li>` : ""}<li><details><summary><strong>Task ${t.n}</strong>: ${escape(what(t))}<br><span class="muted">${escape(name(t.seat))}${t.revision ? ` · ${escape(shortRev(t.revision))}` : ""} · ${escape(t.words.startsWith(`${name(t.seat)}: `) ? t.words.slice(name(t.seat).length + 2) : t.words)}</span></summary><div class="turn">${body(t.text)}</div></details></li>`).join("");
  return `<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Tasks</h2><ul class="list" style="overflow-wrap:anywhere">${rows}</ul></div>`;
}

/** A button pressed on the project page comes back to it. */
const backTo = (v: DebateView) => (v.back ? `<input type="hidden" name="back" value="${escape(v.back)}">` : "");

/** After the last round something still failed: the Owner decides. */
function roundCard(v: DebateView): string {
  const r = v.rounds;
  if (!r?.asks || !r.test) return "";
  const list = (xs: string[]) => `<ul style="overflow-wrap:anywhere">${xs.map((x) => `<li>${escape(x)}</li>`).join("")}</ul>`;
  const id = escape(v.debate.id);
  const n = r.test.failed.length;
  return `<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">Round ${r.now} is done, and ${n === 1 ? "1 thing" : `${n} things`} still failed</h2>
${list(r.test.failed)}${r.test.notTested.length ? `<p class="muted" style="margin-bottom:.25rem">Not tested:</p>${list(r.test.notTested)}` : ""}
${v.role === "Owner" ? `<div class="row">${r.canAdd ? `<form method="post" action="/d/${id}/round" style="margin:0">${backTo(v)}<input type="hidden" name="round" value="${r.now}"><input type="hidden" name="choice" value="more"><button>One more round</button></form>` : ""}<form method="post" action="/d/${id}/round" style="margin:0" data-confirm="${escape(`Finish now, although ${n === 1 ? "1 thing still fails" : `${n} things still fail`}? A finished session can't be opened again.`)}">${backTo(v)}<input type="hidden" name="round" value="${r.now}"><input type="hidden" name="choice" value="finish"><button class="secondary">Finish</button></form></div>
<p class="muted" style="font-size:.85rem">${r.canAdd ? "In one more round the lead gives out tasks for what failed, and tests again." : "This session has had all the rounds or tasks it can. Finish it, and open a new one for the rest."}</p>` : `<p class="muted">The Owner decides: one more round, or finish.</p>`}</div>`;
}

/** Which round it is, what the last test found, and the number of rounds, which only the Owner changes. */
function roundsPanel(v: DebateView): string {
  const r = v.rounds;
  if (!r || ENDED.includes(v.debate.status)) return "";
  const last = r.test ? `The test of round ${r.test.round}: ${r.test.failed.length ? `${r.test.failed.length} failed` : "nothing failed"}.` : "Once every task of a round is finished, the lead tests the real product. What fails becomes the next round.";
  const options = Array.from({ length: r.max - r.now + 1 }, (_, i) => r.now + i).map((n) => `<option value="${n}"${n === r.most ? " selected" : ""}>${n}</option>`).join("");
  return `<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Round ${r.now} of at most ${r.most}</h2><p class="muted">${last}</p>
${v.role === "Owner" ? `<form method="post" action="/d/${escape(v.debate.id)}/rounds" class="row"><label>Most rounds <select name="rounds">${options}</select></label><button class="secondary">Save</button></form><p class="muted" style="font-size:.85rem;margin-bottom:0">The session ends sooner when nothing fails. Only you can change this number.</p>` : ""}</div>`;
}

/** A question a task waits for. The user can answer it at any time: it needs them only once the lead passed it on. */
function questionCard(v: DebateView, t: TaskView, name: (k: string) => string): string {
  const q = t.question!;
  const seat = v.seats.find((s) => s.key === t.seat);
  const may = v.role === "Owner" || (v.role === "Approver" && !!seat && canDirect({ userId: v.viewerId, role: v.role }, seat.direct));
  const mine = q.passed !== null;
  const who = escape(name(t.seat));
  const quote = (text: string) => `<div class="turn" style="border-left:3px solid var(--line);padding-left:.75rem">${body(text)}</div>`;
  return `<div class="card"${mine ? ` style="border-color:var(--accent)"` : ""}><h2 style="font-size:1.1rem;margin-top:0">Task ${t.n}: ${mine ? (may ? `${who} has a question for you` : `${who}'s question waits for an answer`) : `${who} asked a question`}</h2>
${mine ? "" : `<p class="muted">${escape(name(v.debate.origin))} has it now and answers it, or passes it to you.${may ? " You can also answer it here." : ""}</p>`}${quote(q.text)}
<p class="muted" style="margin-bottom:.25rem">Why it matters:</p>${quote(q.why)}
${q.passed ? `<p class="muted" style="margin-bottom:.25rem">${escape(name(v.debate.origin))} couldn't answer it:</p>${quote(q.passed)}` : ""}
${may ? `<form method="post" action="/d/${escape(v.debate.id)}/answer">${backTo(v)}<input type="hidden" name="task" value="${t.n}"><input type="hidden" name="question" value="${q.n}"><label style="display:block;margin-top:1rem">Your answer<textarea name="text" required maxlength="4000"></textarea></label><p><button>Send the answer</button></p></form>
<p class="muted" style="font-size:.85rem">Only this task waits for it. An answer approves nothing: approvals have their own buttons. Don't write passwords or keys here.</p>` : `<p class="muted">Only the Owner, or an Approver who can direct ${who}, can answer it.</p>`}</div>`;
}

/** A result being checked, or flagged for the user: Accept anyway, Send back, and a person seat's own check. */
function reviewCard(v: DebateView, p: Piece, name: (k: string) => string, canApprove: boolean): string {
  const id = escape(v.debate.id);
  const flagged = p.status === "flagged";
  const mine = v.seats.find((s) => s.kind === "person" && s.userId === v.viewerId && p.pendingChecks.includes(s.key));
  const which = p.revision ? ` · version ${escape(shortRev(p.revision))}` : "";
  const head = p.title + (flagged ? `Waiting for you: ${escape(p.reason || "a checker wants you to look at the latest result")}` : `Being checked by ${escape(p.pendingChecks.map(name).join(" and ") || "the checkers")}`) + which;
  const lines = p.versionLines.length ? `<ul class="muted" style="font-size:.9rem">${p.versionLines.map((l) => `<li>${escape(l)}</li>`).join("")}</ul>` : "";
  // Each button names the version it was pressed on; the board refuses it if a newer version arrived meanwhile.
  const rev = `${backTo(v)}<input type="hidden" name="revision" value="${escape(p.revision)}">`;
  const buttons = canApprove ? `<form method="post" action="/d/${id}/accept-anyway">${rev}<label>Optional note<textarea name="note" maxlength="1000"></textarea></label>
<p class="row"><button>Accept anyway</button>${flagged ? ` <button class="secondary" formaction="/d/${id}/send-back">Send back</button>` : ""}</p></form>
<p class="muted" style="font-size:.85rem">Accept anyway gives the result to the lead now and is logged. Send back returns it to the worker with your note.${v.back ? "" : " Stop is below."}</p>` : "";
  const check = mine ? `<form method="post" action="/d/${id}/check">${rev}<h3 style="font-size:1rem">Your check, as ${escape(mine.label)}${which}</h3>
<p class="row"><label><input type="radio" name="verdict" value="pass" required> Pass</label><label><input type="radio" name="verdict" value="fix"> Fix</label><label><input type="radio" name="verdict" value="flag"> Flag for me later</label></p>
<label>Notes<textarea name="notes" required maxlength="4000"></textarea></label><label>Changes (for fix, one per line)<textarea name="changes" maxlength="4000"></textarea></label><p><button>Post my check</button></p></form>` : "";
  return `<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">${head}</h2>${lines}${buttons}${check}</div>`;
}

/** Under a message: the seats it wasn't sent to and why, with Send it on, and the seats someone sent it on to. */
function notSentLines(debateId: string, c: DebateView["comments"][number]): string {
  const held = (c.notSent ?? []).map((h) => `<div class="row" style="margin-top:.5rem"><span class="muted" style="flex:1 1 14rem">${escape(h.why)}</span>${h.canSend
    ? `<form method="post" action="/d/${escape(debateId)}/comment/${c.id}/send"><input type="hidden" name="seat" value="${escape(h.key)}"><button class="secondary">Send it on</button></form>` : ""}</div>`);
  const on = (c.passedOn ?? []).map((p) => `<div class="muted" style="margin-top:.5rem">Sent on to ${escape(p.label)} by ${escape(p.by)}, ${time(p.at)}.</div>`);
  return [...held, ...on].join("");
}

/** The part of a debate page that refreshes itself. */
export function thread(v: DebateView): string {
  const d = v.debate;
  const byKey = new Map(v.seats.map((s) => [s.key, s.label]));
  const name = (k: string) => byKey.get(k) || (DISPLAY as Record<string, string>)[k] || k;
  const cards = pieces(v);
  const turns = v.turns.map((t) => {
    // A result or check is "not current" when its own task has a newer version.
    const current = v.tasks ? v.tasks.find((x) => x.id === t.taskId)?.revision ?? "" : v.revision;
    const given = v.tasks?.filter((x) => x.turnId === t.id) ?? [];
    const head = (t.kind === "task" && v.tasks && given.length !== 1 ? `${given.length ? `Tasks ${given.map((x) => x.n).join(", ")}` : "A change to the tasks"}, from ${name(t.author)}` : heading(t, name, current)) + (t.superseded ? " (superseded: the debate was extended after it)" : "") +
      (t.stale ? " · checked an older version, so it doesn't count" : "");
    return { at: t.finishedAt, html: `<div class="card"><h2 style="font-size:1.05rem;margin-top:0">${escape(head)} <span class="muted" style="font-weight:normal">· ${time(t.finishedAt)}</span></h2><div class="turn">${body(t.content)}</div></div>` };
  });
  const notes = v.comments.map((c) => ({
    at: c.createdAt,
    html: `<div class="card"><strong>${escape(c.authorId == null ? "Note from the board" : commentLabel(c))}</strong>${c.authorId == null ? "" : ` <span class="pill">${escape(c.status ?? "waiting")}</span>`} <span class="muted">· ${time(c.createdAt)}</span><div class="turn">${escape(c.text)}</div>${notSentLines(d.id, c)}</div>`,
  }));
  const canApprove = CAN.approve.includes(v.role);
  const events = [...turns, ...notes, ...v.checks.map(checkEvent)].sort((a, b) => a.at - b.at).map((e) => e.html).join("");
  const seats = v.seats.map((s) => {
    const where = [s.project && `project ${s.project}`, s.chat && `chat "${s.chat}"`].filter(Boolean).join(", ");
    const state = s.joinedAt == null ? "not joined yet" : s.lastSeen ? `last checked ${time(s.lastSeen)}` : "joined";
    return `<li>${escape(s.label || name(s.key))}${where ? ` (${escape(where)})` : ""}: ${state}</li>`;
  }).join("");
  const ended = ENDED.includes(d.status);
  const reason = d.status === "failed" ? d.waitReason : ended ? "" : (v.tasks?.filter((t) => t.status !== "done").length ?? 0) > 1 ? "Where each task stands is below." : v.now;
  const withoutYou = v.steps?.length ? `<div class="card"><strong>${v.role === "Owner" ? "Approved without you" : "Approved by the lead"}</strong><ul class="list">${[...v.steps].reverse().map((x) => stepRow(x, false, v.role === "Owner")).join("")}</ul></div>` : "";
  const inProject = !!v.project || !!v.actions?.length;
  // Actions of a project have their own cards, each for one exact action.
  const approval = v.project ? "" : cards.filter((p) => p.approval).map(({ approval: a, title, n }) => `<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">${title}${canApprove ? "Your approval is needed" : "Waiting for approval"}</h2>
<p>Your ${escape(name(a!.by))} chat wants to:</p><ul>${a!.asks.map((x) => `<li>${escape(x)}</li>`).join("")}</ul>
${a!.leadNotes ? `<p class="muted">Your ${escape(name(d.origin))} chat reviewed the result and accepted it: ${escape(a!.leadNotes)}</p>` : ""}
<details open><summary><strong>What it did and what it will change</strong> <span class="muted">(its full report)</span></summary><div class="turn" style="border-left:3px solid var(--line);padding-left:.75rem">${body(a!.result)}</div></details>
${canApprove ? `<form method="post" action="/d/${escape(d.id)}/approve">${n ? `<input type="hidden" name="task" value="${n}">` : ""}<label>Optional note for the chats<textarea name="note" maxlength="1000"></textarea></label>
<p class="row"><button>Approve</button> <button class="secondary" formaction="/d/${escape(d.id)}/decline">Decline</button></p></form>
<p class="muted">Only the Owner or this client's Approver can approve these. The chats cannot, and a comment saying "approved" doesn't count.</p>` : WAIT_FOR_APPROVER}</div>`).join("");
  const questions = (v.tasks ?? []).filter((t) => t.question).sort((a, b) => Number(b.question!.passed !== null) - Number(a.question!.passed !== null)).map((t) => questionCard(v, t, name)).join("");
  const asks = new Set((v.tasks ?? []).filter((t) => t.question).map((t) => t.n));
  const review = cards.filter((p) => (p.status === "in_review" || p.status === "flagged") && !asks.has(p.n)).map((p) => reviewCard(v, p, name, canApprove)).join("");
  const word = d.mode === "tasks" && d.status === "running" ? "Working" : STATUS_WORDS[d.status];
  const back = `/d/${d.id}`;
  const requests = v.requests.map((g) => requestCard(g, back, canApprove)).join("");
  const grants = v.grants.length ? `<div class="card"><h2 style="font-size:1.05rem;margin-top:0">Approved writes in this session</h2><ul class="list">${v.grants.map((g) => grantRow(g, back, "", canApprove)).join("")}</ul></div>` : "";
  const actions = (v.actions ?? []).filter((g) => g.state === "pending").map((g) => [g, cards.find((p) => p.approval && `turn:${p.approval.turnId}` === g.source)] as const).map(([g, p]) => actionCard(g, back, v.role === "Owner", p?.approval?.result ?? "", p?.title)).join("");
  const done = (v.actions ?? []).filter((g) => g.state !== "pending");
  const history = inProject && done.length ? `<div class="card"><h2 style="font-size:1.05rem;margin-top:0">Actions you decided on</h2><ul class="list">${done.map((g) => actionRow(g, back, "", v.role === "Owner")).join("")}</ul></div>` : "";
  return `${roundCard(v)}${requests}${questions}${review}${actions}${approval}${publishCard(v, name(d.origin))}${withoutYou}${grants}${history}<div class="card"><p style="margin-top:0"><span class="pill">${escape(word)}</span> ${escape(reason)}</p>
${v.outcome && d.status === "done" ? `<p><strong>${escape(v.outcome)}</strong></p>` : ""}
<ul>${seats}</ul><p class="muted">${d.mode === "tasks" ? `Task session, up to ${d.settings.maxRounds} task(s)${v.rounds ? ` a round. Round ${v.rounds.now} of at most ${v.rounds.most}` : ""}` : `Up to ${d.settings.maxRounds} round(s)`}. Started ${time(d.createdAt)} from ${escape(name(d.origin))}.</p>
${v.heldCount ? `<p><strong>${v.heldCount} message${v.heldCount === 1 ? "" : "s"} held</strong> <span class="muted">See below which seat didn't get it, and why.</span></p>` : ""}
${ended ? "" : `<p class="muted">If a chat stopped (its reply ended or you closed it), open it and say "continue the board debate ${escape(d.id)}".</p>`}</div>
${tasksCard(v, name)}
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

export function approvalsPage(v: { grants: Grant[]; checks: Check[]; titles: Record<string, string>; owner?: boolean; canApprove?: number[]; actions?: ActionCard[]; steps?: StepShown[] }, notice = "", error = ""): Response {
  const owner = v.owner !== false;
  const may = (g: Grant) => owner || (v.canApprove ?? []).includes(g.id);
  const waiting = v.grants.filter((g) => g.state === "pending");
  const rest = v.grants.filter((g) => g.state !== "pending");
  const done = (v.steps ?? []).filter((x) => !x.waits);
  return html("Approvals", `<h1 style="font-size:1.4rem">Approvals</h1>${notice ? `<p class="pill">${escape(notice)}</p>` : ""}${error ? `<p class="error">${escape(error)}</p>` : ""}
<p class="muted">What waits for you, and what was approved before. Nothing a chat or a comment says counts as your approval.</p>
${stepsWaiting(v.steps ?? [])}
${(v.actions ?? []).filter((g) => g.state === "pending").map((g) => actionCard(g, "/approvals", owner)).join("")}
${waiting.map((g) => requestCard(g, "/approvals", may(g))).join("")}
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">In your sessions</h2><p class="muted">Publishing and other steps the chats asked for.</p>${done.length ? `<ul class="list">${done.map((x) => stepRow(x, true, owner)).join("")}</ul>` : `<p class="muted">None yet.</p>`}</div>
${(v.actions ?? []).some((g) => g.state !== "pending") ? `<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Project actions</h2><ul class="list">${(v.actions ?? []).filter((g) => g.state !== "pending").map((g) => actionRow(g, "/approvals", g.title, owner)).join("")}</ul></div>` : ""}
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Writes to clients' systems</h2><p class="muted">Every write needs an approval from this page or a session page. Ringkeeper Connect asks the board right before each one. Revoke stops an approval for every write that hasn't run yet.${owner ? ` The check key for Ringkeeper Connect is in <a href="/me">Settings</a>.` : ""}</p>${rest.length ? `<ul class="list">${rest.map((g) => grantRow(g, "/approvals", v.titles[g.debateId] ?? "", may(g))).join("")}</ul>` : `<p class="muted">None yet. These come from Ringkeeper Connect.</p>`}</div>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Recent checks</h2>${v.checks.length ? v.checks.map((c) => checkEvent(c).html).join("") : `<p class="muted">None yet. Only writes that go through Ringkeeper Connect are checked and listed here.</p>`}</div>`, { signedIn: true, owner });
}

/** One card for each result that waits. It is decided on the session's page, next to the full report. */
function stepsWaiting(steps: StepShown[]): string {
  const by = new Map<string, StepShown[]>();
  for (const x of steps) if (x.waits) by.set(`${x.g.debateId} ${x.g.source}`, [...(by.get(`${x.g.debateId} ${x.g.source}`) ?? []), x]);
  return [...by.values()].map((xs) => `<div class="card" style="border-color:var(--accent)"><strong>Waiting for approval</strong><p>In <a href="/d/${escape(xs[0].g.debateId)}">${escape(xs[0].title)}</a>:</p>
<ul style="overflow-wrap:anywhere">${[...xs].reverse().map((x) => `<li>${escape(x.g.action)}</li>`).join("")}</ul><p><a href="/d/${escape(xs[0].g.debateId)}">Read the report and decide</a></p></div>`).join("");
}

/** One step of a task session: what was approved, by whom and when, and for a publish how it went. */
function stepRow({ g, title }: StepShown, where: boolean, owner: boolean): string {
  const lead = byLead(g);
  const pill = g.state === "granted" ? "Approved" : g.state === "declined" ? "Declined" : "Not decided";
  const how = g.state === "pending" ? `Asked ${time(g.requestedAt)}. Its task or session ended first`
    : `${pill} by ${escape(person(g.grantedBy))}${lead ? `, because ${owner ? "you" : "the Owner"} turned on “Decide without me”` : ""}, ${time(g.grantedAt ?? g.requestedAt)}`;
  const went = g.outcome === "ok" ? " It went live." : g.outcome === "failed" ? " It didn't go live." : lead ? " No report on it yet." : "";
  const link = !where ? "" : title ? ` · <a href="/d/${escape(g.debateId)}">${escape(title)}</a>` : " · a deleted session";
  return `<li style="overflow-wrap:anywhere"><span class="pill">${pill}</span> ${escape(g.action)}<div class="muted">${how}.${went}${g.revision ? ` · result ${escape(shortRev(g.revision))}` : ""}${link}</div>` +
    `${g.note ? `<div class="muted">Note: ${escape(g.note)}</div>` : ""}</li>`;
}

/** Who approves publishing in this session. Only the Owner changes it, with one button. */
function publishCard(v: DebateView, lead: string): string {
  const d = v.debate;
  if (d.mode !== "tasks" || !d.settings.perTask || v.project || ENDED.includes(d.status)) return "";
  const on = !!d.settings.leadPublishes;
  const who = escape(lead);
  if (v.role !== "Owner") return on ? `<div class="card"><strong>${who} approves publishing here</strong><p class="muted" style="margin-bottom:0">The Owner turned that on.</p></div>` : "";
  return on ? `<div class="card"><strong>Publishing goes ahead without you</strong><p>The chats discuss it. ${who} checks each version and approves it, and it is published at once. You get a message each time.</p>
<p class="muted">They still ask you before they spend money, contact people, delete something, or change access or real data, and after a publish that didn't work. What waits for you now still needs your answer.</p>
<form method="post" action="/d/${escape(d.id)}/ask-me-again"><button class="secondary">Ask me again</button></form></div>`
    : `<div class="card"><strong>Publishing waits for you</strong><p>Each time a version is ready to go live, the chats stop until you approve it. Or let ${who} check and approve it, so they publish and go on by themselves.</p>
<form method="post" action="/d/${escape(d.id)}/decide-without-me"><button>Decide without me</button></form>
<p class="muted" style="font-size:.85rem;margin-bottom:0">Only for publishing what they build here. Money, messages to people, deleting, access and real data still wait for you. You can change it at any time.</p></div>`;
}

/** Who approves publishing in new task sessions, on the Settings page. */
export function publishSettingCard(on: boolean): string {
  const pick = (value: string, words: string, now: boolean) => `<p style="margin:.25rem 0"><label><input type="radio" name="who" value="${value}"${now ? " checked" : ""}> ${words}</label></p>`;
  return `<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Publishing in new task sessions</h2><form method="post" action="/me/publishing">${pick("me", "Ask me each time", !on)}${pick("lead", "Decide without me: the chat that leads checks each version and approves it", on)}
<p class="muted">You can change it for one session on its page. Everything else that needs your approval still waits for you. In a project, its three lists decide.</p><p><button>Save</button></p></form></div>`;
}

/** What exactly an approval of one action covers. */
function actionTarget(g: ActionCard): string {
  const rows = g.command ? `<li>Command: <code>${escape(g.command)}</code></li><li>Commit: <code>${escape(g.commit)}</code></li>` : `<li>Done by hand: the board can't check or stop this one itself.</li>`;
  return `<ul>${rows}<li>Result version: <code>${escape(g.revision)}</code></li></ul>`;
}

/** One action waiting for the Owner, with exactly what it is for. */
export function actionCard(g: ActionCard, back: string, owner: boolean, result = "", title = ""): string {
  const buttons = g.paused ? `<p class="muted">Its session is paused, so this waits too. Resume the session, then decide.</p>` : owner ? `<form method="post" action="/grants/${g.id}/approve"><input type="hidden" name="back" value="${escape(back)}">
<label>Optional note for the agent<textarea name="note" maxlength="1000"></textarea></label>
<p class="row"><button${g.problem ? " disabled" : ""}>Approve</button> <button class="secondary" formaction="/grants/${g.id}/decline">Decline</button></p></form>
<p class="muted">It works once, for this version only, and ends after 24 hours.${g.command ? " The runner runs it in your own account, with your sign-ins, and so does any code in that commit it starts." : ""}</p>` : `<p class="muted">Only the Owner can approve this. A comment saying "approved" doesn't count.</p>`;
  return `<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">${title}${owner && !g.paused ? "Your approval is needed" : "Waiting for approval"}: ${escape(g.action)}</h2>
${back === "/approvals" ? `<p>In <a href="/d/${escape(g.debateId)}">${escape(g.title)}</a></p>` : ""}${actionTarget(g)}
${g.problem && !g.paused ? `<p class="error"><strong>${escape(g.problem)}.</strong> Approve is off. Decline it, and let the chats ask again.</p>` : ""}
${result ? `<details><summary><strong>The result it is for</strong> <span class="muted">(the full report)</span></summary><div class="turn" style="border-left:3px solid var(--line);padding-left:.75rem">${body(result)}</div></details>` : ""}${buttons}</div>`;
}

/** One decided action: what happened to it and, while it wasn't used, Take it back. */
export function actionRow(g: ActionCard, back: string, title: string, owner: boolean): string {
  const open = g.state === "granted" && g.usedAt == null && g.revokedAt == null;
  return `<li><span class="pill">${escape(g.state === "declined" ? "Declined" : open && !g.problem ? "Approved" : g.usedAt != null ? "Used" : "Ended")}</span> <strong>${escape(g.action)}</strong>${title ? ` · <a href="/d/${escape(g.debateId)}">${escape(title)}</a>` : ""}
<div>${escape(g.state === "declined" ? "Declined" : "Approved")} by ${escape(person(g.grantedBy))} ${time(g.grantedAt ?? 0)}${g.state === "declined" ? "" : `; ${escape(g.problem || g.revokeReason || g.words)}${g.finishedAt ? ` ${time(g.finishedAt)}` : ""}`}.</div>
<div class="muted" style="font-size:.9rem;overflow-wrap:anywhere">${g.command ? `<code>${escape(g.command)}</code> at commit <code>${escape(g.commit.slice(0, 12))}</code>, ` : ""}for version <code>${escape(g.revision)}</code>${g.note ? `. Note: ${escape(g.note)}` : ""}</div>${open && !g.problem && owner
    ? `<form method="post" action="/grants/${g.id}/revoke" style="margin:.25rem 0"><input type="hidden" name="back" value="${escape(back)}"><button class="secondary">Take it back</button></form>` : ""}</li>`;
}

/** The Owner's projects. */
export function projectsPage(list: { id: number; name: string; client: string; sessions: number; runner: string }[], clients: { id: number; name: string }[], error = ""): Response {
  const rows = list.map((p) => `<li><a href="/projects/${p.id}"><strong>${escape(p.name)}</strong></a>${p.client ? ` <span class="muted">for ${escape(p.client)}</span>` : ""}<div class="muted">${p.sessions} session${p.sessions === 1 ? "" : "s"} · ${escape(p.runner)}</div></li>`).join("");
  return html("Projects", `<h1 style="font-size:1.4rem">Projects</h1>${error ? `<p class="error">${escape(error)}</p>` : ""}
<p class="muted">A project keeps its seats, your rules, and what an agent may do by itself, what waits for your approval and what never happens. One sentence in a chat then starts a round.</p>
<div class="card">${rows ? `<ul class="list">${rows}</ul>` : `<p class="muted">None yet.</p>`}</div>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">New project</h2><form method="post" action="/projects"><p class="row"><input name="name" placeholder="Name" maxlength="80" required>
<select name="client" aria-label="Client"><option value="">No client</option>${clients.map((c) => `<option value="${c.id}">${escape(c.name)}</option>`).join("")}</select><button>Add</button></p></form></div>`, { signedIn: true, status: error ? 400 : 200 });
}

const TEXT_HINTS: Record<(typeof TEXTS)[number], [string, string]> = {
  rules: ["What every seat should keep to, and decisions already made. The lead answers questions from this.", "Prices are always shown with cents."],
  test: ["How the lead tests the real product at the end of a round.", "Open the menu page, press Download, and check the file against the page."],
  publish: ["How a finished change goes live, and who does it.", "The site: push main. The booking app: I publish it by hand."],
  links: ["Where things are. One per line.", "Live site: https://harbor-bakery.example"],
};

/** What was typed when the board couldn't save it, so nothing has to be typed again. A new seat has no id. */
export type Draft = { texts?: SetupTexts; seat?: SavedSeat; /** The folded part to show open. */ open?: string };

/** The saved setup: the seats, each with its worker, and the user's own texts. */
function setupCard(v: ProjectView, draft: Draft = {}): string {
  const at = `/projects/${v.project.id}`;
  const form = (saved: SavedSeat | null) => {
    const s = draft.seat && draft.seat.id === (saved?.id ?? "") ? draft.seat : saved;
    const holder = s ? (s.worker ? "worker" : s.app) : "worker";
    const pick = (value: string, words: string) => `<option value="${value}"${holder === value ? " selected" : ""}>${words}</option>`;
    return `<form method="post" action="${at}/seat${saved ? `/${saved.id}` : ""}"><p><label>Name<input name="label" maxlength="60" required value="${escape(s?.label ?? "")}" placeholder="Site code" style="width:100%"></label></p>
<p><label>Who holds it<br><select name="app" style="width:100%">${pick("worker", "Claude Code on my computer (the worker)")}${pick("claude", "A Claude chat")}${pick("gpt", "A ChatGPT chat")}${pick("grok", "A Grok chat")}${pick("person", "Me, on the board page")}</select></label></p>
<p><label>Job, in your words<textarea name="job" maxlength="1400">${escape(s?.job ?? "")}</textarea></label></p>
<p><label>What it may change<textarea name="may" maxlength="500" style="min-height:3rem" placeholder="Only the export package, on its own branch">${escape(s?.may ?? "")}</textarea></label></p>
<p><label>Your name for its folder (only for the worker)<input name="folder" maxlength="60" value="${escape(s?.folder ?? "")}" placeholder="export package" style="width:100%"></label></p>
<p style="font-size:.9rem"><label><input type="checkbox" name="must_pass" value="1"${s?.mustPass ? " checked" : ""}> Must pass results (it checks the others' work and gets no tasks)</label></p><p><button>${saved ? "Save" : "Add seat"}</button></p></form>`;
  };
  const rows = v.setup.seats.map((s) => {
    const words = v.workers[s.id];
    const key = !s.worker ? "" : `<div class="row" style="margin-top:.25rem"><form method="post" action="${at}/seat/${s.id}/worker"${words ? ` data-confirm="${escape(`Make a new worker key for ${s.label}? The one it uses now stops working at once.`)}"` : ""}><button${words ? ` class="secondary"` : ""}>${words ? "New worker key" : "Connect my computer"}</button></form>${words ? `<form method="post" action="${at}/seat/${s.id}/worker/remove" data-confirm="${escape(`End the worker key of ${s.label}? The worker on your computer stops working this seat at once.`)}"><button class="secondary">End its key</button></form>` : ""}</div>`;
    const who = s.app === "person" ? "me, on the board page" : s.worker ? "Claude Code on my computer" : `${DISPLAY[s.app as App]} chat`;
    return `<li><strong>${escape(s.label)}</strong> <span class="muted">(${escape(who)}${s.folder ? `, in “${escape(s.folder)}”` : ""}${s.mustPass ? ", must pass results" : ""})</span>
<div>${s.job ? `Job: “${escape(s.job)}”` : `<span class="muted">No job set.</span>`}</div>${s.may ? `<div class="muted" style="font-size:.9rem">May change: ${escape(s.may)}</div>` : ""}${s.worker ? `<div style="font-size:.9rem">Now: ${escape(words ?? "not connected to your computer yet")}.</div>` : ""}${key}
<details${draft.seat?.id === s.id ? " open" : ""}><summary style="padding:.4rem 0">Change</summary>${form(s)}<form method="post" action="${at}/seat/${s.id}/remove" data-confirm="${escape(`Take ${s.label} out of the setup?${s.worker ? " Its worker key stops working at once." : ""}`)}"><button class="secondary">Take it out</button></form></details></li>`;
  }).join("");
  const texts = TEXTS.map((n) => `<p><label><strong>${TEXT_WORDS[n]}</strong> <span class="muted">${TEXT_HINTS[n][0]}</span><textarea name="${n}" placeholder="${escape(TEXT_HINTS[n][1])}">${escape((draft.texts ?? v.setup)[n])}</textarea></label></p>`).join("");
  const filled = TEXTS.filter((n) => v.setup[n]).map((n) => TEXT_WORDS[n].toLowerCase());
  return `${v.cantStart ? `<p class="muted">Save the seats and your texts once. Then one sentence in a chat starts a round. ${escape(v.cantStart)}</p>` : `<p>To start a round, say in the chat that should lead it: <strong>“Start a round on ${escape(v.project.name)}: …”</strong> and what you want.</p>`}
${rows ? `<ul class="list">${rows}</ul>` : ""}<details${rows && draft.seat?.id !== "" ? "" : " open"}><summary style="padding:.4rem 0">Add a seat</summary><p class="muted" style="font-size:.9rem">The chat that starts the round leads, so it needs no seat here. Neither does an app without agents, such as a website builder: add what is done there under “Add something done by hand”.</p>${form(null)}</details>
<details${draft.texts ? " open" : ""}><summary style="padding:.4rem 0">What every round knows</summary><p class="muted" style="font-size:.9rem">${filled.length ? `Saved: ${escape(filled.join(", "))}.` : "Nothing saved yet."} Every seat reads this, so leave out passwords and keys. It guides the agents but doesn't stop them: the three lists do.</p>
<form method="post" action="${at}/setup">${texts}<p><button>Save</button></p></form></details>
<p class="muted" style="font-size:.85rem;margin-bottom:0">Only you can change this, here. A session that goes on keeps what it started with.</p>`;
}

/** A saved seat's new worker key, shown once, with what to do with it. */
export function seatKeyCard(v: ProjectView, seatId: string, key: string, base: string): string {
  const s = v.setup.seats.find((x) => x.id === seatId);
  return `<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">Connect your computer to ${escape(s?.label ?? "the seat")}</h2>
<p>On the computer with the project, in the Ringkeeper Board folder, run <code>uv run board worker add</code>. It asks for these two, and for the folder the agent may work in${s?.folder ? ` (you call it “${escape(s.folder)}”)` : ""}:</p>
<p>Board address: <code>${escape(base)}</code></p><p style="overflow-wrap:anywhere">Worker key (shown only now): <code>${escape(key)}</code></p>
<p class="muted">Then start it with <code>uv run board worker run</code>. You do this once: the key runs this seat in every round of this project, and nothing else. It can't lead, approve or start a round.</p></div>`;
}

/** One project: its setup, its three lists, the runner, its approvals and every change. */
export function projectPage(v: ProjectView, error = "", top = "", draft: Draft = {}): Response {
  const at = `/projects/${v.project.id}`;
  const card = (list: Listed, note: string) => {
    const rows = v.actions.filter((a) => a.list === list).map((a) => `<li><strong>${escape(a.name)}</strong> <span class="muted">${escape(PLACE_WORDS[a.place])}</span>${a.command && a.command !== a.name ? `<div><code>${escape(a.command)}</code></div>` : ""}
${a.place === "agent" && list === "ask" ? `<div class="muted">The agent can't run it until you move it to "${LIST_WORDS.ahead}".</div>` : ""}<div class="muted" style="font-size:.85rem">Set by ${escape(a.changedBy)}, ${time(a.changedAt)}</div>
<div class="row" style="margin-top:.25rem">${listsFor(a.place).filter((l) => l !== list).map((l) => `<form method="post" action="${at}/action/${a.id}"><input type="hidden" name="list" value="${l}"><button class="secondary">Move to “${LIST_WORDS[l]}”</button></form>`).join("")}${a.place === "runner" ? "" : `<form method="post" action="${at}/action/${a.id}/remove" data-confirm="${escape(`Take "${a.name}" off the lists?`)}"><button class="secondary">Take out</button></form>`}</div></li>`).join("");
    return `<h3 style="font-size:1rem">${LIST_WORDS[list]}</h3><p class="muted">${note}</p>${rows ? `<ul class="list">${rows}</ul>` : `<p class="muted">Nothing here.</p>`}`;
  };
  const list = (xs: string[], none: string) => (xs.length ? `<ul class="list">${xs.join("")}</ul>` : `<p class="muted">${none}</p>`);
  // What is set once and rarely looked at stays folded, with one line on how it stands.
  const fold = (name: string, title: string, hint: string, inner: string, open = false) =>
    `<details class="card" id="${name}"${open || draft.open === name ? " open" : ""}><summary>${title} <span class="muted" style="font-weight:normal">${escape(hint)}</span></summary>${inner}</details>`;
  const count = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const open = v.approvals.filter((g) => g.state === "pending").length;
  return html(v.project.name, `<h1 style="font-size:1.4rem">${escape(v.project.name)}</h1>${v.client ? `<p class="muted">For ${escape(v.client)}</p>` : ""}${error ? `<p class="error">${escape(error)}</p>` : ""}${top}
<div id="live" data-src="${at}/live">${projectLive(v.now)}</div>
${!v.now.session && !v.cantStart ? `<div class="card"><p style="margin:0">To start a round, say in the chat that should lead it: <strong>“Start a round on ${escape(v.project.name)}: …”</strong> and what you want.</p></div>` : ""}
${fold("setup", "Setup", v.setup.seats.length ? count(v.setup.seats.length, "seat") : "nothing saved yet", setupCard(v, draft), !!v.cantStart || !!draft.seat || !!draft.texts)}
${fold("lists", "What agents may do", `${count(v.actions.filter((a) => a.list === "ask").length, "action")} waiting for your approval each time`, `${card("ahead", "The agent does these without asking, besides work on its own branch.")}
${card("ask", "Everything new starts here. Each approval is for one exact version and works once.")}
${card("never", "These can't be asked for or approved.")}
<h3 style="font-size:1rem">Add something done by hand</h3><p class="muted">For what a person or a chat does itself, such as publishing on a website. The board records your approval but can't stop a click there. Commands are typed on your computer, not here.</p>
<form method="post" action="${at}/add"><p class="row"><input name="name" placeholder="publish the site" maxlength="60" required><button>Add</button></p></form>`)}
${fold("runner", "The runner", v.runner, `<p>Now: ${escape(v.runner)}.</p><p class="muted">It runs the commands you approve, in your own account, where the agent can't reach it. Your computer has to be on.</p>
<div class="row"><form method="post" action="${at}/runner"${v.hasRunner ? ` data-confirm="Make a new runner key? The one it uses now stops working at once."` : ""}><button class="secondary">${v.hasRunner ? "New runner key" : "Set up the runner"}</button></form>${v.hasRunner ? `<form method="post" action="${at}/runner/remove" data-confirm="Turn the runner off? Its key stops working at once."><button class="secondary">Turn it off</button></form>` : ""}</div>`)}
${fold("sessions", "Sessions", count(v.sessions.length, "session"), list(v.sessions.map((s) => `<li><a href="/d/${escape(s.id)}">${escape(s.title)}</a> <span class="pill">${escape(s.status)}</span></li>`), "None yet."))}
${fold("approvals", "Approvals", open ? `${open} waiting for you` : count(v.approvals.length, "approval"), list(v.approvals.map((g) => g.state === "pending" ? `<li><span class="pill">Waiting for you</span> <a href="/d/${escape(g.debateId)}">${escape(g.action)}</a></li>` : actionRow(g, at, g.title, true)), "None yet."))}
${fold("changes", "Changes", "to the setup and the lists", list(v.changes.map((c) => `<li>${escape(c.what)} <span class="muted">· ${escape(c.by)}, ${time(c.at)}</span></li>`), "None yet."))}`, { signedIn: true, status: error ? 400 : 200 });
}

/** The part of the project page that says how things stand, for a phone first: what needs the user, what each seat does,
 * the last test, and Stop. It refreshes by itself. */
export function projectLive(p: ProjectNow): string {
  const at = `/projects/${p.project.id}`;
  const v = p.session && { ...p.session, back: at };
  const names = new Map(p.seats.map((s) => [s.key, s.name]));
  const name = (k: string) => names.get(k) || (DISPLAY as Record<string, string>)[k] || k;
  const list = (xs: string[]) => `<ul style="overflow-wrap:anywhere">${xs.map((x) => `<li>${escape(x)}</li>`).join("")}</ul>`;
  const asked = (v?.tasks ?? []).filter((t) => t.question);
  const needs: string[] = [];
  if (v) {
    const cards = pieces(v);
    const asks = new Set(asked.map((t) => t.n));
    needs.push(roundCard(v));
    needs.push(...asked.filter((t) => t.question!.passed !== null).map((t) => questionCard(v, t, name)));
    needs.push(...(v.actions ?? []).filter((g) => g.state === "pending").map((g) => {
      const from = cards.find((c) => c.approval && `turn:${c.approval.turnId}` === g.source);
      return actionCard(g, at, true, from?.approval?.result ?? "", from?.title);
    }));
    needs.push(...v.requests.map((g) => requestCard(g, at, true)));
    // A result other seats still check needs nobody yet; one that was flagged, or that the user checks, does.
    const mine = new Set(v.seats.filter((s) => s.kind === "person" && s.userId === v.viewerId).map((s) => s.key));
    needs.push(...cards.filter((c) => !asks.has(c.n) && !v.rounds?.asks && (c.status === "flagged" || (c.status === "in_review" && c.pendingChecks.some((k) => mine.has(k))))).map((c) => reviewCard(v, c, name, true)));
    const start = p.seats.filter((s) => s.ask);
    if (start.length) needs.push(`<div class="card" style="border-color:var(--accent)"><h2>${start.length === 1 ? "A seat needs a hand" : `${start.length} seats need a hand`}</h2><ul class="list" style="overflow-wrap:anywhere">${start.map((s) => `<li><strong>${escape(s.name)}</strong> <span class="muted">(${escape(s.who)})</span>: ${escape(s.words)}</li>`).join("")}</ul></div>`);
  }
  const waiting = needs.filter(Boolean);
  const paused = v?.debate.status === "paused";
  const top = !v ? "" : `<h2 id="needs-you">${waiting.length ? `Needs you (${waiting.length})` : paused ? "Everything is stopped" : "Nothing needs you right now"}</h2>${waiting.join("")}`;
  const link = (s: { id: string; title: string }, words = s.title) => `<a href="/d/${escape(s.id)}">${escape(words)}</a>`;
  const seats = p.seats.map((s) => `<li><div class="row"><strong>${escape(s.name)}</strong><span class="st ${s.state}">${STATE_WORDS[s.state]}</span></div><div class="muted" style="font-size:.9rem;overflow-wrap:anywhere">${escape(s.words)}</div></li>`).join("");
  const lead = asked.filter((t) => t.question!.passed === null);
  const others = p.others.length ? `<p>Also not finished: ${p.others.map((s) => `${link(s)} (${escape(s.status)})`).join(", ")}.</p>` : "";
  const now = !v ? `<div class="card"><h2>Now</h2><p style="margin-bottom:0">Nothing is going on.${p.last ? ` The last session: ${link(p.last)} <span class="pill">${escape(p.last.status)}</span>` : ""}</p></div>`
    : `<div class="card"><h2>${paused ? "Stopped" : "Now"}${v.rounds ? `: round ${v.rounds.now} of at most ${v.rounds.most}` : ""}</h2><p style="overflow-wrap:anywhere">${link({ id: v.debate.id, title: v.debate.title })}</p><ul class="list">${seats}</ul>
${lead.length ? `<details><summary style="padding:.4rem 0">${lead.length === 1 ? "1 question" : `${lead.length} questions`} the lead is looking at</summary>${lead.map((t) => questionCard(v, t, name)).join("")}</details>` : ""}${others}</div>`;
  const t = p.lastTest;
  const test = `<div class="card"><h2>Last test</h2>${!t ? `<p class="muted" style="margin-bottom:0">Nothing was tested yet. The lead tests the real product once a round's tasks are done.</p>`
    : `<p><strong>${t.failed.length ? `${t.failed.length} failed` : "Nothing failed"}</strong> <span class="muted">· round ${t.round}, ${time(t.at)}${v?.debate.id === t.id ? "" : `, in ${link(t)}`}</span></p>
${t.failed.length ? list(t.failed) : ""}${t.notTested.length ? `<p class="muted" style="margin-bottom:.25rem">Not tested:</p>${list(t.notTested)}` : ""}${t.tested ? `<details><summary style="padding:.4rem 0">What was tested</summary><div class="turn">${body(t.tested)}</div></details>` : ""}`}</div>`;
  const running = p.running.length ? `<p><strong>Still running on your computer:</strong> ${escape(p.running.join(", "))}. You approved it and it already started, so Stop doesn't end it.</p>` : "";
  const working = !!v && (!paused || p.others.some((s) => s.status !== STATUS_WORDS.paused));
  const stop = !v ? running && `<div class="card">${running}</div>` : `<div class="card">${running}${paused ? `<form method="post" action="${at}/go" style="margin:0"><input type="hidden" name="session" value="${escape(v.debate.id)}"><button style="width:100%;padding:.8rem">Resume all seats</button></form><p class="muted" style="font-size:.85rem;margin-bottom:0">Everything goes on where it stopped. To end the session for good, press Stop on ${link(v.debate, "its own page")}.</p>` : ""}
${working ? `<form method="post" action="${at}/stop" style="margin:0" data-confirm="Stop all seats? Runs on your computer end within about 15 seconds. The work stays in its folders, and you can go on later."><button class="stop" style="width:100%;padding:.8rem">Stop all seats</button></form><p class="muted" style="font-size:.85rem;margin-bottom:0">Runs on your computer end within about 15 seconds, and chats get no more work. The work stays, and you can go on later. A command you approved that already started still finishes.</p>` : ""}</div>`;
  return `${top}${now}${test}${stop}`;
}

/** The runner's new key, shown once, with what to do with it. */
export function runnerKeyCard(key: string, base: string): string {
  return `<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">The runner is ready to set up</h2>
<p>On your computer, in <strong>your own</strong> account (not the agent's), in the Ringkeeper Board folder, run <code>uv run board runner add</code>. It asks for these two, for the project's folder, and for the commands you may want to approve:</p>
<p>Board address: <code>${escape(base)}</code></p><p style="overflow-wrap:anywhere">Runner key (shown only now): <code>${escape(key)}</code></p>
<p class="muted">Then start it with <code>uv run board runner run</code>. The key works for this project only. It can't approve anything.</p></div>`;
}

/** The Owner puts a task session in a project. */
function projectForm(v: DebateView): string {
  const d = v.debate;
  if (d.mode !== "tasks" || (!v.project && v.role !== "Owner")) return "";
  const now = v.project ? `<p>${v.role === "Owner" ? `<a href="/projects/${v.project.id}">${escape(v.project.name)}</a>` : escape(v.project.name)}. <span class="muted">Its lists decide what goes ahead, what waits for approval and what never happens. Seats, jobs and switches change only on this page.</span></p>` : "";
  const pick = v.role !== "Owner" || ENDED.includes(d.status) ? "" : (v.projects ?? []).length
    ? `<form method="post" action="/d/${escape(d.id)}/project"><p class="row"><select name="project" aria-label="Project"><option value="0">No project</option>${v.projects!.map((p) => `<option value="${p.id}"${p.id === v.project?.id ? " selected" : ""}>${escape(p.name)}</option>`).join("")}</select><button class="secondary">Save</button></p></form>`
    : `<p class="muted">Not in a project. <a href="/projects">Make one</a> to set what an agent may do by itself and what waits for you.</p>`;
  const save = v.role === "Owner" && v.project && v.seats.length > 1
    ? `<form method="post" action="/d/${escape(d.id)}/save-setup" data-confirm="Copy this session's seats and jobs into the project's setup? Seats there with the same name are changed."><button class="secondary">Save these seats to the project's setup</button></form>` : "";
  return now || pick ? `<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Project</h2>${now}${d.settings.setup ? "" : pick}${save}</div>` : "";
}

/** The Owner adds a seat on the page. */
function addSeatForm(v: DebateView): string {
  const d = v.debate;
  if (d.mode !== "tasks" || v.role !== "Owner" || ENDED.includes(d.status)) return "";
  return `<details><summary>Add a seat</summary><form method="post" action="/d/${escape(d.id)}/add-seat"><p class="row"><input name="label" placeholder="Name, such as Reviewer" maxlength="60" required>
<select name="app" aria-label="Who holds it"><option value="claude">Claude</option><option value="gpt">ChatGPT</option><option value="grok">Grok</option><option value="person">Me, on this page</option></select></p>
<label>Job, in your words<textarea name="job" maxlength="2000"></textarea></label><p class="row" style="font-size:.9rem"><label><input type="checkbox" name="must_pass" value="1"> Must pass results</label><label><input type="checkbox" name="gives_out_work" value="1"> Gives out work</label></p><p><button>Add seat</button></p></form></details>`;
}

/** The key Ringkeeper Connect uses to ask this board before a write. The Owner's Settings page only. */
export function checkKeyCard(keyMade: number | null, newKey = ""): string {
  const key = newKey
    ? `<p><strong>Your new check key</strong> (shown only now; the old one stops working):</p><p><code>${escape(newKey)}</code></p><p class="muted">Put it in Ringkeeper Connect, with this board's address, where you turn on "Ask the board before every write".</p>`
    : `<p class="muted">${keyMade ? `A check key was made ${time(keyMade)}. Making a new one stops the old one.` : "No check key yet. Ringkeeper Connect needs one to ask this board before a write."}</p>`;
  return `<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Ringkeeper Connect's check key</h2>${key}<form method="post" action="/me/check-key"><button class="secondary">Make a new key</button></form></div>`;
}


/** The session's Files panel: the latest version of each file, its older versions, and a place to drop or paste a new one. */
export function filesPanel(id: string, files: SharedFile[], canAdd: boolean): string {
  const byName = new Map<string, SharedFile[]>();
  for (const f of files) {
    const k = f.name.toLowerCase();
    byName.set(k, [...(byName.get(k) ?? []), f]);
  }
  const cards = [...byName.values()].map((vs) => {
    const f = vs[0];
    const show = f.kind === "image" ? `<a href="/files/${f.id}"><img src="/files/${f.id}" alt="${escape(f.name)}" loading="lazy"></a>`
      : f.kind === "link" ? `<p><a href="${escape(f.url)}" rel="noreferrer noopener" target="_blank">Open the link</a></p>` : "";
    const older = vs.slice(1).map((o) => `<a href="/files/${o.id}">v${o.version}</a>`).join(" ");
    return `<div class="file">${show}<strong>${escape(f.name)}</strong> <span class="pill">v${f.version}</span>
<div class="muted" style="font-size:.85rem">${escape(typeWord(f.kind, f.mime))}${f.kind === "link" ? "" : `, ${escape(sizeText(f.size))}`} · ${escape(f.createdBy || "someone")} · ${time(f.createdAt)}${f.fromContext ? ` · from "${escape(f.fromContext)}"` : ""}</div>
${f.note ? `<div style="font-size:.9rem">${escape(f.note)}</div>` : ""}
<div class="row" style="font-size:.85rem">${f.kind === "link" ? "" : `<a href="/files/${f.id}?download=1">Download</a>`}${f.kind === "text" ? `<a href="/files/${f.id}">Open</a>` : ""}${older ? `<span class="muted">Older: ${older}</span>` : ""}</div></div>`;
  }).join("");
  const add = canAdd ? `<form method="post" action="/d/${escape(id)}/files" enctype="multipart/form-data"><div class="drop" id="drop">
<p class="muted" style="margin:0 0 .4rem">Drop a file here, paste an image, or pick one. Images up to the board's limit (5 MB unless changed), text files up to 1 MB. Every seat you can direct can read it.</p>
<p class="row" style="margin:0"><input type="file" name="file" required><input name="name" placeholder="Name (optional)" maxlength="120"><input name="note" placeholder="Note (optional)" maxlength="500"><button>Add file</button></p></div></form>` : "";
  return `<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Files</h2>${files.length ? `<div class="files">${cards}</div>` : `<p class="muted">No files yet. A chat shares one with share_file, or add one here.</p>`}${add}</div>`;
}

const SWITCH_LABELS: [keyof Pick<DebateView["seats"][number], "givesWork" | "mustPass" | "seesEveryVersion" | "runsHeadless">, string, string][] = [
  ["givesWork", "gives_out_work", "Gives out work"], ["mustPass", "must_pass", "Must pass results"],
  ["seesEveryVersion", "every_version", "Must see every version"], ["runsHeadless", "runs_on_its_own", "Runs on its own"],
];

/** Each seat with its job and switches; the Owner can change them, and undo a change another seat made. */
/** Give a Claude seat of a task session to the worker program, or take it back. */
function workerForms(d: DebateView["debate"], s: DebateView["seats"][number]): string {
  if (d.mode !== "tasks" || s.app !== "claude" || s.key === d.origin || s.kind === "person" || s.kind === "headless") return "";
  const at = `/d/${escape(d.id)}/seat/${escape(s.key)}/worker`;
  if (s.savedSeat) {
    return `<form method="post" action="${at}/remove" data-confirm="${escape(`Take ${s.label} back from the worker for this session? The seat then waits for a chat.`)}" style="margin:.25rem 0"><button class="secondary">Take it back from the worker</button></form><p class="muted" style="font-size:.9rem">Its worker key is on the <a href="/projects/${d.projectId}">project page</a>.</p>`;
  }
  if (s.kind === "worker") {
    return `<div class="row"><form method="post" action="${at}" data-confirm="${escape(`Make a new worker key for ${s.label}? The one it uses now stops working at once.`)}"><button class="secondary">New worker key</button></form>
<form method="post" action="${at}/remove" data-confirm="${escape(`Take ${s.label} back from the worker? Its key stops working at once, and the seat waits for a chat.`)}"><button class="secondary">Take it back from the worker</button></form></div>`;
  }
  const ask = s.joinedAt != null ? ` data-confirm="${escape(`Give ${s.label} to the worker? The chat that holds it now loses the seat.`)}"` : "";
  return `<form method="post" action="${at}"${ask} style="margin:.25rem 0"><button class="secondary">Run it with the worker on my computer</button></form>`;
}

/** The new key, shown once, with what to do with it. */
export function workerKeyCard(v: DebateView, seat: string, key: string, base: string): string {
  const label = v.seats.find((s) => s.key === seat)?.label ?? seat;
  return `<div class="card" style="border-color:var(--accent)"><h2 style="font-size:1.1rem;margin-top:0">${escape(label)} is ready for the worker</h2>
<p>On the computer with the project, in the Ringkeeper Board folder, run <code>uv run board worker add</code>. It asks for these two, and for the folder the agent may work in:</p>
<p>Board address: <code>${escape(base)}</code></p><p>Worker key (shown only now): <code>${escape(key)}</code></p>
<p class="muted">Then start it with <code>uv run board worker run</code>. The key runs this one seat of this one session and nothing else: it can't lead, approve or read other sessions.</p></div>`;
}

const DIRECT_CHOICES: [string, string][] = [
  ["everyone", "Everyone in the session (me, and this client's Commenters and Approvers)"], ["approvers", "Me and Approvers"], ["owner", "Only me"], ["custom", "People I pick:"],
];

/** The Owner chooses who can direct a seat. */
function directForm(v: DebateView, s: DebateView["seats"][number]): string {
  const picks = v.team.map((m) => `<label style="display:block;margin-left:1.5rem"><input type="checkbox" name="person" value="${m.userId}"${s.direct.mode === "custom" && s.direct.people.includes(m.userId) ? " checked" : ""}> ${escape(m.name)} <span class="muted">(${escape(m.role)})</span></label>`).join("")
    || `<div class="muted" style="margin-left:1.5rem">No Commenters or Approvers on this client's team yet.</div>`;
  return `<form method="post" action="/d/${escape(v.debate.id)}/seat/${escape(s.key)}/direct"><fieldset style="border:1px solid var(--line);border-radius:8px;margin:.5rem 0;min-width:0"><legend>Who can direct this seat</legend>
${DIRECT_CHOICES.map(([mode, words]) => `<label style="display:block"><input type="radio" name="mode" value="${mode}"${s.direct.mode === mode ? " checked" : ""}${mode === "custom" && !v.team.length ? " disabled" : ""}> ${words}</label>`).join("")}${picks}
<p class="muted" style="font-size:.85rem">Messages from anyone else stay on this page until you press Send it on. You can always direct every seat. Directing never approves anything.</p><p><button>Save who can direct it</button></p></fieldset></form>`;
}

export function seatsPanel(v: DebateView): string {
  const d = v.debate;
  const owner = v.role === "Owner";
  const ended = ENDED.includes(d.status);
  const rows = v.seats.map((s) => {
    const kind = s.kind === "person" ? "person on the board page" : s.kind === "headless" ? "runs on its own" : s.kind === "code" ? "Claude Code" : s.kind === "worker" ? "Claude Code, run by the worker on your computer" : `${isApp(s.app) ? DISPLAY[s.app] : "Claude"} chat`;
    const role = s.key === d.origin ? (d.mode === "tasks" ? "lead" : "opened it") : s.key === d.partner ? (d.mode === "tasks" ? "does the work" : "other side") : v.tasks?.some((t) => t.seat === s.key) ? "does the work" : "";
    const on = SWITCH_LABELS.filter(([k]) => s[k]).map(([, , label]) => label).join(", ");
    const view = `<strong>${escape(s.label)}</strong> <span class="muted">(${escape(kind)}${role ? `, ${role}` : ""})</span>
<div>${s.job ? `Job: “${escape(s.job)}”` : `<span class="muted">No job set.</span>`}${s.jobBy ? ` <span class="muted">· set by ${escape(s.jobBy)}${s.jobAt ? `, ${time(s.jobAt)}` : ""}</span>` : ""}</div>
${on ? `<div class="muted" style="font-size:.9rem">${escape(on)}</div>` : ""}${v.directWords[s.key] ? `<div class="muted" style="font-size:.9rem">Who can direct this seat: ${escape(v.directWords[s.key])}</div>` : ""}${s.kind === "worker" ? `<div style="font-size:.9rem">${escape(`Now: ${v.workers?.[s.key] ?? ""}`)}.</div>` : ""}`;
    if (!owner || ended) return `<li>${view}</li>`;
    const boxes = SWITCH_LABELS.map(([k, name, label]) => {
      const off = name === "runs_on_its_own" && !v.headless;
      return `<label style="margin-right:.75rem"><input type="checkbox" name="${name}" value="1"${s[k] ? " checked" : ""}${off ? ` disabled title="Runs on its own needs the Docker board"` : ""}> ${label}</label>`;
    }).join("");
    const undo = s.jobUndo != null ? `<form method="post" action="/d/${escape(d.id)}/seat/${escape(s.key)}/undo" style="margin:.25rem 0"><button class="secondary">Undo the last change</button></form>` : "";
    const free = v.project && s.key !== d.origin && s.joinedAt != null && ["chat", "code", "agent"].includes(s.kind)
      ? `<form method="post" action="/d/${escape(d.id)}/seat/${escape(s.key)}/free" data-confirm="${escape(`Let another chat take ${s.label}? The chat that holds it now loses the seat.`)}" style="margin:.25rem 0"><button class="secondary">Let another chat take it</button></form>` : "";
    return `<li>${view}<details><summary>Change</summary><form method="post" action="/d/${escape(d.id)}/seat/${escape(s.key)}">
<label>Job, in your words<textarea name="job" maxlength="2000">${escape(s.job)}</textarea></label><p class="row" style="font-size:.9rem">${boxes}</p>
${v.headless ? "" : `<p class="muted" style="font-size:.85rem">Runs on its own needs the Docker board, which runs Claude and ChatGPT in the background. This board only works while your chats are open.</p>`}
<p><button>Save</button></p></form>${s.kind === "person" ? "" : directForm(v, s)}${undo}${free}${workerForms(d, s)}</details></li>`;
  }).join("");
  return `<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Seats</h2><ul class="list">${rows}</ul>${addSeatForm(v)}
<p class="muted" style="font-size:.85rem;margin-bottom:0">${v.project ? "This session is in a project, so seats, jobs and switches change only here." : `Tell a chat its job in your words ("your job here is to fact-check every claim"), or ask the lead to bring in another seat.`} A job never approves anything or changes access.</p></div>`;
}

export function debatePage(v: DebateView, error = "", top = ""): Response {
  const d = v.debate;
  const b = d.brief;
  const list = (xs: string[]) => (xs.length ? `<ul>${xs.map((x) => `<li>${escape(x)}</li>`).join("")}</ul>` : "<p>none</p>");
  const ended = ENDED.includes(d.status);
  const docs = v.documents.length
    ? `<details><summary>Documents (${v.documents.length})</summary>${v.documents.map((x) => `<h3 style="font-size:1rem">${escape(x.name)}</h3><div class="turn">${escape(x.content)}</div>`).join("")}</details>`
    : "";
  const form = CAN.comment.includes(v.role)
    ? `<form method="post" action="/d/${escape(d.id)}/comment"><label>Add a comment for the next turn<textarea name="text" maxlength="4000" required></textarea></label>
<p class="muted" style="margin:.25rem 0">${escape(COMMENT_HINT)}</p><p class="row"><button>Add comment</button></p></form>`
    : `<p class="muted" style="margin:0">You are a ${escape(v.role)} here: you can read this session.</p>`;
  const controls = ended ? "" : `<div class="card">${form}
${CAN.control.includes(v.role) ? buttons(d) : ""}</div>`;
  return html(d.title, `<h1 style="font-size:1.4rem">${escape(d.title)}</h1>
${error ? `<p class="error">${escape(error)}</p>` : ""}${top}
<div id="live" data-src="/d/${escape(d.id)}/live">${thread(v)}</div>
${controls}
${roundsPanel(v)}
${projectForm(v)}
${seatsPanel(v)}
${filesPanel(d.id, v.files ?? [], CAN.comment.includes(v.role))}
<div class="card"><details><summary>Brief</summary><h3 style="font-size:1rem">Summary</h3><div class="turn">${escape(b.summary)}</div>
<h3 style="font-size:1rem">Goal</h3><div class="turn">${escape(b.goal)}</div><h3 style="font-size:1rem">Decisions so far</h3>${list(b.decisions_so_far)}
<h3 style="font-size:1rem">Open questions</h3>${list(b.open_questions)}<h3 style="font-size:1rem">Constraints</h3>${list(b.constraints)}
${d.focus ? `<h3 style="font-size:1rem">Focus</h3><div class="turn">${escape(d.focus)}</div>` : ""}</details>${docs}</div>
${ended && v.role === "Owner" ? `<form method="post" action="/d/${escape(d.id)}/delete" data-confirm="${escape(`Delete "${d.title}" for good, with its files? Approvals stay on record.`)}"><p><button class="secondary">Delete this session</button> <span class="muted">Deletes its turns, comments, documents and files. Approvals stay on record.</span></p></form>` : ""}`, { signedIn: true, owner: v.role === "Owner" });
}

const ROLE_HELP: Record<string, string> = {
  Viewer: "reads the sessions", Commenter: "reads and comments",
  Approver: "reads, comments, and approves or revokes this client's writes and task steps",
};

function linkBox(label: string, url: string, note: string): string {
  return `<div class="card" style="border-color:var(--accent)"><strong>${escape(label)}</strong><p><input readonly value="${escape(url)}" style="width:100%"></p><p class="muted">${escape(note)}</p></div>`;
}

const flash = (error: string, notice: string) => `${error ? `<p class="error">${escape(error)}</p>` : ""}${notice ? `<p class="pill">${escape(notice)}</p>` : ""}`;

export function teamHome(clients: { id: number; name: string; people: number }[], me: { name: string; email: string }, error = "", notice = "", status = 200): Response {
  const rows = clients.map((c) => `<li><a href="/team/${c.id}">${escape(c.name)}</a> <span class="muted">· ${c.people} teammate(s)</span></li>`).join("") || `<li class="muted">No clients yet.</li>`;
  return html("Team", `<h1 style="font-size:1.4rem">Team</h1>${flash(error, notice)}
<p class="muted">Bring teammates into one client's sessions. They sign in with a one-time link, see only the clients you invite them to, and use this web page only (the chat tools stay yours). Viewer reads; Commenter also comments; Approver also approves and revokes that client's writes and task steps. A comment is never an approval.</p>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Clients</h2><ul>${rows}</ul>
<form method="post" action="/team/clients" class="row"><input name="name" placeholder="Client name" required maxlength="120"><button class="secondary">Add a client</button></form>
<p class="muted">A session belongs to a client when the chat opened it with that client's name.</p></div>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">You</h2><form method="post" action="/me"><input type="hidden" name="owner" value="1">
<p class="row"><label>Your name, shown on your comments and approvals<br><input name="name" value="${escape(me.name)}" maxlength="80"></label>
<label>Your email, for team emails (optional)<br><input type="email" name="email" value="${escape(me.email)}"></label></p><p><button class="secondary">Save</button></p></form></div>`, { signedIn: true, status });
}

export function teamPage(v: { client: { id: number; name: string; connectId: string }; members: { userId: number; name: string; email: string; role: string }[]; invites: { email: string; role: string; expiresAt: number }[] },
  links: [string, string, string][] = [], error = "", notice = "", emailOn = false, status = 200): Response {
  const c = v.client;
  const select = (current: string) => ROLES.map((r) => `<option value="${r}"${r === current ? " selected" : ""}>${r}</option>`).join("");
  const people = v.members.map((m) => `<li><strong>${escape(m.name || m.email)}</strong> <span class="muted">${escape(m.email)} · ${escape(m.role)}</span>
<form method="post" action="/team/${c.id}/people/${m.userId}" class="row" style="margin:.25rem 0"><select name="role">${select(m.role)}</select>
<button class="secondary" name="do" value="role">Change role</button><button class="secondary" name="do" value="signin">Sign-in link</button>
<button class="secondary" name="do" value="remove" data-confirm="${escape(`Remove ${m.name || m.email}? They are signed out at once, and approvals they gave for this client stop working.`)}">Remove</button></form></li>`).join("") || `<li class="muted">Nobody yet.</li>`;
  const waiting = v.invites.map((i) => `<li>${escape(i.email)} · ${escape(i.role)} <span class="muted">· invited, link valid until ${time(i.expiresAt)}</span></li>`).join("");
  const connect = c.connectId ? `<p class="muted">Ringkeeper Connect calls this client <code>${escape(c.connectId)}</code>. That only labels it: access comes from this team list alone.</p>` : "";
  const how = emailOn ? "The board emails the link (on the free plan, only to addresses verified in Email Routing), and shows it here too." : "This board has no email set up, so copy the link and send it yourself.";
  return html(`Team: ${c.name}`, `<h1 style="font-size:1.4rem">Team: ${escape(c.name)}</h1>${flash(error, notice)}${links.map((x) => linkBox(...x)).join("")}
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">People</h2><ul>${people}</ul>${waiting ? `<p class="muted">Invited, not joined yet:</p><ul>${waiting}</ul>` : ""}${connect}
<p class="muted">Remove signs the person out at once, and approvals they gave for this client stop working.</p></div>
<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Invite someone</h2><form method="post" action="/team/${c.id}/invite"><p class="row">
<input name="name" placeholder="Name" required maxlength="80"><input type="email" name="email" placeholder="Email" required><select name="role">${select("Commenter")}</select><button>Invite</button></p></form>
<p class="muted">The invite link works once, for 7 days. ${how} Viewer ${ROLE_HELP.Viewer}; Commenter ${ROLE_HELP.Commenter}; Approver ${ROLE_HELP.Approver}.</p></div>
<div class="card"><form method="post" action="/team/${c.id}/rename" class="row"><input name="name" value="${escape(c.name)}" maxlength="120"><button class="secondary">Rename the client</button></form></div>`, { signedIn: true, status });
}

export type AgentsView = {
  keys: { id: number; name: string; side: string; createdAt: number; lastUsedAt: number | null }[];
  webhook: { on: boolean; host: string; problem: string };
  last: { subject: string; queuedAt: number; sentAt: number | null; error: string } | null;
};
const SIDES: Record<string, string> = { claude: "Claude", gpt: "ChatGPT" };

/** Keys for always-on agents (OpenClaw and other MCP clients that can't open the chat apps' sign-in page), and how
 * the done webhook stands. The Owner's Settings page only. */
export function agentsCard(v: AgentsView, base: string, newKey = "", newSide = "", error = ""): string {
  let shown = "";
  if (newKey) {
    const snippet = `{\n  "mcp": {\n    "servers": {\n      "ringkeeper-board": {\n        "url": "${base}/agent/mcp",\n        "transport": "streamable-http",\n` +
      `        "headers": { "Authorization": "Bearer ${newKey}" },\n        "requestTimeoutMs": 120000\n      }\n    }\n  }\n}`;
    shown = `<p><strong>The new key</strong> (shown only now; copy it before you leave this page):</p><p><code>${escape(newKey)}</code></p>` +
      `<p>It plays the <strong>${escape(SIDES[newSide] ?? newSide)}</strong> side. Give your agent this address and the key:</p><p><code>${escape(base)}/agent/mcp</code></p>` +
      `<details><summary>For OpenClaw: add this to <code>openclaw.json</code></summary><pre style="white-space:pre-wrap">${escape(snippet)}</pre></details>`;
  }
  const rows = v.keys.map((k) => `<li>${escape(k.name)} <span class="muted">(${escape(SIDES[k.side] ?? k.side)} side, made ${time(k.createdAt)}${k.lastUsedAt ? `, last used ${time(k.lastUsedAt)}` : ", not used yet"})</span> ` +
    `<form method="post" action="/me/agent-keys/${k.id}/revoke" style="display:inline"><button class="secondary">Revoke</button></form></li>`).join("");
  const w = v.webhook;
  const last = v.last;
  const lastLine = !last ? "Nothing sent yet." : last.sentAt != null && !last.error ? `Last one, for "${escape(last.subject)}", went out ${time(last.sentAt)}.`
    : last.sentAt != null ? `Last one, for "${escape(last.subject)}", wasn't sent: ${escape(last.error)}`
    : last.error ? `Last one, for "${escape(last.subject)}", is being tried again: ${escape(last.error)}` : `Last one, for "${escape(last.subject)}", is waiting to go out.`;
  const hook = !w.on
    ? `<p class="muted">The done webhook is off. To have your agent tell you when a debate is done, add the secrets BOARD_WEBHOOK_URL (an https:// address), BOARD_WEBHOOK_TOKEN and, if your agent needs them, BOARD_WEBHOOK_FIELDS in Cloudflare: Workers &amp; Pages › your board › Settings › Variables and Secrets.</p>`
    : w.problem ? `<p class="error">${escape(w.problem)}</p>`
    : `<p>The done webhook goes to <strong>${escape(w.host)}</strong> when a debate or task session is done. It carries the title, status, id and link, never the conclusion. ${lastLine}</p>`;
  return `<div class="card"><h2 style="font-size:1.1rem;margin-top:0">Agent keys</h2>
<p class="muted">For an always-on agent, such as OpenClaw, that takes part in debates without a chat window. Each key plays one side and can do what your Claude and ChatGPT chats can do on this board, so keep it private. Revoke a key you no longer use.</p>
${error ? `<p class="error">${escape(error)}</p>` : ""}${shown}${rows ? `<ul>${rows}</ul>` : `<p class="muted">No agent keys yet.</p>`}
<form method="post" action="/me/agent-keys" class="row"><input name="name" placeholder="Name, e.g. OpenClaw" maxlength="60" required>
<select name="side"><option value="claude">Claude side</option><option value="gpt">ChatGPT side</option></select>
<button>Make a key</button></form>
<h3 style="font-size:1rem">When a debate is done</h3>${hook}</div>`;
}

export function settingsPage(me: { email: string; notify: string }, owner: boolean, notice = "", keys = "", status = 200): Response {
  const opts: [string, string][] = [["all", "Everything: mentions, approvals waiting (Approvers), sessions done"], ["mentions", "Only when someone @mentions me"], ["none", "No email"]];
  return html("Settings", `<h1 style="font-size:1.4rem">Settings</h1>${flash("", notice)}<div class="card"><form method="post" action="/me">
<p><strong>Email from the board</strong>${me.email ? "" : ` <span class="muted">(${owner ? "add your email on the Team page first" : "no email on file"})</span>`}</p>
${opts.map(([k, label]) => `<p style="margin:.25rem 0"><label><input type="radio" name="notify" value="${k}"${(me.notify || "all") === k ? " checked" : ""}> ${escape(label)}</label></p>`).join("")}
<p class="muted">Emails only say what happened and link here. They never quote a comment or a session.</p><p><button>Save</button></p></form></div>${keys}`,
    { signedIn: true, owner, status });
}

export type { Role };
