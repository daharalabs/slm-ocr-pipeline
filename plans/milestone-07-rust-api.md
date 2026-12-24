# Milestone 7: Rust API — task breakdown

| | |
|---|---|
| Version | v1.4 — 2026-12-24 (v1 agreed by the owner; amended in the review of pull request #81, in substance in C36, C37 and C46; C36 and C37 changed again by the owner's decision of 2026-12-24 on the document check; C39 and C43 amended in the review of pull request #97; C38 and C39 amended for issue #101) |
| Goal | The Kubernetes **target**'s front door: an Axum service that implements the **contract**, keeps **documents** and **jobs** in Redis-compatible storage and hands jobs to workers through a stream |
| Exit evidence | The **contract suite** passes locally against the API with a **stand-in worker**, and in CI; a status read is shown not to touch the payload; the milestone's release tagged, as the next minor version (owner question 9) |
| Real GPU | None |

Milestone 7 is the first milestone of track A (7 → 8 → 9 → 12), which runs beside track B (4 → 5 → 6 → 10 → 11) as `plans/02-milestones.md` records. Nothing here depends on track B, and nothing here changes how `core/`'s pipeline judges or parses a document; 7.3 adds the checker's entry point beside it.

Tasks run in the order of the table, with these exceptions. 7.1 and 7.2 do not depend on each other and may run side by side. 7.3 needs 7.2, for its `config` and `problem` modules, and may be written beside 7.1; its pull request merges after 7.1's, because it implements the limits 7.1 writes into the contract. 7.4 needs 7.2, and may run beside 7.3. 7.5 needs 7.2 and 7.3, and may run beside 7.4. 7.6 needs 7.4 and 7.5, and 7.7 closes the milestone. Each task is one GitHub issue and one pull request. Decision IDs (D8, …) refer to `plans/01-decisions.md`, defect IDs (R5, …) to `plans/00-reference-analysis.md`, section 5, row IDs (V7, …) to `docs/deviations.md`, C1–C15 to the [milestone 2 breakdown](milestone-02-contracts.md) and C16–C30 to the [milestone 3 breakdown](milestone-03-pipeline.md).

| Task | Issue | Runs beside | Status |
|---|---|---|---|
| 7.0 Write the milestone 7 task breakdown | #64 | — | Done (#81) |
| 7.1 Page and pixel limits in the contract | #66 | 7.2, 7.3 | Done (#88) |
| 7.2 The job store: layout, server and connections | #67 | 7.1 | Done (#89) |
| 7.3 Document checks in a bounded process | #68 | 7.1, 7.4 | Done (#94) |
| 7.4 Reading a job | #69 | 7.3, 7.5 | Done (#93) |
| 7.5 Submitting a document | #70 | 7.4 | Done (#97) |
| 7.6 The stand-in worker and the contract suite against the API | #71 | — | Done (#98) |
| 7.7 Close the milestone | #73 | — | Not started |

Two other issues were fixed in the milestone: #95 (#96) and #101 (#102).

GitHub issues are the live record of status; this table is a convenience and may lag.

## Where each piece lives

- `services/api/` (`slm-ocr-api`): the API. One module per concern: `config` (the `API_*` variables), `problem` (Problem Details), `store` (the job store: the connection pool, the job record, and the storage interface for documents with its Redis backend), `checks` (running the **checker** on a document), `submit` and `read` (the three operations), `health`.
- `core/src/slm_ocr/pipeline/check_document.py`: the **checker**, the program that judges one document and exits, installed as `slm-ocr-check-document` (C36, C37). It is part of the `slm-ocr` package, so it has the pipeline's dependencies and version; the API's dependency tree holds no document parser.
- `services/api/tests/`: integration tests over HTTP against a real Valkey started from `compose.yaml` (C44); the table of document verdicts shared with the pipeline (7.3).
- `docs/job-store.md`: the layout of the job store, which the API (Rust) and the worker (Python, milestone 8) both follow (C32). `docs/api.md`: how to configure and run the API.
- `contract-suite/` (`slm_ocr_contract`): the stand-in worker, `slm_ocr_contract.standin` (C45), and the suite's new `--page-limit` option (7.1).
- `contracts/`: `openapi.yaml` version 1.1.0, with the page and pixel limits, and with it `README.md` and a new example (7.1). No other change to the interface or the result schema.
- `compose.yaml`: a `valkey` service under a Compose profile, so that the simulator's tests do not start it, with `maxmemory` and `noeviction` set (C33).
- No change to how the pipeline judges a document: the checker calls `open_document` as it is, and a fix to it, such as #86, reaches the API with no further work. A test in `core/tests/` checks the pipeline against the shared verdict table, and `core/tests/documents/` gains the images that table needs (7.3).

## Choices this breakdown assumes

The IDs continue the project's numbering from C30, so that a C number means one thing across milestones. The owner agreed C31–C47 on 2026-12-23, with every question below answered as recommended, and on 2026-12-24 changed C37, and C36 with it (option A). None changes the text of a settled decision; the questions for the owner are listed after the table. **ADR** marks a choice that is hard to reverse, surprising and a real trade-off, whose record goes in the named task's pull request.

| ID | Choice | Used by |
|---|---|---|
| C31 | **ADR.** The job store's server is **Valkey** (BSD-3-Clause), a Redis-compatible server, pinned by digest, not Redis itself. Redis 7.4 and later is under RSALv2 or SSPLv1, and Redis 8 adds AGPLv3 as a third choice; none is permitted by ADR 0005 for what the project ships or defaults to. The reference's `redis:7-alpine` is now Redis 7.4.12 (see "The job-store check" below). Clients speak the Redis protocol either way, so "Redis" in D7, D8 and ADR 0003 is read as the protocol and its data structures (owner question 1). | 7.2, 7.6 |
| C32 | The job store has a written layout, `docs/job-store.md`, which the API and the worker are both held to, as the HTTP interface is held to `contracts/` (ADR 0006): every key and its type, every field of a job record and who writes it, the stream, its consumer group, the dead-letter stream milestone 8 adds, the expiry of each key and the allowed transitions (the contract's `x-transitions`). Proposed keys, with a configurable prefix `slm-ocr`: `slm-ocr:job:<job_id>`, a hash, the job record (`status`, `created_at`, `started_at`, `finished_at`, `error_code`, `error_message`); `slm-ocr:job:<job_id>:document`, a string, the document's raw bytes; `slm-ocr:job:<job_id>:result`, a string, the result as `result.v1` JSON; `slm-ocr:jobs`, the job stream, one entry per job holding only `job_id`, read through the consumer group `workers`; `slm-ocr:jobs:dead`, the dead-letter stream (milestone 8). Single-server only: a transaction spans keys that Redis Cluster would put in different slots. | 7.2, 7.4, 7.5, 7.6 |
| C33 | Every per-job key has an expiry from the moment it is written (default 24 hours, `API_JOB_TTL`; the worker resets it when the job finishes, milestone 8). The two streams cannot expire without losing pending jobs and the consumer group, so they are bounded another way (owner question 2). The job stream has **no** `MAXLEN`: trimming removes entries that no worker has read yet, which would lose those jobs (shown below). Instead, an entry is deleted when its job is acknowledged (`XACK` and `XDEL` in one transaction, milestone 8), so the stream holds only unfinished jobs. (As agreed, consumer-group lag was to stay correct for KEDA. It does not when jobs finish out of order, so on 2026-12-24 the owner chose the stream's length less its pending entries instead: [ADR 0003](../docs/adr/0003-redis-streams-for-job-delivery.md)'s amendment.) The server's memory is bounded by `maxmemory` with the `noeviction` policy, set on the Compose service in 7.2 and on the cluster's server in milestone 9; a write it refuses (`OOM command not allowed`) is answered 503 `service_unavailable`. The dead-letter stream is trimmed with `MAXLEN ~` (milestone 8). | 7.2, 7.5 |
| C34 | Documents sit behind a storage interface (D8), a Rust trait with `put` (with an expiry), `get` and `delete`, and a Redis backend that stores the raw bytes, never base64 (R5), and refuses more than 10 MiB itself. A submission writes the document first, then the job record and the stream entry together in one `MULTI`/`EXEC` transaction. A stream entry therefore never exists without its record and its document, and a failure in between leaves only a document that expires. Only the document is written outside the transaction, so an S3-compatible backend fits the same order later. | 7.2, 7.5 |
| C35 | One connection pool per process, `deadpool-redis`, default 16 connections (`API_REDIS_POOL_SIZE`), with a bounded wait for a connection that ends in 503 (R6). Not one multiplexed connection: with four 10 MiB writes in flight, a status read waited 140 ms at the median on a shared connection against 3.8 ms from the pool (shown below). The API creates the consumer group at startup with `XGROUP CREATE slm-ocr:jobs workers 0 MKSTREAM`, taking `BUSYGROUP` as success; the worker does the same, so neither has to start first, and starting the group at `0` rather than `$` keeps jobs added before it existed (shown below). A server that comes back empty has no group, so `/readyz` creates it again when it is missing (C42). | 7.2 |
| C36 | The API process never parses a document. Each check runs in a child process, the **checker** (`slm-ocr-check-document`, C37), which takes the page limit and its caps as options, reads one document on standard input, writes its verdict as JSON and exits. The check is **bounded in time**: the API kills it when a time limit passes (default 10 s, `API_CHECK_TIMEOUT`, Python's start-up included); before reading, the checker also caps its own CPU time and, on Linux, its address space (default 2 GiB, which every image up to the pixel limit tried here fits; see "The checker's start-up and memory") with the standard library's `resource`. At most `API_MAX_CHECKS` checks run at once (default: the number of CPUs); time spent waiting for a slot does not count against the limit. A check of an image near the limit holds up to about 1.75 GiB, so the number at once sets how much memory the API needs (milestone 9). A check that runs out of time, or is killed by a signal (how a cap or a fault in PDFium ends it), refuses the document as 422 `unreadable_document` (owner question 6). An allocation that the address-space cap refuses reaches the checker as an error instead; it answers `unreadable_document` for that too, so a `MemoryError` is a verdict and not a crash. Refined on 2026-12-24 in the review of pull request #94: of the deaths by signal only SIGXCPU (the checker sets the soft limit of its CPU cap below the hard one) and the crashes SIGSEGV, SIGBUS, SIGABRT, SIGFPE, SIGILL and SIGTRAP (a crash trap raised inside the decoder) refuse the document, and death by any other signal, such as the SIGKILL of an out-of-memory killer, is 503, so that a fault of the deployment does not refuse a good document. A check that cannot be started, exits of its own accord without a verdict (as when the pipeline cannot be imported) or answers with something that is not a verdict says nothing about the document: 503 `service_unavailable`, logged, so that a fault of the deployment does not refuse good documents for good. A process per check, not a pool of long-lived checkers: it is the simplest arrangement that can always be killed. Its cost is Python's start-up on every submission, about 0.1 s where measured so far; 7.3 measures it on CI's runner, and a pool of warm checker processes is the later option if it matters (owner question 5). | 7.3, 7.5 |
| C37 | **The check is the pipeline's own code**: the checker calls `slm_ocr.pipeline.documents.open_document` with the page limit, and prints the accepted document's page count, or the code of the `DocumentError` it raises. So a PDF must open without a password (C11), have at most the page limit's pages and give every page a finite size and an area, and an image is refused over the pixel limit from its header, before any pixel is decoded, and is otherwise decoded whole. The API and the pipeline therefore give the same verdict and the same page count by construction, PDFium and Pillow included, when both are installed from the same `uv.lock` and given the same page limit. The one way left for them to differ is C36's caps: a document that needs more time or memory than the checker has is refused by the API, although the pipeline, which has neither cap, would accept it. A fix to `open_document` is inherited by the checker; #86, an image too large to decode refused as unreadable, is one. The checker lives in `core/`, as a module with its own console script, so that it shares the pipeline's dependencies and version; it is not a subcommand of `slm-ocr`, whose command imports much that a check does not need, at a cost on every check (see "The checker's start-up and memory"). The Rust API stays Rust (D11). **Decided by the owner on 2026-12-24 (option A), after the review of #81 showed a Rust check drifting from the pipeline (1,909 of 24,227 damaged JPEGs judged differently).** Those 1,909 were refused by the Rust check and accepted by the pipeline, and one more went the other way. As first agreed, a Rust binary, `services/api-check`, judged PDFs with `pdfium-render`, bound to the PDFium in the `pypdfium2` wheel, and images with the `image` crate, amended in review to `zune-jpeg` for JPEGs (see "The document check" and "The image check"). | 7.3 |
| C38 | The contract gains its page and pixel limits, as version 1.1.0 (owner question 3). A PDF with more pages than the target's limit is 422 `too_many_pages`; the limit is the target's configuration, default 500 (`API_PAGE_LIMIT`), the pipeline's default (milestone 3, question 6). An image of more than 89,478,485 pixels, the pipeline's limit (C20), is 422 `unreadable_document`. Both are judged after the signature, together with the "can be opened" check, so they answer 422 like it. A limit that refuses documents 1.0.0 accepted is none of the additive changes C12 lists, so the versioning policy gains a line saying that such a limit raises the minor version. 1.1.0 also states that a target may answer 422 `unreadable_document` for an image within the pixel limit that has a side too long to decode, a PNG more than 33,554,424 pixels wide or a JPEG more than 65,500 pixels wide or high, a clause carried from #87 and the review of #88. Amended on 2026-12-24 for [#101](https://github.com/daharalabs/slm-ocr-pipeline/issues/101) by the owner's delegate: version 1.2.0 says that a target may answer 400 `missing_document` to a request with a part header that HTTP does not allow, or with a part whose headers are more or longer than it accepts, and declares on the 202 of a submission the links to the two reads. On 2026-12-24, in the review of pull request #102, C12's versioning rule gained two cases for 1.2.0: a new permission to refuse a request that is not well formed, and a new limit on the number and length of a part's headers, each raise the minor version, as a new limit on documents does. | 7.1, 7.3, 7.5 |
| C39 | Submissions are read with Axum's `Multipart` extractor (`multer`) under a body limit of 10,551,296 bytes (C14): a larger body is 413 `document_too_large` before its fields are read. Every part is read, then the contract's order is applied: exactly one part named `document` (400), within 10 MiB (413), a known signature (415), the check of C36 (422). A file part is one whose `Content-Disposition` has a `filename` parameter, even an empty one; other parts are read and dropped. The behaviour this relies on was checked below. Amended on 2026-12-24 in the review of pull request #97: the checker judges the signature, so that there is one implementation of the checks (C37). The API does not test it itself, so a document of no accepted type waits for a check slot like any other, and is answered 503 rather than 415 when the checker cannot run. Amended on 2026-12-24 for [#101](https://github.com/daharalabs/slm-ocr-pipeline/issues/101) by the owner's delegate: the API does not ask `multer` whether a part has a file name, since it gives none that is not UTF-8, misses some and takes `filename=` inside another parameter's value for one; it looks for the parameter in the part's raw `Content-Disposition`, its name in any case; a part header holding a control character other than the tab stays unreadable and 400 `missing_document`, which the contract permits from version 1.2.0 (C38). | 7.5 |
| C40 | A job ID is a random UUID (version 4), hyphenated, which fits the contract's pattern and cannot be guessed. `Location` is the relative reference `jobs/<job_id>`, which resolves to the status URL under any path prefix a gateway adds (milestone 12). The API writes `created_at`; the worker writes `started_at` and `finished_at`; all are RFC 3339 in UTC with milliseconds, ending in `Z`. | 7.4, 7.5 |
| C41 | Problem Details are a small type of our own (`title`, `status`, `detail`, `code`, optional `type` and `instance`), with no crate. A server that cannot be reached, a pool wait that runs out, a refused write and a check that gives no verdict (C36) are 503 `service_unavailable`; a job record the API cannot read is 500 `internal_error`. A path or method outside the contract gets 404 or 405 as Problem Details with no `code`, as in the in-memory implementation. | 7.2, 7.4, 7.5 |
| C42 | Health is outside the contract. `/healthz` is liveness and checks only that the process serves (it exists); `/readyz` is readiness and sends `PING` through the pool with a 1 s limit, answering 503 when Redis does not reply, so Kubernetes stops routing to an API that cannot reach its store without restarting it (R4, in part). It also looks for the consumer group and creates it when it is missing (C35); it looks first, because a full server refuses `XGROUP CREATE` even when the group exists. At startup the API runs one document check on a built-in PDF and exits with an error naming `API_CHECKER` if it fails. On SIGTERM it stops accepting connections and finishes the requests in flight. Logs are JSON lines through `tracing`, with the job ID on every line about a job (D24). Metrics wait for milestone 9. | 7.2, 7.3 |
| C43 | Configuration comes from `API_*` environment variables only, as `API_LISTEN_ADDR` already does: `API_REDIS_URL` (a password in the URL is used, ready for milestone 9's authentication), `API_REDIS_POOL_SIZE`, `API_REDIS_POOL_TIMEOUT` (the longest wait for a connection, default 5 s), `API_MAX_SUBMISSIONS` (submissions read at once, default 32), `API_BODY_TIMEOUT` (the longest a submission's body may take to arrive, default 60 s), `API_KEY_PREFIX`, `API_JOB_TTL`, `API_PAGE_LIMIT`, `API_CHECK_TIMEOUT`, `API_MAX_CHECKS`, `API_CHECKER` (the checker's program, by default `slm-ocr-check-document` found on `PATH`). Every value is checked at startup, and a bad one stops the process with a message naming the variable. Amended on 2026-12-24 in the review of pull request #97, which adds two: `API_BODY_IDLE_TIMEOUT` (the longest a submission's body may go without any more of it arriving, default 10 s; then it is treated as one cut short, like one over `API_BODY_TIMEOUT`) and `API_SUBMISSION_WAIT` (the longest a submission waits for its turn under `API_MAX_SUBMISSIONS`, default 10 s; then 503 `service_unavailable`). Limits on connections and on the rate of requests stay with the gateway (milestone 12, D22). | 7.2, 7.3, 7.5 |
| C44 | Tests that need a server start Valkey from `compose.yaml`, under a profile, the way the Python tests start the simulator. CI sets `SLM_OCR_REQUIRE_VALKEY=1` in every job that runs those tests (the Rust job, and from 7.6 the Python job) and `SLM_OCR_REQUIRE_CHECKER=1` in the Rust job, which installs the locked Python environment for the checker, so those tests fail there instead of returning early; a test that returns early says why on standard error. No `testcontainers`: one way of starting services for both languages, and Dependabot already updates Compose images. | 7.2, 7.3, 7.4, 7.5 |
| C45 | The **stand-in worker** is Python, in `contract-suite/` (`python -m slm_ocr_contract.standin`), on `redis-py`. It does the worker's part of `docs/job-store.md` that a job's life needs and nothing more: it reads jobs through the consumer group, marks each `running`, ends it with the outcome given at startup after the delays given there, writing one of the example results as the in-memory implementation does (same options), deletes the document, and acknowledges and deletes the entry. No reclaiming, retries or dead-lettering: those are milestone 8's worker. | 7.6 |
| C46 | CI gets a `contract-api` job, required through `ci-ok`: Valkey started from `compose.yaml`, as the tests start it, so that its image is pinned in one place, the locked Python environment installed (the checker is in it), the API built once in release mode, and for each outcome one API and one stand-in worker on their own logical database (`redis://…/1` to `/3`) with delays, for the suite with `--require-unfinished --page-limit 500`, and three more pairs without delays (`/4` to `/6`) for Schemathesis. | 7.6 |
| C47 | `cargo deny check licenses` runs in CI's Rust job, with an allow-list that mirrors ADR 0005 and its amendments, so a new Rust dependency under another licence fails the build instead of relying on the pull request's licence note alone (owner question 8). `cargo-deny` is MIT OR Apache-2.0 and runs in CI only. | 7.2 |

### Questions for the owner

Answered by the owner on 2026-12-23: each as recommended. In particular: the job store's server is Valkey 9, and "Redis" in D7, D8 and ADR 0003 is read as the protocol and its data structures, which ADR 0008 (7.2) records (question 1); D8's "expiry on every key" is read as an expiry on every per-job key, with the streams bounded in other ways (question 2); and each milestone's release takes the next minor version in the order milestones close, with a title that names the milestone (question 9). Milestone 13 comes after both tracks.

1. **C31, Valkey instead of Redis.** Recommended: Valkey 9 (BSD-3-Clause, Linux Foundation; 9.2.2 released 2026-12-09), with ADR 0008 in 7.2 and a row in `docs/deviations.md` (V25), because Redis 7.4 onward (RSALv2/SSPLv1) and Redis 8 (adding AGPLv3) are outside ADR 0005, and the reference's own unpinned `redis:7-alpine` has drifted onto 7.4. The stream commands this project needs behaved the same on Valkey 9.2.2 and Redis 8.12.2 (below), and Valkey reports `redis_version:7.2.4`, which KEDA's `lagCount` (Redis 7 and later) accepts. The alternative is Redis 7.2, the last BSD-licensed line, an older branch than either. D7, D8 and ADR 0003 say "Redis"; recommended reading: the protocol and its data structures, recorded in the ADR, with no change to the decisions' text. If you prefer, D8's text can say "Redis-compatible store" instead.
2. **C33, "an expiry on every key".** D8 asks for an expiry on every key, but a stream with an expiry would, on expiring, take its pending jobs and its consumer group with it. Recommended: every per-job key expires; the two streams are bounded by deleting each entry when its job is acknowledged (the job stream) and by `MAXLEN ~` (the dead-letter stream), and the server by `maxmemory` with `noeviction`. Recorded in `docs/job-store.md` and in row V7. Changing D8's wording to "every per-job key" is your call; this breakdown does not do it.
3. **C38, a contract change in milestone 7.** The contract reserved `too_many_pages` and says no target returns it, and it sets no pixel limit; milestone 7's scope asks for validation by page count, and milestone 3 settled the pipeline's limits. Recommended: contract 1.1.0, a minor version (C12): a target may refuse a PDF with more pages than its limit as 422 `too_many_pages`, the value is the target's configuration (both targets default to 500), and an image over 89,478,485 pixels is `unreadable_document`. The alternative, keeping the contract as it is and letting the worker fail such jobs as `processing_failed`, leaves the scope item undone and gives a client a failed job where it could have had an immediate answer.
4. **C37, where PDFium comes from.** *Superseded on 2026-12-24 by option A (C37): the checker is Python and uses the pipeline's `pypdfium2`, so nothing in Rust binds PDFium.* Recommended: bind at run time to the `libpdfium` inside the `pypdfium2` wheel that `uv.lock` pins (161.0.8216.0 today). The API and the pipeline then cannot disagree about a PDF, and Dependabot's Python update moves both. The cost is a Rust binary that finds a file shipped in a Python wheel: `just` finds it in `.venv` for local work and CI, and milestone 9's image copies it out of the same wheel. Alternatives: `bblanchon/pdfium-binaries` (MIT build scripts, PDFium BSD-3-Clause) pinned by SHA-256, whose nearest builds are `chromium/8206` and `chromium/8218`, never exactly the pipeline's; or `lopdf` (MIT), pure Rust with no native library, which disagreed with PDFium on a malformed PDF and would put a second PDF parser's judgement in front of the pipeline's.
5. **C36, a process per check.** *Still a process per check; since 2026-12-24 it is a Python process (C37), so the costs below are the Rust probe's and the later option is a pool of warm checker processes.* Recommended, because a thread inside the API that never returns cannot be stopped, and a separate process keeps a fault in PDFium's C++ out of the API. Spawning on this Mac costs about 45 ms whatever the program (`/usr/bin/true` included), and binding PDFium about 10 ms more; Linux is expected to be much cheaper, and 7.3 measures it on CI's runner. If it is too slow there, a small pool of long-lived checkers that are killed and replaced on a time-out is the fallback, at the cost of more code.
6. **C36, what a time-out means.** Recommended: 422 `unreadable_document`, because a document that cannot be opened within the limit cannot be opened by this target, and the slot wait is excluded so a busy API does not refuse good documents. The alternative, 503, invites the client to send the same document again and again.
7. **C45, the stand-in worker in Python.** Recommended: Python in `contract-suite/`, so it reuses the in-memory implementation's outcomes and example results, and is written in the language milestone 8's worker will use, against the same `docs/job-store.md`. It adds `redis-py` (MIT, 8.2.1) to `contract-suite/` only. The alternative is a Rust test binary, which would leave the Python side of the layout untried until milestone 8.
8. **C47, cargo-deny.** Recommended: yes, licences only (not advisories, which would fail builds on news unrelated to a change). The dependency tree of this milestone was checked by hand (below) and is all permissive, but nothing stops the next one.
9. **Versions across two tracks.** Both tracks end their milestones with a release, and `release.yml` requires the tag to equal the version of both `core/` and `services/api/`. Recommended: a milestone's release takes the next minor version in the order milestones close, whichever track they are on, so whichever of milestones 4 and 7 closes first is `v0.4.0`; the release's title names its milestone (`release.yml` titles a release with the bare tag today; #84 changes that, before either milestone 4 or 7 closes), the notes list everything merged since the previous tag, from both tracks, and the packages keep sharing one version. Version numbers then stop matching milestone numbers, as they have so far. The alternatives, numbering by milestone (a `v0.7.0` before `v0.4.0` would make tags run backwards, and `git-cliff` reads the latest tag) or a version line per package (a change to `release.yml` and `CONTRIBUTING.md`), cost more than they give.
10. **Retention.** The contract does not fix how long a job is kept. Recommended: 24 hours after submission for a job that has not finished, and 24 hours after it finishes for its record and result (the worker's reset, milestone 8), both configurable; documented in `docs/api.md`, not in the contract.

---

## 7.0 Write the milestone 7 task breakdown

**Do**
- This file, after the checks below.
- Rows V25 (the job store's server) and V26 (health) in `docs/deviations.md`, planned, because agreeing this file settles them (D34).
- Amend the paragraph on breakdowns in `plans/02-milestones.md`, and what `CONTRIBUTING.md` and `CLAUDE.md` say about the current milestone, so that two milestones may be current at once, one on each track, each with its own breakdown agreed by the owner; record the tracks and that the owner agreed them on 2026-12-23.
- Open one issue per task 7.1–7.7 under milestone 7, each with its acceptance criteria, once the owner agrees the breakdown.

**Accept when**
- The owner has agreed this file, including C31–C47 and the answers to the questions above.
- Every scope item and the exit evidence in `plans/02-milestones.md` section 7 is covered by a task's acceptance criteria: an Axum service implementing the contract (7.4, 7.5, 7.6), Redis Streams for job delivery (7.2, 7.5), the storage interface with its Redis backend (7.2), pooled connections (7.2), input validation by file signature, size and page count (7.1, 7.3, 7.5), health checks that reflect Redis (7.2); R3 (7.2, 7.5), R4 in part (7.2), R5 (7.2, 7.4), R6 (7.2), R7 (7.3, 7.5); the suite passing against the API with a stand-in worker (7.6) and a status read shown not to touch the payload (7.4).
- Each task has an issue under milestone 7.

## The document check (done 2026-12-23)

This check and "The image check" judged documents with Rust libraries. They informed the decision of 2026-12-24 (C37): the API now runs the pipeline's own code, so neither the libraries tried here nor a Rust binding to PDFium is used. The figures stand as measured.

The contract's fixtures were judged on an Apple M6 (macOS 27.2, Rust 1.100.1) by a probe binary with `lopdf` 0.48.0, `image` 0.25.10 (PNG and JPEG decoders only) and `pdfium-render` 0.9.8 bound to the `libpdfium.dylib` of `pypdfium2` 5.16.0 (PDFium 161.0.8216.0, 8,107,200 bytes) from the project's `.venv`.

| Fixture | Contract's verdict | `lopdf` | PDFium (pipeline's build) | `image` |
|---|---|---|---|---|
| `one-page.pdf`, `two-page-text.pdf` | accepted | 1, 2 pages | 1, 2 pages | — |
| `encrypted-owner-only.pdf` (AES-256, owner password) | accepted | 1 page | 1 page | — |
| `encrypted.pdf` (RC4-128, user password) | 422 | decryption error | `PasswordError` | — |
| `no-structure.pdf` | 422 | no cross-reference table | `FormatError` | — |
| `image.png`, `image.jpg`, `png-named.pdf` | accepted | — | — | 32 × 32, decodes |
| `truncated.png` | 422 | — | — | header reads, pixels fail ("unexpected end of file") |
| `truncated.jpg` | 422 | — | — | header fails ("Not enough bytes") |

- Every verdict matches the contract suite's expectations. Each check took under 5 ms.
- **Malformed PDFs.** On five small PDFs written by hand for this check and not committed, one intact and four malformed in different ways, PDFium through `pdfium-render`, `pypdfium2` in Python and `lopdf` agreed on four. On the fifth, `lopdf` counted 0 pages and PDFium, in both bindings, 2. Hence C37 as first agreed.
- **The cost of a process per check.** Over 50 runs each, spawning the probe and binding PDFium took 57 ms at the median (p90 96 ms), opening `one-page.pdf` as well 54 ms, and spawning `/usr/bin/true` 46 ms (p90 96 ms), all from Python's `subprocess` on this Mac. Spawning dominates, and is expected to be much cheaper on Linux; 7.3 measures it on CI.
- **Licences.** `pdfium-render` MIT OR Apache-2.0; `image` MIT OR Apache-2.0; `lopdf` MIT; PDFium and the libraries `pypdfium2` bundles were checked in milestone 3 (permissive throughout).

## The job-store check (done 2026-12-23)

Run with Docker 29.9 on the same Mac (`linux/arm64`) against `valkey/valkey:9` (Valkey 9.2.2, `sha256:4f4df4329a2987d49cc51196136f523cbba2f8bd331cca23a7d85ca058e2d28d`) and `redis:8` (Redis 8.12.2, `sha256:1a83f8503a70bf0197c8a1dbf96a12ade5954714e9170955cc6e9159431b7a71`), with `valkey-cli` or `redis-cli` inside the container. The two servers gave the same answers to everything below.

- **Group creation.** A second `XGROUP CREATE jobs workers 0 MKSTREAM` answers `BUSYGROUP Consumer Group name already exists`. A group created at `$` after an entry was added never receives that entry; a group created at `0` does. Hence C35.
- **Trimming loses jobs.** With a group that had read nothing, five `XADD trim MAXLEN 3 * …` left three entries, and the group then received only `j3`, `j4` and `j5`: `j1` and `j2` were gone without ever being delivered. Hence no `MAXLEN` on the job stream (C33).
- **Delivery and reclaiming.** After `XREADGROUP`, `XPENDING` showed the entry held by `w1`, delivered once; after an idle time, `XAUTOCLAIM jobs workers w2 500 0-0` moved it to `w2` and the count became 2. That count is what milestone 8 dead-letters on.
- **Acknowledging and deleting.** After `XACK` and `XDEL` of a delivered entry, `XINFO GROUPS` still reported `lag 1` for the one undelivered entry, and `pending 0`; after the second entry was delivered, `lag 0`. Deleting entries behind the group's last-delivered ID leaves its lag correct. This check deleted the oldest delivered entry only; deleting a newer one leaves the lag null (ADR 0003's amendment of 2026-12-24).
- **Dead-lettering atomically.** `MULTI`, `XADD jobs:dead * job_id C deliveries 4`, `XACK`, `XDEL`, `EXEC` moved the entry in one step. Both servers also have `XACKDEL` and `XDELEX`; they are newer than Redis 7.2 and are not relied on.
- **A status read does not touch the document.** With a 10,485,760-byte document under `slm-ocr:job:<id>:document` and the record under `slm-ocr:job:<id>`, both with `TTL 86400`, `MONITOR` saw five status reads as five `HGETALL slm-ocr:job:<id>` and nothing else; the server's `total_net_output_bytes` grew by about 3.3 KB over them, including the `INFO` and `OBJECT` replies around them; and `OBJECT IDLETIME` of the document key kept growing (0 s, then 2 s). This is how 7.4 shows the milestone's second exit evidence.
- **A full server refuses.** With `maxmemory 12mb` and the default policy, `noeviction`, a 10 MiB `SET` was answered `OOM command not allowed when used memory > 'maxmemory'.` and nothing was stored.
- **Connections.** A probe (`redis` 1.8.5, `deadpool-redis` 0.23.1) read a small hash 200 times, 2 ms apart, from Valkey on loopback through Docker Desktop. Idle: 0.40 ms at the median on one multiplexed `ConnectionManager`, 0.45 ms from a pool of 16. With four tasks writing 10 MiB values in a loop: 140 ms at the median (p99 269 ms) on the shared connection, 3.8 ms (p99 27 ms) from the pool. Hence C35.
- **Licences.** Redis's `LICENSE.txt`: "Starting with Redis 8 … (a) RSALv2; or (b) SSPLv1; or (c) AGPLv3 … Redis Open Source 7.2 and prior releases remain subject to the BSDv3 clause license". Valkey's `COPYING`: BSD-3-Clause. `redis:7-alpine`, the reference's tag, runs `Redis server v=7.4.12`. `redis` (redis-rs) BSD-3-Clause; `deadpool-redis` MIT OR Apache-2.0; `redis-py` MIT. Repositories of `redis-rs`, `deadpool`, `pdfium-render` and `lopdf` all had commits in the week before 2026-12-23.

## The multipart check (done 2026-12-23)

A probe Axum 0.8.9 server with `DefaultBodyLimit::max(10_551_296)` and the `Multipart` extractor, sent requests by `httpx` from the project's environment, on loopback:

| Request | Seen by the server |
|---|---|
| `document` part with `filename=""` | `file_name` is `Some("")`: a file part |
| `document` part without `filename` | `file_name` is `None`: a field |
| a 2 MiB field, then the document | both read, 2,097,152 and 5 bytes |
| a 10 MiB document | read, 10,485,760 bytes |
| a body cut before its closing boundary | error, "incomplete data", so 400 |
| `multipart/form-data` without a boundary | extractor rejected it, so 400 |
| bodies of 11,534,469 and 67,108,997 bytes | 413, and `httpx` read the answer in both cases |

So C39 holds on loopback. CI (7.6) is where the suite's own over-limit cases prove it against the real API.

<details>
<summary>Commands behind these checks (zsh on macOS; probes in a scratch directory)</summary>

The probe crate's dependencies, resolved with `cargo generate-lockfile` (188 packages; every licence in `cargo metadata` is permissive: MIT, Apache-2.0, BSD-3-Clause, ISC, Zlib, BSL-1.0, Unicode-3.0 and Unlicense, alone or as choices):

```toml
[dependencies]
axum = { version = "0.8.9", features = ["multipart"] }
tokio = { version = "1.55", features = ["macros", "rt-multi-thread", "net", "time", "process"] }
redis = { version = "1.8.5", default-features = false, features = ["tokio-comp", "connection-manager", "streams", "script"] }
deadpool-redis = { version = "0.23.1", default-features = false, features = ["rt_tokio_1"] }
lopdf = { version = "0.48.0", default-features = false }
image = { version = "0.25.10", default-features = false, features = ["png", "jpeg"] }
pdfium-render = { version = "0.9.8", default-features = false, features = ["pdfium_latest", "thread_safe"] }
uuid = { version = "1.30", features = ["v4", "v7"] }
jiff = { version = "1.1.1", default-features = false, features = ["std"] }
serde = { version = "1", features = ["derive"] }
serde_json = "1"
tower-http = { version = "0.7.1", features = ["limit", "trace"] }
thiserror = "2"
```

The fixture verdicts (`src/main.rs`, run as `probe <libpdfium> contracts/examples/documents/*`):

```rust
fn lopdf_verdict(bytes: &[u8]) -> String {
    match lopdf::Document::load_mem(bytes) {
        Err(e) => format!("unreadable ({e})"),
        Ok(mut doc) if doc.is_encrypted() => match doc.decrypt("") {
            Ok(()) => format!("opens with empty password, {} pages", doc.get_pages().len()),
            Err(e) => format!("needs password ({e})"),
        },
        Ok(doc) => format!("{} pages", doc.get_pages().len()),
    }
}

fn pdfium_verdict(pdfium: &pdfium_render::prelude::Pdfium, bytes: &[u8]) -> String {
    match pdfium.load_pdf_from_byte_slice(bytes, None) {
        Err(e) => format!("unreadable ({e:?})"),
        Ok(doc) => format!("{} pages", doc.pages().len()),
    }
}

fn image_verdict(bytes: &[u8]) -> String {
    let reader = || image::ImageReader::new(std::io::Cursor::new(bytes)).with_guessed_format().unwrap();
    match reader().into_dimensions() {
        Err(e) => format!("unreadable header ({e})"),
        Ok((w, h)) => match reader().decode() {
            Ok(_) => format!("{w}x{h} decodes"),
            Err(e) => format!("{w}x{h} unreadable ({e})"),
        },
    }
}
// main: bind with Pdfium::bind_to_library(<path>), then for each file pick the
// verdict by signature and print it with the elapsed time.
```

The spawn timing:

```bash
python3 - "$PROBE" "$LIBPDFIUM" <<'EOF'
import subprocess, sys, time, statistics
for label, args in [("spawn+bind only", sys.argv[1:]), ("spawn only", ["/usr/bin/true"])]:
    ts = []
    for _ in range(50):
        t = time.perf_counter(); subprocess.run(args, check=True, capture_output=True)
        ts.append(time.perf_counter() - t)
    ts.sort(); print(label, f"median {statistics.median(ts)*1000:.1f} ms, p90 {ts[44]*1000:.1f} ms")
EOF
```

The stream checks, run in each container as `docker exec <name> sh /check/streams-check.sh` (`cli` is `valkey-cli` or `redis-cli`, `c` prints a command and runs it):

```sh
c XGROUP CREATE jobs workers 0 MKSTREAM; c XGROUP CREATE jobs workers 0 MKSTREAM
c XADD early '*' job_id e1; c XGROUP CREATE early g '$'; c XREADGROUP GROUP g w COUNT 10 STREAMS early '>'
c XGROUP CREATE early g0 0; c XREADGROUP GROUP g0 w COUNT 10 STREAMS early '>'
c XGROUP CREATE trim g 0 MKSTREAM
for i in 1 2 3 4 5; do cli XADD trim MAXLEN 3 '*' job_id j$i; done
c XLEN trim; c XREADGROUP GROUP g w COUNT 10 STREAMS trim '>'
c XADD jobs '*' job_id A; c XADD jobs '*' job_id B
c XREADGROUP GROUP workers w1 COUNT 1 STREAMS jobs '>'; c XPENDING jobs workers - + 10
sleep 1; c XAUTOCLAIM jobs workers w2 500 0-0 COUNT 10; c XPENDING jobs workers - + 10
ID=$(cli XPENDING jobs workers - + 1 | head -1); c XACK jobs workers $ID; c XDEL jobs $ID
c XINFO GROUPS jobs; c XLEN jobs
c COMMAND INFO XACKDEL; c COMMAND INFO XDELEX
c XADD jobs '*' job_id C; c XREADGROUP GROUP workers w1 COUNT 10 STREAMS jobs '>'
P=$(cli XPENDING jobs workers - + 10 | sed -n 1p)
printf 'MULTI\nXADD jobs:dead * job_id C deliveries 4\nXACK jobs workers %s\nXDEL jobs %s\nEXEC\n' "$P" "$P" | cli
c XRANGE jobs:dead - +; c XINFO GROUPS jobs
```

The payload check (`J` is a job ID):

```sh
head -c 10485760 /dev/urandom > /tmp/doc
cli -x SET slm-ocr:job:$J:document < /tmp/doc
printf 'MULTI\nEXPIRE slm-ocr:job:%s:document 86400\nHSET slm-ocr:job:%s status queued created_at 2026-12-23T22:50:00.000Z\nEXPIRE slm-ocr:job:%s 86400\nXADD slm-ocr:jobs * job_id %s\nEXEC\n' $J $J $J $J | cli
cli MONITOR > /tmp/monitor.out & MP=$!
B0=$(cli INFO stats | grep total_net_output_bytes | tr -d '\r' | cut -d: -f2); I0=$(cli OBJECT IDLETIME slm-ocr:job:$J:document)
sleep 2; for i in 1 2 3 4 5; do cli HGETALL slm-ocr:job:$J >/dev/null; done
B1=$(cli INFO stats | grep total_net_output_bytes | tr -d '\r' | cut -d: -f2); I1=$(cli OBJECT IDLETIME slm-ocr:job:$J:document)
kill $MP; echo "$((B1-B0)) bytes; idle ${I0}s then ${I1}s"; cat /tmp/monitor.out
cli CONFIG SET maxmemory 12mb; cli -x SET doc1 < /tmp/doc
```

The connection probe (`src/bin/hol.rs`), against `docker run -p 127.0.0.1:16399:6379 valkey/valkey:9`: for each of "idle" and "four writers", it starts that many tasks that `SET` a 10 MiB value in a loop, then times 200 `HGETALL` calls 2 ms apart, once with every command on clones of one `redis::aio::ConnectionManager` and once with every command on a connection from `deadpool_redis::Config::from_url(..).builder()?.max_size(16)`, and prints p50, p90, p99 and the maximum.

The multipart probe (`src/bin/multipart.rs`) answers each request with the name, `file_name` and length of every part, mapping a `MultipartRejection` to 400 and a `MultipartError` to its own status; the client builds each body by hand and posts it with `httpx.Client(timeout=30)`.

</details>

---

## The image check (done 2026-12-23, in review)

This check led to the decision of 2026-12-24 (C37): a Rust check could be made close to the pipeline's but not the same, so the API now runs the pipeline's own code. The checker described here was not built.

The first check used only the contract's fixtures, whose truncated JPEG is cut inside its header. Images made with Pillow for this check, and not committed, were then judged by the pipeline's `open_document`, by `image` 0.25.10 and by `zune-jpeg` 0.5.19 (MIT OR Apache-2.0 OR Zlib) on the same Mac.

- **`image` accepts a truncated JPEG.** It builds `zune-jpeg` with strict mode off. An 800 × 800 noise JPEG, baseline and progressive, cut to half its bytes and again with only the end-of-image marker removed, decoded without an error all four times; `open_document` refuses all four.
- **`zune-jpeg` in strict mode refuses those four** and accepts the contract's and the pipeline's JPEGs, CMYK and EXIF-rotated ones among them. Hence C37 as amended then.
- **Default limits refuse good images.** `image` answers "Memory limit exceeded" for a 16-bit RGBA PNG of 9,459 × 9,459, and `zune-jpeg` refuses a JPEG 16,385 pixels wide.
- **Where the checker and the pipeline differ.** The checker is stricter on a baseline JPEG cut mid-scan and then closed with an end-of-image marker, on a JPEG with stray bytes between its header segments, and on a PNG whose end chunk is missing: `open_document` accepts all three. Of 24,227 damaged copies of five 64 × 64 JPEGs (every truncation, the same closed with a marker at every seventh byte, and 3,000 random byte changes), the checker refused 1,909 that the pipeline accepted and accepted one that the pipeline refused; such a job would be accepted and then fail in the worker. Truncations with no marker added account for two of the 1,909.
- **Memory.** On Linux (`rust:1.100-slim`, `linux/arm64`, the address space capped with `ulimit -v`), decoding fitted under 1 GiB for 16-bit RGBA PNGs of 9,459 × 9,459, 16,385 × 5,461 and 8 × 11,184,810 and for progressive CMYK JPEGs of 9,459 × 9,459 and 16,385 × 5,461. A 16-bit RGBA PNG of 11,184,810 × 8, whose rows are very long, failed at 1 GiB and at 1.5 GiB and fitted under 2 GiB. Hence C36's default, checked again for the Python checker below. The slowest of these decodes took 3.2 s.

<details>
<summary>Commands behind this check</summary>

The probe's dependencies are `image = { version = "=0.25.10", default-features = false, features = ["png", "jpeg"] }`, `zune-jpeg = "=0.5.19"` and `zune-core = "=0.5.6"`; the pipeline's side is `open_document` with Pillow 13.0.0, from the project's `.venv`. The two verdicts of the checker:

```rust
fn zune(bytes: &[u8]) -> Result<(), String> {
    let options = DecoderOptions::default()
        .set_strict_mode(true)
        .set_max_width(65_535)
        .set_max_height(65_535);
    let mut decoder = JpegDecoder::new_with_options(ZCursor::new(bytes), options);
    decoder.decode_headers().map_err(|e| format!("{e:?}"))?;
    let (width, height) = decoder.dimensions().ok_or("no dimensions")?;
    if width as u64 * height as u64 > 89_478_485 {
        return Err("over the pixel limit".into());
    }
    decoder.decode().map(drop).map_err(|e| format!("{e:?}"))
}

fn png(bytes: &[u8]) -> Result<(), image::ImageError> {
    let mut reader = image::ImageReader::new(std::io::Cursor::new(bytes)).with_guessed_format()?;
    let mut limits = image::Limits::default();
    limits.max_alloc = Some(89_478_485 * 8 + (64 << 20));
    reader.limits(limits);
    reader.decode().map(drop)
}
```

The damaged JPEGs, compared one by one between `zune` and `open_document`:

```python
import io, random
from PIL import Image

random.seed(7)
noise = Image.frombytes("RGB", (64, 64), random.randbytes(64 * 64 * 3))

def jpg(image, **options):
    out = io.BytesIO()
    image.save(out, "JPEG", **options)
    return out.getvalue()

bases = [jpg(noise), jpg(noise, progressive=True), jpg(noise, restart_marker_blocks=3),
         jpg(noise.convert("L")), jpg(noise.convert("CMYK"), progressive=True)]
damaged = []
for data in bases:
    damaged += [data[:n] for n in range(3, len(data))]
    damaged += [data[:n] + b"\xff\xd9" for n in range(3, len(data) - 2, 7)]
    for _ in range(600):
        copy = bytearray(data)
        for _ in range(random.choice([1, 1, 2, 4])):
            at, change = random.randrange(3, len(copy)), random.choice("fdi")
            if change == "f":
                copy[at] ^= 1 << random.randrange(8)
            elif change == "d":
                del copy[at]
            else:
                copy.insert(at, random.randrange(256))
        damaged.append(bytes(copy))
```

The large images hold one colour, so that each is a small file: the JPEGs saved by Pillow (`progressive=True`, `subsampling=0`), the 16-bit PNGs written chunk by chunk with `zlib`. Each was decoded in the container as `(ulimit -v <KiB>; probe <file>)`, at 1,048,576, then 1,572,864, then 2,097,152 KiB until it succeeded.

</details>

---

## The checker's start-up and memory (done 2026-12-24)

For the decision in C37. Apple M6, macOS 27.2.1, Python 3.12.16, Pillow 13.0.0, pypdfium2 5.16.0 (PDFium 161.0.8216.0), pydantic 2.14.4, from the project's `.venv`; and on Linux, `python:3.12-slim` (`sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`, `linux/arm64`, Docker 29.9 on the same Mac) with the same three packages. The checker is not written yet, so each figure is for the calls it will make, run with `python -c`.

| Process, from spawn to exit | macOS, median | Linux, median (p90) |
|---|---|---|
| `python -c pass` | 10–16 ms | 11 ms (15 ms) |
| `import slm_ocr.pipeline.documents` | 96–154 ms | 118 ms (176 ms) |
| the same, then `open_document` on `one-page.pdf` | 109–142 ms | — |
| `import slm_ocr.pipeline.cli`, what a subcommand of `slm-ocr` would load | 162–248 ms | — |
| `import slm_ocr.pipeline.documents`, with no compiled bytecode to use | 387–646 ms | 469 ms (518 ms) |

- **Start-up.** macOS figures are the range of the medians of six runs of 50 (10 for the last row), on a Mac busy with other work (load average 10 to 35); Linux figures are one run of the same. So a check of a small document takes 0.11 to 0.14 s here, on every submission, against 54 ms for the Rust probe of "The document check". The time is the imports, not the document.
- **Compiled bytecode.** Without it, every check compiles the modules again, several times slower. Milestone 9's image has to hold the compiled bytecode of the environment.
- **Memory.** On Linux, with the address space capped with `ulimit -v`, images at the pixel limit fitted under 1.5 GiB, except a 16-bit RGBA PNG of 8 × 11,184,810, which needed 2 GiB (peak resident memory 1.75 GiB). So C36's default of 2 GiB holds for the checker. The others tried were 16-bit RGBA PNGs of 9,459 × 9,459, 16,385 × 5,461 and 11,184,810 × 8, a progressive CMYK JPEG of 9,459 × 9,459 and a 16-bit greyscale PNG with a transparent grey of 9,459 × 9,459. An import alone peaks at 38 MiB resident (41 MiB on macOS).
- **A refused allocation is not a signal.** Under 1 GiB the PNGs that did not fit raised `MemoryError`, and the CMYK JPEG was answered `unreadable_document` by `open_document` itself. Hence C36's rule that a `MemoryError` is a verdict.
- **Time.** The slowest was the 16-bit greyscale PNG with a transparent grey, 6 s in the container against the default limit of 10 s; every other took under 2.5 s. A server much slower than this Mac could refuse it where the pipeline, which has no time limit, accepts it (C37). 7.3 measures it on CI's runner. *Since 2026-12-24 that figure is out of date: #96 converts such an image without the Python loop that took most of the time. 7.3's figures from CI's runner, one check at a time and several at once, are in pull request #94.*

<details>
<summary>Commands behind this check</summary>

On macOS, with `PY` the `.venv`'s interpreter; each case runs once to warm the file cache, then is timed. "No compiled bytecode" is `PYTHONPYCACHEPREFIX` set to an empty directory with `PYTHONDONTWRITEBYTECODE=1`.

```python
import statistics, subprocess, sys, time

def median_ms(code, stdin=None, env=None, n=50):
    times = []
    for run in range(n + 1):
        start = time.perf_counter()
        subprocess.run([sys.executable, "-c", code], input=stdin, env=env,
                       check=True, capture_output=True)
        if run:
            times.append(time.perf_counter() - start)
    return statistics.median(times) * 1000
```

```python
# the check of one-page.pdf, with the document on standard input
import sys
from slm_ocr.pipeline.documents import open_document
print(len(open_document(sys.stdin.buffer.read()).pages))
```

On Linux the same, in the container, after `python -m compileall` on the sources and the standard library. The large images hold one colour, so that each is a small file: the PNGs written chunk by chunk with `zlib`, the JPEG saved by Pillow (`progressive=True`, `subsampling=0`). Each was opened as `(ulimit -v <KiB>; python check.py <file>)` at 1,048,576, then 1,572,864, then 2,097,152 KiB until accepted, where `check.py` calls `open_document` and prints the verdict, the time and `ru_maxrss`.

</details>

---

## 7.1 Page and pixel limits in the contract

**Do**
- `contracts/openapi.yaml` 1.1.0, as C38 sets out: `too_many_pages` is no longer reserved; a target may refuse a PDF with more pages than its page limit, whose value is the target's configuration; `unreadable_document` also covers an image of more than 89,478,485 pixels; both are judged where the "can be opened" check stands in the order. The same in `contracts/README.md`, whose versioning policy ("The HTTP interface") also gains the line that a new limit refusing documents an earlier version accepted raises the minor version. No new code, field or status.
- The in-memory implementation applies a page limit (`--page-limit`, default 500, counted with pypdf) and the pixel limit, from the image's header before decoding.
- The contract suite's `--page-limit N`: when given, a PDF of N pages is accepted and one of N + 1 pages is 422 `too_many_pages`; when not given, those tests are skipped with the reason. An image one pixel over the limit, small as a file, is 422 `unreadable_document`, and one exactly at it is accepted. The PDFs and the image are made by the suite, not committed.
- `core/tests/test_openapi.py`: `too_many_pages` is an example like the others, with a new `examples/http/problem-too-many-pages.json`.
- CI's `contract` job passes `--page-limit 500`. `docs/contract.md` documents the option.
- Update row V18: the page and pixel limits are part of the contract.

**Accept when**
- `info.version` is 1.1.0; no member, code or status is removed or renamed, which the pull request shows from the diff; and the versioning policy in `contracts/README.md` says that a new limit refusing documents raises the minor version.
- Against the in-memory implementation, a 500-page PDF is accepted, a 501-page PDF is 422 `too_many_pages`, an image of 1,026 × 87,211 pixels (89,478,486, one over the limit) is 422 `unreadable_document` and one of 16,385 × 5,461 (89,478,485, the limit) is accepted; each response validates against the document.
- Without `--page-limit`, the page tests are reported as skipped with their reason.
- `test_openapi.py` passes with `too_many_pages` among the codes shown in examples.
- CI's `contract` job is green with the new option; `just check` passes; row V18 is updated, and every relative link in the changed documents resolves.

## 7.2 The job store: layout, server and connections

**Do**
- `docs/job-store.md`, as C32 and C33 set out: every key, its type and its expiry; every field of a job record, its format and which side writes it; the stream, its consumer group, the dead-letter stream and how each is bounded; the transitions a worker may make and the rule that a finished job never changes; that delivery is at least once (ADR 0003), so a worker that is handed a finished job acknowledges and drops it; what a worker does when a job's record or document has expired; and who creates the consumer group, and who creates it again when the server comes back empty (the API and the worker at startup, and the API's `/readyz` when it finds it missing).
- `valkey` in `compose.yaml` under a profile, pinned by tag and index digest, started with `--maxmemory` (default 512 MiB, set by an environment variable) and `--maxmemory-policy noeviction` (C33), and `just valkey` to run it. ADR 0008 for C31. Add Valkey to `.github/dependabot.yml` if the profile keeps it out of the existing `docker-compose` entry.
- In `services/api`: `config` (C43), with the existing `API_LISTEN_ADDR` handling folded in; `problem` (C41); the `deadpool-redis` pool (C35); the job record type with its conversion to and from the hash; the storage interface and its Redis backend (C34); creating the consumer group at startup; `/readyz`, which also creates the group again when it is missing (C42); JSON logs; graceful shutdown on SIGTERM.
- The test support of C44: a helper that starts Valkey from `compose.yaml` on a free port, waits for it, and tears it down, failing under `SLM_OCR_REQUIRE_VALKEY=1` when Docker is missing.
- `cargo deny check licenses` in CI's Rust job with a `deny.toml` (C47).
- New dependencies of `slm-ocr-api`: `redis` (BSD-3-Clause), `deadpool-redis` (MIT OR Apache-2.0), `serde` and `serde_json` (MIT OR Apache-2.0), `thiserror` (MIT OR Apache-2.0), `tracing` and `tracing-subscriber` (MIT), `jiff` (Unlicense OR MIT), `uuid` (Apache-2.0 OR MIT), with the licence check of the whole tree recorded in the pull request.
- `docs/api.md`: what the API is, its configuration, and how to run it against `just valkey`. Add `just valkey` to `CONTRIBUTING.md`. Add the terms **job store** and **stand-in worker** to `GLOSSARY.md`.
- Move rows V25 (the server) to in place for local work and CI, planned for the cluster (milestone 9), and V26 (health) to in place. Update V7: the storage interface and the expiry are in place, D8's expiry being one on every per-job key (question 2), and the status read follows in 7.4.

**Accept when**
- Against a real Valkey: a document put through the interface reads back byte for byte, has an expiry no longer than the configured one, and a document of 10 MiB + 1 byte is refused by the backend; the stored value's length equals the document's, so no encoding is added.
- A job record written and read back is equal field by field, and has an expiry; a record with an unknown status, or without `created_at`, reads as an error, not as a job.
- Starting the API twice against one server succeeds both times, and the group exists once; starting it against a server that already holds stream entries leaves those entries deliverable to the group.
- `/readyz` answers 200 with Valkey up and 503 within 2 s after Valkey is stopped, while `/healthz` keeps answering 200; after Valkey is started again, `/readyz` returns to 200 without restarting the API.
- After the server's data is lost (`FLUSHALL` in the test), an entry is added to the stream and `/readyz` is called: the group exists again, without restarting the API, and delivers that entry.
- The Compose `valkey` service reports the policy `noeviction` and a `maxmemory` above zero; started with a small limit, it refuses a write over it, which the API maps to 503, and the keys written before are still there.
- With the pool size at 4, after 200 store operations run 20 at a time, the server's `total_connections_received` has grown by no more than 4 (read over a connection opened before them).
- With the pool's wait set short and every connection held, a store operation fails with the error the API maps to 503.
- Each `API_*` variable with an invalid value stops the API with a message naming it; a test covers each.
- SIGTERM sent while a slow request is in flight: the request completes and the process exits 0.
- A log line about a job is one JSON object holding its `job_id`.
- `docs/job-store.md` names every key the code uses, which a test checks by reading the document's key list; ADR 0008 exists; rows V7, V25 and V26 are updated, and every relative link in the changed documents resolves.
- `just check` passes, with clippy's pedantic lints and no `unsafe`; CI's Rust job runs the Valkey tests with `SLM_OCR_REQUIRE_VALKEY=1`.

## 7.3 Document checks in a bounded process

**Do**
- `core/src/slm_ocr/pipeline/check_document.py`, installed by a new script `slm-ocr-check-document` in `core/pyproject.toml`: takes the page limit and the caps of C36 as options; before reading, caps its CPU time and, on Linux, its address space; reads one document on standard input; calls `open_document` (C37); and writes one JSON verdict to standard output and nothing else, `accepted` with the page count, or the contract's code with a message. A `MemoryError` is the verdict `unreadable_document`. Any other error ends it without a verdict. It imports what `documents` imports and no more.
- In the API, `checks`: runs the program `API_CHECKER` under C36's rules (a slot from a semaphore, then the time limit from the moment it starts, `kill_on_drop`) and returns a verdict or an error for every way it can end: a verdict, a time-out, a death by signal, an exit without a verdict, an answer that is not a verdict, a failure to start. The last three are the error that `problem` answers as 503. The check runs on a built-in PDF at startup (C42).
- `just` runs the Rust tests through `uv run --locked`, which puts the checker on `PATH`; CI's Rust job installs uv and the locked Python environment (C44).
- A table of verdicts, `services/api/tests/verdicts.json`: every document in `contracts/examples/documents/` and `core/tests/documents/`, with the contract's verdict and, when accepted, its page count. A Rust test runs the real checker through `checks` on each; a test in `core/tests/` holds `open_document` to the same table. Both run the same code, so the table has one verdict for each document.
- Add to `core/tests/documents/`, and so to the table, made by `core/scripts/make_documents.py`: a JPEG cut mid-scan and one with only its end-of-image marker removed, each baseline and progressive, which are refused; and the three damaged images that the Rust check of "The image check" judged differently (a JPEG cut mid-scan and closed with the marker, a JPEG with stray bytes between header segments, a PNG without its end chunk), which the pipeline accepts.
- Measure on CI's runner the cost of one check of `one-page.pdf` (spawn, start Python, import, open), 50 times, and the time of the slowest image of **Accept when**, and record both in the pull request.
- No new dependency: the checker uses the standard library and the pipeline's own dependencies, and the API adds only `tokio`'s `process`, `io-util` and `time` features.

**Accept when**
- The checker, run through the API's `checks`, gives every document in the table its verdict and page count, and the pipeline's `open_document` gives the same for every one, with no exception listed; both tests run in CI.
- A JPEG cut mid-scan and a JPEG with only its end-of-image marker removed, each baseline and progressive, are `unreadable_document` to both.
- A PDF of 500 pages is accepted and one of 501 is `too_many_pages`, with the limit configurable.
- An image of 16,385 × 5,461 pixels (89,478,485) is accepted, as a PNG and as a JPEG; a PNG of 1,026 × 87,211 (89,478,486) is `unreadable_document`; and one of 9,460 × 9,459 is refused without its pixels being decoded (a test in `core/tests/` reads the checker's peak memory with `os.wait4` and finds it under 128 MiB).
- The worst cases are accepted within the default time limit and, on Linux, the default address-space cap: 16-bit RGBA PNGs of 9,459 × 9,459, 11,184,810 × 8 and 8 × 11,184,810, a progressive CMYK JPEG of 9,459 × 9,459 and a 16-bit greyscale PNG with a transparent grey of 9,459 × 9,459.
- With `API_CHECK_TIMEOUT` short and the checker replaced in the test by a program that never ends, the check returns `unreadable_document` within the limit plus 1 s, and the child process no longer exists afterwards; replaced by one that SIGXCPU or a crash ends, it returns `unreadable_document`, and by one that another signal ends, the error that `problem` answers as 503 (C36, as refined in the review of pull request #94); with a path that cannot be executed, a program that exits without a verdict and one that answers something else, it returns the error that `problem` answers as 503.
- On Linux, a checker given an address-space cap below what a test image needs ends in `unreadable_document`.
- With `API_MAX_CHECKS` at 1 and a slow checker, a second check waits for the first, and its time limit starts only when it starts.
- With an `API_CHECKER` that cannot be executed, or gives no verdict on the built-in PDF, the API exits at startup with a message naming the variable.
- Nothing in the API process itself links or opens a document parser: `cargo tree -p slm-ocr-api -e normal` contains no `pdfium-render`, `image`, `zune-jpeg` or `lopdf`, which a CI step checks.
- The CI measurements are in the pull request; `just check` passes.

## 7.4 Reading a job

**Do**
- `GET /v1/jobs/{job_id}`: one `HGETALL` of the job record (C32), shaped into the contract's `Job`, with absent members left out; `GET /v1/jobs/{job_id}/result`: the record's status, then the result's bytes passed through unchanged as `application/json`; the errors of C41 and the contract's 404 and 409 codes.
- An ID that does not match the contract's pattern is 404 `job_not_found` without a call to the store.
- The test of the milestone's second exit evidence, against a real Valkey: a job with a 10 MiB document, polled through `GET /v1/jobs/{job_id}`, with `MONITOR` on a second connection and the server's `total_net_output_bytes` read before and after (as in "The job-store check").
- Move row V7 to in place.

**Accept when**
- For a record in each of the five states, written as `docs/job-store.md` describes, the status read validates against the contract and has exactly the members that apply; a failed job carries `processing_failed` and its message.
- The result read answers 200 with the stored bytes unchanged for `succeeded` and `partial`, 409 `job_not_finished` for `queued` and `running`, 409 `job_failed` for `failed`, and 404 `job_not_found` for an unknown or expired job and for a finished job whose result key has expired.
- During 20 status reads of a job whose 10 MiB document is stored, `MONITOR` shows no command naming the document key or the result key, and the server sends fewer than 20 KB in all; the test asserts both, and the pull request shows its output. This is the milestone's second exit evidence.
- With Valkey stopped, both reads answer 503 `service_unavailable` as Problem Details; with a corrupt record, 500 `internal_error`, and the log line holds the job ID.
- `just check` passes; row V7 reads "In place (milestone 7)", and every relative link in the changed documents resolves.

## 7.5 Submitting a document

**Do**
- `POST /v1/jobs` as C39 sets out, with the check of 7.3 and the writes of C34: the document through the storage interface, then the record (`status` `queued`, `created_at`) and the stream entry in one transaction, each per-job key with its expiry; 202 with `{job_id, status}` and the `Location` of C40.
- A bound on submissions read at once (`tower`'s concurrency limit, `API_MAX_SUBMISSIONS`), so that memory held by request bodies is bounded at about the limit times 10.06 MiB. A body that has not arrived within `API_BODY_TIMEOUT` is treated as one cut short (400 `missing_document`), so that a stalled upload cannot hold a slot.
- Errors: the contract's 400, 413, 415 and 422; a refused write, an unreachable server or a pool wait that runs out is 503, and leaves no record and no stream entry.
- `just serve-api`: builds and runs the API through `uv run --locked`, so that the checker is on `PATH`.
- `tower` (MIT), a development dependency today, becomes a dependency of the API, with its `limit` feature; `tokio` gains its `time` feature if it does not have it by then.
- Update V6 (the API adds each job to a stream read through a consumer group; the worker and autoscaling follow in milestones 8 and 9) and V18 (the Rust API serves submission).

**Accept when**
- Every submission case of the contract suite, run as Rust integration tests over HTTP against a real Valkey, gets the suite's answer: the accepted fixtures, the type judged by content, the owner-password PDF, other fields ignored, exactly 10 MiB accepted, a body of 10 MiB + 64 KiB judged on its document, over 10 MiB refused (including a body over the allowance, answered 413 with the client able to read the answer), the unsupported and unreadable fixtures, the seven missing-document cases and the six multiple-document cases.
- After an accepted submission, the store holds exactly the document (its length equal to the document's), the record and one stream entry naming the job, and each per-job key has an expiry; after a submission refused with a 4xx, it holds none of them.
- With the server set to refuse writes (`maxmemory` below what the document needs), the answer is 503 `service_unavailable` and no record or stream entry exists; a document written before a failure is left to expire (C34).
- With `API_MAX_SUBMISSIONS` at 1, the body of a second submission is not read until the first has been answered.
- A submission whose body stops arriving is answered 400 `missing_document` once `API_BODY_TIMEOUT` has passed, and the next one is then read.
- `Location` resolves against the request's URL to the job's status URL, with and without a path prefix in front of the API (a test resolves it both ways).
- Two submissions get two different job IDs, each matching the contract's pattern.
- `just check` passes; rows V6 and V18 are updated, and every relative link in the changed documents resolves.

## 7.6 The stand-in worker and the contract suite against the API

**Do**
- `slm_ocr_contract.standin`, as C45 sets out, with the in-memory implementation's options (`--outcome`, `--delay-before-running`, `--delay-before-end`) and `--redis-url`, following `docs/job-store.md`. `just standin-worker`.
- The `contract-api` job of C46 in `.github/workflows/ci.yml`, with Valkey started from `compose.yaml`, the API's and stand-in workers' logs shown at the end, and `ci-ok` needing it. CI's Python job sets `SLM_OCR_REQUIRE_VALKEY=1`, so the stand-in worker's tests cannot be skipped there.
- Run the suite locally on this Mac against the API, the stand-in worker and `just valkey`, once for each outcome, and put the output in the pull request: the milestone's first exit evidence.
- `docs/contract.md`: running the suite against the Rust API with the stand-in worker. `CONTRIBUTING.md`: the new recipes and CI job. Update row V1: the suite now runs against the Rust API.
- New dependency of `contract-suite/`: `redis` (redis-py, MIT), with the licence check recorded in the pull request.

**Accept when**
- In CI, the contract suite passes against the API with the stand-in worker for each of `succeeded`, `partial` and `failed`, with `--require-unfinished` and `--page-limit 500`, and Schemathesis passes against it for each outcome; the pull request links the run.
- The same three suite runs pass locally, and their output is in the pull request.
- Unit tests of the stand-in worker, against a real Valkey: a job goes `queued` → `running` → its outcome with the timestamps `docs/job-store.md` requires; afterwards its document is gone, its entry is acknowledged and deleted, and its record and result have an expiry; a stream entry whose record has expired is acknowledged and dropped. CI's Python job runs them with `SLM_OCR_REQUIRE_VALKEY=1`.
- `just check` passes; row V1 is updated, and every relative link in the changed documents resolves.

## 7.7 Close the milestone

**Do**
- Check every deviation this milestone introduced or changed has its row, with its status current (D29, D34): V1, V6, V7 and V18 updated; V25 (the server) and V26 (health) in place.
- Update the README's status and link `docs/api.md` and `docs/job-store.md`.
- Mark this file's tasks done, then set the version in `core/pyproject.toml` and `services/api/Cargo.toml` to the next minor version (question 9: `0.4.0` if milestone 4 has not closed first) and update `uv.lock` and `Cargo.lock`, following `CONTRIBUTING.md`'s release steps. `contract-suite/` stays at `0.0.0`.
- The release's title names its milestone (question 9) through #84, which is done on its own before milestone 4 or 7 closes, so it has merged before this milestone's tag.

**Accept when**
- Milestone 7 has no open issues other than this one, which the pull request closes.
- `just release-notes` lists the milestone's changes.
- After the owner merges and tags, the release exists with generated notes, and its title names milestone 7 (#84).
