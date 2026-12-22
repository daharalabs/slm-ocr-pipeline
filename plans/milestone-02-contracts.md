# Milestone 2: Contracts — task breakdown

| | |
|---|---|
| Version | v1 — 2026-12-22 (agreed by the owner) |
| Goal | The interfaces everything else is built against, fixed and tested before any implementation exists |
| Exit evidence | The contract test suite runs in CI against a minimal in-memory implementation; the engine client is tested against the simulator, including error and timeout paths; `v0.2.0` tagged |
| Real GPU | None |

Tasks run in the order of the table. 2.3 and 2.4 do not depend on 2.1 and 2.2 and may run before them. Each task is one GitHub issue and one pull request. Decision IDs (D8, …) refer to `plans/01-decisions.md`, defect IDs (R5, …) to `plans/00-reference-analysis.md`, section 5, and row IDs (V5, …) to `docs/deviations.md`.

| Task | Issue | Status |
|---|---|---|
| 2.0 Write the milestone 2 task breakdown | #17 | In review |
| 2.1 Output schema for elements | #21 | Open |
| 2.2 HTTP contract | #22 | Open |
| 2.3 Simulator in the tests | #23 | Open |
| 2.4 Engine client | #24 | Open |
| 2.5 Contract suite and in-memory implementation: submitting a document | #25 | Open |
| 2.6 Contract suite and in-memory implementation: reading a job | #26 | Open |
| 2.7 Close the milestone | #27 | Open |

GitHub issues are the live record of status; this table is a convenience and may lag.

## Where each piece lives

- `contracts/`: language-neutral files that both **targets** are held to: the OpenAPI document, the output JSON Schema, and example documents and results. Nothing here is generated.
- `core/` (`slm_ocr`): the Python types for the output and the **engine** client, because the **pipeline** produces the one and uses the other (D11).
- `contract-suite/` (`slm_ocr_contract`), a new uv workspace member: the contract test suite and the in-memory implementation. The suite is black-box: it takes a base URL and optional headers, so the same suite later runs against the Modal target (milestone 6), the Rust API (milestone 7) and the Kubernetes target (milestone 9). Authentication is the perimeter's job (D22) and stays outside the **contract**; the suite passes whatever headers a target's perimeter needs.
- No Rust changes in this milestone. The Rust API implements the contract in milestone 7 and is tested by this suite.

## Choices this breakdown assumes

The owner agreed C1–C8 on 2026-12-22, with no other document types than those in C5. None changes a settled decision.

| ID | Choice | Used by |
|---|---|---|
| C1 | Contracts are spec-first: the OpenAPI document and the JSON Schema are written by hand and are the source of truth; implementations are tested against them, not generated from them. Recorded as an ADR in 2.2. | 2.1, 2.2 |
| C2 | Resource paths under a version prefix, `POST /v1/jobs`, `GET /v1/jobs/{job_id}`, `GET /v1/jobs/{job_id}/result`, instead of the reference's `POST /process` and `GET /status/{task_id}`. Status and result are read separately so that polling stays small. | 2.2 |
| C3 | Job states `queued`, `running`, `succeeded`, `partial`, `failed`. `partial` means the result exists but at least one element failed, so a client that reads only the status cannot mistake it for success (R8). | 2.1, 2.2 |
| C4 | Bounding boxes are `[x0, y0, x1, y1]` as fractions of the page, origin top left, with each page's width and height given once in the result. An element from a **single-stage** recogniser that gives no box carries the whole page, `[0, 0, 1, 1]`. The reference uses integers normalised to 0–1000. | 2.1 |
| C5 | Accepted documents: PDF, PNG and JPEG, detected by file signature; the document may be at most 10 MiB (10,485,760 bytes), which is D8's cap read as binary megabytes. | 2.2 |
| C6 | Errors are Problem Details (RFC 9457, `application/problem+json`) with a stable `code` from a closed list. | 2.2 |
| C7 | The engine client is our own, on httpx, rather than the `openai` SDK. | 2.4 |
| C8 | The **simulator** is `llm-d-inference-sim`, used as published with no wrapper (see "The simulator check" below). | 2.3, 2.4 |

