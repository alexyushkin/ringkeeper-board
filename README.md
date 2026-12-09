# Ringkeeper Board

Start a conversation in Claude or ChatGPT, pull in the other model, let them argue it out, get one conclusion back.

> Early version. The cloud install below is the easiest way to try it.

## How it works

1. In a Claude or ChatGPT chat, say "bring ChatGPT in on this" (or "bring Claude in").
2. The chat opens a debate on your board with a short brief.
3. In the background, Claude and ChatGPT take turns: one proposes, the other pokes holes, roles swap each round. They can check real data through your Ringkeeper connections (read-only unless you allow more).
4. You get an email or push notification when they agree on a conclusion.
5. Back in your chat, say "get the debate results" and keep going.

### Live: your own chats debate

By default a debate is live: your actual chats take the turns, each from its own context, instead of fresh copies.

1. In any Claude or ChatGPT chat, say "use Ringkeeper Board to discuss this with Claude" (or ChatGPT). Name the other chat if you like: "with my Claude Business project, chat Contractor Growth Lab".
2. Open that chat in the other app and say "join the board debate". Your phone gets a reminder with the debate id.
3. From then on both chats go back and forth through the board on their own, the copy-paste you used to do by hand, until they agree or reach the round limit, then write a conclusion and sign off or dissent.

Neither app lets the board type into a chat, so a chat that stops (its reply ended, or you closed it) needs you to say "continue the board debate" there; the board reminds you. If a chat stays away 15 minutes, a fresh copy of that model stands in for it until the chat comes back. Say "debate this in the background" for the old style, where fresh copies of both models debate on their own.

### Tasks: one chat assigns work, the other does it

Say "have Claude do this and check the result" (or the other way round). Your chat leads: it writes a task with acceptance criteria, your chat in the other app (brought in the same way, with "join the board debate") does the work with its own files and tools, and the lead reviews the result: accept and assign the next task, send it back (at most twice), or stop. Up to 5 tasks per session by default (at most 10), without reconnecting the chats.

Anything that would spend money, contact anyone outside, or change production systems is listed under "Needs approval". The lead reviews the result first; only if it accepts does the session wait for you: your phone gets an alert and the board page shows Approve and Decline, with the lead's assessment. Approved: the worker does those actions and reports back. Declined: the lead decides what's next. Only you can approve; the lead chat can't. In task mode no fresh copy ever stands in, since a copy can't do your real work; a quiet chat just gets you a reminder.

### Share a chat with the other app

The board can't read your chat history, so a chat saves itself when you ask:

1. In the chat you want to share (in a project or not), say "save this chat to Ringkeeper Board".
2. In the other app, say something like "use Ringkeeper Board to read my Claude Business chat about spring pricing", or "debate this with Claude, using my saved Business pricing chat as background".
3. Both debaters start from what you already worked out. Saved contexts are listed on the board page, where you can delete them.

Chats also save themselves on their own: whenever a chat opens a debate, it saves its context first.

### Obsidian

Set `OBSIDIAN_VAULT` in `.env` to your vault folder and the board files everything there by itself, in a `Ringkeeper Board` folder:

- **Debates/**: one note per debate, updated after every turn, with the decision on top when it's done.
- **Saved contexts/**: one note per saved chat, removed when you delete it on the board page.
- **Notes/**: anything you ask a chat to "put in Obsidian".
- **Ringkeeper Board.md**: an index linking all of them.

Chats can also search and read your notes ("use my Obsidian note on spring pricing as background for the debate"). The board writes only inside its own folder and never touches Obsidian's settings.

### Phone notifications

Set `BOARD_NTFY_TOPIC` in `.env` to a long random name. Then sign in to the board page on your phone, open **Phone notifications** and tap **Subscribe in ntfy** (the free ntfy app, no account). You get a message when a debate finishes (with the decision) or pauses and needs you; tapping it opens the debate. **Send a test** checks the link.

Both models run on your existing Claude and ChatGPT subscriptions. No API keys, no per-token bills.

Part of the Ringkeeper family, alongside [Ringkeeper](https://github.com/alexyushkin/ringkeeper) and [Ringkeeper Connect](https://github.com/alexyushkin/ringkeeper-connect).

## Install

### Cloud (easiest, nothing to install)

[![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/alexyushkin/ringkeeper-board/tree/main/cloud)

Your own private board on Cloudflare's free plan, so your computer doesn't need to be on. It runs debates between your own chats, task sessions, saved contexts and phone notifications.

1. Click the button. Sign in to (or create) a free Cloudflare account and a GitHub account when asked. Cloudflare copies the board into your GitHub account and builds it.
2. When asked for **BOARD_PASSWORD**, choose a password of at least 10 characters.
3. Open your board's address (it ends in `.workers.dev`) and sign in. The page shows your connector address.
4. Add it in Claude (Settings › Connectors › Add custom connector, then set its tools to **Always allow**) and on chatgpt.com (Plugins › Add › Add custom MCP server). Sign in with your board password.

More in [cloud/README.md](cloud/README.md). Background debates with fresh copies need the Docker install below.

### Windows desktop app

For people who use the Claude and ChatGPT desktop apps and prefer to keep the board on their PC. One program, no Docker, no Python.

1. Install [Tailscale](https://tailscale.com/download) and sign in. Claude and ChatGPT reach your board from the internet, and Tailscale gives it a free web address.
2. Run `RingkeeperBoard.exe`. A setup page opens in your browser. Choose a board password and press **Set up my board**. The first time, Tailscale may ask you to allow Funnel for this PC; the page gives you the link. Claude and ChatGPT only connect to this PC's standard Tailscale web address, so if another program already uses it, the page asks before taking it over.
3. The page shows your connector address. Add it in Claude (Settings › Connectors › Add custom connector) and in ChatGPT (Settings › Plugins), and sign in with your board password.

The board then starts with Windows and sits in the tray (right-click it to open the board or copy the address). Your PC has to be on and connected during a debate. The desktop app runs debates between your own chats (live debates and task sessions); background debates with fresh copies need the Docker install below. Settings and data live in `%LOCALAPPDATA%\Ringkeeper Board`.

To build the program yourself: `uv sync --extra desktop --group build`, then `uv run python packaging/build_desktop.py`. It writes `dist/RingkeeperBoard.exe`.

### Docker (all features)

Copy `.env.example` to `.env`, fill it in, sign in the Claude and Codex command lines into `.secrets/`, run `docker compose up -d --build` and publish port 8780 with `tailscale funnel --bg 8780`.

## Need help setting it up?

Contact Alexey Yushkin at [yushkin.us](https://yushkin.us) or on [LinkedIn](https://www.linkedin.com/in/alexey-yushkin).

## License

MIT. See [LICENSE](LICENSE).
