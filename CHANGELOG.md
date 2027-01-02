# Changelog

## Publish without waiting for you (January 2027)

All boards.

- **Decide without me**, a button on the session page: the chat that leads checks each version and approves publishing it, so the chats put it live and go on by themselves. You get a message each time, and the record says the lead approved it. **Ask me again** turns it off. Settings has the same choice for new task sessions.
- Money, messages to people, deleting, access, real data and writes to clients' systems still wait for you. So do a request that mixes publishing with something else, and the next publish after one that didn't work. You are told when the lead stops a task.
- **The Approvals page shows what you approved in your sessions**, such as publishing, and what waits there. Before, it listed only writes through Ringkeeper Connect and project actions, so it looked empty.
- No board version change. Sessions that already run stay as they are until you press the button.

## Choose who can direct each seat (December 2026)

All boards.

- **Who can direct this seat**, per seat, on the session page: everyone in the session, you and Approvers, only you, or people you pick by name. New task sessions start with you and Approvers, new debates with everyone. Sessions from before keep everyone.
- **Held messages**: a comment from someone who can't direct a seat never reaches it. It stays on the page with the reason, the page counts them, and **Send it on** passes one to the seat with both names. The board checks when a message is posted and again before it is delivered. Directing is never approval.
- A teammate's files, and the words an Approver writes with a decision, follow the same rule. The Obsidian copy leaves out what any seat may not read.
- By talking, a chat can only make a seat stricter (`who_can_direct` in `set_my_job` and `set_seat_job`); letting more people in is done on the page. Each change is logged in the session.
- **Tags match seat names**: `@code` reaches the Claude Code seat. A tag that matches nobody is refused with the ones that work, instead of going to everyone.
- `list_files`, `read_file` and `compare_versions` take the chat's handle. Without one they show only files every seat may see.
- Fixed: on a phone, the session page was wider than the screen.
- Board file version 10 on the Python board (a copy of the old file is kept first), 8 on the cloud board.

## The worker: a seat that works by itself (December 2026)

All boards.

- **`board worker`**: a program on your own computer works a Claude seat of a task session with Claude Code, in one folder you pick, on your own login. It keeps one conversation from task to task and survives a restart, a lost connection, a usage limit and the same task arriving twice. `uv run python scripts/worker_practice.py` shows it with nothing real.
- **Run it with the worker on my computer** on the session page makes the key: one seat of one session, never the lead's, shown once, kept only as a hash. The page and the lead see what the worker is doing, or that its computer may be off.
- **Agent keys must say which seat they hold.** An agent signed in with an agent key now has to pass its handle to wait, post, change a job, add a seat or post your words. Without one it could pass for your own lead chat.
- Fixed on the cloud board: changing a seat's job or switches saved the change and then showed an error.
- No board version change: the worker gets two new tables, and nothing existing moves.

## Which board is which (December 2026)

All boards.

- Each board says which one it is, on every page and in the name the chat apps see. The cloud board is **Ringkeeper Board (online)**, and its connect page asks to connect "your online Ringkeeper Board". The desktop app is **Ringkeeper Board (this PC)**. A Docker board takes a label from `BOARD_LABEL` and has none by default.
- **The online board comes first.** When both are connected, the desktop app tells the chats it only works while the PC is on, so they open new debates on the online board unless you ask for the board on your PC. The online board says it is always on. Both say that debate ids belong to one board.
- The cloud board has the board's icon in the browser tab and on a phone's home screen, like the Python board.
- The cloud board's drop-downs (the agent key's side, people's roles on the Team page) now look like its other fields instead of the browser's default.
- The Choose File button on the Files card looks like the board's other buttons, on the cloud and desktop boards.
- The cloud board asks before it deletes a session or a saved context, or removes a person from a team, like the desktop and Docker boards.
- The check key for Ringkeeper Connect moved from the Approvals page to Settings, next to the agent keys. Your current key keeps working.

## Always-on agents on the cloud board (December 2026)

The cloud board catches up with the Python board's always-on agents.

- **Agent keys** under Settings › Agent keys (the Owner only): each plays one side, is shown once, is kept only as a hash and works until revoked.
- **`/agent/mcp`**: the same tools, signed in with an agent key instead of the chat apps' sign-in. `/mcp` is unchanged.
- **Done webhook**: the secrets `BOARD_WEBHOOK_URL` (an `https://` address), `BOARD_WEBHOOK_TOKEN` and `BOARD_WEBHOOK_FIELDS`, in the same shape as the Python board's. Title, status, id and link only; tried again for about a day. The Settings page shows where it goes and how the last one went, never the token.
- No board version change: the keys get a new table, and nothing existing moves.

## Seats with jobs in your words (December 2026)

Both boards (the cloud board first, then the Python board, the desktop app included).

