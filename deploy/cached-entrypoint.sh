#!/usr/bin/env bash
# Start Ollama from a RunPod-managed Hugging Face cached model.
#
# The endpoint's Model field must be postpostmodern/refusal-7b. RunPod mounts
# that repository under /runpod-volume/huggingface-cache/hub before this
# container starts. This script never downloads weights: a missing cache is a
# deployment error, not permission to spend billed worker time fetching 8 GB.
set -euo pipefail

# RunPod injects the endpoint's Model field as MODEL_NAME. MODEL_REPO remains
# an explicit override for local resolver tests and nonstandard launchers.
MODEL_REPO="${MODEL_REPO:-${MODEL_NAME:-postpostmodern/refusal-7b}}"
OLLAMA_MODEL_NAME="${OLLAMA_MODEL_NAME:-refusal-7b}"
HF_CACHE_ROOT="${HF_CACHE_ROOT:-/runpod-volume/huggingface-cache/hub}"
GGUF_NAME="${GGUF_NAME:-refusal-7b-q8.gguf}"
MODELFILE_NAME="${MODELFILE_NAME:-Modelfile}"
# The published shipping artifact inspected on 2026-09-04. Rebuilding the
# image is intentional when the model changes: behaviour, not "latest", ships.
EXPECTED_MODEL_REVISION="${EXPECTED_MODEL_REVISION:-c569aa8cd178bb14ab5b961a1022b3762c752efe}"
READY_FILE="${READY_FILE:-/tmp/refusal-model-ready}"
OLLAMA_BIN="${OLLAMA_BIN:-/bin/ollama}"

