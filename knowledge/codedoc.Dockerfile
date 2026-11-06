FROM python:3.13-slim

# Install git
RUN apt-get update && apt-get install -y git && rm -rf /var/lib/apt/lists/*

# Copy uv from official image
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/uv

# Set up codedoc in /opt/codedoc
WORKDIR /opt/codedoc

# Install Python dependencies
COPY requirements.txt .
RUN uv pip install --system -r requirements.txt && pyright --version

# Copy codedoc source
COPY graph_generator/ graph_generator/
COPY .agents/skills/ .agents/skills/

# Environment
ENV PYTHONPATH=/opt/codedoc
ENV PYTHONUNBUFFERED=1

WORKDIR /work
