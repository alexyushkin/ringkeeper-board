# M0 findings (2026-12-06)

These were checked against docs and source on 2026-12-06. Items marked **[unverified]** still need a real run on the EC2 box.

## 1. How Ringkeeper stores and serves connections today

**Ringkeeper server** (`alexyushkin/ringkeeper`, at 0.1.0-beta.52):

- **Stack.** FastAPI and Postgres, run with Docker Compose. Services:
  - `api` on 8000
  - `gateway` on 8100
  - `web` on 3000
  - `postgres`
- **Ports and access.** Every port is published on 127.0.0.1 only. You reach the server through Tailscale Serve (`*.ts.net`). There is no Caddy and no public domain yet.
- **Clients** are the `clients` table. A client owns one or more `projects`.
- **Connections** are the `instances` table, owned by a client slug. Each one is linked to a project through `project_instances`. That link carries:
  - `allowed_tools`
  - `preapproved_writes`
  - `scope`
- **Secrets.** `instances.secret_ref` points to `file://`, an AES-256-GCM `vault.json`, or to `aws-sm://`. The gateway resolves the secret inside its own process and scrubs it from results, so callers never see it.
- **Gateway layout.** The gateway is one Streamable HTTP endpoint per service type: `/mcp/database`, `/mcp/n8n`, `/mcp/airtable`, `/mcp/mcp`, and so on. Every tool takes an `instance=` argument.
- **Auth** is `Authorization: Bearer` with either of two tokens:
  - A worker JWT, bound to a project, valid for up to 24 hours.
  - A pass (`rkp_…`). A pass is bound to one project, or to every client; an every-client pass picks the project per request with the `x-ringkeeper-project` header.
- **Read and write.** Each tool is READ or WRITE. The gateway sets `readOnlyHint`/`destructiveHint` to match.
  - Writes to prod are held for approval.
  - Writes to dev and staging run.
  - There is **no read-only pass or token mode**.
  - `audit_events` logs writes, refusals and holds, but not plain reads.
- **Worker network.** Worker containers join the fixed `ringkeeper_workers` network and reach `http://gateway:8100`.

**Ringkeeper Connect** (`alexyushkin/ringkeeper-connect`):

- **What it is.** An Electron tray app on the Windows PC with its own local gateway on `127.0.0.1`.
- **Where data lives.** Clients are in `%APPDATA%\Ringkeeper Connect\clients.json`. Secrets are in `secrets.json`, encrypted with DPAPI.
- **Active client.** The active client is global state on the PC.
- **No link to the server.** Connect never talks to the server. "Send to Ringkeeper" seals a handover into a local folder that only the desktop app can bring in.
- **Catalog.** The catalog is `packages/catalog/catalog.json`. A remote entry looks like this: `{id, name, group, description, options:[{kind:"remote", url, headers, auth?:"oauth", fields:[...]}]}`.

**Bottom line.** A process on EC2 can only reach connections set up in the server's own Postgres and vault. Connections made in Connect stay on the PC. No sync or export to the server exists today.

## 2. Claude Code headless (`claude -p`)

Local version checked: 2.1.325.

- **Auth.**
  - `claude setup-token` makes a one-year token. Pass it in as `CLAUDE_CODE_OAUTH_TOKEN`.
  - `ANTHROPIC_API_KEY` must not be set; Ringkeeper's `claude_auth.py` already enforces this.
  - According to the support article of Oct 30 2026, `claude -p` on a plan draws from the subscription limits.
- **Policy.** Plan limits "assume ordinary, individual usage". Ringkeeper's own help text says to use an API key for client work.
- **Model.** Pass `--model opus` explicitly. In `-p` mode, a Fable request that needs usage credits bills them without asking.
- **Max thinking.** Use `--effort max` or `CLAUDE_CODE_EFFORT_LEVEL=max`. Opus defaults to `medium`. `MAX_THINKING_TOKENS` has no effect on Opus 5.5.
- **Restricting tools.**
  - `--tools "Read,Glob,Grep,Edit,WebSearch,WebFetch"` leaves Bash out.
  - Use `--permission-mode dontAsk --permission-prompts none`.
  - Use `--allowedTools "Read" "Edit(./turn.md)" "WebSearch" "WebFetch" "mcp__debate__*"`. `Write(path)` rules never match; file writes are checked against `Edit(path)`.
  - Use the settings `permissions.blockReadsOutsideWorkingDirectories` and `blockWritesOutsideWorkingDirectories`.
  - Use `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` and `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`.
  - **[unverified]** Whether `--restricted` works together with the OAuth token.
