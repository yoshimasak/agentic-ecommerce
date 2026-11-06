# Build from the repository root: docker build -f sre/intake/Dockerfile -t sre-intake:test .
# The image also runs sre-webhooks, whose Cloud Run command (set in Terraform) starts
# sre_intake.webhooks:build_app instead.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv
COPY shop/common /app/shop/common
COPY sre/common /app/sre/common
COPY sre/intake /app/sre/intake
WORKDIR /app/sre/intake
RUN uv sync --frozen --no-dev
# The commit logs report as `sha`; the deploy script passes it. It lives in the image
# because Terraform owns the service env, and sits below the cached dependency layers.
ARG SHOP_SHA=""
ENV SHOP_SHA=${SHOP_SHA}
CMD ["uv", "run", "--no-sync", "uvicorn", "sre_intake.main:build_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
