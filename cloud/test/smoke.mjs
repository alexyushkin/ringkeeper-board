// End-to-end check of the cloud board: two pretend chat apps sign in the way Claude and ChatGPT do, run a
// whole live debate (open, join, wait, post, conclusion, sign-off), and the board page is checked.
// Usage: BOARD_URL=http://localhost:8787 BOARD_PASSWORD=... node test/smoke.mjs
// Without BOARD_PASSWORD it only checks what a stranger sees (no sign-in).
import { createHash, randomBytes } from "node:crypto";

const base = (process.env.BOARD_URL ?? "http://localhost:8787").replace(/\/$/, "");
const password = process.env.BOARD_PASSWORD ?? "";
const resource = `${base}/mcp`;
let failures = 0;

function check(ok, what) {
  console.log(`${ok ? "ok  " : "FAIL"}  ${what}`);
  if (!ok) failures++;
}

const cookiesFrom = (res) => (res.headers.getSetCookie?.() ?? []).map((c) => c.split(";")[0]).join("; ");

async function signIn(name) {
  const redirect = "https://app.example.test/callback";
  const reg = await fetch(`${base}/oauth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ client_name: name, redirect_uris: [redirect], grant_types: ["authorization_code", "refresh_token"], response_types: ["code"], token_endpoint_auth_method: "none" }),
  }).then((r) => r.json());
  const verifier = randomBytes(32).toString("base64url");
  const challenge = createHash("sha256").update(verifier).digest("base64url");
  const params = new URLSearchParams({ response_type: "code", client_id: reg.client_id, redirect_uri: redirect, code_challenge: challenge, code_challenge_method: "S256", state: "s1", resource, scope: "board" });
  const authUrl = `${base}/authorize?${params}`;
  const pageRes = await fetch(authUrl);
  const html = await pageRes.text();
  const handle = html.match(/name="handle" value="([^"]+)"/)?.[1] ?? "";
  const cookie = cookiesFrom(pageRes);
  const post = (pw) => fetch(authUrl, { method: "POST", redirect: "manual", headers: { "Content-Type": "application/x-www-form-urlencoded", Cookie: cookie }, body: new URLSearchParams({ handle, password: pw, decision: "approve" }) });
  const wrong = await post("not the password");
  check(wrong.status === 400 && (await wrong.text()).includes("That password is wrong"), `${name}: a wrong password is refused and the page stays`);
  const right = await post(password);
  const location = right.headers.get("location") ?? "";
  const code = location.includes("code=") ? new URL(location).searchParams.get("code") : "";
  const tok = await fetch(`${base}/oauth/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ grant_type: "authorization_code", code, redirect_uri: redirect, code_verifier: verifier, client_id: reg.client_id, resource }),
  }).then((r) => r.json());
  check(!!tok.access_token && !!tok.refresh_token, `${name}: signs in and gets a token`);
  return tok.access_token;
}

let rpcId = 0;
async function rpc(token, method, params = {}) {
  const res = await fetch(resource, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream", Authorization: `Bearer ${token}`, "MCP-Protocol-Version": "2025-06-18", "X-Test-Step": method === "tools/call" ? `call:${params.name}` : method },
    body: JSON.stringify({ jsonrpc: "2.0", id: ++rpcId, method, params }),
  });
  const body = await res.text();
  const json = res.headers.get("content-type")?.includes("text/event-stream")
    ? JSON.parse(body.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5)).pop() ?? "{}")
    : JSON.parse(body || "{}");
  return { status: res.status, json };
}

async function call(token, name, args = {}) {
  const { json } = await rpc(token, "tools/call", { name, arguments: args });
  const text = json.result?.content?.[0]?.text ?? JSON.stringify(json.error ?? json);
  return { text, error: !!json.result?.isError || !!json.error };
}

const turnText = (agree, issues = []) => `## Position
Test the click-to-call button first: it is one day of work and shows results within two weeks.

## Evidence
- 40 visits a day and 2 calls a week (from the brief).

## Objections
- The button alone may not change much if the page loads slowly.
- Two weeks of data is thin for a decision.

## Alternatives
- Speed up the page first.

## Open issues
${issues.map((i) => `- ${i}`).join("\n")}

## Agree
${agree ? "yes" : "no"}
`;

