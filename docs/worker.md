# Worker

The **worker** is the Kubernetes **target**'s service that takes **jobs** from the [job store](job-store.md), runs the **pipeline** on each and finishes it. It is a Python package of its own, `slm-ocr-worker` in [`services/worker/`](https://github.com/daharalabs/slm-ocr-pipeline/tree/main/services/worker/), which depends on the pipeline (`slm-ocr`), the job store's client and the metrics library. Terms in **bold** are defined in [`GLOSSARY.md`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/GLOSSARY.md).

It was built in [milestone 8](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-08-worker.md). It has its [configuration](#configuration), its [logs](#logs), the job store's scripts and the module that runs them ([`store.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/store.py)), [the loop](#how-a-job-moves-through-the-worker) ([`loop.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/loop.py)), the [parse process](#the-parse-process) with the code that runs it ([`parsing.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/parsing.py)), and its [health endpoints](#health-and-readiness) and [metrics](#metrics) ([`http.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/http.py), [`metrics.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/metrics.py)). [Tests with real worker processes](#what-the-exit-evidence-shows) show a killed worker's job finishing on another and a poisoned job dead-lettered.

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

It then answers on `127.0.0.1:8081`, as in `curl http://127.0.0.1:8081/readyz` ([health and readiness](#health-and-readiness)).

The worker's parse process loads the layout model, so `just fetch-models` comes first. `just worker` sets the pipeline's three required variables for the simulator, and `WORKER_MAX_RESULT_BYTES` to 2 MiB, which [fits the memory of that Valkey](job-store.md#unfinished-jobs-are-limited) with the limits `just serve-api` sets. A variable that is already set is kept.

**With the API.** `just serve-api` in another terminal takes documents and queues their jobs for the worker, which shares its job store: [running the contract suite against the two](contract.md#the-api-and-the-worker) is the way to see a document go through both. The API and the worker are [given the same](job-store.md#what-the-api-and-the-worker-are-given-alike) server, key prefix and job TTL, and `SLM_OCR_MAX_PAGES` is the worker's side of the API's `API_PAGE_LIMIT`.

## How a job moves through the worker

One event loop does the worker's own input and output: a coroutine that reads the job stream, one for each job in hand, and one each for the heartbeats, the engine's readiness and the tidying of the consumer group. The document is parsed outside it.

**At startup** the worker first [listens](#health-and-readiness) on `WORKER_LISTEN_ADDR`, then [checks its parse process](#the-check-at-startup), so that it takes no job it could not parse. It then makes sure the job stream has its [consumer group](job-store.md#the-job-stream), looking before it creates, refuses to start if the [dead-letter stream's](job-store.md#giving-a-job-up) key holds something else, and [deletes idle consumers](job-store.md#idle-consumers), which it then does hourly. Its consumer name, `<hostname>-<pid>-<8 random hex digits>`, is new for every process.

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
| The job store's user lacks a permission (`NOPERM`, or `ACL failure in script`) | It stops, naming `WORKER_REDIS_URL`, and hands back what it holds. `PING`, which only [readiness](#health-and-readiness) needs, makes it unready instead. |

The worker **stops with exit status 1** and a log line naming what to look at when the fault is not a job's: it cannot listen (`WORKER_LISTEN_ADDR`), the engine refuses its readiness question (`SLM_OCR_ENGINE_URL`), the parse process does not pass its check at startup or cannot be started (`WORKER_PARSER`, `WORKER_JOB_MEMORY`), the job store refuses what every job needs, a missing or wrong password and a missing permission among them (`WORKER_REDIS_URL`), or the dead-letter stream cannot be written to (its key). It hands back the jobs it holds, not counted, so none is used up by a broken deployment. A hand-back is itself a script (`XPENDING` and `XCLAIM`): a user who may not run it leaves the deliveries counted. [ADR 0010](adr/0010-how-the-worker-retries-and-gives-up.md) says why the worker retries and gives up as it does.

## Shutting down

On `SIGTERM` or `SIGINT` the worker starts no more reads. The read under way, at most 1 s long, is let return, and an entry it brings is handed back at once. The attempts running have `WORKER_SHUTDOWN_TIMEOUT`, 25 s by default, to finish; then they are ended and their entries [handed back](job-store.md#handing-a-job-back), so that another worker takes them at once and no attempt is counted. Ending an attempt kills its parse process's group and waits for the process, which leaves most of the time below for the hand-back. It exits with status 0. A second signal ends the wait at once.

Everything after that wait has one deadline, 3 s: the read under way, the hand-backs under way and those of the attempts it ends. The heartbeats stop first, so that a touch waiting on the job store holds up no hand-back. With the defaults the worker is gone within 28 s of the signal, inside Kubernetes' grace period of 30 s, however slow the job store is.

If the job store cannot be reached, or does not answer by the deadline, the entry stays pending, and is taken back after `WORKER_CLAIM_IDLE` and counted.

The [listener](#health-and-readiness) goes on answering all this time, and is closed last.

## Health and readiness

The worker listens on `WORKER_LISTEN_ADDR` from before it reads its first job until its attempts have ended. It takes one `GET` on a connection and closes it. An address it cannot listen on stops it, with exit status 1 and a log line that names `WORKER_LISTEN_ADDR`. Workers on one host need an address each; port 0 takes a free one, which the line that says the worker starts names as `listening`.

The default, `127.0.0.1:8081`, answers this host only. There is no authentication, so give it another address only where whoever can reach it may see the [metrics](#metrics).

| Request | What it says | Answers |
|---|---|---|
| `GET /healthz` | Liveness: the event loop answers. It looks at neither the job store nor the engine, so that an outage of either restarts no worker. | 200 |
| `GET /readyz` | Readiness: the engine's last answer to the [readiness question](#how-a-job-moves-through-the-worker) was a success, and the job store answers `PING` within 1 s, asked at each request. | 200, or 503 saying that the engine is not ready, or that the job store does not answer or refused `PING` |
| `GET /metrics` | The [metrics](#metrics), in the Prometheus text format | 200 |

`/readyz` does not wait for a slot: the engine is asked once a second whatever the attempts are doing, so a worker that is busy turns unready within about 2 s of its engine stopping, and at once when its job store does. `PING` goes over a connection of its own, and the job store's user has to be allowed it, or the worker is never ready: it takes and finishes jobs all the same, `/readyz` says `refused`, and the log names `WORKER_REDIS_URL` once, then once a minute while probes go on.

| A request that | Is |
|---|---|
| Names another path | answered 404 |
| Uses another method, `HEAD` among them, on a path above | answered 405 |
| Has a request line over 8 KiB | answered 414 |
| Has a header line over 8 KiB, or a request line and headers over 16 KiB together | answered 431 |
| Is not an HTTP request line | answered 400 |
| Does not arrive within 1 s | closed without an answer |

An answer to `HEAD` has no body. An answer a client does not take within 1 s is dropped with its connection.

No more than 32 connections are open at once, so that no number of clients takes the file descriptors the job store and the parse processes need. For a newer one, the oldest connection whose request has not arrived is closed, or the oldest of all when each has sent its request; the log says so at most once a minute. A connection the system will not let the worker accept, for want of descriptors or memory, is likewise logged at most once a minute, and accepting is tried again a second later.

## Metrics

All are named `slm_ocr_worker_…`, and only the worker's own are exported. They start at zero with each process. No label takes its value from a job or a document: every series is there from the start.

| Metric | Type | Labels | What it says |
|---|---|---|---|
| `slm_ocr_worker_attempts_ended_total` | counter | `ending` | Entries of the job stream the worker took in hand and let go of, by [how it let go of them](#how-an-attempt-ends) |
| `slm_ocr_worker_attempt_seconds` | histogram | `ending` | Seconds from the worker taking an entry in hand to letting go of it: the steps on the job store, the parse process's start and the parse |
| `slm_ocr_worker_stage_seconds` | histogram | `stage` | Seconds a parse spent in each stage of the pipeline: `open`, `triage`, `rasterise`, `layout`, `crop`, `recognise` and `assemble`, as its [parse report](pipeline.md#the-parse-report) says. A stage is summed over pages and requests, which run side by side, so the stages can add up to more than the parse took. |
| `slm_ocr_worker_attempts_running` | gauge | | Entries the worker has in hand now, at most `WORKER_MAX_JOBS` |
| `slm_ocr_worker_entries_taken_back_total` | counter | | Entries [taken back](job-store.md#heartbeats-and-taking-back) from a worker that stopped touching them or that handed them back |
| `slm_ocr_worker_pages_total` | counter | | Pages of the documents parsed |
| `slm_ocr_worker_recognition_requests_total` | counter | | Regions, or whole pages, sent to the recogniser |
| `slm_ocr_worker_recognition_retries_total` | counter | | Recognition requests sent again |
| `slm_ocr_worker_heartbeats_entry_gone_total` | counter | | Heartbeats that found the entry another consumer's, or gone |
| `slm_ocr_worker_engine_ready` | gauge | | 1 if the engine's last answer to the readiness question was a success, else 0 |

The stage times and the counts of pages, requests and retries come from the parse report, one observation for each attempt that has one: an attempt whose parse answered `succeeded`, `partial` or `failed`, whatever became of the job, so a job parsed twice counts twice. A parse that did not answer, or whose result was too large to send, has no report.

### How an attempt ends

The `ending` label is one of:

| `ending` | The worker |
|---|---|
| `succeeded`, `partial`, `failed` | Finished the job so |
| `dead_lettered` | Gave the job up and added it to the dead-letter stream |
| `handed_back` | Handed the entry back, not counted: it is stopping, or the engine is not ready |
| `left_pending` | Left the entry to be taken back and counted: the attempt failed for no known fault of the document, or the job store could not be told |
| `lost` | Found the entry another consumer's |
| `gone` | Found nothing left to do: the job's record had expired, or the job had finished already |

An entry is counted once, however many steps it takes to let go of it. When the worker takes on again an entry whose hand-back it is still trying to make, that hand-back is given up and counts as nothing: the entry is counted when the worker lets go of it, and timed from when it first took it.

On the Kubernetes target, [Prometheus scrapes them](kubernetes.md#scraping) and [the dashboards](kubernetes.md#dashboards) show them. A kubelet's probes and a scraper come to the pod's IP, so [a pod](#in-a-pod) needs `WORKER_LISTEN_ADDR=0.0.0.0:8081`. Autoscaling does not read these: with no worker running there is nothing to scrape, so it reads the job store.

## In a pod

The [Kubernetes target](kubernetes.md#the-workloads) runs one worker per pod with `WORKER_LISTEN_ADDR=0.0.0.0:8081`, on a node without a GPU, with a memory limit of 3 GiB for its one job slot. Its `/healthz` answers as soon as it listens, which is before the [check at startup](#the-check-at-startup), so its startup probe passes at once; `/readyz` holds the pod back until the check has passed and the engine answers. Its grace period is 40 s, above the 28 s the [shutdown](#shutting-down) takes at most, so that no hand-back is cut short by SIGKILL. On a cluster whose kubelets run with [`singleProcessOOMKill: true`](kubernetes.md#out-of-memory), a parse that takes the pod past its limit is killed alone: the attempt ends by SIGKILL and is counted, and the worker goes on.

## What the exit evidence shows

[`test_exit_evidence.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/tests/test_exit_evidence.py) runs `slm-ocr-worker` processes, two at a time, with their parse processes, against Valkey and the [simulator](simulator.md), with jobs written [as the API writes them](job-store.md#submitting-a-job).

| Test | What happens | What it shows |
|---|---|---|
| A killed worker | A worker is killed with SIGKILL while its parse process has requests at the engine, which is slowed so that a job takes several seconds | The other worker takes the job back and it ends `succeeded`, within `WORKER_CLAIM_IDLE` plus twice the job's own time plus 10 s of the kill. The delivery counts 2, `started_at` stays the first worker's, the result is valid, and nothing is left in the stream. On Linux the killed worker's parse process ends with it. A job run before the kill, which outlasts `WORKER_CLAIM_IDLE`, is not taken from its live worker. |
| A poisoned job | Three marked jobs come first in the stream: one whose parse process crashes, one whose parse process never ends and one whose parse process kills its worker. Three ordinary jobs follow. A worker that ends is replaced, as Kubernetes would. | The crash is dead-lettered as `crashed` after one attempt; the one that never ends as `attempts_exhausted` after three; the one that kills its worker as `attempts_exhausted` at its fourth delivery, after three workers. Every ordinary job ends `succeeded` before either of the last two is given up on. |
| A stopped worker | A worker with a job under way is sent SIGTERM, and the job outlasts `WORKER_SHUTDOWN_TIMEOUT` | The job is handed back and the other worker takes it at once, within a third of `WORKER_CLAIM_IDLE` of the signal. It ends `succeeded` with a delivery count of 1: no attempt was counted against it. The stopped worker exits 0. |

No real document that harms a parser is used: the faults come from a test program given as `WORKER_PARSER`, [`faulty_parse_job.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/tests/faulty_parse_job.py), which fails as a marked document says and is `slm-ocr-parse-job` for any other.

To run them, which needs Docker and the layout model's weights (`just fetch-models`):

```sh
uv run --locked pytest services/worker/tests/test_exit_evidence.py --no-cov
```

Each test prints what it measured. The poisoned job's time limit and `WORKER_CLAIM_IDLE` are set from the time an ordinary job takes on the machine, with a floor of 20 s, so the three tests take some minutes. Without Docker or the weights they are skipped, and `SLM_OCR_REQUIRE_VALKEY=1`, `SLM_OCR_REQUIRE_SIMULATOR=1` and `SLM_OCR_REQUIRE_LAYOUT_MODEL=1`, as CI's `worker` job sets them, make that a failure.

## Configuration

Environment variables only. The worker's own are `WORKER_*`; the pipeline's are the `SLM_OCR_*` variables of [`slm-ocr parse`](pipeline.md#configuration), read by the same code, so that a variable means one thing wherever it is read. Every value is checked at startup, and a value that cannot be used stops the worker, with exit status 2 and a log line that names the variable.

For the `WORKER_*` variables, an empty value is an error, not the default, and times are whole seconds of at least 1. Sizes are whole numbers of bytes.

| Variable | Default | What it sets |
|---|---|---|
| `WORKER_REDIS_URL` | `redis://127.0.0.1:16379` | The job store's server: `redis://` or `valkey://`, or a Unix socket as `unix://` or `redis+unix://` with `db`, `user` and `pass`. A password in the URL is used, a socket's path may be percent-encoded, and the URL is never logged. TLS is not built in, so `rediss://` is refused. |
| `WORKER_KEY_PREFIX` | `slm-ocr` | The start of every [key](job-store.md#keys). Set it as `API_KEY_PREFIX`. |
| `WORKER_JOB_TTL` | 86400 | How long, in seconds, a finished job's keys last. Set it as `API_JOB_TTL`. |
| `WORKER_MAX_JOBS` | 1 | The most attempts at once, from 1 to 10,000. The pool holds 3 connections more, one of them for blocking reads, and [readiness](#health-and-readiness) has one of its own. |
| `WORKER_JOB_TIMEOUT` | 1800 | The longest, in seconds, an [attempt](#its-bounds) may take |
| `WORKER_JOB_MEMORY` | 6442450944 (6 GiB) | The parse process's [address-space cap](#its-bounds), on Linux, set from [measurements](#what-a-parse-takes). It must be more than 805306368 (768 MiB), which the [check at startup](#the-check-at-startup) runs without. |
| `WORKER_MAX_RESULT_BYTES` | 16777216 (16 MiB) | The largest result a job may have. A bound chosen, not measured, and chosen [together with the API's limit on unfinished jobs and the server's `maxmemory`](job-store.md#unfinished-jobs-are-limited). |
| `WORKER_MAX_ATTEMPTS` | 3 | The [attempts](job-store.md#attempts) a job has |
| `WORKER_HEARTBEAT` | 10 | How often, in seconds, the worker [touches](job-store.md#heartbeats-and-taking-back) an entry it holds |
| `WORKER_CLAIM_IDLE` | 60 | How long, in seconds, an entry goes untouched before another worker takes it; at least three heartbeats |
| `WORKER_DEAD_LETTER_MAXLEN` | 10000 | About the most entries the [dead-letter stream](job-store.md#giving-a-job-up) keeps |
| `WORKER_SHUTDOWN_TIMEOUT` | 25 | The longest, in seconds, the attempts running may take to finish once the worker is told to stop |
| `WORKER_LISTEN_ADDR` | `127.0.0.1:8081` | Where [health](#health-and-readiness) and [metrics](#metrics) are served, as `host:port` |
| `WORKER_PARSER` | `slm-ocr-parse-job` | The parse process's program: a path, or a name found on `PATH` |

Of the pipeline's variables, `SLM_OCR_ENGINE_URL`, `SLM_OCR_MODEL` and `SLM_OCR_PROFILE` are required, and `SLM_OCR_MAX_PAGES` is to be set as the API's `API_PAGE_LIMIT`. `SLM_OCR_REPORT` and `SLM_OCR_WAIT_READY` do not apply and are not read: the parse report is always logged, and the worker always waits for the engine.

## Logs

JSON lines on standard output with `timestamp`, `level`, `message`, `target` and the event's own fields, as the [API](api.md) writes them. Every line about a job holds its `job_id`. No line the worker writes itself holds a document's content or the job store's URL.

## The parse process

Each **attempt** runs in a process of its own, `WORKER_PARSER`, by default `slm-ocr-parse-job` ([`parse_job.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/src/slm_ocr_worker/parse_job.py)), started for it and never reused. The worker reads the **document** from the job store and writes it to the process's standard input; the process parses it with the pipeline and writes one JSON object to standard output. No file is written, and the process is not given the job store's URL. It imports the pipeline and the standard library only.

| It answers | When |
|---|---|
| `{"outcome": "succeeded"` or `"partial", "report": …, "result": …}` | The document was parsed. The job's result is the bytes of `result`, as they were written. |
| `{"outcome": "failed", "code": …, "message": …, "report": …}` | The pipeline refused the document, or every element failed |
| `{"outcome": "result_too_large"}` | The result is over `WORKER_MAX_RESULT_BYTES`, so it is not sent |
| `{"outcome": "memory_limit"}` | An allocation was refused under the address-space cap |

The report is the pipeline's [parse report](pipeline.md#the-parse-report), which holds no text of the document. The worker reads no more than the result cap and 64 KiB, so a long report is cut: it goes without the pages' triage and with its first 20 failures, and every message is cut.

Its command line is the worker's: `--job-id`, `--worker-pid`, `--cpu-seconds`, `--address-space` and `--max-result-bytes`, or `--check-config` in place of the job. By hand, with the pipeline's `SLM_OCR_*` variables set, `uv run --locked slm-ocr-parse-job < document.pdf` parses one document under the default caps.

### Its bounds

| Bound | How |
|---|---|
| Time | The worker kills the process's group `WORKER_JOB_TIMEOUT` seconds after it started. The [check at startup](#the-check-at-startup) has a shorter limit. |
| CPU time | The process caps itself at the time limit times the CPUs it may use, a backstop that only binds once its worker is gone. The soft limit is a second below the hard one, so that the cap ends it with SIGXCPU and not with SIGKILL. |
| Memory | On Linux the process caps its address space at `WORKER_JOB_MEMORY`, after it has imported the pipeline and before it loads the model or reads the document. Elsewhere it is not capped. |
| Core dumps | None: it caps the size of a core file at 0 and, on Linux, makes itself undumpable, so that a crash leaves no copy of the document. |
| Out of memory | On Linux it raises its own `oom_score_adj` to 1000 before it reads, so that when memory runs out, as at a container's memory limit, the kernel kills it and not its worker ([out of memory](kubernetes.md#out-of-memory)). |
| Its worker's end | On Linux it asks the kernel to kill it when its worker ends (`PR_SET_PDEATHSIG`), and exits if the worker has gone already. A program given as `WORKER_PARSER` that wraps the parse process has to `exec` it for this to hold. |
| Signals to the worker | It runs in a process group of its own, so that a signal to the worker's group does not end an attempt before the worker has decided what to do with it. |
| Its environment | The worker's, less every `WORKER_*` variable, so it never sees `WORKER_REDIS_URL`. The worker sets `MALLOC_ARENA_MAX=2` in it unless it is set, which keeps glibc from reserving an allocation arena of 64 MiB of address space for each of many threads. |
| What it writes | Its standard output carries the answer alone: the process keeps a copy of it for that and points descriptor 1 at standard error, so that what a library prints, natively or not, is logged and does not spoil the answer. The worker reads at most `WORKER_MAX_RESULT_BYTES` and 64 KiB of it. |

One refusal cannot be told apart: an allocation refused inside libjpeg reaches Python as a broken image, so a JPEG that needs more than the cap is answered `failed` with `unreadable_document`. The job fails after that attempt all the same, but leaves no dead-letter entry. A progressive CMYK JPEG of 9,459 × 9,459 did so in the container of [What a parse takes](#what-a-parse-takes), on 2026-12-24 with the versions there: with 12 CPUs, three times out of three under each `WORKER_JOB_MEMORY` tried from 1,600 to 2,112 MiB, and it parsed every time from 2,240 MiB; with 4 CPUs (`taskset -c 0-3`) it did so at 1,600 MiB and parsed from 1,920 MiB ([how that was measured](https://github.com/daharalabs/slm-ocr-pipeline/pull/120)).

Inside, the pipeline's own bounds apply: the [limits on an image](pipeline.md#the-limits-on-an-image), the page images it holds and the requests it has in flight.

`WORKER_MAX_RESULT_BYTES` is a bound chosen, not measured. Against the simulator, which echoes each image it is sent, a page with text makes about 400 KB of result, which says nothing of what a long real document needs; results from real engines come with milestone 10. It is chosen [together with the API's limit on unfinished jobs and the server's `maxmemory`](job-store.md#unfinished-jobs-are-limited).

What it writes to standard error is logged by the worker line by line, each cut at 4 KiB, with the `target` `parse_job.stderr` and the job's `job_id`. A native library may write there whatever it likes; the parse process's own part is small: an error it does not expect is reported by its type and the module that raised it, without its message or a traceback, which could hold what the document holds.

### How an ending is judged

`Parser.parse` answers in the kinds the loop acts on; [what follows each](job-store.md#attempts) is the job store's.

| The parse process | Kind |
|---|---|
| Answers `succeeded` or `partial` | `Parsed` |
| Answers `failed` | `ParseFailed` |
| Answers `result_too_large`, or writes more than the worker reads | `ResultTooLarge` |
| Is ended by SIGSEGV, SIGBUS, SIGABRT, SIGFPE, SIGILL or SIGTRAP, a crash | `DocumentFault`, `crashed` |
| Answers `memory_limit` | `DocumentFault`, `memory_limit` |
| Does not end within the time limit, or is ended by SIGXCPU, its cap on CPU time | `TimedOut` |
| Is ended by any other signal, exits without an answer, or writes something else | `Unanswered` |
| Cannot be started | `NotStarted`, the worker's own fault |

Cancelling an attempt kills the process's group and waits for the process before the cancellation is passed on.

### The check at startup

Before it takes a job, the worker runs `WORKER_PARSER --check-config` under the caps of an attempt, with two differences: its address space is `WORKER_JOB_MEMORY` less 768 MiB, and it has 120 s at most, less if `WORKER_JOB_TIMEOUT` is shorter. The process builds the pipeline, its layout model and recogniser profile included, and runs the layout model once on a blank page made in memory; no document is read and no engine asked. A check that fails stops the worker with a message that names `WORKER_PARSER`, and `WORKER_JOB_MEMORY` when an allocation was refused or the check did not answer in time, so that a cap too low stops the deployment before any job is taken.

**The margin.** A parse of two or more pages runs the layout model again, which takes more address space than the check's one run. With the cap out of the way, the check's peak was 1,692 MiB and that of a parse of `two-page-text.pdf` 2,255 to 2,263 MiB. On CI's runner, x86_64 with 4 CPUs, they were 1,213 and 1,807 MiB ([run](https://github.com/daharalabs/slm-ocr-pipeline/actions/runs/51641156521)), and `parse-limits` fails if their difference passes the margin. Under the cap of an attempt the check would pass where that parse was then given up on as `memory_limit`. With the margin, the check passed every time from a `WORKER_JOB_MEMORY` of 2,464 MiB with 12 CPUs and 2,176 MiB with 4, and the parse succeeded every time there. The check does not stand for the largest documents: a cap it accepts can still be too low for one of them, which is then given up on as `memory_limit`.

**The time limit.** Under some caps too low for it, ONNX Runtime is refused a thread while it loads the model and never returns. With 12 CPUs, a `WORKER_JOB_MEMORY` of 1,584 to 1,656 MiB did this.

The figures not from the runner were measured on 2026-12-24 in the container of [What a parse takes](#what-a-parse-takes) ([how](https://github.com/daharalabs/slm-ocr-pipeline/pull/120)).

### What a parse takes

`just parse-limits` parses the worst documents under the default time limit, memory cap and result cap, against the simulator, and prints what each took; CI runs it as the `parse-limits` job. The documents are the images at the pixel limit that are the [checker](api.md#document-checks)'s worst cases, and a PDF of 500 blank pages, which tests the page count and layout detection, not recognition or a result's size.

Measured on 2026-12-24 with `just parse-limits`, with onnxruntime 1.32.0, Pillow 13.0.0, pypdfium2 5.16.0 and NumPy 2.5.5, on two machines:

- **CI's runner:** GitHub's `ubuntu-24.04`, Linux x86_64, 4 CPUs, Python 3.12.3 ([run](https://github.com/daharalabs/slm-ocr-pipeline/actions/runs/51591222586)).
- **A container on a Mac:** `python:3.12-slim`, Linux aarch64, Docker 29.9.3 on an Apple M6, 12 CPUs, Python 3.12.16.

| Document | Runner: time | Runner: peak address space (`VmPeak`) | Runner: peak resident (`VmHWM`) | Container: time | Container: `VmPeak` | Container: `VmHWM` |
|---|---|---|---|---|---|---|
| 16-bit RGBA PNG, 9,459 × 9,459 | 6.2 s | 2,040 MiB | 1,701 MiB | 2.5 s | 2,513 MiB | 1,636 MiB |
| 16-bit RGBA PNG, 11,184,810 × 8 | 6.4 s | 2,058 MiB | 1,719 MiB | 2.3 s | 2,545 MiB | 1,669 MiB |
| 16-bit RGBA PNG, 8 × 11,184,810 | 7.9 s | 2,389 MiB | 2,050 MiB | 2.7 s | 2,854 MiB | 1,978 MiB |
| Progressive CMYK JPEG, 9,459 × 9,459 | 7.1 s | 1,713 MiB | 1,375 MiB | 2.5 s | 2,173 MiB | 1,298 MiB |
| PDF of 500 blank pages | 462 s | 3,058 MiB | 1,861 MiB | 241 s | 3,600 MiB | 1,851 MiB |

**Address space, not memory, sets the cap.** It grows with the CPUs, as threads bring stacks and glibc's allocation arenas with them, and is well above what is resident. In the container, with glibc's default arenas the 500 pages took 5,189 MiB of address space, and 3,593 MiB with `MALLOC_ARENA_MAX=2`, which the worker therefore sets ([how that was measured](https://github.com/daharalabs/slm-ocr-pipeline/pull/120)). `WORKER_JOB_MEMORY`'s default of 6 GiB leaves about 1.7 times the largest figure with that setting, and would hold the default arenas there too. A host with many more CPUs, or documents with pages larger than these, may need more: a job given up on as `memory_limit` is the sign.

The start-up of a parse process, from spawn to exit, 20 times each after one to warm the caches:

| Process | Runner: median | Runner: p90 | Container: median | Container: p90 |
|---|---|---|---|---|
| `python -c pass` | 10 ms | 13 ms | 5 ms | 6 ms |
| `import slm_ocr.pipeline.parsing` | 387 ms | 390 ms | 178 ms | 192 ms |
| `slm-ocr-parse-job --check-config`: the caps, the imports, the pipeline and its model, one layout run | 2,389 ms | 2,892 ms | 1,002 ms | 1,467 ms |