log() { printf '[cached-model] %s\n' "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }

resolve_snapshot() {
  local repo_key model_root refs_main revision snapshot
  local -a snapshots

  [[ "$MODEL_REPO" == */* ]] || die "MODEL_REPO must be org/name, got: $MODEL_REPO"
  repo_key="models--${MODEL_REPO//\//--}"
  model_root="$HF_CACHE_ROOT/$repo_key"
  refs_main="$model_root/refs/main"
  [[ -d "$model_root" ]] || die "RunPod cache is missing: $model_root (set the endpoint Model field to $MODEL_REPO)"

  revision=""
  if [[ -f "$refs_main" ]]; then
    IFS= read -r revision < "$refs_main" || true
    revision="${revision//$'\r'/}"
    [[ -n "$revision" ]] || die "empty cache ref: $refs_main"
    snapshot="$model_root/snapshots/$revision"
    [[ -d "$snapshot" ]] || die "refs/main names missing snapshot: $snapshot"
  else
    while IFS= read -r snapshot; do snapshots+=("$snapshot"); done < <(
      find "$model_root/snapshots" -mindepth 1 -maxdepth 1 -type d -print 2>/dev/null | sort
    )
    [[ ${#snapshots[@]} -gt 0 ]] || die "no cached snapshots under: $model_root/snapshots"
    [[ ${#snapshots[@]} -eq 1 ]] || die "multiple cached snapshots and no refs/main; refusing to guess"
    snapshot="${snapshots[0]}"
    revision="${snapshot##*/}"
  fi

  if [[ -n "$EXPECTED_MODEL_REVISION" && "$revision" != "$EXPECTED_MODEL_REVISION" ]]; then
    die "cached revision $revision does not match shipping revision $EXPECTED_MODEL_REVISION"
  fi
  [[ -f "$snapshot/$GGUF_NAME" ]] || die "cached GGUF is missing: $snapshot/$GGUF_NAME"
  [[ -f "$snapshot/$MODELFILE_NAME" ]] || die "cached Modelfile is missing: $snapshot/$MODELFILE_NAME"

  printf '%s\n' "$snapshot"
}

SNAPSHOT="$(resolve_snapshot)"
if [[ "${1:-}" == "--resolve-only" ]]; then
  printf '%s\n' "$SNAPSHOT"
  exit 0
fi

SOURCE_MODELFILE="$SNAPSHOT/$MODELFILE_NAME"
GGUF="$SNAPSHOT/$GGUF_NAME"
RUNTIME_MODELFILE="/tmp/Modelfile.${OLLAMA_MODEL_NAME}"

# These are measured serving invariants. Verify the cached repository rather
# than assuming a file named Modelfile is the artifact that was evaluated.
grep -Fqx 'SYSTEM """RefusalGPT."""' "$SOURCE_MODELFILE" \
  || die "cached Modelfile has the wrong system prompt"
grep -Eq '^PARAMETER[[:space:]]+temperature[[:space:]]+0$' "$SOURCE_MODELFILE" \
  || die "cached Modelfile does not force temperature 0"
grep -Eq '^PARAMETER[[:space:]]+num_ctx[[:space:]]+8192$' "$SOURCE_MODELFILE" \
  || die "cached Modelfile does not set num_ctx 8192"
grep -Eq '^PARAMETER[[:space:]]+repeat_penalty[[:space:]]+1\.1$' "$SOURCE_MODELFILE" \
  || die "cached Modelfile does not set repeat_penalty 1.1"

# Preserve the published template/system/parameters exactly and repoint only
# FROM to the resolved host-local GGUF. Reject malformed files with zero or
# multiple FROM instructions.
if ! awk -v gguf="$GGUF" '
  BEGIN { seen = 0 }
  /^FROM[[:space:]]/ {
    seen++
    if (seen > 1) exit 42
    print "FROM " gguf
    next
  }
  { print }
  END { if (seen != 1) exit 43 }
' "$SOURCE_MODELFILE" > "$RUNTIME_MODELFILE"; then
  die "cached Modelfile must contain exactly one FROM instruction"
fi

rm -f "$READY_FILE"
HEALTH_PID=""
OLLAMA_PID=""
cleanup() {
  [[ -z "$HEALTH_PID" ]] || kill "$HEALTH_PID" 2>/dev/null || true
  [[ -z "$OLLAMA_PID" ]] || kill "$OLLAMA_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# RunPod's load balancer probes /ping. Keep it 503 until the model exists in
# Ollama, so traffic cannot race the one-time import on a fresh worker.
python3 - "$READY_FILE" "${PORT_HEALTH:-8080}" <<'PY' &
import http.server
import os
import sys

ready_file, port = sys.argv[1], int(sys.argv[2])

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?", 1)[0] != "/ping":
            self.send_error(404)
            return
        ready = os.path.isfile(ready_file)
        body = b"ok" if ready else b"loading"
        self.send_response(200 if ready else 503)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass

http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
PY
HEALTH_PID=$!

log "starting Ollama; repo=$MODEL_REPO revision=${SNAPSHOT##*/} gguf=$GGUF_NAME"
"$OLLAMA_BIN" serve &
OLLAMA_PID=$!

for _ in {1..120}; do
  "$OLLAMA_BIN" list >/dev/null 2>&1 && break
  kill -0 "$OLLAMA_PID" 2>/dev/null || die "Ollama exited during startup"
  sleep 0.25
done
"$OLLAMA_BIN" list >/dev/null 2>&1 || die "Ollama did not become ready within 30 seconds"

log "importing cached GGUF as $OLLAMA_MODEL_NAME"
"$OLLAMA_BIN" create "$OLLAMA_MODEL_NAME" -f "$RUNTIME_MODELFILE"
"$OLLAMA_BIN" show "$OLLAMA_MODEL_NAME" >/dev/null \
  || die "Ollama cannot read the imported model"

# `show` only proves the manifest is readable; it does not touch the GPU. On
# 2026-09-04 the gap between "importable" and "resident in VRAM" measured 30
# seconds, and RunPod's load balancer returns 500 at exactly 30.000s, so the
# first request after a cold start was still losing the race. Pay the VRAM
# load and the first prompt eval here, while /ping is still 503.
log "warming $OLLAMA_MODEL_NAME"
warmed=""
for attempt in 1 2 3; do
  if "$OLLAMA_BIN" run "$OLLAMA_MODEL_NAME" "hi" >/dev/null 2>&1; then
    warmed=1
    break
  fi
  log "warm-up attempt $attempt failed; retrying"
  sleep 2
done
[[ -n "$warmed" ]] || die "model never served a warm-up generation"

touch "$READY_FILE"
log "ready"
wait "$OLLAMA_PID"
