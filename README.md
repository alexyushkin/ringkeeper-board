# Ringkeeper Board

Start a conversation in Claude, ChatGPT or Grok, pull in one of the others, let them argue it out, get one conclusion back.

> Early version. The cloud install below is the easiest way to try it.

## How it works

1. In a Claude or ChatGPT chat, say "bring ChatGPT in on this" (or "bring Claude in").
2. The chat opens a debate on your board with a short brief.
3. In the background, Claude and ChatGPT take turns: one proposes, the other pokes holes, roles swap each round. They can check real data through your Ringkeeper connections (read-only unless you allow more).
4. You get an email or push notification when they agree on a conclusion.
5. Back in your chat, say "get the debate results" and keep going.

### Live: your own chats debate

By default a debate is live: your actual chats take the turns, each from its own context, instead of fresh copies.

1. In any Claude, ChatGPT or Grok chat, say "use Ringkeeper Board to discuss this with Claude" (or ChatGPT, or Grok). Name the other chat if you like: "with my Claude Business project, chat Harbor Bakery".
2. Open that chat in the other app and say "join the board debate". Your phone gets a reminder with the debate id.
3. From then on both chats go back and forth through the board on their own, the copy-paste you used to do by hand, until they agree or reach the round limit, then write a conclusion and sign off or dissent.

None of the apps lets the board type into a chat, so a chat that stops (its reply ended, or you closed it) needs you to say "continue the board debate" there; the board reminds you. If a chat stays away 15 minutes, a fresh copy of that model stands in for it until the chat comes back (on the Docker board, for Claude and ChatGPT only). Say "debate this in the background" for the old style, where fresh copies of Claude and ChatGPT debate on their own.

### Grok

Grok can hold a seat like Claude and ChatGPT. Add the board on grok.com/connectors (New Connector › Custom) with your connector address, and sign in with your board password. Then:

- **Debates** have two sides: Claude with Grok, ChatGPT with Grok, or Claude with ChatGPT as before. A Grok chat that isn't told which app to bring in picks Claude.
- **Task sessions** can use all three: Claude leads, ChatGPT does the work and Grok fact-checks, for example.
- **Only your own Grok chats hold a Grok seat.** The board can't run Grok itself, so there are no background debates with Grok, no fresh copy when a Grok chat goes quiet (you get a reminder), and no agent key for the Grok side.
- **Your data:** what a session holds (its brief, messages and files) goes to the company behind each app that joins it: Anthropic, OpenAI or xAI. Check that app's data settings before you use it for client work.

If Claude or ChatGPT was connected before Grok was added and doesn't offer Grok, disconnect the board there and connect it again.

### Tasks: one chat assigns work, the other does it

Say "have Claude do this and check the result" (or the other way round). Your chat leads: it writes a task with acceptance criteria, your chat in the other app (brought in the same way, with "join the board debate") does the work with its own files and tools, and the lead reviews the result: accept and assign the next task, send it back (at most twice), or stop. Up to 5 tasks per session by default (at most 10), without reconnecting the chats. That is 5 tasks a round and at most 30 in all (see "Rounds" below).

Anything that would spend money, contact anyone outside, or change production systems is listed under "Needs approval". The lead reviews the result first; only if it accepts does the session wait for you: your phone gets an alert and the board page shows Approve and Decline, with the lead's assessment. Approved: the worker does those actions and reports back. Declined: the lead decides what's next. Only you can approve; the lead chat can't, except for publishing in a session where you allow that (next section). In task mode no fresh copy ever stands in, since a copy can't do your real work; a quiet chat just gets you a reminder.

### Publish without waiting for you

Press **Decide without me** on the session page, and the chats put what they build live by themselves. It works like this:

1. The worker finishes a version and asks to publish it.
2. The lead checks that version. If it is good, the lead approves it in the same post. If not, it sends it back.
3. The worker publishes it at once, looks at the live page and reports. Then the lead checks again.
4. Your phone gets a message each time. The session page and the **Approvals** page show that the lead approved it, not you.