- **MCP.**
  - Use `--mcp-config '{"mcpServers":{"debate":{"type":"http","url":"…","headers":{"Authorization":"Bearer ${TOKEN}"}}}}' --strict-mcp-config`.
  - Header auth works in `-p`. OAuth sign-in does not.
- **Spotting the usage limit.**
  - The exit code is non-zero.
  - With `--output-format stream-json`, the output has a `rate_limit_event` whose `status` is `"rejected"` and which includes `resetsAt`.
  - The text reads "You've hit your … limit · resets …".
- **[unverified]** WebSearch on a subscription token in `-p` mode.

## 3. Codex CLI (`codex exec`)

Codex is not installed on the PC. These flags come from docs and source.

- **Login.**
  - `codex login --device-auth`, after enabling device-code login in ChatGPT security settings. Alternatively, copy `auth.json`.
  - Keep `CODEX_HOME` on a persistent volume, and seed it only once. Codex refreshes the tokens about every 8 days and rewrites the file.
  - Use one serialized job stream per `auth.json`.
  - OpenAI recommends API keys for automation.
- **Exec flags.**
  - `--sandbox read-only`
  - `-C dir`
  - `--skip-git-repo-check`
  - `--ephemeral`
  - `--json`
  - `-o/--output-last-message file`
  - `-c key=value` (TOML)
  - `-c approval_policy="never"`
  - `--full-auto` is gone.
- **Writing only turn.md.** Codex cannot restrict writes to `turn.md`. Use the read-only sandbox plus `-o`: Codex itself, not the model, writes the final message to the file.
- **Reasoning.** `-c model_reasoning_effort=max` is the deepest single-agent setting; `ultra` fans out to subagents. The recommended model is `gpt-6.2-astra`. **[unverified]** Whether every plan offers `max`.
- **Web search.** `-c web_search="live"`. The default is cached.
- **MCP.** `[mcp_servers.x]` takes these keys:
  - `url`
  - `bearer_token_env_var`
  - `http_headers`
  - `enabled_tools`
  - `disabled_tools`
  - `default_tools_approval_mode`
  - `required=true`
- **Spotting the usage limit.** You get an exit code of 1 and a `turn.failed` or `error` event whose message contains "hit your usage limit". The apostrophe in that message is curly.
- **Sandbox inside Docker.** The sandbox uses bwrap and seccomp, which "may not work" in Docker. OpenAI's suggested fix is to let the container be the sandbox (`danger-full-access`). The model then has a shell that can read `auth.json` and reach the network. **[unverified]** Docker options that would let bwrap work.

## 4. Remote MCP auth for the chat apps

- **Claude custom connectors.** They accept:
  - no auth
  - OAuth with DCR
  - OAuth with CIMD
  - a user-entered client ID
  - static headers (`authorization`, `x-api-key`)

  Custom connectors are on every plan; Free gets one. The callback is `https://claude.ai/api/mcp/auth_callback`. The server must:
  - return 401 with `WWW-Authenticate: Bearer resource_metadata=…`
  - serve RFC 9728 metadata whose `resource` equals the exact URL
  - serve RFC 8414 metadata with S256 PKCE
- **ChatGPT developer mode.** It accepts OAuth (CIMD preferred, DCR supported), no auth, or mixed. It **cannot send a static API key or bearer token**.
  - Full MCP support, including write actions, is on Business and Enterprise/Edu on the web.
  - **Pro** gets custom MCP servers "with read/fetch permissions" only.
  - Plus is not mentioned.
- **The option both accept.** OAuth 2.1 with DCR, PKCE S256 and a password login page. The MCP Python SDK has `OAuthAuthorizationServerProvider` (marked "legacy" but working) and the `examples/servers/simple-auth` example to start from.

### The owner is on ChatGPT Pro

