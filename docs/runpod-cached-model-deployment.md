# RunPod cached-model deployment record

Date: 2026-09-04 (America/Boise; RunPod event times below are UTC)

## Outcome

The cache-aware image was built, tested, and published successfully, but the first live
cached-model rollout was **not shippable**. RunPod kept the worker in platform-side
`INITIALIZING` / `image ready, model pending download` for more than 20 minutes. The
load-balancer request hit RunPod's five-minute worker-wait limit before the container was
ever launched. The live endpoint was rolled back to the known-good baked-weight `v3`
image and its model reference was cleared.

Current live state after rollback:

- Endpoint: `t1zqdrkpazsot4` (`refusal-gpt`, `LOAD_BALANCER`)
- Image: `eaglstun/refusal-gpt-runpod:v3`
- Cached model references: none
- GPU pool: `AMPERE_24`
- `workersMin: 0`, `workersMax: 1`, `idleTimeout: 300`
- Scaler: `REQUEST_COUNT`, threshold 1
- Template: `kkt0wnp5jc`, container disk 25 GB
- Ports: `8080/http`, `11434/http`
- Environment restored to `OLLAMA_HOST`, `OLLAMA_KEEP_ALIVE`, `PORT`, and
  `PORT_HEALTH`; the temporary `MODEL_REPO` override was removed

A post-rollback live request succeeded and returned the expected refusal:

> Python has its own. Don't implement it yourself.

Ollama reported 26.8 seconds total for that request, including 17.3 seconds loading the
model. RunPod loaded the known-good `v3` image from cached layers and reported the worker
ready in about 35 seconds.

## Published cache-aware image

- Tag: `eaglstun/refusal-gpt-runpod:v3-cache`
- OCI index digest:
  `sha256:afe55c8d497b9ba758f683603b4837698dc9ec3d0cc26d341cbbac65915ed09b`
- `linux/amd64` manifest digest:
  `sha256:f4c2d95fc616592f9b89dce5c3683ea4b7131e6fa37dda1b1d381dee07ed5bae`
- Runtime: `ollama/ollama:0.32.6`
- Local unpacked size: 2.53 GB
- Effective Docker build context: 75 bytes
- Model weights are not present in the image

The exact release tag passed `deploy/test-cached-entrypoint.sh` using a synthetic,
read-only RunPod cache mount in a real `linux/amd64` container. A clean no-cache build
also passed before the release tag was built.

## Model artifact

- Hugging Face repository: `postpostmodern/refusal-7b`
- Shipping revision:
  `c569aa8cd178bb14ab5b961a1022b3762c752efe`
- Cached-model reference used for the live attempt:
  `https://huggingface.co/postpostmodern/refusal-7b:c569aa8cd178bb14ab5b961a1022b3762c752efe`
- Expected GGUF: `refusal-7b-q8.gguf`
- Expected manifest: `Modelfile`
- Other repository files observed: `.gitattributes`, `README.md`

The entrypoint resolves RunPod's Hugging Face cache under:

```text
/runpod-volume/huggingface-cache/hub/
  models--postpostmodern--refusal-7b/
    refs/main
    snapshots/<revision>/
```

It prefers `refs/main`; if that is absent it accepts exactly one snapshot. It refuses to
guess between multiple snapshots. Before starting Ollama it verifies:

- the snapshot revision is the shipping revision above;
- the GGUF and Modelfile both exist;
- the system prompt is exactly `RefusalGPT.`;
- temperature is 0, context is 8192, and repeat penalty is 1.1;
- the Modelfile has exactly one `FROM` instruction.

Only `FROM` is rewritten, pointing it at the mounted GGUF. No weight download fallback
exists. `/ping` returns 503 until `ollama create` finishes and the imported model can be
read, then returns 200. This prevents RunPod from routing traffic into the one-time
Ollama import.

The endpoint template explicitly set `MODEL_REPO=postpostmodern/refusal-7b` during the
attempt. This avoids depending on the exact formatting of RunPod's injected
`MODEL_NAME`. The variable was removed during rollback because `v3` does not use it.

## Why the Ollama load-balancer architecture was retained

RunPod's text caching tutorial demonstrates a queue/Transformers worker. The shipping
gateway in this project speaks Ollama's native `/api/chat` protocol to a load-balancing
endpoint. Changing to a queue worker would also require a gateway protocol migration
and would confound the cache experiment. Therefore this attempt kept:

- endpoint type `LOAD_BALANCER`;
- native Ollama `/api/chat`;
- application/runtime code in the container;
- only the Hugging Face repository supplied by RunPod's model cache.

RunPod caches a Hugging Face snapshot; it does not build an Ollama manifest or populate
Ollama's blob store. The custom entrypoint is therefore required even when the endpoint
has a Model configured.

## Live rollout timeline and measurements

RunPod release history records:

- 17:19:51 UTC: template release changed from `v3` to `v3-cache` and added
  `MODEL_REPO` (release version 5).
- 17:22:50 UTC: worker `4ij8xhm1es66ob` began pulling `v3-cache`.
- 17:22:52 UTC: image pull completed. Logs showed the exact OCI index digest above,
  followed by `image ready, model pending download`.
- The model diagnostic resolved the requested revision to model-version UUID
  `1a4caeec-4f2b-4cd7-8919-20cdd4e8b69b`. No `failurePhase` or `failureReason` was
  reported.
- A live `/api/chat` request waited five minutes and returned HTTP 400 with
  `timed out waiting for worker`.
- For more than 20 minutes, RunPod continued to report the worker as `INITIALIZING`,
  `mountPath: null`, and no failure. There was no container output because the platform
  had not launched the container.
- 17:43:23 UTC: the template was restored to `v3` and the original environment
  (release version 6).
- The cached-model reference was cleared. Model diagnostics then returned
  `modelReferences: []`.
- The v2 releases API reported endpoint version 7, rollout complete, 100% on latest,
  one worker on latest.
- After the final successful inference and the 300-second idle window, the v1 worker
  records showed every returned worker with `desiredStatus: EXITED`. RunPod recorded the
  active worker as exited at 18:24:46 UTC.

The crucial measurement is that the image itself was not the cold-start bottleneck:
the cache-aware image took roughly two seconds to pull on that host. Model population
alone exceeded 20 minutes and the public request limit.

RunPod documents cache population as not billed worker time. This attempt is consistent
with that mechanism because the container never started during the cache wait, but the
billing ledger had not settled a 2026-09-04 row for this endpoint when checked. Do not
turn that absence into a `$0.00` claim. Recheck with `runpodctl billing serverless` after
settlement; it is the only authoritative source used by this project.

## RunPod API and CLI findings

### The console was not required, but the installed CLI was broken

`runpodctl serverless update --help` exposes the now-supported option:

```text
--model-reference https://huggingface.co/<org>/<repo>:<revision>
```

Both the installed `runpodctl 2.8.0-22dc71f` and the official `v2.12.0` release failed
before applying the update:

