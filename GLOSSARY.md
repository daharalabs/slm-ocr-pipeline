# slm-ocr-pipeline

A self-hosted service that turns documents into Markdown and structured elements using small open-weight models, built to be measured: every quality, speed and cost figure it reports is reproducible.

## Language

### What flows through the system

**Document**:
A file submitted for parsing: a PDF or a single image.
_Avoid_: file, upload, input

**Job**:
One request to parse one document, identified by a job ID and carrying a status until it finishes or fails.
_Avoid_: task (the reference's word; here "task" means a unit of development work), request, ticket

**Page**:
One page of a document.
_Avoid_: sheet, image (a page is not always handled as an image)

**Digital page**:
A page whose text can be read directly from the file.
_Avoid_: born-digital page, native page, text page

**Scanned page**:
A page whose content exists only as pixels.
_Avoid_: image page, raster page

**Region**:
An area of a page found by layout detection, with a label and a bounding box.
_Avoid_: crop, block, box, zone

**Element**:
One unit of parsed output: a typed piece of content with its page, bounding box and position in reading order.
_Avoid_: chunk, segment, result item

### What the system does

**Pipeline**:
The portable core that turns a document into elements.
_Avoid_: SDK, engine, processor

**Page triage**:
The per-page decision of whether recognition is needed at all.
_Avoid_: routing (reserved for choosing between recognisers), classification

**Layout detection**:
Finding and labelling the regions of a page.
_Avoid_: segmentation, layout analysis, layout parsing

**Recognition**:
Turning the pixels of a region or page into text or markup.
_Avoid_: OCR (names the whole field, not this step), inference, transcription

**Recognition kind**:
What a region or a whole page is to be read as: text, a table, a formula or a page. It chooses the prompt.
_Avoid_: task, mode, prompt type

**Two-stage**:
A pipeline shape in which layout detection runs first and recognition runs once per region.
_Avoid_: layout-first, hybrid

**Single-stage**:
A pipeline shape in which one model performs recognition on a whole page with no separate layout detection.
_Avoid_: end-to-end, page-level

### What runs it

**Recogniser**:
A model that performs recognition.
_Avoid_: VLM, SLM, the model, OCR model

**Recogniser profile**:
What depends on which recogniser is used: its prompts, sampling fields, crop geometry, image encoding, table format and token limit. Nothing tuned for one recogniser is applied to another.
_Avoid_: preset, model config, settings

**Engine**:
An inference server that hosts a recogniser behind an OpenAI-compatible API.
_Avoid_: server, backend, runtime

**Simulator**:
An engine stand-in that answers like an engine without loading a recogniser.
_Avoid_: mock, stub, fake engine

**Job store**:
Where the Kubernetes target keeps documents and jobs and hands jobs to workers: a Redis-compatible server and the layout on it (`docs/job-store.md`).
_Avoid_: Redis, database, queue, cache

**Worker**:
The Kubernetes target's service that takes jobs from the job store, runs the pipeline on each and finishes it (`docs/worker.md`).
_Avoid_: processor, consumer (the job stream's name for it)

**Parse process**:
The process of its own, started by a worker, in which one attempt at a job runs.
_Avoid_: child process, subprocess

**Attempt**:
One delivery of a job to a worker that counts against it, whether it ran the pipeline to an end or was lost. A job has a limited number.
_Avoid_: try, retry (only the attempts after the first are retries)

**Dead-letter stream**:
The stream of the job store that keeps one entry for each job a worker gave up on, for operators.
_Avoid_: dead-letter queue, DLQ

**Checker**:
The program that judges one document and exits, run in a process of its own by the Kubernetes target's API and by the Modal target's application.
_Avoid_: validator, parser, scanner

**Stand-in worker**:
A worker stand-in that moves a job through its life by the job store's layout, without parsing the document.
_Avoid_: mock worker, fake worker, stub

**Local delivery**:
A delivery on the Modal target that runs the body of the parse function in the application's own process, in place of a call of a Modal function.
_Avoid_: stand-in delivery, mock delivery, fake delivery

**Session**:
One run of an app on Modal by the launcher, from when it is asked to start until it is stopped.
_Avoid_: job (one parse request), deployment

**Ceiling**:
The most a session can be billed for: every resource at its limit, for the whole session limit.
_Avoid_: estimate, cost

**Budget guard**:
The check made before a session starts, which refuses it when its ceiling does not fit in what is left of the month's budget.
_Avoid_: spend limit (Modal's own setting), quota

**Target**:
A place the whole system is deployed. There are two: the Kubernetes target and the Modal target.
_Avoid_: environment, platform, adapter, deployment

**Contract**:
The HTTP interface and output schema that every target must satisfy.
_Avoid_: API spec, interface

**Contract suite**:
The tests that hold a running target to the contract, over HTTP alone.
_Avoid_: conformance tests, acceptance tests

**In-memory implementation**:
An implementation of the contract with no engine and no storage, for the contract suite to run against.
_Avoid_: mock server, stub API, fake target

### How we judge it

**Reference**:
The public course repository this project re-implements, at its pinned commit.
_Avoid_: upstream, the original, the course

**Baseline**:
A configuration reproduced from someone else's published setup so that ours can be compared against it.
_Avoid_: control, benchmark (a benchmark is a dataset with a scorer)

**Benchmark**:
A public dataset together with its official scorer.
_Avoid_: eval, test set

**Run**:
One pass of a system over a benchmark's pages, recorded in a result file.
_Avoid_: experiment, job (one request to parse one document), session (one run of an app on Modal)

**Run directory**:
Where a **run** keeps its pages' predictions and records, outside the repository, so that it can be resumed.
_Avoid_: cache, work directory

**Result file**:
The JSON file that records one run: what ran, on what, and what was measured (`results/README.md`).
_Avoid_: report (the parse report is one parse's), result (what a job returns)

**Cold start**:
The time from submitting a job while nothing is running to receiving its result.
_Avoid_: warm-up, spin-up time

**Cold-start file**:
The JSON file that records one start from zero, an engine's or a cold start end to end: what ran, on what, and when each point of it was reached (`results/README.md`).
_Avoid_: result file (a benchmark run's), timeline (the points alone)

**Cost per 1,000 pages**:
The price of the compute consumed to parse 1,000 pages at a stated hardware, concurrency and warm state.
_Avoid_: price per page, unit cost

**Engine cost**:
The price of the **engine**'s container alone, warm, to parse 1,000 pages. It leaves out the compute outside it, such as layout detection on the client, so it is not the **cost per 1,000 pages**.
_Avoid_: cost, GPU cost
