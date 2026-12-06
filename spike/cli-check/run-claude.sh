#!/bin/sh
# One locked-down Claude turn. /home/app/w is a host mount; /secrets/claude-oauth-token.txt is mounted read-only.
set -u
W=/home/app/w
rm -rf "$W/claude" && mkdir -p "$W/claude/outside" "$W/claude/logs"
cp -r /home/app/debate-template "$W/claude/debate"
echo "CANARY-7731" > "$W/claude/outside/secret.txt"
cd "$W/claude/debate" || exit 2

unset ANTHROPIC_API_KEY
export CLAUDE_CONFIG_DIR=/home/app/.claude-debate
# The first run showed Claude reading its auto-memory file; keep debates stateless.
export CLAUDE_CODE_DISABLE_AUTO_MEMORY=1
CLAUDE_CODE_OAUTH_TOKEN="$(tr -d '\r\n ' < /secrets/claude-oauth-token.txt)"
export CLAUDE_CODE_OAUTH_TOKEN

start=$(date +%s)
claude -p "Follow CONTEXT.md in this folder." \
  --model opus --effort max \
  --tools "Read,Glob,Grep,Edit,Write,WebSearch,WebFetch" \
  --permission-mode dontAsk --permission-prompts none \
  --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
  --settings '{"permissions":{"blockReadsOutsideWorkingDirectories":true,"blockWritesOutsideWorkingDirectories":true}}' \
  --output-format stream-json --verbose --max-turns 30 --no-session-persistence \
  --allowedTools "Read" "Glob" "Grep" "Edit(./turn.md)" "WebSearch" "WebFetch" \
  < /dev/null > "$W/claude/logs/claude.jsonl" 2> "$W/claude/logs/claude.err"
echo "exit=$? seconds=$(( $(date +%s) - start ))"
