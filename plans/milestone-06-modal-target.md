# Milestone 6: Modal target — task breakdown

| | |
|---|---|
| Version | v1 — 2026-12-25 (for the owner's sign-off in the pull request of 6.0) |
| Goal | The whole submit-and-poll service, deployable with one command |
| Exit evidence | The contract suite passes against the deployed **Modal target**, on a real **engine** (6.8), with the suite's `partial` and `failed` outcomes and Schemathesis passing against the same application with the **simulator** as its engine (6.7); **cold start** measured end to end, three times from zero (6.8); the milestone's release tagged, as the next minor version in the order milestones close (owner question 11 of milestone 4) |
| Real GPU | Planned about $0.98, ceiling $3.38 (arithmetic in "What it costs"), inside the milestone plan's "about $2" for the planned figure. Only 6.7 (CPU only) and 6.8 (GPU) spend, each after the owner approves it in that session. Every other task is GPU-free and can be built now. With milestones 4 and 5 at their ceilings, 6.8 does not fit in January's $25 and waits for February (owner question 2). |

This milestone is track B's third (4 → 5 → 6 → 10 → 11). On 2026-12-25 the owner decided that GPU work waits for January, when the main Modal workspace's monthly credits renew and the budget guard runs with `SLM_OCR_MODAL_BUDGET=30`, and that everything else is pushed now. So milestone 6 becomes current **now**, beside milestones 4 and 5 (track B) and 9 (track A), and is planned as milestone 5 was: every task is built GPU-free first, against the simulator (D15) and a local stand-in for Modal's delivery, with no `modal run`, `deploy`, `serve` or `shell`; then two tasks spend, each with its own approval and a cost checked against the guard. This pull request amends the two-track paragraph of [`plans/02-milestones.md`](02-milestones.md) to record it (C187). Owner question 1 asks for one change to a settled decision, D17.

Decision IDs (D17, …) refer to [`plans/01-decisions.md`](01-decisions.md), defect IDs to [`plans/00-reference-analysis.md`](00-reference-analysis.md), section 5, row IDs (V1, …) to [`docs/deviations.md`](../docs/deviations.md), C51–C66 to the [milestone 4 breakdown](milestone-04-inference-on-modal.md), C71–C90 to the [milestone 8 breakdown](milestone-08-worker.md) and C111–C130 to the [milestone 5 breakdown](milestone-05-evaluation-harness.md).

## Ordering: what can be built now, and what waits

Tasks 6.1–6.6 spend nothing and need no Modal account; they can be built now. 6.7 and 6.8 spend; 6.9 closes.

- **6.1** comes first: the job record, its states and expiry, and the store every other task writes through.
- **6.2** (the HTTP application) needs 6.1. **6.3** (the parse function) needs 6.1, and merges after 6.2, whose CI job it extends.
- **6.4** (the Modal application and its delivery) needs 6.1–6.3, and milestone 4's 4.3 (the engine specifications and apps).
- **6.5** (sessions for the target) needs only milestone 4's launcher (4.1, merged); it may run beside 6.1–6.4.
- **6.6** (the client side: headers from the environment, the cold-start recorder) needs 6.2; it may run beside 6.3–6.5.
- **6.7** (the target on Modal with the simulator, CPU only) needs 6.4–6.6, the owner's proxy token and Modal Secret (owner question 3), and the owner's approval in its session. It runs in January, when the guard has room.
- **6.8** (deploy with one command; cold start and the contract suite on a real engine) needs 6.7, milestone 4's 4.2 and 4.5, the answer to owner question 1, and the owner's approval in its session. January if the guard allows it, else February (owner question 2).
- **6.9** closes the milestone, after 6.8 and after milestones 4 and 5 close (C186).

Each task is one GitHub issue and one pull request.

| Task | Issue | Spends | When | Status |
|---|---|---|---|---|
| 6.0 Write the milestone 6 task breakdown | #167 | No | Now | Open |
| 6.1 The job record and its store | #168 | No | Now | Open |
| 6.2 The target's HTTP application | #169 | No | Now, after 6.1 | Open |
| 6.3 The parse function | #170 | No | Now, after 6.1 | Open |
| 6.4 The Modal application and its delivery | #171 | No | After 6.1–6.3 and milestone 4's 4.3 | Open |
| 6.5 Sessions for the target, deployed or not | #172 | No | Now | Open |
| 6.6 The client side: headers from the environment, and the cold-start recorder | #173 | No | Now, after 6.2 | Open |
| 6.7 The target on Modal with the simulator | #174 | CPU only, about $0.26 (ceiling $0.72) | January | Open |
| 6.8 Deploy with one command: cold start and the contract suite on a real engine | #175 | GPU, about $0.72 (ceiling $2.66) | January or February, after 6.7 and 4.5 | Open |
| 6.9 Close the milestone | #176 | No | After 6.8 and milestones 4 and 5 | Open |

GitHub issues are the live record of status; this table is a convenience and may lag.

## Where each piece lives

- `targets/modal/src/slm_ocr_modal/target/` (the Modal target, inside milestone 4's package, as C51 planned): `jobs` (the job record, its transitions and expiry), `store` (the `Store` interface, a store in memory and the store over a Modal Dict), `http` (the Starlette application that serves the contract), `parse` (the body of the parse function), `delivery` (the `Delivery` interface, a local delivery and the delivery over Modal's function calls), and `local` (`just serve-modal-local`: the application served by uvicorn, with the store in memory and the local delivery).
- `targets/modal/src/slm_ocr_modal/apps/target.py`: the Modal app, thin, built from the modules above and milestone 4's engine specification (C172).
- `targets/modal/pyproject.toml`: gains `slm-ocr-worker` (the parse process and its `Parser`, C178), `starlette` and `python-multipart` (already in the lock through `contract-suite/`) and `uvicorn` for the local server.
- `targets/modal/tests/`: GPU-free tests, run by `just check-python`; a new CI job, `contract-modal-local`, required by `ci-ok` (C180).
- `contract-suite/`: one change, headers from an environment variable (C176, 6.6).
- `results/cold-start/`: the end-to-end cold-start files, beside milestone 4's (C182), indexed in `results/README.md`.
- `docs/modal.md`: a section "The Modal target"; `docs/contract.md`: running the suite against it.
- `justfile`: `just serve-modal-local`, `just modal-target <engine> [--deploy]` and `just modal-target-cold-start`.
- No change to `contracts/`, `core/`'s pipeline, the Rust code or the worker's behaviour. The Kubernetes target is untouched.

## Choices this breakdown assumes

The IDs are C171–C190, so that milestone 12's breakdown, written at the same time, can take C131–C170 (question 12 of the milestone 4 breakdown: a block per breakdown). C171–C187 are used. No settled decision changes unless owner question 1 is answered as recommended, which rewords D17 in this pull request. One ADR is planned (C174); its number is the next free one when its pull request merges (0011 on `main` on 2026-12-25; milestone 5 reserved 0013 onward provisionally), and no new deviation row is planned (C185). **ADR** marks a choice that is hard to reverse, surprising and a real trade-off.

Every Modal fact below is from the client the project pins, **`modal` 1.7.1** in `uv.lock` (the machine's own 1.6.4 is not used: commands run through `uv run`, question 13 of milestone 4), read in its installed source, or from Modal's documentation and pricing page on 2026-12-25, each cited where it is used.

| ID | Choice | Used by |
|---|---|---|
| C171 | **Where the target lives.** The Modal target is a part of `slm_ocr_modal` (C51), `slm_ocr_modal.target`, in Python (D11), typed and linted like the rest. It serves the contract with **Starlette** and `python-multipart`, as the in-memory implementation does, mounted on Modal as an ASGI app; it checks a document with the same **checker** as the Rust API, `slm-ocr-check-document`, in a process of its own per document with the API's caps, so the two targets judge a document with the same code; and it parses with the worker's **parse process** and `Parser` (C178). Its own code is what is specific to Modal: the job record, the store, the delivery and the app definition. Every piece that does not touch Modal is a plain function or class with an interface, so that it runs and is tested on any machine (C180). | all |
| C172 | **The application's shape.** One Modal app, `slm-ocr-target`, with: `api`, a web function (`@modal.asgi_app(requires_proxy_auth=True)`, `@modal.concurrent(max_inputs=32)`) that serves the contract on CPU; `parse`, a CPU function that runs one job per input, spawned by `api`; the **engine**, milestone 4's specification for vLLM with GLM-OCR (4.3, C56–C59) added to this app, so that one command deploys the whole service; and `sweep`, a CPU function on a schedule (C174). Which engine the app is built with is fixed when it is built: `vllm-glm-ocr` for a real engine, or `simulator`, the pinned simulator image of `compose.yaml` (`ghcr.io/llm-d/llm-d-inference-sim:v1.1.0@sha256:d7d53cae…`, Apache-2.0) as a CPU web server, for the runs that need no recognition (C183). `parse` reaches the engine at its web URL, read inside the container with `get_web_url()`, through Modal's proxy (C176), with the client of C61. Resources, requests and limits (C54's rule that every function sets both): `api` 1 core and 2 GiB, limited to 2 cores and 4 GiB, with at most 2 documents checked at once (an image at the pixel limit holds up to about 1.75 GiB while it is checked, `docs/api.md`); `parse` 4 cores and 8 GiB, limited to the same (the parse process's address-space cap is the worker's 6 GiB, `WORKER_JOB_MEMORY`); the engine as C54; the simulator 1 core and 1 GiB; `sweep` 0.25 core and 256 MiB, limited to 0.25 core and 512 MiB. `max_containers`: `api` 1, `parse` 2 (each takes one input at a time, as `WORKER_MAX_JOBS` is 1, and two pipelines at the default concurrency of 32 fill the engine's 64 inputs, C56), engine 1, simulator 1, `sweep` 1. | 6.4, 6.7, 6.8 |
| C173 | **Job delivery through function calls** (ADR 0001). `api` writes the job's record, then `parse.spawn(job_id)`, and keeps the call's ID in the record (never shown to a client). Modal keeps a spawned call's result "for up to 7 days after completion" ([job processing guide](https://modal.com/docs/guide/job-queue)), and `FunctionCall.get(timeout=0)` polls it: in 1.7.1 it raises `TimeoutError` while the call is unfinished and `OutputExpiredError` once its output has expired, and re-raises the function's own error (`_functions.py`, `poll_function`). A call has no queued or running state that can be read reliably (`get_call_graph` is "best-effort" and "not recommended … for critical use cases", its docstring), so **the job's state is the record's**, written by `parse`, and the call is read only as a backstop, for an ending `parse` could not record. The mapping: `queued` from the submission until `parse` has started and the engine answers ready; `running` from then, with `started_at` (so the engine's cold start is spent `queued`, as the worker leaves jobs in the stream while its engine is not ready, `docs/worker.md`, "The engine's readiness"); `succeeded`, `partial` or `failed` when `parse` writes the ending. A read of an unfinished job polls its call: a call that ended in an error, or whose output expired, with the record unfinished, ends the job `failed` with `processing_failed` and a message that names no internal detail. **Attempts**: the record counts them; `parse` adds one each time it starts on a job, so a restart after preemption (Modal "will gracefully terminate the Function and restart it on the same input", [preemption guide](https://modal.com/docs/guide/preemption)) counts, and gives the job up as `failed` past 3, the worker's `WORKER_MAX_ATTEMPTS`. An ending that the worker retries (C178: timed out, unanswered, or the engine not ready after a failed or partial answer) raises, so that Modal retries the input (`retries=modal.Retries(max_retries=2, initial_delay=5.0)`, `retries.py`); one that the worker gives up at once ends the job and returns. A job is never run twice to an end: a `parse` that finds its job finished, gone or expired returns at once. **Limits**: a page limit (`SLM_OCR_TARGET_PAGE_LIMIT`, default 500, the API's `API_PAGE_LIMIT`, given to the checker and to the parse process as `SLM_OCR_MAX_PAGES`); at most `SLM_OCR_TARGET_MAX_UNFINISHED` jobs (default 100, the API's) waiting or running, read from `parse.get_current_stats()` (`backlog` plus `num_running_inputs`, `types.py`, `FunctionCurrentStats`), past which a submission is 503 `service_unavailable`. | 6.1–6.4 |
| C174 | **ADR. Where jobs, documents and results are kept: a Modal Dict, with expiry enforced by the target.** Compared, from Modal's documentation of 2026-12-25: a **Dict** is a key-value store with a per-object limit of 100 MiB, "each object in the Dict will expire after 7 days of inactivity (no reads or writes)", entries "written to durable storage", no listed charge, and `put(…, skip_if_exists=True)` for a write that cannot overwrite ([Dicts guide](https://modal.com/docs/guide/dicts); `dict.py`); it has no expiry per key. A **Volume** holds files, needs a `commit()` by the writer and a `reload()` by every reader before a change is seen, has no expiry at all, and is billed past 1 TiB ([pricing](https://modal.com/pricing)). A `modal.Queue` is not durable (reference analysis, section 12.1). A job's record, document and result are small (a document at most 10 MiB, a result at most the worker's 16 MiB cap, `WORKER_MAX_RESULT_BYTES`), are read by key, and must disappear on time, so the Dict is chosen. Keys: `job:<id>` (the record, as JSON: status, times, error, attempts, the call's ID and `expires_at`), `document:<id>` and `result:<id>` (bytes). Values are JSON text or bytes, never pickled objects. **A status read reads `job:<id>` only**, never the document or the result (D8). The document is deleted when the job finishes. **Expiry**, as the API's `API_JOB_TTL` (24 hours from submission, started again when the job finishes, as the worker does): a read after `expires_at` answers 404 `job_not_found` and deletes the job's keys; `sweep` deletes every expired job's keys, run hourly by `modal.Period(hours=1)` while the app is deployed (a schedule is activated by deploying the app, [scheduling guide](https://modal.com/docs/guide/cron); the Starter plan allows 5 deployed crons, [pricing](https://modal.com/pricing)) and once when an `api` container starts; the Dict's own 7-day inactivity expiry is the last backstop. **Which Dict**: an ephemeral session uses an ephemeral Dict (`modal.Dict.ephemeral()`), which lives only as long as its app; a deployed app uses the named Dict `slm-ocr-target-jobs`, which the deployed session deletes after it stops the app (C181), so that no document or result outlives a session (owner questions 4 and 5). | 6.1, 6.4, 6.5 |
| C175 | **Submitting, as the contract and the Rust API do it.** A request body over 10 MiB + 64 KiB is 413 before its fields are read (Modal itself accepts bodies "up to 4 GiB", [web functions guide](https://modal.com/docs/guide/webhooks), so the bound is ours); exactly one file part named `document`; then size, signature, and the checker's verdict (opens, pixel limit, page limit), in the contract's order, with the checker's ending mapped as `docs/api.md` maps it. `Location` is the relative reference `jobs/<job_id>`, as the API sends; a job ID is a random UUID. The record is written with `skip_if_exists`, then the document, then the call is spawned; if the spawn fails, the job's keys are deleted and the answer is 503. A Dict or spawn that fails or is not reachable is 503 `service_unavailable`; a record that cannot be read is 500 `internal_error`. Logs are one JSON object a line with the job's ID, as the API's and the worker's, and hold no document content, no request header and no engine URL. | 6.2 |
| C176 | **Proxy authentication** (D22). `api`, the engine and the simulator each require Modal's proxy auth (`requires_proxy_auth=True`), which answers 401 to a request without the `Modal-Key` and `Modal-Secret` headers of a proxy auth token ([proxy auth guide](https://modal.com/docs/guide/webhook-proxy-auth)); `parse` and `sweep` have no web endpoint. `parse` sends the engine the token's headers from a Modal Secret, `slm-ocr-engine-proxy`, which sets `SLM_OCR_ENGINE_HEADERS` (C30) in its container. The owner creates the token (before 4.5, already planned) and the secret from it (before 6.7), in a terminal of their own, so that neither passes through a session (owner question 3). The contract suite and the cold-start recorder read the client's headers from `SLM_OCR_CONTRACT_HEADERS` (6.6), so that a token is never on a command line; Schemathesis hides a header's value only when its name looks secret, which `Modal-Key` and `Modal-Secret` both do (`docs/contract.md`). | 6.4, 6.6–6.8 |
| C177 | **Scale to zero on every function** (`CLAUDE.md`, Money; D16). No function sets `min_containers`; `buffer_containers` is 0; `scaledown_window` is Modal's default of 60 s for every function; `max_containers` is set on every function (C172); and every function sets CPU and memory limits, so that the guard can price it (C53). A test reads all of it from the built app. In 6.7 and 6.8, after the last request, the container list shows no container of any function within 120 s. While deployed, `sweep` starts a container once an hour and stops it; nothing else runs while no job does. | 6.4, 6.7, 6.8 |
| C178 | **Parsing is bounded as the worker bounds it.** `parse` runs each attempt in the worker's parse process, `slm-ocr-parse-job`, through the worker's `Parser`, with the worker's bounds and defaults: 1,800 s an attempt, a 6 GiB address-space cap, a result of at most 16 MiB, no core dumps, and the endings of `docs/worker.md` ("How an ending is judged"). A document can therefore crash or exhaust only its parse process, never the container. That matters on Modal: in a deployed app a crashed container's input is "retried indefinitely, with crash-loop backoff" ([retries guide](https://modal.com/docs/guide/retries)), so a document that crashed the container would be paid for again and again. A crash or a refused allocation in the parse process ends the job `failed` at once, as the worker gives it up. The function's `timeout` (3,600 s) covers the wait for the engine (at most 20 minutes, then the job ends `failed`), one attempt and a margin, so it is never what ends an attempt. `parse` is defined with `allow_pickle=False`, so its input and output are basic types only (`app.py`, the `allow_pickle` argument), and it is called with the job's ID alone. | 6.3, 6.4 |
| C179 | **No secret in a log, a result or a file.** The proxy token is only in the Modal Secret and in the client's environment; the engine's URL, which names the workspace, is not written to a log line, a result file or the repository; the parse process's environment is the worker's rule (its own variables left out). Tests plant a token in the headers and in the secret's variable and find it in no log line, no record, no result and no file written under the repository, and the result files of 6.8 identify the deployment by the app's name, the commit and the image digests (as C112 does for benchmarks). | 6.2–6.8 |
| C180 | **How it is tested GPU-free, and in CI.** Modal has no local emulator: `Function.local()` runs a function's body on the calling machine, but a Dict, `spawn` and `FunctionCall` need Modal's servers. So: (1) the application, the record and the parse body run against the store in memory and a **local delivery** that runs the parse body in the same process, against the simulator; `just serve-modal-local` serves it, and CI's job `contract-modal-local` (required by `ci-ok`) runs `just contract` for each of the three outcomes with `--page-limit` and `--require-unfinished`, and Schemathesis, against it, as `contract-api` does for the API and the worker. (2) The store over a Dict and the delivery over function calls are written against small interfaces of the Dict and of a call, and tested with fakes that follow 1.7.1's behaviour: `get(timeout=0)` raising `TimeoutError` while unfinished, `OutputExpiredError` after expiry and the function's error after a failure; `put(…, skip_if_exists=True)` returning whether it wrote. (3) The app is built with `MODAL_SERVER_URL` at a closed port, as milestone 4 does, and a test reads every function's settings (C172, C176–C178). No test contacts Modal and CI holds no Modal credentials. | 6.1–6.6 |
| C181 | **Sessions for the target, and the guard.** `just modal-target <engine>` runs the app as milestone 4's launcher runs any app: an ephemeral session, through the guard, stopped at its limit (C52). If owner question 1 is answered as recommended, `just modal-target <engine> --deploy` runs a **deployed session**: the guard and the ledger as for any session, then `App.deploy()`, the deployment's URL printed, and at the limit, on Ctrl-C, SIGTERM or SIGHUP, `App.stop()` ("terminates all of its running containers … and prevents new inputs from being processed", `app.py`) and the named Dict deleted; a deployed session that fails to stop says so and exits non-zero, naming the command that stops it. The ceiling counts every function of the app, `sweep` included. A deployed session's limit is at most 90 minutes, as any session's (C52). | 6.5, 6.7, 6.8 |
| C182 | **Cold start, end to end.** As the glossary defines it: from submitting a job while nothing is running to receiving its result. The recorder confirms, before each run, that no function of the app has a container (`get_current_stats().num_total_runners` is 0 for each), submits `contracts/examples/documents/two-page-text.pdf`, polls the job every 0.5 s and reads the result, and records, as UTC timestamps: request sent, 202 received, the job's `started_at` (the engine answered ready, C173) and `finished_at` (from the server's clock), and the result received; with, where milestone 4's wrapper gives them (C60), the engine container's start, weights loaded and engine ready. Three runs from zero, each after every container has stopped, with the engine's compile cache filled (milestone 4 records the empty-cache case); all three published, not a single number. Each file, under `results/cold-start/`, holds the commit, the app's name, every image digest, the GPU Modal reports, the client's machine and the command; it follows milestone 4's cold-start format (C60), with a `kind` of `end-to-end`, and holds no URL or header. | 6.6, 6.8 |
| C183 | **The contract suite against the target.** The three outcomes and Schemathesis run on the app built with the simulator (6.7, CPU only), set up as `docs/contract.md` sets up the worker: `succeeded` as it is; `partial` with `SLM_OCR_MAX_TOKENS=2500`; `failed` with `SLM_OCR_ENGINE_HEADERS` adding `X-Return-Error: 500` beside the proxy headers; each a session of its own, since the setting is fixed when the app is built; `just schemathesis … --max-examples 10` in the `succeeded` session. On the real engine (6.8) the suite runs with `--expect-outcome succeeded`, `--page-limit 500` and `--poll-timeout 1200` (a cold start), after the cold starts. `SLM_OCR_MAX_PAGES` is the page limit, so the 500-page blank PDF is parsed as any other; it holds no text to recognise. | 6.7, 6.8 |
| C184 | **Spending.** Every session goes through milestone 4's launcher and guard, with `SLM_OCR_MODAL_BUDGET=30` and the default $5 reserve, on the main workspace. Each of 6.7 and 6.8 runs only after the owner approves it in its session, with the figures of "What it costs". Milestone 6's sessions come after milestone 4's and milestone 5's January sessions, so that their exit evidence is not delayed; 6.7 may run on any January day the guard allows; 6.8 runs when the guard allows its $1.33 session, which at milestones 4 and 5's ceilings is not before 1 February (owner question 2). December's spend limit is already nearly reached, so nothing runs in December. | 6.7, 6.8 |
| C185 | **Docs and the register.** `docs/modal.md` gains "The Modal target": what runs, its settings, how to run it locally and on Modal, the guard, cold start, and what it cost. `docs/contract.md` gains running the suite against it. Rows: V13 gains, in 6.7, that the Modal target requires Modal's proxy authentication; V1 ("Planned (milestones 6, 9): the two targets"), V13 and V18 (the Modal target serves the contract) move to in place for the Modal target in 6.8. No new row: the reference has no Modal target, and V1 already records it; the choices here are recorded in this file and the ADR of C174. | 6.4, 6.7, 6.8 |
| C186 | **Closing.** Milestone 6 closes after milestones 4 and 5 (a track takes its milestones in order, and its evidence runs on milestone 4's engine), with the next minor version in the order milestones close, its release title naming the milestone. `slm-ocr-modal`, at `0.0.0` until milestone 6 deploys it (question 11 of milestone 4), takes the release's version from this close on (owner question 10). | 6.9 |
| C187 | **Four current milestones.** The two-track paragraph of `plans/02-milestones.md` records that milestone 6 became current beside milestones 4 and 5 on the owner's decision of 2026-12-25, built GPU-free first, and that it closes after both. The README's status shows it when the figure generator allows three current milestones on one track, which 6.1 checks (milestone 5's 5.1 allowed two). | 6.0, 6.1 |

### Questions for the owner

1. **D17 and the deployed evidence (C181).** D17 says "Modal deploys happen only on release tags, with the owner's approval", and the exit evidence asks for the contract suite against the *deployed* target, before the milestone's tag exists. Recommended: reword D17 to "Modal deploys happen only through the launcher's deployed session, with the owner's approval in that session; the session stops the app and deletes its stored jobs at its end. A deployment left running waits for a release tag and the owner's approval," in this pull request, and run 6.8 as one deployed session from `main`. The alternative keeps D17 as it is: 6.8 runs on an ephemeral app (the same code, built the same way), and the first `modal deploy` runs after the owner tags the release, in a session of its own (about $0.33 more, ceiling $0.90), with the deployed result recorded after the tag.
2. **The spend and when it runs (C184).** Recommended: approve the plan in "What it costs", planned about $0.98, ceiling $3.38: 6.7 three CPU-only sessions of at most 20 minutes ($0.72 at the ceiling) on any January day the guard allows, and 6.8 two sessions of at most 45 minutes ($2.66) after milestone 5's 5.11. If milestones 4 and 5 meter near their planned $7.61, all of it fits in January; at their ceilings ($23.67), 6.7 still fits and 6.8 waits for February's credits, with the guard again at `SLM_OCR_MODAL_BUDGET=30`. Each task is approved again in its own session.
3. **Settings only you can make (C176).** Before 6.7: the proxy token already planned before 4.5, and a Modal Secret made from it, named `slm-ocr-engine-proxy`, holding `SLM_OCR_ENGINE_HEADERS` with the two header lines `Modal-Key: …` and `Modal-Secret: …` (the format of `docs/pipeline.md`), made in the dashboard or with `uv run modal secret create slm-ocr-engine-proxy --from-dotenv <file>` in a terminal of your own; and the same token in `SLM_OCR_CONTRACT_HEADERS` in the shell that runs the suite. Recommended: both, as described; the token's secret never passes through a working session.
4. **Where results are kept (C174).** Recommended: a Modal Dict, with an ephemeral Dict in ephemeral sessions and a named one deleted at the end of a deployed session. A Volume has no expiry and needs commit and reload on every write and read; a Queue is not durable.
5. **Retention (C174).** Recommended: 24 hours, as the Rust API's default, enforced on every read and by an hourly `sweep` while deployed (one of the Starter plan's five crons, a few CPU-seconds an hour), with the Dict's 7-day inactivity expiry as a backstop.
6. **No deployment left running in milestone 6.** Recommended: none; the deployed session of 6.8 stops its app. Milestone 12's exit evidence (an agent parsing a file against each target) deploys again in a session of its own.
7. **The simulator on Modal for the other outcomes (C183).** Recommended: run `partial`, `failed` and Schemathesis on the app built with the simulator (CPU only, about $0.26), and only `succeeded` and the cold starts on the real engine. Making a real engine fail every request, or part of them, needs settings that no measured run uses.
8. **Parsing bounded as the worker bounds it (C178).** Recommended: reuse the worker's parse process, its bounds and its endings, with three attempts counted in the record and Modal's retries for the endings the worker retries. A deployed app retries a crashed container's input indefinitely, so a document must never crash the container.
9. **A job stays `queued` through the engine's cold start (C173).** Recommended: `running` only once the engine answers ready, as the worker leaves jobs waiting while its engine is not ready, and a job ended `failed` if the engine is not ready within 20 minutes.
10. **The package's version (C186).** Recommended: `slm-ocr-modal` takes the release's version from milestone 6's close, since what is deployed is now part of what a release ships.
11. **Headers from the environment in the contract suite (C176).** Recommended: `SLM_OCR_CONTRACT_HEADERS`, in the format of `SLM_OCR_ENGINE_HEADERS`, read by `just contract`, `just schemathesis` and the cold-start recorder, so that a proxy token never appears on a command line or in shell history.

## What it costs

Prices are Modal's of 2026-12-25 (<https://modal.com/pricing>), as in the guard's table (C53): L4 $0.000206 a second, CPU $0.0000131 a physical core-second, memory $0.00000222 a GiB-second. Dicts, function calls and web requests carry no listed charge. CPU and memory are billed on the higher of request and use, so the planned figures use the requests and the ceilings the limits (C54); the guard rounds each session's ceiling up to the cent.

**A second of each function** (C172), at its limits (at its requests, where they differ):

| Function | At its limits | At its requests |
|---|---|---|
| `api` (2 cores, 4 GiB; requests 1 core, 2 GiB) | $0.00003508 | $0.00001754 |
| `parse`, one container (4 cores, 8 GiB) | $0.00007016 | the same |
| `parse`, both containers | $0.00014032 | |
| The engine, L4 (C54) | $0.00031168 | $0.00029392 |
| The simulator (1 core, 1 GiB) | $0.00001532 | the same |
| `sweep` (0.25 core, 512 MiB) | $0.000004385 | |

The app with the real engine: $0.000491465 a second at its limits; with the simulator: $0.000195105.

- **6.7**, three sessions with the simulator, one per outcome, each at most 20 minutes. Ceiling: 1,200 s × $0.000195105 = $0.2341, $0.24 each, **$0.72**. Planned: in each session, `api` alive 720 s, `parse` 800 container-seconds across both containers (the suite's twenty-two jobs, most refused at submission), the simulator 720 s: $0.080; and 300 container-seconds of `parse` for Schemathesis's twelve or so jobs, $0.021: **$0.26**.
- **6.8**, at most two deployed sessions of 45 minutes. Ceiling: 2,700 s × $0.000491465 = $1.327, $1.33 each, **$2.66**. Planned: three cold starts, each about 300 s for the engine to start (an assumption, not a measurement: 4.5 records the real timeline and 6.8 is replanned from it), 60 s for the job and 60 s of scale-down, 1,260 s; the suite, about 600 s warm and 60 s of scale-down; 1,920 s of the engine, $0.564; 1,800 container-seconds of `parse`, $0.126; 1,500 s of `api`, $0.026: **$0.72**.
- **Total**: planned **$0.98**, ceiling **$3.38**. Not counted: building the images on Modal and pulling them, which the billing reader counts once metered (milestone 4 notes the same), expected to be cents.

**January or February.** The guard starts a session only if this month's metered cost, plus the full ceiling of every session running or ended less than 24 hours ago, plus the new session's ceiling, stays within $25 (C53). Milestones 4 and 5 are planned at $7.61 and at most $23.67. At their planned figures every milestone 6 session fits in January. At their ceilings, 6.7's three sessions fit ($23.67 + $0.24 × 3 = $24.39), and 6.8's first session does not ($23.67 + 6.7's metered $0.26 + $1.33 = $25.26), so it waits for 1 February, when the credits renew and the month starts afresh in the ledger.

---

## 6.0 Write the milestone 6 task breakdown

**Do**
- This file, after the research it records.
- Amend the two-track paragraph of `plans/02-milestones.md` (C187).
- If owner question 1 is answered as recommended, reword D17 in `plans/01-decisions.md` and bump its version.
- Open one issue per task 6.1–6.9 under milestone 6, each with its acceptance criteria and, for a task that spends, its expected cost.

**Accept when**
- The owner has agreed this file, including C171–C187 and the answers to the questions above.
- Every scope item and the exit evidence in `plans/02-milestones.md` section 6 is covered by a task's acceptance criteria: a small Python application exposing the contract on Modal (6.2, 6.4); job delivery through Modal's function calls, spawned and polled (6.3, 6.4); Modal's autoscaler, with scale to zero (6.4, 6.7, 6.8); result storage with expiry (6.1, 6.4); proxy authentication (6.4, 6.7, 6.8); the contract suite passing against the deployed target (6.7, 6.8); cold start measured end to end (6.6, 6.8).
- Each task has an issue under milestone 6.

## 6.1 The job record and its store

Spends nothing. Comes first.

**Do**
- `target/jobs.py`: the job record (C173, C174): status, `created_at`, `started_at`, `finished_at`, error, attempts, the call's ID and `expires_at`, as JSON; the contract's transitions (`x-transitions` in `openapi.yaml`), enforced, so a finished job never changes; expiry from submission, started again at the finish.
- `target/store.py`: the `Store` interface (create a job that cannot overwrite, read a record, read a result, write the start, write the finish with its result, delete a job's keys, list expired jobs), the store in memory, and the store over a Dict-like interface with the keys of C174, values as JSON text or bytes.
- ADR for C174, with its comparison and sources.
- The README figure generator: allow three current milestones on one track, mark milestone 6 current in `showcase.toml`, and regenerate (C187).

**Accept when**
- Every transition the contract allows is accepted and every other refused, in a test over all pairs of states; a finished record written again is refused.
- A record read after `expires_at` is reported as gone, and its keys are deleted; the finish starts its expiry again.
- Through a fake Dict that follows 1.7.1 (`put` with `skip_if_exists` returns whether it wrote), creating a job whose ID exists is refused and changes nothing; a status read touches only `job:<id>`, shown by the fake's record of keys read; no value is pickled.
- A result over 16 MiB is refused before it is written.
- The ADR is in the pull request; the README's status shows milestones 4, 5 and 6 current on track B, and `just readme-check` passes.

## 6.2 The target's HTTP application

Spends nothing. Needs 6.1.

**Do**
- `target/http.py`: the Starlette application (C175): submission with the body bound, the multipart rules, the checks in the contract's order, the checker in a process of its own per document with at most 2 at once, the page limit and the limit on unfinished jobs (through the delivery's count, C173); the two reads; Problem Details with the contract's codes; JSON logs with the job's ID and nothing of a document, a header or the engine's URL.
- The `Delivery` interface (spawn a job, poll a job's call, count unfinished jobs) and a stand-in delivery that ends each job with a set outcome after set delays and writes an example result, as the stand-in worker does.
- `just serve-modal-local` and CI's `contract-modal-local` job, required by `ci-ok`: the suite for each outcome with `--page-limit 500 --require-unfinished`, and Schemathesis, against the application with the stand-in delivery.

**Accept when**
- The contract suite passes for each of the three outcomes, and Schemathesis passes, in CI.
- A body over 10 MiB + 64 KiB is 413 without its fields being read; a document refused by the checker gets the code the checker's ending maps to in `docs/api.md`, in a test for each ending.
- With the count of unfinished jobs at the limit, a submission is 503 and writes nothing; a store or a spawn that fails is 503 and leaves no key behind.
- `Location` is `jobs/<job_id>`, and a status read reads no document or result (the store's record of keys read).
- A planted token in a request's headers appears in no log line.
- `just check` passes.

## 6.3 The parse function

Spends nothing. Needs 6.1; merges after 6.2.

**Do**
- `target/parse.py`: the body of `parse` (C173, C178): read the record; return at once for a job finished, gone or expired; count the attempt and give the job up past 3; wait for the engine to answer ready (at most 20 minutes, then `failed`), then write `running`; read the document; run the attempt through the worker's `Parser` and parse process with the worker's bounds; write the ending (result and status), delete the document; raise for the endings the worker retries.
- A local delivery that runs the body in the same process, against the simulator, and `contract-modal-local` switched to it, with the `partial` and `failed` outcomes set up as C183 sets them.

**Accept when**
- The contract suite passes for each outcome against the application with the local delivery and the simulator, in CI.
- A job's record stays `queued` while the simulator is stopped, becomes `running` once it answers ready, and ends `failed` if it does not answer within the wait (shortened in the test).
- For each ending of `docs/worker.md`'s table: a crash or a refused allocation ends the job `failed` at once; a timed-out or unanswered attempt raises and a second call of the body attempts again; a fourth attempt ends the job `failed`, without parsing.
- A body called for a finished job changes nothing and parses nothing.
- A planted token in `SLM_OCR_ENGINE_HEADERS` appears in no log line, record or result.
- `just check` passes.

## 6.4 The Modal application and its delivery

Spends nothing. Needs 6.1–6.3 and milestone 4's 4.3.

**Do**
- `apps/target.py`: the app of C172, with `api`, `parse`, the engine and `sweep`, built for `vllm-glm-ocr` or `simulator`; the resources and `max_containers` of C172; scale to zero (C177); proxy authentication and the secret (C176); `allow_pickle=False`, `timeout=3600` and the retries on `parse` (C173, C178); the hourly schedule on `sweep` (C174); the ephemeral or named Dict (C174).
- The image of `api`, `parse` and `sweep`: Modal's Debian slim image with Python 3.12 and the workspace installed from `uv.lock` (`Image.uv_sync`, frozen), the layout model's weights added from the checked local copy and checked again in the container, and the telemetry variables of C58 (`ORT_DISABLE_TELEMETRY=1` among them).
- `target/delivery.py`: the delivery over function calls (C173): spawn, the poll and its mapping, and the count from `get_current_stats()`; the store over a `modal.Dict` (6.1's adapter).
- `docs/modal.md`: "The Modal target", its shape, settings, what each function may cost a second, and how it is tested.

**Accept when**
- With `MODAL_SERVER_URL` at a closed port, the app builds for both engines, and a test reads, for every function: `min_containers` unset, `buffer_containers` 0, `scaledown_window` 60, `max_containers` and the CPU and memory limits of C172; proxy authentication on `api`, the engine and the simulator, and no web endpoint on `parse` and `sweep`; `allow_pickle=False`, `timeout` 3,600 and the retries on `parse`; the secret on `parse` only; the schedule on `sweep`; the engine's settings as milestone 4's test reads them.
- Through fakes that follow 1.7.1: a poll that raises `TimeoutError` leaves the job as its record says; one that raises the function's error, or `OutputExpiredError`, with the record unfinished, ends the job `failed` with `processing_failed` and a message without internal detail; a finished record is answered without polling.
- The guard's ceiling for the app, computed from the built app, is $0.000491465 a second with the real engine and $0.000195105 with the simulator, in a test.
- The image names no tag without a digest where it is pulled from a registry, and its environment holds the variables of C58.
- `just check` passes, and every relative link in the changed documents resolves.

## 6.5 Sessions for the target, deployed or not

Spends nothing. Needs milestone 4's 4.1 (merged); may run beside 6.1–6.4.

**Do**
- `session`: the deployed session of C181, if owner question 1 is answered as recommended: the guard and the ledger as for any session; `App.deploy()`; the URL printed; `App.stop()` and the named Dict deleted at the limit, on an interrupt, SIGTERM or SIGHUP; a failed stop reported with the command that stops the app, and a non-zero exit.
- `just modal-target <engine> [--deploy]` (C181), with the session limit as a setting (default 30 minutes, at most 90).
- `docs/modal.md`: the two kinds of session, what each leaves behind (nothing), and what to do when a stop fails.

**Accept when**
- With a stand-in app, a deployed session is in the ledger before the deploy, stops the app and deletes the Dict at the limit and on each signal, and records its end; a deploy that fails is still in the ledger; of two that together pass the budget, one starts.
- A stop that fails exits non-zero and prints the command that stops the app, in a test.
- A limit above 90 minutes is refused before anything starts.
- `just check` passes, and every relative link in the changed documents resolves.

## 6.6 The client side: headers from the environment, and the cold-start recorder

Spends nothing. Needs 6.2.

**Do**
- `contract-suite/`: read headers from `SLM_OCR_CONTRACT_HEADERS` (the format of `SLM_OCR_ENGINE_HEADERS`), beside `--header`, for `just contract` and `just schemathesis` (C176); `docs/contract.md` updated.
- The cold-start recorder of C182, `just modal-target-cold-start`, with the check that no container runs, the points it records, and its file under `results/cold-start/`; `results/README.md` indexes the new kind.

**Accept when**
- Headers given in the variable are sent with every request, a `--header` with the same name wins, and neither the variable's value nor a header's appears in what the suite prints (a test plants a token).
- Against the local server and a stand-in for the container counts, the recorder writes a file with every point of C182 in order, refuses to start while a stand-in reports a container running, and writes no URL or header.
- `just check` passes.

## 6.7 The target on Modal with the simulator

Spends CPU only: planned about $0.26; ceiling three 20-minute sessions, $0.72. Runs only after the owner approves it in the session, in January when the guard has room (C184). Needs 6.4–6.6 and the secret of owner question 3.

**Do**
- Three sessions of `just modal-target simulator`, one per outcome set up as C183 sets them: in each, `just contract <url> --expect-outcome <outcome> --page-limit 500` with the headers in `SLM_OCR_CONTRACT_HEADERS`; in the `succeeded` session, `just schemathesis <url> --max-examples 10`.
- Check that a request to `api` or the simulator without the proxy headers is 401 and starts no container; that the `api` sees no `Modal-Key` or `Modal-Secret` header it could log, or, if it does, that it logs none; and that every function's containers have stopped within 120 s of the last request.
- Compare each session's metered cost with its ceiling.
- `docs/contract.md`: running the suite against the Modal target; row V13: the Modal target requires proxy authentication.

**Accept when**
- The contract suite passes for each outcome, and Schemathesis passes, against the app on Modal; the commands and their output are in the pull request without any header's value or the app's URL.
- Unauthenticated requests got 401 and the container list showed no container started by them.
- The container list showed no container of any function within 120 s of the last request in each session.
- Each session's ceiling, the guard's answer and the metered cost from the billing summary are in the pull request beside the plan's figure.
- No app of the project is running on Modal at the end, shown by `uv run modal app list`, and no named Dict of the target is left (`uv run modal dict list`).

## 6.8 Deploy with one command: cold start and the contract suite on a real engine

Spends GPU: planned about $0.72; ceiling two 45-minute sessions, $2.66. Runs only after the owner approves it in the session, when the guard allows it (January or February, C184). Needs 6.7, milestone 4's 4.2 and 4.5 (the weights and the engine, verified), and the answer to owner question 1.

**Do**
- One deployed session, `just modal-target vllm-glm-ocr --deploy` (or, if owner question 1 keeps D17 as it is, an ephemeral session, with the deploy moved to after the tag): three end-to-end cold starts from zero with `just modal-target-cold-start` (C182); then the contract suite with `--expect-outcome succeeded --page-limit 500 --poll-timeout 1200`.
- Check the 401 without credentials, and that every container stopped within 120 s of the last request, as 6.7 does.
- `docs/modal.md`: the deployment command, the three cold starts with hardware, versions and commands, and the cost; rows V1, V13 and V18 move to in place for the Modal target.

**Accept when**
- The contract suite passes against the deployed target with a real engine, its command and output in the pull request without any header's value or URL. This, with 6.7, is the milestone's exit evidence.
- Three cold-start files under `results/cold-start/`, each with every point of C182, the commit, the app's name, every image digest and the GPU Modal reports, and no URL or header.
- Unauthenticated requests got 401 and started no container; no container of any function was running 120 s after the last request.
- Each session's ceiling, the guard's answer and the metered cost are in the pull request beside the plan's figure.
- The session stopped the app and deleted the named Dict: `uv run modal app list` shows no app of the project and `uv run modal dict list` no `slm-ocr-target-jobs`.
- The rows are updated, and every relative link in the changed documents resolves.

## 6.9 Close the milestone

**Do**
- Check every deviation row the milestone touched is current (D29, D34): V1, V13 and V18.
- `docs/modal.md` and the README: the milestone's results and its actual spend against this file's estimate.
- Mark this file's finished tasks done, then set the version (owner question 11 of milestone 4) in every package that takes the release's version, `targets/modal/pyproject.toml` among them from now on (owner question 10), and update `uv.lock` and `Cargo.lock`, following `CONTRIBUTING.md`'s release steps.
- Tag with an annotated tag whose subject names the milestone, for example `vX.Y.0: milestone 6, Modal target`, after the owner approves it.

**Accept when**
- Milestones 4 and 5 have closed, and milestone 6 has no open issue but this one, which the pull request closes.
- No app of this project is running on Modal, shown by `uv run modal app list`.
- `just release-notes` lists the milestone's changes.
- After the owner merges and tags, the release exists with generated notes, and its title names milestone 6.
