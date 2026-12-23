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
| 2.0 Write the milestone 2 task breakdown | #17 | Done (#28) |
| 2.1 Output schema for elements | #21 | Done (#31) |
| 2.2 HTTP contract | #22 | Done (#33) |
| 2.3 Simulator in the tests | #23 | Done (#32) |
| 2.4 Engine client | #24 | Done (#36) |
| 2.5 Contract suite and in-memory implementation: submitting a document | #25 | Done (#37) |
| 2.6 Contract suite and in-memory implementation: reading a job | #26 | Done (#38) |
| 2.7 Close the milestone | #27 | Done (#39) |

GitHub issues are the live record of status; this table is a convenience and may lag.

## Where each piece lives

- `contracts/`: language-neutral files that both **targets** are held to: the OpenAPI document, the output JSON Schema and, under `examples/`, example results (`valid/`, `invalid/`) and fixture documents (`documents/`). Nothing here is generated.
- `core/` (`slm_ocr`): the Python types for the output and the **engine** client, because the **pipeline** produces the one and uses the other (D11).
- `contract-suite/` (`slm_ocr_contract`), a new uv workspace member: the contract test suite and the in-memory implementation. The suite is black-box: it takes a base URL and optional headers, so the same suite later runs against the Modal target (milestone 6), the Rust API (milestone 7) and the Kubernetes target (milestone 9). Authentication is the perimeter's job (D22) and stays outside the **contract**; the suite passes whatever headers a target's perimeter needs.
- No Rust changes in this milestone. The Rust API implements the contract in milestone 7 and is tested by this suite.

## Choices this breakdown assumes

The owner agreed C1–C8 on 2026-12-22, with no other document types than those in C5, and C9–C11 the same day, after review. C12–C15 were decided on 2026-12-23 in the review of #33, and the owner confirmed them, with the three codes added under C6 and the settlements made in the reviews of #31 and #37, on 2026-12-23 before `v0.2.0`. None changes a settled decision.

