#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENTRYPOINT="$HERE/cached-entrypoint.sh"
REVISION="c569aa8cd178bb14ab5b961a1022b3762c752efe"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

SNAPSHOT="$TMP/models--postpostmodern--refusal-7b/snapshots/$REVISION"
mkdir -p "$SNAPSHOT" "$(dirname "$SNAPSHOT")/../refs"
printf '%s\n' "$REVISION" > "$(dirname "$SNAPSHOT")/../refs/main"
cp "$HERE/Modelfile" "$SNAPSHOT/Modelfile"
touch "$SNAPSHOT/refusal-7b-q8.gguf"

resolved="$(
  HF_CACHE_ROOT="$TMP" EXPECTED_MODEL_REVISION="$REVISION" \
    "$ENTRYPOINT" --resolve-only
)"
[[ "$resolved" == "$SNAPSHOT" ]] || {
  echo "wrong snapshot: $resolved" >&2
  exit 1
}

if HF_CACHE_ROOT="$TMP" EXPECTED_MODEL_REVISION="wrong" \
  "$ENTRYPOINT" --resolve-only >/dev/null 2>&1; then
  echo "wrong revision should fail" >&2
  exit 1
fi

rm "$SNAPSHOT/refusal-7b-q8.gguf"
if HF_CACHE_ROOT="$TMP" EXPECTED_MODEL_REVISION="$REVISION" \
  "$ENTRYPOINT" --resolve-only >/dev/null 2>&1; then
  echo "missing GGUF should fail" >&2
  exit 1
fi

# Exercise the full startup path with a fake Ollama binary. It validates that
# FROM was rewritten to the cache path, then stays alive like `ollama serve`.
touch "$SNAPSHOT/refusal-7b-q8.gguf"
MOCK_OLLAMA="$TMP/ollama"
cat > "$MOCK_OLLAMA" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
case "${1:-}" in
  serve)
    trap 'exit 0' TERM INT
    while :; do sleep 1; done
    ;;
  list|show) exit 0 ;;
  create)
    [[ "$2" == "refusal-7b" && "$3" == "-f" ]]
    grep -Fqx "FROM $EXPECTED_GGUF" "$4"
    ;;
  *) exit 2 ;;
esac
MOCK
chmod +x "$MOCK_OLLAMA"

READY="$TMP/ready"
HF_CACHE_ROOT="$TMP" EXPECTED_MODEL_REVISION="$REVISION" \
  OLLAMA_BIN="$MOCK_OLLAMA" EXPECTED_GGUF="$SNAPSHOT/refusal-7b-q8.gguf" \
  READY_FILE="$READY" PORT_HEALTH=0 "$ENTRYPOINT" >"$TMP/startup.log" 2>&1 &
ENTRYPOINT_PID=$!
for _ in {1..40}; do
  [[ -f "$READY" ]] && break
  kill -0 "$ENTRYPOINT_PID" 2>/dev/null || {
    cat "$TMP/startup.log" >&2
    echo "entrypoint exited before ready" >&2
    exit 1
  }
  sleep 0.1
done
[[ -f "$READY" ]] || {
  cat "$TMP/startup.log" >&2
  echo "entrypoint never became ready" >&2
  exit 1
}
kill "$ENTRYPOINT_PID"
wait "$ENTRYPOINT_PID" 2>/dev/null || true

if [[ -n "${TEST_IMAGE:-}" ]]; then
  container_resolved="$(
    docker run --rm --platform linux/amd64 \
      -v "$TMP:/cache:ro" \
      -e HF_CACHE_ROOT=/cache \
      -e EXPECTED_MODEL_REVISION="$REVISION" \
      "$TEST_IMAGE" --resolve-only
  )"
  expected_container_path="/cache/models--postpostmodern--refusal-7b/snapshots/$REVISION"
  [[ "$container_resolved" == "$expected_container_path" ]] || {
    echo "wrong container snapshot: $container_resolved" >&2
    exit 1
  }
fi

echo "cached entrypoint: PASS"