- **More seats per task session** (four by default, `MAX_SEATS`; `BOARD_MAX_SEATS` on the Python board), each with its own id. This Claude chat can lead while another Claude chat or Claude Code works (`open_debate` `other_app`, `join_debate` `seat`). Sessions from before carry on unchanged.
- **Jobs in your words**: `set_my_job`, and from the lead `set_seat_job` and `add_seat`, always quoting you, logged with an Undo on the session page. `post_as_me` posts your exact words as your comment. A job never approves anything or changes access.
- **The review flow**: seats that must pass results check each result at once; a fix goes back with every checker's notes; a flag, or three fix rounds, waits for you ("Waiting for you") with Accept anyway and Send back on the page. A person seat checks on the page.
- **Runs on its own** (Docker board only): a checker run by `claude -p` or `codex exec` with the background debates' safety setup. The cloud board and the desktop app show it as unavailable, with the reason.
- Board file version 8 on the Python board (a copy of the old file is kept first), 6 on the cloud board.

## Shared files and images (December 2026)

Both boards (the cloud board first, then the Python board, the desktop app included).

- **`share_file`, `list_files`, `read_file`, `compare_versions`**: a chat puts an image, a spec, a draft or a Google file's link in a session or saved context, and the user's other chats read it. Images come back as images the chat sees, at most 4 per call. Every version of a name is kept.
- **ChatGPT images** go in as a file input (`openai/fileParams`); other chats can send base64. Images are recognised by their bytes, and an SVG is cleaned of scripts and external links. Google files are kept as a link only.
- **Limits**: 5 MB per image and 1 GB in all (`BOARD_MAX_IMAGE_MB`, `BOARD_MAX_FILES_MB`; `MAX_IMAGE_MB`, `MAX_FILES_MB` on the cloud board), 1 MB per text file.
- **Files panel** on the session page (thumbnails, versions, download, drop or paste to add), and the Owner can delete a finished session with its files.
- Board file version 7 on the Python board (a copy of the old file is kept first), 5 on the cloud board.

## Always-on agents (December 2026)

Python board (Docker and desktop app). The cloud board is unchanged.

- **Agent keys** on the Settings page: for an always-on agent such as OpenClaw that can't open the chat apps' sign-in page. Each key plays one side (Claude or ChatGPT), is shown once, is kept only as a hash, and works until revoked.
- **`/agent/mcp`**: the same tools, with every call standing on its own and each answer one plain response, so a reconnect or a board restart never breaks an agent's loop. `/mcp`, where Claude and ChatGPT connect, is unchanged.
- **Done webhook** (`BOARD_WEBHOOK_URL`, `BOARD_WEBHOOK_TOKEN`, `BOARD_WEBHOOK_FIELDS`): one POST when a debate or task session is done, in a shape OpenClaw's `/hooks/agent` accepts. Title, status, debate id and link only. Retried with the other notifications, dropped after 24 tries.
- **Done webhook on the desktop app**: the same three settings, as `webhook_url`, `webhook_token` and `webhook_fields` in `desktop.json`. A wrong value stops the board at start with a message saying what to fix.

## Google Workspace retention, first part (December 2026)

Both boards. See docs/WORKSPACE.md.

- **Daily clean-up**: raw CLI logs and the board's old backup copies are deleted after the retention period (30 days, or less with `BOARD_RETENTION_DAYS` / `RETENTION_DAYS`), whatever they contain.
- **Notifications** carry only the title, the status and the board link: no conclusion, step, comment or chat text.
- **Coming next**: Workspace content in transcripts and tool results is redacted after 30 days once Ringkeeper tags each tool result with its source; the daily job is ready for it.

## Team rooms (December 2026)

Bring teammates into a client's sessions on the board page. Python board (Docker and desktop app) and cloud board.

- **Team page** (Owner only): add clients, invite people by email with a role per client (Viewer, Commenter, Approver), change roles, remove people, make sign-in links. Links work once: invites for 7 days, sign-in links for 15 minutes. Teammates use the web page only.
- **Access**: one check decides every page. A teammate sees only the clients they were invited to; anything else is "not found". Access comes only from memberships on the board's own client, never from Ringkeeper Connect's client id.
- **Comments with tags**: `@claude`, `@gpt`, `@bots` (or no tag) choose the side; `@name` emails a teammate. The models get "Comments from the team" and the addressed side must answer under "Replies to comments". The page shows waiting, read by Claude, answered by GPT. A live wait returns comments posted while it waited. A burst of comments never runs extra turns.
- **Approvals by teammates**: the Owner or a client's Approver can approve and revoke; a comment never approves anything. Messages say "Approved by Dana on Dec 12 at 14:05 UTC". Removing someone signs them out and revokes their approvals, quoting the removal.
- **Email**: invites, sign-in links, @mentions, approvals waiting and sessions done, per person (all, mentions only or none). Python board: any SMTP server (`BOARD_SMTP_*`). Cloud board: Cloudflare Email Sending, to addresses verified in Email Routing. Emails never quote a session.
- **Schema**: Python board version 6, cloud board version 4, each with a backup first.
- **Checklist**: a new item: team comments are input, never approval; mention unanswered ones when reporting.