| ID | Choice | Used by |
|---|---|---|
| C1 | Contracts are spec-first: the OpenAPI document and the JSON Schema are written by hand and are the source of truth; implementations are tested against them, not generated from them. Recorded as an ADR in 2.2. | 2.1, 2.2 |
| C2 | Resource paths under a version prefix, `POST /v1/jobs`, `GET /v1/jobs/{job_id}`, `GET /v1/jobs/{job_id}/result`, instead of the reference's `POST /process` and `GET /status/{task_id}`. Status and result are read separately so that polling stays small. | 2.2 |
| C3 | Job states `queued`, `running`, `succeeded`, `partial`, `failed`. `partial` means the result exists but at least one element failed, so a client that reads only the status cannot mistake it for success (R8). | 2.1, 2.2 |
| C4 | Bounding boxes are `[x0, y0, x1, y1]` as fractions of the page, origin top left, with each page's width and height given once in the result. An element from a **single-stage** recogniser that gives no box carries the whole page, `[0, 0, 1, 1]`. The reference uses integers normalised to 0–1000. | 2.1 |
| C5 | Accepted documents: PDF, PNG and JPEG, detected by file signature; the document may be at most 10 MiB (10,485,760 bytes), which is D8's cap read as binary megabytes. | 2.2 |
| C6 | Errors are Problem Details (RFC 9457, `application/problem+json`) with a stable `code` from a closed list. Three codes that the tasks below do not name were accepted on 2026-12-23 in the review of #33 and confirmed by the owner the same day: `internal_error` (500), `service_unavailable` (503) and `processing_failed`, the one code of a failed job. | 2.2 |
| C7 | The engine client is our own, on httpx, rather than the `openai` SDK. | 2.4 |
| C8 | The **simulator** is `llm-d-inference-sim`, used as published with no wrapper (see "The simulator check" below). | 2.3, 2.4 |
| C9 | Schema compatibility is strict for producers and lenient for consumers (agreed by the owner on 2026-12-22). The schema for a version holds producers to that version's closed list of element types and fields. Consumers, including the project's own Python types, accept an unknown element type, treated as `other`, and ignore unknown fields. So a new element type or a new optional field is a minor version; anything else is a new major version in a new file. | 2.1 |
| C10 | `GET /v1/jobs/{job_id}/result` for a `failed` job returns 409 with code `job_failed`, and the status read carries the error. `POST /v1/jobs` with no `document` field returns 400 with code `missing_document` (agreed by the owner on 2026-12-22). | 2.2, 2.5, 2.6 |
| C11 | A document that cannot be opened is refused at submission with 422 and code `unreadable_document` (agreed by the owner on 2026-12-22; narrowed by the owner on 2026-12-23). "Cannot be opened" means that the signature matches an accepted type but the file does not parse (a truncated PNG or JPEG, a PDF whose structure cannot be read), or that the PDF needs a password to open (a user password). A PDF encrypted with only an owner password, which restricts printing or copying, is accepted like any other PDF. | 2.2, 2.5 |
| C12 | Versioning of the HTTP interface (decided 2026-12-23 in the review of #33; confirmed by the owner on 2026-12-23). Additive, raising the minor `info.version`: a new optional response member, a new optional request field or header, a new operation, and a new error `code`, which a client that does not know it treats by the HTTP status. Breaking, needing a new `/vN` prefix: removing or renaming anything, a new job `status`, or a new major version of the result (`result.v2`). A new minor `result.v1` version raises the minor `info.version`. | 2.2 |
| C13 | A submission with more than one part named `document` is refused with 400 and code `multiple_documents` (decided 2026-12-23 in the review of #33; confirmed by the owner on 2026-12-23). | 2.2, 2.5 |
| C14 | A target accepts a request body of at least 10 MiB + 64 KiB (10,551,296 bytes); above that it may answer 413 `document_too_large` before reading the fields (decided 2026-12-23 in the review of #33; confirmed by the owner on 2026-12-23). | 2.2, 2.5 |
| C15 | The file signature is the first bytes of the document, at offset 0: `%PDF-`, the 8-byte PNG signature, `FF D8 FF`. A PDF has no offset window (decided 2026-12-23 in the review of #33; confirmed by the owner on 2026-12-23). | 2.2, 2.5 |

Left out of contract v1 because no decision settles them; each can be added later without breaking a client: an idempotency key on submission, a guaranteed retention period for results, and a page limit's value (the error code is reserved now; the limit arrives with input validation in milestone 7). A limit on an image's pixel dimensions is also not set, to be settled with input validation in milestone 7.

---

## 2.0 Write the milestone 2 task breakdown

**Do**
- This file, after the simulator check below.
- Open one issue per task 2.1–2.7 under milestone 2, each with its acceptance criteria, once the owner agrees the breakdown.

**Accept when**
- The owner has agreed this file, including C1–C11.
- Every scope item and the exit evidence in `plans/02-milestones.md` section 2 is covered by a task's acceptance criteria.
- Each task has an issue under milestone 2.

## The simulator check (done 2026-12-22)

`plans/02-milestones.md` asks first whether `llm-d-inference-sim` accepts image inputs and exposes the vLLM queue metrics autoscaling needs. It does both. Checked against release v1.1.0 (2026-12-03, commit `c94a55a`), image `ghcr.io/llm-d/llm-d-inference-sim:v1.1.0@sha256:d7d53cae99338eee030d79dd511ad1874916e0700d14b9860c39c7dfe7c7f617`, run with Docker 29.9 on an Apple M6 (arm64). The image is published for `linux/amd64` and `linux/arm64`, is Apache-2.0, and runs as a non-root user on a distroless base. `plans/00-reference-analysis.md` section 12.3 names v0.9.0; v1.1.0 is current.

| Need | Result |
|---|---|
| Image inputs | `/v1/chat/completions` accepts `image_url` content parts with base64 data URLs (a 5,000-byte image returned 200, and so did a 6 MB body once `--max-request-body-size-mb` was raised to 16). The image is not decoded or validated: invalid base64 is accepted. |
| Deterministic text | `--mode echo` returns the last message's content; for an image request that is `image: <data URL>` and the prompt, joined by a newline. Random mode takes `--seed`. Per-request scripted text needs the SQLite dataset mode, which was not tried. |
| Context window | `--max-model-len` defaults to 1,024 tokens, and echo output is cut to what is left of it. At the default, a 5,000-byte image was echoed exactly (6,706 characters), a 20,000-byte image was cut with `finish_reason: "length"` (16,904 of 26,706 characters; where the cut falls depends on the content) and a 2,000-word text prompt got 400. With `--max-model-len 4000000`, images of 1,000,000 and 9,000,000 bytes (a 12 MB body) were echoed exactly. A small `max_tokens` cuts a response the same way. |
| Queue metrics | `/metrics` serves `vllm:num_requests_running` and `vllm:num_requests_waiting`. With `--max-num-seqs 2`, a time to first token of 5 s and six concurrent requests, a scrape read running 2, waiting 4; both read 0 when idle, before any load. After concurrent load `num_requests_running` can drift and not return to 0, while `num_requests_waiting` does not (see [`docs/simulator.md`](../docs/simulator.md#limits)). `POST /admin/config` with `fake-metrics` sets them without load, for driving an autoscaling trigger in a test. |
| Latency and concurrency | `--time-to-first-token`, `--inter-token-latency` (each with a standard deviation), `--max-num-seqs`, `--max-waiting-queue-length`, `--time-factor-under-load`, and `--startup-duration`, during which `/health/ready` returns 503. |
| Failure injection | The `X-Return-Error: <status>` request header returns that status at once (429, 500 and 503 tried); `--failure-injection-rate` and `--failure-types` inject errors at random. An unknown model returns 404. |
| Request fidelity | `--strict` validates request bodies against vLLM 0.21.0's request schema. It is set at startup only: `POST /admin/config` refuses `strict`. The default request body limit is 4 MB (`--max-request-body-size-mb`), smaller than a full page sent as a base64 PNG can be; a 6 MB request over it got status 200 with an empty body and a closed connection, not an error status. |
| Maintenance | Releases v1.0.0 (2026-10-15) to v1.1.0 (2026-12-03); the latest eight commits on `main` all landed between 2026-12-20 and 2026-12-22. Fast-moving, so pinned by digest. |

<details>
<summary>Commands behind these measurements (bash, run in an empty directory)</summary>

```bash
IMAGE=ghcr.io/llm-d/llm-d-inference-sim:v1.1.0@sha256:d7d53cae99338eee030d79dd511ad1874916e0700d14b9860c39c7dfe7c7f617
BASE=http://127.0.0.1:18000

# sim FLAGS...: replace the running simulator with one started with these flags.
sim() {
  docker rm -f sim-check >/dev/null 2>&1
  docker run -d --name sim-check -p 127.0.0.1:18000:8000 "$IMAGE" \
    --port 8000 --model test/recogniser --mode echo "$@" >/dev/null
  until curl -fs -o /dev/null "$BASE/health/ready"; do sleep 0.2; done
}

# chat BYTES [field=json ...]: send one image of BYTES bytes and the text
# "describe"; print the status, finish reason and how much was echoed back.
cat > chat.py <<'PY'
import base64, json, random, sys, urllib.error, urllib.request

size = int(sys.argv[1])
url = "data:image/png;base64," + base64.b64encode(random.Random(0).randbytes(size)).decode()
body = {"model": "test/recogniser", "messages": [{"role": "user", "content": [
    {"type": "image_url", "image_url": {"url": url}},
    {"type": "text", "text": "describe"}]}]}
for pair in sys.argv[2:]:
    key, _, value = pair.partition("=")
    body[key] = json.loads(value)
request = urllib.request.Request("http://127.0.0.1:18000/v1/chat/completions",
    json.dumps(body).encode(), {"Content-Type": "application/json"})
try:
    with urllib.request.urlopen(request) as response:
        choice = json.load(response)["choices"][0]
    sent, got = f"image: {url}\ndescribe", choice["message"]["content"]
    print(response.status, choice["finish_reason"], f"echoed {len(got)} of {len(sent)}", f"exact={got == sent}")
except urllib.error.HTTPError as error:
    print(error.code, error.read().decode()[:200])
except OSError as error:
    print("connection error:", error)
PY
chat() { python3 chat.py "$@"; }
post() { curl -s -w ' %{http_code}\n' -H 'Content-Type: application/json' "$@"; }
gauges() { curl -s "$BASE/metrics" | grep -E '^vllm:num_requests_(running|waiting)\{'; }

echo '== default context window (1024 tokens)'
sim --max-request-body-size-mb 16 --max-num-seqs 2
chat 5000
chat 20000
chat 5000 max_tokens=4
words=$(python3 -c 'print("word " * 2000)')
post "$BASE/v1/chat/completions" -d "{\"model\":\"test/recogniser\",\"messages\":[{\"role\":\"user\",\"content\":\"$words\"}]}"
echo '== invalid base64, unknown model, injected errors, strict at run time'
post "$BASE/v1/chat/completions" -d '{"model":"test/recogniser","messages":[{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,!!not-base64!!"}}]}]}'
chat 5000 'model="no-such-model"'
for status in 429 500 503; do
  post -H "X-Return-Error: $status" "$BASE/v1/chat/completions" -d '{"model":"test/recogniser","messages":[{"role":"user","content":"hi"}]}'
done
post "$BASE/admin/config" -d '{"strict": true}'

echo '== queue gauges: idle, six requests with two slots, then fake values'
post "$BASE/admin/config" -d '{"time-to-first-token": "5s"}' >/dev/null
gauges
for i in 1 2 3 4 5 6; do chat 5000 >/dev/null & done
sleep 2; gauges; wait
post "$BASE/admin/config" -d '{"time-to-first-token": "0s", "fake-metrics": {"running-requests": 7, "waiting-requests": 9}}' >/dev/null
gauges

echo '== body limit: 6 MB body at the default 4 MB, then at 16 MB'
python3 -c 'import json; url = "data:image/png;base64," + "A" * 6000000
print(json.dumps({"model": "test/recogniser", "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}]}))' > big.json
sim
curl -s -o /dev/null -w '%{http_code}, %{size_download} bytes\n' -H 'Content-Type: application/json' --data-binary @big.json "$BASE/v1/chat/completions"
sim --max-request-body-size-mb 16
chat 4500000

echo '== context window raised'
sim --max-request-body-size-mb 16 --max-model-len 4000000
chat 1000000
chat 9000000

echo '== strict request validation'
sim --strict
chat 5000 repetition_penalty=1.1 top_k=20
chat 5000 'temperature="warm"'

echo '== readiness delay'
docker rm -f sim-check >/dev/null
docker run -d --name sim-check -p 127.0.0.1:18000:8000 "$IMAGE" \
  --port 8000 --model test/recogniser --startup-duration 5s >/dev/null
sleep 2; curl -s -o /dev/null -w '%{http_code}\n' "$BASE/health/ready"
sleep 5; curl -s -o /dev/null -w '%{http_code}\n' "$BASE/health/ready"
docker rm -f sim-check >/dev/null
```

</details>

A simulator at zero replicas reports nothing, exactly like vLLM. That is defect A2, and milestone 9 fixes it by waking the engine on a signal that exists at zero replicas; the simulator reproduces the defect faithfully, which is what that test needs.

**Choice:** use it as published (C8). Milestone 2 needs an OpenAI-compatible endpoint with images, latency, errors and deterministic text, and has all four with the settings in 2.3. Milestone 9 needs the queue metrics, a readiness delay and a non-root image, and has all three. The open point is milestone 3: if its golden-file tests need different text for each region, its breakdown chooses between the dataset mode and a stand-in at the pipeline's recogniser interface. Writing our own simulator is not needed.

## 2.1 Output schema for elements

**Do**
- `contracts/result.v1.schema.json`, JSON Schema draft 2020-12, describing one job's result: `schema_version`; the pages, each with its number, width, height and unit; the whole document's Markdown; and the **elements**. An element has an ID, a type, its page, a bounding box (C4), its position in reading order, its text, a confidence in [0, 1] only where the **recogniser** provides one, and a status. A failed element has an error and no text (R8, C3).
- A closed list of element types, with `other`, and an optional field carrying the layout model's own label. Tables and formulas say what format their text is in.
- The versioning policy (C9), written in `contracts/README.md`, with semantic versions. Producers are strict: the schema closes the list of element types with an `enum` and sets `additionalProperties: false` on every object. Consumers are lenient: they, and the Python types here, read an unknown element type as `other` and ignore unknown fields. So a new element type or a new optional field is a minor version, made in the same file; anything else is a new major version in a new file, and old files stay.
- Example results under `contracts/examples/valid/`, and deliberately invalid ones under `contracts/examples/invalid/`.
- Python types in `slm_ocr` for the result, with pydantic, and a check for what JSON Schema cannot express: element IDs and reading-order positions unique, `x0 < x1` and `y0 < y1`, page numbers within the document.
- Move the status of row V5 of `docs/deviations.md` to in place for the schema; the pipeline produces it from milestone 3.

**Accept when**
- Every example under `contracts/examples/valid/` validates against the schema with `jsonschema` and parses into the Python types; every example under `contracts/examples/invalid/` is rejected by the schema or the semantic check, and a test names the rule each one breaks.
- A result with an unknown element type and an unknown field parses into the Python types, the type read as `other` and the field ignored, while the schema rejects it for the current version (C9).
- Dumping a parsed example back to JSON validates against the schema, so the types and the schema cannot drift apart silently.
- The schema itself validates against the draft 2020-12 metaschema in a test.

## 2.2 HTTP contract

**Do**
- `contracts/openapi.yaml`, OpenAPI 3.1, which references the result schema from 2.1:
  - `POST /v1/jobs` takes a multipart field `document` and returns 202 with the job ID, its status and a `Location` header (C2). A request with no `document` field is 400 with code `missing_document` (C10).
  - `GET /v1/jobs/{job_id}` returns the status, timestamps and, for a failed job, its error. It never includes the result or the document (R5).
  - `GET /v1/jobs/{job_id}/result` returns the result for `succeeded` and `partial` jobs, and 409 before the job finishes. For a `failed` job it is 409 with code `job_failed`; the status read carries the error (C10).
  - The job states and their allowed transitions (C3). Job IDs are opaque strings.
  - Limits (C5): over 10 MiB is 413; a type other than PDF, PNG or JPEG, judged by signature and never by file name, is 415 (R7); a document that cannot be opened, as C11 defines it, is 422 with code `unreadable_document`; an unknown or expired job is 404. The error codes, including a reserved `too_many_pages`, are a closed list (C6).
- An ADR, "Contracts are written first" (C1): the trade-off against generating the document from code (utoipa in Rust, FastAPI in Python).
- Move the status of row V18 of `docs/deviations.md`, the HTTP interface, to in place for the contract, with the targets serving it from milestone 6, and add the ADR to what the row cites.
- Tests that validate the document with `openapi-spec-validator` and check that each example under `contracts/examples/valid/` matches the schema it illustrates.

**Accept when**
- The OpenAPI document validates, and the tests run in `just check`.
- Every operation documents every status code it can return, and each error response uses the Problem Details schema.
- The ADR is in the pull request, row V18 has its new status, and every relative link in the changed documents resolves.

## 2.3 Simulator in the tests

**Do**
- `compose.yaml` with two services from the simulator image, pinned by tag and digest so Dependabot's `docker-compose` ecosystem can propose updates: one as the project uses it, and one that adds `--strict`, because strict validation cannot be switched at run time. Add that ecosystem to `.github/dependabot.yml`.
- A simulator configuration file, shared by both services, that fixes: a served model name, echo mode, `max-request-body-size-mb` 16 (above the largest page), `max-model-len` 4000000 (so echo is not cut below the body limit), `max-num-seqs` 2 (so a few requests fill the queue) and latencies of zero. A test that needs latency, for the queue gauge here and the read timeout in 2.4, raises `time-to-first-token` through `POST /admin/config` and sets it back to zero afterwards.
- A pytest fixture that starts the services, waits for `/health/ready` and yields their base URLs, with a `simulator` marker. When Docker is not available the marked tests are skipped with a message, unless `SLM_OCR_REQUIRE_SIMULATOR=1` is set, in which case they fail. CI sets it.
- `just sim` runs the simulator in the foreground for local work.
- Smoke tests that pin down the behaviour later tasks rely on: a text request and an image request answered by echo, the image large enough to be cut at the default `max-model-len`; `vllm:num_requests_waiting` above zero once `time-to-first-token` is raised and more requests are in flight than `max-num-seqs`; `X-Return-Error` returning the asked-for status; the strict service rejecting a request that breaks vLLM's schema.
- `docs/simulator.md`: what the simulator is used for, its settings, and the limits found in the check above (images not validated; the 1,024-token default `max-model-len` and how it cuts echo; the 4 MB default body limit, over which the response is a 200 with an empty body; echo's output format; strict validation fixed at startup).
- In `CONTRIBUTING.md`, add `just sim` to the recipe table, and to the continuous-integration section the simulator in the Python job and `docker-compose` among Dependabot's ecosystems.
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
- Tests against the simulator cover: the exact echoed text for an image request; a request accepted by the service that runs the `--strict` vLLM schema check; 503 from `X-Return-Error` retried to the limit and raised as unavailable; 400 raised at once; an unknown model raised as rejected; a time to first token, set through `/admin/config`, longer than the read timeout raised as a timeout within a stated bound; a closed port raised as unavailable.
- The readiness check is covered with `httpx.MockTransport`: it returns once an engine that first refuses connections or answers 503 does answer, and raises a typed error when the engine has not answered within its timeout.
- A response cut off by the token limit, from the simulator with a small `max_tokens`, is marked as cut off, and a complete one is not.
- A response that is not a usable chat completion (an empty body, invalid JSON, a missing field), through `httpx.MockTransport`, raises the malformed-response error, never empty text.
- A test asserts that extra headers and sampling fields such as `repetition_penalty` and `top_k` reach the outgoing request.
- pyright strict passes on the client with no ignores.

## 2.5 Contract suite and in-memory implementation: submitting a document

**Do**
- The `contract-suite/` workspace member. The suite is pytest with `--base-url` and repeatable `--header` options, run by `just contract <base-url>`, and checks every response body against the OpenAPI document's schemas with `jsonschema`. The member stays at version `0.0.0`, marked `Private :: Do Not Upload`, and is not released separately unless the owner decides otherwise.
- Add `contract-suite/` to pyright's `include`, ruff's `src` and pytest's `testpaths`, so `just check` lints, type-checks and tests it; the suite tests that need a base URL run only under `just contract`.
- Small fixture documents under `contracts/examples/documents/`, all made by this project, so their licence is ours:
  - accepted: a one-page PDF, a PNG, a JPEG, a PNG named `.pdf`, and a PDF encrypted with only an owner password (C11);
  - 415: a text file named `.pdf`;
  - 422 `unreadable_document` (C11): a truncated PNG and a truncated JPEG (the file does not parse), a PDF signature on bytes with no readable structure, and a PDF that needs a password to open.
- The in-memory implementation: a Starlette application, served by uvicorn, that implements `POST /v1/jobs` with the validation and errors of 2.2 and keeps jobs in memory. `just serve-memory` starts it. To decide what cannot be opened, it parses PNG and JPEG with Pillow (MIT-CMU licence) and PDF with pypdf (BSD-3-Clause), which also reports encryption, with cryptography (Apache-2.0 or BSD-3-Clause) to open a PDF encrypted with AES; they are dependencies of `contract-suite/`, not of `core/`.
- Suite tests for submission: each accepted type returns 202 with a valid body and `Location`; a type judged by content, not name (R7); 413 at 10 MiB plus one byte and acceptance at exactly 10 MiB; 415; 422 `unreadable_document` for each of the four fixtures above; 400 `missing_document`.
- A CI job, `contract`, that starts the in-memory implementation on a port, runs the suite against its URL over real HTTP, and is required by `ci-ok`.
- In `CONTRIBUTING.md`, add `just contract` and `just serve-memory` to the recipe table, widen the `typecheck` row beyond `core/`, and describe the `contract` job in the continuous-integration section.

**Accept when**
- The `contract` job is green in the pull request and runs every suite test (none skipped).
- Breaking one rule in the in-memory implementation, for example taking the type from the file name, makes the suite fail (state what you tried, link the red run).
- The suite has no import from the in-memory implementation.
- `just check` lints `contract-suite/` and type-checks it in strict mode.
- Two `document` parts (two files, or a file and a plain field) answer 400 `multiple_documents` (C13).
- A PDF with bytes before `%PDF-` answers 415 `unsupported_document_type`: the signature must be at offset 0 (C15).
- A request body of exactly 10 MiB + 64 KiB (10,551,296 bytes) carrying a 10 MiB document is judged on the document, not refused early (C14).
- Job timestamps are checked with format checking on (`date-time`), and a value with a trailing newline after `Z` is rejected.

## 2.6 Contract suite and in-memory implementation: reading a job

**Do**
- `GET /v1/jobs/{job_id}` and `GET /v1/jobs/{job_id}/result` in the in-memory implementation. Its outcome and delays are set when it starts: an optional delay before `running` and before the end, and an outcome of `succeeded`, `partial` or `failed`. Results come from the examples in `contracts/examples/valid/`.
- Suite tests: a job moves only through allowed transitions while polled; the result of a `succeeded` or `partial` job validates against the result schema and its semantic check from 2.1; `/result` returns 409 before the job finishes, and 409 with code `job_failed` for a `failed` job, whose status read carries the error (C10); an unknown job returns 404; a status read carries no result. A suite option `--expect-outcome` selects the terminal-state test, so a target configured to fail, such as one whose simulator injects errors, can run the same suite.
- A Schemathesis run against the in-memory implementation in the `contract` job, checking that no generated request gets a 5xx or a response the OpenAPI document does not describe.

**Accept when**
- The `contract` job runs the suite three times, once per outcome, and all pass.
- The Schemathesis run passes in CI.
- `docs/contract.md` says how to run the suite against any base URL, with headers, which later targets follow.

## 2.7 Close the milestone

**Do**
- Check every deviation this milestone introduced has its row, with its status current (D29, D34).
- Update the README's status and the links to `contracts/` and the new documents.
- Mark this file's tasks done, then set the version in `core/pyproject.toml` and `services/api/Cargo.toml` to `0.2.0` and update `uv.lock` and `Cargo.lock`, following `CONTRIBUTING.md`'s release steps. `contract-suite/` is not released separately and stays at `0.0.0` (2.5), unless the owner decides otherwise.

**Accept when**
- Milestone 2 has no open issues other than this one, which the pull request closes.
- `just release-notes` lists the milestone's changes.
- After the owner merges and tags, the `v0.2.0` release exists with generated notes.
