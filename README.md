<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <img alt="slm-ocr-pipeline. Documents in, Markdown and typed elements out, with small open-weight models; two targets, one contract. An animated page is scanned, its regions are outlined, and Markdown and JSON come out." src="docs/assets/hero-light.svg" width="100%">
  </picture>
</p>

<p align="center">
  <a href="#01--in-one-minute">In one minute</a> ·
  <a href="#02--the-pipeline">The pipeline</a> ·
  <a href="#03--the-output">The output</a> ·
  <a href="#04--two-targets-one-contract">Two targets</a> ·
  <a href="#05--what-this-project-fixes-in-the-reference">Fixes</a> ·
  <a href="#06--status">Status</a> ·
  <a href="#07--run-it-yourself">Run it yourself</a> ·
  <a href="#08--benchmarks">Benchmarks</a> ·
  <a href="#09--the-stack">Stack</a> ·
  <a href="#10--contributing">Contributing</a>
</p>

A self-hosted service that turns PDFs and images into Markdown and structured **elements**, using small open-weight models. It re-implements a public course repository, the **reference**, from scratch: the same architecture and learning path, each piece built to production standards the first time, and every defect found in the reference assigned to the milestone that fixes it. It publishes only figures it has measured, with the hardware, versions and command that produced them.

> **Where it stands, 2026-12-23.** Milestones 1 and 2 are released (`v0.1.0`, `v0.2.0`): the repository's guard rails, the HTTP **contract**, the versioned output schema and a **contract suite** that any **target** can be checked with. Milestone 3, the **pipeline**, is in progress: a **document** already becomes Markdown and elements against the engine **simulator**, and the command-line entry point is next. No accuracy, speed or cost figure is published yet; those come from milestones 4, 5 and 10.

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

Teams building **data extraction**, **multimodal RAG** or **OCR pipelines** who want to run the parsing themselves, on their own hardware or on serverless GPUs, swap recognisers without rewriting the pipeline, and know exactly which part of a page failed.

</td>
<td valign="top">

A failed **region** is a failed element, never an empty success. Every figure is measured and sourced. One contract, two **targets**, one suite that checks both. The whole system is developed and tested without a GPU.

</td>
</tr>
</table>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/numbers-dark.svg">
  <img alt="By the numbers, each measured and sourced: 2,076 tests pass in just check (2,072 Python and 4 Rust, 99% line and branch coverage); 143 MB to install the layout runtime, against 902 MB for PyTorch; 0.57 to 1.16 seconds of layout detection per page on a 4-vCPU CI runner; 22 deliberate deviations from the reference." src="docs/assets/numbers-light.svg" width="100%">
</picture>

<sub>**Sources.** Tests: `just check` on `main` at `0aae217` plus the README figure tests of #56, on an Apple M6, macOS 27.2.1, Python 3.12.16, Rust 1.100.1, 2026-12-23. Install size and time per page: [ADR 0007](docs/adr/0007-layout-detection-on-onnx-runtime.md), which gives the hardware, versions and runs. Deviations: the rows of [`docs/deviations.md`](docs/deviations.md).</sub>

---

## 02 · The pipeline

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/pipeline-dark.svg">
  <img alt="Figure 1, the pipeline. Six steps, left to right: document (PDF, PNG or JPEG, checked by signature), page triage (signals per page; every page goes on), layout (PP-DocLayoutV3 on ONNX Runtime, CPU), recognition (a request per region, through the engine), assembly (typed elements in reading order) and output (Markdown plus result.v1 JSON). A single-stage recogniser skips layout and reads the whole page. Below, three guarantees: a failed region is a failed element (fixes R8); no file written and no host contacted but the engine (fixes R9 and S3); one limit on requests in flight (fixes P1)." src="docs/assets/pipeline-light.svg" width="100%">
</picture>

The pipeline is a library first: a `Pipeline` is built once, loads the layout model and holds the **engine** client, and `await pipeline.parse(document)` returns the result, its outcome (`succeeded`, `partial` or `failed`) and a parse report. The worker and the Modal target will call the same library.

