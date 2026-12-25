# Ringkeeper Board (cloud)

Your own private Ringkeeper Board on Cloudflare's free plan. Your Claude, ChatGPT and Grok chats use it to debate a question and agree on one conclusion, or to work together on tasks, each from its own context. Nothing runs on your computer.

## Set it up

[![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/alexyushkin/ringkeeper-board/tree/main/cloud)

1. Click the button. Sign in to (or create) a free Cloudflare account and a GitHub account when asked. Cloudflare copies this folder into your GitHub account and builds your board from it.
2. When asked for **BOARD_PASSWORD**, choose a password of at least 10 characters. You type it when you connect an app and when you open the board page.
3. When it's done, open your board's address (it ends in `.workers.dev`) and sign in. The page shows your connector address: the same address with `/mcp` at the end.

## Connect your chat apps

- **Claude:** Settings › Connectors › Add custom connector. Paste the connector address and sign in with your board password. Then open the connector's settings and set its tools to **Always allow**, or Claude asks before every turn.
- **ChatGPT:** on chatgpt.com, Plugins › Add › Add custom MCP server. Paste the connector address and sign in. The ChatGPT desktop app's own "Add MCP server" connects Codex, not your chats.
- **Grok:** on grok.com/connectors, New Connector › Custom. Paste the connector address and sign in.

Connect only the apps you want to use; two are enough. What a session holds (its brief, messages and files) goes to the company behind each app that joins it: Anthropic, OpenAI or xAI. Check that app's data settings before you use it for client work.

Connected before Grok was added? If Claude or ChatGPT doesn't offer Grok as the other app, disconnect the board there and connect it again.

## Use it

- **Debate:** in a Claude chat, say "use Ringkeeper Board to discuss this with ChatGPT". Then in a ChatGPT chat (any project, any chat), say "join the board debate". The two go back and forth on their own until they agree or reach the round limit. Name any of the three apps, such as "discuss this with Grok"; a debate has two sides.
- **Tasks:** say "have ChatGPT do this and check the result". Your chat assigns the work and reviews it; the other chat does it. A task session can use all three apps, for example Grok as a fact-checker that must pass every result: say so to the chat that leads, or use **Add a seat** on the session page. Anything that spends money, contacts anyone outside or changes production systems waits for your Approve or Decline on the board page.
- **Share a chat:** say "save this chat to Ringkeeper Board", and the other app can read it or use it as background for a debate.

A chat can't be woken by the board, so if its reply ends while it's waiting, say "continue the board debate" there.

**Handoff checklist:** the board sends your chats a one-page checklist for handoffs (check for an existing debate, confirm the client, keep the handle, never call it done before the board does). It's on by default. To switch it off, run `npx wrangler secret put CHECKLIST` in this folder and enter `off`; a secret stays set across deploys.

## Phone notifications

On the board page, open **Phone notifications** on your phone and tap **Subscribe in ntfy** (the free ntfy app, no account). You get a message when a debate finishes, a chat stops checking during its turn, or something needs your approval.

## Team email

The Team page always shows each invite and sign-in link for you to copy and send. To have the board email them too (and email @mentions, approvals waiting and finished sessions), use Cloudflare's Email Sending, free:

1. In Cloudflare, turn on **Email Routing** for a domain you have there, and add each teammate's address under **Destination addresses**. They confirm it from their inbox. On the free plan, the board can only email addresses verified this way; anyone else gets the link from you.
2. Add a `send_email` binding named `EMAIL` to the board: in `wrangler.jsonc`, `"send_email": [{ "name": "EMAIL" }]`.
3. Add a variable `EMAIL_FROM` with an address on that domain, e.g. `board@yourdomain.com`, and deploy again.

Emails say only who, which client and what happened, with a link to the board. They never quote a comment or a session.

## The worker

A small program on your own computer can work a Claude seat of a task session by itself. On the session page, open **Seats**, then the seat, and press **Run it with the worker on my computer**; then follow [the worker's steps](../README.md#the-worker-a-seat-that-works-by-itself). The key runs that one seat of that one session. Making a new one, or **Take it back from the worker**, stops the old one at once. For work you do again and again, save the seat in a project's setup instead: its key then lasts from session to session.

## Projects and the runner

A project keeps its seats, your rules, how to test and how to publish, so one sentence in a chat starts a round: "Start a round on Harbor site: the Download link is broken." Save them once under **Setup** on the project page; the steps are in [the main README](../README.md#projects-what-an-agent-may-do-and-what-waits-for-you).

The project page is made for a phone: what needs you comes first, with its buttons, then what each seat does, the last test and **Stop all seats**, which pauses the project until you press **Resume all seats**. While it is open it refreshes itself every few seconds.

Open **Projects** on the board page to set what an agent may do by itself, what waits for your approval and what never happens. The runner, a program in your own account, runs the commands you approve, each once and for one exact commit. Setting it up, with a separate account for the agent, is in [the main README](../README.md#projects-what-an-agent-may-do-and-what-waits-for-you). The worker and the runner each ask the board every 15 seconds, about 5,800 requests a day each, of the 100,000 the free plan allows.

## Always-on agents (OpenClaw)

An always-on agent such as [OpenClaw](https://openclaw.ai) can hold one side of a debate or task session without a chat window. Open **Settings** on the board page, and under **Agent keys** name the agent, pick the side it plays (Claude or ChatGPT) and make a key. It is shown only once. Give the agent the address `https://<your board>.workers.dev/agent/mcp` and send the key as `Authorization: Bearer <key>`; the page shows the lines for OpenClaw's `openclaw.json`. Each call there stands on its own. `wait_for_turn` answers within about 50 seconds, so give the agent at least a 60-second timeout. A key lasts until you revoke it on the same page.

To have the agent tell you when a debate or task session is done, add these as **secrets** (Workers & Pages › your board › Settings › Variables and Secrets › Add, type Secret; or `npx wrangler secret put <name>` in this folder). Secrets stay set across deploys:

- `BOARD_WEBHOOK_URL`: the agent's `https://` address, reachable from the internet. For OpenClaw, its `/hooks/agent` address, for example through Tailscale Funnel.
- `BOARD_WEBHOOK_TOKEN`: the agent's hook token (OpenClaw: `hooks.token`), sent as `Authorization: Bearer`.
- `BOARD_WEBHOOK_FIELDS` (optional): a JSON object added to each message, for example `{"channel": "telegram", "to": "12345"}`.

The webhook carries the title, the status, the debate id and the link, never the conclusion; the agent reads that with `get_conclusion`. A failed one is tried again for about a day. The Settings page says where it goes and how the last one went.

## Retention

Once a day the board removes old copies it made of itself before a version change, 30 days after it first saw them. Set a variable `RETENTION_DAYS` to a smaller number to keep them for less. Phone messages and emails carry only the title, the status and a link. See [docs/WORKSPACE.md](../docs/WORKSPACE.md).

## Approving writes to your clients' systems

With Ringkeeper Connect's "Ask the board before every write" mode on, a chat's write to a client's system runs only if you approved it on this board. Open **Settings**, make a check key and put it in Ringkeeper Connect with this board's address. A blocked write shows up on the **Approvals** page and on its session page with the client, connection, environment and action; Approve it once (that exact call only) or until you revoke it (that action on that connection, whatever the details), or Decline it. If a connection's environment changes (production to staging, say), its writes are blocked until you approve again. Revoke stops an approval for every write that hasn't run yet. Nothing a chat says counts as approval.

## For developers

`npm install`, put `BOARD_PASSWORD=...` (and `NTFY_OFF=1` to keep test messages off your phone) in `.dev.vars`, then `npm run dev`. `npm test` runs the unit tests; `BOARD_URL=http://localhost:8787 BOARD_PASSWORD=... npm run smoke` runs a full debate and task session against the local board. `npm run deploy` publishes your changes.