Left out of contract v1 because no decision settles them; each can be added later without breaking a client: an idempotency key on submission, a guaranteed retention period for results, and a page limit's value (the error code is reserved now; the limit arrives with input validation in milestone 7).

---

## 2.0 Write the milestone 2 task breakdown

**Do**
- This file, after the simulator check below.
- Open one issue per task 2.1–2.7 under milestone 2, each with its acceptance criteria, once the owner agrees the breakdown.

**Accept when**
- The owner has agreed this file, including C1–C8.
- Every scope item and the exit evidence in `plans/02-milestones.md` section 2 is covered by a task's acceptance criteria.
- Each task has an issue under milestone 2.

## The simulator check (done 2026-12-22)

`plans/02-milestones.md` asks first whether `llm-d-inference-sim` accepts image inputs and exposes the vLLM queue metrics autoscaling needs. It does both. Checked against release v1.1.0 (2026-12-03, commit `c94a55a`), image `ghcr.io/llm-d/llm-d-inference-sim:v1.1.0@sha256:d7d53cae99338eee030d79dd511ad1874916e0700d14b9860c39c7dfe7c7f617`, run with Docker 29.9 on an Apple M6 (arm64). The image is published for `linux/amd64` and `linux/arm64`, is Apache-2.0, and runs as a non-root user on a distroless base. `plans/00-reference-analysis.md` section 12.3 names v0.9.0; v1.1.0 is current.

| Need | Result |
|---|---|
| Image inputs | `/v1/chat/completions` accepts `image_url` content parts with base64 data URLs (a 64×64 PNG returned 200, and so did a 6 MB body once `--max-request-body-size-mb` was raised to 16). The image is not decoded or validated: invalid base64 is accepted. |
| Deterministic text | `--mode echo` returns the last message's content; for an image request that is `image: <data URL>` and the prompt, joined by a newline. Random mode takes `--seed`. Per-request scripted text needs the SQLite dataset mode, which was not tried. |
| Queue metrics | `/metrics` serves `vllm:num_requests_running` and `vllm:num_requests_waiting`. With `--max-num-seqs 2` and six concurrent requests, a scrape read running 2, waiting 4; both read 0 when idle. `POST /admin/config` with `fake-metrics` sets them without load, for driving an autoscaling trigger in a test. |
| Latency and concurrency | `--time-to-first-token`, `--inter-token-latency` (each with a standard deviation), `--max-num-seqs`, `--max-waiting-queue-length`, `--time-factor-under-load`, and `--startup-duration`, during which `/health/ready` returns 503. |
| Failure injection | The `X-Return-Error: <status>` request header returns that status at once (429, 500 and 503 tried); `--failure-injection-rate` and `--failure-types` inject errors at random. An unknown model returns 404. |
| Request fidelity | `--strict` validates request bodies against vLLM 0.21.0's request schema. The default request body limit is 4 MB (`--max-request-body-size-mb`), smaller than a full page sent as a base64 PNG can be. |
| Maintenance | Releases v1.0.0 (2026-10-15) to v1.1.0 (2026-12-03); the latest eight commits on `main` all landed between 2026-12-20 and 2026-12-22. Fast-moving, so pinned by digest. |

A simulator at zero replicas reports nothing, exactly like vLLM. That is defect A2, and milestone 9 fixes it by waking the engine on a signal that exists at zero replicas; the simulator reproduces the defect faithfully, which is what that test needs.

**Choice:** use it as published (C8). Milestone 2 needs an OpenAI-compatible endpoint with images, latency, errors and deterministic text, and has all four. Milestone 9 needs the queue metrics, a readiness delay and a non-root image, and has all three. The open point is milestone 3: if its golden-file tests need different text for each region, its breakdown chooses between the dataset mode and a stand-in at the pipeline's recogniser interface. Writing our own simulator is not needed.

## 2.1 Output schema for elements

