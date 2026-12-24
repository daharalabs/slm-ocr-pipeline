# Worker

The **worker** is the Kubernetes **target**'s service that takes **jobs** from the [job store](job-store.md), runs the **pipeline** on each and finishes it. It is a Python package of its own, `slm-ocr-worker` in [`services/worker/`](../services/worker/), which depends on the pipeline (`slm-ocr`), the job store's client and the metrics library. Terms in **bold** are defined in [`GLOSSARY.md`](../GLOSSARY.md).

It is being built in milestone 8. What is in place: its [configuration](#configuration), its [logs](#logs), the job store's scripts and the module that runs them ([`store.py`](../services/worker/src/slm_ocr_worker/store.py)), and the [parse process](#the-parse-process) with the code that runs it ([`parsing.py`](../services/worker/src/slm_ocr_worker/parsing.py)). The loop that takes jobs comes next, so `slm-ocr-worker` checks its configuration and its parse process, and stops.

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
| `WORKER_JOB_TIMEOUT` | 1800 | The longest, in seconds, an [attempt](#its-bounds) may take |
| `WORKER_JOB_MEMORY` | 6442450944 (6 GiB) | The parse process's [address-space cap](#its-bounds), on Linux, set from [measurements](#what-a-parse-takes). It must be more than 805306368 (768 MiB), which the [check at startup](#the-check-at-startup) runs without. |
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

## The parse process

Each **attempt** runs in a process of its own, `WORKER_PARSER`, by default `slm-ocr-parse-job` ([`parse_job.py`](../services/worker/src/slm_ocr_worker/parse_job.py)), started for it and never reused. The worker reads the **document** from the job store and writes it to the process's standard input; the process parses it with the pipeline and writes one JSON object to standard output. No file is written, and the process is not given the job store's URL. It imports the pipeline and the standard library only.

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