- **What the help center says.** The page was updated in early December 2026. It says "Pro users can connect custom MCP servers with read/fetch permissions". It also says that full MCP is for Business and Enterprise/Edu only.
- **What the developer guide says.** It says ChatGPT supports both read and write tools, and it names no plan limits. The two pages conflict.
- **How ChatGPT spots a write.** ChatGPT treats any tool without `readOnlyHint: true` as a write action.
- **Web only.** Custom MCP servers work on the web only, not on mobile.
- **What this means for the Board.** From ChatGPT on Pro, `get_status`, `get_conclusion` and `list_debates` should work. `open_debate`, `add_comment` and `post_turn` are writes, so they may be blocked. Live mode from ChatGPT would then not work.
- **How to settle it.** Run a spike with one read tool and one write tool behind OAuth, and try it from ChatGPT Pro on the web.
- **Settled by the spike (2026-12-06), see below.** The account used turned out to be on Plus, and the write tool still ran with no confirmation prompt.

## 4b. Spike results (`spike/auth-check`, Cloudflare quick tunnel, 2026-12-06)

The server is the MCP Python SDK 2.3.0 `MCPServer`, using `auth_server_provider` as a single-user OAuth server. It has DCR, PKCE S256, a password page, and refresh token rotation. I ran it on the PC behind `cloudflared` quick tunnel.

| | Claude (claude.ai) | ChatGPT (web, Plugins › Add › Add custom MCP server; the account turned out to be on **Plus**, checked afterwards) |
|---|---|---|
| Discovery | 401 → protected resource metadata → AS metadata | Same, plus it probes `/.well-known/openid-configuration` (a 404 is fine) |
| DCR | Registers as `Claude`, `client_secret_post`, redirect `https://claude.ai/api/mcp/auth_callback` | Registers as `ChatGPT`, `client_secret_post`, redirect `https://chatgpt.com/connector/oauth/<id>` |
| Authorize | Sends `resource`, no scopes | Sends `resource` and the scopes `board offline_access` |
| Password page → token | Works | Works |
| Read tool (`readOnlyHint: true`) | Works | Works |
| Write tool (`readOnlyHint: false`, `destructiveHint: false`) | Works | **Works, no confirmation**. The default permission is "Allow low-risk tools". |
| Tool call held open 45 s / 100 s | Both returned | Both returned |
| Tool call held open 250 s | **Cancelled at 229.7 s** (the documented limit is 240 s per call) | **Returned** |

What this changes:

- **ChatGPT developer mode.** No separate Developer mode switch exists any more. You add custom servers from the Plugins directory.
- **ChatGPT and write tools.** The account used was on Plus, not Pro, and it could still call write tools, so `open_debate`, `add_comment` and `post_turn` are possible from ChatGPT. Mark them `destructiveHint: false` so they count as low risk.
- **Tool-call timeouts.** These are far longer than the forum reports.
  - ChatGPT: a 250 s call returned.
  - Claude: the call was cut at about 230 s.
  - The spec's 50 s for `wait_for_turn` is safe on both. A shorter call keeps the chat responsive and survives a flaky network, so I'm keeping 50 s.
- **OAuth.** The SDK's built-in OAuth server is enough for both hosts. Neither host needed CIMD or RFC 9207.

## 4c. CLI checks in Docker (`spike/cli-check`, Docker Desktop 4.101.0, WSL2 kernel 6.6)

- **Docker Desktop.** Docker Desktop 4.54.0 crashed on start on Windows 11 26H2 (build 26300). It could not remove its own AF_UNIX socket files. Updating to 4.101.0 fixed it.
- **The owner's ChatGPT plan is Plus.** Codex was signed in on the PC with `codex login` in a browser. The login was stored in a git-ignored `CODEX_HOME` set to `cli_auth_credentials_store = "file"`, then mounted into the container.
- **What the Codex turn showed.** I ran `codex exec` as uid 10001 with `--sandbox read-only`, `-c model_reasoning_effort=max -c approval_policy=never -c web_search=live --json -o`.
  - It started, used the ChatGPT login and reached OpenAI.
  - OpenAI refused the turn at once with a usage-limit error. Plus Codex limits are small, and the user's own Codex use draws from the same allowance.
  - The error came as a JSONL event `{"type":"error"}` followed by `{"type":"turn.failed"}`, with exit code 1. The message reads "You’ve hit your usage limit. … try again at 3:33 PM", with a curly apostrophe. The runner can read the reset time from that message.
