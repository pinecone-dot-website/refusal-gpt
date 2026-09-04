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
  run)
    # The warm-up. It must run BEFORE /ping is allowed to go green — that
    # ordering IS the fix, so assert it here rather than trusting the source.
    [[ "$2" == "refusal-7b" ]]
    [[ ! -f "$READY_FILE" ]] || { echo "warm-up ran after ready" >&2; exit 3; }
    touch "$WARM_MARKER"
    [[ -z "${WARMUP_FAILS:-}" ]] || exit 1
    ;;
  *) exit 2 ;;
esac
MOCK
chmod +x "$MOCK_OLLAMA"

READY="$TMP/ready"
WARM="$TMP/warmed"
HF_CACHE_ROOT="$TMP" EXPECTED_MODEL_REVISION="$REVISION" \
  OLLAMA_BIN="$MOCK_OLLAMA" EXPECTED_GGUF="$SNAPSHOT/refusal-7b-q8.gguf" \
  READY_FILE="$READY" WARM_MARKER="$WARM" PORT_HEALTH=0 \
  "$ENTRYPOINT" >"$TMP/startup.log" 2>&1 &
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
[[ -f "$WARM" ]] || {
  cat "$TMP/startup.log" >&2
  echo "became ready without warming the model" >&2
  exit 1
}
kill "$ENTRYPOINT_PID"
wait "$ENTRYPOINT_PID" 2>/dev/null || true

# A ready flag that cannot fail is the bug this fix exists to remove, so prove
# the gate closes: when the warm-up never succeeds, the entrypoint must exit
# and /ping must never have gone green.
rm -f "$READY" "$WARM"
HF_CACHE_ROOT="$TMP" EXPECTED_MODEL_REVISION="$REVISION" \
  OLLAMA_BIN="$MOCK_OLLAMA" EXPECTED_GGUF="$SNAPSHOT/refusal-7b-q8.gguf" \
  READY_FILE="$READY" WARM_MARKER="$WARM" WARMUP_FAILS=1 PORT_HEALTH=0 \
  "$ENTRYPOINT" >"$TMP/warmfail.log" 2>&1 &
FAIL_PID=$!
if wait "$FAIL_PID"; then
  cat "$TMP/warmfail.log" >&2
  echo "entrypoint should exit when the model never warms" >&2
  exit 1
fi
[[ -f "$WARM" ]] || { echo "warm-up was never attempted" >&2; exit 1; }
[[ ! -f "$READY" ]] || {
  cat "$TMP/warmfail.log" >&2
  echo "went ready despite a failed warm-up" >&2
  exit 1
}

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