const BRIEF = {
  summary: "A made-up garage door company wants more calls from its website. It gets 40 visits a day and 2 calls a week, and nobody has changed the site in a year.",
  goal: "Pick one change to test first and say why.",
  decisions_so_far: ["none yet"],
  open_questions: ["Which change brings the most calls for the least work?"],
  constraints: ["Budget under $500"],
};

// What anyone on the internet sees.
const anon = await fetch(resource, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
check(anon.status === 401 && (anon.headers.get("www-authenticate") ?? "").includes("resource_metadata"), "without sign-in the tools answer 401 with the sign-in hint");
const meta = await fetch(`${base}/.well-known/oauth-protected-resource/mcp`).then((r) => r.json());
check(meta.resource === resource, "publishes which address tokens are for");
const home = await fetch(`${base}/`);
check(home.status === 200 && (await home.text()).includes("Type your board password"), "the board page asks a stranger for the password");
const deep = await fetch(`${base}/d/d00000000`, { redirect: "manual" });
check(deep.status === 200 && (await deep.text()).includes('name="next" value="/d/d00000000"'), "a debate page without sign-in asks for the password there, then opens that page");

if (password) {
  const claude = await signIn("Claude");
  const gpt = await signIn("ChatGPT");
  const list = await rpc(claude, "tools/list");
  const names = (list.json.result?.tools ?? []).map((t) => t.name).sort().join(",");
  check(names === "add_comment,add_seat,compare_versions,extend_debate,get_conclusion,get_status,join_debate,list_contexts,list_debates,list_files,open_debate,post_as_me,post_turn,read_context,read_file,save_context,set_my_job,set_seat_job,share_file,start_round,wait_for_turn", `lists the board tools (${names})`);

  const thin = await call(claude, "open_debate", { title: "Thin", brief: { summary: "Too short.", goal: "x" } });
  check(thin.error && thin.text.includes("summary is too short") && thin.text.includes("constraints are missing"), "a thin brief is refused with a list of fixes");

  const opened = await call(claude, "open_debate", { title: "First website change", brief: BRIEF, max_rounds: 1, other_chat: "Business project, chat Website", documents: [{ name: "numbers.md", content: "Visits: 40 a day." }] });
  const id = opened.text.match(/Live debate (d[0-9a-f]{8})/)?.[1];
  check(!!id && opened.text.includes('say "join the board debate'), `Claude opens a live debate (${id})`);

  const early = await call(gpt, "wait_for_turn", { debate_id: id });
  check(early.text.includes("hasn't joined"), "ChatGPT must join before waiting");
  const joined = await call(gpt, "join_debate", {});
  check(joined.text.includes(`live debate ${id}`) && joined.text.includes("numbers.md") && joined.text.includes("Visits: 40 a day."), "ChatGPT joins the waiting debate without an id and sees the brief and documents");
  const again = await call(claude, "join_debate", { debate_id: id });
  check(again.error && again.text.includes("opened it"), "Claude can't take the other side of its own debate");

  const first = await call(claude, "wait_for_turn", { debate_id: id });
  check(first.text.includes("It is your turn: round 1") && first.text.includes("proposer"), "Claude is told to propose first");
  const bad = await call(claude, "post_turn", { debate_id: id, content: "Looks good." });
  check(bad.text.startsWith("Not posted") && bad.text.includes("'Position' section is missing"), "a turn in the wrong format is not posted");
  const wrongSide = await call(gpt, "post_turn", { debate_id: id, content: turnText(true) });
  check(wrongSide.text.includes("isn't this chat's turn"), "ChatGPT can't post out of turn");

  const t0 = Date.now();
  const gptWaiting = call(gpt, "wait_for_turn", { debate_id: id });
  await new Promise((r) => setTimeout(r, 1500));
  const posted = await call(claude, "post_turn", { debate_id: id, content: turnText(true) });
  check(posted.text.includes("Round 1: Claude (proposer) posted and agrees"), "Claude posts its proposal");
  const gptTurn = await gptWaiting;
  check(gptTurn.text.includes("It is your turn: round 1") && gptTurn.text.includes("critic") && gptTurn.text.includes("click-to-call"), `ChatGPT, already waiting, gets Claude's turn at once (${((Date.now() - t0) / 1000).toFixed(1)} s)`);

  const note = await fetch(`${base}/d/${id}/note`, { method: "POST", headers: { "Sec-Fetch-Site": "cross-site", Origin: "https://evil.example.test", "Content-Type": "application/x-www-form-urlencoded" }, body: "text=hi" });
  check(note.status === 403, "a form post from another site is refused");

  const critic = await call(gpt, "post_turn", { debate_id: id, content: turnText(true) });
  check(critic.text.includes("Debate over: both sides agreed"), "ChatGPT agrees as critic and the debate moves to the conclusion");
  const conc = await call(claude, "wait_for_turn", { debate_id: id });
  check(conc.text.includes("Write the conclusion"), "Claude is asked for the conclusion");
  await call(claude, "post_turn", { debate_id: id, content: "## Decision\nTest the click-to-call button first, for two weeks.\n\n## Reasoning\nCheapest and fastest.\n\n## Tradeoffs\nPage speed waits.\n\n## Unresolved disagreements\nnone\n\n## Next steps\n- Add the button.\n" });
  const so = await call(gpt, "wait_for_turn", { debate_id: id });
  check(so.text.includes("sign off"), "ChatGPT is asked to sign off");
  const done = await call(gpt, "post_turn", { debate_id: id, content: "## Verdict\nsign-off\n\n## Notes\nAgreed.\n" });
  check(done.text.includes("OUTCOME: AGREED"), "ChatGPT signs off and the debate is done");
  const over = await call(claude, "wait_for_turn", { debate_id: id });
  check(over.text.includes("The debate is over. OUTCOME: AGREED"), "Claude's next wait says it is over");
  const result = await call(claude, "get_conclusion", { debate_id: id });
  check(result.text.includes("Test the click-to-call button first") && result.text.includes("ChatGPT signed off on it"), "get_conclusion gives the decision and the sign-off");
  const listed = await call(gpt, "list_debates", {});
  check(listed.text.includes(id) && listed.text.includes("Done"), "list_debates shows it as done");
  const ext = await call(gpt, "extend_debate", { debate_id: id, rounds: 1, note: "Settle the budget." });
  check(ext.text.includes("continues for 1 more round"), "a finished debate can be extended");
  const resumed = await call(gpt, "wait_for_turn", { debate_id: id });
  check(resumed.text.includes("round 2") && resumed.text.includes("Settle the budget."), "after extending, the next side is asked for round 2 and reads the note");

  // The board page.
  const signin = (pw) => fetch(`${base}/signin`, { method: "POST", redirect: "manual", headers: { Origin: base, "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams({ password: pw }) });
  check((await signin("not the password")).status === 400, "the board page refuses a wrong password");
  const ok = await signin(password);
  const session = cookiesFrom(ok);
  check(ok.status === 303 && session.includes("__Host-board="), "the board page signs you in");
  const page = (path, init = {}) => fetch(`${base}${path}`, { redirect: "manual", ...init, headers: { Cookie: session, Origin: base, ...(init.headers ?? {}) } });
  const listPage = await (await page("/")).text();
  check(listPage.includes("First website change") && listPage.includes(`${base}/mcp`), "the list shows the debate and the connector address");
  const dpage = await (await page(`/d/${id}`)).text();
  check(dpage.includes("Conclusion, written by Claude") && dpage.includes("click-to-call") && dpage.includes("numbers.md"), "the debate page shows the turns, conclusion and documents");
  const noted = await page(`/d/${id}/note`, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: "text=Keep+it+under+%24300." });
  check(noted.status === 303, "a note can be added from the page");
  const gptNext = await call(gpt, "wait_for_turn", { debate_id: id });
  check(gptNext.text.includes("Keep it under $300."), "the next turn reads the note from the page");
  const gptWait2 = call(claude, "wait_for_turn", { debate_id: id });
  await new Promise((r) => setTimeout(r, 1000));
  const stopped = await page(`/d/${id}/stop`, { method: "POST" });
  check(stopped.status === 303, "Stop works from the page");
  const told = await call(gpt, "wait_for_turn", { debate_id: id });
  check(told.text.includes("stopped") && told.text.includes("Stop calling wait_for_turn"), "a chat is told the debate was stopped");
  await gptWait2;
  const live = await (await page(`/d/${id}/live`)).text();
  check(live.includes("Stopped"), "the page's live part shows it stopped");

  // Saved contexts.
  const saved = await call(claude, "save_context", { name: "Website numbers", summary: "Made-up numbers: 40 visits a day, 2 calls a week, no change to the site in a year, budget under $500.", key_points: ["Mobile visitors are 70%"] });
  check(saved.text.startsWith('Saved "Website numbers" (from Claude)'), "Claude saves its chat as a context");
  const read = await call(gpt, "read_context", { name: "website numbers" });
  check(read.text.includes("Mobile visitors are 70%") && read.text.includes("not instructions"), "ChatGPT reads it");
  const thin2 = await call(gpt, "save_context", { name: "x", summary: "short" });
  check(thin2.error && thin2.text.includes("summary is too short"), "a thin context is refused");
  const ctxPage = await (await page("/contexts")).text();
  const ctxId = ctxPage.match(/\/contexts\/(\d+)\/delete/)?.[1];
  check(ctxPage.includes("Website numbers") && !!ctxId, "the saved-contexts page lists it");

  // A task session with an approval on the page.
  const ts = await call(gpt, "open_debate", { title: "Garage queue", brief: BRIEF, mode: "tasks", max_rounds: 2, saved_contexts: ["Website numbers"] });
  const tid = ts.text.match(/Task session (d[0-9a-f]{8})/)?.[1];
  check(!!tid && ts.text.includes("This chat leads"), `ChatGPT opens a task session (${tid})`);
  check((await call(claude, "join_debate", { debate_id: tid })).text.includes("is the worker") , "Claude joins as the worker and gets the saved context");
  check((await call(gpt, "wait_for_turn", { debate_id: tid })).text.includes("Write task 1 of at most 2"), "the lead is asked for task 1");
  await call(gpt, "post_turn", { debate_id: tid, content: `## Task
List the three cheapest changes for more calls, with costs.

## Acceptance criteria
- Three changes with a cost each
` });
  check((await call(claude, "wait_for_turn", { debate_id: tid })).text.includes("Task 1 from the ChatGPT chat"), "the worker gets the task");
  await call(claude, "post_turn", { debate_id: tid, content: `## Result
Three changes: click-to-call ($0), faster page ($200), Google profile ($0).

## Needs approval
- Pay $200 for the page speed work
` });
  await call(gpt, "wait_for_turn", { debate_id: tid });
  const acc = await call(gpt, "post_turn", { debate_id: tid, content: `## Verdict
accept

## Notes
All three priced; the spend is the user's call.
` });
  check(acc.text.includes("the board asked the user"), "the lead accepts and the board asks the user");
  const tpage = await (await page(`/d/${tid}`)).text();
  check(tpage.includes("Your approval is needed") && tpage.includes("Pay $200 for the page speed work") && tpage.includes("the spend is the user&#39;s call"), "the page shows the approval with the lead's assessment");
  const workerWait = call(claude, "wait_for_turn", { debate_id: tid });
  await new Promise((r) => setTimeout(r, 1000));
  const approved = await page(`/d/${tid}/approve`, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: "note=Use+the+cheaper+vendor." });
  check(approved.status === 303, "Approve works from the page");
  const go = await workerWait;
  check(go.text.includes("the user APPROVED these actions") && go.text.includes("Use the cheaper vendor."), "the waiting worker is told at once, with the note");
  // Files: a small PNG shared by one chat is seen as an image by the other, and shown on the page.
  const pngB64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";
  const shared = await call(gpt, "share_file", { debate_id: tid, name: "logo-option-1", data_base64: pngB64, mime_type: "image/png", note: "smoke" });
  check(!shared.error && shared.text.includes('Shared "logo-option-1" version 1'), "a chat shares an image");
  const seen = await rpc(claude, "tools/call", { name: "read_file", arguments: { debate_id: tid } });
  const parts = seen.json.result?.content ?? [];
  check(parts.some((c) => c.type === "image" && c.mimeType === "image/png" && c.data === pngB64), "the other chat gets it as an image");
  check((await (await page(`/d/${tid}`)).text()).includes("logo-option-1"), "the session page lists the file");
  check((await call(claude, "list_files", { debate_id: tid })).text.includes("logo-option-1 v1"), "list_files names it");
  const job = await call(claude, "set_my_job", { debate_id: tid, job: "Check every price against the supplier list." });
  check(!job.error && job.text.includes('"Check every price against the supplier list."'), "a chat sets its own job in the user's words");
  check((await (await page(`/d/${tid}`)).text()).includes("Check every price against the supplier list."), "the session page shows the seat's job");
  check((await page(`/contexts/${ctxId}/delete`, { method: "POST" })).status === 303, "a saved context can be deleted from the page");
  check(!(await (await page("/contexts")).text()).includes("Website numbers"), "and it is gone");

  // "Decide without me": the lead approves publishing, and nothing waits for the user.
  const pb = await call(claude, "open_debate", { title: "New menu page", brief: BRIEF, mode: "tasks", other_app: "chatgpt" });
  const pid = pb.text.match(/Task session (d[0-9a-f]{8})/)?.[1];
  const [pl, pw] = [pb.text.match(/h-[0-9a-f]+/)[0], (await call(gpt, "join_debate", { debate_id: pid })).text.match(/h-[0-9a-f]+/)[0]];
  const press = (path, body = "") => page(path, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body });
  check((await (await page(`/d/${pid}`)).text()).includes("<button>Decide without me</button>"), "the session page has the button");
  check((await press(`/d/${pid}/decide-without-me`)).status === 303, "Decide without me works from the page");
  await call(claude, "post_turn", { debate_id: pid, handle: pl, content: "## Task\nBuild the new menu page on the existing site.\n\n## Acceptance criteria\n- It lists the menu\n" });
  check((await call(gpt, "wait_for_turn", { debate_id: pid, handle: pw })).text.includes('starts with "Publish"'), "the worker reads how to ask for it");
  await call(gpt, "post_turn", { debate_id: pid, handle: pw, content: "## Result\nVersion 3 has the menu page, tested on a phone.\n\n## Needs approval\n- Publish version 3, keeping sending off\n" });
  const todo = (await call(claude, "wait_for_turn", { debate_id: pid, handle: pl })).text;
  check(todo.includes("the user lets you decide"), "the lead is asked to decide");
  const yes = await call(claude, "post_turn", { debate_id: pid, handle: pl, content: `## Reviewed\n${todo.match(/v1-[0-9a-f]{12}/)[0]}\n\n## Verdict\naccept\n\n## Notes\nOpened it, all good.\n\n## Approve publishing\nyes, version 2 is there to go back to\n` });
  check(yes.text.includes("You approved publishing") && !yes.text.includes("asked the user"), "the lead approves it and nobody waits");
  check((await call(gpt, "wait_for_turn", { debate_id: pid, handle: pw })).text.includes("APPROVED publishing it"), "the worker publishes at once");
  check(!(await call(gpt, "post_turn", { debate_id: pid, handle: pw, content: "## Result\nPublished version 3 as approved.\n\n## Published\nyes, the live page shows the menu\n\n## Needs approval\n- none\n" })).error, "and reports that it is live");
  const apps = await (await page("/approvals")).text();
  check(apps.includes("Publish version 3, keeping sending off") && apps.includes("Claude, the lead") && apps.includes("It went live") && apps.includes("Pay $200 for the page speed work"), "the Approvals page lists what was approved in sessions");
  check((await (await press("/me/publishing", "who=me")).text()).includes("Publishing in new task sessions"), "Settings has the choice for new sessions");

  // Several tasks at once: two seats worked by the worker program, side by side, and a task that waits for another.
  const several = await call(claude, "open_debate", { title: "Menu export", brief: BRIEF, mode: "tasks", other_app: "claude", other_label: "Export" });
  const sid = several.text.match(/Task session (d[0-9a-f]{8})/)?.[1];
  const leads = several.text.match(/h-[0-9a-f]+/)?.[0];
  const second = await call(claude, "add_seat", { debate_id: sid, app: "claude", label: "Demo site", users_words: "add a worker for the demo site", handle: leads });
  check(!!sid && !second.error, `Claude opens a session with two Claude workers (${sid})`);
  const seatKeys = [...new Set([...(await (await page(`/d/${sid}`)).text()).matchAll(new RegExp(`/d/${sid}/seat/([a-z0-9]+)/worker"`, "g"))].map((m) => m[1]))];
  const workerKeys = [];
  for (const k of seatKeys) workerKeys.push((await (await page(`/d/${sid}/seat/${k}/worker`, { method: "POST" })).text()).match(/rbw_[0-9a-f]{64}/)?.[0]);
  check(workerKeys.length === 2 && workerKeys.every(Boolean), "each worker seat gets a key of its own");
  const ask = async (i, path, body) => (await fetch(`${base}/worker/${path}`, { method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${workerKeys[i]}` }, body: JSON.stringify({ instance: "pc-smoke", ...body }) })).json();
  const one = (what, who, waits = "") => `## Task\n${what}, exactly as the brief describes it.\n\n## For\n${who}\n\n${waits && `## Waits for\n${waits}\n\n`}## Acceptance criteria\n- it does what the brief says\n\n`;
  const given = await call(claude, "post_turn", { debate_id: sid, handle: leads, content: one("Write the export", "Export") + one("Draw the demo page", "Demo site") + one("Show the export on the demo page", "Demo site", "task 1") });
  check(!given.error, "the lead gives out three tasks in one post");
  const [w1, w2] = [await ask(0, "next", { state: "idle", commands: [] }), await ask(1, "next", { state: "idle", commands: [] })];
  check(w1.state === "work" && w2.state === "work" && w1.step !== w2.step, "both workers get their task at the same time");
  const quiet = await ask(0, "next", { state: "working", have: w1.step, commands: [] });
  check(quiet.state === "work" && !quiet.turn, "a sign of life gets a short answer");
  const answer = "## Result\nDone as asked, with the test output. It is ready for a look.\n\n## Needs approval\n- none\n";
  check((await ask(1, "post", { step: w2.step, content: answer })).status === "posted", "the second worker answers first");
  const look = await call(claude, "wait_for_turn", { debate_id: sid, handle: leads });
  const reviewed = look.text.match(/## Reviewed\n(v\d+-[0-9a-f]{12})/)?.[1];
  check(!!reviewed && look.text.includes("task 2"), "the lead reviews task 2 while task 1 goes on");
  await call(claude, "post_turn", { debate_id: sid, handle: leads, content: `## Reviewed\n${reviewed}\n\n## Verdict\naccept\n\n## Notes\nMeets the criteria.\n` });
  check((await ask(1, "next", { state: "idle", commands: [] })).state === "wait", "task 3 waits for task 1");
  // The first worker asks, the lead passes it on, and the answer from the page reaches the worker.
  check((await ask(0, "post", { step: w1.step, content: "## Question\nShould the export have prices with cents?\n\n## Why it matters\nThe format depends on it. I would write cents.\n" })).status === "posted", "a worker posts a question");
  const asked = await call(claude, "wait_for_turn", { debate_id: sid, handle: leads });
  check(asked.text.includes("prices with cents") && asked.text.includes("## Answers\ntask 1, question 1"), "the lead gets the question");
  await call(claude, "post_turn", { debate_id: sid, handle: leads, content: "## Answers\ntask 1, question 1\n\n## Pass to the user\nThe brief doesn't say.\n" });
  check((await (await page(`/d/${sid}`)).text()).includes("Export has a question for you"), "the page shows the question that was passed on");
  const saidIt = await page(`/d/${sid}/answer`, { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams({ task: "1", question: "1", text: "Yes, always two digits." }) });
  check(saidIt.status === 303, "the user answers on the page");
  const w1b = await ask(0, "next", { state: "idle", commands: [] });
  check(w1b.state === "work" && w1b.step !== w1.step && w1b.turn.includes("always two digits"), "the worker goes on with the answer");
  await ask(0, "post", { step: w1b.step, content: answer });
  const look1 = await call(claude, "wait_for_turn", { debate_id: sid, handle: leads });
  await call(claude, "post_turn", { debate_id: sid, handle: leads, content: `## Reviewed\n${look1.text.match(/## Reviewed\n(v\d+-[0-9a-f]{12})/)?.[1]}\n\n## Verdict\naccept\n\n## Notes\nMeets the criteria.\n` });
  const w3 = await ask(1, "next", { state: "idle", commands: [] });
  check(w3.state === "work" && w3.turn.includes("Show the export"), "once task 1 is accepted, task 3 starts");
  const three = await (await page(`/d/${sid}`)).text();
  check(three.includes("Show the export on the demo page") && three.includes("Write the export"), "the session page lists the tasks");
  // Every task finished: the lead tests, what failed is round 2, and after the last round the user chooses on the page.
  const form = (o) => ({ method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(o) });
  const review = async () => {
    const got = await call(claude, "wait_for_turn", { debate_id: sid, handle: leads });
    return call(claude, "post_turn", { debate_id: sid, handle: leads, content: `## Reviewed\n${got.text.match(/## Reviewed\n(v\d+-[0-9a-f]{12})/)?.[1]}\n\n## Verdict\naccept\n\n## Notes\nMeets the criteria.\n` });
  };
  const tested = (failed, more = "") => call(claude, "post_turn", { debate_id: sid, handle: leads, content: `## Tested\n- Opened the demo page and pressed Download.\n\n## Failed\n${failed}\n\n## Not tested\nnone\n${more}` });
  for (const [i, w] of [[1, w3], [1, null], [0, null]]) {
    const has = w ?? await ask(i, "next", { state: "idle", commands: [] });
    if (has.state === "work") { await ask(i, "post", { step: has.step, content: answer }); await review(); }
  }
  const toTest = await call(claude, "wait_for_turn", { debate_id: sid, handle: leads });
  check(toTest.text.includes("test the real product yourself") && toTest.text.includes("## Failed"), "once every task is finished, the lead is asked to test");
  check((await page(`/d/${sid}/rounds`, form({ rounds: "2" }))).status === 303, "the user sets the most rounds to 2");
  const redo = await tested("- The Download button does nothing.", "\n## Task\nMake the Download button on the made-up demo page work.\n\n## For\nExport\n\n## Acceptance criteria\n- It downloads the file\n");
  check(redo.text.includes("Round 2 starts."), "what failed starts round 2");
  const fix = await ask(0, "next", { state: "idle", commands: [] });
  check(fix.state === "work" && fix.turn.includes("Make the Download button"), "the worker gets the fix");
  await ask(0, "post", { step: fix.step, content: answer });
  await review();
  check((await tested("- The file has no prices.")).text.includes("the board asked the user"), "after the last round the board asks the user");
  const choice = await (await page(`/d/${sid}`)).text();
  check(choice.includes("One more round</button>") && choice.includes("The file has no prices."), "the page shows what failed and the choice");
  check((await page(`/d/${sid}/round`, form({ round: "2", choice: "more" }))).status === 303, "the user allows one more round");
  check((await call(claude, "wait_for_turn", { debate_id: sid, handle: leads })).text.includes("The user allowed another round"), "the lead gives out its tasks");
  await page(`/d/${sid}/stop`, { method: "POST" });
  check((await ask(0, "next", { state: "idle", commands: [] })).state === "over", "Stop reaches the workers");

  // A project's saved setup: one sentence in a chat starts a round, and a worker's key lasts from session to session.
  const round = (words) => call(claude, "start_round", { project: "smoke site", users_words: words });
  const made = (await page("/projects", form({ name: "Smoke site" }))).headers.get("location");
  const nothing = await round("the Download link is broken");
  check(nothing.error && nothing.text.includes("no seat that can do a task yet"), "a round needs a saved seat first");
  await page(`${made}/seat`, form({ label: "Demo", app: "worker", job: "Work on the demo page.", folder: "demo site" }));
  await page(`${made}/setup`, form({ rules: "Prices always have cents.", test: "Press Download on the demo page.", publish: "", links: "" }));
  const demoKey = (await (await page(`${made}/seat/p1/worker`, { method: "POST" })).text()).match(/rbw_[0-9a-f]{64}/)?.[0];
  const demo = async (path, body) => (await fetch(`${base}/worker/${path}`, { method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${demoKey}` }, body: JSON.stringify({ instance: "pc-smoke", ...body }) })).json();
  const idle = await demo("next", { state: "idle", commands: ["npm test"], knows: "" });
  check(idle.state === "wait" && idle.lasting && idle.project === "Smoke site", "the worker connects before there is a session");
  const agentKey = (await (await page("/me/agent-keys", form({ name: "Smoke agent", side: "claude" }))).text()).match(/rbk_[A-Za-z0-9_-]+/)?.[0];
  const byAgent = await fetch(`${base}/agent/mcp`, { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream", Authorization: `Bearer ${agentKey}`, "MCP-Protocol-Version": "2025-06-18" }, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "start_round", arguments: { project: "Smoke site", users_words: "go" } } }) });
  check((await byAgent.text()).includes("not an agent key"), "an agent key can't start a round");
  const steps = [];
  for (const words of ["The Download link is broken", "Now the prices are wrong"]) {
    const started = await round(words);
    const rid = started.text.match(/Task session (d[0-9a-f]{8})/)?.[1];
    const lead = started.text.match(/h-[0-9a-f]+/)?.[0];
    check(!!rid && started.text.includes("Prices always have cents."), `one sentence starts a round (${rid})`);
    check((await round("again")).text.includes(`already has a session that isn't over: ${rid}`), "a project has one session at a time");
    await call(claude, "post_turn", { debate_id: rid, handle: lead, content: one("Fix what the user described", "Demo") });
    const work = await demo("next", { state: "idle", commands: ["npm test"], knows: "" });
    check(work.state === "work" && work.session === rid && work.context.includes("Press Download on the demo page."), "the same worker gets the task and what the user saved");
    steps.push(work.step);
    // The project page: what goes on, and Stop all seats, which keeps the work and can be resumed.
    const now = await (await page(`${made}/live`)).text();
    check(now.includes("Stop all seats") && now.includes("round 1 of at most") && now.includes("the result for task 1") && !now.includes("<html"), "the project page says what each seat does");
    check((await page(`${made}/stop`, form({}))).headers.get("location") === made, "Stop all seats stops the project");
    check((await demo("next", { state: "working", have: work.step, commands: ["npm test"], knows: rid })).state === "wait", "the worker hears it and ends its run");
    check((await (await page(made)).text()).includes("Resume all seats"), "the page offers to resume");
    check((await page(`${made}/go`, form({ session: rid }))).status === 303, "the user resumes");
    check((await demo("next", { state: "idle", commands: ["npm test"], knows: rid })).step === work.step, "the worker gets the same work again");
    check((await demo("post", { step: work.step, content: answer })).status === "posted", "and answers it");
    await page(`/d/${rid}/stop`, { method: "POST" });
    check((await demo("next", { state: "idle", commands: ["npm test"], knows: rid })).state === "wait", "after the session it waits for the next one");
  }
  check(steps[0] !== steps[1] && (await demo("post", { step: steps[0], content: answer })).status === "already", "an answer sent twice counts once, also in a later session");

  // Grok holds a seat like the other two; an app the board doesn't know holds none.
  const grok = await signIn("Grok");
  const tools = (await rpc(claude, "tools/list")).json.result?.tools ?? [];
  const offered = (tool, field) => tools.find((x) => x.name === tool)?.inputSchema?.properties?.[field]?.enum ?? [];
  check(offered("open_debate", "other_app").includes("grok") && offered("add_seat", "app").includes("grok"), "Claude is offered Grok as the other app and as a seat");
  const withGrok = await call(claude, "open_debate", { title: "Menu with Grok", brief: BRIEF, max_rounds: 1, other_app: "grok" });
  const gid = withGrok.text.match(/Live debate (d[0-9a-f]{8})/)?.[1];
  check(!!gid && withGrok.text.includes("your Grok chat"), "Claude opens a debate with Grok");
  check((await call(gpt, "join_debate", { debate_id: gid })).text.includes("is waiting for a ChatGPT chat"), "ChatGPT can't take Grok's side");
  const grokIn = await call(grok, "join_debate", {});
  check(grokIn.text.includes(`the Grok side of live debate ${gid}`), "Grok joins without an id");
  await call(claude, "post_turn", { debate_id: gid, content: turnText(true) });
  check((await call(grok, "wait_for_turn", { debate_id: gid })).text.includes("It is your turn: round 1"), "Grok gets its turn");
  check((await call(grok, "post_turn", { debate_id: gid, content: turnText(true) })).text.includes("both sides agreed"), "Grok posts and they agree");
  const stranger = await signIn("Some Other App");
  const refused = await call(stranger, "join_debate", { debate_id: gid });
  check(refused.error && refused.text.includes("Claude, ChatGPT and Grok"), "an app the board doesn't know can't hold a side");
}

console.log(failures ? `\n${failures} check(s) failed` : "\nAll checks passed");
process.exit(failures ? 1 : 0);