| Step | What happens | Where |
|---|---|---|
| Document | Judged by its signature, not its name; at most 10 MiB; pages rasterised one at a time at 200 DPI | [`documents.py`](core/src/slm_ocr/pipeline/documents.py) |
| Page triage | Records per page what the later **digital-page** path needs; every page goes on for now | [`triage.py`](core/src/slm_ocr/pipeline/triage.py) |
| Layout detection | PP-DocLayoutV3's official ONNX export on ONNX Runtime, on CPU; weights fetched once at a pinned revision and SHA-256 | [`layout_onnx.py`](core/src/slm_ocr/pipeline/layout_onnx.py), [`layout.py`](core/src/slm_ocr/pipeline/layout.py) |
| Recognition | Each region cropped to its **recogniser profile** and sent to an OpenAI-compatible engine, under one limit on requests in flight | [`recognition.py`](core/src/slm_ocr/pipeline/recognition.py), [`engine_recogniser.py`](core/src/slm_ocr/pipeline/engine_recogniser.py) |
| Assembly | Recognised text normalised by type into elements; Markdown rendered from them, with recognised text escaped | [`assembly.py`](core/src/slm_ocr/pipeline/assembly.py), [`markdown.py`](core/src/slm_ocr/pipeline/markdown.py) |
| Both shapes | **Two-stage** (layout, then a request per region) and **single-stage** (a whole page per request) behind one interface | [`parsing.py`](core/src/slm_ocr/pipeline/parsing.py) |

> *A failed region is reported as failed, never as an empty success.* The reference's SDK returns empty text for a region that failed and still marks the document done (defect R8). Here a failed element carries an error and no text, and a result with one is `partial`.

---

## 03 · The output

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/output-dark.svg">
  <img alt="Figure 2, one result. Page 1 of the contract's example result is drawn from its elements' bounding boxes: a page header, the title Quarterly report, a section heading, a paragraph, a list item, a table, a caption, a footnote and a page number, each labelled with its type. Beside it, the Markdown the pipeline renders from those elements, and the title element as JSON with its id, type, page, bounding box, reading order, status, text and confidence." src="docs/assets/output-light.svg" width="100%">
</picture>

The figure is drawn from [`contracts/examples/valid/two-stage-pdf.json`](contracts/examples/valid/two-stage-pdf.json), and its Markdown is what the pipeline's own `to_markdown` makes of that example's elements.

- **Bounding boxes** are fractions of the page, origin top left, so they do not depend on the resolution a page was rasterised at.
- **Page furniture** (headers, footers, page numbers) is kept as typed elements and left out of the Markdown, so a consumer can decide what to do with it.
- **Every element has a status.** A failed one carries an `error` and no `text`, so a failure cannot pass for empty content.
- **Nothing is null.** A field that does not apply is absent, and `schema_version` follows Semantic Versioning.

