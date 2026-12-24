# The API

The Kubernetes **target**'s front door: a Rust service built on Axum, in [`services/api/`](../services/api/). It implements the [contract](../contracts/README.md), keeps **documents** and **jobs** in the [job store](job-store.md), and hands jobs to workers through a stream there. Terms in **bold** are defined in [`GLOSSARY.md`](../GLOSSARY.md).

It is being built in [milestone 7](../plans/milestone-07-rust-api.md). Today it has its configuration, its connection to the job store, its health endpoints and its logs, and it serves the contract's two [reads of a job](#reading-a-job). Submitting a document, `POST /v1/jobs`, is not served yet (task 7.5), so nothing outside the tests puts a job in the store.

## Running it

It needs [Rust](../CONTRIBUTING.md#running-the-checks-locally) and, for the job store, Docker.

```sh
just valkey                              # in one terminal: the job store's server
cargo run --locked -p slm-ocr-api        # in another: the API
curl -i http://127.0.0.1:8080/readyz
```

`just valkey` runs the `valkey` service of [`compose.yaml`](../compose.yaml) on `127.0.0.1:16379`, which is where the API looks by default. `SLM_OCR_VALKEY_PORT` changes the port and `SLM_OCR_VALKEY_MAXMEMORY` the memory limit (512 MiB). The server has no password. Its port is published on the loopback interface only, but other containers on Docker's default bridge can reach it too. Ctrl-C stops it, and `docker compose --profile valkey rm --stop --force --volumes valkey` removes it and its data, and nothing else of the Compose project.

On SIGTERM the API takes no more connections, finishes the requests in flight and exits with status 0. It waits for them `API_SHUTDOWN_TIMEOUT` seconds at most, 25 by default: what is still open then is dropped, the log says so, and the status is still 0. While it serves, no time limit applies to the head of a request, so a client that never ends one keeps its connection open. Windows, a development platform only, has no SIGTERM, and there Ctrl-C does the same.

## Reading a job

The bodies, statuses and codes are the [contract](../contracts/openapi.yaml)'s.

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

The API starts whether or not the job store is there. Until it is, `/readyz` answers 503.

## Configuration

`API_*` environment variables only. Each is checked at startup, and a value that cannot be used stops the API with a log line that names the variable. A variable set to an empty value is an error, not the default.

| Variable | Default | What it sets |
|---|---|---|
| `API_LISTEN_ADDR` | `127.0.0.1:8080` | Where the API listens, as `host:port` |
| `API_SHUTDOWN_TIMEOUT` | 25 | The longest, in seconds, the requests in flight may take to finish after SIGTERM |
| `API_REDIS_URL` | `redis://127.0.0.1:16379` | The job store's server: `redis://`, `valkey://` or `redis+unix://`. A password in the URL is used, and the URL is never logged. TLS is not built in, so `rediss://` is refused. |
| `API_REDIS_POOL_SIZE` | 16 | The most connections to the job store |
| `API_REDIS_POOL_TIMEOUT` | 5 | The longest, in seconds, getting a connection from the pool may take, waiting for a server that does not answer included; then 503 |
| `API_REDIS_HIGH_WATER` | 0.8 | The share of the server's `maxmemory` at which new documents are refused with 503, over 0 and at most 1. [Memory](job-store.md#memory) says how. |
| `API_KEY_PREFIX` | `slm-ocr` | The start of every [key](job-store.md#keys): letters A to Z, digits, `_`, `.`, `:` and `-` |
| `API_JOB_TTL` | 86400 | How long, in seconds, a job's keys last |

These are read and checked too, and nothing uses them until the operations that need them are served:

| Variable | Default | What it will set | Used from task |
|---|---|---|---|
| `API_MAX_SUBMISSIONS` | 32 | Submissions read at once | 7.5 |
| `API_BODY_TIMEOUT` | 60 | The longest, in seconds, a submission's body may take to arrive | 7.5 |
| `API_PAGE_LIMIT` | 500 | The most pages a PDF may have | 7.3 |
| `API_CHECK_TIMEOUT` | 10 | The longest, in seconds, a check of one document may take | 7.3 |
| `API_MAX_CHECKS` | The number of CPUs | Documents checked at once | 7.3 |
| `API_CHECKER` | `slm-ocr-check-document` | The program that checks a document | 7.3 |

Times are whole numbers of seconds, at least 1. The pool size, the submissions and the checks are from 1 to 10,000.

Four limits are fixed: a new connection to the job store may take 5 s, the check of an idle connection before it is used again 1 s, the server may take 30 s to answer a command, and readiness waits 1 s.

## Errors

Errors are Problem Details (RFC 9457) with the contract's `code`. A job store that cannot be reached, a connection that is not ready in time, a server too short of memory for a new document and a write the server refuses are 503 `service_unavailable`. A job record the API cannot read, or a result that is not stored as a string, is 500 `internal_error`. A path or method that does not exist is 404 or 405 with no `code`. The cause goes to the log, not to the client.

## Logs

One JSON object a line on standard output, with `timestamp`, `level`, `message`, `target` and the event's own fields. Every line about a job holds its `job_id`.

## Retention

The contract does not fix how long a job is kept. Here its record and document are kept for `API_JOB_TTL` from submission, 24 hours by default. From milestone 8 the worker starts the record's and the result's time again when the job finishes, so they are kept that long after it.

## Tests

`cargo test`, or `just test-rust`. The tests that need the job store start their own Valkey from `compose.yaml`, on a free port and in a Compose project of their own, and remove it afterwards. Without Docker they return early and say why on standard error; with `SLM_OCR_REQUIRE_VALKEY=1`, as in CI, they fail instead.

A test run that is killed removes nothing and can leave a project named `slm-ocr-valkey-test-<id>`. `docker compose ls --all` lists it, and `docker compose -p <name> down --volumes` removes it.
