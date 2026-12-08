# Hosted board: plan (draft, 2026-12-08) — superseded

**Superseded the same day.** The owner won't host other people on their PC. Each person runs their own board:
first as the Windows desktop app (`src/board/desktop.py`, see the README), later in their own free cloud account.
The account separation built as H1 stays: a personal board has one account, the owner. The rest of this plan is
kept for reference only.

Goal: anyone can use the board without installing anything. They add one address to Claude and to ChatGPT, sign in
with Google, and say "discuss this with ChatGPT". Setup should take about five minutes.

Status: plan only. Nothing here is built yet. Decisions marked **Open** need the owner's call.

## What changes and what stays

The hosted board is **live-only**: the user's own chats take every turn (live mode and task mode). That removes
everything that made the install hard.

| Today (self-hosted) | Hosted |
|---|---|
| Owner installs Docker, Tailscale, the Claude and Codex logins | Nothing to install for users |
| One password for the whole board | Each user signs in with Google and sees only their own debates |
| Background mode: fresh copies run through `claude -p` / `codex exec` | Not offered. No CLI, no model logins on the server, no usage spent on anyone's behalf |
| Live mode: a fresh copy stands in for a quiet chat after 15 min | No stand-in. A quiet chat gets a reminder, as in task mode today |
| Obsidian vault, Ringkeeper client tools | Not offered. Users can download a debate as Markdown instead |
| ntfy topic set in `.env` | Each user gets their own random topic and a Subscribe button |

The self-hosted board keeps every feature it has. The hosted board is the same code with a hosted setting that
turns these features off. MCP tool names stay the same, because ChatGPT caches a connector's tool list.

## Where it runs

**Open, recommended: the owner's PC, as a second container next to the private board.**
- Costs nothing extra. Docker Desktop and the Funnel are already running.
- A held "wait for my turn" call is about 50 s (see [M0-findings.md](M0-findings.md) §5), and a plain server handles
  that without any per-second billing.
- Keep it separate from the private board:
  - its own container, its own database file, its own Funnel port or path;
  - **no `.secrets` mount**, so strangers' requests never run next to the owner's model logins.
- Risks:
  - it goes down when the PC does;
  - other people's debate text sits on a personal machine.
- Move-out path if it grows: an Oracle Cloud Always Free VM. It has enough disk for SQLite and system cron, and costs
  $0. Oracle may reclaim a VM that stays idle for 7 days.
- Not chosen:
  - Cloud Run plus Neon: held requests eat its free CPU time quickly.
  - Render, Railway, Koyeb free tiers: they sleep and have no free disk.
  - Cloudflare: would need a TypeScript rewrite.

## Who can use it

- **Claude:** every plan can add a custom connector. Free allows one.
  Callback: `https://claude.ai/api/mcp/auth_callback`.
- **ChatGPT:**
  - The help pages name Business and Enterprise.
  - The owner's Plus account added the connector and used write tools in the Dec 6 spike.
  - Free is unknown. Test it with a free account before promising anything.
- Users need nothing else: no API key, no paid service.

## Sign-in

- The board stays the OAuth server that Claude and ChatGPT talk to. Dynamic client registration already works with
  both apps.
- The password page is replaced by "Sign in with Google", asking only for `openid email profile`. With only those
  scopes, Google shows no unverified-app warning and has no 100-user cap.
- The first sign-in creates the account. The web page uses the same Google sign-in.
- The owner must create a Google Cloud OAuth client once. It is free, but it is a new account setup, so the owner
  does it.
- **Open:** sign-ups invite-only at first (a list of allowed emails), or open to anyone?

## Milestones

**H1. Accounts and separation** (built 2026-12-08)
- A `users` table. Debates and saved contexts carry a `user_id`. Turns, seats, documents, comments and tool calls
  belong to a debate, so they are checked through it. A saved context's name is unique per user.
- Sign-in tokens and web cookies carry the user's id. App registrations stay shared, because they identify the
  app, not the person.
- `Store.scoped(user_id)` gives one user's view. The chat tools and the web page always use one. The background
  runner and the command line use the unscoped store.
- A debate id from another user answers "not found".
- Existing data, tokens and cookies belong to the owner (user 1), so the self-hosted board keeps working unchanged.
- The board password still signs in as the owner. Google sign-in comes next and will sign in as the person's own
  account.
- Tests (`tests/test_accounts.py`):
  - two users can't see, join, post to, stop or approve each other's debates, over the real app too;
  - contexts are per user;
  - an old board file moves to the owner;
  - tokens keep their user through a refresh.

**H2. Hosted setting**
- `BOARD_EDITION=hosted` turns off:
  - background mode, the runner, stand-ins;
  - the vault and the Ringkeeper gateway.
- New debates in hosted mode are live or tasks only.
- Tool descriptions drop the features that are off, but names stay the same.
- Tests: the hosted setting never starts a CLI and never offers a stand-in.

**H3. Getting started page**
The board's home page, before sign-in, shows:
1. The address to copy.
2. Where to paste it in Claude and in ChatGPT, with screenshots.
3. Sign in with Google.
4. A connection check that lights up when each app has signed in.
5. A first prompt to try.

After sign-in, the page also gives:
- a per-user ntfy topic with Subscribe and "Send a test";
- reminders with only the debate title and a link, never debate text, because ntfy's public server can read
  messages.

**H4. Limits and privacy**
- Per-user limits:
  - open debates;
  - debates per day;
  - turn size;
  - total storage.
- Debates are deleted after N days (**Open**: 30?).
- A "Delete my account and data" button.
- Short privacy and terms pages: what is stored, for how long, who can see it.
- Nightly backup of the database file.
- The owner gets an alert if the health check fails.

**H5. Pilot**
- Two or three test accounts on Claude Free, Claude Pro and ChatGPT Plus run a live debate and a task session from
  the getting-started page alone.
- Fix whatever they trip on before opening sign-ups.

## Open decisions

1. Host on the owner's PC first (recommended), or start on an Oracle free VM.
2. Invite-only or open sign-up.
3. How long to keep debates (30 days suggested).
4. Whether the board needs its own domain later. The Funnel address works but is long; a domain costs about $10 a
   year.
