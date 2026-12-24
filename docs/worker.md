# Worker

The **worker** is the Kubernetes **target**'s service that takes **jobs** from the [job store](job-store.md), runs the **pipeline** on each and finishes it. It is a Python package of its own, `slm-ocr-worker` in [`services/worker/`](../services/worker/), which depends on the pipeline (`slm-ocr`), the job store's client and the metrics library. Terms in **bold** are defined in [`GLOSSARY.md`](../GLOSSARY.md).

It is being built in milestone 8. What is in place: its [configuration](#configuration), its [logs](#logs), the job store's scripts and the module that runs them ([`store.py`](../services/worker/src/slm_ocr_worker/store.py)), and the interface between its loop and a **parse process** ([`parsing.py`](../services/worker/src/slm_ocr_worker/parsing.py)). The loop that takes jobs and the parse process come next, so `slm-ocr-worker` checks its configuration and stops, and `slm-ocr-parse-job` answers nothing.

## Two programs

| Command | What it is |
|---|---|
| `slm-ocr-worker` | The service. Its own process only does I/O, on one event loop. |
| `slm-ocr-parse-job` | The **parse process**: one **attempt** at one job, in a process started for it, so that the work on a document is bounded in time and a crash takes no other job with it. |

## Configuration

Environment variables only. The worker's own are `WORKER_*`; the pipeline's are the `SLM_OCR_*` variables of [`slm-ocr parse`](pipeline.md#configuration), read by the same code, so that a variable means one thing wherever it is read. Every value is checked at startup, and a value that cannot be used stops the worker, with exit status 2 and a log line that names the variable.

For the `WORKER_*` variables, an empty value is an error, not the default, and times are whole seconds of at least 1. Sizes are whole numbers of bytes.

| Variable | Default | What it sets |
|---|---|---|
| `WORKER_REDIS_URL` | `redis://127.0.0.1:16379` | The job store's server: `redis://` or `valkey://`, or a Unix socket as `unix://` or `redis+unix://` with `db`, `user` and `pass`. A password in the URL is used, a socket's path may be percent-encoded, and the URL is never logged. TLS is not built in, so `rediss://` is refused. |
| `WORKER_KEY_PREFIX` | `slm-ocr` | The start of every [key](job-store.md#keys). Set it as `API_KEY_PREFIX`. |
| `WORKER_JOB_TTL` | 86400 | How long, in seconds, a finished job's keys last. Set it as `API_JOB_TTL`. |
| `WORKER_MAX_JOBS` | 1 | The most attempts at once, from 1 to 10,000. The pool holds 3 connections more, one of them for blocking reads. |
| `WORKER_JOB_TIMEOUT` | 1800 | The longest, in seconds, an attempt may take |
| `WORKER_JOB_MEMORY` | 4294967296 (4 GiB) | The parse process's address-space cap, on Linux. A default chosen, not measured; task 8.3 measures it. |
| `WORKER_MAX_RESULT_BYTES` | 16777216 (16 MiB) | The largest result a job may have. A bound chosen, not measured, and chosen [together with the API's limit on unfinished jobs and the server's `maxmemory`](job-store.md#unfinished-jobs-are-limited). |
| `WORKER_MAX_ATTEMPTS` | 3 | The [attempts](job-store.md#attempts) a job has |
| `WORKER_HEARTBEAT` | 10 | How often, in seconds, the worker [touches](job-store.md#heartbeats-and-taking-back) an entry it holds |
| `WORKER_CLAIM_IDLE` | 60 | How long, in seconds, an entry goes untouched before another worker takes it; at least three heartbeats |
| `WORKER_DEAD_LETTER_MAXLEN` | 10000 | About the most entries the [dead-letter stream](job-store.md#giving-a-job-up) keeps |
| `WORKER_SHUTDOWN_TIMEOUT` | 25 | The longest, in seconds, the attempts running may take to finish once the worker is told to stop |
| `WORKER_LISTEN_ADDR` | `127.0.0.1:8081` | Where health and metrics will be served, as `host:port` |
| `WORKER_PARSER` | `slm-ocr-parse-job` | The parse process's program: a path, or a name found on `PATH` |

Of the pipeline's variables, `SLM_OCR_ENGINE_URL`, `SLM_OCR_MODEL` and `SLM_OCR_PROFILE` are required, and `SLM_OCR_MAX_PAGES` is to be set as the API's `API_PAGE_LIMIT`. `SLM_OCR_REPORT` and `SLM_OCR_WAIT_READY` do not apply and are not read: the parse report is always logged, and the worker always waits for the engine.

## Logs

JSON lines on standard output with `timestamp`, `level`, `message`, `target` and the event's own fields, as the [API](api.md) writes them. Every line about a job holds its `job_id`. No line the worker writes itself holds a document's content or the job store's URL.
