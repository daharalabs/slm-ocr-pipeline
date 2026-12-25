# Milestone 9: Kubernetes target and autoscaling — task breakdown

| | |
|---|---|
| Version | v0 — 2026-12-25 (draft for the owner's sign-off) |
| Goal | Scale from zero and back, proven without a GPU: the Kubernetes **target** deployed with Kustomize on kind, the **worker** and the **engine** scaled by KEDA from zero replicas and back to zero, the **job store** kept with persistence and authentication, the engine a **simulator** on a node with fake GPUs, every container non-root and pinned, and the metrics scraped and shown on dashboards kept in the repository |
| Exit evidence | A CI job on kind that submits **jobs** to an idle cluster and asserts that the workers go 0 → N → 0 (N at least 2) and the engine 0 → 1 → 0, with every job `succeeded`, the job stream empty, nothing pending and nothing dead-lettered; the dashboards committed; the milestone's release tagged, as the next minor version in the order milestones close (question 9 of the [milestone 7 breakdown](milestone-07-rust-api.md)) |
| Real GPU | None. The engine is the simulator (D15); the GPUs are fake (V1). No Modal spend. |

Milestone 9 is the third milestone of track A (7 → 8 → 9 → 12), which runs beside track B (4 → 5 → 6 → 10 → 11) as `plans/02-milestones.md` records. Nothing here depends on track B: the production-shaped overlay keeps the simulator as its engine (C91), and a real engine on Kubernetes waits for the real-GPU run that `plans/01-decisions.md` leaves open until after milestone 10. The API of milestone 7 and the worker of milestone 8 run as they are, with two additions: the API's metrics (9.2, which milestone 7 left to this milestone, C42), and the parse process's out-of-memory score for running in a pod (9.4, C103), which changes nothing else in the worker's behaviour.

Tasks run in the order of the table, with these exceptions. 9.1, 9.2 and 9.3 each need only this breakdown and may run side by side: 9.1 builds the images, 9.2 is Rust code tested without a cluster, and 9.3 runs only third-party images. 9.4 needs 9.1 and 9.3. 9.5 and 9.6 each need 9.4, and 9.6 also 9.2; they may run side by side. 9.7 needs 9.5 and 9.6, because every flow it allows exists by then; it takes this form if the owner agrees question 4 as recommended, and is dropped otherwise, the policies staying with milestone 12. 9.8, the exit evidence, needs 9.5, 9.6 and 9.7. 9.9 closes the milestone. Each task is one GitHub issue and one pull request. Decision IDs (D7, …) refer to `plans/01-decisions.md`, defect IDs (A1, …) to `plans/00-reference-analysis.md`, section 5, row IDs (V6, …) to `docs/deviations.md`, C31–C47 to the [milestone 7 breakdown](milestone-07-rust-api.md) and C71–C90 to the [milestone 8 breakdown](milestone-08-worker.md).

| Task | Issue | Runs beside | Status |
|---|---|---|---|
| 9.0 Write the milestone 9 task breakdown | #140 | — | Open |
| 9.1 Container images for the API and the worker | #141 | 9.2, 9.3 | Open |
| 9.2 The API's metrics | #142 | 9.1, 9.3, 9.4 | Open |
| 9.3 The kind cluster and the job store on it | #143 | 9.1, 9.2 | Open |
| 9.4 The API, the worker and the engine on the cluster | #144 | 9.2 | Open |
| 9.5 Autoscaling with KEDA | #145 | 9.6 | Open |
| 9.6 Scraping and dashboards | #146 | 9.5 | Open |
| 9.7 Default-deny network policies | #147 | — | Open |
| 9.8 The exit evidence: from zero and back on kind | #148 | — | Open |
| 9.9 Close the milestone | #149 | — | Open |

GitHub issues are the live record of status; this table is a convenience and may lag.

## Where each piece lives

- `deploy/kubernetes/base/`: what every cluster gets (C91): the namespace's workloads (API, worker, engine, Valkey), their Services, configuration, ScaledObjects, monitors and network policies.
- `deploy/kubernetes/overlays/kind/` and `deploy/kubernetes/overlays/production/`: the two overlays (C91). `deploy/kubernetes/platform/kind/`: KEDA, the Prometheus Operator and one Prometheus for kind, pinned (C94, C106). `deploy/kind/cluster.yaml`: the kind cluster (C94).
- `deploy/dashboards/`: the Grafana dashboards, as JSON (C107).
- `deploy/tests/`: tests of the rendered manifests, which need no cluster, and the tests on kind, marked `kubernetes` (C109).
- `services/api/Dockerfile` and `services/worker/Dockerfile`, built from the repository's root with a root `.dockerignore` (C92).
- `services/api/`: the metrics (C105, 9.2). `services/worker/`: the parse process's out-of-memory score (C103, 9.4).
- `docs/kubernetes.md`: the target on Kubernetes: how to run it on kind, the layout, sizing, scaling, security and metrics. `docs/job-store.md`, `docs/api.md`, `docs/worker.md`: what changes for the cluster.
- `.github/workflows/ci.yml`: the jobs `images` (9.1) and `kubernetes` (9.3 onwards), both required by `ci-ok`. `.github/dependabot.yml`: the `docker` ecosystem for the two Dockerfiles.
- No change to the contract, the result schema, the job store's layout or how the pipeline parses a document.

## Choices this breakdown assumes

The IDs are C91–C110, the next free block of 20 after milestone 8's C71–C90 (question 12 of the [milestone 4 breakdown](milestone-04-inference-on-modal.md)). All twenty are used. None changes the text of a settled decision; the questions for the owner follow the table, and three of them (1, 2 and 4) ask to revisit something the owner settled. **ADR** marks a choice whose record goes in the named task's pull request.

| ID | Choice | Used by |
|---|---|---|
| C91 | **Kustomize, a base and two overlays, no Helm.** `kubectl` has Kustomize built in (v5.8.1 in kubectl 1.36), so no new tool is needed. `deploy/kubernetes/base/` holds every workload and its Services, ConfigMaps, ScaledObjects, monitors and network policies, with no namespace, no Secrets' values and no sizes that differ by cluster. `overlays/kind/` puts it in the namespace `slm-ocr`, sets kind's sizes and short cool-downs, points the project's images at the locally built tags with `imagePullPolicy: Never`, and generates the Secrets from files that `just kind-secrets` writes and git ignores (C98). `overlays/production/` is the shape of a real cluster: production sizes and cool-downs, a GPU node pool's selector and taint with a real `nvidia.com/gpu` request, a storage class to fill in, images by registry and digest left for the operator to set (C93), and Secrets referenced by name and created by the operator. It keeps the simulator as its engine, so that track A does not depend on track B: the engine's container becomes vLLM when a real-GPU run on Kubernetes is decided (after milestone 10), and nothing else needs to change. The production overlay is rendered and validated in CI with a server-side dry run against the kind cluster, which checks it against the API server, the CRDs and Pod Security admission, but it is never applied in this milestone. Kustomize refuses files outside a kustomization's root, so the simulator's settings are written into the base and a test keeps them equal to `simulator/config.yaml`. The reference keeps two full copies, AKS and GKE, that differ in a few fields (section 2.5 of the reference analysis). | 9.3, 9.4 |
| C92 | **The images.** Two, each multi-stage and built from the repository's root: `slm-ocr-api` (the Rust API built with `cargo build --release --locked` in `rust:1.100.1-slim-trixie`, the toolchain `rust-toolchain.toml` pins, with its dependencies built in a layer of their own; then the locked Python environment of `slm-ocr` alone, which holds the **checker**, installed with uv from `uv.lock` without development dependencies, editable installs or downloads of Python itself) and `slm-ocr-worker` (the locked environment of `slm-ocr-worker`, and the layout model's weights fetched at build time by `slm-ocr models fetch`, which checks their SHA-256). Each runs on `python:3.12-slim-trixie` pinned by its multi-platform index digest; the Rust image and uv's image (`ghcr.io/astral-sh/uv`, pinned by digest) are build stages only. **Compiled bytecode**: the environments are installed with `UV_COMPILE_BYTECODE=1`, because without it every check compiles the modules again, several times slower ([milestone 7](milestone-07-rust-api.md#the-checkers-start-up-and-memory-done-2026-12-24)); 9.1 measures a check's cost in the container with and without. Both run as UID and GID 10001 with a read-only root file system, `ORT_DISABLE_TELEMETRY=1` and `PYTHONDONTWRITEBYTECODE=1` set, an `ENTRYPOINT` of the program itself and no shell needed to start; both build for `linux/amd64` and `linux/arm64`. Neither runs an init process: the API waits for every checker it starts and the worker for every parse process, which 9.4 checks by finding no zombie process after jobs. The worker needs no `/dev/shm` volume: documents reach the parse process on its standard input (V29), unlike the reference's 4 GiB in-memory volume. The layout model's weights are Apache-2.0 and recorded in `NOTICE` already; the bases' contents go in `NOTICE` by digest (owner question 2). | 9.1 |
| C93 | **Where images are built, and none is pushed.** CI builds both images in a job of its own, `images`, with Buildx and a layer cache kept in GitHub's Actions cache, and runs each once as a smoke test (the API starts, runs its check at startup and answers `/healthz`; the worker image runs `slm-ocr-parse-job --check-config`). The `kubernetes` job builds them again from the same cache and loads them into kind with `kind load docker-image`. Locally, `just images` builds them for this machine. Each is tagged with the commit (with `-dirty` for a tree with changes), and the kind overlay uses that tag with `imagePullPolicy: Never`, so a missing image fails at once instead of being pulled. No image is pushed to any registry in this milestone: publishing is an outward action that needs the owner, and with it the licence of what an image carries would be distributed (owner questions 2 and 5). The production overlay names the images by a placeholder registry with a digest the operator sets after building or pulling them. | 9.1, 9.3, 9.4 |
| C94 | **The cluster on kind.** kind (Apache-2.0) v0.33.0, its binary checked against the release's SHA-256, and its node image for Kubernetes v1.37.0 pinned by digest in `deploy/kind/cluster.yaml`: a control plane, one CPU worker node labelled `slm-ocr.dev/pool=cpu` and one node labelled `slm-ocr.dev/pool=gpu` with fake GPUs (C95). kind's own CNI, kindnet, enforces network policies, ingress and egress ("The cluster check" below), so no other CNI is installed. On top, from `deploy/kubernetes/platform/kind/`: KEDA 2.21.2 from its release manifest (`keda-2.21.2.yaml`), and the Prometheus Operator v0.96.0 from its release bundle with one `Prometheus` in the namespace `monitoring` (C106), each downloaded by version, checked against a SHA-256 kept in the repository, and with every image overridden to a digest. `just kind-up` creates the cluster, adds the fake GPUs, installs the platform and waits for it; `just kind-deploy` builds the images, loads them and applies the kind overlay; `just kind-down` deletes the cluster. They need `kind`, `kubectl` and Docker; on this Mac, Docker's VM has 7.75 GiB, so the kind overlay keeps the stack small enough for it (C103). The reference installs KEDA, kube-prometheus-stack and the GPU operator by hand with unpinned Helm charts (S6). | 9.3 |
| C95 | **Fake GPUs, taints and tolerations.** After the cluster starts, `just kind-up` advertises an extended resource `nvidia.com/gpu` with a capacity of 2 on the GPU node by patching the node's status, and taints that node `nvidia.com/gpu=present:NoSchedule`. The engine requests `nvidia.com/gpu: 1`, tolerates the taint and selects `slm-ocr.dev/pool=gpu`; nothing else tolerates the taint, and the API, the worker and Valkey select `slm-ocr.dev/pool=cpu`. So the scheduler places the engine as on a real GPU pool, refuses a third engine replica for want of GPUs, and keeps every other pod off the GPU node, which "The cluster check" showed on this Mac. The production overlay keeps the toleration and the request and drops the patch. The alternative, `fake-gpu-operator` (Apache-2.0), adds a device plugin and several pods through a Helm chart; it would also set the devices' environment variables, which the simulator does not read, so it adds nothing that scheduling needs. The worker requests no GPU: layout detection runs on CPU (V19), where the reference gives each worker a T4 node (A5). | 9.3, 9.4 |
| C96 | **The engine on the cluster** is the simulator, the image `compose.yaml` pins (`ghcr.io/llm-d/llm-d-inference-sim:v1.1.0@sha256:d7d53ca…`), with the settings of `simulator/config.yaml` as its arguments (C91) and, in the kind overlay, a time to first token long enough that a job takes some seconds, so that scaling can be seen. Its image already runs as UID 65532, and it ran under Pod Security's `restricted` profile with a read-only root file system ("The cluster check"). A `Deployment` with no `replicas` field (C100) behind a Service `engine` on port 8000, which the workers reach as `SLM_OCR_ENGINE_URL`. Its `/admin/config` takes no credentials, so only the workers may reach its port (C108). | 9.4 |
| C97 | **Valkey on the cluster.** The image `compose.yaml` pins, unmodified (ADR 0005, amendment of 2026-12-24), as a `StatefulSet` of one replica with a `PersistentVolumeClaim` (on kind, the `standard` class of kind's local-path provisioner; in production, a class the operator names). Started as `valkey-server` with a configuration file from a ConfigMap, as UID 999 with a read-only root file system and its data in `/data` (shown under `restricted` in "The cluster check"). **Persistence**: the append-only file, `appendonly yes`, with `appendfsync always`, so that a job the API has answered 202 for is on disk before the answer (owner question 7); the job store's writes are few (a document and its record per submission, a heartbeat per running job every 10 s, a finish), so the cost is small, and 9.3 measures a submission's latency with each setting on kind. `maxmemory` with `noeviction`, sized by C99. Probes: liveness by TCP, readiness by `valkey-cli PING` as the user `probe` (C98). `terminationGracePeriodSeconds: 60`, so that the server can finish writing on SIGTERM. The store stays one server, as [`docs/job-store.md`](../docs/job-store.md) says (its scripts span keys that Redis Cluster would split); a replica with failover is not in this milestone. Fixes R4: the reference's Redis has no volume, no authentication and no probes, so a restart loses every queued job and result. | 9.3 |
| C98 | **Authentication: one ACL user per program.** The default user is off. Each user gets a password, stored in the ACL file as its SHA-256 (`#…`), and only the commands and keys it needs, on the default prefix `slm-ocr` (a deployment that changes `API_KEY_PREFIX` and `WORKER_KEY_PREFIX` changes the patterns with them). `api`: what the API sends (`PING`, `INFO`, `SET`, `GET`, `DEL`, `HSET`, `HGETALL`, `EXPIRE`, `MULTI`, `EXEC`, `XADD`, `XLEN`, `XINFO GROUPS`, `XGROUP CREATE`, and `XPENDING` and `XLEN` of the dead-letter stream for its metrics, C105) on `slm-ocr:job:*` and `slm-ocr:jobs`, the dead-letter stream read-only. `worker`: what the worker sends and its scripts call, including `PING`, `EVAL`, `EVALSHA`, `XREADGROUP`, `XAUTOCLAIM`, `XPENDING`, `XCLAIM`, `XACK`, `XDEL`, `XADD`, `XRANGE`, `XINFO GROUPS` and `CONSUMERS`, `XGROUP CREATE` and `DELCONSUMER`, `GET`, `SET`, `DEL`, `HGET`, `HSET`, `EXPIRE` and `TYPE`, on `slm-ocr:*`. `keda`: `PING` and `XLEN`, read-only, on `slm-ocr:jobs` alone; KEDA connected with only these ("The cluster check"; its client's `CLIENT SETINFO` is refused and ignored, so it may be added to keep the ACL log quiet). `probe`: `PING`. `inspect`: read-only commands on `slm-ocr:*`, for operators and the tests. 9.3 derives each list from the code and tests it by running the real program under its user: everything it does works, and a command outside its list is refused. The clients' URLs (`API_REDIS_URL`, `WORKER_REDIS_URL`) and KEDA's credentials are Secrets, read as environment variables from `secretKeyRef`; the parse process never sees `WORKER_REDIS_URL` (C73). On kind, `just kind-secrets` writes random passwords to ignored files that the overlay's `secretGenerator` reads; in production the Secrets are created by the operator, and the manifests only name them. Nothing in the repository holds a password, which `gitleaks` keeps so. | 9.3, 9.4, 9.5 |
| C99 | **Memory: `maxmemory` and the limits chosen together** by the arithmetic of [C79 and C90](../docs/job-store.md#unfinished-jobs-are-limited), `(API_MAX_UNFINISHED + API_MAX_SUBMISSIONS × the API's replicas) × WORKER_MAX_RESULT_BYTES × 1.25 ≤ (1 − API_REDIS_HIGH_WATER) × maxmemory`. **kind**: one API, `API_MAX_UNFINISHED` 32, `API_MAX_SUBMISSIONS` 8, `WORKER_MAX_RESULT_BYTES` 2 MiB: a margin of 100 MiB, a `maxmemory` of 512 MiB (102.4 MiB), as Compose's. **Production**: two APIs, `API_MAX_UNFINISHED` 100, `API_MAX_SUBMISSIONS` 16, `WORKER_MAX_RESULT_BYTES` 16 MiB: a margin of 2,640 MiB, a `maxmemory` of 13 GiB (13,312 MiB, a margin of 2,662.4 MiB). The container's memory limit is above `maxmemory` by what an append-only file's rewrite takes (its fork's copy-on-write and buffers), which 9.3 measures on kind under writes and sets from with a margin; until then the production overlay's limit is a bound chosen, 1.5 times `maxmemory`. A test renders each overlay and fails if the arithmetic does not hold for the values it sets, so that a change to one of them cannot leave the others behind. | 9.3, 9.4 |
| C100 | **The worker's scaling signal: the jobs unfinished, `XLEN`** (owner question 1, carried from question 7 of milestone 8). A KEDA `ScaledObject` with one `redis-streams` trigger in its `streamLength` mode, which reads `XLEN` of `slm-ocr:jobs` (no `consumerGroup` given), with a target of `WORKER_MAX_JOBS` jobs per worker, `minReplicaCount` 0, `maxReplicaCount` set by the overlay from the CPU pool (kind 4; production 20, at most `API_MAX_UNFINISHED` ÷ `WORKER_MAX_JOBS`), credentials from a `TriggerAuthentication` (C98), and `fallback` keeping the current replicas when the job store cannot be read. KEDA's source shows what each mode counts and that every mode is active when its figure is above 0 ("The KEDA check" below); "The cluster check" showed `streamLength` taking a worker from 0 to 1 in 6 s and to 3 in 11 s, holding one replica while the only entry was pending for a consumer that no longer ran, and going to 0 once it was finished. The stream holds only unfinished jobs, so `XLEN` is the jobs waiting plus those running, which is the number of slots wanted; a pending entry, a dead worker's or a handed-back one, keeps a worker until it is taken back and finished. The Deployment has no `replicas` field, so that applying the manifests again does not fight the HPA (A4), and one worker per job slot, not a node per job (A5). Cool-down and the HPA's scale-down window: kind 30 s and 0 s, so the exit test ends in minutes; production 300 s and 300 s. A scale-down may remove a worker that has a job running rather than an idle one, since the ReplicaSet does not know which is busy: that worker hands its job back on SIGTERM (C77), uncounted, and another takes it at once, so work is repeated but nothing is lost or counted; 9.8 counts how often it happens. Telling Kubernetes which pod is idle (`controller.kubernetes.io/pod-deletion-cost`, set by the worker on its own pod) is the later option, at the cost of giving the worker access to the Kubernetes API. If the owner keeps the jobs waiting, this choice changes as question 1 describes. **ADR**: a second amendment to ADR 0003, in 9.5. | 9.5 |
| C101 | **The engine's scaling: a signal that exists at zero replicas.** Two triggers on one `ScaledObject`. The first is the job stream's `XLEN`, as for the worker, with a target of `API_MAX_UNFINISHED`, so that any unfinished job asks for exactly one engine: it is the trigger that wakes the engine from zero, and it keeps one engine while any job is unfinished, so the engine never goes to zero under a worker that needs it. The second is Prometheus, `sum(vllm:num_requests_waiting{namespace="slm-ocr"})`, with a target per replica that 9.6 sets from the simulator's `max-num-seqs`, which adds engines beyond one when requests queue at the engine; at zero replicas it reads nothing, which the first trigger covers. `maxReplicaCount` is the GPUs the overlay declares (kind 2), so the scaler never asks for an engine that cannot be placed (A3). A worker whose engine is not ready reads nothing and is not ready itself (C80), so the jobs wait in the stream through the engine's **cold start** instead of failing (A2). The reference's engine scales only on a metric that the engine itself emits, which nothing scrapes, so outside its warm window nothing wakes it (A1, A2). The first trigger is built in 9.5, the second in 9.6. | 9.5, 9.6 |
| C102 | **Probes and shutdown.** API: liveness `/healthz`, readiness `/readyz`, a startup probe that allows for its check at startup; `API_LISTEN_ADDR=0.0.0.0:8080`; a `preStop` sleep of 5 s (Kubernetes' own `sleep` action, so no shell is needed), so that endpoints drop it before it stops taking connections, then `API_SHUTDOWN_TIMEOUT` 25 s; `terminationGracePeriodSeconds` 40. Worker: liveness `/healthz`, readiness `/readyz`, `WORKER_LISTEN_ADDR=0.0.0.0:8081`, which a pod needs for its kubelet and scraper ([the worker's health](../docs/worker.md#health-and-readiness)); its listener starts before its check at startup, so liveness answers during the check, and a startup probe allows the check's 120 s at most; `WORKER_SHUTDOWN_TIMEOUT` 25 s plus the 3 s deadline after it make 28 s, and `terminationGracePeriodSeconds` is 40, so the hand-backs are never cut short by SIGKILL. Engine: startup and readiness on `/health`. Valkey: C97. A worker is not ready while its engine is not (C80); no Service routes to workers, so this affects only rollouts and which pod a scale-down removes first. | 9.4 |
| C103 | **Resources.** Requests for scheduling, memory limits from measurements, and no CPU limits: ONNX Runtime sizes its threads from the node's CPUs, and the API's checks and the worker's parses are bounded in time already (C36, C73), so a CPU quota would only slow them. **Worker**, per job slot (`WORKER_MAX_JOBS` 1): production requests and limits 3 GiB, above the largest resident peak 8.3 measured for a parse of the worst cases (2,050 MiB on CI's runner, [What a parse takes](../docs/worker.md#what-a-parse-takes)) and the worker's own process; `WORKER_JOB_MEMORY` (6 GiB) caps address space, which is not what the container's limit counts. kind requests less so that four workers fit beside the rest, with the same limit. A parse that reaches the container's limit is killed by the kernel; so that it is the parse process and not the worker, the parse process raises its own `oom_score_adj` on Linux before it reads (9.4), and its end is then an attempt counted as C74 (d) says. **API**: `API_MAX_CHECKS` set, never left to the node's CPUs, because a check of an image near the limit holds about 1.75 GiB (C36); its memory limit is `API_MAX_CHECKS` × 1.75 GiB plus what `API_MAX_SUBMISSIONS` submissions hold (803 MiB for 32 on Linux, [the API's memory](../docs/api.md#submitting-a-document)) plus a margin: production 4 checks and 16 submissions, kind 2 and 8. **API replicas**: fixed by the overlay (production 2, kind 1), not autoscaled (owner question 6), because the API's work is bounded by its own limits and its replicas enter C99's arithmetic. **Engine**: the simulator's needs are small; the GPU request is C95's. **Valkey**: C99. The kind overlay's whole stack fits the 7.75 GiB of Docker's VM on this Mac with at most two workers, which `just kind-deploy` sets there. | 9.3, 9.4 |
| C104 | **Security context and Pod Security.** The namespace is labelled `pod-security.kubernetes.io/enforce: restricted`, so the API server itself refuses a pod that runs as root, keeps a capability, allows privilege escalation or has no seccomp profile. Every container: `runAsNonRoot`, a fixed UID and GID (10001 for the project's images, 65532 for the simulator, 999 for Valkey), `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`, `readOnlyRootFilesystem: true` with an `emptyDir` at `/tmp` where a program may need one, `seccompProfile: RuntimeDefault`, and `automountServiceAccountToken: false`, since none calls the Kubernetes API. The images are pinned by digest everywhere and none is `:latest`; the project's own images in the kind overlay are pinned by their unique tag with `imagePullPolicy: Never` (C93). A test renders every overlay and fails on an image that breaks this. Fixes S6 and, with C98 and C108, S2 in part: the reference runs everything as root in `default`, with no securityContext, no authentication inside the cluster and `:latest` tags pulled `Always`. | 9.3, 9.4 |
| C105 | **The API's metrics** (milestone 7 left them here, C42). `prometheus-client` (the Prometheus project's Rust client, Apache-2.0 OR MIT), served on a listener of its own, `API_METRICS_ADDR` (default `127.0.0.1:8082`), not on the API's port, so that the gateway of milestone 12 never exposes them and a network policy can admit only Prometheus to them. All named `slm_ocr_api_…`, with labels from fixed sets only (no value from a job or a document): requests by operation and status, with their seconds; submissions refused, by reason (the limit on unfinished jobs, the high-water mark, no turn, a check with no verdict, the job store unavailable, and each 4xx code); checks by verdict and their seconds; submissions and checks in progress; errors from the job store by kind. Read from the job store when scraped, each within 1 s: the jobs unfinished (`XLEN`), the entries pending (`XPENDING`'s count), the jobs waiting (their difference), the dead-letter stream's length, and the server's `used_memory` and `maxmemory`, which the API reads already; a read that fails leaves those out and sets `slm_ocr_api_job_store_up` to 0. The API always has a replica, so these show the queue even when no worker runs; the scaler does not depend on them (C100). | 9.2 |
| C106 | **Scraping with the Prometheus Operator.** The Prometheus Operator (Apache-2.0) and one `Prometheus`, for kind, in `monitoring`, from C94's platform; the base declares a `ServiceMonitor` for the API's metrics port and `PodMonitor`s for the workers (no Service routes to them) and the engine, and the KEDA operator's own metrics are scraped too. A cluster that runs the operator, as many do, uses the base's monitors as they are; one that runs Prometheus without it writes its own scrape configuration from them. The label for the namespace is `namespace`, as the operator writes it, which the engine's trigger and the dashboards use; the reference's query asks for `kubernetes_namespace`, which kube-prometheus-stack does not write, and nothing scrapes its engine at all (A1). kube-prometheus-stack is not used: it brings Grafana, Alertmanager, node-exporter and kube-state-metrics, which this milestone does not need. The Prometheus image is built on BusyBox (GPL-2.0), the reason it is in owner question 2. | 9.6 |
| C107 | **Dashboards** as Grafana JSON in `deploy/dashboards/` (D24): jobs and scaling (jobs unfinished, waiting, pending and dead-lettered from the API; worker and engine replicas from the scrape targets that are up, and KEDA's figures), the pipeline (attempts by how they ended, seconds per stage, pages, recognition requests and retries, from the worker), the API (requests by status, refusals by reason, check seconds, the job store's memory against `maxmemory` and the high-water mark) and the engine (its queue). Each uses a Prometheus data source chosen by a variable, never a fixed UID. CI checks them on kind after the exit test's load: every panel's query is accepted by Prometheus and returns series, so a dashboard cannot refer to a metric that no longer exists. Whether Grafana itself runs anywhere is owner question 3. The dashboards are not README visuals; if milestone 13 shows one, it is generated from these files and recorded series (D31). | 9.6 |
| C108 | **Default-deny network policies** (owner question 4): in `slm-ocr`, a policy that denies all ingress and egress, then one per flow: anyone to the API's port 8080 (milestone 12's gateway narrows this to itself), the API and the workers to Valkey, the workers to the engine, KEDA's operator to Valkey, Prometheus to the metrics ports of the API, the workers and the engine, KEDA's operator to Prometheus, and every pod to the cluster's DNS. kindnet enforces them, and a connection made before a policy is applied survives it ("The cluster check"), so the policies are applied with everything else, before any pod starts, and the tests open new connections. | 9.7 |
| C109 | **The CI job `kubernetes`**, required by `ci-ok`, on GitHub's `ubuntu-24.04` runner (4 CPUs, 16 GB): install the pinned kind and `kubectl`; pull every third-party image once on the runner and `kind load` it, so that nothing in the cluster pulls from a registry and Docker Hub's rate limit cannot fail it; build the two images from the cache (C93) and load them; `just kind-up`; apply the kind overlay; run the tests in `deploy/tests/` marked `kubernetes` with `SLM_OCR_REQUIRE_KIND=1`, so none can be skipped there; on failure, print every pod's state and the last lines of every log. Each task adds its tests to it. On this Mac a three-node cluster took 1 min 51 s to create and KEDA 75 s more to be ready; with the builds, the deployment and the exit test the job is estimated at 20 to 30 minutes, which 9.4 and 9.8 measure and set `timeout-minutes` from with a margin. Flakiness is kept down by having no registry pulls in the cluster, by waiting on conditions (`kubectl wait`, the scaler's status) rather than sleeping, and by bounds in the tests that come from what they measure on the runner, as milestone 8's exit test does. | 9.3–9.8 |
| C110 | **Deviations (D34) and records.** A new row, V31, for C100 and C101: the worker scaled on the jobs unfinished in the job stream, one worker per job slot on CPU nodes, and the engine woken from zero by the same stream and scaled beyond one on its queue, against the reference's list length with one GPU node per task and an engine woken only by its own unscraped metric or a weekday warm window. Added as planned in 9.0, because agreeing this file settles it, and moved to in place by 9.5. A new row, V32, for C103's fixed API replicas, if the owner agrees question 6 (the reference autoscales its API on CPU). Updated when built: V1 (the Kubernetes target on kind with fake GPUs, 9.8), V6 (autoscaling, 9.5; its text changes with question 1), V13 (default-deny network policies, 9.7, if question 4 is agreed), V15 (the API's metrics, scraping and dashboards, 9.2 and 9.6), V25 (the cluster's server, 9.3). ADR 0003's second amendment (C100, 9.5) and ADR 0005's fifth (owner question 2, 9.1). | 9.0–9.9 |

### Questions for the owner

1. **C100, the worker's scaling signal** (question 7 of milestone 8, left for this breakdown). ADR 0003's amendment of 2026-12-24 has the scaler read the jobs waiting, the stream's length less its pending entries. Recommended: read the jobs **unfinished**, `XLEN`, with KEDA's `streamLength` mode, and amend ADR 0003 again. Three reasons, set out in "The scaling signal" below. (i) The HPA computes the replicas wanted from the figure, so the figure has to count every job that needs a slot: the jobs waiting drop to zero as soon as every job is picked up, and the scaler then removes the workers that are running them, then, after its cool-down, the last worker, whose job is handed back to nobody. `XLEN` counts the jobs waiting plus those running, which is exactly the slots wanted. (ii) An entry left pending when no worker runs, a dead worker's or one handed back by a worker that was scaled down, is in `XLEN`, so it keeps a worker running until that worker takes it back and finishes it; under the jobs waiting it is stranded until its record expires, with no crash needed. (iii) KEDA reads `XLEN` itself, with a user allowed only `PING` and `XLEN`, while the jobs waiting would need a figure published by another component (the API's metric of C105 through Prometheus, which would put Prometheus in the scaling path) and a reclaim that runs without workers, which can make an entry waiting again only by adding it anew, losing its delivery count and so the bound on its attempts. The costs: a scale-down may remove a busy worker, whose job is then handed back and repeated, uncounted (C100); an entry whose job record has expired counts until a worker drops it, which a worker does at once. The change also rewrites the scope line of `plans/02-milestones.md` section 9 (in this file's pull request, once agreed), and V6's text and two paragraphs of `docs/job-store.md` (in 9.5). The alternative that keeps the decision: scale on the jobs waiting through the API's metric and Prometheus, keep `minReplicaCount` at 1 so that no entry is stranded, and accept that the scaler removes busy workers whenever the queue empties; that gives up scaling to zero, which this milestone exists to show.
2. **ADR 0005 and the images** (C92, C94, C106). The project's two images are built on Debian's `python:3.12-slim`, which carries glibc (LGPL-2.1) and GNU tools under the GPL; the platform's images carry similar parts (the Prometheus and Prometheus Operator images are built on BusyBox, GPL-2.0; kind's node image is a Debian system). ADR 0005 excludes the GPL and the LGPL from what the project ships, and its amendments so far allow third-party images one by one (the engines' in milestone 4, Valkey's in milestone 7). glibc cannot be avoided: ONNX Runtime publishes no wheel for musl. Recommended: a fifth amendment, general rather than per image: (a) a third-party image the project runs (the simulator, Valkey, KEDA, the Prometheus Operator, Prometheus, kind's node image and what kind installs) is allowed pulled from its publisher at a pinned digest, unmodified, never redistributed by the project, its notable contents recorded in `NOTICE`; (b) an image the project builds from its own Dockerfiles may use an official Debian-based base pinned by digest, as long as the project does not publish the image, which stays a separate decision with its own licence review (question 5); what the project adds to an image keeps the rule. The alternatives: an amendment per image, as before, at the cost of one for each of five or more images in this milestone; or distroless bases, which still carry glibc and need Python copied in by hand, against a Debian image the Python project builds and maintains.
3. **C107, Grafana.** Grafana is under the AGPL-3.0. D24 asks for Grafana dashboards kept in the repository, which is JSON the project writes, under its own licence. Recommended: commit the dashboards, check every query against kind's Prometheus in CI (C107), and also run Grafana's official image, unmodified and pinned by digest, in the kind overlay only (never in the base or the production overlay), so that CI checks that Grafana loads each dashboard and `just kind-deploy` gives a contributor something to look at; this needs question 2's amendment to name Grafana too, since it is the AGPL itself and not a part of an image. The alternative: no Grafana anywhere in the repository; the dashboards are checked only through their queries, and whoever wants to see them imports them into a Grafana of their own.
4. **C108, bringing default-deny network policies forward from milestone 12.** `plans/02-milestones.md` gives them to milestone 12 with the gateway (D22, S2), and lists S2 "in part" here. Recommended: write them in this milestone (task 9.7), because this milestone creates every flow inside the cluster (API, workers, engine, Valkey, KEDA, Prometheus) and its CI job exercises them all; kindnet enforces them, and a connection made before a policy survives it, so policies added later are easy to get wrong without seeing it; milestone 12 then adds only the gateway's own rules and narrows the API's ingress to it. It moves a scope item between milestones, so `plans/02-milestones.md` sections 9 and 12 change in this file's pull request if agreed. The alternative: leave them in milestone 12 and drop 9.7; until then Valkey is protected by its passwords only, and the simulator's unauthenticated `/admin/config` is open to every pod in the cluster.
5. **C93, no image is published in this milestone.** Recommended: build the images in CI and load them into kind, push nowhere; publishing them (to GitHub's registry on release tags, say) is an outward action, distributes what they carry and so depends on question 2's review, and is proposed in its own task, in milestone 13 or when a real cluster needs it. The alternative: push both images to `ghcr.io/daharalabs/` from `main` and on tags in this milestone, which would let the production overlay name real digests.
6. **C103, the API's replicas fixed, not autoscaled.** The reference scales its API from 1 to 5 replicas on 70% CPU. Recommended: a fixed number set by the overlay (production 2, kind 1) and row V32, because the API's work is bounded by its own limits (`API_MAX_SUBMISSIONS`, `API_MAX_CHECKS`), its replicas enter the memory arithmetic of C99, and CPU autoscaling would need metrics-server on kind, one more component. The alternative, following the reference: a `ScaledObject` with a CPU trigger from 2 to 4 replicas, metrics-server on kind, and C99's arithmetic counting the maximum.
7. **C97, `appendfsync always`.** Recommended, so that a job the API answers 202 for survives a crash of the server: with `everysec`, Valkey's default for the append-only file, up to a second of accepted jobs can be lost. The job store's writes are few, and 9.3 measures a submission's latency under each setting on kind and records it; if `always` costs more than the measurement can justify, 9.3 puts it back to the owner. The alternative: `everysec`, the usual setting, at the cost of that second.

## The scaling signal: what each figure does

What the HPA does with each figure, given that it computes the replicas wanted as the figure divided by the target, rounded up, and that KEDA scales from 0 to 1 when the figure is above 0 and from 1 to 0 when it has stayed at 0 for the cool-down. "Pending" is an entry delivered and not yet acknowledged; the stream holds only unfinished jobs ([the layout](../docs/job-store.md#the-job-stream)).

| Figure | KEDA 2.21.2 | A new job, no worker running | Jobs running, none waiting | An entry pending, no worker running (a crash, or a worker scaled down that handed its job back) |
|---|---|---|---|---|
| Jobs unfinished, `XLEN` | `streamLength` mode (no `consumerGroup`) | Counted: a worker starts | Counted: the workers running them are kept | Counted: a worker starts, takes it back after `WORKER_CLAIM_IDLE` and finishes it |
| Jobs waiting, `XLEN` less pending | None; only through a metric that another component publishes, read with the Prometheus or Metrics API scaler | Counted | Not counted: the HPA removes busy workers, and after the cool-down the last one, whose job is handed back to nobody | Not counted: stranded until its record expires |
| Pending, `XPENDING`'s count | `pendingEntriesCount` mode (a `consumerGroup`, no `lagCount`) | Not counted until a worker reads it, which none does: no scale from zero | Counted | Counted |
| The group's lag | `lagCount` mode (a `consumerGroup` and a `lagCount`) | Counted, until the lag turns null ([ADR 0003](../docs/adr/0003-redis-streams-for-job-delivery.md#amendment-2026-12-24-autoscaling-reads-the-jobs-waiting-not-the-lag)) | Not counted | Not counted |

Only `XLEN` is right in every column. With it, the last worker is removed only when the stream is empty, which means nothing is pending.

## The KEDA check (done 2026-12-25)

Read from KEDA's source at the tag `v2.21.2`, the release of 2026-12-16, in `pkg/scalers/redis_streams_scaler.go` and `pkg/scalers/redis_scaler.go`:

- **Which mode.** `Validate()` chooses by the metadata: with no `consumerGroup`, the stream's length, `XLEN` (`xLengthFactor`, target `streamLength`, default 5); with a `consumerGroup` and a `lagCount`, the group's lag from `XINFO GROUPS`, after checking with `INFO` that the server reports version 7 or later, and `XLEN` when the group does not exist yet; with a `consumerGroup` and no `lagCount`, `XPENDING`'s summary count (target `pendingEntriesCount`, default 5).
- **Active.** `GetMetricsAndActivity` answers active when the figure is above `activationLagCount` (default 0), whatever the mode. So `streamLength` scales from zero on the first unfinished job and allows zero only when the stream is empty.
- **Connecting.** The client is go-redis v9.23.0; it is given `username` and `password` (from a `TriggerAuthentication`) and the database index, and the scaler sends `PING` when it connects.

## The cluster check (done 2026-12-25)

On this Mac (Apple M6, macOS 27.2), Docker 29.9.3 with a VM of 7.75 GiB, kind v0.33.0 (its `darwin-arm64` binary checked against the release's SHA-256) with its default node image, Kubernetes v1.37.0 and containerd 2.3.4, kindnet `v20260820`, KEDA 2.21.2 from `keda-2.21.2.yaml`, `kubectl` 1.36.1, and the Valkey and simulator images `compose.yaml` pins. The cluster, its node image and the images it pulled were deleted afterwards.

- **The cluster.** Three nodes (a control plane, a node labelled `pool=gpu`, one labelled `pool=cpu`) took 1 min 51 s to create; KEDA's three deployments were available 75 s after it was applied.
- **Scaling on `XLEN`.** A `ScaledObject` with a `redis-streams` trigger, no `consumerGroup`, `streamLength: "1"`, `pollingInterval` 5 s, `cooldownPeriod` 20 s and the HPA's scale-down window at 0, on a Deployment of pause containers. Three entries added: 1 replica after 6 s, 3 after 11 s. Then one entry read by a consumer `dead`, which never acknowledged it, and the other two deleted (`XLEN` 1, pending 1): 1 replica after 5 s, still 1 after 55 s. The entry acknowledged and deleted: 0 replicas 20 s later.
- **KEDA's user.** Valkey ran with an ACL file in which the default user was off and `keda` had `-@all +ping +xlen %R~slm-ocr:jobs`. The `ScaledObject` was ready and scaled as above; `ACL LOG` showed one refusal, of `client|setinfo`, which the client ignores.
- **Fake GPUs.** The GPU node's status patched with a capacity of 1 `nvidia.com/gpu` and the node tainted `nvidia.com/gpu=present:NoSchedule`. Of two engine replicas requesting a GPU each, tolerating the taint and selecting the node, one ran and one stayed pending with `Insufficient nvidia.com/gpu`; a pod that selected the node without the toleration stayed pending with `untolerated taint`.
- **Network policies.** From a pod in the namespace, Valkey answered `PING`. After a policy denying all ingress and egress, and two allowing a pod labelled `app=allowed` to reach Valkey and DNS: an unlabelled pod was refused (the connection timed out), the labelled pod got `PONG`, and so did nothing from a fresh pod in the namespace `keda`. KEDA's own connection, opened before the policies, kept working: a new entry still scaled the Deployment from 0 to 1.
- **Pod Security.** In a namespace labelled `pod-security.kubernetes.io/enforce=restricted`, the simulator (its image runs as 65532) and Valkey (as 999, started as `valkey-server` without the image's entrypoint, its append-only file in an `emptyDir` at `/data`) both became ready with `runAsNonRoot`, a read-only root file system, every capability dropped and the `RuntimeDefault` seccomp profile; the simulator served `vllm:num_requests_waiting` and `vllm:num_requests_running` on `/metrics`.

<details>
<summary>Commands behind this check</summary>

`kind.yaml`:

```yaml
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
nodes:
  - role: control-plane
  - role: worker
    labels: {slm-ocr.dev/pool: gpu}
  - role: worker
    labels: {slm-ocr.dev/pool: cpu}
```

```sh
shasum -a 256 -c kind-darwin-arm64.sha256sum
kind create cluster --name m9probe --config kind.yaml --wait 120s
kubectl apply --server-side -f keda-2.21.2.yaml
kubectl -n keda wait --for=condition=Available deploy --all --timeout=240s
```

The scaling probe (`probe.yaml`, abridged): a Secret holding the ACL file below, mounted at `/etc/valkey`; Valkey as a Deployment running `valkey-server --aclfile /etc/valkey/users.acl --maxmemory 64mb --maxmemory-policy noeviction --appendonly yes --dir /data` as UID 999; a Deployment `dummy-worker` of `registry.k8s.io/pause:3.10` with `replicas: 0`; a `TriggerAuthentication` reading `username` and `password` from a Secret; and this `ScaledObject`:

```text
user default off
user admin on >… ~* &* +@all
user keda on >… resetchannels -@all +ping +xlen %R~slm-ocr:jobs
```

```yaml
apiVersion: keda.sh/v1alpha1
kind: ScaledObject
metadata: {name: dummy-worker, namespace: probe}
spec:
  scaleTargetRef: {name: dummy-worker}
  minReplicaCount: 0
  maxReplicaCount: 5
  pollingInterval: 5
  cooldownPeriod: 20
  advanced:
    horizontalPodAutoscalerConfig:
      behavior: {scaleDown: {stabilizationWindowSeconds: 0}}
  triggers:
    - type: redis-streams
      metadata:
        address: valkey.probe.svc.cluster.local:6379
        stream: slm-ocr:jobs
        streamLength: "1"
      authenticationRef: {name: keda-redis}
```

```sh
vk() { kubectl -n probe exec deploy/valkey -- valkey-cli --user admin --pass … --no-auth-warning "$@"; }
vk XGROUP CREATE slm-ocr:jobs workers 0 MKSTREAM
for i in 1 2 3; do vk XADD slm-ocr:jobs '*' job_id j$i; done
# watched: kubectl -n probe get deploy dummy-worker -o jsonpath='{.spec.replicas}' every 5 s
vk XREADGROUP GROUP workers dead COUNT 1 STREAMS slm-ocr:jobs '>'
# the two other entries deleted with XDEL; watched for 55 s; then:
vk XACK slm-ocr:jobs workers <id>; vk XDEL slm-ocr:jobs <id>
vk ACL LOG 5
```

Fake GPUs:

```sh
kubectl patch node m9probe-worker --subresource=status --type=json \
  -p '[{"op":"add","path":"/status/capacity/nvidia.com~1gpu","value":"1"}]'
kubectl taint node m9probe-worker nvidia.com/gpu=present:NoSchedule
# a Deployment of 2 pause containers with resources.limits nvidia.com/gpu: 1, the toleration
# and nodeSelector pool=gpu; a Pod with the nodeSelector and no toleration
kubectl -n probe get events --field-selector reason=FailedScheduling
```

Network policies: a `NetworkPolicy` with `podSelector: {}` and `policyTypes: [Ingress, Egress]`; one admitting pods labelled `app=allowed` to Valkey's port 6379; one letting them reach Valkey and `kube-dns` on port 53. Each try was a fresh pod:

```sh
kubectl -n probe run t1 --rm -i --restart=Never --image=<the Valkey image> --labels=app=<tester|allowed> \
  --command -- sh -c 'timeout 5 valkey-cli -h valkey.probe.svc.cluster.local --user keda --pass … PING || echo BLOCKED'
```

Pod Security: `kubectl label ns restricted-probe pod-security.kubernetes.io/enforce=restricted`, then the simulator with the arguments of `simulator/config.yaml` and Valkey as above, each with the security context of C104, and `curl` through `kubectl port-forward` to the simulator's `/health` and `/metrics`.

</details>

## What it costs

No GPU and no Modal spend: the engine is the simulator and the GPUs are fake (D15, V1). CI runs on GitHub's hosted runners, free for this public repository. Two jobs are added: `images`, which builds the two images (a few minutes from a warm cache, longer when the Rust dependencies or `uv.lock` change), and `kubernetes`, estimated at 20 to 30 minutes ("C109"), which 9.4 and 9.8 measure. Nothing is pushed to a registry and nothing is deployed outside the runner.

---

## 9.0 Write the milestone 9 task breakdown

**Do**
- This file, after the checks above.
- Row V31 in `docs/deviations.md`, planned, because agreeing this file settles it (D34).
- Open one issue per task 9.1–9.9 under milestone 9, each with its acceptance criteria (#141–#149), opened with this file so that the owner can read them beside it.
- Once the owner has answered: if question 1 is agreed as recommended, the scope line of `plans/02-milestones.md` section 9 reads "the jobs unfinished (the job stream's length)" instead of the jobs waiting (ADR 0003's amendment follows in 9.5); if question 4 is, sections 9 and 12 of that file move the default-deny network policies to milestone 9, with the file's version raised; if question 6 is, row V32 is added, planned. Whatever is not agreed changes the choices and tasks that depend on it, in this pull request.

**Accept when**
- The owner has agreed this file, including C91–C110 and the answers to the questions above.
- Every scope item and the exit evidence in `plans/02-milestones.md` section 9 is covered by a task's acceptance criteria: Kustomize base and overlays (9.3, 9.4); KEDA scaling the worker on the job stream (9.5) and the engine on a signal that exists at zero replicas (9.5, 9.6); metrics scraping configured (9.6); fake GPUs on kind with scheduling, taints and tolerations exercised (9.3, 9.4); the simulator as engine (9.4); non-root containers, probes and pinned images (9.1, 9.3, 9.4); Redis (Valkey) with persistence and authentication (9.3); a CI job on kind taking replicas 0 → N → 0 with every job completed (9.8); dashboards committed (9.6). A1 (9.6), A2 (9.5, 9.8), A3 (9.5), A4 (9.4, 9.5), A5 (9.5), R4 (9.3), S2 in part (9.3, 9.4, 9.7), S6 (9.1, 9.3, 9.4).
- Each task has an issue under milestone 9, and row V31 is in the register.

## 9.1 Container images for the API and the worker

**Do**
- `services/api/Dockerfile` and `services/worker/Dockerfile`, as C92 sets out, and a root `.dockerignore` that leaves out `target/`, `.venv/`, caches, models and anything git ignores. Bases and build stages pinned by index digest, with their tags beside them.
- `just images`, which builds both for this machine, tagged as C93 says.
- The CI job `images`, required by `ci-ok`: Buildx with the Actions cache, both images built for `linux/amd64`, each run once as a smoke test, their sizes printed. Actions pinned by commit, as the others are.
- Measure in the API image the cost of one check of `one-page.pdf` (spawn, start Python, import, open), with the compiled bytecode and without it, on CI's runner, as milestone 7 measured it outside a container; record both in the pull request.
- `.github/dependabot.yml`: the `docker` ecosystem for both Dockerfiles, grouped and with the commit prefix the others use.
- `NOTICE`: each base by digest and its notable contents; the amendment to ADR 0005 if the owner agreed question 2 (or the alternative chosen).
- `docs/kubernetes.md`, begun: the images, how to build them, what each holds and runs as. `CONTRIBUTING.md`: the recipe and the job.

**Accept when**
- Both images build from a clean clone with `just images` on this Mac and in CI; neither holds `target/`, `.venv/` from the host, a test file or a model cache other than the weights the worker image fetched and checked.
- In CI: the API image starts with `API_REDIS_URL` pointing at nothing, passes its check at startup and answers `/healthz` with 200; `slm-ocr-check-document` is found on its `PATH`; the worker image runs `slm-ocr-parse-job --check-config` and exits 0 without a network.
- Each image runs as UID 10001, not root, and with `--read-only` (a read-only root file system) and `--cap-drop ALL`; each `FROM` names a digest; the Python environment holds compiled bytecode for every module of the pipeline (a test lists the `.pyc` files of the checker's imports).
- The two measurements of a check's cost, and the images' sizes, are in the pull request; `NOTICE` names every base by digest; every relative link in the changed documents resolves; `just check` and `just hooks` pass.

## 9.2 The API's metrics

**Do**
- The metrics of C105 in `services/api/`, with `prometheus-client` (the licence check of what it adds recorded in the pull request), on `API_METRICS_ADDR` (checked at startup in C43's style), started before the API listens and stopped after it drains.
- `docs/api.md`: the listener, every metric with its type, labels and meaning, and the variable. `docs/job-store.md`: the reads the metrics make, and that the API's user needs them.
- Update V15: the API's metrics are in place.

**Accept when**
- Against a real Valkey: after submissions that are accepted, refused by the limit on unfinished jobs, refused by the high-water mark and refused by each 4xx check, and reads of each kind, `/metrics` parses as Prometheus text and each counter shows them, with label values only from fixed sets.
- With jobs added and some read by a consumer that does not acknowledge them, the gauges show the jobs unfinished, pending and waiting, and the dead-letter stream's length; with the job store stopped, a scrape answers within 1.5 s, without those gauges and with `slm_ocr_api_job_store_up` 0.
- The API's port does not serve `/metrics`; `API_METRICS_ADDR` with an invalid or empty value stops the API with a message naming it.
- The contract suite still passes against the API with the worker in `contract-api`; V15 is updated; every relative link in the changed documents resolves; `just check` passes.

## 9.3 The kind cluster and the job store on it

**Do**
- `deploy/kind/cluster.yaml` and `deploy/kubernetes/platform/kind/` (C94), the fake GPUs and the taint (C95), and the recipes `just kind-up`, `just kind-down` and `just kind-secrets`.
- `deploy/kubernetes/base/` and both overlays, begun (C91): the namespace with Pod Security's `restricted` label (C104), Valkey as C97 and C98 set out, its ConfigMap, its Secrets generated on kind and named in production, and `maxmemory` by C99.
- The tests in `deploy/tests/` that need no cluster, in the Python job: every overlay renders with `kubectl kustomize`; every image in it is pinned as C104 says; C99's arithmetic holds for each overlay's values; the simulator's settings in the base equal `simulator/config.yaml` (once 9.4 adds the engine).
- The CI job `kubernetes`, required by `ci-ok` (C109), with the tests on kind marked `kubernetes`.
- Measure on kind: a submission's latency (as the API's writes, run as the user `api`) with `appendfsync always` and `everysec`, and the server's resident peak during an append-only rewrite under writes; set the production overlay's memory limit from the second with a margin; record both in the pull request.
- `docs/kubernetes.md`: the cluster, how to run it, the job store on it (persistence, users, sizing). `docs/job-store.md`: authentication on the cluster's server replaces "comes in milestone 9". Update V25: the cluster's server is in place.

**Accept when**
- In CI and on this Mac: `just kind-up` creates the cluster with KEDA and the Prometheus Operator ready, every image pinned by digest; the GPU node advertises 2 `nvidia.com/gpu` and carries the taint; a pod without the toleration is not placed on it.
- A job written as the API writes it ([the layout](../docs/job-store.md#submitting-a-job)), with its document and a pending entry, is still there, entry pending included, after the Valkey pod is deleted and comes back; the server's configuration shows `appendonly yes`, the chosen `appendfsync`, `maxmemory` and `noeviction`.
- The default user is refused; each of `api`, `worker`, `keda`, `probe` and `inspect` can run what C98 lists and is refused a command outside it (`FLUSHALL`, `CONFIG`, `KEYS`, a key outside its patterns); the readiness probe passes as `probe`.
- No file in the repository holds a password, and the kind overlay renders without the ignored files only with a message that names `just kind-secrets`.
- The measurements are in the pull request; V25 is updated; every relative link in the changed documents resolves; `just check` and `just hooks` pass.

## 9.4 The API, the worker and the engine on the cluster

**Do**
- In the base and both overlays: the API (a Deployment with its fixed replicas, Services for its port and its metrics port), the worker (a Deployment with no `replicas` field) and the engine (the simulator, a Deployment with no `replicas` field, C96, a Service), with the probes and shutdown of C102, the resources of C103, the security context of C104, the GPU request, taint and node selector of C95, and the configuration of C99 and C98. Until 9.5 the worker and engine are scaled by hand in the tests.
- The parse process raises its own `oom_score_adj` on Linux before it reads (C103), with a test.
- `just kind-deploy` (C94), which builds and loads the images and applies the kind overlay.
- The production overlay complete (C91), rendered and checked in CI with `kubectl apply --dry-run=server` against the kind cluster.
- Tests on kind: the contract suite run against the API inside the cluster (through `kubectl port-forward`) with `--expect-outcome succeeded`; the stand-in for each check below.
- `docs/kubernetes.md`: the workloads, their probes, resources, shutdown and security. `docs/worker.md` and `docs/api.md`: running in a pod.

**Accept when**
- In CI, with one worker and one engine: the contract suite passes against the API in kind with `--expect-outcome succeeded --page-limit 500`, and the job stream is empty and nothing pending afterwards.
- The engine runs on the GPU node with one fake GPU; a third engine replica stays pending for want of a GPU; the API, the worker and Valkey run on the CPU node.
- Every pod runs as the UID C104 gives it, with no service-account token mounted; the namespace refuses a pod that runs as root.
- Deleting a worker pod with a job running (SIGTERM) hands the job back (the worker's log says so), another worker finishes it with its delivery count unchanged, and the pod is gone before its grace period; deleting an API pod while a submission is in flight lets the submission finish.
- A worker pod's readiness is 503 while the engine has no replica and 200 once it is ready; the API's is 503 while Valkey is down and 200 again after, without a restart.
- In a worker pod after jobs, no process is a zombie; in a worker pod at its memory limit, the kernel kills the parse process and not the worker, and the attempt is counted.
- Rendering the overlays twice and applying them again leaves the worker's and the engine's replicas as they were (A4); the production overlay passes the server-side dry run.
- The `kubernetes` job's time is in the pull request, and its `timeout-minutes` set from it; every relative link in the changed documents resolves; `just check` and `just hooks` pass.

## 9.5 Autoscaling with KEDA

**Do**
- The worker's `ScaledObject` as C100 sets out (or as question 1's answer sets out), its `TriggerAuthentication` and the HPA's behaviour per overlay; the engine's `ScaledObject` with the job stream's trigger (C101; the Prometheus trigger follows in 9.6).
- ADR 0003's second amendment, and, if question 1 is agreed, V6's text and the paragraphs of `docs/job-store.md` that name the jobs waiting as the scaler's figure.
- `docs/kubernetes.md`: scaling, its figures, cool-downs and limits, and why a scale-down may hand a busy worker's job back.
- Move V31 to in place, and update V6.

**Accept when**
On kind, with the kind overlay's cool-downs:
- With the cluster idle (workers and engine at 0), a submitted job starts an engine and a worker, and ends `succeeded`; then both go back to 0 within the cool-down plus two polling intervals.
- With more jobs submitted than one worker can take at once, the workers go above 1 and no higher than `maxReplicaCount`, and the engine stays at 1 while any job is unfinished.
- A worker killed with SIGKILL while it holds the only unfinished job leaves at least one worker running (the replacement, or one KEDA keeps), which takes the job back after `WORKER_CLAIM_IDLE` and finishes it; the workers go to 0 only after that.
- The scaled Deployments have no `replicas` field in any rendered overlay (A4); the worker's target is `WORKER_MAX_JOBS` and its `maxReplicaCount` is within the overlay's CPU pool (A3, A5); the engine's `maxReplicaCount` is the GPUs the overlay declares (A3).
- With Valkey stopped, the workers keep their replicas (the fallback), and scaling resumes when it is back.
- ADR 0003's second amendment exists; V6 and V31 are updated; every relative link in the changed documents resolves; `just check` and `just hooks` pass.

## 9.6 Scraping and dashboards

**Do**
- The monitors of C106 in the base, the `Prometheus` of the kind platform selecting them, and the scraping of KEDA's operator.
- The engine's Prometheus trigger (C101), with its target per replica from the simulator's `max-num-seqs`.
- The dashboards of C107 in `deploy/dashboards/`, and Grafana in the kind overlay if the owner agreed question 3.
- Tests: a test without a cluster checks each dashboard's structure (a UID, a title, the data-source variable and no fixed data-source UID); a test on kind, run after load, checks that every panel's query is accepted by Prometheus and returns series, and, with Grafana, that Grafana loads each dashboard.
- `docs/kubernetes.md`: what is scraped, how, and the dashboards. Update V15: scraping and dashboards are in place.

**Accept when**
- On kind, Prometheus reports every API, worker and engine pod as a target that is up, with the label `namespace="slm-ocr"`, and the KEDA operator too (A1).
- With requests queued at the engine (the simulator slowed and more requests than its `max-num-seqs`), the engine goes from 1 to 2 replicas on the Prometheus trigger, and back to 1 when the queue empties; at zero replicas the trigger reads nothing and nothing fails.
- Every panel of every dashboard returns series after a load of jobs on kind; with Grafana, each dashboard loads without an error.
- V15 is updated; every relative link in the changed documents resolves; `just check` and `just hooks` pass.

## 9.7 Default-deny network policies

If the owner chose to leave the policies with milestone 12 (question 4), this task is dropped and its issue closed as not planned.

**Do**
- The policies of C108 in the base, applied with everything else, and in the kind platform those that Prometheus and KEDA need on their side.
- Tests on kind, each with a fresh pod: from a pod with none of the allowed labels, and from another namespace, Valkey, the engine's port and the workers' and API's metrics ports are not reachable; the allowed flows work.
- `docs/kubernetes.md`: the flows allowed and why. Update V13: default-deny network policies inside the cluster are in place; the gateway follows in milestone 12.

**Accept when**
- On kind, with the policies applied before any workload starts: a fresh pod with no allowed label cannot open a connection to Valkey, the engine, the workers' port 8081 or the API's metrics port; from the namespace `monitoring`, only Prometheus reaches the metrics ports; from `keda`, only KEDA's operator reaches Valkey.
- With the policies in place, the tests of 9.4, 9.5 and 9.6 pass.
- V13 is updated; every relative link in the changed documents resolves; `just check` and `just hooks` pass.

## 9.8 The exit evidence: from zero and back on kind

**Do**
- A test on kind, in the `kubernetes` job: from an idle cluster (workers 0, engine 0, after the cool-down), submit enough jobs through the API, with the engine slowed so that a job takes some seconds, that more than one worker is wanted; sample the replicas of the workers and the engine every 2 s; wait until every job has ended; then wait for both to go back to 0. Then, in the same run: a worker removed by a scale-down while its job runs, whose job finishes elsewhere; and a worker killed while it holds the last unfinished job, whose job is taken back by a worker that the scaler keeps.
- Record the timeline it measures on CI's runner: the first submission, the engine ready, the first worker ready, the most replicas, every job ended, the workers at 0, the engine at 0; and how many jobs were handed back by a scale-down. The pull request links the run and shows the test's log.
- `docs/kubernetes.md`: what the test shows and how to run it. Update V1: the Kubernetes target is proven on kind with the simulator and fake GPUs.

**Accept when**
- In CI: the workers go 0 → N → 0 with N at least 2 and at most their `maxReplicaCount`, and the engine 0 → 1 → 0; every job ends `succeeded` with a result that validates; afterwards the job stream is empty, nothing is pending and the dead-letter stream is empty.
- A job whose worker was removed by a scale-down ends `succeeded` with its delivery count not raised by the removal; a job whose worker was killed while it was the last unfinished one ends `succeeded`, and the workers did not reach 0 before it did.
- The timeline and the count of jobs handed back are in the pull request, measured on CI's runner; V1 is updated; every relative link in the changed documents resolves; `just check` passes.

## 9.9 Close the milestone

**Do**
- Check every deviation this milestone introduced or changed has its row, with its status current (D29, D34): V31 in place, V32 if added; V1, V6, V13, V15 and V25 updated.
- Update the README's status and figures (`just readme-figures`), and link `docs/kubernetes.md`.
- Mark this file's tasks done, then set the version in `core/pyproject.toml`, `services/api/Cargo.toml` and `services/worker/pyproject.toml` to the next minor version (`0.6.0` if milestone 4 has not closed first), and update `uv.lock` and `Cargo.lock`. `contract-suite/` and `targets/modal/` stay at `0.0.0`.
- Tag with an annotated tag whose subject names the milestone, for example `vX.Y.0: milestone 9, Kubernetes target and autoscaling`, which `release.yml` takes as the release's title.

**Accept when**
- Milestone 9 has no open issues other than this one, which the pull request closes.
- `just release-notes` lists the milestone's changes.
- After the owner merges and tags, the release exists with generated notes, and its title names milestone 9.