**Do**
- `contracts/result.v1.schema.json`, JSON Schema draft 2020-12, describing one job's result: `schema_version`; the pages, each with its number, width, height and unit; the whole document's Markdown; and the **elements**. An element has an ID, a type, its page, a bounding box (C4), its position in reading order, its text, a confidence in [0, 1] only where the **recogniser** provides one, and a status. A failed element has an error and no text (R8, C3).
- A closed list of element types, with `other`, and an optional field carrying the layout model's own label. Tables and formulas say what format their text is in.
- A short versioning policy in `contracts/README.md`: semantic versions; a new optional field or a new element type is a minor version, and consumers must accept unknown types; anything else is a new major version in a new file, and old files stay.
- Example results under `contracts/examples/`, valid and deliberately invalid.
- Python types in `slm_ocr` for the result, with pydantic, and a check for what JSON Schema cannot express: element IDs and reading-order positions unique, `x0 < x1` and `y0 < y1`, page numbers within the document.
- Update row V5 of `docs/deviations.md` with the bounding-box convention and the status: in place for the schema, produced by the pipeline from milestone 3.

**Accept when**
- Every valid example validates against the schema with `jsonschema` and parses into the Python types; every invalid example is rejected by the schema or the semantic check, and a test names the rule each one breaks.
- Dumping a parsed example back to JSON validates against the schema, so the types and the schema cannot drift apart silently.
- The schema itself validates against the draft 2020-12 metaschema in a test.

## 2.2 HTTP contract

**Do**
- `contracts/openapi.yaml`, OpenAPI 3.1, which references the result schema from 2.1:
  - `POST /v1/jobs` takes a multipart field `document` and returns 202 with the job ID, its status and a `Location` header (C2).
  - `GET /v1/jobs/{job_id}` returns the status, timestamps and, for a failed job, its error. It never includes the result or the document (R5).
  - `GET /v1/jobs/{job_id}/result` returns the result for `succeeded` and `partial` jobs, and 409 before then.
  - The job states and their allowed transitions (C3). Job IDs are opaque strings.
  - Limits (C5): over 10 MiB is 413; a type other than PDF, PNG or JPEG, judged by signature and never by file name, is 415 (R7); a document that cannot be opened is 422; an unknown or expired job is 404. The error codes, including a reserved `too_many_pages`, are a closed list (C6).
- An ADR, "Contracts are written first" (C1): the trade-off against generating the document from code (utoipa in Rust, FastAPI in Python).
- A new row in `docs/deviations.md` for the HTTP interface: paths, a status read separate from the result, Problem Details errors, type by signature, the `partial` state. Cites D5, D8, D10; R5, R7, R8.
- Tests that validate the document with `openapi-spec-validator` and check that each example under `contracts/examples/` matches the schema it illustrates.

**Accept when**
- The OpenAPI document validates, and the tests run in `just check`.
- Every operation documents every status code it can return, and each error response uses the Problem Details schema.
- The ADR and the deviations row are in the pull request, and every relative link in the changed documents resolves.

## 2.3 Simulator in the tests