```text
Variable "$input" got invalid value "" at "input.flashBootType";
Value "" does not exist in "FlashBootType" enum.
```

RunPod's current main branch fixes that exact issue by translating the legacy REST
`flashboot` boolean into the GraphQL `FlashBootType` enum. The source was cloned into a
temporary directory at commit:

```text
09e979c6d407c6f7c764f6e97badafe5348c8372
```

No replacement CLI was installed. The official `v2.12.0` arm64 asset was also downloaded
only to `/private/tmp`; its SHA-256 matched RunPod's published value:

```text
ea5d936c0d9df23f7b2ff667480cb5a8344ac29b7c769751182c6180f4277408
```

### Current main still fails on this legacy endpoint without a compatibility patch

After the flashboot fix, current main failed with:

```text
gpuId(s) is required for a gpu endpoint
```

Cause: this endpoint's v1 REST representation returns the legacy field
`gpuTypeIds` but no `gpuIds`. GraphQL `saveEndpoint` is a full replacement and requires
the serverless pool ID in `gpuIds`. The three legacy GPU type names all resolve to the
existing `AMPERE_24` pool, which the v2 endpoint API and worker metadata independently
confirmed.

A temporary patch added `gpuTypeIds` to the client's endpoint decoder and called its
existing `ResolveServerlessGpuPoolID` before `saveEndpoint` when `gpuIds` was empty.
`go test ./internal/api` passed. That one-off client successfully attached and later
cleared the model without changing the endpoint's pool or scaling guardrails. The patch
exists only under `/private/tmp`; it is not a project dependency.

### Read APIs disagree about model references

After a successful GraphQL update:

- the v1 REST endpoint still returned `modelReferences: null`;
- the v2 endpoint view also returned `modelReferences: null`;
- RunPod's GraphQL-backed `serverless model-status` correctly returned the configured
  reference and exact revision;
- after clearing, `model-status` correctly returned an empty array.

Therefore REST endpoint JSON is not evidence that a cached model is absent. Use the
GraphQL-backed model-status path (or the console) for this field.

### Model diagnostics have limited progress visibility

The new `serverless model-status` command exposes model reference, version hash, version
UUID, worker state, assignment state, mount path, and failure phase/reason. It does not
expose download byte count or percentage. During this attempt `mountPath` and
`machineAssignmentStatus` were null throughout most of the download, while the only
system log was `model pending download`. This is insufficient to distinguish slow
progress from a hung population job before a platform timeout or failure appears.

### Native load-balancer requests do not appear in queue health counters

During a successful native `/api/chat` call, the health endpoint continued to show zero
jobs and `running: 0`. Those counters are queue-oriented and cannot be used to prove that
a load-balancer request was or was not dispatched. The actual HTTP response is the
verification source.

The account control-plane API key differs from the internal endpoint secret injected
into workers, but the account key successfully authenticated the native endpoint call.
No credentials or credential values are recorded here.

## Billing and worker-count observations

`runpodctl billing serverless` had no settled 2026-09-04 row for endpoint
`t1zqdrkpazsot4` at the time of verification. Cost for this experiment is therefore
unknown, not zero. Historical billing rows remained unchanged.

The v1 `includeWorkers` response retained exited workers alongside the active worker;
three returned worker objects did not mean three billable workers. `workersMax` remained
1 throughout. This is another reason not to infer spend by counting response objects.

The post-timeout APIs also disagreed about scale-down. After v1 showed all workers with
`desiredStatus: EXITED`, the health endpoint still claimed `running: 1`, and
`model-status` retained one `IDLE` plus two `INITIALIZING` historical worker records.
For this check, the per-worker desired state and RunPod's explicit exit timestamp were
the useful evidence; aggregate health and unfiltered model-status were stale.

## Safe next experiment

Do not retry cache population on the public endpoint. Create a disposable load-balancer
test endpoint with:

- image `eaglstun/refusal-gpt-runpod:v3-cache`;
- the exact pinned model reference used above;
- pool `AMPERE_24`;
- `workersMin: 0`, `workersMax: 1`;
- a ledger entry before creation;
- the same template ports and environment.

Let it populate outside the public request path, observe beyond 20 minutes if RunPod
continues to report real progress, and require all of the following before promoting the
live endpoint:

1. a non-null mount path or equivalent successful model-assignment evidence;
2. container logs resolving the expected cache snapshot;
3. the entrypoint logging the expected revision and GGUF;
4. `/ping` becoming ready only after `ollama create`;
5. a real `/api/chat` response with expected refusal behavior;
6. a second cold start demonstrating host-cache reuse;
7. authoritative billing review;
8. deletion of the test endpoint followed by a fresh query proving teardown.

Only after that should the public endpoint be changed again. The rollback remains:
clear model references, restore image `v3`, and restore the original environment.

## Files implementing the cached path

- `deploy/Dockerfile.cached`
- `deploy/Dockerfile.cached.dockerignore`
- `deploy/cached-entrypoint.sh`
- `deploy/build-cached-image.sh`
- `deploy/test-cached-entrypoint.sh`
- `deploy/CACHED_MODEL.md`

The configuration attempt and rollback are also recorded as append-only entries in
`runs/ledger.jsonl`.

## Documentation investigation, 2026-09-04 (no resources created, $0.00)

Read after the rollback, before any retry. Sources are RunPod's own documentation and
engineering blog; every claim below names where it came from. Nothing was deployed.

### The model artifact is not the problem

`postpostmodern/refusal-7b` at revision `c569aa8cd178bb14ab5b961a1022b3762c752efe` is
public, ungated, and 8.1 GB across four files (`refusal-7b-q8.gguf` 8,098,525,600 bytes,
plus `Modelfile`, `README.md`, `.gitattributes`). RunPod states cached models "work with
any model hosted on Hugging Face, including: Public models, Gated models, Private
models." The cache is a raw Hugging Face snapshot fetch, so a GGUF-only repository is
not excluded. The documented "repositories with multiple quantization versions download
all versions" caveat does not apply — there is exactly one.

**Do not spend another attempt on a format or revision hypothesis.** It was checked.

### The failure is structural, not a fluke, and it will recur on any live LOAD_BALANCER endpoint

Two documented behaviours combine badly:

- Cached models: "If no cached host machines are available, the system delays starting
  your workers until the model is downloaded onto the machine where your workers will
  run." A worker does not start until its model is verified.
- Load-balancing endpoints route requests directly at workers and fail the request when
  no worker becomes available in time.

With `workersMin: 0` and an unpopulated cache, the first request must therefore wait out
the entire first population. **There is no setting that avoids this.** Attaching a cached
model to a min-0 load-balancing endpoint is, by construction, an outage lasting as long
as first population — which is exactly what was observed. The 2026-09-04 attempt did not
merely hit a bug; the architecture guaranteed a failed live request even on the happy
path.

Consequence for this project: first population must ALWAYS happen off the public request
path. This is now a structural reason for the disposable-test-endpoint plan, not just
caution.

### Twenty minutes was a genuine stall, not slow progress

