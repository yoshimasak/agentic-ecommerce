# Build from the repository root: docker build -f sre/orchestrator/Dockerfile -t sre-orchestrator:test .
FROM python:3.12-slim
# git applies and pushes fix patches; ca-certificates lets it reach github.com.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
COPY shop/common /app/shop/common
COPY sre/common /app/sre/common
COPY knowledge /app/knowledge
COPY sre/orchestrator /app/sre/orchestrator
WORKDIR /app/sre/orchestrator
RUN uv sync --frozen --no-dev
# The commit logs report as `sha`; the deploy script passes it. It lives in the image
# because Terraform owns the service env, and sits below the cached dependency layers.
ARG SHOP_SHA=""
ENV SHOP_SHA=${SHOP_SHA}
CMD ["uv", "run", "--no-sync", "uvicorn", "sre_orchestrator.main:build_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
