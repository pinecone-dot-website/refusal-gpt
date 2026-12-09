#!/usr/bin/env bash
# Build the RunPod image for refusal-7b.
#
# Adapted from an earlier project's build-image.sh, with one
# change: the /ping health responder is baked in from the START rather than
# layered on as a v3. That project burned three endpoint creations (~$0.16 and an
# evening) discovering that RunPod's load balancer probes GET /ping, ignores
# HEALTH_CHECK_PATH, and that Ollama 404s it — so the worker boots, loads the
# model, reports RUNNING, and never receives a single request. It looks perfectly
# healthy from the control plane the whole time. See that project's HOSTING.md.
#
#   DOCKER_USER=<user> ./deploy/build-image.sh [tag]
set -euo pipefail

DOCKER_USER="${DOCKER_USER:?set DOCKER_USER}"
MODEL="${MODEL:-refusal-7b}"
TAG="${1:-v1}"
IMAGE="${DOCKER_USER}/refusal-gpt-runpod:${TAG}"
# PINNED, not `latest`. The shipping v3 image runs Ollama 0.32.6, and this
# project has measured that the RUNTIME — not the quantization — is what moves
# behaviour: 38 of 68 answers change between MLX fp16 and GGUF f16 on identical
# weights (docs/runtime-divergence.md). A build that silently picked up 0.33.3
# would change the entrypoint and the inference engine in the same step, and
# any behavioural difference afterwards would be uninterpretable. Bump this
# deliberately, and re-run the full shipping-artifact eval when you do.
OLLAMA_IMAGE_TAG="${OLLAMA_IMAGE_TAG:-0.32.6}"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

ollama list | awk '{print $1}' | grep -qE "^${MODEL}(:|$)" \
  || { echo "missing ollama model: $MODEL — run deploy/make-gguf.sh first" >&2; exit 1; }

BLOB="$(ollama show "$MODEL" --modelfile | awk '/^FROM/ {print $2; exit}')"
echo "[copy] $MODEL <- $(du -h "$BLOB" | cut -f1)"
cp "$BLOB" "$WORK/${MODEL}.gguf"
# Preserve TEMPLATE / SYSTEM / PARAMETER exactly; only repoint FROM.
ollama show "$MODEL" --modelfile \
  | awk -v f="/tmp/${MODEL}.gguf" '/^FROM/{print "FROM " f; next} {print}' \
  > "$WORK/Modelfile.${MODEL}"

# The /ping responder. Runs on its own port; nothing proxies API traffic, so
# streaming and long generations behave exactly as they do locally.
#
# It answers 503 until the model has actually served a generation. The earlier
# version answered 200 unconditionally, before `ollama serve` had even started.
# RunPod routes traffic the instant /ping is 200, so the first request after
# every cold start paid the VRAM load itself. Measured 2026-09-04: the load
# balancer returns 500 at exactly 30.000s, a cold llama-server load is ~23s
# plus prompt eval, and the shipping v3 request measured 26.8s — about three
# seconds under the cliff. Every visitor who woke a cold worker was getting
# the gateway's canned fallback, invisibly, because /api/chat degrades by
# design and never returns 5xx.
cat > "$WORK/entrypoint.sh" <<'ENTRY'
#!/usr/bin/env bash
set -euo pipefail
HEALTH_PORT="${PORT_HEALTH:-8080}"
READY_FILE="${READY_FILE:-/tmp/refusal-model-ready}"
MODEL="${OLLAMA_MODEL_NAME:-refusal-7b}"
OLLAMA_BIN="${OLLAMA_BIN:-/bin/ollama}"

log() { printf '[refusal] %s\n' "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }

rm -f "$READY_FILE"

python3 - "$READY_FILE" "$HEALTH_PORT" <<'PY' &
import http.server, os, sys
ready_file, port = sys.argv[1], int(sys.argv[2])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?", 1)[0] != "/ping":
            self.send_error(404); return
        ready = os.path.isfile(ready_file)
        body = b"ok" if ready else b"loading"
        self.send_response(200 if ready else 503)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass   # the probe fires once a second, forever
http.server.ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
PY
HEALTH_PID=$!

OLLAMA_PID=""
cleanup() {
  [[ -z "$HEALTH_PID" ]] || kill "$HEALTH_PID" 2>/dev/null || true
  [[ -z "$OLLAMA_PID" ]] || kill "$OLLAMA_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

"$OLLAMA_BIN" serve &
OLLAMA_PID=$!

for _ in {1..120}; do
  "$OLLAMA_BIN" list >/dev/null 2>&1 && break
  kill -0 "$OLLAMA_PID" 2>/dev/null || die "Ollama exited during startup"
  sleep 0.25
done
"$OLLAMA_BIN" list >/dev/null 2>&1 || die "Ollama did not become ready within 30 seconds"

# The warm-up is the point of this file: pay the VRAM load and the first
# prompt eval here, off the request path, while /ping is still 503.
log "warming $MODEL"
warmed=""
for attempt in 1 2 3; do
  if "$OLLAMA_BIN" run "$MODEL" "hi" >/dev/null 2>&1; then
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
ENTRY

cat > "$WORK/Dockerfile" <<DOCKERFILE
# Multi-stage so the raw GGUF isn't carried twice (~8GB saved).
FROM ollama/ollama:${OLLAMA_IMAGE_TAG} AS builder
COPY ${MODEL}.gguf /tmp/
COPY Modelfile.${MODEL} /tmp/
RUN /usr/bin/ollama serve & \\
    SP=\$! && sleep 8 && \\
    /usr/bin/ollama create ${MODEL} -f /tmp/Modelfile.${MODEL} && \\
    kill \$SP && sleep 2

FROM ollama/ollama:${OLLAMA_IMAGE_TAG}
COPY --from=builder /root/.ollama/models /root/.ollama/models
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh \\
 && (python3 -V >/dev/null 2>&1 || (apt-get update \\
     && apt-get install -y --no-install-recommends python3 \\
     && rm -rf /var/lib/apt/lists/*))
ENV OLLAMA_HOST=0.0.0.0:11434 OLLAMA_KEEP_ALIVE=5m PORT_HEALTH=8080
EXPOSE 11434 8080
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD []
DOCKERFILE

echo "[build] $IMAGE (linux/amd64)"
( cd "$WORK" && docker build --platform linux/amd64 -t "$IMAGE" . )

echo
echo "built: $IMAGE"
docker images "$IMAGE" --format "  size: {{.Size}}"
echo
echo "VERIFY LOCALLY BEFORE RENTING A GPU — this check costs nothing and would"
echo "have saved that earlier project two of its three endpoint creations:"
echo "  docker run --rm -p 18080:8080 -p 11500:11434 $IMAGE &"
echo "  curl -s localhost:18080/ping   # must print ok"
echo "  curl -s localhost:11500/api/tags | head -c 200"
echo
echo "then: docker push $IMAGE"