The full rules are in [`contracts/README.md`](contracts/README.md#the-result), and the schema is [`contracts/result.v1.schema.json`](contracts/result.v1.schema.json).

---

## 04 · Two targets, one contract

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/targets-dark.svg">
  <img alt="Figure 3, two targets behind one contract. In the middle, the contract: POST /v1/jobs, GET /v1/jobs/{id}, GET /v1/jobs/{id}/result, result.v1, JSON Schema and Problem Details, in place since milestone 2, with one contract suite checking both targets. On the left, the planned Kubernetes target: Envoy Gateway, a Rust API on Axum, Redis Streams, a worker running the pipeline and an engine, with the simulator on kind. On the right, the planned Modal target: proxy authentication, a Modal app that spawns and polls, the pipeline in a function, and an engine on a GPU that scales to zero. Both share the contract and the pipeline." src="docs/assets/targets-light.svg" width="100%">
</picture>

Standing GPU clusters are out of reach, and the only real-GPU venue is Modal, which has no node pools or KEDA. So the system has two targets that satisfy one contract ([ADR 0001](docs/adr/0001-two-targets-one-contract.md)): a Kubernetes target, the reference's subject, proven in CI on kind with a simulator and fake GPUs; and a Modal target, the only place real GPUs run. Only the contract and the pipeline are shared; queueing and scaling differ by design.

A **job**, as the [OpenAPI document](contracts/openapi.yaml) describes it:

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant T as Target (Kubernetes or Modal)
    C->>T: POST /v1/jobs (one document, multipart)
    T-->>C: 202 Accepted, the job's ID and Location
    loop until the job is finished
        C->>T: GET /v1/jobs/{job_id}
        T-->>C: 200, queued, running, then succeeded, partial or failed
    end
    C->>T: GET /v1/jobs/{job_id}/result
    T-->>C: 200, result.v1: Markdown and elements
```

The contract was written before any implementation ([ADR 0006](docs/adr/0006-contracts-are-written-first.md)). Errors are Problem Details (RFC 9457) with a stable code, a status read never carries the result, and the [contract suite](docs/contract.md) holds any running target to all of it over HTTP: `just contract <base-url>`.

---

## 05 · What this project fixes in the reference

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/defects-dark.svg">
  <img alt="Figure 4, the reference's defect register: 32 defects in five categories, reliability (R1 to R10), autoscaling (A1 to A5), performance (P1 to P6), security (S1 to S6) and process (Q1 to Q5), each tile showing the milestones that fix it. As of 2026-12-23: 3 fixed (Q1, Q2, Q3), 7 being fixed in milestone 3 (R7, R8, R9, P1, P2, P4, S3), 20 planned for later milestones, and 2 not yet scheduled (P6, Q4)." src="docs/assets/defects-light.svg" width="100%">
</picture>

The reference is a well-made course, and its architecture is the one followed here. Reading its code at commit `3271469` turned up the 32 defects above ([the register](plans/00-reference-analysis.md#5-defect-and-gap-register)), and the [plan](plans/02-milestones.md) assigns all but two of them to the milestone that fixes them. The design choices behind those fixes are recorded, one row each, in the [deviations register](docs/deviations.md). A few of them:

| | The reference | This project |
|---|---|---|
| **Delivery** | Job IDs on a Redis list (`LPUSH`, `BRPOP`); a worker that dies mid-batch loses its jobs, and one failure fails the batch | Redis Streams with a consumer group: acknowledged on completion, reclaimed from dead workers, dead-lettered after repeated failure (V6) |
| **Failures** | A failed region comes back as empty text, and the document is still `done` | A failed element carries an error; the job is `partial` or `failed` (V5, V18) |
| **Storage** | Each document base64-encoded in a Redis hash that never expires; every status poll fetches the payload | Raw bytes behind a storage interface, an expiry on every key, and a status read that never touches the payload (V7) |
| **Input** | File type taken from the file name | Judged by signature, PDF, PNG or JPEG, within 10 MiB and a page limit (V18) |
| **Layout** | PP-DocLayoutV3 on PyTorch and `transformers`, on a GPU | The model's ONNX export on ONNX Runtime, on CPU: a sixth of the install, two thirds of the memory (V19) |
| **Proof** | No tests, CI or lint; throughput quoted for a different model | Protected `main`, required CI, and only measured figures, each with its source (V11, V16) |

Every deviation, with its reason and the decision it cites, is in [`docs/deviations.md`](docs/deviations.md). Verified defects will be reported to the reference repository with reproductions, each drafted for the owner's approval first (D32).

---

## 06 · Status

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/milestones-dark.svg">
  <img alt="Figure 5, status by milestone as of 2026-12-23: 2 of 13 milestones shipped. 1 Foundation, released as v0.1.0; 2 Contracts, released as v0.2.0; 3 Pipeline, in progress with 7 of 9 tasks merged; planned: 4 Inference on Modal, 5 Evaluation harness, 6 Modal target, 7 Rust API, 8 Worker, 9 Kubernetes target and autoscaling, 10 Benchmark campaign, 11 Efficiency and accuracy experiments, 12 Gateway and MCP tool, 13 Showcase. Milestones 4, 5, 6, 10 and 11 run real GPUs." src="docs/assets/milestones-light.svg" width="100%">
</picture>

The order keeps GPU spend late and produces measured results early; each milestone ends with a tagged release. The [milestone plan](plans/02-milestones.md) gives each one's scope and the evidence that ends it, and [GitHub's milestones](https://github.com/daharalabs/slm-ocr-pipeline/milestones) are the live record.

---

## 07 · Run it yourself

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/replicate-dark.svg">
  <img alt="Figure 6, run it yourself in eight steps with no GPU: 1 install uv, rustup, just and optionally Docker; 2 git clone; 3 uv sync; 4 just check; 5 just sim; 6 just fetch-models; 7 slm-ocr parse, which arrives with task 3.7; 8 just contract against any target's URL." src="docs/assets/replicate-light.svg" width="100%">
</picture>

Everything below runs on a laptop, with no GPU and no account anywhere. The recordings were made on macOS; the recipes run the same from a POSIX shell and from PowerShell.

### 1 · Install the tools

| Tool | What it is for | |
|---|---|---|
| [uv](https://docs.astral.sh/uv/) | Python 3.12, the virtual environment and the locked dependencies; it fetches Python itself | required |
| [rustup](https://rustup.rs/) | The pinned Rust toolchain, from `rust-toolchain.toml` (run `rustup install` once in the checkout) | required |
| [just](https://just.systems/) | The project's commands | required |
| [Docker](https://docs.docker.com/get-started/get-docker/) with Compose | The engine simulator; without it, the tests that need it are skipped, with the reason | optional |

### 2 · Clone

```sh
git clone https://github.com/daharalabs/slm-ocr-pipeline.git
cd slm-ocr-pipeline
```

### 3 · Sync

```sh
uv sync --locked
```

This creates `.venv` with the pipeline (`slm_ocr`), the contract suite (`slm_ocr_contract`) and the development tools, at the versions in `uv.lock`.

### 4 · Check

```sh
just check
```

Lint, strict type-checking and tests, Python then Rust: the same gate CI runs. It changes no tracked files.

<img alt="A terminal running the two halves of just check: cargo fmt, clippy and cargo test over the Rust workspace, then ruff, pyright and pytest over the Python packages, ending with the coverage report and every test passed. Played back ten times faster than it ran." src="docs/assets/terminal/check.gif" width="100%">

<sub>Recorded from [`docs/assets/tapes/check.tape`](docs/assets/tapes/check.tape), which runs the two halves of `just check` Rust first, so that the last screen shows the Python summary; played back ten times faster than it ran.</sub>

### 5 · Start the simulator

```sh
just sim
```

The [simulator](docs/simulator.md) answers like an OpenAI-compatible engine without loading a recogniser, on `127.0.0.1:18000`. It says nothing about quality, speed or cost, so no published figure comes from it.

<img alt="A terminal starting the simulator's two services with docker compose, then sending one a chat completion with curl; it echoes the message hello back." src="docs/assets/terminal/simulator.gif" width="100%">

<sub>Recorded from [`docs/assets/tapes/simulator.tape`](docs/assets/tapes/simulator.tape), which starts the services in the background so that it can call one.</sub>

### 6 · Fetch the layout model

```sh
just fetch-models
```

Downloads PP-DocLayoutV3's ONNX export, about 130 MB, from a URL pinned to a revision, checks each file's SHA-256 and only then puts it in place, under `~/.cache/slm-ocr/models` (or `SLM_OCR_MODELS_DIR`). Parsing never downloads anything.

### 7 · Parse a document

> [!NOTE]
> The `slm-ocr parse` command arrives with task 3.7 ([#47](https://github.com/daharalabs/slm-ocr-pipeline/issues/47)). Until then, the pipeline runs as a library and through the tests.

```sh
uv run slm-ocr parse contracts/examples/documents/two-page-text.pdf \
  --engine-url http://127.0.0.1:18000 --model test/recogniser --profile glm-ocr \
  --output result.json --markdown result.md
```

It writes the result as JSON and the Markdown, and exits with 0 when no element failed, 3 when some did and 1 when the parse failed, so a script cannot mistake a partial result for success.

<img alt="Placeholder for the recording of slm-ocr parse: the recording is pending until task 3.7 is merged." src="docs/assets/terminal/parse-pending.svg" width="100%">

<sub>The recording comes from [`docs/assets/tapes/parse.tape`](docs/assets/tapes/parse.tape) once task 3.7 is merged.</sub>

### 8 · Hold a target to the contract

```sh
just serve-memory                         # in one terminal: the in-memory implementation
just contract http://127.0.0.1:18010      # in another: the contract suite against it
```

The suite takes any target's base URL, with headers for its perimeter; [running the contract suite](docs/contract.md) explains the options and what a run needs from a target.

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
  <img alt="Figure 8, the stack. In use for the pipeline: Python 3.12, ONNX Runtime, PDFium through pypdfium2, Pillow, NumPy, Pydantic, HTTPX and Hugging Face for pinned weights. Contracts and tests: OpenAPI 3.1, JSON Schema, pytest, Schemathesis and Docker for the simulator. Toolchain: uv, Ruff, Pyright, Rust, Axum, Tokio, just, pre-commit and GitHub Actions. Planned: vLLM and SGLang (milestone 4), Modal (4 and 6), Redis (7), Kubernetes, KEDA, Prometheus and Grafana (9), and Envoy Gateway (12)." src="docs/assets/stack-light.svg" width="100%">
</picture>

Python runs the pipeline, the worker, the Modal target and the tooling; Rust runs the Kubernetes target's API (D11). Each new dependency is checked against the licence rules in [ADR 0005](docs/adr/0005-licence-and-terms-constraints.md), and the layout model's licence and every adapted source are recorded in [`NOTICE`](NOTICE).

---

## 10 · Contributing

Every change, whoever writes it, takes the same path to `main`:

```mermaid
flowchart TB
    subgraph author ["The author"]
        direction LR
        A[Issue] --> B[Branch] --> C[Test first] --> D[Pull request]
    end
    subgraph land ["Checks, review and merge"]
        direction LR
        E{ci-ok, pr-title} -- green --> F[Review] --> G[Answers] --> H[Squash-merge]
    end
    D --> E
```

| Issue | Branch | Test first | Pull request | Checks | Review | Answers | Merge |
|---|---|---|---|---|---|---|---|
| acceptance criteria | `type/N-slug` | `just check`, `just hooks` | a Conventional Commit title | `ci-ok`, `pr-title` | in another session | every comment | the owner, by squash |

- **One issue, one pull request**, sized for one working session, with each acceptance criterion backed by a test or captured evidence.
- **Review happens in a different session** from the one that wrote the change, as inline comments; the owner merges.
- **Only measured figures.** Anything adapted from another project is recorded in `NOTICE`. GPU spend and outward actions wait for the owner.
- **The README's figures are generated.** Edit [`docs/assets/showcase.toml`](docs/assets/showcase.toml) or the source a figure draws on, then run `just readme-figures`; [`docs/assets/README.md`](docs/assets/README.md) explains each one.

[`CONTRIBUTING.md`](CONTRIBUTING.md) has the whole path, the local checks, CI and releases. [`CLAUDE.md`](CLAUDE.md) gives the same workflow as instructions for AI coding agents.

---

## 11 · Project documents

The plans, decisions and working rules are kept in the repository.

| Document | What it holds |
|---|---|
| [Milestone plan](plans/02-milestones.md) | The thirteen milestones: their order, scope and the evidence that ends each one |
| [Contracts](contracts/) | The HTTP contract (OpenAPI 3.1), the versioned output schema, and examples |
| [Contract suite](docs/contract.md) | How to check any target against the contract |
| [Simulator](docs/simulator.md) | The engine stand-in that the tests and CI use instead of a GPU |
| [Milestone 3 task breakdown](plans/milestone-03-pipeline.md) | The current milestone's tasks and their acceptance criteria |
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

---

## Credits and licence

This project is an independent, from-scratch re-implementation of the system taught in the [Production-Grade SLM-Powered OCR Course](https://github.com/neural-maze/production-ocr-course) by The Neural Maze (Miguel Otero Pedrido and Antonio Zarauz Moreno). It follows that course's architecture and learning path. Where it departs from the course's design, the reason is recorded.

The logos in the figures come from [Simple Icons](https://simpleicons.org/) and are used only to name the technologies the project uses; each belongs to its owner. Their sources and licences are in [`docs/assets/README.md`](docs/assets/README.md).

Apache-2.0. See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