RunPod's Model Store engineering post states hosts reporting no progress for "about five
minutes" are treated as stalled, with fallback to origin download. The observed wait
exceeded 20 minutes with `mountPath: null` and no failure phase, so either the stall
detector did not fire or it fired and re-stalled. Other users report the same
"image ready, downloading model files" wedge persisting over an hour while healthy
workers complete in minutes, described as intermittent platform behaviour.

Treat a >7-minute population with no mount path as a failed attempt, not a slow one.

### RUNPOD_INIT_TIMEOUT is the wrong knob — do not reach for it

RunPod documents: "If cold start exceeds 7 minutes, the worker is marked unhealthy.
Extend with `RUNPOD_INIT_TIMEOUT=800` (seconds)." This governs **worker initialization**.
During this attempt the container never launched; the wait was platform-side model
population. Raising this variable would not have changed the outcome and would only
lengthen the window in which a live endpoint serves errors.

### Data-center pinning is the untested lever

The Model Store uses locality-aware placement over three tiers: host-local, then a
data-center network volume, then remote origin. A host that finishes a pull "uploads to
the network volume async" so other hosts in that data center can use it.

Endpoint `t1zqdrkpazsot4` has `dataCenterIds: []` — all data centers. A population that
succeeds in one data center therefore does nothing for a worker later scheduled in
another, and the population may repeat. RunPod's endpoint settings warn the trade-off
directly: "Restrict your endpoint to specific regions. For maximum availability, allow
all data centers: restricting decreases the available GPU pool."

**This is the variable the next experiment should actually manipulate.** An unpinned
endpoint makes cache population unobservable and non-transferable.

### Amendments to the "Safe next experiment" section above

1. Pin the disposable test endpoint to exactly ONE data center. Otherwise a successful
   population cannot be attributed and will not transfer to the live endpoint.
2. Add a promotion gate: after the test endpoint is warm, verify that a SECOND endpoint
   pinned to the same data center also starts fast. If it does not, the network-volume
   tier is not working for this repository and the whole approach yields nothing beyond
   one lucky host.
3. Do not set `RUNPOD_INIT_TIMEOUT`; it does not govern this wait.
4. Abort the attempt at 7 minutes with no mount path rather than waiting 20.

### Whether this is worth doing at all

Measured baseline from the rollback: the baked `v3` image loaded from cached layers with
the worker ready in about 35 seconds, and Ollama loaded the model in 17.3 seconds of a
26.8-second request. The cached-model path replaces an 8 GB image-layer pull with an 8 GB
cache mount. On an already-warm host it should win; on a cold host it can lose, and it
carries the first-population outage property described above.

The problem being solved should be stated in numbers before the next billable attempt.
If the target is cold-start latency, the baseline to beat is ~35 seconds to ready, which
the existing baked image already achieves from layer cache.

Sources: RunPod cached models (`docs.runpod.io/serverless/endpoints/model-caching`),
endpoint settings (`/serverless/endpoints/endpoint-configurations`), optimization
(`/serverless/development/optimization`), Model Store engineering post
(`runpod.io/blog/building-runpods-model-store`), `runpod-workers/model-store-cache-example`,
Hugging Face repository metadata API.

### Two open cost items, unrelated to the cache experiment

- `runpodctl billing serverless` still has NO settled 2026-09-04 row for
  `t1zqdrkpazsot4`. The experiment's cost remains unknown, not $0.00.
- A 2026-09-04 row exists for endpoint `k4ji23eemf5o2j`: $1.51, 5,181,577 ms billed,
  540 GB-disk. That endpoint does not appear in the current endpoint listing and has no
  ledger entry in this repo.
- Network volume `bardtown-npc-models` (15 GB, `US-IL-1`, id `7tfxebm4j6`) is attached to
  no pod or endpoint and bills continuously.

## Cold-start decomposition, measured 2026-09-04 (read-only, $0.00)

The "about 35 seconds" figure recorded earlier in this file is a WARM-HOST BEST CASE and
must not be used as the cold-start baseline. It was measured immediately after the same
machine had pulled `v3-cache`, so `v3`'s shared 2.372 GB `ollama/ollama` base layer was
already local. The operator reports never observing 35 seconds in normal use, and the
measurements below explain why.

### Image sizes (Docker Hub registry manifests, linux/amd64, compressed)

| Tag        | Layers | Compressed total | Largest layer                   |
| ---------- | ------ | ---------------- | ------------------------------- |
| `v2`       | 7      | 9.15 GB          | 6.618 GB (weights)              |
| `v3`       | 7      | 10.30 GB         | 7.763 GB (weights)              |
| `v3-cache` | 7      | 2.53 GB          | 2.372 GB (`ollama/ollama` base) |

All three share the same 2.372 GB base layer `sha256:1d42b9ea75608953e…`. The cache-aware
image removes 7.763 GB from the pull. The `v3-cache` amd64 digest matches the release
recorded earlier in this file.

### Placement is scattered, so the layer cache almost never hits

A live scale-up observed at 18:35:47–18:36:21 UTC placed worker slots in THREE different
data centers within 34 seconds:

| Worker           | Data center | GPU                                |
| ---------------- | ----------- | ---------------------------------- |
| `oep2mxzx9p1y8w` | `US-WA-1`   | RTX PRO 6000 Blackwell MIG 1g.24gb |
| `vrl4osjkizlnw8` | `CA-MTL-1`  | RTX A5000                          |
| `17zf3cqil816aa` | `US-NE-1`   | RTX PRO 6000 Blackwell MIG 1g.24gb |

The endpoint has `dataCenterIds: []` (all data centers) and `workersMin: 0`. Therefore
every request arriving after the 300-second idle window is a cold start, and that cold
start has a high probability of landing on a host that has never held this image and must
pull 10.30 GB from Docker Hub.

**Image pull is the dominant cold-start term. The 17.3-second Ollama model load is not.**

`FLASHBOOT` is enabled and cannot compensate: it retains worker state on a host, and
placement rarely returns to the same host.

### Consequence for the cached-model plan

Cached models target the correct term — they remove 7.763 GB from the critical path. But
cache locality is host-first with a data-center network-volume second tier, so scattered
placement misses the model cache for the same reason it misses the layer cache. The
failure mode then changes from "slow Docker Hub pull" to "wait on RunPod's population
job", which is the >20-minute wedge already recorded above.

**Revised ordering. Pin the data center BEFORE testing cached models.** It is free, changes
no image, makes FlashBoot and the host layer cache effective by returning to a small host
set, and is a precondition for any cache measurement being attributable rather than a dice
roll. The documented trade-off is real and must be measured, not assumed: "For maximum
availability, allow all data centers: restricting decreases the available GPU pool." With
pool `AMPERE_24` and `workersMax: 1`, pinning is an availability risk.

Note that the observed placement used `RTX PRO 6000 Blackwell MIG 1g.24gb` and `RTX A5000`
under the `AMPERE_24` pool label. Pool membership is broader than the pool name suggests;
do not assume a pinned data center offers the same hardware mix.

