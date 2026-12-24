# Milestone 8: Worker — task breakdown

| | |
|---|---|
| Version | v0 — 2026-12-24 (draft for the owner's sign-off) |
| Goal | No **job** is ever lost: a Python service that takes jobs from the job stream through its consumer group, runs the **pipeline** on each, finishes it through the **job store**'s scripts, takes back the jobs of workers that died, gives up on a job that keeps failing by moving it to the dead-letter stream, keeps one job's failure from touching another, and shuts down without dropping work |
| Exit evidence | A CI test, against a real Valkey, that kills a worker mid-job and shows the job completing on another worker; a CI test, against a real Valkey, in which a poisoned job reaches the dead-letter stream while the other jobs complete; the **contract suite** passing in CI against the API with the worker in place of the **stand-in worker**; the milestone's release tagged, as the next minor version in the order milestones close (owner question 9 of milestone 7) |
| Real GPU | None. The **engine** is the **simulator** (D15). |

Milestone 8 is the second milestone of track A (7 → 8 → 9 → 12), which runs beside track B (4 → 5 → 6 → 10 → 11) as `plans/02-milestones.md` records. Nothing here depends on track B. The worker runs the pipeline of milestone 3 as it is, and writes the layout of milestone 7's [`docs/job-store.md`](../docs/job-store.md), which this milestone extends.

Tasks run in the order of the table, with these exceptions. 8.1 comes first: it adds the package, its configuration and logs, the job store's scripts and the interface between the loop and the parse process. 8.2 and 8.3 each need 8.1 and may run side by side: 8.2 is tested with a parser of its own tests, 8.3 with no job store. 8.4 needs 8.2, and may run beside 8.3. 8.5, the exit evidence, needs 8.2 and 8.3. 8.6 needs 8.2 and 8.3, and may run beside 8.4 and 8.5. 8.7 closes the milestone. Each task is one GitHub issue and one pull request. Decision IDs (D7, …) refer to `plans/01-decisions.md`, defect IDs (R1, …) to `plans/00-reference-analysis.md`, section 5, row IDs (V6, …) to `docs/deviations.md`, C16–C30 to the [milestone 3 breakdown](milestone-03-pipeline.md) and C31–C47 to the [milestone 7 breakdown](milestone-07-rust-api.md).

| Task | Issue | Runs beside | Status |
|---|---|---|---|
| 8.0 Write the milestone 8 task breakdown | #105 | — | Open |
| 8.1 The worker package, its configuration and the job store's scripts | #106 | — | Open |
| 8.2 Taking, holding and finishing jobs | #107 | 8.3 | Open |
| 8.3 The parse process and its bounds | #108 | 8.2, 8.4 | Open |
| 8.4 Health and metrics | #109 | 8.3, 8.6 | Open |
| 8.5 The exit evidence: a killed worker and a poisoned job | #110 | 8.6 | Open |
| 8.6 The worker in place of the stand-in in the contract suite's CI | #111 | 8.4, 8.5 | Open |
| 8.7 Close the milestone | #112 | — | Open |

GitHub issues are the live record of status; this table is a convenience and may lag.

## Where each piece lives

- `services/worker/` (`slm-ocr-worker`, package `slm_ocr_worker`): the worker, a member of the uv workspace beside `core/`, `contract-suite/` and `targets/modal/` (C71). One module per concern: `config` (the `WORKER_*` variables, and the pipeline's `SLM_OCR_*` ones read through the command's code), `logs`, `store` (the job store: the connection pool, the scripts, documents behind a storage interface), `loop` (taking, holding and finishing jobs), `parsing` (running the parse process and judging how it ended), `parse_job` (the parse process itself), `http` (health and metrics), `metrics`.
- `services/worker/src/slm_ocr_worker/lua/`: the job store's scripts, moved from `services/api/lua/` so that the program that runs them ships them (C78). The API's tests and the stand-in worker read them from there.
- `docs/worker.md`: what the worker is, how to run it, its configuration, how it fails and recovers. `docs/job-store.md`: the new scripts, the heartbeat and reclaim rules, the dead-letter stream's entries and the memory a result takes.
- `docs/adr/0010-how-the-worker-retries-and-gives-up.md` (C88).
- `.github/workflows/ci.yml`: the worker's tests in the Python job; the `contract-api` job runs the worker (C87).
- No change to the contract, the result schema, the API's code or how the pipeline parses a document.

## Choices this breakdown assumes

The IDs are C71–C90, the next free block of 20 (question 12 of the [milestone 4 breakdown](milestone-04-inference-on-modal.md), answered as recommended: C31–C50 for milestone 7, C51–C70 for milestone 4, and the next block for whichever breakdown comes next). C71–C89 are used; C90 is spare. None changes the text of a settled decision; the questions for the owner follow the table. **ADR** marks a choice that is hard to reverse, surprising and a real trade-off, whose record goes in the named task's pull request.

| ID | Choice | Used by |
|---|---|---|
| C71 | The worker is a Python package of its own (D11), `slm-ocr-worker` in `services/worker/`, a uv workspace member that depends on `slm-ocr` (the workspace's), `redis` (redis-py, MIT, 8.2.1 in `uv.lock` today, already the stand-in's dependency) and `prometheus-client` (C84). It talks to the job store through redis-py's asyncio client, so no call blocks the event loop (R10). It is not a module of `core/`: the pipeline stays a library with no job store in it, and the worker's dependencies stay out of the command and the Modal target. Two console scripts: `slm-ocr-worker`, the service, and `slm-ocr-parse-job`, the parse process (C72). The package takes the release's version, as `core/` and `services/api/` do. | 8.1 |
| C72 | **A process per attempt.** The worker's own process does only I/O on one event loop: the job store, the engine's readiness, the HTTP listener. Each attempt at a job runs in a **parse process** of its own, `WORKER_PARSER` (by default `slm-ocr-parse-job`, found on `PATH`, as the API's `API_CHECKER` is), started fresh and never reused. The worker reads the document from the job store and writes it to the process's standard input; the process builds a `Pipeline`, parses, and writes one JSON object to standard output, the outcome with the result or the error, and the parse report. No file is written (R9), and the process is not given the job store's URL, which may hold a password. At most `WORKER_MAX_JOBS` attempts run at once (default 1), each in its own process; an entry is read from the stream only when a slot is free, one at a time, so a worker never holds a job it is not working on. The reference instead batches up to four jobs into one call of the GLM-OCR SDK in a thread of its worker, where one exception fails the whole batch (R2) and nothing bounds a document's work. A process can always be killed, so the work on a document is **bounded in time** whatever the document does; one that crashes takes no other job with it; and its memory is returned when it exits. It mirrors C36. The cost is a start-up per attempt: importing the pipeline and loading the layout model took 0.38 s at the median on this Mac ("The parse process's start-up" below), against parses that take seconds to minutes on a real engine. A pool of warm parse processes is the later option if it matters (owner question 3). | 8.1, 8.3 |
| C73 | **What bounds an attempt.** The worker kills the parse process's group when `WORKER_JOB_TIMEOUT` passes (default 1,800 s, from the moment the process starts). The time limit has nothing to do with taking back a dead worker's job (C75), so it can be generous; milestone 10 revisits it with real engines. Before it reads, the parse process caps itself, as the checker does (C36): core files at size 0 and, on Linux, the process undumpable, so that a crash leaves no copy of the document; its CPU time at the time limit times the CPUs it may use, a backstop that only binds when its worker is gone, because layout detection runs on several threads; on Linux its address space at `WORKER_JOB_MEMORY` (default 4 GiB, which 8.3 measures against the worst cases below and may change from the measurement, stopping to ask if ONNX Runtime cannot run under such a cap); and, on Linux, `PR_SET_PDEATHSIG` with SIGKILL, so that it ends with its worker. It runs in a process group of its own, so that a signal to the worker's group does not end it before the worker has decided what to do (C82). The worker reads at most `WORKER_MAX_RESULT_BYTES` plus 64 KiB of its standard output, and relays its standard error as log lines (C85). Inside, the pipeline's own bounds apply (C24, C29). | 8.3 |
| C74 | **How an attempt ends, and what follows.** (a) The process answers with an outcome: `succeeded` or `partial` is finished with its result, and `failed` (a document the pipeline refuses, or one whose every element failed) is finished as `failed` with the pipeline's code and message. That is final: the pipeline already sends each recognition request up to four times. (b) A result over `WORKER_MAX_RESULT_BYTES` (C79) is finished as `failed`, final. (c) **The document's fault** — the time limit passes, the process is ended by SIGXCPU or by a crash (SIGSEGV, SIGBUS, SIGABRT, SIGFPE, SIGILL, SIGTRAP, C36's list), or it answers that an allocation was refused under its cap — is given up on at once: the job is `failed` and goes to the dead-letter stream with the reason (owner question 1). Running it again would cost another time limit for the same end. (d) **Not known to be the document's fault** — the process is ended by another signal, as by an out-of-memory killer, exits without an answer or answers something that is not one, or its worker died (seen by another worker as a delivery taken back) — counts as an attempt: the entry stays pending and is taken back after `WORKER_CLAIM_IDLE` (C75), and once `WORKER_MAX_ATTEMPTS` attempts have been made the job is given up on (C76). (e) **The worker's own fault** — the parse process cannot be started — does not count against the job: the worker hands the entry back (C77) and stops with an error, so that a broken installation does not use up every job's attempts. A job store that cannot be reached is not a job's failure either: the worker retries finishing with a bounded backoff while it still holds the entry, and if the entry is taken back meanwhile, that delivery counts as in (d). | 8.2, 8.3 |
| C75 | **Taking back a dead worker's job: heartbeats, not a long idle time.** While an attempt runs, the worker touches its entry every `WORKER_HEARTBEAT` seconds (default 10) with a script, `touch_job.lua`, that checks the entry is still pending for this worker and claims it again for the same worker with `JUSTID`, which sets its idle time to zero and leaves its delivery count as it is ("The stream check" below). Before it reads a new entry, a worker with a free slot runs `XAUTOCLAIM` for one entry idle longer than `WORKER_CLAIM_IDLE` (default 60 s, at least three heartbeats, checked at startup), which moves it to that worker and counts a delivery. So a dead worker's job is taken back about a minute after its last heartbeat, however long the job, and a slow job whose worker is alive is never taken from it. A touch that finds the entry is no longer this worker's ends the attempt: the process is killed and nothing is finished. The alternative, no heartbeats and an idle time longer than the time limit, would leave a dead worker's job for half an hour and tie the time limit to the reclaim. Taking back an entry whose job is `running` leaves it `running` with its `started_at` ([the layout](../docs/job-store.md#transitions)). | 8.2 |
| C76 | **Attempts and the dead-letter stream.** An attempt is a delivery: the group's delivery count (`XPENDING`), which `XREADGROUP` and `XAUTOCLAIM` raise and which touching and handing back do not. With `WORKER_MAX_ATTEMPTS` at 3 (the default), an entry delivered a fourth time is dead-lettered without being run, and an attempt that fails as C74 (d) on the third is dead-lettered at once. A new script, `dead_letter_job.lua`, does it in one step: a `queued` or `running` job becomes `failed` (`processing_failed`, with a message that says it was given up on and why), its document is deleted, its record's expiry set to the job TTL, an entry added to `slm-ocr:jobs:dead` with `MAXLEN ~ WORKER_DEAD_LETTER_MAXLEN` (default 10,000), holding `job_id`, `attempts`, `reason` (`time_limit`, `crashed`, `memory_limit`, `attempts_exhausted`, `malformed_entry`), `message`, `consumer` and `at`, and the job's entry acknowledged and deleted. A job that has finished or is gone is only acknowledged and deleted, with no dead-letter entry. An entry without a `job_id` that matches the contract's pattern is dead-lettered with its fields and the reason `malformed_entry`. The dead-letter stream is a record for operators: nothing reads it back, and a client whose job failed submits it again. Its entries are small, so 10,000 of them take a few megabytes. | 8.1, 8.2 |
| C77 | **Handing a job back.** `release_job.lua` claims the entry again for the same worker, if it is still that worker's, with `IDLE` set to `WORKER_CLAIM_IDLE` and `RETRYCOUNT` set to its delivery count less one, `JUSTID`. The next `XAUTOCLAIM` by any worker takes it at once and raises the count back, so the attempt that was interrupted is not counted ("The stream check" below). Used when a worker stops with jobs still running (C82) and when its parse process cannot be started (C74 e). A job is therefore never dead-lettered because its workers were scaled down. | 8.1, 8.2 |
| C78 | **The scripts.** The worker writes a job only through scripts, which read the status and write by it in one step, with no `WATCH`, and are all flagged `allow-oom` ([the layout](../docs/job-store.md#what-a-worker-does)): `start_job.lua` and `finish_job.lua` as they are, and the three new ones of C75–C77. The five move to `services/worker/src/slm_ocr_worker/lua/`, shipped as package data; the API's tests (`worker_scripts.rs`) include them from there, and the stand-in worker loads them from there. **Finishing twice is harmless**: the first script to finish a job wins, and any later finish, dead-letter or start on a finished job only acknowledges and deletes the entry. A job run by two workers at once, as when a heartbeat is lost to a network partition longer than `WORKER_CLAIM_IDLE`, ends with whichever finishes first; that is at-least-once delivery ([ADR 0003](../docs/adr/0003-redis-streams-for-job-delivery.md)), written into `docs/job-store.md`. The document is read with `GET` after `start_job.lua` answers `running`; when it has expired the job fails as the layout says. Documents are read through a small storage interface (D8), whose Redis backend is `GET`, so that the S3-compatible backend fits later; deleting the document stays in `finish_job.lua` for this backend. | 8.1, 8.2 |
| C79 | **A result's size.** `WORKER_MAX_RESULT_BYTES`, default 16 MiB: a larger result fails the job (C74 b), with a message saying so. The worker's scripts are `allow-oom`, so a result is written even past `maxmemory`; what keeps the server within its memory is the API's high-water mark (0.8 of `maxmemory` by default, [the layout](../docs/job-store.md#memory)), whose margin must hold the results of all the jobs that can finish at once, `WORKER_MAX_RESULT_BYTES` times the workers times `WORKER_MAX_JOBS`, plus the documents of the jobs running. `docs/job-store.md` states this and milestone 9 sizes `maxmemory` and the number of workers by it. With Compose's 512 MiB the margin is about 100 MiB, six results of 16 MiB. A result is written as the bytes the parse process sent, which the worker checks are one JSON object. | 8.3 |
| C80 | **The engine's readiness gates reading.** The worker reads no entry until the engine answers `GET /health` (the client's `wait_until_ready`), and asks again before a read when its last answer is more than 5 s old. While the engine is not ready the worker logs it once, reads nothing and answers `/readyz` with 503. A job then waits in the stream, where milestone 9's scaler counts it, instead of failing on an engine that has not started (A2, a **cold start**). A job already running when the engine goes away ends as the pipeline says (C74 a). | 8.2 |
| C81 | **Startup.** Every `WORKER_*` value is checked, and the pipeline's settings through the same code as `slm-ocr parse`; a bad value stops the worker with a message naming the variable. The worker creates the consumer group as the API does (`XGROUP CREATE … 0 MKSTREAM`, `BUSYGROUP` taken as success) and again when a read answers `NOGROUP`, as after a server that came back empty. It runs `WORKER_PARSER --check-config`, which builds the `Pipeline`, its layout model and profile included, and exits; a failure stops the worker with a message naming `WORKER_PARSER` before any job is taken. Its consumer name is `<hostname>-<pid>-<8 random hex digits>`, new for every process, so a restarted worker never resumes another's entries by name. So that the group does not keep a consumer for every pod ever started, a script deletes consumers that hold no entry and have been idle for an hour, at startup and hourly; deleting one that held entries would lose them, so the script checks and deletes in one step. | 8.1, 8.2, 8.3 |
| C82 | **Shutting down.** On SIGTERM or SIGINT the worker reads no more entries; attempts still running have `WORKER_SHUTDOWN_TIMEOUT` (default 25 s, within Kubernetes' default grace period of 30 s) to finish, then their processes are killed and their entries handed back (C77); it exits with status 0. A second signal ends the wait at once. | 8.2 |
| C83 | **Configuration.** The worker's own settings are `WORKER_*` environment variables only, in C43's style: every value checked at startup, an empty value an error, times whole seconds of at least 1. `WORKER_REDIS_URL` (a password in it is used, the URL never logged, `rediss://` refused as by the API), `WORKER_KEY_PREFIX` and `WORKER_JOB_TTL` (to be set as the API's `API_KEY_PREFIX` and `API_JOB_TTL`), `WORKER_MAX_JOBS`, `WORKER_JOB_TIMEOUT`, `WORKER_JOB_MEMORY`, `WORKER_MAX_RESULT_BYTES`, `WORKER_MAX_ATTEMPTS`, `WORKER_HEARTBEAT`, `WORKER_CLAIM_IDLE`, `WORKER_DEAD_LETTER_MAXLEN`, `WORKER_SHUTDOWN_TIMEOUT`, `WORKER_LISTEN_ADDR` and `WORKER_PARSER`. The pipeline's settings are the command's `SLM_OCR_*` variables (`SLM_OCR_ENGINE_URL`, `SLM_OCR_MODEL`, `SLM_OCR_PROFILE`, `SLM_OCR_ENGINE_HEADERS` and the rest of [the table](../docs/pipeline.md#configuration)), read by the same code, so that a variable means one thing wherever it is read (owner question 2); the parse process inherits them. `SLM_OCR_MAX_PAGES` is to be set as `API_PAGE_LIMIT`. `SLM_OCR_REPORT` and `SLM_OCR_WAIT_READY` do not apply: the report is always logged, and the worker always waits (C80). The connection pool holds `WORKER_MAX_JOBS` plus 3 connections, one of them for blocking reads. | 8.1 |
| C84 | **Health and metrics.** One HTTP listener on the worker's event loop, `WORKER_LISTEN_ADDR` (default `127.0.0.1:8081`), built on the standard library's `asyncio` server with a bounded read and a 1 s limit: `GET /healthz`, liveness, 200 whenever the loop answers; `GET /readyz`, 200 when the job store answers `PING` within 1 s and the engine is ready (C80); `GET /metrics`, Prometheus text from `prometheus-client` (0.27.0, Apache-2.0 AND BSD-2-Clause, no required dependencies). Metrics, all prefixed `slm_ocr_worker_`: attempts ended, by how (`succeeded`, `partial`, `failed`, `dead_lettered`, `handed_back`, `lost`, `gone`); seconds an attempt took, by how it ended; seconds in each pipeline stage, from the parse report (D24); attempts running; entries taken back; pages and recognition requests and their retries; heartbeats that found the entry gone; whether the engine is ready. Milestone 9 configures the scraping and the dashboards (V15). The scaler does not use these: at zero replicas no worker exports anything, so it reads the job store (see "For milestone 9"). The API's own metrics stay milestone 9's (C42). | 8.4 |
| C85 | **Logs.** JSON lines on standard output with `timestamp`, `level`, `message`, `target` and the event's own fields, as the API writes them, through the standard library's `logging`; every line about a job holds its `job_id` (D24). The parse process's standard error is relayed line by line as log lines holding the `job_id`, each cut at 4 KiB. The parse report (stage seconds and counts, no text of the document) is logged at the end of every attempt. No line holds a document's content or the job store's URL. | 8.1, 8.3 |
| C86 | **Tests.** The worker's tests run against a real Valkey from `compose.yaml` and the simulator, as milestone 7's do (C44): CI's Python job sets `SLM_OCR_REQUIRE_VALKEY=1` and `SLM_OCR_REQUIRE_SIMULATOR=1` and restores the layout model's weights, so none can be skipped there. The exit evidence runs real worker processes against them. The faults the exit evidence needs, a parse process that crashes, never ends or takes its worker down with it, come from a test program given as `WORKER_PARSER` that does so for a marked document and otherwise runs `slm-ocr-parse-job`; no test relies on a real document that harms the parser. | 8.2–8.6 |
| C87 | **The worker replaces the stand-in in `contract-api`.** For each outcome the job runs one API and one worker on a logical database of its own, against one simulator: `succeeded` as configured; `partial` with `SLM_OCR_MAX_TOKENS` set so that some of the elements of `two-page-text.pdf` are cut off and others are not, a value 8.6 finds and a test pins, since the simulator's answer is as long as the crop it was sent; `failed` with `SLM_OCR_ENGINE_HEADERS` set to `X-Return-Error: 500`, a status the client does not retry. `--require-unfinished` is met by a latency set on the simulator through `/admin/config`. After each Schemathesis run the job requires the stream to be empty and nothing pending. The stand-in worker stays, for running the suite against the API without the layout model and the simulator, with its unit tests in the Python job (owner question 5). | 8.6 |
| C88 | **ADR 0010: how the worker retries and gives up** (C74–C77). Hard to reverse because the dead-letter stream's entries and the meaning of an attempt become what operators and milestone 9's scaling rely on; surprising because the document's fault is given up on after one attempt; and a real trade-off between retrying a job that might succeed and spending a time limit again on one that will not. | 8.2 |
| C89 | **Deviations (D34).** A new row, V29, for C72: each job parsed alone, in a process of its own, bounded in time and memory, the document passed in memory, against the reference's batches of four in one SDK call that a single exception fails and whose documents go through `/dev/shm`. Added as planned in 8.0, because agreeing this file settles it, and moved to in place by 8.3. Updated when built: V6 (the worker's acknowledging, reclaiming and dead-letter stream, 8.2), V15 (structured logs with the job ID and the worker's metrics, 8.1 and 8.4; scraping and dashboards stay milestone 9's), V1 and V10 (the suite and the simulator run against the API with the worker in CI, 8.6). | 8.0–8.7 |

### Questions for the owner

1. **C74 (c), giving up at once on the document's fault.** Recommended: a job whose parse process runs out of time, is ended by its CPU cap or a crash, or runs out of its memory cap is `failed` and dead-lettered after that one attempt, which is how the API's check judges the same endings (C36). Retrying would spend up to two more time limits (an hour at the default) on a document that ends the same way, while the repeated-failure path still covers endings whose cause is unknown. This goes beyond the scope's "dead-letters after repeated failure" without contradicting it. The alternative is one rule, every ending without an outcome counted and retried up to `WORKER_MAX_ATTEMPTS`. A second part: a parse whose every recognition request failed (C74 a) ends `failed` and is not retried, because the pipeline retries each request and the contract suite expects exactly that from an engine that answers only errors; an engine that goes away mid-parse therefore fails the jobs it was working on, and their clients resubmit.
2. **C83, the pipeline's settings as `SLM_OCR_*`.** C43 gave the API `API_*` variables only. Recommended: the worker's own settings are `WORKER_*`, and the pipeline's are the `SLM_OCR_*` variables that `slm-ocr parse` already defines, read by the same code, so that one table documents them, one parser checks them and a setting cannot mean two things. The alternative, `WORKER_ENGINE_URL`, `WORKER_PROFILE` and a dozen more copies, keeps one prefix per program at the cost of a second parser and table that can drift.
3. **C72, a process per attempt.** Recommended, because only a process can always be stopped, so the work on a document stays bounded in time, and a crash or a leak dies with it; its start-up, 0.38 s at the median here with the layout model loaded, is small beside a parse on a real engine. The fallback, if milestone 10 shows it matters, is a pool of warm parse processes that are killed and replaced after a time-out or a crash, at the cost of more code and state carried from one document to the next.
4. **C84, the worker's metrics in this milestone.** Recommended: yes, with `prometheus-client` (Apache-2.0 AND BSD-2-Clause), because the stage timings come from the worker's parses and are tested best where they are made; milestone 9 then only configures scraping and dashboards. The alternative is to wait for milestone 9, as the API's metrics do (C42).
5. **C87, keeping the stand-in worker.** Recommended: keep it, out of the `contract-api` job, for running the suite against the API without the layout model's weights and the simulator, and as the smallest example of the layout; its unit tests stay in the Python job. The alternative is to delete it in 8.6, one program fewer to keep to the layout.
6. **Issue #103** (the API finds the document part by `multer`'s name parsing). It is an API fix with no milestone, independent of the worker. Recommended: put it under milestone 8, as #95 and #101 were fixed during milestone 7, so that it ships in this milestone's release; it blocks no task here.
7. **For milestone 9, a dead worker's entry at zero replicas** (see "For milestone 9"). Nothing to decide now; recommended that milestone 9's breakdown puts the choice below to you.

## For milestone 9: a dead worker's entry at zero replicas

[ADR 0003](../docs/adr/0003-redis-streams-for-job-delivery.md#amendment-2026-12-24-autoscaling-reads-the-jobs-waiting-not-the-lag)'s amendment has the scaler read the jobs waiting, the stream's length less its pending entries, and notes that an entry still pending for a worker that died is not counted, so milestone 9 must see it taken back even when no worker runs. With this milestone's worker, an entry is taken back only by a running worker (C75). If the last worker dies holding an entry and the jobs waiting are zero, nothing starts a worker, and the job stays `running` until its record expires, its entry pending for good.

Recommended for milestone 9's breakdown, which decides: scale the workers on the jobs **unfinished**, `XLEN`, rather than on the jobs waiting. The stream holds only unfinished jobs, so `XLEN` counts the jobs waiting plus those running, and a pending entry, a dead worker's included, keeps at least one worker running until it is taken back and finished. It also keeps the scaler from removing workers whose jobs are still running, which a figure that drops to zero once every job is picked up would do. KEDA 2.21's Redis Streams scaler documents a `streamLength` mode that reads `XLEN` when no consumer group is given; whether that mode scales from and to zero as needed is for milestone 9 to check. This revisits the owner's decision of 2026-12-24 in ADR 0003's amendment, so it is the owner's call. The alternative that keeps that decision is a reclaim that runs while no worker does, for example a small scheduled job that moves entries idle longer than `WORKER_CLAIM_IDLE` back to the waiting jobs, at the cost of another component.

The worker gives milestone 9 what either needs: `WORKER_CLAIM_IDLE` and the delivery counts define a dead worker's entry, the metrics of C84 show reclaims, and handing back (C77) keeps a scale-down from counting against a job.

## What it costs

No GPU and no Modal spend: the engine is the simulator (D15). CI runs on GitHub's hosted runners, free for this public repository. The Python job gains the worker's tests, which start worker processes against Valkey and the simulator; the `contract-api` job gains the simulator and the layout model's weights, restored from the cache the Python job already keeps.

## The stream check (done 2026-12-24)

Run with Docker 29.9.3 on an Apple M6 (macOS 27.2.1, `linux/arm64`) against the image `compose.yaml` pins, `valkey/valkey:9.2.2@sha256:4f4df4329a2987d49cc51196136f523cbba2f8bd331cca23a7d85ca058e2d28d` (it reports `redis_version:7.2.4`), with `valkey-cli` inside the container.

- **A heartbeat.** After a delivery to `w1` and 1.2 s idle, `XCLAIM jobs workers w1 0 <id> JUSTID` set the entry's idle time back to a few milliseconds and left its delivery count at 1. Hence C75.
- **Checking the owner in a script.** A script that reads `XPENDING jobs workers <id> <id> 1`, compares the consumer and only then claims with `JUSTID`, answered 1 for `w1` and 0 for `w2`. Hence `touch_job.lua` and `release_job.lua`.
- **Handing back.** `XCLAIM jobs workers w1 0 <id> IDLE 60000 RETRYCOUNT 0 JUSTID` left the entry with `w1`, idle 60,003 ms and count 0; `XAUTOCLAIM jobs workers w2 30000 0-0 COUNT 1` then moved it to `w2` and the count became 1. So a handed-back attempt is not counted. Hence C77.
- **What counts.** `XAUTOCLAIM … JUSTID` moved an entry to `w3` without raising its count; without `JUSTID` it raised it. The worker reclaims without `JUSTID`, so that a reclaim counts an attempt (C76).
- **A full server.** With `maxmemory` at 1 byte, a script flagged `allow-oom` added a dead-letter entry with `XADD … MAXLEN ~ 1000`, and the heartbeat script ran too. Hence C76's and C78's flag on every script.

<details>
<summary>Commands behind this check</summary>

```sh
docker run -d --rm --name m8check valkey/valkey:9.2.2@sha256:4f4df4329a2987d49cc51196136f523cbba2f8bd331cca23a7d85ca058e2d28d
docker cp check.sh m8check:/check.sh && docker exec m8check sh /check.sh
```

`check.sh` (`c` prints a command and runs it):

```sh
c() { echo "> $*"; valkey-cli "$@"; }
c XGROUP CREATE jobs workers 0 MKSTREAM
c XADD jobs '*' job_id A
c XREADGROUP GROUP workers w1 COUNT 1 STREAMS jobs '>'
ID=$(valkey-cli XPENDING jobs workers - + 1 | head -1)
c XPENDING jobs workers - + 10
sleep 1.2
c XCLAIM jobs workers w1 0 $ID JUSTID
c XPENDING jobs workers - + 10
TOUCH='local p = redis.call("XPENDING", KEYS[1], ARGV[1], ARGV[2], ARGV[2], 1) if #p == 0 or p[1][2] ~= ARGV[3] then return 0 end redis.call("XCLAIM", KEYS[1], ARGV[1], ARGV[3], 0, ARGV[2], "JUSTID") return 1'
c EVAL "$TOUCH" 1 jobs workers $ID w1
c EVAL "$TOUCH" 1 jobs workers $ID w2
c XCLAIM jobs workers w1 0 $ID IDLE 60000 RETRYCOUNT 0 JUSTID
c XPENDING jobs workers - + 10
c XAUTOCLAIM jobs workers w2 30000 0-0 COUNT 1
c XPENDING jobs workers - + 10
c XCLAIM jobs workers w2 0 $ID IDLE 60000 JUSTID
c XAUTOCLAIM jobs workers w3 30000 0-0 COUNT 1 JUSTID
c XPENDING jobs workers - + 10
c CONFIG SET maxmemory 1
DL='#!lua flags=allow-oom
redis.call("XADD", KEYS[1], "MAXLEN", "~", 1000, "*", "job_id", ARGV[1]) return 1'
c EVAL "$DL" 1 jobs:dead A
c EVAL "$TOUCH" 1 jobs workers $ID w3
c CONFIG SET maxmemory 0
c XRANGE jobs:dead - +
```

</details>

## The parse process's start-up (done 2026-12-24)

For C72. Apple M6 (12 cores, 32 GB), macOS 27.2.1, load averages 3 to 5; Python 3.12.16, onnxruntime 1.32.0, Pillow 13.0.0, pypdfium2 5.16.0, NumPy 2.5.5, from the project's `.venv` at commit `a259f65`; the layout model's weights from `just fetch-models`. Each process was run 21 times from Python's `subprocess`, the first run discarded.

| Process, from spawn to exit | Median | p90 |
|---|---|---|
| `python -c pass` | 19 ms | 24 ms |
| `import slm_ocr.pipeline.parsing` | 260 ms | 314 ms |
| the same, then a two-stage `Pipeline` built (the layout model loaded) and closed | 383 ms | 432 ms |

The last process peaked at 349 MiB resident (`ru_maxrss`). No document was parsed, so this is what every attempt adds before its parse; 8.3 measures it on CI's runner, and the parse's own memory on the worst cases.

<details>
<summary>Commands behind this check</summary>

`child.py`, the process timed in the last row:

```python
import os
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
import asyncio, resource
from slm_ocr.pipeline.parsing import Pipeline
from slm_ocr.pipeline.config import PipelineConfig, EngineConfig
from slm_ocr.pipeline.recognition import RecognitionConfig

async def main():
    p = Pipeline(PipelineConfig(engine=EngineConfig(base_url="http://127.0.0.1:9", model="m"),
                                recognition=RecognitionConfig(profile="glm-ocr")))
    await p.aclose()

asyncio.run(main())
print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
```

The timing, run as `uv run --locked python time.py child.py`:

```python
import statistics, subprocess, sys, time
script = sys.argv[1]
for label, args in [("python -c pass", ["-c", "pass"]),
                    ("import parsing", ["-c", "import slm_ocr.pipeline.parsing"]),
                    ("import + Pipeline", [script])]:
    ts = []
    for run in range(21):
        t = time.perf_counter()
        subprocess.run([sys.executable, *args], check=True, capture_output=True)
        if run:
            ts.append(time.perf_counter() - t)
    ts.sort()
    print(label, f"median {statistics.median(ts)*1000:.0f} ms, p90 {ts[17]*1000:.0f} ms")
```

</details>

---

## 8.0 Write the milestone 8 task breakdown

**Do**
- This file, after the checks above.
- Row V29 in `docs/deviations.md`, planned, because agreeing this file settles it (D34).
- Open one issue per task 8.1–8.7 under milestone 8, each with its acceptance criteria (#106–#112), opened with this file so that the owner can read them beside it.

**Accept when**
- The owner has agreed this file, including C71–C89 and the answers to the questions above.
- Every scope item and the exit evidence in `plans/02-milestones.md` section 8 is covered by a task's acceptance criteria: a Python service consuming the stream through a consumer group (8.1, 8.2), running the pipeline (8.3), acknowledging on completion (8.2), reclaiming jobs from dead workers (8.2, 8.5), dead-lettering after repeated failure (8.2, 8.5), isolating failures per job (8.3, 8.5), shutting down gracefully (8.2); R1 (8.2, 8.5), R2 (8.3, 8.5), R10 (8.1, 8.2); a killed worker's job completing on another (8.5) and a poisoned job dead-lettered without blocking others (8.5).
- Each task has an issue under milestone 8, and row V29 is in the register.

## 8.1 The worker package, its configuration and the job store's scripts

**Do**
- `services/worker/` as C71 sets out: the workspace member, its `pyproject.toml` with the two console scripts, its place in the root `pyproject.toml` (workspace members, ruff's `src`, pyright's `include`, pytest's `testpaths`, coverage's `source`) and in `uv.lock`. New dependency: `prometheus-client` (C84), with the licence check of what it adds recorded in the pull request; `redis` is already locked.
- `config`: the `WORKER_*` variables of C83, each checked, with `WORKER_CLAIM_IDLE` at least three `WORKER_HEARTBEAT`s; the pipeline's `SLM_OCR_*` variables read through the code `slm-ocr parse` uses, moved out of `cli.py` into a function both call if it is not one already, with no change to the command's behaviour.
- `logs`: the JSON lines of C85.
- `store`: redis-py's asyncio client with the pool of C83; creating the consumer group (C81); the storage interface for documents with its Redis backend (C78).
- Move `start_job.lua` and `finish_job.lua` to `services/worker/src/slm_ocr_worker/lua/`, unchanged, and add `touch_job.lua` (C75), `release_job.lua` (C77), `dead_letter_job.lua` (C76) and the consumer clean-up of C81, each flagged `allow-oom`. Point `worker_scripts.rs` and the stand-in worker at the new place.
- The interface between the loop and the parse process: a `Parser` with one method that takes a job ID and the document and returns how the attempt ended, in the kinds of C74, so that 8.2 and 8.3 can be built side by side.
- `docs/job-store.md`: the new scripts with their keys and arguments, the heartbeat and reclaim rules, attempts and the dead-letter entry's fields, handing back, finishing twice, and the worker's variables beside the API's. `docs/worker.md`, begun: what the worker is and its configuration. `GLOSSARY.md`: **worker**, **parse process**, **attempt** and **dead-letter stream**. `CONTRIBUTING.md`: where the worker lives.
- Update V15: structured logs with the job ID are in place for the worker.

**Accept when**
- Against a real Valkey, each new script does what C75–C77 say, and nothing else: a touch by the entry's worker sets its idle time near zero and leaves its delivery count; a touch by another worker, or of an entry no longer pending, changes nothing and answers so; a hand-back leaves the entry idle at least `WORKER_CLAIM_IDLE` with its count one lower, so that the next `XAUTOCLAIM` restores it; a dead-letter of a `queued` and of a `running` job writes `failed` with `processing_failed`, deletes the document, sets the record's expiry, adds one dead-letter entry with every field of C76, and acknowledges and deletes the job's entry in one step; a dead-letter of a finished or a gone job only acknowledges and deletes; the dead-letter stream stays near its `MAXLEN`; the consumer clean-up deletes an idle consumer holding nothing and keeps one holding an entry.
- On a server over its `maxmemory`, every script still runs.
- The Rust tests of `worker_scripts.rs` and the stand-in worker's tests pass with the scripts in their new place; `services/api/lua/` no longer exists.
- Each `WORKER_*` variable with an invalid or empty value stops the worker with a message naming it; a test covers each. A bad `SLM_OCR_*` value gives the same message as `slm-ocr parse` gives, and the command's own tests pass unchanged.
- A log line about a job is one JSON object holding its `job_id`.
- `docs/job-store.md` names every key and script the code uses, which a test checks as 7.2's does; every relative link in the changed documents resolves; `just check` passes.

## 8.2 Taking, holding and finishing jobs

**Do**
- `loop`: the worker's life as C74–C82 set out, against the `Parser` of 8.1. Startup (C81); the engine's readiness gate (C80); with a free slot, `XAUTOCLAIM` for one idle entry, else `XREADGROUP` for one new entry with a short block on its own connection; the delivery count checked against `WORKER_MAX_ATTEMPTS` (C76); `start_job.lua`; the document read; the attempt run with its heartbeat (C75); then, by how it ended, `finish_job.lua`, `dead_letter_job.lua`, leaving the entry pending, or `release_job.lua` (C74, C77); the consumer clean-up hourly (C81); shutdown (C82). Errors from the job store are retried with a bounded backoff and logged, never taken as a job's failure.
- `slm-ocr-worker` runs it, and `just worker` runs it against `just valkey` and `just sim`.
- ADR 0010 (C88).
- `docs/worker.md`: how a job moves through the worker, how it fails and recovers, and shutdown.
- Update V6: the worker's acknowledging, reclaiming and dead-letter stream are in place.

**Accept when**
Each against a real Valkey, with a test `Parser`:
- A job goes `queued` → `running` → its outcome with the timestamps `docs/job-store.md` requires, its result stored with the job TTL, its document deleted, its entry acknowledged and deleted; for each of `succeeded`, `partial` and `failed`.
- With `WORKER_MAX_JOBS` at 2 and one attempt that never ends, a second job is taken and finished meanwhile.
- An entry left pending by a consumer that stopped touching it is taken by a running worker once `WORKER_CLAIM_IDLE` has passed, not before, and finished; the record keeps its `started_at`.
- An attempt that runs for longer than five `WORKER_CLAIM_IDLE`s, with heartbeats, is not taken by a second worker that is polling meanwhile, and the delivery count stays 1.
- When a second worker takes the entry (the first one's heartbeats held back in the test), the first worker's next touch ends its attempt, which then finishes nothing.
- An attempt that ends as C74 (d) leaves the entry pending, and the job is dead-lettered with `attempts_exhausted` when it reaches `WORKER_MAX_ATTEMPTS`; one that ends as C74 (c) is dead-lettered at once, with its reason; an entry delivered more than `WORKER_MAX_ATTEMPTS` times is dead-lettered without being run.
- Finishing a job twice, by two workers, leaves the first outcome and result, and no entry; a dead-letter after a finish adds no dead-letter entry.
- A job whose record has expired is acknowledged and dropped; one whose document has expired ends `failed` as the layout says; an entry without a valid `job_id` is dead-lettered as `malformed_entry`.
- With the engine not ready, no entry is read and the job stays waiting (`XLEN` 1, pending 0); once it is ready, the job is taken.
- A parse process that cannot be started hands the entry back with its count unchanged and stops the worker with an error naming `WORKER_PARSER`.
- After `FLUSHALL`, the worker creates the group again and takes a job added afterwards, without a restart.
- SIGTERM with an attempt running that ends within `WORKER_SHUTDOWN_TIMEOUT`: it is finished and the worker exits 0. With one that does not: it is killed at the deadline, its entry is handed back with the attempt not counted, a second worker takes it at once rather than after `WORKER_CLAIM_IDLE`, and the first exits 0.
- No call to the job store blocks the event loop: the tests run with asyncio's debug mode reporting slow callbacks as failures.
- ADR 0010 exists; V6 is updated, and every relative link in the changed documents resolves; `just check` passes.

## 8.3 The parse process and its bounds

**Do**
- `parse_job`, the `slm-ocr-parse-job` console script: reads the pipeline's settings from its environment (C83), the job ID from its command line, caps itself as C73 says, reads the document on standard input, parses it with `Pipeline`, and writes one JSON object to standard output: the outcome with the result, or `failed` with the pipeline's code and message, and the parse report. A refused allocation is answered as such, not raised. `--check-config` builds the `Pipeline` and exits (C81). It imports the pipeline and the standard library only, not the job store's client.
- `parsing`: the `Parser` that runs it, under C73's bounds, and judges every way it can end in C74's kinds: an answer, a result over the limit, a time-out, each signal of C74 (c) and (d), an exit without an answer, an answer that is not one, a failure to start. Its standard error relayed as C85 says.
- Measure on CI's runner the start-up of the parse process (as "The parse process's start-up" above) and, on Linux, the peak resident memory and address space of a parse of each worst case below; record them in the pull request, and set `WORKER_JOB_MEMORY`'s default from them with a margin, or stop and ask if ONNX Runtime cannot run under an address-space cap.
- `docs/worker.md`: the parse process, its bounds and how each ending is judged.
- Move V29 to in place.

**Accept when**
- Against the simulator, a parse process given `two-page-text.pdf` answers `succeeded` with a result that validates against `result.v1` and passes the semantic check, and the report; given an engine header `X-Return-Error: 500`, it answers `failed` with `processing_failed`; given an unreadable document, `failed` with `unreadable_document`.
- Replaced in the test by programs that never end, that end by SIGXCPU, by each crash signal of C74 (c), by SIGKILL from outside, that exit without an answer, that answer something else, and by a path that cannot be run, the `Parser` returns the kind C74 gives each; the program that never ends returns within the time limit plus 1 s, and no process of it remains.
- A result over `WORKER_MAX_RESULT_BYTES` is a failed attempt with that message, and the worker read no more than the limit plus 64 KiB.
- On Linux: a parse process given an address-space cap below what a test document needs answers that its allocation was refused; one whose worker is killed with SIGKILL ends within 2 s; a crash leaves no core file.
- The worst cases parse within the default time limit and, on Linux, the default `WORKER_JOB_MEMORY`, against the simulator: images at the pixel limit as in 7.3 (16-bit RGBA PNGs of 9,459 × 9,459, 11,184,810 × 8 and 8 × 11,184,810, a progressive CMYK JPEG of 9,459 × 9,459) and a PDF of 500 pages.
- A line the parse process writes to standard error appears in the worker's log as a JSON line holding the job's `job_id`.
- The CI measurements are in the pull request; V29 reads in place; every relative link in the changed documents resolves; `just check` passes.

## 8.4 Health and metrics

**Do**
- `http` and `metrics` as C84 sets out, with the listener started before the first read and stopped last on shutdown.
- `docs/worker.md`: the endpoints and every metric, with its type, labels and meaning.
- Update V15: the worker's metrics are in place; scraping and dashboards follow in milestone 9.

**Accept when**
- `/healthz` answers 200; `/readyz` answers 200 with the job store and the engine up, and 503 within 2 s after either is stopped, and 200 again once it is back, without a restart; any other path or method is 404 or 405.
- After jobs that end as each of `succeeded`, `partial`, `failed`, dead-lettered and handed back, `/metrics` parses as Prometheus text and each counter of C84 shows them; the stage histograms have one observation per attempt for each stage in the parse reports; the gauge of attempts running is 0 when the worker is idle.
- A request that sends nothing is closed after 1 s, and a request line longer than the bound is refused, without stopping the worker.
- V15 is updated; every relative link in the changed documents resolves; `just check` passes.

## 8.5 The exit evidence: a killed worker and a poisoned job

**Do**
- Tests in `services/worker/tests/` that start real `slm-ocr-worker` processes against a real Valkey and the simulator, with jobs written as the API writes them ([the layout](../docs/job-store.md#submitting-a-job)), and the test program of C86 as `WORKER_PARSER` where a fault is needed. They run in CI's Python job with `SLM_OCR_REQUIRE_VALKEY=1` and `SLM_OCR_REQUIRE_SIMULATOR=1`, and the pull request links the run and shows the tests' log.
- **A killed worker.** Two workers with a short `WORKER_HEARTBEAT` and `WORKER_CLAIM_IDLE`; the simulator slowed (`Simulator.time_to_first_token`) so that a job takes several seconds; once one worker holds the job and it is `running`, that worker is killed with SIGKILL.
- **A poisoned job.** Two workers, kept running by the test as Kubernetes would restart them, and a stream holding ordinary jobs and three marked ones: one whose parse process crashes, one whose parse process never ends, and one whose parse process kills its worker.
- `docs/worker.md`: what the tests show and how to run them.

**Accept when**
- **A killed worker:** the job ends `succeeded` on the other worker within `WORKER_CLAIM_IDLE` plus the job's own time plus 10 s; its delivery count reached 2 before it finished; its `started_at` is the first worker's; its result validates; the stream is empty and nothing is pending; on Linux, the killed worker's parse process no longer exists.
- **A poisoned job:** every ordinary job ends `succeeded`; the job whose process crashes and the one whose process never ends are each dead-lettered after one attempt, with `crashed` and `time_limit`; the job that kills its worker is dead-lettered with `attempts_exhausted` after `WORKER_MAX_ATTEMPTS` attempts; each of the three is `failed` with `processing_failed`; the dead-letter stream holds exactly those three entries; the stream is empty and nothing is pending; and the ordinary jobs all finished while the poisoned ones were still being retried, which the test shows from their `finished_at` times.
- **A worker stopped mid-job:** with SIGTERM and a short `WORKER_SHUTDOWN_TIMEOUT`, the job is handed back, taken by the other worker before `WORKER_CLAIM_IDLE` has passed, and ends `succeeded`, its delivery count 2 and no attempt counted against it.
- `just check` passes.

## 8.6 The worker in place of the stand-in in the contract suite's CI

**Do**
- The `contract-api` job as C87 sets out: the simulator started from `compose.yaml`, the layout model's weights restored from the cache, an API and a worker for each outcome on its own logical database, their logs shown at the end. Find the `SLM_OCR_MAX_TOKENS` that makes `two-page-text.pdf` `partial`, and a test in `services/worker/tests/` that pins it.
- Run the suite locally on this Mac against the API, the worker, `just valkey` and `just sim`, once for each outcome, with `--require-unfinished --page-limit 500`, and put the output in the pull request.
- `docs/contract.md`: running the suite against the API with the worker; the stand-in worker as the way to run it without the layout model and the simulator. `docs/api.md`: the worker now takes the jobs. `docs/worker.md`: running it with the API. `CONTRIBUTING.md`: the new recipes and the job's change.
- Update V1 and V10: the suite runs in CI against the API with the worker, and the worker against the simulator.

**Accept when**
- In CI, the contract suite passes against the API with the worker for each of `succeeded`, `partial` and `failed`, with `--require-unfinished` and `--page-limit 500`, and Schemathesis passes for each outcome, after each of which the stream is empty and nothing is pending; the pull request links the run.
- The same three suite runs pass locally, and their output is in the pull request.
- The stand-in worker's own tests still pass in the Python job.
- V1 and V10 are updated; every relative link in the changed documents resolves; `just check` passes.

## 8.7 Close the milestone

**Do**
- Check every deviation this milestone introduced or changed has its row, with its status current (D29, D34): V29 in place; V1, V6, V10 and V15 updated.
- Update the README's status and link `docs/worker.md`.
- Mark this file's tasks done, then set the version in `core/pyproject.toml`, `services/api/Cargo.toml` and `services/worker/pyproject.toml` to the next minor version (`0.5.0` if milestone 4 has not closed first), add the worker's `pyproject.toml` to the versions that `scripts/release_check.py` (run by `.github/workflows/release.yml`) requires to equal the tag, with a test in `scripts/tests/`, and to `CONTRIBUTING.md`'s release steps, and update `uv.lock` and `Cargo.lock`. `contract-suite/` and `targets/modal/` stay at `0.0.0`.
- Tag with an annotated tag whose subject names the milestone, for example `vX.Y.0: milestone 8, Worker`, which `release.yml` takes as the release's title.

**Accept when**
- Milestone 8 has no open issues other than this one, which the pull request closes.
- `scripts/release_check.py` refuses a tag whose version differs from the worker's, which its test shows.
- `just release-notes` lists the milestone's changes.
- After the owner merges and tags, the release exists with generated notes, and its title names milestone 8.
