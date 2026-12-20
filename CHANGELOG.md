# Changelog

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