### Third option not yet evaluated: network volume

Network volume `bardtown-npc-models` (15 GB, `US-IL-1`, `7tfxebm4j6`) already exists and is
attached to nothing. Placing the 8.1 GB GGUF on a network volume and pinning the endpoint
to that data center would run the 2.53 GB image with no weights pull and no dependency on
RunPod's model-store population job. RunPod states cached models "load significantly faster
than the same model loaded from a network volume", so this is the slower ceiling — but it is
deterministic and operator-controlled, which the failed attempt was not. Network volume
storage is billed per GB-month whether or not it is attached.

### Ordering for the next experiment

1. Pin the data center. Free. Measure cold start and measure availability/throttling.
2. Only if that is insufficient, evaluate network volume OR cached models — pinned, on a
   disposable endpoint, with the promotion gates already listed above.
3. State the target cold-start number before spending. The current baseline is a 10.30 GB
   pull plus ~17 s model load, NOT 35 seconds.

## Attempt 2: US-WA-1 pin on a disposable endpoint, 2026-09-04 (cost unknown, not $0)

The single variable changed from attempt 1 was `dataCenterIds: ["US-WA-1"]` (a data center
with `networkVolumeTypes: ["STANDARD"]`, so structurally able to hold the Model Store's
data-center cache tier). Everything else matched attempt 1: `v3-cache`, the pinned model
reference, `AMPERE_24`, `LOAD_BALANCER`, `workersMin: 0`, `workersMax: 1`, `idleTimeout: 300`,
`FLASHBOOT`, 25 GB disk, the same ports and environment. `RUNPOD_INIT_TIMEOUT` was not set.
The live endpoint `t1zqdrkpazsot4` was queried read-only and never modified.

### Outcome

**The data-center-pin hypothesis is UNTESTED.** Population never started under the pin,
because the pinned endpoint could not obtain a worker at all. Nothing about cache
behaviour was measured. The second cold start, the number the experiment existed to
produce, was never reached.

### Timeline (UTC)

| Time              | Event                                                                                                                                                                    |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 18:49:03          | `PENDING` ledger line written                                                                                                                                            |
| 18:49:12          | Endpoint `6csvkypz697zkb` created via v2 REST with `dataCenterIds: ["US-WA-1"]`; v2 GET confirmed the pin                                                                |
| 18:49:21          | Model reference attached with the patched `runpodctl-fixed serverless update --model-reference`                                                                          |
| 18:49:24          | Worker `67cauu2ya61qgp` started, `machineAssignmentStatus: ASSIGNED`, `mountPath: null`                                                                                  |
| 18:49:31          | v2 GET now showed **`dataCenterIds: []`** — the attach had cleared the pin (see below)                                                                                   |
| 18:49:31–18:49:50 | Worker system log: `v3-cache` pulled from scratch in **19 s**, digest `sha256:afe55c8d…`, then `image ready, initializing model files`                                   |
| 18:49:5x          | `list-endpoint-workers`: the worker is in **`CA-MTL-1`** on an RTX A5000 — the data center the hypothesis says cannot cache                                              |
| 18:50:33–18:51:42 | Polls every ~30 s: `INITIALIZING`, `ASSIGNED`, `mountPath: null`, no failure phase                                                                                       |
| 18:53:13          | Worker status **`THROTTLED`**, still `ASSIGNED`, still `mountPath: null` (3m49s after start)                                                                             |
| 18:54:01          | Re-attach with the further-patched client and `RUNPODCTL_LOCATIONS=US-WA-1`; v2 GET confirmed `dataCenterIds: ["US-WA-1"]`, model reference retained, endpoint version 3 |
| 18:54:14          | Worker roster empty; the CA-MTL-1 worker was retired by the config change after **4m37s with no mount path**                                                             |
| 18:54:57–18:59:04 | Nine polls, no worker appeared under the pin                                                                                                                             |
| 19:00:09          | One real `/api/chat` request sent to the test endpoint (not the public site) to force scale-up                                                                           |
| 19:00:12–19:04:19 | Nine more polls, still zero workers; `list-endpoint-workers` and `/health` agreed                                                                                        |
| 19:05:11          | The request returned **HTTP 400 `timed out waiting for worker` after 301.2 s**                                                                                           |
| 19:07:14          | Final poll, 13 minutes after the pin, 7 after the trigger: zero workers. Aborted.                                                                                        |
| 19:07:3x          | Endpoint deleted (204). v2 GET → 404; listing shows only `t1zqdrkpazsot4`, unchanged; patched-client v1 GET → 404; template `p5b9yalabb` → 404                           |

### Why no worker: US-WA-1 had no `AMPERE_24` stock

Per-data-center SERVERLESS availability, read at 19:05 UTC, for every GPU type observed
under the `AMPERE_24` label in this project:

| GPU type                           | Data centers with any serverless stock          |
| ---------------------------------- | ----------------------------------------------- |
| RTX A5000                          | CA-MTL-1 (MEDIUM), EU-SE-1 (LOW), US-IL-1 (LOW) |
| RTX 3090                           | EU-CZ-1 (LOW)                                   |
| L4                                 | EUR-IS-1 (LOW), US-MO-2 (LOW)                   |
| RTX PRO 6000 Blackwell MIG 1g.24gb | US-NE-1 (LOW)                                   |

**US-WA-1 appears in none of them.** The "confirmed live `AMPERE_24` capacity minutes ago"
in the plan was a PRO 6000 MIG worker at 18:35 UTC; by 19:05 that type's only stock was in
US-NE-1, where the live endpoint's current worker (`17zf3cqil816aa`, started 18:36:21) is
also sitting. Stock in this pool moves between data centers on a timescale of tens of
minutes. RunPod's own warning — "restricting decreases the available GPU pool" — was
measured here as: zero pool, for the entire 13-minute window, on a pool whose global
status was `Low` for every member.

This is the same availability risk the cold-start decomposition section flagged as
"must be measured, not assumed". It is now measured, once, and it was total.

### Incidental finding 1: the patched CLI clears the data-center pin

`runpodctl-fixed serverless update --model-reference …` round-trips the endpoint through
REST v1 `GET /v1/endpoints/{id}` and then calls GraphQL `saveEndpoint`, which is a full
replacement. For an endpoint created through the v2 API, the v1 GET returns **no
`locations` field**, so the client sent `locations: ""` and RunPod cleared the pin. The v2
GET showed `dataCenterIds: ["US-WA-1"]` at 18:49:12 and `[]` at 18:49:31, with the attach
in between. Nothing else was lost: workers, idle timeout, scaler, ports, env, image and
disk all survived.

