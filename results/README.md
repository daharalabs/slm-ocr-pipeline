# Result files

A **result file** records one **run**, a pass of one system over a benchmark's pages: what ran, on what, and what was measured. Every figure, table and chart this project publishes about quality, speed or cost is to come from these files. The [milestone 5 breakdown](../plans/milestone-05-evaluation-harness.md) sets out the harness that writes them.

No result file is committed yet. The harness's runners write them, such as [`slm-ocr-bench omnidocbench`](../docs/benchmarks.md#running-omnidocbench), [`slm-ocr-bench olmocrbench`](../docs/benchmarks.md#running-olmocr-bench) and [`slm-ocr-bench throughput`](../docs/benchmarks.md#measuring-throughput-and-engine-cost), and write one of a stand-in engine only into its run directory.

`just bench-chart` draws the [benchmark page](../docs/benchmarks.md) and its chart from these files and nothing else, and `just readme-check`, which CI runs, fails when they differ.

## Layout

```
results/
  schema/result.v1.schema.json                       the format
  <benchmark>/<system>/<YYYY-MM-DD>-<run id>.json    one run each
  <benchmark>/<system>/superseded/                   retired runs
```

The day is the one the run started on, in the time zone of its `started_at`. `just check` reads every file that matches `results/<benchmark>/<system>/*.json`, retired ones too, against both the schema and the models, and fails on one that either refuses, whose engine is not `modal`, or that does not sit where its own contents say. So no figure from the simulator or from a laptop can be committed as a result. It also fails on a file under `results/` whose name, run, system, dataset or recogniser says it is a fixture or made up, as the files the tests draw from do.

## Retiring a run

A point of the chart is one system on one engine and recogniser revision, and takes one accuracy run and one throughput run with 32 recognition requests in flight at most. When such a run is made again on the same engine and recogniser revision, as after a new release, move the older file, unchanged, into a `superseded/` folder beside it (`git mv`). The generator reads only `results/<benchmark>/<system>/*.json`, so a retired run is in no chart or table, and it stays here as what it was. A run is never marked as a diagnostic to take it off the chart.

A run on another engine or recogniser revision retires nothing: once it has both its runs it is a point of its own.

## The format

[`schema/result.v1.schema.json`](schema/result.v1.schema.json) describes the file, and describes each field. The models of [`slm_ocr_bench.results`](../benchmarks/src/slm_ocr_bench/results.py) say the same, and the harness writes through them. A change to the format changes `schema_version`, the schema and the models together. Version 1.1.0 added a page's `completed_seconds`, the engine cost's `layout_priced` and `session_metered_before_given`, and the saturation's `expected_samples` and `share_at_stated_concurrency`; `layout_seconds` became the time the layout detector was busy in the window.

| Field | What it holds |
|---|---|
| `run` | The run's identifier and kind (`accuracy` or `throughput`), its command lines, this repository's commit it was made from (for predictions scored again, the commit they were scored at; `system` keeps the one that parsed), when it started and ended, and, for a diagnostic, what was changed |
| `benchmark` | The benchmark, its dataset at a revision, which pages ran and whether they are a subset, and the official scorer with its commit, environment, pins and configuration |
| `system` | What was measured: this project's pipeline (commit, shape, recogniser profile, layout model, effective configuration and its hash, and the largest document it accepted) or a baseline (tool, version, layout model and effective configuration) |
| `engine` | What served it: the kind (`modal`, `simulator` or `mac-local`), the engine and its version and image digest, the recogniser at a revision, the served name, and on Modal the app, function, GPU and number of containers |
| `client` | The processor's architecture and model, and the operating system, of the machine that sent the pages |
| `scores` | The scorer's figures: overall, sub-metrics, categories and page attributes, with a confidence interval where the scorer gives one |
| `elapsed` | An accuracy run's own wall time and pages per second |
| `pages` | A record for each page: its name, outcome, metrics and seconds, and in a throughput run when it completed. No recognised text |
| `failures` | Counts by kind of the final and the retried failures, a baseline's failed requests, the formulas that could not be rendered and the scorer's fallbacks |
| `pages_over_10_mib` | The pages larger than the pipeline's document limit |
| `throughput` | Pages per second over a stated window, the concurrency or `max_workers`, latency percentiles, the seconds the client's layout detector was busy in the window, and whether the engine was saturated, from how many samples |
| `engine_cost` | The engine container's price per 1,000 pages at its requests and limits, with the price table's source and date, that layout detection is not priced, and as a check the session's metered cost, and whether the reading before it was given by hand |
| `predictions_sha256` | The checksum of the predictions that were scored |

A figure that is not known is absent. It is never estimated, and never `null`; a `null` inside a recorded configuration is the tool's own setting.

## What is committed, and what is not

Committed: scores, per-page metrics keyed by page name, timings, configuration without secrets, versions and commands.

Not committed, and not published anywhere:

- **The month's metered cost on Modal.** A throughput run's `session_metered_usd` is the difference of two readings of it. The readings are the account's, and stay in the run directory; the recorded `cost` command has `DOLLARS` in place of an amount given to it.
- **OmniDocBench's predictions and the scorer's per-sample files.** They hold the dataset's text, and the dataset is for research use only ([ADR 0005](../docs/adr/0005-licence-and-terms-constraints.md)).
- **The raw JSON output of the GLM-OCR SDK.** It holds the text recognised from the dataset's pages.
- **olmOCR-bench's predictions.** ODC-BY would allow them with attribution; they stay out until milestone 10 decides on publishing raw outputs.

Each result file records the SHA-256 of a deterministic archive of the predictions it scored, so that a later rescoring can be matched to them. The datasets are downloaded at run time and never redistributed ([benchmarks](../docs/benchmarks.md#the-datasets)). A result file, like every figure, chart or page draft that sets scores side by side, is shown to the owner privately and approved before any commit holding it is pushed.

## Secrets

The engine's URL, which names the Modal workspace, and every request header's name and value, which hold the proxy's token, are written neither to a result file nor to a log. The writer is given the run's secrets, and takes their parts as secrets too: the host, a Modal host's first label and the workspace name in it (another host's first label only if it is eight characters or longer), a user and password as written, decoded and as `Basic` authentication sends them, and a query's values. In a recorded configuration it leaves out every key that names a header, a key, a token or a URL; it refuses to write a result file in which a secret still appears anywhere; and in a log it replaces each one with `<redacted>`. The engine is identified by its app, function, image digest and served name.

## Whose machine it was

A result file is public, so nothing in it, or in a log, says whose machine the run was on. A recorded command line holds no absolute path: one inside the repository is written from its root, one outside it as `<elsewhere>/` and its last name, and a relative path stays as typed. The writer writes the home directory as `~`. It refuses a result file that still holds a path into another home directory (`/Users/…`, `/home/…` or `C:\Users\…`) the machine's host name, or any `<name>.local` network name, and in a log it replaces each with `<redacted>`.

## Cold starts and smoke output

Milestone 4 records its cold-start timelines in `results/cold-start/` and the Markdown its engines returned for the project's own fixtures in `results/smoke/`, each in a format of its own, which the schema above does not cover ([milestone 4 breakdown](../plans/milestone-04-inference-on-modal.md)). The files come with its GPU tasks, and there is none yet.
