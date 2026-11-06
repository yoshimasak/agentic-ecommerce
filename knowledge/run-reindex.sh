#!/bin/bash
set -euo pipefail

if [ $# -eq 0 ]; then
    echo "Usage: run-reindex.sh <setup|check|index SHA [--force]|wiki SHA|forget REPO [--yes]>"
    exit 1
fi

# Get repo root and git common dir
repo_root=$(git rev-parse --show-toplevel)
git_common=$(git rev-parse --path-format=absolute --git-common-dir)

# Ensure KNOWLEDGE_WORK exists
: "${KNOWLEDGE_WORK:=$HOME/.cache/agentic-ecommerce-knowledge}"
mkdir -p "$KNOWLEDGE_WORK"

# Build docker run arguments
docker_args=(
    run
    --rm
)

# Add -i for stdin, -t if terminal
if [ -t 0 ]; then
    docker_args+=(-i -t)
else
    docker_args+=(-i)
fi

# Environment
docker_args+=(
    --env-file "$repo_root/knowledge/codedoc.env"
)

# Optional environment variables, passed by name so the token never shows in the process list
if [ -n "${SPANNER_DATABASE:-}" ]; then
    docker_args+=(-e SPANNER_DATABASE)
fi

if [ -n "${GITHUB_TOKEN:-}" ]; then
    docker_args+=(-e GITHUB_TOKEN)
fi

docker_args+=(
    -e "HOST_UID=$(id -u)"
    -e "HOST_GID=$(id -g)"
)

# Mounts
docker_args+=(
    -v "$repo_root:/src:ro"
    -v "$git_common:$git_common:ro"
    -v "$KNOWLEDGE_WORK:/work"
)

# Credentials
if [ -n "${GOOGLE_APPLICATION_CREDENTIALS:-}" ]; then
    # CI mode
    docker_args+=(
        -v "$GOOGLE_APPLICATION_CREDENTIALS:/creds.json:ro"
        -e "GOOGLE_APPLICATION_CREDENTIALS=/creds.json"
    )
else
    # Local mode
    docker_args+=(
        -v "$HOME/.config/gcloud:/root/.config/gcloud:ro"
        -e "GOOGLE_CLOUD_QUOTA_PROJECT=${GOOGLE_CLOUD_QUOTA_PROJECT:-$(grep -E "^GOOGLE_CLOUD_PROJECT=" "$repo_root/knowledge/codedoc.env" | cut -d= -f2)}"
    )
fi

# PYTHONPATH
docker_args+=(
    -e "PYTHONPATH=/opt/codedoc:/src/knowledge/src"
)

# Image and command
image=$(cat "$repo_root/knowledge/codedoc-image.txt")
docker_args+=(
    "$image"
    python
    -m
    shop_knowledge.reindex
    "$@"
)

# Run
exec docker "${docker_args[@]}"