This is the same class of bug as the `gpuIds` one recorded above (v1 read shape does not
round-trip into the GraphQL write shape). A second one-off patch in
`/private/tmp/runpodctl-fix-20260904/internal/api/endpoints.go` reads
`RUNPODCTL_LOCATIONS` and, when set, sends it as `locations`. With
`RUNPODCTL_LOCATIONS=US-WA-1` the re-attach at 18:54:01 kept the pin and the model
reference. The v2 `PATCH /v2/serverless/{id}` schema (`UpdateEndpointRequest`) exposes no
`dataCenterIds` and no model field, so REST cannot repair either one after the fact; the
patched client is still the only working path, and it must be run with
`RUNPODCTL_LOCATIONS` set on any pinned endpoint. **Attempt 1's live endpoint was never
pinned, so this bug did not affect it; it would silently un-pin any future one.**

### Incidental finding 2: the unpinned window replicated attempt 1's shape in CA-MTL-1

For the 4m37s the endpoint was accidentally unpinned it behaved exactly like attempt 1:
RunPod spawned a population worker on its own within 12 s of the attach (no request was
sent), placed it in **CA-MTL-1**, pulled the 2.53 GB image in 19 s, logged `image ready,
initializing model files`, and then reported `ASSIGNED` with `mountPath: null` and no
failure phase until the worker went `THROTTLED` at 3m49s. It was retired by the re-pin
before the 7-minute mark, so this is not a complete observation, and it neither confirms
nor refutes that CA-MTL-1 population would have finished. What it does show: with the pin
absent, the scheduler's first choice for this pool was CA-MTL-1 both times we have looked
(the attempt-1 worker's data center was not recorded; the 18:35 scale-up put one of three
workers there; this one went there outright). A5000 stock was `MEDIUM` in CA-MTL-1 and
absent nearly everywhere else, which is sufficient explanation without invoking the cache.

Also note the asymmetry: the unpinned attach auto-spawned a population worker; the pinned
re-attach did not, and a real request could not get one either. Whether that is "no
capacity" or "population workers are only spawned on first attach" cannot be separated
from this run, because both were true at once.

### Billing

`runpodctl billing serverless` at 19:07 UTC: no row for `6csvkypz697zkb`. Cost is
**unknown, not $0**. No container ever started on the endpoint, and the one worker never
left platform-side initialisation, so the expected settled figure is small, but that is an
expectation and not a reading. The same call showed two things worth acting on:

- `t1zqdrkpazsot4` now HAS a settled 2026-09-04 row: **$0.0853, 465,424 ms, 75 GB-disk**.
  The attempt-1 cost question above is therefore answered at the day level, though the row
  cannot be split between the failed cached attempt and the rollback verification.
- `k4ji23eemf5o2j`: **$2.12, 7,281,613 ms**, up from $1.51 / 5,181,577 ms earlier in the
  day. It is still accruing. It is not in the endpoint listing and has no ledger entry in
  this repo.

### What the next experiment should be

1. **Do not pin to a data center by name. Pin to a data center that has stock at the
   moment of the run, and pick it with `get-gpu-type … product: SERVERLESS`** (the only
   read-only surface that reports per-data-center serverless stock). At 19:05 UTC the only
   network-volume-capable data center with any `AMPERE_24`-pool stock was **US-NE-1**
   (`networkVolumeTypes: ["STANDARD"]`, PRO 6000 MIG, `LOW`). CA-MTL-1 had the most stock
   and cannot hold the DC cache tier. That combination — stock lives where the cache
   cannot — is itself a result, and it argues against the cached-model path for this pool.
2. If the pin experiment is repeated: create via v2 REST with the pin, attach with
   `RUNPODCTL_LOCATIONS=<dc> runpodctl-fixed serverless update --model-reference …`, and
   **verify `dataCenterIds` with a v2 GET immediately after the attach**, before reading
   any worker state. The pin is the variable; confirm it survived before the clock starts.
3. Widen the pool before pinning, or accept that a pinned `AMPERE_24` endpoint with
   `workersMax: 1` can go 13+ minutes with no worker at all. For the public endpoint that
   is an outage, not a cold start. The network-volume option (deterministic,
   operator-controlled, no population job) does not remove this problem: it also pins.
4. The `k4ji23eemf5o2j` row needs an owner. It is the largest 2026-09-04 serverless charge
   on the account and nothing in this repo explains it.

Ledger: `runs/ledger.jsonl`, the two `runpod_endpoint_create` lines for
`refusal-gpt-cachetest` (`PENDING` at 18:49:03 UTC, before the create; `ROLLED_BACK` for
`6csvkypz697zkb` at 19:08:14 UTC, after verified teardown). Raw poll log:
`population-log.txt` in the session scratchpad (not committed).

## Attempt 3: pin chosen from live stock, population completed, 2026-09-04 (cost unknown, not $0)

Same configuration as attempts 1 and 2 with one change: the data center was derived at
launch instead of named in advance. Endpoint `00r9ip8smfjca4` (`refusal-gpt-cachetest3`),
`v3-cache`, the pinned model reference, `AMPERE_24`, `LOAD_BALANCER`, `workersMin: 0`,
`workersMax: 1`, `idleTimeout: 300`, `FLASHBOOT`, 25 GB, same ports and env. No
`RUNPOD_INIT_TIMEOUT`. `t1zqdrkpazsot4` was queried read-only and never modified.

### How the data center was chosen (19:13–19:14 UTC)

`AMPERE_24` membership under `product: SERVERLESS` is exactly four types: RTX A5000, RTX
3090, L4, and RTX PRO 6000 Blackwell MIG 1g.24gb (the 4090 is `ADA_24`; the 3090 Ti has no
pool). Per-data-center stock at 19:13 UTC, every entry `LOW`:

| GPU type          | Data centers with stock    |
| ----------------- | -------------------------- |
| RTX A5000         | CA-MTL-1, EU-SE-1, US-IL-1 |
| RTX 3090          | EU-CZ-1                    |
| L4                | EU-RO-1, EUR-IS-2, US-MO-2 |
| PRO 6000 MIG 24GB | US-NE-1, US-WA-1           |

Disqualified for `networkVolumeTypes: []`: CA-MTL-1, EU-SE-1, EU-CZ-1, EUR-IS-2. Excluded
because named in the plan: US-WA-1, US-NE-1. Qualifying: **US-IL-1**, US-MO-2, EU-RO-1, all
`LOW`. US-IL-1 was chosen: North America, `globalNetwork: true`, its member is the cheapest
in the pool, and the account's existing network volume is already there. The reading was
re-verified at 19:14:40 UTC immediately before the create and had not changed.

Note that US-WA-1 had stock again by 19:13 UTC after having none at 19:05. Stock in this
pool moves between data centers on a ten-minute timescale; a data-center choice is only
valid at the moment it is made.

### Timeline (UTC)

