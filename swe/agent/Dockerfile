# リポジトリルートからビルドする:
#   docker build -f swe/agent/Dockerfile --build-arg CODEDOC_IMAGE="$(cat knowledge/codedoc-image.txt)" -t swe-agent:test .
ARG CODEDOC_IMAGE
FROM ${CODEDOC_IMAGE} AS codedoc

FROM python:3.12-slim
# git（ワークスペースのクローンとパッチ生成）および curl（サンドボックス疎通プローブ）をインストールする
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv

# Cymbal Store 各パッケージ（shop/*, scenarios）のベーステスト用仮想環境（/opt/shop-venv）
# 実行時は各ワークスペースの <ws>/venv が .pth でこの site-packages を引き継ぎ、
# 追加 PyPI パッケージがある場合のみ <ws>/venv に wheel を上乗せインストールする。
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

# GitHub 公式 MCP サーバー（読み取り専用 stdio 実行用）
COPY --from=ghcr.io/github/github-mcp-server@sha256:250bc6ce70788207608ef74cef4397230ff2e8481218da74d6093e4bd9101132 /server/github-mcp-server /usr/local/bin/github-mcp-server

COPY shop/common /app/shop/common
COPY sre/common /app/sre/common
COPY knowledge /app/knowledge
COPY swe/agent /app/swe/agent
WORKDIR /app/swe/agent
RUN uv sync --frozen --no-dev

COPY swe/skills /app/skills/
COPY --from=codedoc /opt/codedoc/.agents/skills/gql /app/skills/gql
COPY --from=codedoc /opt/codedoc/.agents/skills/impact /app/skills/impact

ARG SHOP_SHA=""
ENV SHOP_SHA=${SHOP_SHA}
CMD ["uv", "run", "--no-sync", "uvicorn", "swe_agent.main:build_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
