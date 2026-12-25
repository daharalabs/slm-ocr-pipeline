# Benchmarks

This project measures quality on two public **benchmarks**, OmniDocBench and olmOCR-bench, each with its official scorer. The [milestone 5 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-05-evaluation-harness.md) sets out what will be measured and how.

Every score, speed and cost of ours on this page comes from a **result file** under [`results/`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/results/README.md), which records one **run**: what ran, on what, the commands and what was measured. The exception is the published reference figures, which are other people's: the generator keeps each with its source, and the page labels it as published. The part below between the two `gen:results` comments is generated from those files by `just bench-chart`; `just readme-check`, which CI runs, fails when it differs from them.

## Reading the chart

- **One point per system**, on one **engine** and **recogniser** revision: its OmniDocBench overall score from its accuracy run, against its engine cost from its throughput run, our **pipeline**'s with 32 recognition requests in flight at most and the GLM-OCR SDK **baseline**'s as shipped.
- **Engine cost per 1,000 pages** is the price of the engine's container alone, warm, at what it requests and before credits. Layout detection on the client's computer is not priced, so this is not the whole cost of the compute that parses the pages. The price at the container's limits is given beside it as the upper bound, since CPU and memory are billed on the higher of what is requested and what is used.
- **Saturation.** A point says whether the engine was saturated over the measured window. Where it was not, something else limited the rate, and the engine was partly idle.
- **Published figures** are other people's. They are shown only as reference marks, each with its source, and are never drawn as points.

## Results

<!-- gen:results -->
No result file is committed yet, so there is no score, cost or chart to show.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/accuracy-cost-dark.svg">
  <img alt="An empty accuracy-versus-cost chart: no figures yet, because no system has both an OmniDocBench overall score and an engine cost in the result files." src="assets/accuracy-cost-light.svg" width="100%">
</picture>
<!-- /gen:results -->

## The datasets

Neither dataset is part of this repository. The harness downloads each one when it is asked to, from the Hugging Face Hub at a pinned revision, and the project never redistributes either of them ([ADR 0005](adr/0005-licence-and-terms-constraints.md)).