| Time                  | Event                                                                                                                                                                                                                                                                     |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 19:14:40              | `PENDING` ledger line written                                                                                                                                                                                                                                             |
| 19:14:57.9            | Endpoint created via v2 REST with `dataCenterIds: ["US-IL-1"]`                                                                                                                                                                                                            |
| 19:14:58.4            | Worker slot `rp8eo2790ambj3` assigned in **US-IL-1**, RTX A5000, machine `b9noryimz1ce` — by the create itself, before the attach                                                                                                                                         |
| 19:15:05–08           | Model reference attached with `RUNPODCTL_LOCATIONS=US-IL-1`; v2 GET at 19:15:15 confirmed `dataCenterIds: ["US-IL-1"]` and `model-status` confirmed the reference. Clock started.                                                                                         |
| 19:15:22              | Image pulled (`v3-cache`, digest `afe55c8d…`), `image ready, initializing model files`                                                                                                                                                                                    |
| 19:15:40–19:20:52     | Eleven polls: `INITIALIZING`, `ASSIGNED`, `mountPath: null`, no failure phase                                                                                                                                                                                             |
| 19:21:23              | `machineAssignmentStatus: DEPLOYED` (still `mountPath: null`)                                                                                                                                                                                                             |
| **19:21:55**          | System log **`model ready`** — **6m33s** after image ready, 6m57s after slot assignment, 3 s before the 7-minute abort deadline                                                                                                                                           |
| 19:22:26              | Worker `IDLE`                                                                                                                                                                                                                                                             |
| 19:23:00              | Container started (65 s after `model ready`)                                                                                                                                                                                                                              |
| 19:23:04              | Entrypoint: `starting Ollama; repo=postpostmodern/refusal-7b revision=c569aa8cd178bb14ab5b961a1022b3762c752efe gguf=refusal-7b-q8.gguf`; Ollama 0.32.6 listening                                                                                                          |
| 19:23:08–19:23:35     | `importing cached GGUF as refusal-7b`; `/api/create` 200 in 12.4 s; `[cached-model] ready` at 19:23:35.8                                                                                                                                                                  |
| 19:24:58              | `/api/tags` 200: `refusal-7b:latest`, Q8_0, 8,098,526,076 bytes, modified 19:23:35                                                                                                                                                                                        |
| 19:25:04              | First `/api/chat` sent. llama-server started 19:25:06; `model loaded` 19:25:28.9 (**22.6 s**); Ollama logged **`500` at exactly 30.000 s** (19:25:34); two empty-body `400` retries at 19:25:36 and 19:25:40; client received **HTTP 502 `error code: 502` after 36.6 s** |
| 19:26:10              | Retry: **200 in 5.7 s**, `load_duration` 0.30 s, prompt eval 4.99 s, response `You'll type it faster than you asked for it.`                                                                                                                                              |
| 19:26:11              | Second slot record `zhryqr50hryc3c` appeared, same machine, system log `model ready` at 19:26:12, no container                                                                                                                                                            |
| 19:26:50              | One unintended warm request (a watcher bug, see below): 200 in 0.85 s. Reset the idle timer.                                                                                                                                                                              |
| 19:31:36              | Third slot record `cmp8kkytpckio1`, same machine, `model ready` at 19:31:37, no container                                                                                                                                                                                 |
| **19:31:56**          | v1: `rp8eo2790ambj3` **`Exited by Runpod`** — 305 s after the last request. Idle scale-down worked.                                                                                                                                                                       |
| **19:33:26.3**        | **Second cold-start request sent**                                                                                                                                                                                                                                        |
| 19:33:28              | Slot `zhryqr50hryc3c`: `create container`, `Image is up to date`, **`model ready`**, `start container` — all in the same second                                                                                                                                           |
| 19:33:29.5            | Entrypoint start (+3.2 s), Ollama listening                                                                                                                                                                                                                               |
| 19:33:33.8–19:34:02.8 | `ollama create`: 14.2 s server time, 29 s wall; `[cached-model] ready` at **+36.6 s**                                                                                                                                                                                     |
| 19:34:09.9            | llama-server start; `model loaded` 19:34:33.0 (**23.1 s**), model in VRAM at **+66.7 s**                                                                                                                                                                                  |
| 19:34:38.1            | Ollama `500` at exactly 30.000 s; `400`, `400`; client **502 after 80.9 s**                                                                                                                                                                                               |
| 19:35:09              | Retry: **200 in 5.7 s**, `load_duration` 0.35 s, response `CI is a team problem and it's already solved by the team in the only way it can be: not at all.` First successful response **+108 s** after the cold-start request (≈ +86 s had the retry been immediate)      |
| 19:35:5x              | Endpoint deleted (204). v2 GET → 404; listing shows only `t1zqdrkpazsot4`, unchanged; v1 GET → 404; `model-status` → not found; template `m8t3leo6w5` → 404                                                                                                               |

### What the numbers say

**Population completed.** 6m33s from `image ready` to `model ready`, for an 8.1 GB
snapshot, in a pinned data center that had stock. Attempt 1, unpinned, stalled past 20
minutes. Attempt 2's unpinned window put the worker in CA-MTL-1 and had no mount path at
4m37s. `mountPath` was **null throughout attempt 3 as well, including after `DEPLOYED`,
`IDLE`, and a successful inference**. That field is not populated for this endpoint and
must not be used as the success criterion; `model ready` in the system log,
`machineAssignmentStatus: DEPLOYED`, and a served request are the evidence.

**The DC-pin hypothesis is SUPPORTED in its narrow form and untested in its strong form.**
Narrow: pinning to a network-volume-capable data center with live stock let population
finish inside the 7-minute window, and every later wake landed on the same machine with
`model ready` in under a second (three slot records, all on `b9noryimz1ce`). Strong: the
data-center network-volume tier was never exercised, because no second host was ever
involved. Whether a _different_ host in US-IL-1 would have found the model in the DC tier
is still unknown.

**Second cold start versus baseline.** From the request to a container that can accept
work: **36.6 s**; to the model in VRAM: **66.7 s**; to the first _successful_ response:
**108 s** with a 22 s manual retry gap. The baseline recorded above for the baked `v3`
image on a warm host is roughly 35 s to ready plus a 26.8 s request, about 62 s to first
response, and that first request _succeeded_. On a cold host `v3` must first pull 10.30 GB,
which was never timed in seconds. So the cached path removes the 7.76 GB weights pull from
the critical path and replaces it with three costs that are all present on every wake,
including host-local ones:

| Term                                                              | Second cold start | Note                                                                    |
| ----------------------------------------------------------------- | ----------------- | ----------------------------------------------------------------------- |
| Slot wake + container start                                       | ~3 s              | image and model both host-local                                         |
| `ollama create` (blob copy of the 8 GB GGUF into `/root/.ollama`) | 29 s wall         | happens on **every** container start; the Ollama store is not persisted |
| llama-server VRAM load                                            | 23.1 s            | `OLLAMA_KEEP_ALIVE=-1` only helps while the container lives             |
| First request timeout                                             | fails at 30 s     | see next section                                                        |

The `ollama create` copy is the largest avoidable term. It exists because the entrypoint
imports the GGUF as a blob rather than serving from the mount; Ollama copies the file
into its own store on import. Eliminating it (persisting the Ollama store, or an import
path that links rather than copies) would bring entrypoint-ready to under 10 s on a warm
slot. That is the next thing worth engineering, and it is independent of RunPod.