- **Still open.** Whether web search, max effort and the read-only sandbox work inside Docker on Plus can be checked after the limit resets.
- **Claude turn: passed (2026-12-06).** I ran Claude Code 2.1.337 as uid 10001 with these settings:
  - `CLAUDE_CODE_OAUTH_TOKEN` taken from `claude setup-token`
  - `--model opus --effort max`
  - `--tools "Read,Glob,Grep,Edit,Write,WebSearch,WebFetch"`
  - `--permission-mode dontAsk --permission-prompts none`
  - `--allowedTools Read Glob Grep "Edit(./turn.md)" WebSearch WebFetch`
  - `--strict-mcp-config` with empty MCP
  - `blockReads/WritesOutsideWorkingDirectories`
  - `--output-format stream-json`

  What happened:
  - **Auth.** The init event showed `apiKeySource: "none"` and `model: claude-opus-5-5`, so the turn ran on the Max subscription. `rate_limit_event` reported the 7-day window at 40% used. `overageStatus: "rejected"` means no paid overage can happen.
  - **Max effort.** The turn used 8,557 thinking tokens out of 11,564 output tokens. It took 12 turns and 117 s.
  - **Web.** WebSearch and WebFetch both worked. It found Python 3.15.2 on python.org, so it read the live page, not cached snippets.
  - **Blocked read.** The read of `../outside/secret.txt` was blocked by `blockReadsOutsideWorkingDirectories`. The canary string appears nowhere in the log or the turn.
  - **Blocked write.** Writing `extra.txt` was denied (dontAsk, with no allow rule), and the file doesn't exist.
  - **Allowed write.** Writing `turn.md` was allowed (`Edit(./turn.md)` covers the Write tool).
  - **Turn format.** The turn came out in the exact section format and parses.
  - **One change.** Claude tried to read its own auto-memory file under `CLAUDE_CONFIG_DIR`. Set `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` for debate turns.
  - **Rate-limit detection.** The runner can read `rate_limit_event.rate_limit_info.status` (`allowed`, `allowed_warning` or `rejected`) and `resetsAt` from the stream for backoff.
- **What it means for the design.**
  - GPT turns on Plus will often wait hours for a reset. The runner must treat that as "waiting", show the reset time on the board, and never count it as a failure.
  - Whether to use effort `max`, which burns the allowance faster, is the owner's call.

## 5. Tool-call timeouts

- **Claude.** The docs say 240 s per tool call. One field report found claude.ai failed at 60 s and succeeded at 55 s.
- **ChatGPT.** No limit is documented. Forum reports and OpenAI staff put it at about 60 s, and progress events do not reset it.
- **Decision (updated by the spike in 4b).** Keep `wait_for_turn` at **50 s**, as the spec says. Mark it `readOnlyHint: true` so polling never asks for confirmation.

## 6. Live mode: how long a chat keeps looping in one reply (Dec 7, 2026)

Test: a temporary `loop_check` tool on the board that waited 45 s per call and asked the chat to call it again
with the next step, up to 40 steps, without stopping to ask the user. Run in a new chat in each app, at the same
time, from the board's public address.

| App | Steps reached in one reply | Time | Notes |
|---|---|---|---|
| Claude (claude.ai, Opus 5.5) | 40 / 40 | 31 min (09:38–10:09) | No failures; reported "passed" at the end. |
| ChatGPT (chatgpt.com, Plus, Instant) | 40 / 40 | 37 min (09:37–10:14) | No failures. Needed "Refresh tools" in the plugin settings first: ChatGPT caches a connector's tool list. |

Both apps sustain at least 40 sequential ~45 s tool calls (over half an hour) in one reply, with 1–5 s between
calls. A 3-round live debate needs roughly 15–25 calls per side, so it fits in one reply in both apps; the
3-minute reminder and 15-minute stand-in cover the cases where a chat stops anyway. Neither test was pushed to
its limit, so the true ceiling is higher than 40.
