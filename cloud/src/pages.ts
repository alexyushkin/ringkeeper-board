// The board page's routes, after the checks every request gets (index.ts). They take the board as a plain object,
// so the same code runs against the Durable Object on Cloudflare and against BoardCore in the tests.
//
// One access check decides every page: the Owner (the board password) sees everything; a teammate (a one-time link)
// sees only the clients they were invited to. Anything else is "not found" (404), never "forbidden". A role that can
// see a page but not do something gets 403.
import { inviteEmail, signInEmail } from "./team";
import type { PageResult } from "./result";
import {
  agentsCard, approvalsPage, checkKeyCard, contextsPage, debatePage, html, linkPage, listPage, messagePage, publishSettingCard, settingsPage, signInPage, teamHome, teamPage, workerKeyCard,
  projectLive, projectPage, projectsPage, runnerKeyCard, seatKeyCard, teammateList, thread,
} from "./web";
import type { Draft } from "./web";
import { COOKIE, clearCookie, cookieValue, formOf, makeSession, makeTeammateSession, safeNext, samePassword, sessionUser, setCookie } from "./session";

type Maybe<T> = T | Promise<T>;
/** The board methods the pages use (the Durable Object stub has them all). */
export type BoardApi = {
  [K in "signInLocked" | "wrongPassword" | "rightPassword" | "sessionOk" | "isTeammate" | "myClients" | "listView" | "topic" | "sendTest"
    | "contextsView" | "deleteContextAs" | "grantsViewAs" | "leadPublishesAs" | "newSessionsPublish" | "setNewSessionsPublish" | "newCheckKey" | "checkKeyMade" | "decideWriteAs" | "revokeAs" | "debateView" | "comment"
    | "control" | "answerAs" | "setRoundsAs" | "decideRoundAs" | "decideSteps" | "person" | "clients" | "teamView" | "addClient" | "renameClient" | "invite" | "setRole" | "remove"
    | "signInFor" | "signInLink" | "linkInfo" | "useLink" | "updatePerson" | "email" | "fileForPage" | "shareFileFromForm" | "deleteDebateAs" | "setSeatAs" | "setDirectAs" | "sendOnAs" | "undoJobAs" | "acceptAnywayAs" | "makeWorkerKeyAs" | "removeWorkerAs" | "freeSeatAs" | "sendBackAs" | "checkAs"
    | "agentsView" | "makeAgentKey" | "projectsAs" | "addProjectAs" | "projectViewAs" | "projectNowAs" | "stopAllAs" | "goOnAs" | "setListAs" | "addHandAs" | "removeActionAs" | "setProjectAs" | "addSeatAs"
    | "saveTextsAs" | "saveSeatAs" | "dropSeatAs" | "makeSeatKeyAs" | "removeSeatKeyAs" | "saveFromSessionAs" | "makeRunnerKeyAs" | "removeRunnerAs" | "revokeAgentKey"]: (...args: any[]) => Maybe<any>; // eslint-disable-line @typescript-eslint/no-explicit-any
};

const redirect = (to: string, headers = new Headers()) => {
  headers.set("Location", to);
  return new Response(null, { status: 303, headers });
};
const notFound = (owner: boolean) => html("Not found", `<p>There is no such page. <a href="/">Back to the board</a>.</p>`, { signedIn: true, status: 404, owner });
const OWNER = 1;