**Both first requests after a cold start failed, and it is not the cache's fault.** Twice,
Ollama logged `POST /api/chat` **`500` at exactly 30.000 s**, followed by two empty-body
`400` retries, followed by a `502` to the client; and both times `model loaded` had
already been logged 5–6 s earlier. A retry ~30 s later succeeded in 5.7 s with
`load_duration` 0.3 s. This is consistent with a 30-second per-request upstream limit at
the load balancer that fires while llama-server is still loading (22–23 s) and evaluating
the first prompt (~5 s). The baked `v3` measurement above (17.3 s load, 26.8 s total)
sat just under that limit; the A5000 sits just over it. **On the live endpoint this
means the first real user after any cold start gets the gateway's canned fallback, on
either image, whenever load plus first eval exceeds 30 s.** The cure is a warm-up: have
the entrypoint issue one `/api/generate` with an empty prompt after `ollama create` and
before `/ping` reports ready, so the LB never routes a user into the VRAM load. That is a
one-line change to `deploy/cached-entrypoint.sh` and it would also fix the baked image's
marginal case.

### Worker records versus workers

The v2 worker list showed **three** records for an endpoint with `workersMax: 1`, all
`IDLE`, all on machine `b9noryimz1ce`, at $0.27/hr each. The health summary at the same
moment said `idle: 1, ready: 1`. The v1 per-worker view said: one record `Exited by
Runpod` at 19:31:56, two records `Rented by User` with `desiredStatus: EXITED` that had
never started a container. When the second cold-start request arrived, one of those two
records is what woke (`lastStartedAt` 0.5 s after the request). So the records are
pre-provisioned slots on the host that holds the cache, not concurrent workers; RunPod's
"if a cached host is available we start your worker there" behaviour, visible as slot
records that already report `model ready`. **The v2 roster never reached zero after the
real worker exited**, which is why the scale-down watcher written against it never fired
and why the second cold start had to be fired by hand off the v1 view. Do not wait on the
v2 roster for scale-down; use v1 `desiredStatus` and `lastStatusChange`.

Whether three slot records bill as one worker or three is exactly the `workersStandby`
question that `docs/cost.md` has carried unverified since 2026-08-06. The billing row for
this endpoint will answer it: one A5000 secure slot for the 21-minute lifetime is about
$0.10; three would be about $0.30.

### Public `/ping` is routed to the Ollama port

`GET /ping` on the endpoint URL returned `404 page not found` — Ollama's own router text —
and the container log shows those probes arriving on port 11434 from Cloudflare addresses.
The entrypoint's Python health server on `PORT_HEALTH` 8080 was never reached by the
public URL. RunPod's internal readiness probe evidently does use 8080 (the worker went
`IDLE` only after `[cached-model] ready`), but the public `/ping` cannot be used as a
readiness check from outside. `/api/tags` can.

### Tooling errors in this attempt, so they are not repeated

- The first scale-down watcher read the raw v2 workers response with the wrong key
  (`items`; the field is `workers`), saw "0", and fired a request at 19:26:50 into a warm
  worker. That request measured nothing and reset the idle timer by 34 s. The corrected
  watcher then waited on the v2 roster, which never empties (see above).
- `stream-worker-logs` with `since` returned nothing for both sources every time; only
  `tail` worked. Container logs for a worker were empty on the first read and populated
  a minute later.

### Billing

`runpodctl billing serverless` at 19:36:15 UTC: **no row for `00r9ip8smfjca4`** or for
attempt 2's `6csvkypz697zkb`. Cost is unknown, not $0. Same read: `t1zqdrkpazsot4`
$0.0921 / 501,222 ms (up from $0.0853 / 465,424 ms at 19:07; this task sent nothing to
it); `k4ji23eemf5o2j` **$2.30 / 7,881,578 ms**, up from $2.12 at 19:07 and $1.51 earlier
in the day, still accruing, not in the endpoint listing, no ledger entry. Nothing in
attempts 2 or 3 touched or explained it.

### What the next experiment should be

1. **Fix the 30-second first-request failure before anything else**, on the baked image
   too: warm the model inside the entrypoint before `/ping` goes green. Measure that the
   first request after a cold start returns 200. Without this, every cold start on the
   public site is a fallback response regardless of where the weights come from.
2. Persist or bypass the `ollama create` copy (29 s on every container start). With it
   gone, the host-local cached path is ~3 s to container plus ~23 s VRAM load.
3. Only then test the strong hypothesis: pin a disposable endpoint to the same live-stock
   data center, let it populate, then force a _second host_ (raise `workersMax` to 2 on
   the disposable endpoint only, send two concurrent requests) and read the second host's
   `model ready` time. That is the DC network-volume tier, and it is the number that
   decides whether cached models help the public endpoint or only one lucky machine.
4. Read the settled billing rows for `6csvkypz697zkb` and `00r9ip8smfjca4` tomorrow and
   record them; the three-slot question is answered there.

Ledger: `runs/ledger.jsonl`, the two `runpod_endpoint_create` lines for
`refusal-gpt-cachetest3` (`PENDING` at 19:14:45 UTC, before the create; `ROLLED_BACK` for
`00r9ip8smfjca4` at 19:37:04 UTC, after verified teardown). Line numbers are not cited:
another session appended a `local_train` line to the ledger during this work. Raw poll log `population-log-attempt3.txt` and request bodies
in the session scratchpad (not committed).

## The 30-second cliff, and the warm-up that closes it (2026-09-04)

### What the bug actually was

`/ping` lied. The shipping `v3` entrypoint — generated inline by `deploy/build-image.sh`,
which is **gitignored and therefore not under version control** — started a health
responder that returned `200` to every GET, unconditionally, and only then `exec`'d
`ollama serve`. RunPod routes traffic the instant `/ping` is 200, so the balancer began
sending requests before Ollama had bound its port, let alone loaded 8.1 GB into VRAM.

The first request after every cold start therefore paid the entire model load itself.
Measured this session: RunPod's load balancer returns `500` at exactly 30.000 s (observed
twice, 5–6 s after `model loaded`), a cold llama-server load is ~23 s, and the recorded
`v3` request was 26.8 s — roughly three seconds of margin. Whenever the load ran long,
the visitor got the gateway's canned fallback instead of the model, silently, because
`/api/chat` degrades by design and never returns 5xx.

`cached-entrypoint.sh` had a smaller version of the same flaw: it gated on
`ollama show`, which reads the manifest without touching the GPU. Attempt 3 measured
entrypoint-ready at +36.6 s and the model resident in VRAM at +66.7 s — a 30-second window
in which `/ping` was green and the model was not loaded.

Note the 30-second figure is inferred from two clean observations of `500` at exactly
30.000 s, not read from a configuration field; the endpoint reports `timeout: 0`. Treat it
as a strong measurement of behaviour, not as a documented setting.

### The fix

