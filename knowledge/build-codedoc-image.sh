#!/bin/bash
set -euo pipefail

if [ $# -ne 1 ]; then
    echo "Usage: build-codedoc-image.sh <codedoc-ref>"
    exit 1
fi

if [ -z "${CODEDOC_REPO:-}" ]; then
    echo "Error: CODEDOC_REPO must be set to the monorepo path"
    exit 1
fi

ref="$1"
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

# Get short SHA for the tag
tag=$(git -C "$CODEDOC_REPO" rev-parse --short=12 "$ref")

# Create temp directory for archive
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

# Extract codedoc_python from the ref
git -C "$CODEDOC_REPO" archive "$ref" codedoc_python | tar -x -C "$tmp"

# Build image
# プロジェクト ID は knowledge/codedoc.env の GOOGLE_CLOUD_PROJECT（環境変数で上書き可）
project="${GOOGLE_CLOUD_PROJECT:-$(grep -E "^GOOGLE_CLOUD_PROJECT=" "$here/codedoc.env" | cut -d= -f2)}"
image="asia-northeast1-docker.pkg.dev/$project/knowledge/codedoc:$tag"

docker build \
    -f "$here/codedoc.Dockerfile" \
    -t "$image" \
    "$tmp/codedoc_python"

# Push image
docker push "$image"

# Write image ref to file
echo "$image" > "$here/codedoc-image.txt"

echo "pushed $image"