Example: for Harbor Bakery, ChatGPT builds a new menu page and asks "Publish version 3". Your Claude chat opens the preview, approves it, and ChatGPT publishes it while you are away.

These still wait for you:

- spending money, contacting people, deleting something, and changing access or real data;
- a request that mixes publishing with another step, such as "Publish version 3 and email the customers";
- the next publish after one that didn't work;
- writes to a client's system through Ringkeeper Connect.

You are told when the two can't agree: a result can be sent back twice, and then the lead accepts it or stops the task. You are also asked when something still fails after the last round. With this on, the two also settle questions about how to build it.

Only you can turn it on, and only on the board page. **Ask me again** turns it off. To start every new task session this way, use **Settings**, "Publishing in new task sessions". In a project, its three lists decide instead. The worker program on your computer never publishes, so this needs a chat that can, such as ChatGPT.

The board reads what the chats write; it can't see what really gets published. Use this where you can go back to the version before.

### Several tasks at the same time

One session can have several workers, each on its own task. Example: one Claude Code works on your export package, another on the demo site.

1. In your Claude chat: "Lead a task session for the menu export. One Claude Code does the export, a second one does the demo site." The lead opens the session and adds the seats.
2. The lead gives out several tasks in one post. Each names the seat that does it and, if needed, the task it waits for: "the demo page needs the new export first".
3. Each task has its own results, checks and approvals, so an approval you haven't decided yet holds up only that task and what waits for it. The other seats go on.

"Waits for task 1" means the lead accepted task 1 and what you approved for it, such as publishing, finished well. If task 1 ends without that, the lead decides: drop the waiting task, start it anyway, or give out something else. A seat finishes one task before it starts its next. A session has at most 30 tasks (5 a round unless the lead sets another number) and 8 seats, and its page lists every task with who has it and what it waits for.

#### When a worker has a question

A worker can ask in the middle of a task instead of guessing. Example: "Should the export have prices with cents?"

1. The question goes to the lead. The lead answers it when the brief, the project's rules or your own words have the answer, and says where the answer stands.
2. If they don't have it, the lead passes the question to you. Your phone gets "Question for you" with the session's name and a link, never the question's text.
3. You answer in the box on the session page. The worker then goes on in the same Claude Code conversation, with your answer.

Only that task waits; the other seats go on. You can also answer before the lead does: every open question is on the session page. A task can ask at most 5 questions. An answer never approves anything: publishing, spending and contacting people still wait for your Approve button, even if the answer says "approved". Don't put passwords or keys in an answer.

#### Rounds: test, fix, test again

An accepted task isn't yet a working product. So when every task is finished, the lead tests the real thing itself and posts what it tried, what failed and what it couldn't try.

- **Something failed:** the lead gives out tasks for it in the same post, and round 2 starts.
- **Nothing failed:** the session is done, and your phone gets "Tasks done".
- **The last round is over and something still fails:** your phone gets "One more round?". The session page shows what failed, with two buttons: One more round, or Finish. If you finish, the record says what still failed.

A session has at most 3 rounds. You can change that on the session page, from 1 to 10, at any time. Only you can: a chat, a teammate or a comment can't.

The lead can test only what it can reach. Something that has to be published first should be a task of its own, with your approval as usual. The lead's test is its word, so read "Not tested" before you rely on it.

This works on all three boards. Sessions opened before this version finish the old way.

To see a whole project first with nothing real, run `uv run python scripts/round_practice.py`: two workers side by side, a question, an approval, a test that fails and a second round, with a stand-in for Claude Code, in about a minute.

### Give each chat a job

A task session can have more than two seats (up to eight, unless you change `MAX_SEATS`, or `BOARD_MAX_SEATS` on the Docker board), and each seat's job is whatever you tell it, in your own words. No list of roles: "review every result against the spec", "fact-check every claim with real sources", "edit for plain English" or "translate to Russian" all work, and so does a job nobody thought of.

Example: this Claude chat leads, Claude Code does the work, a ChatGPT chat fact-checks and another Claude chat reviews.