| Benchmark | What it is, as its card describes it | Dataset and pinned revision | Disk |
|---|---|---|---|
| OmniDocBench, version v1.6 | 1,651 pages of 10 document types, scored on their text, tables, formulas and reading order | [`opendatalab/OmniDocBench`](https://huggingface.co/datasets/opendatalab/OmniDocBench/tree/aa1ee96d106dbe53d0ae59474d75c6e6d9b53fec) at `aa1ee96d106dbe53d0ae59474d75c6e6d9b53fec` | 1,550,688,430 bytes (about 1.6 GB) in 1,662 files |
| olmOCR-bench | 1,403 PDF files with 7,010 unit tests of what a good conversion to Markdown keeps; English | [`allenai/olmOCR-bench`](https://huggingface.co/datasets/allenai/olmOCR-bench/tree/54a96a6fb6a2bd3b297e59869491db4d3625b711) at `54a96a6fb6a2bd3b297e59869491db4d3625b711` | 356,940,588 bytes (about 357 MB) in 1,418 files |

### Licences and terms

**OmniDocBench.** The card declares no licence. Its copyright statement says:

> The dataset is for research purposes only and not for commercial use.

So its pages, its ground truth and anything that holds their text, the predictions and the scorer's per-sample files included, are neither committed nor published here.

**olmOCR-bench.** The card says:

> This dataset is licensed under ODC-BY-1.0. It is intended for research and educational use in accordance with AI2's [Responsible Use Guidelines](https://allenai.org/responsible-use).

The licence asks that what is published from the database says where it came from; [`NOTICE`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/NOTICE) credits it.

### Fetching

```
just bench-fetch omnidocbench
just bench-fetch olmocrbench
```

Each runs `slm-ocr-bench fetch <benchmark>`, which prints the directory it writes to, `~/.cache/slm-ocr/benchmarks/<benchmark>/<revision>/`, and writes nothing into the repository.

Every file has its size and SHA-256 in a committed manifest, in [`benchmarks/src/slm_ocr_bench/manifests/`](https://github.com/daharalabs/slm-ocr-pipeline/tree/main/benchmarks/src/slm_ocr_bench/manifests/). A file is downloaded over verified TLS from a URL that names the revision's commit (a redirect is followed only to the same host, `huggingface.co` or a host under `hf.co`), written under a temporary name, and renamed only once its size and SHA-256 are right. A file that is already there is hashed again, not trusted: if it is right it is kept, and if not it is fetched anew. A fetch that stops partway can be run again, and keeps the files it has.

[`scripts/dataset_manifest.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/scripts/dataset_manifest.py) makes the manifests from the Hub's API. The SHA-256 of a file in Git LFS is in the listing; the few files outside LFS, such as olmOCR-bench's tests and the READMEs, are downloaded to be hashed. No image or PDF is downloaded to make a manifest.

### OmniDocBench's pages over 10 MiB

Eight of OmniDocBench's page images are larger than the largest document the pipeline accepts by default, 10 MiB (10,485,760 bytes), which the API and `slm-ocr parse` also refuse. Parsed as they are, they would count against this project's pipeline and not against a system without the limit. A benchmark run therefore raises the limit to 32 MiB (33,554,432 bytes), through `DocumentConfig.max_document_bytes`, which only a library caller can set, so that every system reads the same input; the API and `slm-ocr parse` keep 10 MiB. Each result file lists the pages over 10 MiB and the limit used (C117 in the [breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-05-evaluation-harness.md)). The list comes from the manifest's sizes:

| Page image | Bytes |
|---|---|
| `magazine_TheEconomist.2023.12.23_page_012.png` | 14,967,311 |
| `magazine_TheEconomist.2023.12.23_page_024.png` | 18,175,600 |
| `magazine_TheEconomist.2023.12.23_page_052.png` | 20,267,913 |
| `magazine_TheEconomist.2023.12.23_page_104.png` | 15,508,408 |
| `newspaper_The Guardian UK_0801@magazinesclubnew_page_048.png` | 11,210,828 |
| `page-4540d82a-19d8-44ef-8f18-6d42fdb2a2de.png` | 13,193,506 |
| `page-7a8cfa1e-c76b-4449-a38f-497648074cd1.png` | 17,381,439 |
| `page-8f6792bd-b5e4-435e-b1b0-1b2daa3f7234.png` | 11,559,162 |

## Running OmniDocBench

`slm-ocr-bench omnidocbench` parses OmniDocBench's page images with this project's **pipeline** (two-stage by default), scores the predictions with the official scorer and writes a result file. It runs from a clone of the repository, whose commit the result records, so a tree with uncommitted changes is refused (a result file not yet committed does not count as a change).

The pipeline is configured by the same `SLM_OCR_*` variables as [`slm-ocr parse`](pipeline.md), and what is scored is what that command writes: the result's Markdown, escaped as it is, with page furniture left out. The **engine** is described by a JSON file holding the fields a result file's `engine` has, for example for the [simulator](simulator.md):

```json
{"kind": "simulator", "engine": "llm-d-inference-sim", "version": "v1.1.0", "served_name": "test/recogniser"}
```

A Modal engine also names its `image_digest`, `recogniser` (`repository` and `revision`), `app`, `function`, `gpu` and `max_containers`. Its `served_name` has to be `SLM_OCR_MODEL`.

```
just bench-fetch omnidocbench
just bench-envs
docker pull ghcr.io/zeng-weijun/omnidocbench-eval@sha256:6116ad72172e763b5c43e963d5efebf2093f2362b975f58156ce4f6c9142e617
just bench-run omnidocbench slm-ocr --engine engine.json
```

The image is 13.65 GB compressed, and the harness never pulls it: without it, pass `--no-cdm` for a run without the formula metric and so without an overall score. On a Mac, start a long run under `caffeinate -i`, so that the machine does not sleep.

| Option | What it does |
|---|---|
| `--run-id ID` | Resumes that run, or names a new one |
| `--reparse` | Parses again the pages of the run that were parsed under another configuration, which is otherwise refused |
| `--limit N`, `--page NAME` | Runs a subset, scored against a ground truth of exactly those pages; the result marks it, and no comparison with a published figure may use it |
| `--documents-at-once N` | Pages parsed side by side (default 8) |
| `--wait-ready SECONDS` | How long to wait for the engine before the first page (default `SLM_OCR_WAIT_READY`, or 900) |
| `--no-cdm` | Scores in the scorer's uv environment, without CDM |
| `--workers N` | The scorer's page-matching, table and formula workers (default a third of the processors, at most 13) |
| `--dataset DIR` | A dataset other than the pinned one, with a `dataset.json` naming it, as the fixtures have |
| `--results DIR`, `--runs DIR` | Where the result file and the run directories go |

### Resuming, and which outcomes are final

Each run keeps a directory under `~/.cache/slm-ocr/runs/<run id>/`, outside the repository, with a prediction and a record for every page parsed. The predictions hold the dataset's text, so they are never committed (C127).

- A page is **final** when it succeeded, when the document was refused, or when every region that failed was cut off by the token limit: those are the recogniser's or the document's own outcomes.
- It is **retried** when a region failed otherwise (the engine refused, timed out or could not be reached) or the pipeline faulted. A later run parses it again, and after three runs that retried it, its last outcome is kept as a failure. Its prediction is still what `slm-ocr parse` writes of that outcome: the Markdown of a partial page, with the failed element's comment in place, and nothing for a page whose parse failed as a whole.
- A run **stops** when the engine stops answering ready, or after five pages in a row end in a retried failure. It writes no record for those pages, so an interruption leaves no failure in the result, and it says how many pages remain. It does keep their names, in `held.json`. A page that an earlier run retried or held does not count towards the five: it is already known to fail, and once the other pages are done, pages the engine always refuses are side by side and would stop every run.
- A record counts only for the same page bytes and the same configuration: the commit, the engine's image digest, the recogniser's and the layout model's revisions, the document limit and the pipeline's configuration. The engine's URL and headers, which change from one session to the next, are left out.

If any selected page has a record made under another configuration, the run is **refused before anything is parsed**, and the message names the commit those records were made at. Go back to that commit, with the same settings and engine, to keep them; or pass `--reparse` to parse those pages again on the engine. Records of another configuration for pages that are not selected are refused even with `--reparse`, since one result file holds one configuration.

The result file is written only once every page has a final record under one configuration. Before anything is scored, every page must have its prediction, unchanged since it was parsed; a missing or changed one is reported, never scored as an empty page.

A result file of a Modal engine over the pinned dataset is written to `results/omnidocbench/slm-ocr/`; any other stays in its run directory, as nothing from the simulator, a laptop or a fixture is a result.

### Scoring a run again

A change to the scoring code, or to the formula metric, needs no engine time: the predictions are in the run directory.

```
uv run --locked slm-ocr-bench score --run-id <run id>
```

`score` parses nothing and asks no engine. It takes `--dataset`, `--no-cdm`, `--workers`, `--results` and `--runs` as above, scores every page the run was asked to parse, and refuses a run with a page that is not final, a prediction that changed, or a dataset other than the one parsed. Its result file keeps the parsed commit, configuration, engine and client as the system's, records the commit it was scored at as `harness_commit`, and takes the elapsed time from the parsing alone. It has the same name as the run's earlier result file and replaces it.

### Paid runs

A resumed run counts only the records made at the same commit, so keep a checkout of the commit a paid run started at, and leave it alone until the run is finished:

```
git worktree add --detach ../slm-ocr-run <commit>
cd ../slm-ocr-run
uv sync --locked
just bench-envs
```

Run every session of that run from there; its result file is written under that checkout's `results/`, to be copied to a branch. Fixes merged meanwhile then cost nothing: apply a fix to the scoring code by running `score` from a checkout that has it.

### The scorer and its pins

| Part | Pin |
|---|---|
| Benchmark | OmniDocBench v1.6, at the dataset revision above |
| Scorer | [`opendatalab/OmniDocBench`](https://github.com/opendatalab/OmniDocBench/tree/66489b1cba746369d3312e8238248143e086d130) at `66489b1cba746369d3312e8238248143e086d130`, package version 1.6.0 |
| Environment | [`benchmarks/envs/omnidocbench`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/envs/omnidocbench/pyproject.toml): a uv project of its own, Python 3.11, the versions the scorer's requirements pin and `uv.lock` for the rest |
| Image for CDM | `ghcr.io/zeng-weijun/omnidocbench-eval:repro-ubuntu2204`, built 2026-04-08, at digest `sha256:6116ad72172e763b5c43e963d5efebf2093f2362b975f58156ce4f6c9142e617` (linux/amd64) |
| Settings | the scorer's `configs/end2end.yaml` metrics with `quick_match`; match timeouts of 420 s and 300 s (truncated search), a TEDS timeout of 120 s, and the worker counts recorded in each result |

The scorer's requirements leave `evaluate`'s own dependencies open, and later releases of one break the NumPy 1.24 they pin, so the environment resolves everything else as of the day the image was built. `lxml==4.9.1` has no wheel for CPython 3.11 on macOS; it builds from source there, so no override was needed.

The overall score is the scorer's `overall_notebook`, the leaderboard's: ((1 − text edit distance) × 100 + table TEDS + formula CDM) ÷ 3, reported with TEDS-S and the reading-order edit distance. The scorer's open [bug #238](https://github.com/opendatalab/OmniDocBench/issues/238), which drops a predicted table where the ground truth has only text, applies to every figure published from it while it is open. The scorer's README has a 2026-04-30 line naming v1.7, with no v1.7 data, scorer change or table; these pins are v1.6 (checked 2026-12-25).

Two behaviours of the scorer worth knowing:

- It leaves a matched table out of the predicted reading order, so predictions written from a ground truth do not score a reading-order distance of 0.
- Without a working TeX installation it scores every formula 0 and still prints an overall score. So CDM runs only in the pinned image, and every run counts the formulas that could not be rendered.

### Formula renders (CDM)

The image runs with `--network none`, and only four mounts: the scorer's code with the harness's [driver](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/envs/omnidocbench/driver.py), the ground truth and the predictions, read-only, and one output directory. It is not redistributed. The scorer gives each `pdflatex` and ImageMagick command 30 s, and a formula that fails or times out to render scores 0, which emulation on a Mac makes likelier. The driver counts those renders, for the ground truth and for the predictions apart, and the result file holds both counts. A run in which a ground-truth render failed or timed out is written to its run directory only, and is not committed as a reproduction or a comparison.

### Licences of the measuring tools

The scorer runs only to measure, in its own environment, and nothing the project ships imports it ([ADR 0005](adr/0005-licence-and-terms-constraints.md), sixth amendment). It is under Apache-2.0. Its dependencies, as installed by the lock:

| Licence | Packages |
|---|---|
| GPL-2.0-or-later | `Levenshtein` |
| LGPL-2.1 | `func-timeout` |
| MPL-2.0 (some with MIT) | `certifi`, `tqdm` |
| Apache-2.0 (some with MIT, BSD-2-Clause or CNRI-Python) | `aiohttp`, `aiosignal`, `datasets`, `evaluate`, `frozenlist`, `hf-xet`, `huggingface-hub`, `multidict`, `nltk`, `packaging`, `propcache`, `pyarrow`, `regex`, `requests`, `tzdata`, `yarl` |
| MIT, BSD, ISC, PSF or HPND | the others, among them `apted`, `beautifulsoup4`, `lxml`, `numpy`, `pandas`, `Pillow`, `pylatexenc`, `rapidfuzz` and `scipy` |

The image for CDM carries, beside Python's packages, TeX Live 2025, ImageMagick 7.1.1 and Ghostscript 9.55 (AGPL-3.0).

### The fixtures

[`benchmarks/tests/fixtures/omnidocbench/`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/tests/fixtures/omnidocbench/OmniDocBench.json) holds two pages in OmniDocBench's format, with formulas and tables, made by [`make_omnidocbench_fixture.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/scripts/make_omnidocbench_fixture.py) from the project's own pages; nothing is copied from the dataset. CI's `benchmarks` job runs them through the official scorer (`just test-scorers`): predictions written from the ground truth score a text edit distance of 0 and table TEDS of 100, and a run of the pipeline against the simulator writes a result file.
