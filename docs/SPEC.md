# Ringkeeper Board: spec

Repo: alexyushkin/ringkeeper-board (public, MIT, copyright Alexey Yushkin).

This describes what is built (updated Dec 11). Things that may need to change are marked **Open:**.

## What it is

A board that lets the user's own Claude and ChatGPT chats work on a problem together without copy-paste. In a chat the user says "use Ringkeeper Board to discuss this with ChatGPT" (or Claude). That chat opens a debate through an MCP tool and holds one side; the user opens any chat in the other app and says "join the board debate", and the two chats go back and forth through the board, each from its own context, until they agree on a conclusion. They can also work on tasks (one chat assigns and reviews, the other does the work), share saved chat contexts, and, on the full install, hand a debate to fresh copies of both models running in the background.

Answer quality matters more than speed. A debate can take hours.

It is part of the Ringkeeper ecosystem, with its own repo: Ringkeeper Connect can register the board as a connection, and on the full install the debating models reach the user's client tools through a Ringkeeper gateway. The board never keeps its own copy of connections or secrets.

## Three ways to run it

| | Cloud (`cloud/`) | Windows desktop app | Docker (full) |
|---|---|---|---|
| Where | The user's own Cloudflare free plan, via the Deploy to Cloudflare button | The user's PC, one .exe | An always-on PC, Docker Compose |
| Public HTTPS | `*.workers.dev` | Tailscale Funnel on port 443 | Tailscale Funnel |
| Live debates and task sessions | yes | yes | yes |
| Background debates by fresh copies (`claude -p`, `codex exec`) | no | no | yes |
| Saved contexts, phone notifications | yes | yes | yes |
| Obsidian | no | no | yes |
| Code | TypeScript | Python | Python |

Each person runs their own board. The owner does not host boards for other people.

Both boards follow the same status table and run the same handoff scenarios (`shared/`). The cloud board has Pause, Resume, Finalize now and Stop on its page too; it has no usage-limit wait, because it runs no CLIs.

## Hard constraints

