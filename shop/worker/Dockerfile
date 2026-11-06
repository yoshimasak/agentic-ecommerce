# syntax=docker/dockerfile:1.7
# ビルドコンテキストはリポジトリルート（shop/common を同梱するため）
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY shop/common /app/shop/common
COPY shop/worker /app/shop/worker
RUN pip install --no-cache-dir /app/shop/common /app/shop/worker

ARG SHOP_SHA=dev
ENV SHOP_SHA=${SHOP_SHA} PORT=8080
EXPOSE 8080
CMD ["sh", "-c", "uvicorn --factory shop_worker.main:build_app --host 0.0.0.0 --port ${PORT}"]
