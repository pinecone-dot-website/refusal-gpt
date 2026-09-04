#!/usr/bin/env bash
# Build the small runtime image used with RunPod's cached-model feature.
# No GGUF is copied into the build context or Docker layers.
#
#   DOCKER_USER=eaglstun ./deploy/build-cached-image.sh [tag]
set -euo pipefail

DOCKER_USER="${DOCKER_USER:?set DOCKER_USER}"
TAG="${1:-v3-cache}"
# v2 was built from `latest` on 2026-08-06; its base-layer timestamp matches
# the published 0.32.6 image. Pin it so a storage change is not a runtime change.
OLLAMA_IMAGE="${OLLAMA_IMAGE:-ollama/ollama:0.32.6}"
IMAGE="$DOCKER_USER/refusal-gpt-runpod:$TAG"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "[build] $IMAGE (linux/amd64; weights excluded)"
docker build \
  --platform linux/amd64 \
  --build-arg "OLLAMA_IMAGE=$OLLAMA_IMAGE" \
  -f "$REPO/deploy/Dockerfile.cached" \
  -t "$IMAGE" \
  "$REPO"

echo
echo "built: $IMAGE"
docker images "$IMAGE" --format "  size: {{.Size}}"
echo
echo "This image WILL NOT start without RunPod's cached-model mount."
echo "Configure the endpoint Model field as: postpostmodern/refusal-7b"
echo "Then push explicitly when ready: docker push $IMAGE"