/** A refused page action, as the right page: not found (404), refused for this role (403), or can't be done (400). */
function failed(r: Extract<PageResult<unknown>, { ok: false }>, owner: boolean, back: string): Response {
  if (r.kind === "not_found") return notFound(owner);
  return html("Can't do that", `<p class="error">${r.message.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`)}</p><p><a href="${back}">Back</a></p>`,
    { signedIn: true, status: r.kind === "refused" ? 403 : 400, owner });
}

export async function boardPages(request: Request, b: BoardApi, password: string, url: URL, emailOn: boolean, now: () => number = Date.now): Promise<Response> {
  const path = url.pathname;
  const base = url.origin;

  if (path === "/signin" && request.method === "POST") {
    if (await b.signInLocked()) return signInPage("Too many wrong passwords. Wait 15 minutes, then try again.", 429);
    const form = await formOf(request);
    const next = safeNext(form.get("next")) ?? "/";
    if (!(await samePassword(String(form.get("password") ?? ""), password))) {
      await b.wrongPassword();
      return signInPage("That password is wrong. Try again.", 400, next);
    }
    await b.rightPassword();
    return redirect(next, new Headers({ "Set-Cookie": setCookie(await makeSession(password, now())) }));
  }
  if (path === "/signout") return redirect("/", new Headers({ "Set-Cookie": clearCookie() }));
  if (path === "/signin/link" && request.method === "POST") {
    const email = String((await formOf(request)).get("email") ?? "");
    if (!emailOn) return messagePage("Sign in", "This board can't send email. Ask the Owner for a sign-in link.");
    const found = await b.signInLink(email);
    if (found) {
      const m = signInEmail(found.person.name);
      await b.email(found.person.email, m.subject, m.body, `${base}/signin/${found.token}`);
    }
    return messagePage("Sign in", "If that email is on a client's team, a sign-in link is on its way. It works once, for 15 minutes.");
  }
  const link = path.match(/^\/(join|signin)\/([0-9a-f]{64})$/);
  if (link) {
    const kind = link[1] === "join" ? "invite" : "sign_in";
    const info = await b.linkInfo(link[2]);
    if (!info || info.kind !== kind) return messagePage("Sign in", "This link isn't valid. Ask the Owner for a new one.", 404, true);
    if (request.method !== "POST") {
      if (info.used || info.expired) {
        return messagePage("Sign in", `${info.used ? "This link was already used." : "This link has expired."} Ask the Owner for a new one, or get a sign-in link on the sign-in page.`, 410, true);
      }
      return linkPage(info, path);
    }
    const r: PageResult<number> = await b.useLink(link[2], kind);
    if (!r.ok) return messagePage("Sign in", r.message, 410, true);
    return redirect("/", new Headers({ "Set-Cookie": setCookie(await makeTeammateSession(password, r.value, now())) }));
  }

  const who = await sessionUser(cookieValue(request, COOKIE), password, now());
  if (!who || !(await b.sessionOk(who.userId, who.issuedAt))) {
    // A phone message links straight to a debate: sign in right there, then open that page.
    const next = request.method === "GET" ? safeNext(path) : null;
    return next ? signInPage("", 200, next) : redirect("/");
  }
  const uid = who.userId;
  const owner = uid === OWNER;
  const done = url.searchParams.get("done");
  const notice = done === "test" ? "Test message sent. If your phone didn't get it, check the topic in the ntfy app." : done === "deleted" ? "Deleted." : "";

  if (path === "/" && request.method === "GET") {
    if (!owner) return teammateList(await b.listView(uid), await b.myClients(uid));
    return listPage(base, await b.listView(uid), await b.topic(), notice);
  }
  if (path === "/notify-test" && request.method === "POST") {
    if (!owner) return notFound(owner);
    await b.sendTest(base);
    return redirect("/?done=test");
  }
  /** The project page with an error on it, when that is where the button was pressed. Only the Owner has these pages. */
  const onProject = async (back: string | null, error: string): Promise<Response | null> => {
    const at = owner ? /^\/projects\/(\d{1,12})$/.exec(back ?? "") : null;
    const r: PageResult<never> | null = at ? await b.projectViewAs(OWNER, Number(at[1])) : null;
    return r?.ok ? projectPage(r.value, error) : null;
  };
  /** Where a session's button goes back to: the session, or the project page it was pressed on. */
  const backFrom = (form: FormData, id: string) => {
    const at = safeNext(form.get("back"));
    return owner && at?.startsWith("/projects/") ? at : `/d/${id}`;
  };

  if (path === "/contexts" && request.method === "GET") return contextsPage(await b.contextsView(uid), notice, owner);
  const del = path.match(/^\/contexts\/(\d+)\/delete$/);
  if (del && request.method === "POST") {
    const r: PageResult<boolean> = await b.deleteContextAs(uid, Number(del[1]));
    return r.ok ? redirect("/contexts?done=deleted") : failed(r, owner, "/contexts");
  }

  if (path === "/approvals" && request.method === "GET") return approvalsPage(await b.grantsViewAs(uid), notice);
  const g = path.match(/^\/grants\/(\d+)\/(approve|decline|revoke)$/);
  if (g && request.method === "POST") {
    const form = await formOf(request);
    const back = safeNext(form.get("back")) ?? "/approvals";
    const backTo = /^\/d\/(d[0-9a-f]{8})$/.exec(back);
    const r: PageResult = g[2] === "revoke"
      ? await b.revokeAs(uid, Number(g[1]), base)
      : await b.decideWriteAs(uid, Number(g[1]), g[2] === "approve", String(form.get("scope") ?? "once"), String(form.get("note") ?? ""), base);
    if (!r.ok && r.kind === "invalid" && backTo) {
      const view = await b.debateView(backTo[1], uid);
      if (view) return debatePage(view, r.message);
    }
    const project = !r.ok && r.kind === "invalid" ? await onProject(back, r.message) : null;
    if (project) return project;
    if (!r.ok && r.kind === "invalid") return approvalsPage(await b.grantsViewAs(uid), "", r.message);
    return r.ok ? redirect(back) : failed(r, owner, back);
  }

  if (path === "/projects" || path.startsWith("/projects/")) {
    if (!owner) return notFound(owner);
    return projectRoutes(request, b, path, base, url.searchParams.get("open") ?? "");
  }

  // The check key and the agent keys: the Owner's only (a teammate's access is per client).
  const settings = async (notice = "", newKey = "", newSide = "", error = "", checkKey = "") => settingsPage((await b.person(uid)) ?? { email: "", notify: "all" }, owner, notice,
    owner ? checkKeyCard(await b.checkKeyMade(), checkKey) + publishSettingCard(await b.newSessionsPublish()) + agentsCard(await b.agentsView(), base, newKey, newSide, error) : "", error ? 400 : 200);
  if (path === "/me/check-key" && request.method === "POST") {
    if (!owner) return notFound(owner);
    return settings("", "", "", "", await b.newCheckKey());
  }
  if (path === "/me/publishing" && request.method === "POST") {
    const r: PageResult = await b.setNewSessionsPublish(uid, (await formOf(request)).get("who") === "lead");
    return r.ok ? settings("Saved. Sessions that already started stay as they are.") : notFound(owner);
  }
  if (path === "/me/agent-keys" && request.method === "POST") {
    if (!owner) return notFound(owner);
    const form = await formOf(request);
    const side = String(form.get("side") ?? "");
    const r: PageResult<string> = await b.makeAgentKey(String(form.get("name") ?? ""), side);
    return r.ok ? settings("", r.value, side) : settings("", "", "", r.message);
  }
  const revoke = path.match(/^\/me\/agent-keys\/(\d+)\/revoke$/);
  if (revoke && request.method === "POST") {
    if (!owner || !(await b.revokeAgentKey(Number(revoke[1])))) return notFound(owner);
    return redirect("/me");
  }

  if (path === "/me") {
    if (request.method === "POST") {
      const form = await formOf(request);
      const change: { name?: string; email?: string | null; notify?: string } = {};
      if (form.get("notify")) change.notify = String(form.get("notify"));
      if (owner && form.get("owner")) {
        change.name = String(form.get("name") ?? "");
        change.email = String(form.get("email") ?? "").trim() || null;
      }
      const r: PageResult = await b.updatePerson(uid, change);
      if (owner && form.get("owner")) return teamHome(await b.clients(), (await b.person(uid)) ?? { name: "", email: "" }, r.ok ? "" : r.message, r.ok ? "Saved." : "", r.ok ? 200 : 400);
      return settings(r.ok ? "Saved." : r.message);
    }
    return settings();
  }

  if (path === "/team" || path.startsWith("/team/")) {
    if (!owner) return notFound(owner);
    return teamRoutes(request, b, path, base, emailOn);
  }

  const fm = path.match(/^\/files\/(\d+)$/);
  if (fm && request.method === "GET") {
    const r: PageResult<{ file: { name: string; mime: string; kind: string; url: string }; bytes: Uint8Array }> = await b.fileForPage(uid, Number(fm[1]));
    if (!r.ok) return notFound(owner);
    const { file, bytes } = r.value;
    if (file.kind === "link") return redirect(file.url);
    const download = url.searchParams.get("download") === "1";
    const type = file.kind === "text" ? "text/plain; charset=utf-8" : file.mime;
    const headers = new Headers({
      "Content-Type": type, "Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff",
      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox",
      "Content-Disposition": `${download ? "attachment" : "inline"}; filename="${file.name.replace(/[^\w.\- ]/g, "_")}"`,
    });
    return new Response(bytes, { headers });
  }
  const sm = path.match(/^\/d\/(d[0-9a-f]{8})\/(?:seat\/([a-z0-9]{1,12})(\/undo|\/worker|\/worker\/remove|\/direct|\/free)?|(accept-anyway|send-back|check))$/);
  if (sm && request.method === "POST") {
    const [, id, key, what, act] = sm;
    const form = await formOf(request);
    const on = (n: string) => form.get(n) === "1";
    let r: PageResult;
    // The version the page showed when the button was pressed ("" from an old page: the board asks for a fresh look).
    const rev = String(form.get("revision") ?? "");
    if (what === "/worker") {
      const made: PageResult<string> = await b.makeWorkerKeyAs(uid, id, key, base);
      const view = made.ok ? await b.debateView(id, uid) : null;
      if (made.ok && view) return debatePage(view, "", workerKeyCard(view, key, made.value, base));
      r = made as PageResult;
    } else if (what === "/direct") r = await b.setDirectAs(uid, id, key, String(form.get("mode") ?? ""), form.getAll("person").map(Number), base);
    else if (what === "/worker/remove") r = await b.removeWorkerAs(uid, id, key, base);
    else if (what === "/free") r = await b.freeSeatAs(uid, id, key, base);
    else if (what) r = await b.undoJobAs(uid, id, key, base);
    else if (key) r = await b.setSeatAs(uid, id, key, String(form.get("job") ?? ""), { givesWork: on("gives_out_work"), mustPass: on("must_pass"), seesEveryVersion: on("every_version"), runsOnItsOwn: on("runs_on_its_own") }, base);
    else if (act === "accept-anyway") r = await b.acceptAnywayAs(uid, id, String(form.get("note") ?? ""), base, rev);
    else if (act === "send-back") r = await b.sendBackAs(uid, id, String(form.get("note") ?? ""), base, rev);
    else r = await b.checkAs(uid, id, String(form.get("verdict") ?? ""), String(form.get("notes") ?? ""), String(form.get("changes") ?? ""), base, rev);
    if (!r.ok) {
      if (r.kind !== "invalid") return failed(r, owner, backFrom(form, id));
      const project = await onProject(backFrom(form, id), r.message);
      if (project) return project;
      const view = await b.debateView(id, uid);
      return view ? debatePage(view, r.message) : redirect("/");
    }
    return redirect(backFrom(form, id));
  }
  const pm = path.match(/^\/d\/(d[0-9a-f]{8})\/(project|add-seat|save-setup)$/);
  if (pm && request.method === "POST") {
    const form = await formOf(request);
    if (pm[2] === "save-setup") {
      const saved: PageResult<number> = await b.saveFromSessionAs(uid, pm[1], base);
      if (saved.ok) return redirect(`/projects/${saved.value}`);
      const at = saved.kind === "invalid" ? await b.debateView(pm[1], uid) : null;
      return at ? debatePage(at, saved.message) : failed(saved, owner, `/d/${pm[1]}`);
    }
    const r: PageResult = pm[2] === "project" ? await b.setProjectAs(uid, pm[1], Number(form.get("project")) || 0, base)
      : await b.addSeatAs(uid, pm[1], String(form.get("app") ?? ""), String(form.get("label") ?? ""), String(form.get("job") ?? ""), { givesWork: form.get("gives_out_work") === "1", mustPass: form.get("must_pass") === "1" }, base);
    if (r.ok) return redirect(`/d/${pm[1]}`);
    const view = r.kind === "invalid" ? await b.debateView(pm[1], uid) : null;
    return view ? debatePage(view, (r as { message: string }).message) : failed(r, owner, `/d/${pm[1]}`);
  }
  const up = path.match(/^\/d\/(d[0-9a-f]{8})\/(files|delete)$/);
  if (up && request.method === "POST") {
    const [, id, what] = up;
    if (what === "delete") {
      const r: PageResult = await b.deleteDebateAs(uid, id);
      return r.ok ? redirect("/?done=deleted") : failed(r, owner, `/d/${id}`);
    }
    const view = async (error: string) => { const v = await b.debateView(id, uid); return v ? debatePage(v, error) : notFound(owner); };
    const r: PageResult<string> = await b.shareFileFromForm(uid, id, request, base);
    if (!r.ok) return r.kind === "invalid" ? view(r.message) : failed(r, owner, `/d/${id}`);
    return redirect(`/d/${id}`);
  }
  const on = path.match(/^\/d\/(d[0-9a-f]{8})\/comment\/(\d{1,12})\/send$/);
  if (on && request.method === "POST") {
    const r: PageResult = await b.sendOnAs(uid, on[1], Number(on[2]), String((await formOf(request)).get("seat") ?? ""), base);
    if (r.ok) return redirect(`/d/${on[1]}`);
    const view = r.kind === "invalid" ? await b.debateView(on[1], uid) : null;
    return view ? debatePage(view, (r as { message: string }).message) : failed(r, owner, `/d/${on[1]}`);
  }
  const m = path.match(/^\/d\/(d[0-9a-f]{8})(\/live|\/stop|\/pause|\/resume|\/finalize|\/note|\/comment|\/approve|\/decline|\/answer|\/rounds?|\/decide-without-me|\/ask-me-again)?$/);
  if (!m) return notFound(owner);
  const [, id, action] = m;
  if (request.method === "POST" && action && action !== "/live") {
    const form = await formOf(request);
    let r: PageResult;
    if (action === "/note" || action === "/comment") r = await b.comment(uid, id, String(form.get("text") ?? ""), base);
    else if (action === "/approve" || action === "/decline") r = await b.decideSteps(uid, id, action === "/approve", String(form.get("note") ?? ""), base, Number(form.get("task")) || 0);
    else if (action === "/rounds") r = await b.setRoundsAs(uid, id, Number(form.get("rounds")) || 0, base);
    else if (action === "/decide-without-me" || action === "/ask-me-again") r = await b.leadPublishesAs(uid, id, action === "/decide-without-me", base);
    else if (action === "/round") r = ["more", "finish"].includes(String(form.get("choice"))) ? await b.decideRoundAs(uid, id, form.get("choice") === "more", Number(form.get("round")) || 0, base)
      : { ok: false, kind: "invalid", message: "Choose one more round or finish." };
    else if (action === "/answer") r = await b.answerAs(uid, id, Number(form.get("task")) || 0, Number(form.get("question")) || 0, String(form.get("text") ?? ""), base);
    else r = await b.control(uid, id, action.slice(1) as "stop", base);
    if (!r.ok) {
      if (r.kind !== "invalid") return failed(r, owner, backFrom(form, id));
      const project = await onProject(backFrom(form, id), r.message);
      if (project) return project;
      const view = await b.debateView(id, uid);
      return view ? debatePage(view, r.message) : redirect("/");
    }
    return redirect(backFrom(form, id));
  }
  const view = await b.debateView(id, uid);
  if (!view) return html("Not found", `<p>There is no debate with id ${id}. <a href="/">Back to the board</a>.</p>`, { signedIn: true, status: 404, owner });
  if (action === "/live") return new Response(thread(view), { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
  return debatePage(view);
}

/** The project pages: the Owner only. The three lists change here and nowhere else. */
async function projectRoutes(request: Request, b: BoardApi, path: string, base: string, open = ""): Promise<Response> {
  const home = async (error = "") => {
    const r: PageResult<never> = await b.projectsAs(OWNER);
    return r.ok ? projectsPage(r.value, await b.clients(), error) : notFound(true);
  };
  if (path === "/projects") {
    if (request.method !== "POST") return home();
    const form = await formOf(request);
    const r: PageResult<number> = await b.addProjectAs(OWNER, String(form.get("name") ?? ""), Number(form.get("client")) || null);
    return r.ok ? redirect(`/projects/${r.value}`) : home(r.message);
  }
  const m = path.match(/^\/projects\/(\d{1,12})(?:\/(live|stop|go|add|runner|runner\/remove|setup|seat)|\/action\/(\d{1,12})(\/remove)?|\/seat\/(p\d{1,6})(\/remove|\/worker|\/worker\/remove)?)?$/);
  if (!m) return notFound(true);
  const id = Number(m[1]);
  // The folded part a button was in stays open after it.
  const part = m[2] === "setup" || m[2] === "seat" || m[5] ? "setup" : m[2] === "add" || m[3] ? "lists" : m[2]?.startsWith("runner") ? "runner" : open;
  const show = async (error = "", top = "", draft: Draft = {}) => {
    const r: PageResult<never> = await b.projectViewAs(OWNER, id);
    return r.ok ? projectPage(r.value, error, top, { open: part, ...draft }) : notFound(true);
  };
  if (m[2] === "live" && request.method === "GET") {
    const r: PageResult<Parameters<typeof projectLive>[0]> = await b.projectNowAs(OWNER, id);
    return r.ok ? new Response(projectLive(r.value), { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } }) : notFound(true);
  }
  if (request.method !== "POST") return m[2] || m[3] || m[5] ? notFound(true) : show();
  if (m[2] === "live") return notFound(true);
  const form = await formOf(request);
  if (m[2] === "runner") {
    const made: PageResult<string> = await b.makeRunnerKeyAs(OWNER, id);
    return made.ok ? show("", runnerKeyCard(made.value, base)) : notFound(true);
  }
  if (m[6] === "/worker") {
    const made: PageResult<string> = await b.makeSeatKeyAs(OWNER, id, m[5], base);
    if (!made.ok) return made.kind === "invalid" ? show(made.message) : notFound(true);
    const v: PageResult<Parameters<typeof projectPage>[0]> = await b.projectViewAs(OWNER, id);
    return v.ok ? projectPage(v.value, "", seatKeyCard(v.value, m[5], made.value, base), { open: "setup" }) : notFound(true);
  }
  const text = (name: string) => String(form.get(name) ?? "");
  const seat = () => ({ label: text("label"), app: text("app") === "worker" ? "claude" : text("app"), job: text("job"), may: text("may"), folder: text("folder"), mustPass: text("must_pass") === "1", worker: text("app") === "worker" });
  const texts = () => ({ rules: text("rules"), test: text("test"), publish: text("publish"), links: text("links") });
  const r: PageResult = m[2] === "stop" ? await b.stopAllAs(OWNER, id, base)
    : m[2] === "go" ? await b.goOnAs(OWNER, id, text("session"), base)
    : m[2] === "setup" ? await b.saveTextsAs(OWNER, id, texts())
    : m[2] === "seat" || (m[5] && !m[6]) ? await b.saveSeatAs(OWNER, id, m[5] ?? "", seat(), base)
    : m[6] === "/remove" ? await b.dropSeatAs(OWNER, id, m[5], base)
    : m[6] === "/worker/remove" ? await b.removeSeatKeyAs(OWNER, id, m[5], base)
    : m[2] === "add" ? await b.addHandAs(OWNER, id, String(form.get("name") ?? ""))
    : m[2] === "runner/remove" ? await b.removeRunnerAs(OWNER, id)
      : m[4] ? await b.removeActionAs(OWNER, id, Number(m[3]), base)
        : await b.setListAs(OWNER, id, Number(m[3]), String(form.get("list") ?? ""), base);
  if (r.ok) return redirect(`/projects/${id}${part ? `?open=${part}#${part}` : ""}`);
  const draft: Draft = m[2] === "setup" ? { texts: texts() } : m[2] === "seat" || (m[5] && !m[6]) ? { seat: { id: m[5] ?? "", ...seat() } as Draft["seat"] } : {};
  return r.kind === "invalid" ? show(r.message, "", draft) : failed(r, true, `/projects/${id}`);
}

/** The Team pages: the Owner only. */
async function teamRoutes(request: Request, b: BoardApi, path: string, base: string, emailOn: boolean): Promise<Response> {
  const home = async (error = "", notice = "", status = 200) => teamHome(await b.clients(), (await b.person(OWNER)) ?? { name: "", email: "" }, error, notice, status);
  const view = async (clientId: number, links: [string, string, string][] = [], error = "", notice = "", status = 200) => {
    const v = await b.teamView(clientId);
    return v ? teamPage(v, links, error, notice, emailOn, status) : notFound(true);
  };
  if (path === "/team" && request.method === "GET") return home();
  if (path === "/team/clients" && request.method === "POST") {
    const r: PageResult<number> = await b.addClient(OWNER, String((await formOf(request)).get("name") ?? ""));
    return r.ok ? redirect(`/team/${r.value}`) : home(r.message, "", 400);
  }
  const t = path.match(/^\/team\/(\d+)(?:\/(invite|rename)|\/people\/(\d+))?$/);
  if (!t) return notFound(true);
  const clientId = Number(t[1]);
  const v = await b.teamView(clientId);
  if (!v) return notFound(true);
  if (request.method !== "POST") return view(clientId);
  const form = await formOf(request);
  if (t[2] === "invite") {
    const name = String(form.get("name") ?? "").split(/\s+/).join(" ").trim();
    const email = String(form.get("email") ?? "").trim();
    const r: PageResult<string> = await b.invite(OWNER, clientId, email, name, String(form.get("role") ?? ""));
    if (!r.ok) return view(clientId, [], r.message, "", 400);
    const url = `${base}/join/${r.value}`;
    const mail = inviteEmail(name, v.client.name);
    const problem: string = emailOn ? await b.email(email, mail.subject, mail.body, url) : "This board has no email set up, so copy the link and send it yourself.";
    const note = problem || `Invite emailed to ${email}.`;
    return view(clientId, [[`Invite link for ${name}`, url, `Works once, for 7 days. ${note}`]], "", problem ? "" : note);
  }
  if (t[2] === "rename") {
    const r: PageResult = await b.renameClient(OWNER, clientId, String(form.get("name") ?? ""));
    return r.ok ? redirect(`/team/${clientId}`) : view(clientId, [], r.message, "", 400);
  }
  const person = Number(t[3]);
  const what = String(form.get("do") ?? "");
  if (what === "role") {
    const r: PageResult = await b.setRole(OWNER, clientId, person, String(form.get("role") ?? ""));
    return r.ok ? view(clientId, [], "", "Role changed.") : r.kind === "not_found" ? notFound(true) : view(clientId, [], r.message, "", 400);
  }
  if (what === "remove") {
    const r: PageResult<number> = await b.remove(OWNER, clientId, person);
    if (!r.ok) return r.kind === "not_found" ? notFound(true) : view(clientId, [], r.message, "", 400);
    return view(clientId, [], "", `Removed and signed out.${r.value ? ` ${r.value} approval(s) they gave were revoked.` : ""}`);
  }
  if (what === "signin") {
    const r: PageResult<{ token: string; person: { name: string; email: string } }> = await b.signInFor(OWNER, clientId, person);
    if (!r.ok) return r.kind === "not_found" ? notFound(true) : view(clientId, [], r.message, "", 400);
    const url = `${base}/signin/${r.value.token}`;
    const mail = signInEmail(r.value.person.name);
    const problem: string = emailOn ? await b.email(r.value.person.email, mail.subject, mail.body, url) : "This board has no email set up, so copy the link and send it yourself.";
    return view(clientId, [[`Sign-in link for ${r.value.person.name || r.value.person.email}`, url, `Works once, for 15 minutes. ${problem || "Also emailed."}`]]);
  }
  return notFound(true);
}
