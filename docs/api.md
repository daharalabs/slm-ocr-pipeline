# The API

The Kubernetes **target**'s front door: a Rust service built on Axum, in [`services/api/`](https://github.com/daharalabs/slm-ocr-pipeline/tree/main/services/api/). It implements the [contract](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/contracts/README.md), keeps **documents** and **jobs** in the [job store](job-store.md), and hands jobs to workers through a stream there. Terms in **bold** are defined in [`GLOSSARY.md`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/GLOSSARY.md).

It was built in [milestone 7](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-07-rust-api.md). It serves the contract's three operations, [submitting a document](#submitting-a-document) and the two [reads of a job](#reading-a-job), with its [document check](#document-checks), health endpoints, logs and, from [milestone 9](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-09-kubernetes.md), [metrics](#metrics). The [worker](worker.md) takes its jobs and parses them ([running the two together](contract.md#the-api-and-the-worker)). With no worker running, each stays `queued` until it expires, and its stream entry stays after that: the API takes `API_MAX_UNFINISHED` documents and then [refuses more](job-store.md#unfinished-jobs-are-limited). For tests and local work without the layout model and an engine, the [stand-in worker](contract.md#the-api-and-the-stand-in-worker) moves them through their life without parsing them.

## Running it

It needs [Rust](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/CONTRIBUTING.md#running-the-checks-locally), [uv](https://docs.astral.sh/uv/) for the Python environment that holds the [checker](#document-checks), and, for the job store, Docker.

```sh
just valkey       # in one terminal: the job store's server
just serve-api    # in another: the API, built and run with the checker on PATH
curl -i -F document=@contracts/examples/documents/one-page.pdf http://127.0.0.1:8080/v1/jobs
curl http://127.0.0.1:8082/metrics   # the API's metrics, on a listener of their own
```

`just serve-api` runs `uv run --locked cargo run --locked -p slm-ocr-api`: a debug build, for local work. It sets `API_MAX_UNFINISHED` to 32 and `API_MAX_SUBMISSIONS` to 8, unless they are set already, so that they [fit the 512 MiB](job-store.md#unfinished-jobs-are-limited) of the server that `just valkey` runs.

`just valkey` runs the `valkey` service of [`compose.yaml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/compose.yaml) on `127.0.0.1:16379`, which is where the API looks by default. `SLM_OCR_VALKEY_PORT` changes the port and `SLM_OCR_VALKEY_MAXMEMORY` the memory limit (512 MiB). The server has no password. Its port is published on the loopback interface only, but other containers on Docker's default bridge can reach it too. Ctrl-C stops it, and `docker compose --profile valkey rm --stop --force --volumes valkey` removes it and its data, and nothing else of the Compose project.

On SIGTERM or SIGINT (Ctrl-C) the API takes no more connections, finishes the requests in flight and exits with status 0. It waits for them `API_SHUTDOWN_TIMEOUT` seconds at most, 25 by default: what is still open then is dropped, a [check](#document-checks) still running among it, whose checker is killed, the log says so, and the status is still 0. A signal during [the check at startup](#the-check-at-startup) kills that checker and exits with status 0 too. While it serves, no time limit applies to the head of a request, so a client that never ends one keeps its connection open. Windows, a development platform only, has no signals, and there Ctrl-C does the same.

## Submitting a document

`POST /v1/jobs` takes one document as the file part named `document` of a `multipart/form-data` request, and answers 202 with `{"job_id": "...", "status": "queued"}` and `Location: jobs/<job_id>`. The reference is relative, so it resolves to the job's status URL under whatever path prefix a gateway serves the API. The job ID is a random UUID. The limits and their order are the [contract](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/contracts/openapi.yaml)'s:

| What is wrong, first to last | Answer |
|---|---|
| The submission gets [no turn](#submitting-a-document) within `API_SUBMISSION_WAIT` | 503 `service_unavailable`, whatever it holds |
| The body is over 10 MiB + 64 KiB (10,551,296 bytes), whatever it holds | 413 `document_too_large` |
| It is not `multipart/form-data`, cannot be read as it, is cut short, or has no file part named `document` | 400 `missing_document` |
| It has more than one part named `document` | 400 `multiple_documents` |
| The document is over 10 MiB (10,485,760 bytes) | 413 `document_too_large` |
| It does not begin with the signature of a PDF, a PNG or a JPEG | 415 `unsupported_document_type` |
| It cannot be opened, or is over the pixel limit, or cannot be checked [within what a check may use](#document-checks) | 422 `unreadable_document` |
| It is a PDF of more than `API_PAGE_LIMIT` pages | 422 `too_many_pages` |
| The check gives no verdict, [too many jobs are unfinished](job-store.md#unfinished-jobs-are-limited), or the job store cannot take the job | 503 `service_unavailable` |

The part named `document` is the one whose `Content-Disposition` has a `name` parameter that says `document`; if it has two `name` parameters, which `multipart/form-data` does not provide for, the last counts. A file part is one whose `Content-Disposition` has a `filename` parameter, even an empty one. The names of both parameters are matched in any case, and text inside another parameter's quoted value is not a parameter. The file name and the declared media type are not used, and other parts are ignored. A file name need not be UTF-8: one in Latin-1, say, makes a file part too. A part header may not hold a control character other than the tab, whichever part it is of, the file name included: the multipart parser reads no such header, and the request is 400 `missing_document`, as the contract permits. A client can percent-encode such a character. A part may have no more than 32 headers, which is as many as the multipart parser reads; one with more is 400 `missing_document` too, as the contract also permits. A header's length has no limit of its own, only the body's. The signature and everything after it are judged by the [checker](#document-checks); the API itself looks only at the request and at the document's size.

An accepted document is written to the [job store](job-store.md#submitting-a-job) first, then its job record and stream entry in one transaction. A refused request leaves nothing there. A write that fails part of the way can leave a document, which expires.

Two sorts of bound keep uploads from exhausting the API.

- **At once.** At most `API_MAX_SUBMISSIONS` submissions have a turn: each holds one from before its body is read until it is answered, so the documents held in memory are at most that many. The body of one over that is not read while it waits. One that has waited `API_SUBMISSION_WAIT` seconds is turned away with 503 `service_unavailable`, after its body has been read and dropped, within the two time limits below, so that the client still gets the answer. No `Retry-After` is sent: the contract has none.
- **In time.** A body has `API_BODY_TIMEOUT` seconds from when the API starts to read it, and may go `API_BODY_IDLE_TIMEOUT` seconds at most without any more of it arriving. One that runs out of either is treated as cut short, 400 `missing_document`, or 413 if what did arrive is already over the body's limit. Waiting for a turn, the check and the writes are not counted.

**Memory.** A submission takes more than its document, which is copied while it is written to the job store. With 32 submissions of a 10,485,760-byte PNG at once, all accepted, the API's resident memory peaked at 700 MiB on macOS 27.2.1 (the real checker; `ps`, sampled every 10 ms) and at 803 MiB on Linux (an arm64 `rust:1.100-slim` container under Docker 29.9.3; a stand-in checker; `VmHWM`), from 4 to 5 MiB idle: 22 to 25 MiB a submission. On Linux 653 MiB was still resident after the third of three rounds. These are from an Apple M6 (12 cores, 32 GB) and a release build (`cargo build --release -p slm-ocr-api`, Rust 1.100.1); the script that sends the load is in the description of [pull request #97](https://github.com/daharalabs/slm-ocr-pipeline/pull/97). The checkers' memory comes [on top](#document-checks).

These bounds limit what an upload holds and for how long, not who may upload. A client that sends a little more just inside the idle limit still keeps its turn for `API_BODY_TIMEOUT`, and one that opens many connections makes others wait or be turned away. Limits on connections and on the rate of requests are the gateway's ([milestone 12](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/02-milestones.md), decision D22).

A body that arrives in time is read to its end before anything is answered, a refusal too, so that a client that sends all of it before it listens still gets the answer. A client that closes its connection while its document is being checked gives up its submission: the checker is killed and the turn freed. One that goes away while the job is being written may leave only the document, which expires, or a queued job that no client knows of. That job's record and document expire but its stream entry does not: it stays until a worker's script [drops it](job-store.md#when-a-jobs-keys-have-expired). The log has the job's ID, on the line `the request ended while its job was being written`.

## Reading a job

The bodies, statuses and codes are the [contract](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/contracts/openapi.yaml)'s.

| Request | Answer | What it reads in the [job store](job-store.md) |
|---|---|---|
| `GET /v1/jobs/{job_id}` | 200 with the job: its status, its times and, for a failed job, its error | The job record, and nothing else, so polling never moves a document or a result |
| `GET /v1/jobs/{job_id}/result` | For a `succeeded` or `partial` job, 200 with the result's bytes as the worker stored them. 409 `job_not_finished` while it is `queued` or `running`, and 409 `job_failed` once it has failed. | The job record, then the result of a job that has one |

Both answer 404 `job_not_found` for an ID that names no job: one never made, one that has expired, or one that does not match the contract's pattern, for which the store is not asked. The result read answers it too for a finished job whose result is gone, and logs a warning.

## Health

Neither endpoint is part of the contract.

| Endpoint | Meaning | Answer |
|---|---|---|
| `GET /healthz` | Liveness: the process serves requests. It does not look at the job store. | 200 |
| `GET /readyz` | Readiness: the job store answers within 1 s and has the workers' consumer group, which the check creates if it is missing. | 200, or 503 `service_unavailable` |

The API starts whether or not the job store is there. Until it is, `/readyz` answers 503. It does not start without a checker that works: see [the check at startup](#the-check-at-startup).

## Metrics

The API serves its metrics on a listener of its own, `API_METRICS_ADDR`, and not on its own port, so that a gateway in front of the API never exposes them and a network policy can admit a scraper alone. The default, `127.0.0.1:8082`, answers this host only. There is no authentication, so give it another address only where whoever can reach it may see the metrics. A pod needs `API_METRICS_ADDR=0.0.0.0:8082`. Several APIs on one host need an address each; port 0 takes a free one, which the line `serving metrics` names.

The listener starts before the API listens and stops after it has [drained](#running-it), so a scrape during a drain still answers.

### The listener

It answers `GET /metrics`, in the [OpenMetrics](https://prometheus.io/docs/specs/om/open_metrics_spec/) text format 1.0.0, and nothing else: another path is 404, and another method, `HEAD` among them, 405 with `Allow: GET`, an answer to `HEAD` without a body. It serves a scraper, so what a client can hold of it is bounded:

- One request on a connection, which is then closed.
- A request's line and headers have 1 s to arrive and 16 KiB together, and a connection lasts 3 s at most.
- No more than 32 connections are open at once. For a newer one, the oldest whose request has not arrived is closed, or the oldest of all when each has sent its request; the log says so at most once a minute.

### What is measured

On the Kubernetes target, [Prometheus scrapes them](kubernetes.md#scraping) and [the dashboards](kubernetes.md#dashboards) show them. All are named `slm_ocr_api_…`, and only the API's own are exported. No label takes its value from a job, a document or anything else a client sends: each has a fixed set of values. Counts start at zero with each process, and every series is there from the start but those of `slm_ocr_api_request_seconds`, which come with their first request.

| Metric | Type | Labels | What it says |
|---|---|---|---|
| `slm_ocr_api_request_seconds` | histogram | `operation`, `status` | Requests to the API's port, and the seconds from a request's head arriving to its answer |
| `slm_ocr_api_submissions_refused_total` | counter | `reason` | [Submissions](#submitting-a-document) answered without a job, by why |
| `slm_ocr_api_submissions_in_progress` | gauge | | Submissions that have a turn now, of `API_MAX_SUBMISSIONS` |
| `slm_ocr_api_check_seconds` | histogram | `verdict` | [Checks](#document-checks), and the seconds from a check starting its checker to its verdict, the wait for a slot not counted |
| `slm_ocr_api_checks_in_progress` | gauge | | Checkers running now, of `API_MAX_CHECKS` |
| `slm_ocr_api_job_store_errors_total` | counter | `kind` | Errors from the job store met in answering a request, readiness included |
| `slm_ocr_api_jobs_unfinished` | gauge | | Jobs unfinished: the [job stream](job-store.md#the-job-stream)'s length |
| `slm_ocr_api_jobs_pending` | gauge | | Jobs that a worker has taken and not finished: the group's pending count |
| `slm_ocr_api_jobs_waiting` | gauge | | Unfinished less pending: jobs that no worker has taken |
| `slm_ocr_api_dead_letter_entries` | gauge | | The [dead-letter stream](job-store.md#giving-a-job-up)'s length |
| `slm_ocr_api_job_store_used_memory_bytes` | gauge | | The server's `used_memory` |
| `slm_ocr_api_job_store_max_memory_bytes` | gauge | | The server's `maxmemory`, 0 for no limit |
| `slm_ocr_api_job_store_up` | gauge | | 1 if this scrape read all of the above from the job store, else 0 |

A submission that was accepted is a request with `operation="submitDocument"` and `status="202"`. A request given up before it was answered, as when its client goes away or the drain's deadline passes, is counted neither as a request nor as a refusal, and a check given up so has no verdict and is not counted.

The labels' values:

| Label | Values |
|---|---|
| `operation` | The contract's `submitDocument`, `getJob` and `getJobResult`, `healthz`, `readyz`, and `other` for every other path and method. A `HEAD` counts as a `GET` does, under the same operation |
| `status` | The answer's HTTP status |
| `reason` | The contract's code for a document at fault: `missing_document`, `multiple_documents`, `document_too_large`, `unsupported_document_type`, `unreadable_document` or `too_many_pages`. Else `no_turn`, `no_verdict` (the [check gave none](#document-checks)), `unfinished_limit` ([`API_MAX_UNFINISHED`](job-store.md#unfinished-jobs-are-limited)), `memory_high_water` ([`API_REDIS_HIGH_WATER`](job-store.md#memory)), `job_store_unavailable` or `internal_error` |
| `verdict` | `accepted`, `document_too_large`, `unsupported_document_type`, `unreadable_document`, `too_many_pages`, or `no_verdict` |
| `kind` | `pool_timeout` (no connection was ready in time), `pool` (the pool failed otherwise), `connection` (the server could not be reached, or the connection broke), `timeout` (it did not answer in time), `reply` (it answered with an error, as for a permission the user lacks), `memory_unread`, `corrupt_record` or `corrupt_result` |

The job store's gauges are [read when the scrape comes](job-store.md#what-the-metrics-read), in one round trip that has 1 s, over connections kept for this, so that a scrape takes none from the requests. A read that fails leaves out its gauges and no others, and `slm_ocr_api_job_store_up` is 0; with a server that does not answer, all of them are left out. The log says why, at most once a minute. The counts are read one after the other while workers run, so they can differ by what happened in between.

Each replica of the API reads the same job store, so take the `max` of these gauges over replicas, not their `sum`. The API's own counts are added up as usual. The API always has a replica, so the queue shows here when no worker runs; the [autoscaler](kubernetes.md#scaling) reads the job store itself, not these.

## Configuration

`API_*` environment variables only. Each is checked at startup, and a value that cannot be used stops the API with a log line that names the variable. A variable set to an empty value is an error, not the default.

| Variable | Default | What it sets |
|---|---|---|
| `API_LISTEN_ADDR` | `127.0.0.1:8080` | Where the API listens, as `host:port` |
| `API_METRICS_ADDR` | `127.0.0.1:8082` | Where the [metrics](#metrics) are served, as `host:port` |
| `API_SHUTDOWN_TIMEOUT` | 25 | The longest, in seconds, the requests in flight may take to finish after SIGTERM or SIGINT |
| `API_REDIS_URL` | `redis://127.0.0.1:16379` | The job store's server: `redis://`, `valkey://` or `redis+unix://`. A password in the URL is used, and the URL is never logged. TLS is not built in, so `rediss://` is refused. |
| `API_REDIS_POOL_SIZE` | 16 | The most connections to the job store |
| `API_REDIS_POOL_TIMEOUT` | 5 | The longest, in seconds, getting a connection from the pool may take, waiting for a server that does not answer included; then 503 |
| `API_REDIS_HIGH_WATER` | 0.8 | The share of the server's `maxmemory` at which new documents are refused with 503, over 0 and at most 1. [Memory](job-store.md#memory) says how. |
| `API_MAX_UNFINISHED` | 100 | The jobs unfinished at which new documents are refused with 503, at least 1. It is chosen with the server's `maxmemory`: [Unfinished jobs are limited](job-store.md#unfinished-jobs-are-limited) says how. |
| `API_KEY_PREFIX` | `slm-ocr` | The start of every [key](job-store.md#keys): letters A to Z, digits, `_`, `.`, `:` and `-` |
| `API_JOB_TTL` | 86400 | How long, in seconds, a job's keys last |
| `API_MAX_SUBMISSIONS` | 32 | The most submissions [in progress at once](#submitting-a-document) |
| `API_SUBMISSION_WAIT` | 10 | The longest, in seconds, a submission waits for its turn; then 503 |
| `API_BODY_TIMEOUT` | 60 | The longest, in seconds, a submission's body may take to arrive |
| `API_BODY_IDLE_TIMEOUT` | 10 | The longest, in seconds, a submission's body may go without any more of it arriving |
| `API_PAGE_LIMIT` | 500 | The most pages a PDF may have. [The check](#document-checks) refuses a longer one. |
| `API_CHECK_TIMEOUT` | 10 | The longest, in seconds, a check of one document may take, Python's start-up included |
| `API_MAX_CHECKS` | The number of CPUs | The most documents checked at once |
| `API_CHECKER` | `slm-ocr-check-document` | The program that checks a document: a path, or a name found on `PATH` |

Times are whole numbers of seconds, at least 1. The pool size, the submissions and the checks are from 1 to 10,000.

Four limits are fixed: a new connection to the job store may take 5 s, the check of an idle connection before it is used again 1 s, the server may take 30 s to answer a command, and readiness waits 1 s.

## Document checks

The API never parses a **document** itself. For each one it runs the **checker**, `slm-ocr-check-document` (`API_CHECKER`), in a process of its own, which opens the document with the pipeline's own [`open_document`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/core/src/slm_ocr/pipeline/documents.py) and exits. So the API and the worker judge a document with the same code, and give the same verdict and page count when both are installed from the same `uv.lock` and given the same page limit. Every [submission](#submitting-a-document) that gets a turn with one document within the size limit runs it once, as does [the start of the API](#the-check-at-startup).

The checker reads the document on standard input and writes one JSON object to standard output:

```json
{"verdict": "accepted", "pages": 2}
{"verdict": "too_many_pages", "message": "the document has 501 pages, more than 500"}
```

It takes the page limit (`--page-limit`) and its caps (`--cpu-seconds`, `--address-space`, in bytes) as options, and can be run by hand:

```sh
uv run --locked slm-ocr-check-document < document.pdf
```

At most `API_MAX_CHECKS` checks run at once, and the time waited for a slot does not count. Each is bounded:

- **Time.** The API kills a checker that has not ended `API_CHECK_TIMEOUT` seconds after it started. The checker also caps its own CPU time at the same number of seconds, with the hard limit a second above the soft one, so that the cap ends it with SIGXCPU and not with SIGKILL.
- **Memory.** On Linux the checker caps its address space at 2 GiB before it reads, which every image up to the pixel limit fits in. Elsewhere it is not capped.

So that a crash leaves no copy of the document, the checker limits the size of a core file to 0 and, on Linux, makes its process undumpable, so that no dump is written to a file or handed to the program that `core_pattern` names. On Linux it also raises its own `oom_score_adj` to 1000, so that when memory runs out, as at a container's memory limit, the kernel kills the checker and not the API ([out of memory](kubernetes.md#out-of-memory)). On Windows, a development platform only, it has none of these limits.

| A check ends with | What it comes to |
|---|---|
| A verdict of accepted | The document's page count |
| A verdict of refused | The contract's code: 413, 415 or 422 |
| No answer within the time limit | 422 `unreadable_document` |
| Death by SIGXCPU, from its cap on CPU time, or by a crash: SIGSEGV, SIGBUS, SIGABRT, SIGFPE, SIGILL or SIGTRAP, which a crash trap inside a decoder raises | 422 `unreadable_document` |
| Death by any other signal, such as the SIGKILL of an out-of-memory killer | 503 `service_unavailable`, and an error in the log |
| An allocation over the address-space cap, which the checker answers itself | 422 `unreadable_document` |
| Failing to start, ending without success, or answering something else | 503 `service_unavailable`, and an error in the log |

The one way the API and the pipeline can differ is the caps: a document that needs more time or memory than a check may use is refused here, although the pipeline, which has neither cap, would parse it.

A process per check costs Python's start-up each time, and an image at the pixel limit holds up to about 1.75 GiB while it is checked ([measured here](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-07-rust-api.md#the-checkers-start-up-and-memory-done-2026-12-24), with the hardware and versions), so `API_MAX_CHECKS` also sets how much memory the API needs.

The checker is run outside the API's process group, so that Ctrl-C or a SIGTERM to the group, on which the API drains, does not refuse the documents of requests still in flight, and without `API_REDIS_URL`, which may hold a password. What it writes to standard error goes to the API's.

### The check at startup

Before it listens, the API checks a PDF of one page that is built into it. If the checker cannot be run or does not accept the PDF, the API exits with a log line that begins `API_CHECKER:`, so that a broken installation shows at once and not as refused documents.

## In a pod

The [Kubernetes target](kubernetes.md#the-workloads) runs the API with `API_LISTEN_ADDR=0.0.0.0:8080` and `API_METRICS_ADDR=0.0.0.0:8082`, so that the kubelet's probes and a scraper reach it, and behind two Services, `api` and `api-metrics`. It is a fixed number of replicas, each with `API_MAX_CHECKS` set and a memory limit that holds its checks and submissions. On deletion it sleeps 5 s before SIGTERM, so that the Service drops it, then [drains](#running-it): a submission in flight finishes. A checker that takes the pod past its memory limit is killed alone, on a cluster whose kubelets run with [`singleProcessOOMKill: true`](kubernetes.md#out-of-memory), and its submission answered 503.

## Errors

Errors are Problem Details (RFC 9457) with the contract's `code`. A job store that cannot be reached, a connection that is not ready in time, a server too short of memory for a new document, as many jobs unfinished as `API_MAX_UNFINISHED` allows, a write the server refuses, a [check](#document-checks) that gives no verdict and a submission that gets no [turn](#submitting-a-document) in time are 503 `service_unavailable`. A job record the API cannot read, or a result that is not stored as a string, is 500 `internal_error`. A path or method that does not exist is 404 or 405 with no `code`. The cause goes to the log, not to the client.

## Logs

One JSON object a line on standard output, with `timestamp`, `level`, `message`, `target` and the event's own fields. Every line about a job holds its `job_id`. A refused document has no job: its line holds the contract's `code` and what is wrong with it. No line holds any of a document's content.

## Retention

The contract does not fix how long a job is kept. Here its record and document are kept for `API_JOB_TTL` from submission, 24 hours by default. From milestone 8 the worker starts the record's and the result's time again when the job finishes, so they are kept that long after it.

## Tests

`just test-rust`, which runs `cargo test` through `uv run`, so that the checker is on `PATH`. The tests of the metrics read `/metrics` with the Prometheus project's own OpenMetrics parser, from the same environment. A bare `cargo test` returns early from the tests that need the checker and says why on standard error; with `SLM_OCR_REQUIRE_CHECKER=1`, as in CI, they fail instead. The test of the checker's limits writes what a check costs to standard error; with `SLM_OCR_MEASURE_AT_ONCE=1`, as in CI, it also runs one check for each CPU at once, each of which holds up to about 1.75 GiB. The tests that need the job store start their own Valkey from `compose.yaml`, on a free port and in a Compose project of their own, and remove it afterwards. Without Docker they return early and say why on standard error; with `SLM_OCR_REQUIRE_VALKEY=1`, as in CI, they fail instead.

A test run that is killed removes nothing and can leave a project named `slm-ocr-valkey-test-<id>`. `docker compose ls --all` lists it, and `docker compose -p <name> down --volumes` removes it.
