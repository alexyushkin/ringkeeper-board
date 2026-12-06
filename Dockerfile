# Ringkeeper Board: the service plus both model CLIs. Logins live in mounted volumes, never here.
FROM node:22-bookworm-slim AS node

FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

ARG CLAUDE_CODE_VERSION=2.1.337
ARG CODEX_VERSION=0.174.0
RUN npm install -g @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} @openai/codex@${CODEX_VERSION} \
 && npm cache clean --force \
 && pip install --no-cache-dir uv==0.9.22

RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev && chown -R app:app /app

USER app
ENV PATH=/app/.venv/bin:$PATH \
    BOARD_DATA_DIR=/data \
    CODEX_HOME=/home/app/.codex \
    BOARD_CLAUDE_TOKEN_FILE=/run/secrets/claude-oauth-token
VOLUME ["/data"]
CMD ["board", "serve"]
EXPOSE 8780
