# Worker

The **worker** is the Kubernetes **target**'s service that takes **jobs** from the [job store](job-store.md), runs the **pipeline** on each and finishes it. It is a Python package of its own, `slm-ocr-worker` in [`services/worker/`](../services/worker/), which depends on the pipeline (`slm-ocr`), the job store's client and the metrics library. Terms in **bold** are defined in [`GLOSSARY.md`](../GLOSSARY.md).

It is being built in milestone 8. What is in place: its [configuration](#configuration), its [logs](#logs), the job store's scripts and the module that runs them ([`store.py`](../services/worker/src/slm_ocr_worker/store.py)), the interface between its loop and a **parse process** ([`parsing.py`](../services/worker/src/slm_ocr_worker/parsing.py)), and [the loop](#how-a-job-moves-through-the-worker) ([`loop.py`](../services/worker/src/slm_ocr_worker/loop.py)). The parse process comes next. Until it does, `slm-ocr-worker` hands the first job it takes back and stops, naming `WORKER_PARSER`, and `slm-ocr-parse-job` answers nothing.

## Two programs

| Command | What it is |
|---|---|
| `slm-ocr-worker` | The service. Its own process only does I/O, on one event loop. |
| `slm-ocr-parse-job` | The **parse process**: one **attempt** at one job, in a process started for it, so that the work on a document is bounded in time and a crash takes no other job with it. |

## Running it

The worker needs the job store and an engine. For local work those are Valkey and the [simulator](simulator.md), each started in a terminal of its own, then the worker in a third:

```sh
just valkey
just sim
just worker
```

`just worker` sets the pipeline's three required variables for the simulator, and `WORKER_MAX_RESULT_BYTES` to 2 MiB, which [fits the memory of that Valkey](job-store.md#unfinished-jobs-are-limited) with the limits `just serve-api` sets. A variable that is already set is kept.

## How a job moves through the worker

One event loop does the worker's own input and output: a task that reads the job stream, one task for each job in hand, and one each for the heartbeats, the engine's readiness and the tidying of the consumer group. The document is parsed outside it.

**At startup** the worker makes sure the job stream has its [consumer group](job-store.md#the-job-stream), looking before it creates, refuses to start if the [dead-letter stream's](job-store.md#giving-a-job-up) key holds something else, and [deletes idle consumers](job-store.md#idle-consumers), which it then does hourly. Its consumer name, `<hostname>-<pid>-<8 random hex digits>`, is new for every process.

**The engine's readiness.** The worker asks the engine `GET /health` once a second, each question limited to 1 s. While the answer is not a success it reads no entry, so jobs wait in the stream instead of failing on an engine that has not started, which is a **cold start**. It logs once when the engine becomes unready and then once a minute. An answer that waiting cannot mend (a 4xx other than 408 and 429, a redirect it does not follow) stops the worker with an error naming `SLM_OCR_ENGINE_URL`.

**Taking a job.** At most `WORKER_MAX_JOBS` jobs are in hand at once, and an entry is read only when a slot is free, so a worker never holds a job it is not working on. It first looks for an entry whose worker stopped [touching it](job-store.md#heartbeats-and-taking-back), and only then waits, for 1 s, for a new one. Then, for the entry:

1. An entry that names no job is dead-lettered as `malformed_entry`.
2. An entry delivered more than `WORKER_MAX_ATTEMPTS` times is dead-lettered without being run.
3. [`start_job.lua`](job-store.md#what-a-worker-does) marks the job `running`; a job that is gone or finished is only dropped.
4. The document is read. A job whose document has expired ends `failed`.
5. The attempt runs, the entry touched every `WORKER_HEARTBEAT`.
6. What follows depends on [how it ended](job-store.md#attempts).

## How it fails and recovers

| What happens | What the worker does |
|---|---|
| A worker dies holding a job | Another takes the entry back once it has gone `WORKER_CLAIM_IDLE` without a touch, and finishes it. The delivery counts as an attempt. |
| A touch finds the entry is another consumer's | It ends the attempt and finishes nothing |
| An attempt fails for no known fault of the document | It leaves the entry pending, to be taken back, or gives the job up at its last attempt |
| An attempt crashes, or is refused memory | It gives the job up at once |
| The engine is not ready after an attempt that answered `failed` or `partial`, or ran out of time | It hands the job back, not counted, and reads nothing until the engine is ready |
| The job store does not answer, or says it cannot now | It asks again, waiting from 0.1 s, doubling, to 5 s, for as long as it holds the entry. It never takes this for the job's failure. |
| Heartbeats were held up and the worker takes back its own entry | It starts no second attempt and sets the delivery count back by one |
| The server comes back empty | It makes the consumer group again and goes on |
| The job store refuses a step of one job | It gives that job up as `store_refused` |
| The job store's user lacks a permission (`NOPERM`, or `ACL failure in script`) | It stops, naming `WORKER_REDIS_URL`, and hands back what it holds |

The worker **stops with exit status 1** and a log line naming what to look at when the fault is not a job's: the engine refuses its readiness question (`SLM_OCR_ENGINE_URL`), the parse process cannot be started (`WORKER_PARSER`), the job store refuses what every job needs, a missing or wrong password and a missing permission among them (`WORKER_REDIS_URL`), or the dead-letter stream cannot be written to (its key). It hands back the jobs it holds, not counted, so none is used up by a broken deployment. A hand-back is itself a script (`XPENDING` and `XCLAIM`): a user who may not run it leaves the deliveries counted. [ADR 0010](adr/0010-how-the-worker-retries-and-gives-up.md) says why the worker retries and gives up as it does.

## Shutting down

On `SIGTERM` or `SIGINT` the worker starts no more reads. The read under way, at most 1 s long, is let return, and an entry it brings is handed back at once. The attempts running have `WORKER_SHUTDOWN_TIMEOUT`, 25 s by default, to finish; then they are ended and their entries [handed back](job-store.md#handing-a-job-back), so that another worker takes them at once and no attempt is counted. It exits with status 0. A second signal ends the wait at once.

Everything after that wait has one deadline, 3 s: the read under way, the hand-backs under way and those of the attempts it ends. The heartbeats stop first, so that a touch waiting on the job store holds up no hand-back. With the defaults the worker is gone within 28 s of the signal, inside Kubernetes' grace period of 30 s, however slow the job store is.

If the job store cannot be reached, or does not answer by the deadline, the entry stays pending, and is taken back after `WORKER_CLAIM_IDLE` and counted.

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