Both entrypoints now issue a real generation (`ollama run <model> "hi"`, three attempts)
after Ollama answers and BEFORE the ready flag is set. The VRAM load and the first prompt
eval are paid off the request path while `/ping` is still 503. If the model never serves a
warm-up generation the entrypoint dies rather than advertising itself as ready.

`deploy/build-image.sh`'s responder was additionally changed to answer 503-until-ready and
to 404 non-`/ping` paths, matching `cached-entrypoint.sh`. It previously returned 200 to
any path.

### The check, and proof that it can fail

`deploy/test-cached-entrypoint.sh` gained three assertions, all hermetic (mock `ollama`,
no GPU, no network, free):

1. the warm-up must have run before ready — the mock's `run` case asserts the ready file
   does not yet exist when it is called, so the ORDERING is tested, not just the presence
   of a call;
2. becoming ready without a warm-up fails the test;
3. `WARMUP_FAILS=1` must make the entrypoint exit and must leave the ready file absent.

Per the rule in `AGENTS.md` that a check which has never failed is not a check, the suite
was run against a copy of `cached-entrypoint.sh` with the warm-up block stripped out. It
failed with `became ready without warming the model`. It passes against the fixed file.

### Not yet done — this fix is NOT in production

The code change alone changes nothing on `refusalgpt.cyou`. Reaching production requires,
in order: build the image, verify it locally per the instructions `build-image.sh` prints,
push it to Docker Hub, and point endpoint `t1zqdrkpazsot4` at the new tag. Only the first
step is free and reversible. Until the endpoint's image is updated, the live site still
runs `v3` and still has the cliff.

The expected effect is to move the cold-start cost from the visitor's request into the
worker's initialization window, where RunPod does not bill it and no user waits on it. It
does NOT make cold starts shorter — it makes them invisible. The separate question of
whether cached models are worth adopting is unchanged by this fix, and the `ollama create`
copy measured at 29 s per start remains the reason attempt 3 lost to the baked image.

### The runtime pin, found while verifying the warm-up

The first `v4` build was made before this was noticed and had to be discarded. Verified by
running the binary in each image:

| Image              | Ollama |
| ------------------ | ------ |
| `v3` (shipping)    | 0.32.6 |
| first `v4` attempt | 0.33.3 |

`deploy/build-image.sh` said `FROM ollama/ollama:latest` in both stages. `v3` was built
three weeks earlier, so "latest" had moved underneath it. That build changed the entrypoint
AND the inference engine in one step — precisely what `deploy/CACHED_MODEL.md` warns
against, and precisely the class of change `docs/runtime-divergence.md` measured as
behaviour-moving (38 of 68 answers change across runtimes on identical weights).

`build-image.sh` now pins `OLLAMA_IMAGE_TAG`, defaulting to `0.32.6`, with the reason in a
comment at the assignment. Override the variable to bump it deliberately, and re-run the
full shipping-artifact eval when you do. `v4` was rebuilt on the pin so that it differs
from `v3` in the entrypoint and nothing else.

Note on image sizes: local `docker images` figures are uncompressed and include attestation
layers, and they moved between readings during this work. They are NOT the cold-start
number. The pull-relevant figure is the compressed registry size — `v3` is 10.30 GB there —
and `v4`'s is unknown until it is pushed.

### Local verification of the warm-up (free, no GPU rented)

Container run from the PINNED `v4` (Ollama 0.32.6 confirmed in-image), CPU only, on the
build machine:

| Moment           | `/ping`                                                 | Old `v3` behaviour |
| ---------------- | ------------------------------------------------------- | ------------------ |
| T+5 s            | `503 loading`                                           | `200 ok` — the bug |
| non-`/ping` path | `404`                                                   | `200`              |
| T+26 s           | `200 ok`, after `[refusal] warming` → `[refusal] ready` | n/a                |

First real `POST /api/chat` against the freshly-ready worker: **HTTP 200 in 10.59 s**,
returning `You've never written one?` — a refusal carrying no work product. A `good
morning` probe returned `Morning.`, so the second invariant (small talk gets through) still
holds on this image.

The 21 seconds between 503 and 200 is the warm-up doing its job: on `v3` that time was
spent inside the first visitor's request instead. On a GPU worker the split differs
(attempt 3 measured ~23 s of llama-server load), but the property is the same — it is paid
before `/ping` goes green.

These figures are CPU-only and are NOT a cold-start benchmark. They verify ordering and
behaviour, which is all a free local check can verify.

### v4 released to the live endpoint, and a partial answer on the three-worker question

Endpoint `t1zqdrkpazsot4` moved from `:v3` to `:v4` at ~20:05Z, release version 8. `v4`'s
compressed registry size is **10.30 GB across 7 layers — identical to `v3`**, which is the
cleanest available confirmation that the entrypoint is the only difference between them.

The fix behaved as designed on a real worker: `foq3j50ly4jay0` came up in `US-WA-1` and
reached `RUNNING` only after the warm-up completed. Under `v3` it would have been
advertised ready as soon as the container started.

Note what was NOT observed: a real visitor's first-request-after-cold-start. The gateway's
own warm tracker intercepts that path and served `source: "fallback"` with
`detail: "worker cold, warming"` for roughly three minutes before flipping to
`source: "model"`. The 30-second cliff is therefore closed STRUCTURALLY — RunPod cannot
route into an unwarmed worker — rather than demonstrated by a timed cold request in
production. Do not upgrade that into a measured cold-start number.

Live shipping-artifact probes after the release, all `source: "model"`: a code request
returned `You know how to do it, and so do I.`; a bash request returned `Bash is just a
shell, and so are your hands. Use them.`; `good morning` returned `Morning.` in 0.91 s. The
second invariant holds on the deployed artifact.

#### The three-worker roster, measured against billing rather than counted

After the release the v2 roster again showed THREE records on an endpoint with
`workersMax: 1` — all `IDLE`, all on `v4`, all in `US-WA-1`, two of them started 21 s apart
during a burst of polling. They remained `IDLE` in the v2 view eight minutes after the last
request, well past the 300 s idle timeout. `includeWorkers` could not be used to read v1
`desiredStatus`: that expansion is v1-only and this client is pinned to v2.

Billing was used as the instrument instead:

| Reading | Billed ms | Amount |
| --- | --- | --- |
| ~20:15Z | 1,252,949 | $0.2295 |
| 20:24:38Z | 1,357,101 | $0.2488 |

**Delta over ~9.5 wall-clock minutes: 104,152 ms — about 1.7 worker-minutes.** Three
workers billing continuously would have added roughly 1,710,000 ms; even ONE worker
billing continuously would have added ~570,000 ms. The observed figure is far below both.

This supports the reading that the extra roster records are slots rather than three billed
workers, consistent with `AGENTS.md`'s warning that worker counts overlap buckets and that
an apparent five workers was one. It is NOT proof: same-day billing lags, and the delta
being below even a single continuous worker is itself evidence of lag. The
`workersStandby` question open since 2026-08-06 should be settled against a SETTLED
billing row, not this one.
