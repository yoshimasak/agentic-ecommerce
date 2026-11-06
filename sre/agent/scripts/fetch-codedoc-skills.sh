#!/bin/bash
# Copy codedoc's gql and impact skills out of the codedoc image into <dest>.
# The image is the one named in knowledge/codedoc-image.txt. The repository root is
# found from this script's location, so it runs from any directory.
set -euo pipefail

if [ $# -ne 1 ]; then
    echo "Usage: fetch-codedoc-skills.sh <dest>" >&2
    exit 1
fi

dest="$1"
mkdir -p "$dest"
root=$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)
image=$(cat "$root/knowledge/codedoc-image.txt")

id=$(docker create "$image")
trap 'docker rm "$id" >/dev/null' EXIT
for skill in gql impact; do
    docker cp "$id:/opt/codedoc/.agents/skills/$skill" "$dest/"
done

echo "fetched gql and impact from $image into $dest"