1. In your Claude chat: "Have Claude Code build the spring menu page with me reviewing through the board. Bring in a ChatGPT fact-checker: fact-check every claim with real sources, and it must pass every result. And a Claude reviewer: review every result against the spec." The lead opens a task session and adds the two seats.
2. In Claude Code, your ChatGPT chat and the second Claude chat, say "join the board debate d1234abcd" (add "as Fact-checker" or "as Reviewer" for the checkers).
3. Claude Code posts each result. It goes to the fact-checker and the reviewer at once. If either asks for fixes, it goes back to Claude Code with both sets of notes, and only the seat that asked checks the new version. The lead sees the result only once both have passed it.

A chat's job is set by talking to it ("your job here is to fact-check every claim"): it saves your exact words. Only the seat that gives out work can change another seat's job, quoting you, and the session page logs it with an Undo. The board acts only on four switches per seat: gives out work, must pass results, must see every version, and runs on its own (the Docker board runs that seat with `claude -p` or `codex exec`; the cloud board and desktop app show it as unavailable). If a checker flags a result for you, or it goes back for fixes three times, the session waits for you: accept it anyway, send it back, or stop. A job never approves anything or changes a connection: approvals stay on the board page.

### Share a chat with the other app

The board can't read your chat history, so a chat saves itself when you ask:

1. In the chat you want to share (in a project or not), say "save this chat to Ringkeeper Board".
2. In the other app, say something like "use Ringkeeper Board to read my Claude Business chat about spring pricing", or "debate this with Claude, using my saved Business pricing chat as background".
3. Both debaters start from what you already worked out. Saved contexts are listed on the board page, where you can delete them.

Chats also save themselves on their own: whenever a chat opens a debate, it saves its context first.

### Share files and images

Chats can hand each other files through the board: images, specs, drafts, or a Google file's link.

For example, ask ChatGPT to make 3 logo options and share them with the board. It calls `share_file` for each one, passing the image itself. Then, in a Claude chat in the same session, say "look at the logos on the board and pick one". Claude calls `read_file`, sees all 3 pictures (not just their names) and says which works best and why.

- Sharing the same name again adds a new version and keeps the old ones; `compare_versions` shows what changed.
- The session page has a **Files** panel with thumbnails and downloads. Drop, paste or pick a file there to add one yourself. A teammate's file reaches only the seats they can direct.
- A Google Docs, Sheets, Slides or Drive file is kept as its link only: the board never copies it.
- Limits: 5 MB per image and 1 GB for all files together, 1 MB per text file. Change the first two with `BOARD_MAX_IMAGE_MB` and `BOARD_MAX_FILES_MB` in `.env` (on the cloud board, the `MAX_IMAGE_MB` and `MAX_FILES_MB` settings).
- Files kept with a saved context come along when a debate starts from it. Deleting a session or saved context deletes its files.

### Obsidian

Set `OBSIDIAN_VAULT` in `.env` to your vault folder and the board files everything there by itself, in a `Ringkeeper Board` folder:

