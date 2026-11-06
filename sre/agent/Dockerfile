# Build from the repository root:
#   docker build -f sre/agent/Dockerfile --build-arg CODEDOC_IMAGE="$(cat knowledge/codedoc-image.txt)" -t sre-agent:test .
ARG CODEDOC_IMAGE
FROM ${CODEDOC_IMAGE} AS codedoc

FROM python:3.12-slim
# git clones and diffs the workspace; curl serves the sandbox probes.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv

# Cymbal Store の各プロジェクト（shop/*, scenarios）のテスト用 venv（SHOP_VENV=/opt/shop-venv）。
# shop/* は uv.lock を持たない pip ベース（hatchling）なので、そのまま pip install する。
# 修正フローのテストはワークスペースのクローンを PYTHONPATH=src:../common/src で先に読むため、
# ここに入るのはサードパーティ依存と pytest を揃えるためのベースライン。
COPY shop/common /tmp/shop-src/shop/common
COPY shop/api /tmp/shop-src/shop/api
COPY shop/worker /tmp/shop-src/shop/worker
COPY shop/web /tmp/shop-src/shop/web
COPY scenarios /tmp/shop-src/scenarios
RUN uv venv /opt/shop-venv --python 3.12 \
    && uv pip install --python /opt/shop-venv/bin/python \
         pytest \
         /tmp/shop-src/shop/common /tmp/shop-src/shop/api /tmp/shop-src/shop/worker \
         /tmp/shop-src/shop/web /tmp/shop-src/scenarios \
    && rm -rf /tmp/shop-src

# GitHub's open-source MCP server (github/github-mcp-server v2.0.3, MIT), run over stdio
# by the agent with a read-only token in its environment.
COPY --from=ghcr.io/github/github-mcp-server@sha256:250bc6ce70788207608ef74cef4397230ff2e8481218da74d6093e4bd9101132 /server/github-mcp-server /usr/local/bin/github-mcp-server

COPY shop/common /app/shop/common
COPY sre/common /app/sre/common
COPY knowledge /app/knowledge
COPY sre/agent /app/sre/agent
WORKDIR /app/sre/agent
RUN uv sync --frozen --no-dev

COPY sre/skills /app/skills/
COPY --from=codedoc /opt/codedoc/.agents/skills/gql /app/skills/gql
COPY --from=codedoc /opt/codedoc/.agents/skills/impact /app/skills/impact

ARG SHOP_SHA=""
ENV SHOP_SHA=${SHOP_SHA}
CMD ["uv", "run", "--no-sync", "uvicorn", "sre_agent.main:build_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