**Do**
- `compose.yaml` with one service, the simulator image pinned by tag and digest, so Dependabot's `docker-compose` ecosystem can propose updates; add that ecosystem to `.github/dependabot.yml`.
- A simulator configuration file with the settings this project relies on: a served model name, echo mode, a request body limit above the largest page, and latencies of zero by default.
- A pytest fixture that starts the simulator, waits for `/health/ready` and yields its base URL, with a `simulator` marker. When Docker is not available the marked tests are skipped with a message, unless `SLM_OCR_REQUIRE_SIMULATOR=1` is set, in which case they fail. CI sets it.
- `just sim` runs the simulator in the foreground for local work.
- Smoke tests that pin down the behaviour later tasks rely on: a text request and an image request answered by echo; `vllm:num_requests_waiting` above zero while more requests are in flight than `max-num-seqs`; `X-Return-Error` returning the asked-for status.
- `docs/simulator.md`: what the simulator is used for, its settings, and the limits found in the check above (images not validated, the 4 MB default body limit, echo's output format).
- Update row V10 of `docs/deviations.md`: in place for development and CI; the Kubernetes use is milestone 9.

**Accept when**
- The smoke tests pass in CI's Python job with the simulator running, and the run shows them executed, not skipped.
- With Docker stopped, `just check` passes locally and reports the simulator tests as skipped.
- Dependabot's configuration validates and lists the `docker-compose` ecosystem.

## 2.4 Engine client

**Do**
- An async client in `slm_ocr` for an OpenAI-compatible engine (C7), built test-first. It sends one image and a prompt as a chat completion, with the image as a base64 data URL, and returns the text, the finish reason and the token counts. vLLM's own sampling fields, such as `repetition_penalty` and `top_k`, can be set.
- Configurable connect, read and overall timeouts, and extra headers, for Modal's proxy authentication (D22) and for the simulator's error header.
- A retry policy: retry connection errors, 429, 502, 503 and 504 with exponential backoff and jitter, honouring `Retry-After`, up to a set number of attempts and within the overall timeout; never retry other 4xx responses.
- Typed errors: timeout, unavailable after retries, rejected request (with status and body), and a malformed response. A failure is always an error, never empty text (R8). A response cut off by the token limit is marked as such (P5).
- A readiness check that waits for the engine to answer, for **cold starts** (A2).

**Accept when**
- Unit tests with `httpx.MockTransport` cover the retry policy: the number of attempts, backoff bounds, `Retry-After`, no retry on 400 or 404, and the overall timeout cutting retries short.
- Tests against the simulator cover: the exact echoed text for an image request; a request accepted by the simulator's `--strict` vLLM schema check; 503 from `X-Return-Error` retried to the limit and raised as unavailable; 400 raised at once; an unknown model raised as rejected; a time to first token longer than the read timeout raised as a timeout within a stated bound; a closed port raised as unavailable.
- pyright strict passes on the client with no ignores.

## 2.5 Contract suite and in-memory implementation: submitting a document

**Do**
- The `contract-suite/` workspace member. The suite is pytest with `--base-url` and repeatable `--header` options, run by `just contract <base-url>`, and checks every response body against the OpenAPI document's schemas with `jsonschema`.
- Small fixture documents under `contracts/examples/documents/`: a one-page PDF, a PNG, a JPEG, a PNG named `.pdf`, a text file named `.pdf`, and a PDF signature on bytes that cannot be opened. All made by this project, so their licence is ours.
- The in-memory implementation: a Starlette application, served by uvicorn, that implements `POST /v1/jobs` with the validation and errors of 2.2 and keeps jobs in memory. `just serve-memory` starts it.
- Suite tests for submission: each accepted type returns 202 with a valid body and `Location`; a type judged by content, not name (R7); 413 at 10 MiB plus one byte and acceptance at exactly 10 MiB; 415; 422; a missing `document` field.
- A CI job, `contract`, that starts the in-memory implementation on a port, runs the suite against its URL over real HTTP, and is required by `ci-ok`.

**Accept when**
- The `contract` job is green in the pull request and runs every suite test (none skipped).
- Breaking one rule in the in-memory implementation, for example taking the type from the file name, makes the suite fail (state what you tried, link the red run).
- The suite has no import from the in-memory implementation.

## 2.6 Contract suite and in-memory implementation: reading a job

**Do**
- `GET /v1/jobs/{job_id}` and `GET /v1/jobs/{job_id}/result` in the in-memory implementation. Its outcome and delays are set when it starts: an optional delay before `running` and before the end, and an outcome of `succeeded`, `partial` or `failed`. Results come from the examples in `contracts/examples/`.
- Suite tests: a job moves only through allowed transitions while polled; the result of a finished job validates against the result schema and its semantic check from 2.1; `/result` returns 409 before the job finishes; an unknown job returns 404; a status read carries no result. A suite option `--expect-outcome` selects the terminal-state test, so a target configured to fail, such as one whose simulator injects errors, can run the same suite.
- A Schemathesis run against the in-memory implementation in the `contract` job, checking that no generated request gets a 5xx or a response the OpenAPI document does not describe.

**Accept when**
- The `contract` job runs the suite three times, once per outcome, and all pass.
- The Schemathesis run passes in CI.
- `docs/contract.md` says how to run the suite against any base URL, with headers, which later targets follow.

## 2.7 Close the milestone

**Do**
- Check every deviation this milestone introduced has its row, with its status current (D29, D34).
- Update the README's status and the links to `contracts/` and the new documents.
- Mark this file's tasks done, then set both package versions to `0.2.0` and update both lock files, following `CONTRIBUTING.md`'s release steps.

**Accept when**
- Milestone 2 has no open issues other than this one, which the pull request closes.
- `just release-notes` lists the milestone's changes.
- After the owner merges and tags, the `v0.2.0` release exists with generated notes.
