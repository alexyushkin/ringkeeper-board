# Google Workspace content on the board

Ringkeeper and Ringkeeper Connect reach Gmail, Drive, Calendar, Docs and Sheets through Google's Workspace MCP servers. The board itself never calls a Workspace API: background debaters run with only the board's read-only relay to the Ringkeeper gateway (`claude -p --strict-mcp-config`, `codex exec` with the user's own ChatGPT apps switched off), and the cloud board talks only to ntfy and, if set up, Cloudflare Email Sending.

What the debaters fetch through Ringkeeper can still end up in what the board keeps: turns and transcripts, the tool-call log, raw CLI logs, saved contexts and conclusions. This page says what Google's terms say about that, how the board reads them, and what it does.

## What Google's terms say

Google's [Workspace AI Tools Addendum](https://workspace.google.com/terms/ai-tools/) (the page says "Last modified: November 24, 2026"; Google's developer docs give February 1, 2027 as the date it takes effect) supplements the Google APIs Terms of Service. In short (read the page itself for the exact wording):

- Item 2(b) bars an access tool from keeping Google's "Google Technical Information" longer than 30 days: "Store any Google Technical Information for more than 30 days;"
- "Google Technical Information" is information derived from accessing Workspace, with vector embeddings, memory indexes, user profiles, organizational graphs and findings as examples. The same definition says it does not include user data.
- For user data obtained through such tools, item 2(a) allows storing it only as Google's API policies allow and processing it only for active tasks the user authorized. Item 2(d) bars keeping user data or Google Technical Information after the user disconnects or revokes access. No fixed number of days is given for user data.
- Item 2(f) bars using user data or Google Technical Information for model training, fine-tuning, evaluation datasets or distillation.
- AI agents must reach Workspace through Google's MCP servers or the Workspace CLI (item 1). There is no exemption for agents a customer builds.

## How the board reads it

The cautious reading: anything the board keeps that could hold Workspace content (transcripts, tool results, raw logs, saved contexts, conclusions) is treated as covered by the 30-day limit, even where it is user data rather than Google Technical Information. The board never trains anything on it.

## What the board does

- **Daily clean-up** (Python board: `src/board/retention.py`; cloud board: `dailyRetention` in `cloud/src/core.ts`). Once a day it deletes, whatever they contain:
  - raw CLI logs (`debates/<id>/logs/*`) older than the retention period: they hold every tool result word for word;
  - old copies of the board file made before a version change (`board.before-v6-*.db` and the like; on the cloud board the `backup_v*_` tables, counted from when the board first saw them).
- **Retention setting**: `BOARD_RETENTION_DAYS` (Docker and desktop app) or a `RETENTION_DAYS` variable (cloud board). 30 by default and at most 30; a shorter period is fine.
- **Notifications** (phone and email) carry only the session's title, its status and the link to the board page. They never quote a conclusion, a step, a comment or what a chat said.
- **Coming with Ringkeeper's source tags**: Ringkeeper will mark every tool result with where it came from (`_meta` "ringkeeper/source": client, connection, product and whether it is Workspace). Then a redactor plugs into the daily job: Workspace-derived content older than the retention period is replaced with a note such as "[Gmail content removed after 30 days, Google rule]", and the record that the call happened (client, tool, time) stays. Saved contexts and conclusions written from Workspace data get marked, and at 30 days the board shows a note and offers to delete or rewrite them. Nothing a person wrote is deleted without asking.
