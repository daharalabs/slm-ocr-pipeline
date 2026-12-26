<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <img alt="slm-ocr-pipeline. Documents in, Markdown and typed elements out, with small open-weight models; one contract, two targets, Kubernetes proven on kind and Modal planned. An animated page is scanned, its regions are outlined, and Markdown and JSON come out." src="docs/assets/hero-light.svg" width="100%">
  </picture>
</p>

<p align="center">
  <a href="#01--in-one-minute">In one minute</a> ·
  <a href="#02--the-pipeline">The pipeline</a> ·
  <a href="#03--the-output">The output</a> ·
  <a href="#04--two-targets-one-contract">Two targets</a> ·
  <a href="#05--what-differs-from-the-reference">Differences</a> ·
  <a href="#06--status">Status</a> ·
  <a href="#07--run-it-yourself">Run it yourself</a> ·
  <a href="#08--benchmarks">Benchmarks</a> ·
  <a href="#09--the-stack">Stack</a> ·
  <a href="#10--contributing">Contributing</a>
</p>

A self-hosted service that turns PDFs and images into Markdown and structured **elements**, using small open-weight models. It re-implements a public course repository, the **reference**, from scratch, with the same architecture and learning path; [section 05](#05--what-differs-from-the-reference) lists what it does differently. It publishes only figures it has measured, with the hardware, versions and command that produced them.

> <!-- gen:status -->
> **Where it stands, 2026-12-26.** Milestones 1 to 3 and 7 to 9 are released (`v0.1.0`, `v0.2.0`, `v0.3.0`, `v0.4.0`, `v0.5.0`, `v0.6.0`); milestone 4, Inference on Modal (track B), milestone 5, Evaluation harness (track B), milestone 6, Modal target (track B), and milestone 12, Gateway and MCP tool (track A), are current.
> <!-- /gen:status -->
> `slm-ocr parse` turns a **document** into Markdown and elements against the engine **simulator**, and the [end-to-end tests](core/tests/test_parse_simulator.py) run it so in CI. No recogniser has been measured yet, so no accuracy, speed or cost figure is published; those come from milestones 4, 5 and 10. On an Apple-silicon Mac, `parse` can also be [tried against a real recogniser](docs/pipeline.md#try-it-on-a-mac), as a smoke test and not a benchmark.

Terms in **bold** are defined in the [glossary](GLOSSARY.md).

---

## 01 · In one minute

<table>
<tr>
<th width="33%" align="left">What it does</th>
<th width="33%" align="left">Who it is for</th>
<th width="33%" align="left">What it holds itself to</th>
</tr>
<tr>
<td valign="top">

A **document**, a PDF, PNG or JPEG, goes in. Out come its Markdown and its **elements**: typed pieces of content, each with its page, bounding box, position in reading order, status and, where the **recogniser** gives one, a confidence. The output follows a versioned JSON Schema, so it can be validated.

</td>
<td valign="top">

Teams building **data extraction**, **multimodal RAG** or **OCR pipelines** who want to run the parsing themselves. It is being built to run on their own hardware or on serverless GPUs, to swap recognisers without rewriting the pipeline, and to say which part of a page failed.

</td>
<td valign="top">

A failed **region** is a failed element, never an empty success. Every published figure is measured and sourced. One contract for two **targets**, one built and one planned, and one suite to check both. The code is developed and tested without a GPU.

</td>
</tr>
</table>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/numbers-dark.svg">
  <img alt="By the numbers, each measured or counted: 99% line and branch coverage (Python: the pipeline and the contract suite, in just check); 143 MB layout runtime installed (ONNX Runtime, against 902 MB for PyTorch and transformers); 0.57–1.16 s layout detection per page (on CPU, pre-processing included, 4-vCPU CI runners); 33 deviations from the reference (each with what it does instead, and why)." src="docs/assets/numbers-light.svg" width="100%">
</picture>

<!-- gen:sources -->
<sub>**Sources.** Coverage: `just check` on `main` at `cf8f0d6` (`v0.3.0`) plus this README's changes, on an Apple M6, macOS 27.2.1, Python 3.12.16, 2026-12-23. Install size and time per page: [ADR 0007](docs/adr/0007-layout-detection-on-onnx-runtime.md), which gives the hardware, versions and runs. Deviations: the 33 rows of [`docs/deviations.md`](docs/deviations.md).</sub>
<!-- /gen:sources -->

---

## 02 · The pipeline

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/pipeline-dark.svg">
  <img alt="Figure 1, the pipeline, built in milestone 3. Six steps, left to right: document (PDF, PNG or JPEG, checked by signature), page triage (signals per page; every page goes on), layout (PP-DocLayoutV3 on ONNX Runtime, CPU), recognition (a request per region, through the engine), assembly (typed elements in reading order) and output (Markdown plus result.v1 JSON). A single-stage recogniser skips layout and reads the whole page. Below, three guarantees: a failed region is a failed element (fixes R8); no file written and no host contacted but the engine (fixes R9 and S3); one limit on requests in flight (fixes P1)." src="docs/assets/pipeline-light.svg" width="100%">
</picture>

The pipeline is a library first: a `Pipeline` is built once, loads the layout model and holds the **engine** client, and `await pipeline.parse(document)` returns the result, its outcome (`succeeded`, `partial` or `failed`) and a parse report. The [worker](docs/worker.md) calls it, and the Modal target will call the same library.

| Step | What happens | Where |
|---|---|---|
| Document | Judged by its signature, not its name; at most 10 MiB; pages rasterised one at a time at 200 DPI | [`documents.py`](core/src/slm_ocr/pipeline/documents.py) |
| Page triage | Records per page what the later **digital-page** path needs; every page goes on for now | [`triage.py`](core/src/slm_ocr/pipeline/triage.py) |
| Layout detection | PP-DocLayoutV3's official ONNX export on ONNX Runtime, on CPU; weights fetched once at a pinned revision and SHA-256 | [`layout_onnx.py`](core/src/slm_ocr/pipeline/layout_onnx.py), [`layout.py`](core/src/slm_ocr/pipeline/layout.py) |
| Recognition | Each region cropped to its **recogniser profile** and sent to an OpenAI-compatible engine, under one limit on requests in flight | [`recognition.py`](core/src/slm_ocr/pipeline/recognition.py), [`engine_recogniser.py`](core/src/slm_ocr/pipeline/engine_recogniser.py) |
| Assembly | Recognised text normalised by type into elements; Markdown rendered from them, with recognised text escaped | [`assembly.py`](core/src/slm_ocr/pipeline/assembly.py), [`markdown.py`](core/src/slm_ocr/pipeline/markdown.py) |
| Both shapes | **Two-stage** (layout, then a request per region) and **single-stage** (a whole page per request) behind one interface | [`parsing.py`](core/src/slm_ocr/pipeline/parsing.py) |

> *A failed region is reported as failed, never as an empty success.* The SDK the reference uses returns empty text for a region that failed and still marks the document done (defect R8). Here a failed element carries an error and no text, and a result with one is `partial`.

---

## 03 · The output

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/output-dark.svg">
  <img alt="Figure 2, one result, from the contract's hand-written example, not pipeline output. Page 1 is drawn from its elements' bounding boxes: a page header, the title Quarterly report, a section heading, a paragraph, a list item, a table, a caption, a footnote and a page number, each labelled with its type. Beside it, the Markdown the pipeline renders from those elements, and the title element as JSON with its id, type, page, bounding box, reading order, status, text, layout label and confidence." src="docs/assets/output-light.svg" width="100%">
</picture>

The figure is drawn from [`contracts/examples/valid/two-stage-pdf.json`](contracts/examples/valid/two-stage-pdf.json), an example written by hand to show the contract, not pipeline output: its `confidence`, for one, is made up, and the pipeline sets none today. The Markdown shown is what the pipeline's own `to_markdown` makes of the example's elements, which differs from the example's `markdown` field.

- **Bounding boxes** are fractions of the page, origin top left, so they do not depend on the resolution a page was rasterised at.
- **Page furniture** (headers, footers, page numbers) is kept as typed elements and left out of the Markdown, so a consumer can decide what to do with it.
- **Every element has a status.** A failed one carries an `error` and no `text`, so a failure cannot pass for empty content.
- **Nothing is null.** A field that does not apply is absent, and `schema_version` follows Semantic Versioning.

The full rules are in [`contracts/README.md`](contracts/README.md#the-result), and the schema is [`contracts/result.v1.schema.json`](contracts/result.v1.schema.json).

---

## 04 · Two targets, one contract

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/targets-dark.svg">
  <img alt="Figure 3, two targets behind one contract. In the middle, the contract: POST /v1/jobs, GET /v1/jobs/{id}, GET /v1/jobs/{id}/result, result.v1, JSON Schema and Problem Details, in place since milestone 2, with one contract suite for both targets. On the left, the Kubernetes target (in place: M7, M8, M9 · current: M12): Envoy Gateway, a Rust API on Axum, Redis Streams, a worker running the pipeline and an engine, with the simulator on kind. On the right, the Modal target (current: M4, M6): proxy authentication, a Modal app that spawns and polls, the pipeline in a function, and an engine on a GPU that scales to zero. Both share the contract and the pipeline." src="docs/assets/targets-light.svg" width="100%">
</picture>

Standing GPU clusters are out of reach, and the only real-GPU venue is Modal, which has no node pools or KEDA. So there are two targets for one contract ([ADR 0001](docs/adr/0001-two-targets-one-contract.md)): a Kubernetes target, the reference's subject, proven in CI on kind with a simulator and fake GPUs (milestones 7, 8 and 9; its gateway is milestone 12), and a Modal target, the only place real GPUs will run (milestones 4 and 6). They share only the contract and the pipeline; queueing and scaling differ by design. On the [Kubernetes target](docs/kubernetes.md), the Rust API queues a job for each document it accepts, which the [worker](docs/worker.md) takes, parses with the pipeline and finishes. KEDA scales the worker and the engine from zero and back, Prometheus scrapes every program, and Grafana dashboards are kept in the repository. The engine there is the simulator: no real engine or GPU has run on it.

A **job**, as the [OpenAPI document](contracts/openapi.yaml) describes it: the client submits one document as multipart and gets `202` with the job's ID and `Location`, reads its status (`queued`, `running`, then `succeeded`, `partial` or `failed`) until it is finished, then reads the result, Markdown and elements. Both targets are to serve it the same way; the Kubernetes target does.

The contract was written before any implementation ([ADR 0006](docs/adr/0006-contracts-are-written-first.md)). Errors are Problem Details (RFC 9457) with a stable code, a status read never carries the result, and the [contract suite](docs/contract.md) holds any running target to all of it over HTTP: `just contract <base-url>`.

---

## 05 · What differs from the reference

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/defects-dark.svg">
  <img alt="Figure 4, the reference's defect register: 32 defects in 5 categories, reliability (R1 to R10), autoscaling (A1 to A5), performance (P1 to P6), security (S1 to S6) and process (Q1 to Q5), each tile showing the milestones that fix it. As of 2026-12-26: 22 fixed, 2 partly fixed, 5 in a current milestone, 1 planned, 2 not scheduled. 30 of 32 are assigned to a milestone; P6 and Q4 have none yet. Marked inferred in the register: R9, A1, A2, A4, P4 and P5." src="docs/assets/defects-light.svg" width="100%">
</picture>

<!-- gen:defects -->
The reference is a well-made course, and its architecture is the one followed here. Reading its code at commit [`3271469`](https://github.com/neural-maze/production-ocr-course/tree/3271469) and the code of the SDK it uses turned up 32 defects ([the register](plans/00-reference-analysis.md#5-defect-and-gap-register)). The **Fixes** lines of the [plan](plans/02-milestones.md) give 29 of them a milestone; deviation V17 covers Q3; P6 and Q4 have none yet. Nothing was run against a GPU, so effects at run time are inferences until measured; the register marks R9, A1, A2, A4, P4 and P5 as inferred outright.
<!-- /gen:defects -->

The design choices are recorded one row each in the [deviations register](docs/deviations.md). Some of them, with where each stands, as that register records it:

<!-- gen:comparison -->
| | The reference at `3271469` | This project | Where it stands |
|---|---|---|---|
| **Delivery** | Job IDs go on a Redis list (`LPUSH`) and are popped off it (`BRPOP`), so a worker that dies mid-batch loses its jobs, and one exception marks the whole batch `failed`<br><sub>[`main.rs` 151](https://github.com/neural-maze/production-ocr-course/blob/3271469/client_rt_producer/src/main.rs#L151), [`worker.py` 105](https://github.com/neural-maze/production-ocr-course/blob/3271469/client_rt_consumer/worker.py#L105), [86–90](https://github.com/neural-maze/production-ocr-course/blob/3271469/client_rt_consumer/worker.py#L86-L90); defects R1, R2</sub> | Redis Streams with a consumer group: acknowledgement on completion, reclaim from dead workers, a dead-letter stream after repeated failure (V6) | **In place** (M7, M8, M9) |
| **Failures** | A region whose request fails comes back as empty text, and the document is still `done`<br><sub>in the SDK it calls: [analysis §2.3](plans/00-reference-analysis.md#23-what-the-glm-ocr-sdk-actually-does-inside-parse-sdk); defects R8</sub> | A failed element carries an error and no text, and a result with one is `partial` or `failed` (V5) | **In place** (M2, M3) |
| **Storage** | Each document is stored base64-encoded in a Redis hash that never expires; a status poll fetches the whole hash, payload included, until the job succeeds<br><sub>[`main.rs` 128–146](https://github.com/neural-maze/production-ocr-course/blob/3271469/client_rt_producer/src/main.rs#L128-L146), [188](https://github.com/neural-maze/production-ocr-course/blob/3271469/client_rt_producer/src/main.rs#L188), [`worker.py` 79–83](https://github.com/neural-maze/production-ocr-course/blob/3271469/client_rt_consumer/worker.py#L79-L83); defects R3, R5</sub> | Raw bytes behind a storage interface, an expiry on every per-job key, and a status read that never touches the payload (V7) | **In place** (M7) |
| **Input** | The file type is taken from the file name<br><sub>[`main.rs` 119](https://github.com/neural-maze/production-ocr-course/blob/3271469/client_rt_producer/src/main.rs#L119); defects R7</sub> | The type judged by file signature (PDF, PNG or JPEG), within 10 MiB: the contract states it and the pipeline does it; the targets are to serve it (V18) | **In place** (M2, M7)<br>Planned (M6) |
| **Layout** | PP-DocLayoutV3 on PyTorch and `transformers`, on a GPU<br><sub>[`config.yaml` 194](https://github.com/neural-maze/production-ocr-course/blob/3271469/client_rt_consumer/config.yaml#L194), [`Dockerfile` 16–22](https://github.com/neural-maze/production-ocr-course/blob/3271469/client_rt_consumer/Dockerfile#L16-L22)</sub> | The model's ONNX export on ONNX Runtime, on CPU: about a sixth of the install size and two thirds of the memory (V19) | **In place** (M3) |
| **Checks** | No tests, CI or lint configuration<br><sub>none in [the tree](https://github.com/neural-maze/production-ocr-course/tree/3271469); defects Q1, Q2</sub> | A protected `main`, with lint, strict types and tests required on every change, and a budget guard in front of GPU runs (V16) | **In place** (M1, M4) |
| **Figures** | The README's throughput figure is one published for a different model, GLM-OCR, not a measurement of its own stack<br><sub>[`README.md` 147](https://github.com/neural-maze/production-ocr-course/blob/3271469/README.md#L147), [analysis §4](plans/00-reference-analysis.md#4-claims-versus-what-the-code-does)</sub> | Each published figure measured, with its hardware, versions and command, and charts generated from committed result files (V11) | Planned (M5, M10, M13) |
<!-- /gen:comparison -->

**In place** means built and merged; **Planned** names the milestone that builds it. Every deviation, with its reason and the decision it cites, is in [`docs/deviations.md`](docs/deviations.md). Verified defects will be reported to the reference repository with reproductions, each drafted for the owner's approval first (D32).

---

## 06 · Status

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/milestones-dark.svg">
  <img alt="Figure 5, status by milestone as of 2026-12-26: 6 of 13 milestones shipped. After milestone 3 the plan splits into two tracks, Track A (no GPU): 7 then 8 then 9 then 12; Track B (on Modal): 4 then 5 then 6 then 10 then 11, and both lead to milestone 13. 1 Foundation: done (v0.1.0); 2 Contracts: done (v0.2.0); 3 Pipeline: done (v0.3.0); 4 Inference on Modal: current; 5 Evaluation harness: current; 6 Modal target: current; 7 Rust API: done (v0.4.0); 8 Worker: done (v0.5.0); 9 Kubernetes target and autoscaling: done (v0.6.0); 10 Benchmark campaign: planned; 11 Efficiency and accuracy experiments: planned; 12 Gateway and MCP tool: current; 13 Showcase: planned. Milestones 4, 5, 6, 10 and 11 run real GPUs." src="docs/assets/milestones-light.svg" width="100%">
</picture>

After milestone 3 the work runs as two tracks that do not depend on each other, agreed on 2026-12-23: track A, milestones 7, 8, 9 and 12, with no GPU, and track B, milestones 4, 5, 6, 10 and 11, on Modal. Milestone 13 comes after both. Milestones 7, 8 and 9 are complete: the [API](docs/api.md) takes documents and keeps them and their jobs as the [job store layout](docs/job-store.md) says, and the [worker](docs/worker.md) parses each job and finishes it. [Tests with real worker processes](docs/worker.md#what-the-exit-evidence-shows) show a killed worker's job finishing on another and, with a second worker, a poisoned job dead-lettered without holding up the jobs behind it, and CI runs the contract suite against the API with the worker, the simulator as its engine. On a kind cluster, CI shows the stack [going from no worker and no engine to many and back](docs/kubernetes.md#from-zero-and-back) with every job finished, the engine again the simulator and the GPUs fake. On track A, milestone 12, the gateway and the MCP tool, is current: the [MCP tool](docs/mcp.md), with which an agent parses a local file, is in place against the in-memory implementation. On track B, milestone 5, the evaluation harness, and milestone 6, the Modal target, run beside milestone 4, whose GPU tasks wait for January; milestone 5's [result files](results/README.md) have their format, and none is committed yet. Each milestone starts with its task breakdown and ends with a tagged release. The [milestone plan](plans/02-milestones.md) gives each one's scope and the evidence that ends it, and [GitHub's milestones](https://github.com/daharalabs/slm-ocr-pipeline/milestones) are the live record.

---

## 07 · Run it yourself

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/replicate-dark.svg">
  <img alt="Figure 6, run it yourself in eight steps with no GPU: 1 git clone; 2 install the tools (uv, rustup, just and Docker); 3 uv sync; 4 just fetch-models; 5 just check; 6 just sim; 7 slm-ocr parse; 8 just contract." src="docs/assets/replicate-light.svg" width="100%">
</picture>

Everything below runs on a laptop, with no GPU and no account anywhere. The recordings were made on macOS. The commands are written for a POSIX shell (bash or zsh); the `just` recipes also run from PowerShell.

[The Kubernetes target](docs/kubernetes.md#running-it) can be run on a laptop too, on a kind cluster with the simulator as its engine; it needs about 8 GiB of memory for Docker.

The whole path in one block, with [uv](https://docs.astral.sh/uv/), [rustup](https://rustup.rs/), [just](https://just.systems/) and [Docker](https://docs.docker.com/get-started/get-docker/) installed and Docker running:

```sh
git clone https://github.com/daharalabs/slm-ocr-pipeline.git
cd slm-ocr-pipeline
rustup install
uv sync --locked
just fetch-models
just check
docker compose up --detach --wait
uv run slm-ocr parse contracts/examples/documents/two-page-text.pdf --engine-url http://127.0.0.1:18000 --model test/recogniser --profile glm-ocr --output result.json --markdown result.md
docker compose down
```

Step by step:

### 1 · Clone

```sh
git clone https://github.com/daharalabs/slm-ocr-pipeline.git
cd slm-ocr-pipeline
```

### 2 · Install the tools

| Tool | What it is for | |
|---|---|---|
| [uv](https://docs.astral.sh/uv/) | Python 3.12, the virtual environment and the locked dependencies; it fetches Python itself | required |
| [rustup](https://rustup.rs/) | The pinned Rust toolchain, from `rust-toolchain.toml`; run `rustup install` once in the checkout | required |
| [just](https://just.systems/) | The project's commands | required |
| [Docker](https://docs.docker.com/get-started/get-docker/) with Compose | The engine simulator, for steps 6 and 7; without it, the tests that need it are skipped, with the reason | needed to parse |

### 3 · Sync

```sh
uv sync --locked
```

This creates `.venv` with the pipeline (`slm_ocr`), the worker (`slm_ocr_worker`), the contract suite (`slm_ocr_contract`), the Modal target's package (`slm_ocr_modal`) and the development tools, at the versions in `uv.lock`.

### 4 · Fetch the layout model

```sh
just fetch-models
```

Downloads PP-DocLayoutV3's ONNX export, about 130 MB, from a URL pinned to a revision, checks each file's SHA-256 and only then puts it in place, under `~/.cache/slm-ocr/models` (or `SLM_OCR_MODELS_DIR`). Parsing never downloads anything.

### 5 · Check

```sh
just check
```

Lint, strict type-checking and tests, Python then Rust: the same gate CI runs. It changes no tracked files. With Docker running and the layout model fetched, no test is skipped on Linux; elsewhere only the few tests of Linux-only process limits are.

<img alt="A terminal running the two halves of just check: cargo fmt, clippy and cargo test over the Rust workspace, then ruff, pyright and pytest over the Python packages, ending with the coverage report and every test passed. Played back ten times faster than it ran." src="docs/assets/terminal/check.gif" width="100%">

<sub>Recorded from [`docs/assets/tapes/check.tape`](docs/assets/tapes/check.tape), which runs the two halves of `just check` Rust first, so that the last screen shows the Python summary; played back ten times faster than it ran. The layout timings it prints are from this Mac while the whole suite runs, so they are not the figures of [ADR 0007](docs/adr/0007-layout-detection-on-onnx-runtime.md) above, measured on CI runners.</sub>

### 6 · Start the simulator

```sh
just sim
```

The [simulator](docs/simulator.md) answers like an OpenAI-compatible engine without loading a recogniser, on `127.0.0.1:18000`. It says nothing about quality, speed or cost, so no published figure comes from it. `just sim` runs in the foreground: leave it running, carry on in a second terminal, and stop it with <kbd>Ctrl</kbd>+<kbd>C</kbd>. To run it in the background instead, as the recording does, use `docker compose up --detach --wait`, and `docker compose down` to stop it.

Ask it something:

```sh
curl -s http://127.0.0.1:18000/v1/chat/completions -H 'Content-Type: application/json' -d '{"model": "test/recogniser", "messages": [{"role": "user", "content": "hello"}]}'
```

The reply is a chat completion that echoes the message (shortened here):

```text
{
  "object": "chat.completion",
  "model": "test/recogniser",
  "choices": [
    {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "hello"}}
  ],
  …
}
```

<img alt="A terminal starting the simulator's two services with docker compose, then sending one a chat completion with curl; it echoes the message hello back." src="docs/assets/terminal/simulator.gif" width="100%">

<sub>Recorded from [`docs/assets/tapes/simulator.tape`](docs/assets/tapes/simulator.tape), which shows the reply's `message` only.</sub>

### 7 · Parse a document

```sh
uv run slm-ocr parse contracts/examples/documents/two-page-text.pdf --engine-url http://127.0.0.1:18000 --model test/recogniser --profile glm-ocr --output result.json --markdown result.md
```

It writes the result as JSON and the Markdown, and exits with 0 when no element failed, 3 when some did and 1 when the parse failed, so a script cannot mistake a partial result for success. The simulator echoes what it is sent, so each element's text is the image and the prompt it was sent, not the words on the page. [The pipeline](docs/pipeline.md) describes every option.

<img alt="A terminal running slm-ocr parse on a two-page PDF against the simulator, then showing exit code 0 and, from the result, two pages, the element types and no failed element." src="docs/assets/terminal/parse.gif" width="100%">

<sub>Recorded from [`docs/assets/tapes/parse.tape`](docs/assets/tapes/parse.tape).</sub>

### 8 · Hold a target to the contract

```sh
just serve-memory                         # in one terminal: the in-memory implementation
just contract http://127.0.0.1:18010      # in another: the contract suite against it
```

`just serve-memory` also runs in the foreground; stop it with <kbd>Ctrl</kbd>+<kbd>C</kbd>. The suite takes any target's base URL, with headers for its perimeter; [running the contract suite](docs/contract.md) explains the options and what a run needs from a target.

<img alt="A terminal running just contract against the in-memory implementation: the contract suite's tests of reading and submitting jobs, all passed." src="docs/assets/terminal/contract.gif" width="100%">

<sub>Recorded from [`docs/assets/tapes/contract.tape`](docs/assets/tapes/contract.tape).</sub>

---

## 08 · Benchmarks

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/benchmarks-dark.svg">
  <img alt="Figure 7, benchmarks: an empty accuracy-versus-cost chart marked no figures yet, with first scores in milestone 5 and the full chart in milestone 10. To be measured: accuracy on OmniDocBench v1.6 and olmOCR-bench with their official scorers (milestones 5 and 10); throughput (milestone 5); cost per 1,000 pages (milestones 5 and 10); cold start (milestones 4 and 6). The harness is trusted only after it reproduces one published score." src="docs/assets/benchmarks-light.svg" width="100%">
</picture>

**No accuracy, throughput or cost figure is published yet.** The claim this project works toward is the lowest measured cost per accurately parsed page among open self-hosted pipelines, shown as an accuracy-versus-cost chart ([ADR 0004](docs/adr/0004-compete-on-accuracy-versus-cost.md)).

| What | How | When |
|---|---|---|
| Accuracy | OmniDocBench v1.6 and olmOCR-bench with their official scorers, plus permissively licensed documents of our own; the harness must first reproduce one published score | Milestone 5, then 10 |
| Throughput and latency | Pages per second and latency percentiles at a stated concurrency | Milestone 5 |
| **Cost per 1,000 pages** | The compute consumed, at a stated GPU, concurrency and warm state | Milestones 5 and 10 |
| **Cold start** | Container start, weights load and first token, per engine | Milestones 4 and 6 |
| Comparisons | Recognisers on vLLM and SGLang; Docling, MinerU, Marker, olmOCR, the PaddleOCR-VL pipeline and the GLM-OCR SDK on the same GPU; four hosted services on a 500-page subset | Milestone 10 |

Every published figure will state its hardware, versions and the command that produced it, and every chart in this README will be generated from a committed result file.

---

## 09 · The stack

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/stack-dark.svg">
  <img alt="Figure 8, the stack. The pipeline: Python 3.12 (pipeline, tooling, in use), ONNX Runtime (layout on CPU, in use), PDFium (via pypdfium2, in use), Pillow (image decoding, in use), NumPy (model input, in use), Pydantic (result types, in use), HTTPX (engine client, in use), Hugging Face (pinned weights, in use); Contracts and tests: OpenAPI 3.1 (HTTP contract, in use), JSON Schema (result.v1, in use), pytest (tests, suite, in use), Schemathesis (generated requests, in use), Docker (runs the simulator, in use); Toolchain: uv (Python, lock file, in use), Ruff (lint, format, in use), Pyright (strict types, in use), Rust (the API, in use), Axum (the HTTP API, in use), Tokio (async runtime, in use), just (task runner, in use), pre-commit (hooks, secrets, in use), GitHub Actions (CI, releases, in use); Serving and targets: vLLM (engine, planned, milestone 4), SGLang (second engine, planned, milestone 4), Modal (GPUs, a target, planned, milestone 4, 6), Valkey (job streams, in use), Kubernetes (a target, on kind, in use), KEDA (scales on the queue, in use), Prometheus (metrics, in use), Grafana (dashboards, in use), Envoy Gateway (keys, rate limits, planned, milestone 12)." src="docs/assets/stack-light.svg" width="100%">
</picture>

Python is for the pipeline, the Kubernetes target's worker (milestone 8) and the tooling, and will run the Modal target (milestone 6). Rust is for the Kubernetes target's API (D11, milestone 7), which takes documents and answers for their jobs today. That target is deployed with Kustomize and scaled by KEDA (milestone 9). Each new dependency is checked against the licence rules in [ADR 0005](docs/adr/0005-licence-and-terms-constraints.md), and the layout model's licence and every adapted source are recorded in [`NOTICE`](NOTICE).

---

## 10 · Contributing

**Start here:** pick one of the [open issues](https://github.com/daharalabs/slm-ocr-pipeline/issues), or open one with the [task](https://github.com/daharalabs/slm-ocr-pipeline/issues/new?template=task.yml), [bug](https://github.com/daharalabs/slm-ocr-pipeline/issues/new?template=bug.yml) or [experiment](https://github.com/daharalabs/slm-ocr-pipeline/issues/new?template=experiment.yml) form.

Every change, whoever writes it, takes the same path to `main`:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/contributing-dark.svg">
  <img alt="Figure 9, the path of a change, in seven steps: 1 Issue, acceptance criteria, by the author; 2 Branch, type/N-slug from main, by the author; 3 Change, test first; just check, by the author; 4 Pull request, ci-ok and pr-title green, by the author; 5 Review, inline, cold, by another session; 6 Answers, every comment, by the author; 7 Merge, by squash, by the owner." src="docs/assets/contributing-light.svg" width="100%">
</picture>

- **One issue, one pull request**, sized for one working session, with each acceptance criterion backed by a test or captured evidence.
- **Review happens in a different session** from the one that wrote the change, as inline comments; the owner merges.
- **Only measured figures.** Anything adapted from another project is recorded in `NOTICE`. GPU spend and outward actions wait for the owner.
- **The README's figures are generated**, and so are the counts and status it repeats from them. Edit [`docs/assets/showcase.toml`](docs/assets/showcase.toml) or the source a figure draws on, then run `just readme-figures`; [`docs/assets/README.md`](docs/assets/README.md) explains each one.

[`CONTRIBUTING.md`](CONTRIBUTING.md) has the whole path, the local checks, CI and releases. [`CLAUDE.md`](CLAUDE.md) gives the same workflow as instructions for AI coding agents.

---

## 11 · Project documents

The plans, decisions and working rules are kept in the repository.

<details>
<summary>Show the documents</summary>

| Document | What it holds |
|---|---|
| [Milestone plan](plans/02-milestones.md) | The thirteen milestones: their order, scope and the evidence that ends each one |
| [Pipeline](docs/pipeline.md) | What `slm-ocr parse` does to a document, and how to run and configure it |
| [Contracts](contracts/) | The HTTP contract (OpenAPI 3.1), the versioned output schema, and examples |
| [Contract suite](docs/contract.md) | How to check any target against the contract |
| [Kubernetes target](docs/kubernetes.md) | The stack on kind: how to run it, scaling, network policies, metrics, dashboards and the job store's sizing |
| [API](docs/api.md) | The Kubernetes target's HTTP API, in Rust: how to configure and run it |
| [Worker](docs/worker.md) | The Kubernetes target's worker: how a job moves through it, how it fails and recovers, and how to run and configure it |
| [Job store](docs/job-store.md) | Where the API and the worker keep documents and jobs, and the layout both follow |
| [Simulator](docs/simulator.md) | The engine stand-in that the tests and CI use instead of a GPU |
| [Result files](results/README.md) | What a benchmark run records, in which format, and what of a run is committed |
| [Benchmarks](docs/benchmarks.md) | The accuracy-versus-engine-cost chart and the tables, generated from result files; none is committed yet |
| [Milestone 12 task breakdown](plans/milestone-12-gateway.md) | A current milestone on track A: the gateway's and the MCP tool's tasks and their acceptance criteria |
| [Milestone 6 task breakdown](plans/milestone-06-modal-target.md) | A current milestone on track B: the Modal target's tasks and their acceptance criteria |
| [Milestone 5 task breakdown](plans/milestone-05-evaluation-harness.md) | A current milestone on track B: the evaluation harness's tasks and their acceptance criteria |
| [Milestone 4 task breakdown](plans/milestone-04-inference-on-modal.md) | A current milestone on track B: its tasks and their acceptance criteria |
| [Milestone 9 task breakdown](plans/milestone-09-kubernetes.md) | The completed Kubernetes target and autoscaling milestone, released as `v0.6.0` |
| [Milestone 8 task breakdown](plans/milestone-08-worker.md) | The completed worker milestone, released as `v0.5.0` |
| [Milestone 7 task breakdown](plans/milestone-07-rust-api.md) | The completed Rust API milestone, released as `v0.4.0` |
| [Milestone 3 task breakdown](plans/milestone-03-pipeline.md) | The completed pipeline milestone, released as `v0.3.0` |
| [Milestone 2 task breakdown](plans/milestone-02-contracts.md) | The completed contracts milestone, released as `v0.2.0` |
| [Milestone 1 task breakdown](plans/milestone-01-foundation.md) | The completed foundation milestone, released as `v0.1.0` |
| [Settled decisions](plans/01-decisions.md) | Every design decision agreed so far, by ID |
| [Decision records](docs/adr/) | Why the surprising decisions were made |
| [Deviations from the reference](docs/deviations.md) | Every place this project deliberately differs from the reference, and why |
| [Reference analysis](plans/00-reference-analysis.md) | A study of the reference (the course repository credited below): what it does, its defects by ID, and the recognisers, benchmarks and licences around it |
| [README assets](docs/assets/README.md) | How every figure and recording in this README is made, and the sources and licences of its logos |
| [Glossary](GLOSSARY.md) | The project's vocabulary |
| [Contributing](CONTRIBUTING.md) | How a change reaches `main` |
| [`CLAUDE.md`](CLAUDE.md) | The same workflow as instructions for AI coding agents. [`AGENTS.md`](AGENTS.md) is a symbolic link to it, for agents that read that name |

</details>

---

## Credits and licence

This project is an independent, from-scratch re-implementation of the system taught in the [Production-Grade SLM-Powered OCR Course](https://github.com/neural-maze/production-ocr-course) by The Neural Maze (Miguel Otero Pedrido and Antonio Zarauz Moreno). It follows that course's architecture and learning path. Where it departs from the course's design, the reason is recorded.

The logos in the figures come from [Simple Icons](https://simpleicons.org/) and are used only to name the technologies the project uses; each belongs to its owner. The Rust logo is by the Rust Foundation, used under CC BY ([logo policy](https://rustfoundation.org/policies/logo-policy-and-media-guide/)); the dark figures recolour it, with its shape unaltered. Sources and licences are in [`docs/assets/README.md`](docs/assets/README.md).

Apache-2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
