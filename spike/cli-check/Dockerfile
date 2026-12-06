# Throwaway M0 check: can claude -p and codex exec run headless, as non-root, on subscription logins?
FROM node:22-bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates bubblewrap jq procps \
 && rm -rf /var/lib/apt/lists/*

RUN npm install -g @anthropic-ai/claude-code@2.1.337 @openai/codex@0.174.0 && npm cache clean --force

RUN useradd --create-home --uid 10001 app
USER app
WORKDIR /home/app
COPY --chown=app:app debate-template /home/app/debate-template
COPY --chown=app:app run-claude.sh run-codex.sh /home/app/