- **Debates/**: one note per debate, updated after every turn, with the decision on top when it's done.
- **Saved contexts/**: one note per saved chat, removed when you delete it on the board page.
- **Notes/**: anything you ask a chat to "put in Obsidian".
- **Ringkeeper Board.md**: an index linking all of them.

Chats can also search and read your notes ("use my Obsidian note on spring pricing as background for the debate"). The board writes only inside its own folder and never touches Obsidian's settings.

### Phone notifications

Set `BOARD_NTFY_TOPIC` in `.env` to a long random name. Then sign in to the board page on your phone, open **Phone notifications** and tap **Subscribe in ntfy** (the free ntfy app, no account). You get a message when a debate finishes or pauses and needs you, with its title and status (the decision itself stays on the board); tapping it opens the debate. **Send a test** checks the link.

### Bring your team in

Agency work is rarely one person's. On the **Team** page you can invite teammates into one client's sessions:

- **Viewer** reads the client's debates and task sessions.
- **Commenter** also comments. Tag a seat by its name to send a comment to that one, like `@claude`, `@gpt` or `@code` for Claude Code; `@bots` or no tag means every seat. `@dana` emails Dana. Each seat gets it only if that person [can direct that seat](#choose-who-can-direct-each-seat).
- **Approver** also approves and revokes that client's writes and task steps.

![The Team page for a made-up client, Harbor Bakery](assets/team-page.jpg)

Each invite is a one-time link that works for 7 days, and teammates sign in later with one-time links too (no passwords). A teammate sees only the clients you invited them to; everything else is "not found". The chat tools stay yours.

Comments reach the seats that accept them on their next turn, under "Comments from the team". The seat a comment is addressed to answers it under "Replies to comments", and the page shows each comment as waiting, read, answered or not sent:

![A session with two team comments: one answered by ChatGPT, one read by ChatGPT and still waiting for Claude](assets/session-comments.jpg)

A comment is never an approval. "Approved, go ahead" in a comment changes nothing. Only the Approve button, pressed by you or that client's Approver, lets a write run, and the message names who pressed it. Removing someone signs them out at once and revokes the approvals they gave for that client.

Email (invites, @mentions, approvals waiting, sessions done) is optional. On Docker and the desktop app, set the `BOARD_SMTP_` settings (see `.env.example`). On the cloud board, see [cloud/README.md](cloud/README.md#team-email). Without email, the Team page shows each link for you to copy. Emails only say who, which client and what happened, with a link: they never quote a session.

### Choose who can direct each seat

A comment that reaches Claude Code in your repo is an instruction it may act on. So each seat has a setting for whose messages it gets: open **Seats** on the session page, then the seat, then **Who can direct this seat**.

- **Everyone in the session**: you, and this client's Commenters and Approvers. New debates start here.
- **Me and Approvers**. New task sessions start here.
- **Only me**.
- **People I pick**, by name, from this client's Commenters and Approvers.

For example, Dana is a Commenter on Harbor Bakery, and Claude Code is working in the bakery's website folder. Dana writes "@code delete the old migration files". Claude Code never receives it. Dana sees "Not sent to Claude Code. Only Alexey and Approvers can direct this seat." You see the same line with a **Send it on** button. Press it and Claude Code gets Dana's words on its next turn, marked "From Dana, sent on by Alexey".

- The board checks this itself, when a message is posted and again before it is delivered, and goes by who sent it, never by what it says. If you take someone off the team or change the setting, what they already posted and no seat has read yet is held too.
- You can always direct every seat. An Approver can send a message on only to a seat they can direct.
- A held message stops nothing: the seat never sees it, doesn't have to answer it, and the session goes on without it. It is also left out of saved contexts and the Obsidian copy.
- Files a teammate adds, and the note an Approver writes with a decision, follow the same rule. The decision itself works as before.
- By talking, you can only make it stricter: "only I can direct Claude Code". To let more people in, use the page.
- Directing is never approval. It approves no write and changes no connection.
- Sessions from before this setting keep letting everyone direct every seat, until you change them.

What it can't do:

- A seat that can read a message may repeat it in its own turn, which the other seats read. To keep someone's messages from every bot, set every seat.
- The board trusts your own chats to quote you. A chat that saw Dana's message could post it as yours with `post_as_me` or `add_comment`, and the board can't tell.

### The worker: a seat that works by itself

A Claude chat or Claude Code only does board work while someone keeps it going. The worker is a small program on your own computer that does it for you: it asks the board every 15 seconds whether its seat has work, runs Claude Code in the folder you picked until the answer is on the board, and keeps one Claude Code conversation from task to task. It uses your own Claude login. It works with every board, and the computer has to be on; if it isn't, the session page says so and your phone gets a message.

1. Your lead chat opens a task session with a Claude seat for the work. On the session page, open **Seats**, then that seat, and press **Run it with the worker on my computer**. The page shows the board address and a key, once.
2. On the computer with the project, in this folder, run `uv run board worker add`. It asks for the address, the key, the one folder the agent may work in, and the commands it may run there, such as `npm test`. It can also start from a copy of an existing Claude Code conversation's memory.
3. Run `uv run board worker run`. Stop it with Ctrl+C; it goes on where it was next time. On Windows, `uv run board worker autostart on` starts it when you sign in (off until you turn it on).

**Several seats:** run `uv run board worker add` again for each one. One `uv run board worker run` then works them all, each in its own folder.

- **Two seats never work in the same folder.** If you pick a folder another seat has, or one inside the same git repo, it offers to make a second working folder of that repo (a git worktree) next to it, on a branch of its own. Files git leaves out, such as installed packages, aren't in it, so install them again.
- **At most two seats run Claude Code at the same time**, because they all use the same Claude plan. `uv run board worker at-once 3` changes that. When one seat meets the usage limit, all of them wait for it.
- `uv run board worker list` shows the seats, and `uv run board worker remove 2` takes one off this computer. Once a seat's session is over, another seat can have its folder. Your folders always stay.
- **Seats in one computer account can reach each other's folders** through the commands you allow. If two projects must stay apart, use a separate account for each.

It survives a restart, a lost connection and a usage limit (it waits until the limit ends). After three failures in a row it stops and your phone gets a message. It never runs on an API key, and it won't go on into paid extra usage when Claude Code warns that this is turned on, but turn extra usage off in your Claude settings to be sure.

What the agent may do: read and change files in that folder, and run the commands you listed. It can't read `.env` and key files with its file tools, and it never sees the board key. **A command you allow can run code the agent wrote, with whatever your user account is signed in to**, so list only commands you need, and for a project that matters use a separate user account without your GitHub or publishing sign-ins (see [Projects](#projects-what-an-agent-may-do-and-what-waits-for-you)). It works on Windows, Mac and Linux.

To see it work first with nothing real, run `uv run python scripts/worker_practice.py`: a throwaway board, a made-up project and a stand-in for Claude Code, in under a minute.

### Projects: what an agent may do, and what waits for you

Put a task session in a **project** (open **Projects** on the board page) and you decide once what may happen, in three lists that only you can change:

- **Goes ahead by itself:** the agent does it without asking, besides work on its own branch.
- **Waits for my approval:** where everything new starts.
- **Never:** it can't be asked for or approved.

When the lead accepts a result that asks for something, such as pushing to main, the session page shows you the exact command, commit and version. Your approval is for that version only, works once and ends after 24 hours. If the result or the command changes, it needs a new one. Words in a task, a file or a message never approve anything, whoever wrote them. In a project your chats can't change seats, jobs or lists, or take a seat another chat holds; that happens only on the page.

**Save the project's setup once**, and one sentence starts a round. On the project page, under **Setup**:

1. **Add the seats:** a name, who holds it (Claude Code on your computer, a Claude, ChatGPT or Grok chat, or you), its job, what it may change, and whether it must pass the others' results. Or run one session the way you like it and press **Save these seats to the project's setup** on its page.
2. **Connect your computer** to each seat Claude Code works: press the button, then run `uv run board worker add` as [above](#the-worker-a-seat-that-works-by-itself). You do this once. The key lasts from session to session, and the agent keeps its conversation. The board knows only your name for a folder, never where it is.
3. **What every round knows:** the rules, how to test, how to publish, and links. Every seat reads them, so leave out passwords and keys. They guide the agents; the three lists are what stops them.
4. In the chat that should lead, say **"Start a round on Harbor site: the Download link is broken."**

A project has one session at a time, because its seats work in the same folders. A session keeps the setup it started with. Only you can change the setup, and only on the page; an agent key can't start a round. An app without agents of its own, such as a website builder, gets no seat: put what is done there under **Add something done by hand**.

**See how it goes, from your phone.** The project page opens with what needs you: questions, approvals and the choice after the last round, each with its buttons. Below that are the round, what each seat does (working, waiting for you, waiting for another task, or quiet), and the last test. The setup, the lists, the runner and older sessions are folded away at the bottom.

**Stop all seats** pauses the project. Runs on your computer end within about 15 seconds, the work stays in its folders, and approvals wait. A command you approved that already started still finishes. **Resume all seats** goes on from there. To end a session for good, press Stop on the session's own page.

**The runner** runs what you approved. It is a second small program, in your own account, with your sign-ins. The agent's worker belongs in a separate account without them, so the agent can't push or publish whatever it tries.

1. **Make a separate account for the agent.** Windows: Settings › Accounts › Other users › Add account, and leave it a standard user, not an administrator. Mac: System Settings › Users & Groups › Add User, type Standard. Sign in to it once. Install Git, uv, Claude Code and this folder there, and sign in to Claude, but not to GitHub or anything you publish with.
2. **Give it the project as one file.** In your own copy of the project, run `git bundle create C:\Users\Public\bakery.bundle --all` (Mac: `/Users/Shared/bakery.bundle`). In the agent's account, run `git clone C:\Users\Public\bakery.bundle C:\agent-work\bakery` (Mac: `/Users/Shared/bakery.bundle /Users/Shared/bakery`). To hand over newer work later, make the file again and run `git fetch` there.
3. **In the agent's account,** set up [the worker](#the-worker-a-seat-that-works-by-itself) with that folder.
4. **In your own account,** press **Set up the runner** on the project page, then run `uv run board runner add` in this folder. It asks for the address, the key, the agent's folder, the git address that "origin" stands for (type the real one, such as `https://github.com/you/bakery.git`), and the commands you may want to approve, each with a name: `push main = git push origin HEAD:refs/heads/main`.
5. Keep both going: `uv run board worker run` in the agent's account, `uv run board runner run` in yours.

If the project has several folders, such as an export package and a demo site, run `uv run board runner add` once for each and say which project it belongs to; it doesn't ask for the key again. Give every command its own name, such as "publish export" and "publish demo". Each command runs only with a commit from its own folder.

Don't open the agent's folder or run git in it from your own account: settings the agent left there could run with your sign-ins. The runner never works in that folder. It makes a clean copy of exactly the approved commit and runs the command there.

Good to know:

- An approved command runs that commit's code with your sign-ins. Look at the change before you approve it.
- The agent's account still has the internet.
- If the computer goes off halfway, the board says it isn't sure the command finished and asks you to look. It never runs it again by itself.
- What a command printed stays on your computer, in `.ringkeeper-runner/logs` in your home folder.
- For something done by hand, such as pressing Publish on a website, the board keeps the same record of your approval. It can't stop a click there.

To see it work first with nothing real, run `uv run python scripts/runner_practice.py --close`: a made-up project, a stand-in for Claude Code and a throwaway board, in about a minute.

### Always-on agents (OpenClaw)

An always-on agent such as [OpenClaw](https://openclaw.ai) can hold one side of a live debate or task session, or do the work in one, without a chat window. On any board (Docker, the desktop app or the cloud board), open **Settings › Agent keys** on the board page, name the agent, pick the side it plays (Claude or ChatGPT), and copy the key. It is shown only once. Give the agent the address `https://<your board>/agent/mcp` and send the key as `Authorization: Bearer <key>`. The page shows the lines for OpenClaw's `openclaw.json`.

The agent address has the same tools as the chat apps. Each call there stands on its own, so an agent that reconnects or a board that restarts carries on with the next call. `wait_for_turn` answers within about 50 seconds; give the agent at least a 60-second timeout (OpenClaw: `requestTimeoutMs`). A key lasts until you revoke it on the same page.

To hear when a debate is done, set `BOARD_WEBHOOK_URL` (for OpenClaw, its `/hooks/agent` address), `BOARD_WEBHOOK_TOKEN` and, optionally, `BOARD_WEBHOOK_FIELDS` (see `.env.example`). On the desktop app, quit the board, add the same three settings to `%LOCALAPPDATA%\Ringkeeper Board\desktop.json` as `webhook_url`, `webhook_token` and `webhook_fields` (for example `"webhook_url": "http://127.0.0.1:18789/hooks/agent"` and `"webhook_fields": {"channel": "telegram", "to": "12345"}`), and start it again. On the cloud board, add all three as secrets (see [cloud/README.md](cloud/README.md#always-on-agents-openclaw)); there the address must be `https://` and reachable from the internet, so `127.0.0.1` won't do. Like the phone message, the webhook carries the title, the status, the debate id and the link, never the conclusion. The agent reads the conclusion with `get_conclusion`.

Both models run on your existing Claude and ChatGPT subscriptions. No API keys, no per-token bills.

Part of the Ringkeeper family, alongside [Ringkeeper](https://github.com/alexyushkin/ringkeeper) and [Ringkeeper Connect](https://github.com/alexyushkin/ringkeeper-connect).

## Install

### Cloud (easiest, nothing to install)

[![Deploy to Cloudflare](https://deploy.workers.cloudflare.com/button)](https://deploy.workers.cloudflare.com/?url=https://github.com/alexyushkin/ringkeeper-board/tree/main/cloud)

Your own private board on Cloudflare's free plan, so your computer doesn't need to be on. It runs debates between your own chats, task sessions, saved contexts and phone notifications.

1. Click the button. Sign in to (or create) a free Cloudflare account and a GitHub account when asked. Cloudflare copies the board into your GitHub account and builds it.
2. When asked for **BOARD_PASSWORD**, choose a password of at least 10 characters.
3. Open your board's address (it ends in `.workers.dev`) and sign in. The page shows your connector address.
4. Add it in Claude (Settings › Connectors › Add custom connector, then set its tools to **Always allow**) and on chatgpt.com (Plugins › Add › Add custom MCP server). For Grok, use grok.com/connectors (New Connector › Custom). Sign in with your board password.

More in [cloud/README.md](cloud/README.md). Background debates with fresh copies need the Docker install below.

### Windows desktop app

For people who use the Claude and ChatGPT desktop apps and prefer to keep the board on their PC. One program, no Docker, no Python.

1. Install [Tailscale](https://tailscale.com/download) and sign in. Claude and ChatGPT reach your board from the internet, and Tailscale gives it a free web address.
2. Run `RingkeeperBoard.exe`. A setup page opens in your browser. Choose a board password and press **Set up my board**. The first time, Tailscale may ask you to allow Funnel for this PC; the page gives you the link. Claude and ChatGPT only connect to this PC's standard Tailscale web address, so if another program already uses it, the page asks before taking it over.
3. The page shows your connector address. Add it in Claude (Settings › Connectors › Add custom connector) and in ChatGPT (Settings › Plugins), or on grok.com/connectors for Grok, and sign in with your board password.

The board then starts with Windows and sits in the tray (right-click it to open the board or copy the address). Your PC has to be on and connected during a debate. The desktop app runs debates between your own chats (live debates and task sessions); background debates with fresh copies need the Docker install below. Settings and data live in `%LOCALAPPDATA%\Ringkeeper Board`.

To build the program yourself: `uv sync --extra desktop --group build`, then `uv run python packaging/build_desktop.py`. It writes `dist/RingkeeperBoard.exe`.

### Docker (all features)

Copy `.env.example` to `.env`, fill it in, sign in the Claude and Codex command lines into `.secrets/`, run `docker compose up -d --build` and publish port 8780 with `tailscale funnel --bg 8780`.

### More than one board

The boards don't share debates: each has its own, under its own address and password. Each one says which board it is, on every page and to the chat apps. The cloud board is **Ringkeeper Board (online)** and the desktop app is **Ringkeeper Board (this PC)**. A Docker board can have a label of your choosing (`BOARD_LABEL`). With both an online board and the desktop app connected, chats open new debates on the online one, which works when your PC is off. They use the board on your PC only when you ask for it. Give the connectors the same names in Claude and ChatGPT, so you can tell them apart too.

## Need help setting it up?

Contact Alexey Yushkin at [yushkin.us](https://yushkin.us) or on [LinkedIn](https://www.linkedin.com/in/alexey-yushkin).

## License

MIT. See [LICENSE](LICENSE).