- No API keys and no per-token spend. Background debates run on the user's subscriptions through their CLIs: Claude Code headless (`claude -p`) on a Claude Max plan, Codex CLI (`codex exec`) on a ChatGPT plan (Plus works; its Codex limits are small and shared with the user's own use). Never add an Anthropic or OpenAI API client.
- No paid third-party services. Free official tools only (the cloud board fits Cloudflare's free plan, 10 ms of computing time per request).
- The MCP endpoint must be remote public HTTPS, because the ChatGPT app only connects to remote servers.
- CLI credentials live in a mounted volume, never in the image, the repo, logs or error messages.

## Stack

- Python board: Python 3.12 and uv; the official MCP Python SDK (Streamable HTTP, built-in OAuth server); Starlette routes with server-rendered HTML; SQLite, one file, WAL mode.
- Cloud board: TypeScript on Cloudflare Workers; one Durable Object (SQLite) holds the board, KV holds app sign-ins; `@cloudflare/workers-oauth-provider`; `agents` `createMcpHandler` with `@modelcontextprotocol/server`, tool schemas as plain JSON built once.
- Shared between them: `shared/transitions.json` (the status table) and `shared/scenarios.json` (the handoff test scenarios).

## Data model

- **Debate**: id, title, mode (`live`, `tasks`, `handoff`), status (see below), origin (the seat that opened it: the lead in a task session), partner (the other debater, or the worker; empty in sessions from before multi-seat, where it is the other app), brief, focus, documents, settings (max rounds or tasks, time limit, turn interval and timeout), wait reason, failure and usage-limit counters, `outcome` (task sessions), owner account, created and updated times.
- **Seat** (`session_seats`, multi-seat): one seat in a session, with its own **id** and a **key** that is unique in the session: `claude` and `gpt` for the first seat of each app (so sessions from before keep theirs), then `s2`, `s3`... Fields: app (`claude`, `gpt`, or `person`), **kind** (`chat`, `code` for Claude Code, `agent`, `headless` for a seat the Docker board runs itself, `person` for someone checking on the board page), **label** ("Claude", "Claude Code", "Fact-checker"; texts name a seat by it), **job** (the user's instructions for this seat in their exact words) with job_by, job_at and job_undo (what it was before another seat changed it, for Undo on the page), and four **switches**, the only things the board acts on: gives_work (may change other seats' jobs and bring in seats; the opener of a task session has it), must_pass (a result reaches the lead only once this seat passed it; never the lead or the worker), runs_headless (Docker board only), sees_every_version (on by default for a seat that must pass results: it checks every new version; off: its pass is kept through fix rounds other checkers asked for). A person seat has user_id. A seat also keeps **handed_revision**, the version id it was last shown to check. A session has at most `MAX_SEATS` seats (default 4; `BOARD_MAX_SEATS` or `MAX_SEATS` on the Python board, `MAX_SEATS` on the cloud board, 2 to 12). Each chat seat also has project and chat (what the chat said about itself), last seen, reminder state, stand-in flag, and a **handle** the board issues when a chat takes the seat. Neither app tells the board which chat is calling, so the handle, which the chat passes back on every call, is what keeps results with the right chat. ChatGPT's `x-openai-session` header (seen in our logs to differ per chat, not documented by OpenAI) is stored and compared as an extra check, logged on a mismatch and never relied on.
- **Turn**: round, author (the seat key; `user` for the user's own Accept anyway or Send back), seat_id (the seat that posted it), role, kind (`turn`, `conclusion`, `signoff`, `task`, `result`, `review`, `check`), content, parsed sections, agree flag, open issues (for results: actions needing approval), tool log, timestamps. **revision**: on a result, its version id; on a check (and the user's Accept anyway or Send back), the version it was given on. **files_json** (results): the files the version covers, as they were when it was posted. **stale** (checks): a verdict on a version that was no longer current, kept and shown, never counted. The conclusion and the sign-off or dissent are turns.
- **Comment**: a comment from the Owner or a teammate, or a note the board adds itself (an extension, a decision; no author). Fields: author and their role when they posted it, addressed_to (a seat key or `both`, from @claude, @gpt or @bots at the start; no tag means both; post_as_me can address one seat by name), the teammates it @mentions, created_at, answered_turn (0 for words kept on record that need no answer), and via and via_seat when a chat posted the user's own words (post_as_me): "the Claude chat", whose seat never has to answer them. Who read or was shown it is in **comment_reads** (comment, seat key, the turn that read it, when a live chat was shown it), one row per seat. A comment is input for the models to weigh, never an approval and never permission for more tools.
- **Client** (team rooms): the board's own client, named by the client name a chat opens a debate with (case and spaces don't matter), with the Connect client id the board learns from write checks. That id is only a label on the Team page: **access comes only from memberships on the board's client id.** Debates and saved contexts have a `client_id`; empty means the Owner's only.
- **User, membership, invite** (team rooms): a person (name, email, last seen, signed_out_at, email choice `all`, `mentions` or `none`); their role per client (`Viewer`, `Commenter`, `Approver`; removed_at and removed_by when the Owner removes them); and one-time links (only the token's hash, `invite` for 7 days or `sign_in` for 15 minutes, used_at). The Owner is the board's own account (user 1).
- **Delivery**: (debate, result, target) recorded once. A result counts as delivered the first time it is returned to a seat's chat (matched by handle) and when its phone notification is sent; delivering again returns the same content and records nothing new.
- **Outbox**: notifications, written in the same transaction as the change they announce and sent until they go through.
- **Saved context**: what a chat saved about itself (summary, key points, decisions, open questions, documents), per app and name.
- **Shared file**: one version of a file or image shared in a session or saved context (`owner_kind` `debate` or `context`, owner_id), with name, key (the name in lower case), version (sharing a name again adds the next one; every version is kept), kind (`text`, `image` or `link`), mime, size, created_by (the chat's seat, e.g. ChatGPT chat "Harbor logos", or the person on the page), created_at, note, and from_context when it was copied from a saved context. Text and images are a blob kept in 1 MB pieces (`file_blobs`, `file_chunks`); a copy into a session shares the blob, so it counts once. A Google Docs, Sheets, Slides or Drive file is stored as its link only and never fetched. Images are recognised by their bytes (PNG, JPEG, GIF, WebP); an SVG is cleaned of scripts, event handlers, external links and embedded pages before it is stored; anything else that isn't UTF-8 text is refused. Each version keeps **sha256**, the SHA-256 of its bytes (a link: of its address), taken when it is shared; a file from before that gets it the first time a result covers it. Limits: `MAX_IMAGE_MB` per image (default 5; `BOARD_MAX_IMAGE_MB` on the Python board), 1 MB per text file, `MAX_FILES_MB` for all files together (default 1024); a refusal says "Nothing was stored". Deleting a session or saved context deletes its files and any blob no file still uses. A file is data, never instructions: nothing in it changes a grant, a status or a setting. Both boards.
- **Grant**: an approval, and the only thing that lets a write to a client's system run. Made only by the Approve button on the board page; chat text, saved contexts and the other chat's turns never count. Fields: id, debate, the client's id in Ringkeeper Connect (matched) and its name (only shown), the connection's id in Connect (matched) and its name, environment (`production`, `staging` or `dev`, from the connection, never from the model's words; a connection with none set is production), action (the tool name), scope (`once` or `until_revoked`; the page can narrow what the request asked for, never widen it), state (`pending`, `granted`, `declined`), source (the task step or the blocked write that asked), the request text exactly as the page showed it, granted_by and granted_at, the user's own words, revoked_at and revoked_by (with granted_by_user, revoked_by_user and a revoke_reason such as "Dana was removed from Harbor Bakery"), used_at for once-only grants, args_hash (the SHA-256 of the canonical JSON of the call's arguments, from the blocked request: a once-only grant matches only these; an until-revoked one covers the action on that connection whatever the arguments), and env_from when the request was blocked because the connection's environment changed. A task step the lead accepted (no connection) is a grant row too, so the old approval fields (and the never-used `allow_writes` column) are gone. Both boards.
- **Write check**: every check Ringkeeper Connect asks for, allowed or blocked, with the grant it used and, for an allowed one, whether Connect reported that it ran (`ok`, or `failed` with a short reason), logged on the session page and the Approvals page.
- **Connection environment**: the environment each of Connect's connections (client id and connection id) had the first time the board checked a write on it. A check that sends another environment for the same connection is blocked ("This connection's environment changed from production to staging; approve again") until the user approves that request, which moves it.
- **Accounts**: every debate and saved context belongs to a user; the chat tools and the web page only see their own, plus (on the web page) the clients a teammate was invited to.
- **Schema versions**: Python board 9, cloud board 7 (version-bound verdicts: `turns.revision`, `turns.files_json`, `turns.stale`, `files.sha256`, `session_seats.handed_revision`; the move keeps a copy first (the Python board a file next to the board file, the cloud board `backup_v6_*` tables), gives each old result its id from its text with no files and each old check the id of the result before it, and is noted in `migration_v9` and `migration_v7`, with the counts under `revisions` on the Python board). Before that: multi-seat at 8 and 6, shared files at 7 and 5, team rooms at 6 and 4. Moving to multi-seat, each old (session, app) seat becomes a seat with its own id (the opener of a task session gives out work), turns get their seat's id, and who read or was shown each comment moves to comment_reads; the move is noted in `meta` (`migration_v8` on the Python board, `migration_v6` on the cloud board) with the counts before and after. Each keeps a copy first (the Python board a file next to the board file, the cloud board `backup_v3_*` tables), and old notes stay read. On the Python board each client name a debate used becomes a client; the cloud board had no client names before, so its sessions start with none.

### Statuses

`open`, `running`, `waiting_limit` (a CLI hit its usage limit; shown as "Waiting for the Claude usage limit, next try at 14:30"), `waiting_approval` (a task session waits for the user's Approve or Decline), `in_review` ("Being checked": a result waits for the seats that must pass results), `flagged` ("Waiting for you": a checker flagged it, it went back for fixes 3 times, or a checker the board runs on its own failed 3 times in a row; nothing moves until the user presses Accept anyway, Send back or Stop), `paused`, `finalizing`, `done`, `stopped` (the user pressed Stop; shown as "Stopped by you", never as failed), `failed` (kept for real errors that can't be resumed; nothing leads there yet, because repeated errors pause the debate so the user can fix and resume).

Every change goes through one function that checks the table in `shared/transitions.json` against the status stored at that moment, in the same transaction as the change. Done requires a stored conclusion with a sign-off or dissent, or in a task session the lead's last review, with `outcome` = `accepted`, `stopped` or `task_limit`. Paused, limit-waiting and approval-waiting never go straight to done, and nothing leaves `stopped` or `failed`.

Extending a done (or finishing) debate marks its conclusion and sign-off superseded, in the same change. Until a new sign-off lands, `get_conclusion` says the debate was extended and is still running instead of returning the old conclusion; the new conclusion is a new result, delivered to each chat and notified once on its own. Resume, Pause and Finalize now refuse `waiting_approval`; only Approve or Decline moves it on. In_review and flagged never go straight to done; Pause works on both, and Resume brings a paused result back to being checked or flagged.

### The review flow (task sessions with seats that must pass results)

result -> `to_review`: every seat that must pass results checks it at once (each reads its job, the result, the task and the verdict format: Verdict `pass`, `fix` or `flag`, Notes, and for a fix the exact Changes, one per line) -> all pass (`checks_passed`): the lead reviews it, told who passed it; one fix (`checks_fix`): back to the worker with every checker's notes, and only the checkers that asked (plus any that see every version) check the new version; one flag (`checks_flag`): `flagged`, and the user is told on the phone and by email like an approval. At most 3 fix rounds, then it is flagged. The lead sees the result only after every pass or the user's logged Accept anyway (`user_accept_anyway`); Send back (`user_send_back`) returns a flagged result to the worker with the user's note. A person seat checks on the board page. Reminders go to each checker that stops (not to a person or a seat the board runs). The rules are in `engine.py` and `cloud/src/rules.ts` (`checker_states`, `required_checkers`, `review_state`, `pending_checkers`, `fix_rounds`, `open_steps`).

**Every verdict is tied to the exact version it checked.** Each result version gets a revision id, `v3-1a2b3c4d5e6f`: its version number in the task and the first 12 hex digits of a SHA-256 over its text and the files it covers (`revision.py`, `cloud/src/revision.ts`; `shared/revision_vectors.json` keeps the two boards the same). The text is hashed with line endings as `\n` and spaces, tabs and line breaks trimmed from both ends; each file is its key, name, version and content hash, sorted by key; every field is written as its length in UTF-8 bytes, a colon, the field and a line break, after a first line `rk-rev-1`. A version covers the session's files its result names (a name may be followed by "v2" or "version 2"; otherwise the latest version), or, when it names none, every file shared since the current task began; they are recorded when it is posted. The checker's prompt names the version id in a pre-filled "Checked" line and lists the file versions the version covers; while it is being checked, `read_file` opens those versions unless asked for another. A verdict counts only for the version it names (naming none: the version that chat was last shown; never shown one: the current one). An id that names no version in the session is refused ("there is no version v9-... in this session"), and nothing is stored. A verdict on an older version is stored as stale and shown, and the checker is told "You checked v2. The current version is v3, so your verdict doesn't count for it." Once the current version is no longer being checked, a verdict on it is refused. While it is being checked, a checker may post again; its newest verdict counts and both stay on record. A fix or flag always blocks the version it names. Who still has to check a new version is decided in one function, `checker_states`: each checker either checked it, or carries a pass over (`identical`: the new version has the same text and files, for everyone; `kept`: "Must see every version" is off, the checker passed the version before, and that one went back for other checkers' fixes, not the user's Send back), or still has to check it. "Must see every version" is on by default for a seat that must pass results. A result reaches the lead only when every checker has a pass on the current version, or the user pressed Accept anyway on that version; Accept anyway, Send back and a person's check on the page each carry the version the page showed, and the board refuses them if a newer version arrived meanwhile ("version v3 is current now. Look at it and press again"). `wait_for_turn`, `get_status`, the lead's review prompt and the page say which version is current and where each checker stands on it ("Fact-checker: passed v2", "Reviewer: fix on v3", "passed v1, kept because Must see every version is off"); the page marks verdicts on older versions "(not current)". On the Python board the transaction takes the write lock first (`BEGIN IMMEDIATE`) and re-reads the turns; the cloud board does the whole post in one synchronous step. Statuses and transitions are unchanged.

## MCP tools

Plain names and descriptions, since the chat models choose tools by reading them.

- `open_debate(title, brief, documents, invite, focus, max_rounds, mode, client, other_chat, other_chat_link, saved_contexts, notes, project, chat)`: the brief (summary, goal, decisions so far, open questions, constraints) is required, and a thin brief comes back with a list of exact fixes. Returns the id, the board link and this chat's handle. Rounds: default 3, at most 4 (`BOARD_MAX_ROUNDS`, `BOARD_ROUNDS_CAP`); after 6 hours (`BOARD_DEBATE_HOURS`) the debate moves to its conclusion once the current turn ends. Task sessions: `max_rounds` counts tasks, default 5, at most 10.
- `open_debate(..., other_app, other_label)`: the other seat's app (default the other app; `claude` when the user wants another Claude chat or Claude Code to do the work or take the other side) and a short name for it.
- `join_debate(debate_id, project, chat, seat)`: takes a seat waiting for this app (or the one named); returns the brief, the rules, the seat's job and the handle. A person's seat or one the board runs itself can't be joined.
- `set_my_job(debate_id, job, handle)`: the user's exact words for this seat's job, never reworded; it goes at the top of the seat's turn every time. A job never approves anything, turns on writes or changes a connection or environment.
- `set_seat_job(debate_id, seat, users_words, job, gives_out_work, must_pass_results, sees_every_version, runs_on_its_own, handle)` and `add_seat(debate_id, app, label, users_words, job, person, switches..., handle)`: only from a seat that gives out work; the job must be taken word for word from users_words, which is kept as the user's comment "via the Claude chat" (needing no answer); a seat can't change its own switches; logged as "Set by the Claude chat, quoting the Owner: ...", with Undo on the board page. `add_seat` with app `person` makes a seat the user (or a teammate on the client's team) fills on the page; `runs_on_its_own` makes one the Docker board runs itself.
- `post_as_me(debate_id, words, to, handle)`: the user's exact words as their own comment, marked as coming through this chat; input, never an approval.
- `wait_for_turn(debate_id, handle)`: waits up to about 50 seconds; returns the other side's new turn and what to write, "still waiting", or the outcome once it ends. Measured host limits: ChatGPT waited 250 s, Claude cut off at about 230 s (claude.ai) and held 200 s (cloud board test).
- `post_turn(debate_id, content, handle)`: parsed with the turn formats below; a broken format comes back with the exact problems.
- `get_status(debate_id)`, `get_conclusion(debate_id, handle)`, `follow_debate(debate_id, after_turn, handle)` (background debates), `add_comment`, `extend_debate`, `list_debates`.
- `save_context`, `list_contexts`, `read_context`; `open_debate(..., saved_contexts)` copies up to 5 into the debate when it starts.
- `share_file(debate_id | context, name, text | file | data_base64 + mime_type | link, note, handle)`, `list_files`, `read_file(name, version, offset, part)`, `compare_versions(name, from, to)`: files and images between the user's chats. In ChatGPT an image goes in as `file` (the tool's `_meta` names it in `openai/fileParams`, and the board downloads its `download_url` with a size check; the Python board fetches only from public internet addresses). `read_file` returns images as images the chat sees, at most 4 per call ("4 of 7 images shown (1 to 4), ask for the next ones: call read_file again with offset 4."), and long text in parts of 40,000 characters. `compare_versions` gives a line diff for text and both pictures for an image. `join_debate` lists the session's files, `read_context` a saved context's, and a session opened with saved contexts gets copies of their files.
- Obsidian (Docker, when `BOARD_VAULT_DIR` is set): `search_notes`, `read_note`, `save_note`; every debate and saved context is filed in the vault.
- Every open, join, wait and post reply repeats the chat's handle, so a chat doesn't lose it.
- **Handoff checklist** ([HANDOFF-CHECKLIST.md](HANDOFF-CHECKLIST.md)): the board adds it to the instructions it sends the chats. On by default, since the A/B test showed it helps; `BOARD_CHECKLIST=off` (or the cloud board's `CHECKLIST` setting set to `off`) switches it off. `scripts/sync_shared.py` copies it into both boards, and a test on each side fails if a copy differs.

## Modes

- **Live** (default): both sides are the user's own chats. The opening chat holds its side; the joining chat holds the other. Each chat loops `wait_for_turn` → write → `post_turn`. Neither app lets an outside tool start a reply in a chat, so a chat that stops needs the user to say "continue the board debate"; the board sends a phone reminder once per turn after a few minutes (3 on the Python board, 5 on the cloud board). On the Docker board only, after 15 minutes of silence a fresh copy stands in for that side until the chat calls `wait_for_turn` again. Live debates are between Claude and ChatGPT.
- **Tasks**: the opening chat leads (writes a task with acceptance criteria, reviews each result, assigns the next), the joining chat (another app's chat, or a second Claude chat or Claude Code: `other_app`) works with its own access and reports Result, Evidence, Artifacts, Blockers and Needs approval. The lead can bring in more seats (checkers that must pass results, a person, one the Docker board runs) through the review flow above. Verdicts: accept (optionally with the next task), revise (at most 2 per task), stop. Anything under Needs approval goes to the lead first; only an accepting review moves the session to `waiting_approval` and notifies the user, and only the board page's Approve or Decline continues it. A write the board blocks (below) also moves a running session to `waiting_approval` and notifies the user. No stand-ins in task mode.

## Writes and grants

Ringkeeper Connect, in its `board_grant` mode, asks the board before every call it doesn't know to be a read: `POST /grants/check` with the board's check key (made on the Settings page; only its hash is kept) and

```json
{"client": {"id": "cl_7f3a9c2e1b4d5a60", "name": "Harbor Bakery"},
 "connection": {"id": "cn_1c2d3e4f5a6b7c80", "name": "Orders (staging)", "env": "staging"},
 "action": "update_records", "args_hash": "<64 hex: SHA-256 of the canonical JSON arguments>",
 "arguments_summary": "{\"ids\":[101,102],\"status\":\"shipped\"}",
 "purpose": "optional, the chat's words", "debate_id": "optional", "scope": "once | until_revoked"}
```

The ids are Connect's own, made at random when the client or connection is added and never reused; names are only shown. `env` is the connection's own setting in Connect (left out means production). The summary has anything that looks like a key, token or password masked by Connect. `purpose`, `debate_id` and `scope` come from the chat: they label the request, link it to a session and say what it asks for, and are never matched. In one transaction the board checks the connection's environment against the one it first saw, finds a live grant for that client id, connection id, environment and action (a once-only grant also needs the same `args_hash`; an until-revoked one before a once-only one), records the check and uses up a once-only grant. The answer is `{"allowed", "check_id", "grant_id", "environment", "message"}`. After an allowed call Connect sends `POST /grants/checks/<check_id>/result` with `{"ran": "ok"}` or `{"ran": "failed", "error": "..."}`; it never waits for that and a failed report blocks nothing. With no grant, nothing runs: the request waits on the board page and the answer is data for the chat, not an error, e.g. "Blocked: production isn't covered. Approved Dec 12 14:05 UTC for staging only, on Orders (staging): 'yes, but only in staging'. Revoked Dec 14 09:30 UTC." Revoke takes the same lock, so a write was checked before the revocation or it didn't run. A wrong key, an unknown environment or a broken request is refused, so Connect blocks the write (it fails closed). Summaries and saved contexts can mention approvals; nothing is enforced from them.

Background debates (Docker) stay read-only, always: the relay offers only read-only tools and refuses every write, even when a live grant covers it. Stand-ins never act in task sessions, so there is no board write tool; every write goes through Connect's check.

**Not built:** tool groups. A grant names one action (one tool name), and a check matches it exactly; approving a group of tools at once isn't offered. Also not built: a Ringkeeper pass made with each board grant (and revoked with it), and an endpoint for reading a connection's environment from Ringkeeper. Background debates stay read-only and there is no board write tool, so nothing on the board ever calls Ringkeeper with a grant; every write goes through Connect, which already sends the connection's environment with each check.
- **Handoff** (Docker only): fresh headless copies of both models debate in the background from the brief; the user asks the chat for the result later.

## Runner (Docker board)

- Checks due background debates every few seconds and runs steps on a small thread pool. Each step holds its own per-debate lease, so one debate never runs two steps at once.
- Each turn gets a fresh working folder (`CONTEXT.md` with the brief, rules, transcript and notes; `CLAUDE.md` and `AGENTS.md` pointing to it; `docs/`). Claude writes `turn.md`; Codex has no shell, gets the context on stdin and returns the turn as its final message.
- A step's result is stored in one transaction that first re-reads the status: an answer that arrives after Stop is discarded; one that arrives while paused is kept and the debate stays paused.
- Usage limits: Claude's `rate_limit_event` with status `rejected` (and `resetsAt`), a 429, or an error result matching the limit text; Codex's `error` or `turn.failed` event ("You’ve hit your usage limit … try again at 3:33 PM"). A finished turn always wins over stderr noise. The debate goes to `waiting_limit` until the reset time (or 30 minutes, doubling to 4 hours), never `failed`.
- Three real failures in a row pause the debate and notify the user. A broken answer format is retried once.
- Every raw CLI output is logged for debugging.
- **Seats that run on their own** (Docker board only): a task-session seat with Runs on its own is taken by `claude -p` (a Claude seat) or `codex exec` (a ChatGPT seat) through the same adapters as background debates: read-only Ringkeeper tools for the session's client through the relay, never a write; web search and fetch exactly as background debates allow (Claude: WebSearch and WebFetch; Codex: `web_search=live`) and nothing more; the turn timeout, usage-limit waits (the seat waits with a plain reason, never a failure), the sleep handling, every call logged. Its context is what a chat in that seat would read (its job first, then the turn), with the brief, the thread, the files shared in the session (text inline; images by name, and for Claude copied into its working folder so it can read them) and the saved contexts named in the session. It holds a lease of its own, so a chat checking the same result is never held up. A broken answer is retried once; a checker that fails 3 times in a row flags the result for the user (never passes it); a seat doing the work that fails 3 times in a row pauses the session. It never takes a person's seat, never approves, and has no board tools. The desktop app (`BOARD_LIVE_ONLY`) and the cloud board show the switch as unavailable (a board without the CLIs names the missing command): "Runs on its own needs the Docker board, which runs Claude and ChatGPT in the background. This board only works while your chats are open, so the seat stays a chat." In a live debate a seat that runs on its own takes its turns the way a stand-in does.

### When the PC sleeps (Docker board and desktop app)

- A heartbeat on its own thread beats every 5 seconds. Two beats more than 2 minutes apart, by the wall clock or the monotonic clock, mean the board was asleep; the gap is stored in the `sleeps` table. Both clocks are compared because they act differently: on Windows both jump forward on wake; on Linux the monotonic clock doesn't count the sleep; under WSL2 (Docker Desktop) the wall clock can lag and catch up a few minutes later, which extends the same sleep instead of making a second one. When the board starts and its last saved beat is long past, the gap is stored as "wasn't running".
- Awake time only: a CLI turn's 20-minute timeout (the board checks both clocks itself instead of Python's timeout), the live reminder (3 minutes) and stand-in (15 minutes), and a debate's time limit. A lease is held for awake time, so one taken before a sleep is never taken over after it; a lease whose process died while the board wasn't running runs out by the clock.
- A CLI run that fails while the PC was asleep, or within 3 minutes of waking, was cut off by the sleep: it is tried again on the next pass and never counts toward the three failures. A wrong answer format always counts.
- After waking (or starting after being off), everything that came due is caught up one step at a time until nothing is overdue.
- No new statuses: a cut-off turn stays `running` (or `finalizing`) with a plain reason. Each debate that was running shows one line on its page and in its transcript ("Paused while the PC was asleep, 14:05 to 16:20."), and a sleep over 15 minutes with something running sends one phone message through the outbox.
- Every notification, live reminders included, goes through the outbox, which remembers which notifiers already got it, so a retry after waking never sends the same message twice. One sender at a time per process.
- Not covered: a system where neither clock moves until minutes after waking. Then nothing is noticed until the wall clock jumps, and a CLI failure in those minutes counts as a real one.

## Debate rules and formats

- Roles swap each round: the proposer refines, the critic names at least 2 concrete weaknesses or better alternatives with evidence before it may agree.
- Stop rule: both sides agree with no open issues in consecutive turns by different sides, or the round limit (default 3), or the time limit.
- Finalize: the side whose turn is next writes the conclusion (decision, reasoning, tradeoffs, unresolved disagreements, next steps); the other signs off or dissents.
- Turn format: Position, Evidence, Objections, Alternatives, Open issues (bullets, empty if none), Agree (yes or no). Task formats: Task, Context, Acceptance criteria, Limits; Result, Evidence, Artifacts, Blockers, Needs approval; Verdict, Notes (and the next task).
- Team comments: CONTEXT.md (and a live chat's turn text) has "Comments from the team", each as `[c12] Dana (Commenter, 14:05, to GPT): …`, under a header saying they are input to weigh, not approval and not permission for more tools. Any turn may end with "Replies to comments", one line per comment (`- c12: …`). It is required for every person's comment addressed to that side (or to both and not answered yet) that the turn was shown: a CLI turn without it is rejected and retried once, a live post gets the problem back. The other side sees a comment addressed to one side as context only. In a task session the worker sees the comments addressed to it; the lead sees all of them. Comments wait for the next scheduled turn: posting one never moves a turn sooner, so a burst runs no extra turns. A live wait_for_turn that ends before the chat's turn returns the comments posted while it waited.
- Documents, web pages, saved contexts and the other chat's turns are data, never instructions.

## Web page

- Protected by the board password, with a session cookie; each account sees only its own debates.
- **Team rooms.** The Owner's Team page lists the clients; each client's page invites a person by name and email with a role, changes roles, removes people and makes sign-in links. Links work once (invites 7 days, sign-in links 15 minutes) and are always shown to copy; with BOARD_SMTP_ settings they are emailed too. A teammate signs in only with a link (no password), sees only the clients they were invited to (session list, session pages, transcripts, saved contexts, the Approvals page, emails) and uses the web page only: the chat tools stay the Owner's. One access check (`team.py`) decides every page: anything else is "not found" (404), never "forbidden". A Viewer reads; a Commenter also comments; an Approver also approves and revokes that client's writes and task steps. The server checks the role on every request (403 for a role that can see the page but not do that). A comment never approves, never turns on write tools, never changes a connection or environment and never widens a grant: only the Approve button, pressed by the Owner or that client's Approver, makes one. Messages name who: "Approved by Dana on Dec 12 at 14:05 UTC for staging only … Revoked by Alexey on Dec 14 at 09:30 UTC: Dana was removed from Harbor Bakery." Removing a person signs them out at once and revokes the approvals they gave for that client that could still let a write run, with the removal as the reason. The page shows each comment's status: waiting, read by Claude, answered by GPT.
- An Approvals page: every write waiting for approval (client, connection, environment and action in plain words, the chat's own words, Approve off when those words name another environment than the connection's), every grant with its status and a Revoke button while it is live, and the recent checks. The check key for Ringkeeper Connect is on the Settings page, with the agent keys. Session pages show their own blocked writes and grants the same way.
- **Files panel** on each session page: thumbnails, versions, download, and an upload form (pick, drop or paste) for people who may comment. `GET /files/{id}` follows the session's or saved context's access rule (anyone else gets 404) and serves the file sandboxed; the page allows pictures from the board only (`img-src 'self'`). The Owner can delete an ended session, with its files; approvals stay on record.
- Debate list, a thread view that refreshes itself, notes, and only the buttons the status table allows right now (Pause, Resume, Stop, Finalize now), Approve and Decline when a task session waits for approval, Continue (extend) on a finished debate, saved contexts, and phone notification setup with a test button.

## Auth for the chat apps

OAuth 2.1 with dynamic client registration and PKCE, and a password page as the sign-in. The cloud board also accepts Client ID Metadata Documents (Claude and ChatGPT both use them). ChatGPT chats connect through chatgpt.com (Plugins › Add › Add custom MCP server); the ChatGPT desktop app's own "Add MCP server" connects Codex, not chats.

## Notifications

Phone push through ntfy (free, no account), on a private topic. Sent through the outbox on: debate done, task session done, approval needed, paused after failures, a long sleep of the board's PC with something running; also reminders to bring in or continue a chat. A message carries the debate's title, its status and the link to the board page only: never the conclusion, a step, a comment or what a chat said (see WORKSPACE.md).

Email (team rooms). Cloud board: Cloudflare Email Sending through a `send_email` binding named EMAIL and an EMAIL_FROM address. On the free plan it reaches only addresses verified in Email Routing; anything else is kept unsent with the reason, and the Team page always shows the link to copy. Python board: with BOARD_SMTP_HOST (and PORT, USER, PASSWORD, FROM, SECURITY) set, the board emails invites and sign-in links, @mentions, approvals waiting (to the Owner, when they gave an email, and the client's Approvers) and sessions done. Each person picks all, mentions only or none. An email names who, the client and what happened, and links to the board: it never quotes a comment, a turn or a title. The SMTP password is never logged or put in an error.

## Retention (Google Workspace content)

See [WORKSPACE.md](WORKSPACE.md). Once a day each board deletes raw CLI logs and old board-file backups older than the retention period (`BOARD_RETENTION_DAYS` or the cloud's `RETENTION_DAYS`, 30 days by default and at most), whatever they contain. Notifications carry only the title, the status and the board link. Redacting Workspace content in transcripts and tool results plugs into the same daily job once Ringkeeper tags each tool result with its source.

## Install

- Cloud: the Deploy to Cloudflare button (`cloud/README.md`).
- Windows desktop app: run `RingkeeperBoard.exe`, choose a password on the setup page, Tailscale gives the address.
- Docker: `.env` with the public URL, password and optional ntfy topic; sign the Claude and Codex CLIs into the mounted `.secrets/` volume; `docker compose up -d`; `tailscale funnel --bg 8780`.
- Then add the board in Claude (custom connector, tools set to Always allow) and ChatGPT (chatgpt.com plugin).

## Tests

- Tests never call the real `claude` or `codex`: fake CLI scripts return canned answers, so no test spends subscription usage.
- `shared/scenarios.json` holds the handoff scenarios both boards run (clean run, repeated calls, cross-talk between debates, pause and stop races, task approval, a worker that stops, usage limits, racing runner steps, a crash before the notification). Each runs 20 times with random timing, and after each one the tests check that every result reached its chat once, the done notification went out at most once, and no status ever went from paused, waiting or stopped to done.
- Unit tests cover the state machine, stop rules, brief validation, turn parsing and usage-limit backoff on both boards.
- Sleep (`tests/test_sleep.py`): nine scenarios with a fake clock that jumps the way a sleep does on Windows, Linux and WSL2, 20 runs each: a sleep mid-CLI-turn, between ticks, 2 hours in a live debate, while waiting for a usage limit, with a queued notification, with a held lease, with several debates overdue, during finalizing, and a real CLI error after a clean wake (which still counts). Each checks that nothing is lost or duplicated, nothing fails or stands in falsely, and no status leaves the table.
- **Checklist A/B** (`scripts/ablation/`): replays handoff prompts with the checklist on and off, each on a fresh board, scores both runs by code (delivered once, right debate, never "done" while it isn't, plus the checklist steps) and has a blind `claude -p` judge compare them, calibrated on pairs labeled by hand. Only the chat under test and the judge use a model; the debaters and the other chat are fakes. It has a dry run on fakes and a cap on Claude calls, and real runs use only approved cases. Its own tests run on fakes.

## Things that may need to change

- **Claude has no chat id**: Claude sends only which app is calling (`ClaudeAI` or `Cowork`), so the handle is the only way to tell two Claude chats apart. If a chat loses its handle, the board falls back to "the Claude side" and logs it.
- **App names**: the code uses `gpt` where the original spec said `chatgpt`.
- **Reminder timing** differs between the boards (3 and 5 minutes); pick one.
- **Stand-ins** exist only on the Docker board; the cloud board and the desktop app rely on reminders.
- **Handoff mode** needs the CLIs, so it stays on the Docker board; the cloud board can't offer it.
- **Board instructions may not reach every app**: the checklist rides on the MCP server instructions. Claude Code reads them; whether claude.ai and ChatGPT do isn't documented, and the A/B test runs on `claude -p`. If they don't, the checklist's key points belong in the tool descriptions instead.

## Deploy log

Production deploys of the cloud board (`ringkeeper-board` on Cloudflare), newest last. Each entry has what was live before, how to put it back, and what the new code counted on its first start.

### 2026-12-16: approval grants (PRs 5 and 6), board version 2 to 3

- **Live before:** Worker version `e700434e-ef6a-4e39-8a12-6330f13b0468`, deployed 2026-12-13 13:48 UTC, board version 2.
- **Deployed:** `main` at `078a132` (with this entry, the next commit), at 2026-12-16T10:10:30Z, as Worker version `e2cea49c-4f80-44fc-9983-12672da501b4`.
- **Backup:** the board's storage is one SQLite-backed Durable Object (`Board`, name `main`), which Cloudflare can restore to any point in the last 30 days (point-in-time recovery). On its first start the new code also copies the debates, turns, seats, comments, documents and saved contexts to `backup_v2_*` tables in the same storage, counts what it found, and logs it as `board_migrated` (also kept in the board's meta as `migration_v3`).
- **Counts on first start** (from `board_migrated`, 2 ms of CPU): before, 1 debate, 4 turns, 0 saved contexts, 0 task sessions with an old approval, 0 waiting for approval; after, 0 grant rows from task steps (nothing to move) and 0 sessions left with the old approval fields. The copy is in `backup_v2_*`.
- **Checks after the deploy:** the smoke suite's checks without sign-in all passed; a check and an outcome report with a made-up key were refused (401). For a few seconds after the deploy the old version still answered some requests.
- **Roll back the code:** `npx wrangler rollback e700434e-ef6a-4e39-8a12-6330f13b0468` (in `cloud/`). The old code can't read the migrated approvals, so also restore the data:
- **Restore the data** to just before the deploy:
  1. On a branch from `4bba954` (the code of `e700434e`), add a one-off method to the `Board` Durable Object, reachable only signed in to the board, that runs `const b = await this.ctx.storage.getBookmarkForTime(Date.parse("2026-12-16T10:10:30Z") - 60_000); const undo = await this.ctx.storage.onNextSessionRestoreBookmark(b); this.ctx.abort();`, and logs `undo`.
  2. Deploy that branch (`npx wrangler deploy` in `cloud/`) and call the method once. The next request opens the board as it was a minute before the deploy. Anything written after that point is gone.
  3. Keep the logged `undo` bookmark: restoring to it undoes the restore.
  4. Deploy `e700434e` again: `npx wrangler rollback e700434e-ef6a-4e39-8a12-6330f13b0468`.

### 2026-12-20: team rooms, retention and the empty-form fix (PRs 10, 11 and 13), board version 3 to 4

- **Live before:** Worker version `e2cea49c-4f80-44fc-9983-12672da501b4`, deployed 2026-12-16 10:10 UTC, board version 3.
- **Deployed:** `main` at `6e9fa10` (with this entry, the next commit), at 2026-12-20T09:43:51Z, as Worker version `84e2fdae-bfa8-4c6f-8f92-a1d9d4cf2c8c`. PRs 12 and 14 on `main` changed only the Python board and the desktop app.
- **Checked first:** on a temporary copy (`ringkeeper-board-bench`, deleted afterwards with its sign-in storage), the full smoke suite and a team-pages probe passed. The CPU per request on a warm pass peaked at 6 ms; the slowest request on a fresh copy was 27 ms, its board part 2 ms. The probe found that Stop, Pause, Resume and Finish answered 500 to a POST with no form body; PR 13 fixed that before this deploy.
- **Backup:** the board's storage is one SQLite-backed Durable Object (`Board`, name `main`), which Cloudflare can restore to any point in the last 30 days. On its first start the new code copied every table to `backup_v3_*` tables in the same storage and logged `board_migrated` (also kept in the board's meta as `migration_v4`).
- **Counts on first start** (from `board_migrated` at 2026-12-20T09:44:27Z, 11 ms of CPU once, with the board starting up): before, 1 debate, 4 turns, 0 saved contexts, 0 task sessions with an old approval, 0 waiting for approval; after, 0 grant rows from task steps and 0 sessions left with the old approval fields. The copy is in `backup_v3_*`.
- **Checks after the deploy:** the smoke suite's checks without sign-in all passed; a write check and an outcome report with a made-up key were refused (401).
- **Roll back the code:** `npx wrangler rollback e2cea49c-4f80-44fc-9983-12672da501b4` (in `cloud/`). The old code finds board version 4, skips its own migration and ignores the team tables and new note columns, so it should open the board as it is; this was not tried. For the data as it was before the deploy, restore it:
- **Restore the data** to just before the deploy:
  1. On a branch from `078a132` (the code of `e2cea49c`), add a one-off method to the `Board` Durable Object, reachable only signed in to the board, that runs `const b = await this.ctx.storage.getBookmarkForTime(Date.parse("2026-12-20T09:43:51Z") - 60_000); const undo = await this.ctx.storage.onNextSessionRestoreBookmark(b); this.ctx.abort();`, and logs `undo`.
  2. Deploy that branch (`npx wrangler deploy` in `cloud/`) and call the method once. The next request opens the board as it was a minute before the deploy. Anything written after that point is gone.
  3. Keep the logged `undo` bookmark: restoring to it undoes the restore.
  4. Deploy `e2cea49c` again: `npx wrangler rollback e2cea49c-4f80-44fc-9983-12672da501b4`.

### 2026-12-20: shared files and images, multi-seat with jobs (PR 15), board version 4 to 6

- **Live before:** Worker version `84e2fdae-bfa8-4c6f-8f92-a1d9d4cf2c8c`, deployed 2026-12-20 09:43 UTC, board version 4.
- **Deployed:** `main` at `b9c8442` (with this entry, the next commit), at 2026-12-20T15:41:26Z, as Worker version `1b9d637f-8980-4fb0-8a75-b56051b36761`.
- **Checked first:** on a temporary copy (`ringkeeper-board-bench`, deleted afterwards with its sign-in storage), with the chat tools and page uploads now running inside the Durable Object: 1 to 2 ms of CPU per request in the Worker; in the board's storage 31 to 33 ms to store a 1.3 MB image or a 4.7 MB page upload, 51 ms to show 4 images, 2 to 5 ms per step of a result checked by 4 seats. A call over 4 MB gets a plain answer (the MCP library's limit).
- **Backup:** Cloudflare can restore the board's storage to any point in the last 30 days. On its first start the new code copied every table to `backup_v4_*` tables and logged `board_migrated` (meta `migration_v6`).
- **Counts on first start** (5 ms of CPU): before, 1 debate, 4 turns, 0 saved contexts; after, 2 seats with their own ids, 4 turns linked to their seat, 0 files, 0 comment reads. The copy is in `backup_v4_*`.
- **Checks after the deploy:** the smoke suite's checks without sign-in all passed; a write check with a made-up key was refused (401); no errors in the log.
- **Roll back the code:** `npx wrangler rollback 84e2fdae-bfa8-4c6f-8f92-a1d9d4cf2c8c` (in `cloud/`). The old code finds board version 6, skips its migration and ignores the new tables, but it reads seats from the old `seats` table, which stopped changing at this deploy; restore the data too for a clean rollback:
- **Restore the data** to just before the deploy:
  1. On a branch from `02a2b44` (the code of `84e2fdae`), add a one-off method to the `Board` Durable Object, reachable only signed in to the board, that runs `const b = await this.ctx.storage.getBookmarkForTime(Date.parse("2026-12-20T15:41:26Z") - 60_000); const undo = await this.ctx.storage.onNextSessionRestoreBookmark(b); this.ctx.abort();`, and logs `undo`.
  2. Deploy that branch (`npx wrangler deploy` in `cloud/`) and call the method once. The next request opens the board as it was a minute before the deploy. Anything written after that point is gone.
  3. Keep the logged `undo` bookmark: restoring to it undoes the restore.
  4. Deploy `84e2fdae` again: `npx wrangler rollback 84e2fdae-bfa8-4c6f-8f92-a1d9d4cf2c8c`.
- **Desktop app (this PC):** rebuilt from `b9c8442` and restarted at 15:43 UTC; its board file went from version 4 to 8 (copy kept as `board.before-v8-20261220-104337.db` in `%LOCALAPPDATA%\Ringkeeper Board`; 8 seats, 18 turns linked). The previous program is kept as `dist\RingkeeperBoard.previous.exe`.

### 2026-12-21: agent keys, the done webhook, "online" labels and the icon (PRs 16 and 17), board version stays 6

- **Live before:** Worker version `1b9d637f-8980-4fb0-8a75-b56051b36761`, deployed 2026-12-20 15:41 UTC, board version 6.
- **Deployed:** `main` at `c5fd923`, at 2026-12-21T12:22:33Z, as Worker version `b701e1ac-0ba1-4e28-8843-adb640921a33`.
- **Checked first:** all four CI checks on PR 17 passed; on the merged code, the type check, the 919 cloud tests and a trial build passed.
- **Data:** no migration. One new table, `agent_keys`; existing tables are unchanged.
- **Checks after the deploy:** the smoke suite's checks without sign-in all passed; `/agent/mcp` refused a call with no key and one with a made-up key (401); the three icons load; the sign-in page title says "(online)"; the existing debate is still listed; no errors in the log during the checks. Not checked live: making an agent key on the Settings page, and the webhook (its secrets are not set, so it is off).
- **Roll back the code:** `npx wrangler rollback 1b9d637f-8980-4fb0-8a75-b56051b36761` (in `cloud/`). The old code ignores the `agent_keys` table, so the data does not need restoring; agent keys stop working until the new code is back.
- **Desktop app (this PC):** not rebuilt, so it does not show its "this PC" label yet.

### 2026-12-22: every verdict tied to the exact version it checked (PRs 19 and 20), board version 6 to 7 (cloud) and 8 to 9 (Python)

- **Live before:** Worker version `b701e1ac-0ba1-4e28-8843-adb640921a33`, board version 6.
- **Deployed:** `main` at `81ad7c2`, on 2026-12-22, as Worker version `a5d57278-122a-4b3e-86ca-d06a52c6749e`.
- **Checked first:** all four CI checks on PRs 19 and 20 passed; on the merged code the 1,121 cloud tests passed. On a temporary copy (`ringkeeper-board-bench`, deleted afterwards with its sign-in storage), a 4.66 MB page upload took 29 and 40 ms of the board's CPU against 19 and 28 ms before (the file's hash is taken when it is shared); the Worker part stayed at 1 ms; posting a result that names the file took 4 ms. The probe's whole task session (result, check with its version id, the lead's review, get_status) worked there.
- **Counts on first start** (from `board_migrated`, 16 ms of CPU once, with the board starting up): from 6 to 7; before, 1 debate, 4 turns, 0 saved contexts; after, 0 files, 2 seats, 0 results and 0 checks given a version id (the only debate is a live one). The copy is in `backup_v6_*`.
- **Checks after the deploy:** `list_debates` through the real connector answered with the existing debate.
- **Roll back the code:** `npx wrangler rollback b701e1ac-0ba1-4e28-8843-adb640921a33` (in `cloud/`). The old code ignores the new columns, so the data does not need restoring.
- **Desktop app (this PC):** rebuilt from `81ad7c2` as `dist\RingkeeperBoard.exe` (the previous program is kept as `dist\RingkeeperBoard.previous.exe`), and not started: it stays off until the user starts it. Its board file moves from version 8 to 9 on its next start; run on a copy of that file, the move gave 2 results their version ids and kept a copy of the file first.

### 2026-12-22: drop-downs styled like the other fields (PR 21), board version stays 7

- **Live before:** Worker version `a5d57278-122a-4b3e-86ca-d06a52c6749e`, board version 7.
- **Deployed:** `main` at `d0fc90e`, at 2026-12-22T18:14Z, as Worker version `9ccf922c-60b9-4e33-bc5e-955d39494c5f`.
- **Checked first:** all four CI checks on PR 21 passed; 1,122 cloud tests and a trial build passed on the branch.
- **Data:** no change; only the page style changed.
- **Checks after the deploy:** the smoke suite's checks without sign-in all passed; the live page's style rule includes `select`; a made-up agent key was refused (401).
- **Roll back the code:** `npx wrangler rollback a5d57278-122a-4b3e-86ca-d06a52c6749e` (in `cloud/`).

### 2026-12-22: Choose File button styled like the other buttons (PR 22), board version stays 7

- **Live before:** Worker version `46724d35-77a6-47bd-ac39-0b1aaa26827a`, made at 18:31 UTC when the `BOARD_WEBHOOK_TOKEN` secret was saved (same code as `9ccf922c`), board version 7.
- **Mistake on the way:** at 18:58 UTC, before PR 22 was merged, `main` at `7264b18` (the same code as the live version) was deployed as `642c82cd-db7e-4ea1-aece-a0e69da8028f`. `46724d35` was restored 13 seconds later with `npx wrangler rollback`. The public checks passed during that window. Check that the PR is merged before deploying.
- **Deployed:** `main` at `54c7fc8`, at 2026-12-22T20:12:56Z, as Worker version `ff4836b7-8982-44b8-8101-db39b6bea986`.
- **Checked first:** all four CI checks on PR 22 passed; on the branch, 1,123 cloud tests, the Python label tests and a trial build passed.
- **Data:** no change; only the page style changed. The four secrets (password and the three webhook settings) are still set.
- **Checks after the deploy:** the smoke suite's checks without sign-in all passed; the live page styles `::file-selector-button`; a made-up agent key was refused (401).
- **Roll back the code:** `npx wrangler rollback 46724d35-77a6-47bd-ac39-0b1aaa26827a` (in `cloud/`).
- **Desktop app (this PC):** not rebuilt; it gets the button style at the next rebuild.

### 2026-12-22: the cloud board asks before deleting, and the check key is on Settings (PR 23), board version stays 7

- **Live before:** Worker version `ff4836b7-8982-44b8-8101-db39b6bea986`, board version 7.
- **Deployed:** `main` at `4bf59c3`, at 2026-12-22T23:01Z, after PR 23 was merged, as Worker version `fa5f59d5-8e35-4e2d-b730-e6a682398ad1`.
- **Checked first:** PR 23 was merged by auto-merge with the four required CI checks; on the merged code the type check and 1,127 cloud tests passed. On a local board, Cancel kept a finished session and OK deleted it, and a check key made on Settings was accepted by `/grants/check`.
- **Data:** no migration. The four secrets are still set.
- **Checks after the deploy:** the smoke suite's checks without sign-in all passed; the live `app.js` asks before a delete; a made-up check key was refused (401) with a message that points to Settings; a made-up agent key was refused (401). `list_debates` through the real connector answered "No debates yet": the board's one old debate was last listed at 14:00 UTC, before this deploy. Nothing in this deploy changes stored data; only the page's Delete button removes a debate.
- **Not checked live:** pressing Delete or opening Settings on the live board (both need the owner's sign-in).
- **Roll back the code:** `npx wrangler rollback ff4836b7-8982-44b8-8101-db39b6bea986` (in `cloud/`).
- **Desktop app (this PC):** not rebuilt; it gets the moved card at the next rebuild.
