# RunPod cached-model deployment

The runtime image in `Dockerfile.cached` contains Ollama and startup logic, but
no model weights. RunPod supplies the published Hugging Face repository through
its host-local cached-model mount:

```text
postpostmodern/refusal-7b
└── refusal-7b-q8.gguf     Q8_0 shipping artifact
```

The entrypoint resolves the Hugging Face snapshot, verifies revision
`c569aa8cd178bb14ab5b961a1022b3762c752efe`, validates the measured Modelfile
settings, imports the local GGUF into Ollama, **then serves a real warm-up
generation**, and only then makes `/ping` healthy. It never downloads weights from
inside a billed worker.

The warm-up was added 2026-09-04. `ollama create` followed by `ollama show` proves
only that the manifest is readable — it never touches the GPU. Measured on a live
worker: entrypoint ready at +36.6s, model actually resident in VRAM at +66.7s, a
30-second window in which `/ping` was green and the model was not loaded. RunPod's
load balancer returns 500 at exactly 30.000s, so that window was a live failure.
`deploy/test-cached-entrypoint.sh` asserts the ORDERING — its mock fails if the
warm-up is called after the ready file exists — and asserts that a failed warm-up
leaves `/ping` red.

The image pins `ollama/ollama:0.32.6`, matching the evaluated shipping runtime. Do
not replace it with `latest` without running the full shipping-artifact
evaluation; changing delivery and runtime together would make any behavioral
difference uninterpretable. This is not hypothetical: on 2026-09-04 a baked-image
build taken from `latest` silently produced 0.33.3 and had to be discarded and
rebuilt. `deploy/build-image.sh` now pins the same version through
`OLLAMA_IMAGE_TAG`.

**Status of the cached-model path as of 2026-09-04: NOT adopted.** Three attempts
are recorded in `docs/runpod-cached-model-deployment.md`. Population does work when
the endpoint is pinned to a data center that both supports network volumes and has
live pool stock (6m33s, versus a >20-minute stall unpinned). But the cached path
lost to the baked image on the measurement that matters, because Ollama copies the
8.1 GB GGUF out of the cache mount into its own blob store on every cold start —
29 seconds, every time. Read that file before spending anything further here. The
live endpoint runs the baked `v4` image.

RunPod injects the endpoint's **Model** value as `MODEL_NAME`; the entrypoint uses
that repository identifier to resolve the cache. `OLLAMA_MODEL_NAME` is separate:
it remains `refusal-7b`, the tag expected by the existing gateway.

## Build and test locally

```bash
./deploy/test-cached-entrypoint.sh
DOCKER_USER=eaglstun ./deploy/build-cached-image.sh v3-cache
TEST_IMAGE=eaglstun/refusal-gpt-runpod:v3-cache ./deploy/test-cached-entrypoint.sh
docker push eaglstun/refusal-gpt-runpod:v3-cache
```

The resolver test is local and free. Building the image does not require the
8 GB GGUF and should be dramatically smaller than the baked `v2` image.

## Configure RunPod

As of 2026-09-04, RunPod's Serverless console exposes cached models but the v2
OpenAPI `CreateEndpointRequest` and `UpdateEndpointRequest` schemas do not expose
a model-cache field. Do not use `deploy/create-endpoint.sh` for this path: it can
create the load-balancing endpoint, but it cannot attach the cache, so the new
image will fail closed after a billable worker starts.

Create or edit the endpoint in the RunPod console:

RunPod's tutorial uses a queue endpoint and a Python `runpod.serverless` handler.
RefusalGPT deliberately stays load-balancing: the deployed gateway already talks
to Ollama's native `/api/chat`, and changing to the queue protocol would change
both the API integration and the evaluated runtime rather than merely changing
model storage.

| Setting             | Value                                  |
| ------------------- | -------------------------------------- |
| Deployment type     | Docker                                 |
| Container image     | `eaglstun/refusal-gpt-runpod:v3-cache` |
| Model               | `postpostmodern/refusal-7b`            |
| Endpoint type       | Load balancing                         |
| GPU pool            | 24 GB Ampere                           |
| Workers             | min 0, max 1                           |
| Idle timeout        | 300 seconds                            |
| FlashBoot           | enabled                                |
| Container disk      | 25 GB                                  |
| HTTP port           | `11434`                                |
| Health port         | `8080` (`/ping`)                       |
| `OLLAMA_HOST`       | `0.0.0.0:11434`                        |
| `OLLAMA_KEEP_ALIVE` | `-1`                                   |
| `PORT`              | `11434`                                |
| `PORT_HEALTH`       | `8080`                                 |

Write the ledger line before saving a new billable endpoint or applying an edit
that starts a release. Keep `workersMax` at 1. RunPod has previously retained a
worker despite min 0, so verify state and spend rather than trusting the save.

## Verify the shipping path

Worker logs must show the expected repository revision and `ready`. Then verify:

```bash
curl -sS https://ENDPOINT_ID.api.runpod.ai/api/tags \
  -H "Authorization: Bearer $RUNPOD_API_KEY"

python3 eval/run_model.py --backend runpod \
  --url https://ENDPOINT_ID.api.runpod.ai \
  --token "$RUNPOD_API_KEY" \
  --model refusal-7b \
  --out runs/preds-q8-cache.jsonl

python3 eval/check.py --pred runs/preds-q8-cache.jsonl
runpodctl billing serverless
```

The cached deployment is acceptable only if the full shipping-artifact eval has
no new hard failures. Cached delivery changes storage and startup, not the model
that was selected on behavior.

Sources: [RunPod cached models](https://docs.runpod.io/serverless/endpoints/model-caching),
[cached-model tutorial](https://docs.runpod.io/tutorials/serverless/model-caching-text),
[Hugging Face model](https://huggingface.co/postpostmodern/refusal-7b).
