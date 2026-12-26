# Benchmarks

This project measures quality on two public **benchmarks**, OmniDocBench and olmOCR-bench, each with its official scorer. The [milestone 5 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-05-evaluation-harness.md) sets out what will be measured and how.

Every score, speed and cost of ours on this page comes from a **result file** under [`results/`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/results/README.md), which records one **run**: what ran, on what, the commands and what was measured. The exception is the published reference figures, which are other people's: the generator keeps each with its source, and the page labels it as published. The part below between the two `gen:results` comments is generated from those files by `just bench-chart`; `just readme-check`, which CI runs, fails when it differs from them.

## Reading the chart

- **One point per system**, on one **engine** and **recogniser** revision: its OmniDocBench overall score from its accuracy run, against its engine cost from its throughput run, our **pipeline**'s with 32 recognition requests in flight at most and the GLM-OCR SDK **baseline**'s as shipped.
- **Engine cost per 1,000 pages** is the price of the engine's container alone, warm, at what it requests and before credits. Layout detection on the client's computer is not priced, so this is not the whole cost of the compute that parses the pages. The price at the container's limits is given beside it as the upper bound, since CPU and memory are billed on the higher of what is requested and what is used.
- **Saturation.** A point says whether the engine was saturated over the measured window. Where it was not, something else limited the rate, such as the client or the concurrency itself, and the engine was partly idle.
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

A run directory holds one dataset. A `--run-id` that parsed another benchmark's pages, or another revision of the dataset, is refused before anything is parsed, `--reparse` or not: give the run another identifier.

The result file is written only once every page has a final record under one configuration. Before anything is scored, every page must have its prediction, unchanged since it was parsed; a missing or changed one is reported, never scored as an empty page.

A result file of a Modal engine over the pinned dataset is written to `results/omnidocbench/slm-ocr/`; any other stays in its run directory, as nothing from the simulator, a laptop or a fixture is a result.

### Scoring a run again

A change to the scoring code, or to the formula metric, needs no engine time: the predictions are in the run directory.

```
uv run --locked slm-ocr-bench score --run-id <run id>
```

`score` parses nothing and asks no engine. The run says which benchmark it parsed, so the command is the same for [olmOCR-bench](#running-olmocr-bench). It takes `--dataset`, `--results` and `--runs` as above, and, for an OmniDocBench run, `--no-cdm` and `--workers`; scores every page the run was asked to parse, and refuses a run with a page that is not final, a prediction that changed, or a dataset other than the one parsed. Its result file keeps the parsed commit, configuration, engine and client as the system's, records the commit it was scored at as `harness_commit`, and takes the elapsed time from the parsing alone. It has the same name as the run's earlier result file and replaces it.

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
| Environment | [`benchmarks/envs/omnidocbench`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/envs/omnidocbench/pyproject.toml): a uv project of its own, Python 3.11 (from 3.11.5), the versions the scorer's requirements pin, but for NLTK and Pillow (3.10.4 and 13.0.0 over the scorer's 3.9.1 and 10.4.0, for published advisories), and `uv.lock` for the rest |
| Image for CDM | `ghcr.io/zeng-weijun/omnidocbench-eval:repro-ubuntu2204`, built 2026-04-08, at digest `sha256:6116ad72172e763b5c43e963d5efebf2093f2362b975f58156ce4f6c9142e617` (linux/amd64) |
| Settings | the scorer's `configs/end2end.yaml` metrics with `quick_match`; match timeouts of 420 s and 300 s (truncated search), a TEDS timeout of 120 s, and the worker counts recorded in each result |

The scorer's requirements leave `evaluate`'s own dependencies open, and later releases of one break the NumPy 1.24 they pin, so the environment resolves everything else as of the day the image was built, but for the releases that fix a [known advisory](#known-advisories-in-benchmark-environments). Those releases are in this environment, which scores without CDM, and not in the image, which has packages of its own. `lxml==4.9.1` has no wheel for CPython 3.11 on macOS; it builds from source there, so no override was needed.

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

### The fixtures of OmniDocBench

[`benchmarks/tests/fixtures/omnidocbench/`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/tests/fixtures/omnidocbench/OmniDocBench.json) holds two pages in OmniDocBench's format, with formulas and tables, made by [`make_omnidocbench_fixture.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/scripts/make_omnidocbench_fixture.py) from the project's own pages; nothing is copied from the dataset. CI's `benchmarks` job runs them through the official scorer (`just test-scorers`): predictions written from the ground truth score a text edit distance of 0 and table TEDS of 100, and a run of the pipeline against the simulator writes a result file.

## Running olmOCR-bench

`slm-ocr-bench olmocrbench` parses olmOCR-bench's PDFs with this project's **pipeline** at 200 DPI (the pipeline's default, and the only resolution it accepts: it refuses another `SLM_OCR_DPI`, and another `SLM_OCR_MAX_LONG_SIDE`, which can lower the resolution a page is rendered at), has the official scorer score the predictions, and writes a result file under the benchmark's name, `olmocr-bench`. It is configured and run as [OmniDocBench is](#running-omnidocbench): the same `SLM_OCR_*` variables and engine file, a tree without uncommitted changes, and the same [rules for resuming](#resuming-and-which-outcomes-are-final) and for [paid runs](#paid-runs).

```
just bench-fetch olmocrbench
just bench-envs
just bench-chromium
just bench-run olmocrbench slm-ocr --engine engine.json
```

The benchmark's math tests render equations in a headless Chromium, which `just bench-chromium` downloads once; on Linux it also needs the system libraries that `playwright install-deps chromium` installs. Before anything is parsed, the harness asks the scorer whether it can score the selected tests here: a missing browser is refused then, not after the engine has been paid for.

| Option | What it does |
|---|---|
| `--category NAME` | Runs one category's PDFs and tests, a subset; repeat it for more. The categories are the dataset's JSONL files, without `.jsonl`: `arxiv_math`, `headers_footers`, `long_tiny_text`, `multi_column`, `old_scans`, `old_scans_math` and `table_tests` |
| `--page NAME` | Runs one PDF, such as `tables/x.pdf`, a subset |
| `--run-id`, `--reparse`, `--limit`, `--documents-at-once`, `--wait-ready`, `--dataset`, `--results`, `--runs` | As for [OmniDocBench](#running-omnidocbench) |

A subset gives the scorer only its own PDFs and their tests, is marked as a subset in the result file, and is never compared with a published figure.

Each PDF's prediction is what `slm-ocr parse` writes of it, at `<folder>/<stem>_pg1_repeat1.md` in the run directory's predictions, which is where the scorer looks. To score a run again, parsing nothing, use [`slm-ocr-bench score --run-id <run id>`](#scoring-a-run-again). The run directory's `scoring/bench/` holds what was scored, in the layout the scorer's own command takes.

### The score

The figures are the scorer's own, as percentages:

- **Overall**: the unweighted mean of the pass rates of the benchmark's test files, with the baseline tests (which check that a page's output is not empty, not endlessly repeated and in the expected character sets) counted as one more. It is not the share of all tests that pass.
- **Categories**: each file's pass rate, and the baseline's.
- **The mean without `headers_footers`**, labelled `overall_without_headers_footers`, beside the overall: the same mean with that category left out. It is the form of GLM-OCR's published figure; its card states no benchmark version and no scorer commit.
- **The 95 % interval** of the overall, from the scorer's bootstrap: 1,000 samples, resampled within each category, with NumPy seeded with 0 and the tests in a fixed order, so that the same predictions give the same interval. The result file records the seed.
- **Test types**: the pass rate of each type of test.
- For each PDF: its tests, how many passed, and whether it passed the baseline tests.

At the pinned commit the scorer computes its score inside its command's `main()` and only prints it, so the project's [driver](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/envs/olmocrbench/driver.py) does what `main()` does, calling the scorer's own loader, tests, evaluation and bootstrap. A test on the fixture, whose categories differ in size, holds its figures to those that `python -m olmocr.bench.benchmark` prints for the same predictions.

### The scorer and its pins

| Part | Pin |
|---|---|
| Benchmark | olmOCR-bench, at the dataset revision above |
| Scorer | [`allenai/olmocr`](https://github.com/allenai/olmocr/tree/f7cfe4c22098b154c76b6ec950d1c0a464eecf8d) at `f7cfe4c22098b154c76b6ec950d1c0a464eecf8d` (2026-03-25), not the PyPI release 0.4.27, whose scorer is older and cannot score one category alone |
| Environment | [`benchmarks/envs/olmocrbench`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/envs/olmocrbench/pyproject.toml): a uv project of its own, Python 3.12, `olmocr[bench]` with NumPy, which the scorer imports and the extra does not list; its dependencies are unpinned, so they are resolved as of 2026-03-27, but for the releases that fix a [known advisory](#known-advisories-in-benchmark-environments), and fixed by `uv.lock` |
| Browser for the math tests | `chromium-headless-shell` 145.0.7632.6 (revision 1208), which the lock's Playwright 1.58.0 fixes; each result file records it |

### Licences of the measuring tools

The scorer is under Apache-2.0 and runs only to measure ([ADR 0005](adr/0005-licence-and-terms-constraints.md), sixth amendment). Its dependencies, as installed by the lock:

| Licence | Packages |
|---|---|
| Apache-2.0 code with data under CC BY-SA 4.0 | `wordfreq` |
| MPL-2.0 (some with MIT or Apache-2.0) | `certifi`, `orjson`, `tqdm` |
| Apache-2.0 (some with MIT, BSD or CNRI-Python) | `bleach`, `boto3`, `botocore`, `cached_path`, `cryptography`, `distro`, `ftfy`, `google-api-core`, `google-auth`, `google-cloud-core`, `google-cloud-storage`, `google-crc32c`, `google-genai`, `google-resumable-media`, `googleapis-common-protos`, `hf-xet`, `huggingface_hub`, `importlib_metadata`, `lingua-language-detector`, `mistralai`, `msgpack`, `openai`, `opentelemetry-api`, `opentelemetry-semantic-conventions`, `packaging`, `playwright`, `proto-plus`, `python-dateutil`, `regex`, `requests`, `s3transfer`, `sequence_align`, `tenacity`, `tinyhost`, `tornado` |
| MIT, BSD, ISC, PSF or HPND | the others, among them `anthropic`, `beautifulsoup4`, `fuzzysearch`, `lxml`, `markdownify`, `numpy`, `pillow`, `pypdf`, `pypdfium2` and `RapidFuzz` |

The scorer's package bundles KaTeX (MIT). Playwright carries a Node.js runtime (MIT), and the Chromium it downloads is under BSD-3-Clause and the licences of its parts. Several of these packages are clients of hosted services that the `bench` extra installs for other tools of olmOCR; scoring calls none of them.

### The fixtures of olmOCR-bench

[`benchmarks/tests/fixtures/olmocrbench/`](https://github.com/daharalabs/slm-ocr-pipeline/tree/main/benchmarks/tests/fixtures/olmocrbench) holds three single-page PDFs and tests in the benchmark's JSONL format, in three categories of four, three and two tests, made by [`make_olmocrbench_fixture.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/scripts/make_olmocrbench_fixture.py) from the project's own pages; nothing is copied from the dataset. CI's `benchmarks` job runs them through the official scorer. None of them is a math test, so two tests there each add math tests to a copy of the fixture and check and score it in the browser, which the job installs with `just bench-chromium`.

## The GLM-OCR SDK baseline

The **baseline** is the [GLM-OCR SDK](https://github.com/zai-org/GLM-OCR), self-hosted, with its own defaults, on the same **engine** and **recogniser** as this project's pipeline (C119 in the [breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-05-evaluation-harness.md)). `slm-ocr-bench baseline-glmocr` runs the SDK's own batch command over a benchmark's pages, OmniDocBench's page images by default or [olmOCR-bench's PDFs](#the-baseline-on-olmocr-bench), scores what it writes with the same scorer as the pipeline's runs, and writes a result file whose system is the SDK.

```
just bench-fetch omnidocbench
just bench-fetch glmocr-layout
just bench-envs
export SLM_OCR_ENGINE_URL=... SLM_OCR_MODEL=glm-ocr SLM_OCR_ENGINE_HEADERS=...
uv run --locked slm-ocr-bench baseline-glmocr --engine engine.json
```

It takes where the engine is from `SLM_OCR_ENGINE_URL`, `SLM_OCR_MODEL`, `SLM_OCR_ENGINE_HEADERS` and `SLM_OCR_WAIT_READY`, as the pipeline does; no other `SLM_OCR_*` setting applies to it. `--engine`, `--run-id`, `--reparse`, `--limit`, `--page`, `--wait-ready`, `--no-cdm`, `--workers`, `--dataset`, `--results` and `--runs` are as for [the pipeline's runs](#running-omnidocbench), and `--chunk-size N` (default 50) sets how many pages go to each run of the batch command. `slm-ocr-bench score --run-id ID` scores a baseline run again too.

### The baseline on olmOCR-bench

```
just bench-fetch olmocrbench
just bench-fetch glmocr-layout
just bench-envs
just bench-chromium
uv run --locked slm-ocr-bench baseline-glmocr --benchmark olmocrbench --engine engine.json
```

The SDK is run as on OmniDocBench: the same pins, configuration and read-back, the same [environment with no path to the vendor's cloud](#no-path-to-the-vendors-cloud), and the same [chunks, resuming and failed pages](#chunks-and-which-pages-are-done). The dataset, the scorer, the score and where the result file goes are those of [the pipeline's runs on olmOCR-bench](#running-olmocr-bench): a prediction at `<folder>/<stem>_pg1_repeat1.md`, and a result file under `results/olmocr-bench/glmocr/` only for a Modal engine over the pinned dataset. `--category` and `--page` run a subset as there, and `--no-cdm` and `--workers`, which are OmniDocBench's, are refused.

The SDK renders each PDF itself, at the 200 DPI its configuration ships with (`pipeline.page_loader.pdf_dpi`, C117) and to a long side of at most 3,500 pixels, which are the pipeline's defaults too. A run is refused if what the SDK makes of its configuration says another DPI, and, as the pipeline's run is, if `SLM_OCR_DPI` or `SLM_OCR_MAX_LONG_SIDE` asks for anything else, although the SDK reads neither.

### The SDK, pinned

| Part | Pin |
|---|---|
| SDK | `glmocr[selfhosted]` 0.1.5 (2026-04-08), tag `v0.1.5` at `98ef9846c7045774ff5391a50139e5cbe2850b54` |
| Environment | [`benchmarks/envs/glmocr`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/envs/glmocr/pyproject.toml): a uv project of its own, Python 3.12, its other versions resolved as of the SDK's release, but for the releases that fix a [known advisory](#known-advisories-in-benchmark-environments), and locked (PyTorch's up to 2026-04-28, the day its index dates the builds without CUDA); on Linux, the builds of PyTorch without CUDA |
| Layout model | [`PaddlePaddle/PP-DocLayoutV3_safetensors`](https://huggingface.co/PaddlePaddle/PP-DocLayoutV3_safetensors/tree/e4f489dc536556fc1be02b973ba06756e0d4a2ac) at `e4f489dc536556fc1be02b973ba06756e0d4a2ac`, each file with its size and SHA-256 in [`glmocr_sdk.py`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/src/slm_ocr_bench/glmocr_sdk.py) |

`just bench-fetch glmocr-layout` downloads the layout model to `~/.cache/slm-ocr/models/`, beside the pipeline's, and a run checks every file before it starts. The SDK is run with `HF_HUB_OFFLINE=1`, so it downloads nothing itself.

### Its configuration

It is the installed package's own `glmocr/config.yaml`, read at run time, with only these keys changed. In 0.1.5 a file passed with `--config` replaces the shipped one, and a missing key falls back to other defaults, so the whole file is written.

| Kind | Key | Value |
|---|---|---|
| Where to send | `pipeline.maas.enabled` | `false`: self-hosted. The shipped default is the vendor's cloud |
| | `pipeline.maas.api_url` | `https://cloud-disabled.invalid/`, which resolves nowhere, so that no page could reach the vendor even in cloud mode |
| | `pipeline.ocr_api.api_url` | The engine's chat completions URL, with its port written |
| | `pipeline.ocr_api.headers` | `SLM_OCR_ENGINE_HEADERS`, such as Modal's proxy token |
| | `pipeline.ocr_api.model` | The name the engine serves the recogniser under |
| | `pipeline.layout.device` | `cpu` |
| | `pipeline.layout.model_dir` | The pinned weights |
| Transport | `pipeline.ocr_api.verify_ssl` | `true`, for an HTTPS engine: the shipped `false` would give the proxy's token to whoever stands in the way |

Nothing else changes: `max_tokens` 8,192, greedy decoding, a repetition penalty of 1.1, PDF pages at 200 DPI, the layout threshold, the task prompts and label mapping, `max_workers` 32, formula numbers and text blocks merged, and the timeouts and retries are as shipped. A key the shipped file does not have is refused, but for `pipeline.layout.device`, which it leaves out in a comment. Before anything is parsed, the runner reads what the SDK makes of the file (`load_config`, with the arguments the command passes it) and refuses it unless each key above has the value meant, nothing else differs from what the shipped file says by itself, with no environment variable and no `.env` applied, and the cloud mode is off. The result file records the whole effective configuration without the headers, the address and the weights' location, the names of the changed keys, and the versions of PyTorch, Transformers and the other packages that can change a figure.

### No path to the vendor's cloud

With no `--env-file`, the SDK looks upward from its working directory for a `.env` file and applies it over the configuration, and it switches to the vendor's cloud API when the vendor's key is in its environment ([ADR 0002](adr/0002-own-pipeline-not-glm-ocr-sdk.md)). So the runner:

- runs `glmocr parse … --mode selfhosted --env-file <an empty file of the run's own>`;
- starts it with an environment that holds only `PATH`, the locale, `TMPDIR`, uv's cache directories, an empty `HOME`, `HF_HUB_OFFLINE`, `HF_HUB_DISABLE_TELEMETRY` and `NO_PROXY=*`, so that no `GLMOCR_*` variable and no API key reaches it;
- points the cloud mode's URL at a name that resolves nowhere.

A test plants a `.env` with `GLMOCR_MODE=maas` and another engine URL above the working directory, sets the vendor's key in the runner's own environment, and checks that nothing arrives at the planted address and that no request carries the key.

The written configuration holds the engine's headers, so it is kept in the run directory only, readable by its owner only (mode 0600). The log the runner keeps of the SDK has the headers and the address replaced.

### Chunks, and which pages are done

The batch command does not skip pages it has already written, and when a region's request fails it only logs `Recognition failed for page …` and writes the page without that region. So the runner gives it the pages still to do in chunks, through a staging directory, and waits for the engine to answer ready before each chunk. A page is **done** only when the log shows no failed request and no failed layout detection for it, its raw JSON holds no unrecognised region, and it has output. Any other page goes to a later chunk, and after three tries it is given up on and kept as a failure.

A page given up on is scored as the pipeline's is: **each system on what it writes**. Its prediction is the Markdown of its last try, without the regions that were not read, and empty only where the SDK wrote none. It is never counted as a success: its record says `failed`, and the result file lists it among the pages that did not finish.

The result file counts the failed requests and the pages that never finished. It gives no seconds for a page, which the batch command does not say, and the run's elapsed time is that of the batch command over every chunk, its start-up in each included.

An interruption counts as no try. The run stops, and `--run-id` resumes it, when the engine stops answering ready, when the SDK does not run at all, or when a chunk finishes no page and at least five of its pages had not failed or been held before. The pages of the last kind of stop are held, as the pipeline's runner holds them: a resumed run parses them after the others and does not count them towards the five, so pages that always fail cannot stop every run.

The SDK can also stop part way through a chunk, as its health watchdog does at one failed connection to the engine. A page it then left no output of, and that no line of its log blames, counts no try and goes to a later chunk. Where the chunk had finished no page, such a page is next parsed alone, and after three such stops it counts a try each time, so that a page that stops the SDK every time is given up on by itself.

### The diagnostic: formula numbers unmerged

The SDK's defaults merge a formula's number into the formula, which the vendor says lowers the formula metric ([GLM-OCR issue #47](https://github.com/zai-org/GLM-OCR/issues/47)). To measure how much, without a second run on a GPU:

```
uv run --locked slm-ocr-bench score --run-id <run id> --unmerged-formula-numbers
```

It runs the SDK's result formatter again over the run's raw JSON, which the run directory keeps, with merging off, and writes a second result file, `<run id>-unmerged`, that says it is a diagnostic, so that no chart takes it for the baseline. It is made of OmniDocBench runs only: it is there to explain a gap to that benchmark's published figure (C120), and a run of olmOCR-bench is refused. It first formats the raw JSON with the run's own settings and refuses to go on unless that gives the run's predictions exactly, those of pages given up on among them. `baseline-glmocr` refuses a run directory that holds a diagnostic, and the diagnostic replaces no directory but an earlier diagnostic's.

### Licences of the SDK and its dependencies

The SDK runs only to measure, in its own environment, and nothing the project ships imports it ([ADR 0005](adr/0005-licence-and-terms-constraints.md), sixth amendment). It is under Apache-2.0. Its dependencies, as installed by the lock:

| Licence | Packages |
|---|---|
| AGPL-3.0 (or Artifex's commercial licence) | `PyMuPDF` |
| MPL-2.0 (some with MIT) | `certifi`, `tqdm` |
| Apache-2.0 (some with BSD-2-Clause or CNRI-Python) | `accelerate`, `hf-xet`, `huggingface-hub`, `opencv-python-headless`, `packaging`, `requests`, `safetensors`, `sentencepiece`, `tokenizers`, `transformers`, `regex` |
| BSD-3-Clause or a BSD licence | `torch`, `torchvision`, `numpy`, `pypdfium2`, `networkx`, `psutil`, `python-dotenv`, `portalocker`, `httpx`, `sympy`, among others |
| MIT, ISC, PSF or HPND | the others, among them `Pillow`, `pydantic`, `PyYAML` and `rich` |

The wheels of OpenCV carry FFmpeg and other libraries under the LGPL, and of `pypdfium2`, PDFium under its own BSD-style licences. The layout model's card declares Apache-2.0, as the ONNX export of the same model does.

### Layout detection on the client

Both systems detect layout on the client's CPU. The SDK's time can be measured for any pages, with the run's configuration:

```
uv run --project benchmarks/envs/glmocr --locked python benchmarks/envs/glmocr/driver.py \
  layout-time --config <run directory>/sdk/config.yaml --env-file <run directory>/sdk/empty.env <images>
```

## Measuring throughput and engine cost

`slm-ocr-bench throughput` makes a **throughput** run: it sends the first 300 pages of OmniDocBench's list, in the order of `OmniDocBench.json`, to an engine that is ready, and measures how fast they come back and whether the engine was kept busy. It scores nothing. There are three of them for the chart and its page: this project's pipeline at its default concurrency of 32 and at 64, and the GLM-OCR SDK baseline as shipped.

```
just bench-throughput slm-ocr --engine engine.json --max-num-seqs <n>
just bench-throughput slm-ocr --engine engine.json --max-num-seqs <n> --concurrency 64
just bench-throughput glmocr --engine engine.json --max-num-seqs <n>
```

`--max-num-seqs` is the most requests the engine runs at once, as it was started with (its own default unless the launcher sets it). The engine file and the `SLM_OCR_*` variables are those of [a run on OmniDocBench](#running-omnidocbench), and the SDK is set up as [in its own runs](#the-glm-ocr-sdk-baseline). `--wait-ready`, `--run-id`, `--dataset`, `--results` and `--runs` are as there. A run takes a clean commit. The chart puts a system's score and cost on one point only if both runs were made at the same commit with the same settings and engine, so make them from [the same checkout](#paid-runs), and start them under `caffeinate -i` on a Mac.

Our pipeline runs with as many documents at once as recognition requests in flight, its concurrency. The SDK runs its own batch command once over all 300 pages, as shipped, with its `max_workers` of 32; [its chunks](#chunks-and-which-pages-are-done) are not used, since a gap between two would be inside the window.

### The window

The pages are counted in the order they complete. The **window** opens at the 20th completion, the first 20 pages being warm-up, and closes at the completion of page 300 − *c*, where *c* is the most pages the system keeps in flight: the pipeline's concurrency, or the SDK's `max_workers`. That leaves out the drain at the end, when fewer pages are in flight. **Pages per second** is the pages completed inside the window, 280 − *c* of them, divided by its wall seconds. A run whose window would hold fewer than 100 pages is refused before anything is sent.

- **Latency** is our pipeline's alone: from a page's submission to its result in the runner, over the pages inside the window, at the 50th, 90th and 99th percentiles (nearest rank: the value at rank ⌈q × n / 100⌉ of the n values in order). The SDK's batch command does not show when it sends a page, so its latency is absent. One of the SDK's pages counts as complete when the last of its files is written.
- **Layout seconds** are the wall seconds of the window during which our pipeline's layout detector was running, on one page or more. The runner times each call of the detector and counts time that calls share once, so the figure is at most the window's. It is not the parse reports' layout stage, which also holds each page's wait for a thread and for other pages' detection. Detection runs ahead of completions, so this is how busy the detector was during the window, not what the pages completed inside it cost; cropping and the filtering of its regions are not in it. It runs on the client, and is not priced. The SDK reports none.

Each page's completion, in seconds after the run started sending, is in the result file (`completed_seconds`), so the window and its figures can be worked out again from it.

### Saturation

While the pages go, the runner reads the engine's `/metrics` once a second: vLLM's `vllm:num_requests_running` and `vllm:num_requests_waiting`, each summed over its series. The result file holds the distribution of both over the window's samples. The engine counts as **saturated** if in at least 90 % of those samples a request was waiting, or as many were running as `--max-num-seqs`. Where it was not, something else limited the rate, the engine was partly idle, and the figure is said so beside it. The cause may be the client, such as layout detection on its CPU, or the link, or the stated concurrency itself.

- **The concurrency.** Where `--max-num-seqs` is above the most requests the system keeps in flight (32 by default for our pipeline, and the SDK's `max_workers`), the engine cannot have that many running. Unless requests wait at it for another reason, such a run reads as not saturated however fast the client and the link are. The page, the chart and the runner's log say so beside the figure.
- **Whether the concurrency was reached.** `share_at_stated_concurrency` is the share of the samples in which that many requests were at the engine, running and waiting together. Low, the client or the link did not keep them there.
- **The samples.** A sample that cannot be read is tried three times, 0.2 s apart. A run is refused if the metrics cannot be read before the first page, if a sample inside the window could not be read, or if the sampling stopped on any other error. `expected_samples` is what one a second would have given over the window; where slow reads gave fewer, the run stands and the log warns.

A redirect is not followed, so the engine's headers go nowhere else.

### Which runs give a figure

A throughput run is made in one go and is never resumed: a window over an interrupted run measures nothing. A run that stops, as [a run on OmniDocBench](#resuming-and-which-outcomes-are-final) stops when the engine is gone, or an SDK that exits early, gives no result file. A run in which a page failed or was refused, or a request of the SDK's failed, is written to its run directory only and exits non-zero: fast failures would pass for speed. Start a new run with another `--run-id`.

The run directory holds the records and predictions of the pages under `pages/`, apart from an accuracy run's. Once pages have been sent it also gets `throughput.json`, with every completion, sample, missed read and call of the layout detector, however the run ends: a run that stops or is refused keeps what it measured. A killed process writes none. A result of a Modal engine over the pinned dataset is written to `results/omnidocbench/<system>/`; any other stays in the run directory.

### Engine cost

**Engine cost per 1,000 pages** is the price of the engine's container alone over the window: its price a second × the window's seconds ÷ the pages in the window × 1,000. It is called engine cost wherever it appears, because the [glossary](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/GLOSSARY.md)'s *cost per 1,000 pages* covers all the compute consumed.

| Price a second | Resources | On an L4, at the prices checked 2026-12-23 |
|---|---|---|
| At the requests, the figure | GPU + 4 CPU cores + 16 GiB | $0.000206 + 4 × $0.0000131 + 16 × $0.00000222 = $0.00029392 |
| At the limits, the upper bound | GPU + 4 CPU cores + 24 GiB | $0.00031168 |

Both are stated, since CPU and memory are billed on the higher of what is requested and what is used. The CPU and memory are those of the [engine specifications](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/targets/modal/src/slm_ocr_modal/engines.py) the engines' apps on Modal are built from, which every engine shares, and the GPU is the one the engine file names. The prices are those of the budget guard's table in [`slm_ocr_modal.budget`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/targets/modal/src/slm_ocr_modal/budget.py), from [Modal's pricing page](https://modal.com/pricing), and each result file copies the table's source and date. A run is refused before any page is sent if the engine's GPU has no price there, or if the engine may have more than one container. Only a run on a Modal engine has an engine cost.

It includes the engine's GPU, CPU and memory while warm, before credits. It leaves out layout detection on the client (in seconds beside it, not priced, until the pipeline runs on Modal in milestone 6), the client's other work and the network, and the engine's cold start, idle time and scale-down, which are reported apart.

As a check, the runner reads the month's metered cost from Modal's billing summary when it starts, and once the session has ended and the billing data holds it,

```
uv run --locked slm-ocr-bench cost results/omnidocbench/<system>/<day>-<run id>.json
```

reads it again and records the difference in the result file as `session_metered_usd`, with whether the first reading was given by hand and the command. A result file is public and the two readings are totals of the account's month, so they stay in the run directory, in `billing-session.json`, and the recorded command has `DOLLARS` in place of the amount given.

The difference runs from the first reading to the moment `cost` is run, and holds whatever else ran in the workspace between them.

- The automatic first reading is taken when the run starts, so it covers this run and not an earlier one of the same session.
- `--metered-before DOLLARS` gives what `just modal-spend` showed before the session. It covers the whole session, both runs if it held two.
- Billing data can be a day late. If anything ran in the 24 hours before the run, give `--metered-before`: the automatic reading may not hold that spend yet, and the difference would count it as this session's. A reading given by hand isolates the session only if it already holds that spend.

It stands beside the computed figure and never takes its place.

## Known advisories in benchmark environments

The environments under `benchmarks/envs/` hold old releases on purpose, so that a measuring tool gives the figures it was released to give. A package with a published advisory is moved to the lowest release that fixes it where that changes no result, with a floor in the environment's `pyproject.toml`. The table lists the advisories that are left. Its counts and severities are those of Dependabot's alerts on these locks as of 2026-12-25, when all of them were open, applied to the versions locked; [how to refresh them](#refreshing-the-advisory-table) is below.

How the tools are run limits what can reach them:

- **The scorers** read the ground truth of the dataset, each file of which is checked against the size and SHA-256 in a committed manifest, and this project's own predictions, which hold what the engine read off the dataset's pages. Scoring needs no network, and the scorers serve nothing.
- **The SDK** reads the run's page images or PDFs, which for a benchmark run are the dataset's, checked the same way, and loads one layout model from a local directory whose files are each checked, with `HF_HUB_OFFLINE=1`. It talks to our engine and nowhere else, which [a test holds](#no-path-to-the-vendors-cloud), and it carries the engine's token, so the packages that carry its requests are all at fixed releases.
- **None of them** is imported by the workspace or shipped in an image.

| Package | Locked | Environments | Advisories | Why it is not bumped | Why it is not reachable as run |
|---|---|---|---|---|---|
| `lxml` | `4.9.1` | `omnidocbench` | 1 high: GHSA-vfmq-68hx-4jfw | The scorer pins it, and 6.1.0, which fixes it, reads a table differently (of `<td>a < b</td>` it keeps `a` with 4.9.1 and `a < b` with 6.1.0), so table TEDS could change | The flaw is in `iterparse()` and `ETCompatXMLParser()`; the scorer reads a table with `html.fromstring` and an `HTMLParser` |
| `orjson` | `3.11.7` | `olmocrbench` | 1 critical: GHSA-x24x-6cph-g679. 1 high: GHSA-8w9h-qcf8-jg86. 1 medium: GHSA-xx49-6mph-j9xm | No release fixes them: 3.13.0, the latest, is affected | Scoring does not import it |
| `opentelemetry-api` | `1.39.1` | `olmocrbench` | 2 medium: GHSA-mf5v-w3w3-f6cg, GHSA-xcq7-p3pf-p88h | `mistralai` 2.1.3, which the scorer's `bench` extra installs, holds it below the fix, and lifting it takes `mistralai` back to 1.9.11 | Scoring does not import it, and serves no request whose headers it would parse |
| `pillow` | `13.0.0` | `omnidocbench`, `olmocrbench` | 1 medium: GHSA-rr9w-vmjp-9cg9 | No release fixes it: 13.0.0 is the latest | The flaw is in `ImageMath`'s division, which neither scorer calls |
| `pillow` | `12.2.0` | `glmocr` | 57: 5 critical (GHSA-332p-7hrc-92wf, GHSA-5x8w-8jj5-q52h, GHSA-8g5g-8vmr-9782, GHSA-v9pv-5gc8-w2m6, GHSA-w889-685w-c8fh), 34 high, 18 medium | It decodes and resizes the pages the SDK reads, so another release could change what the baseline reads or detects | Its flaws need a crafted image, font or file, and the SDK is given only the dataset's checked pages |
| `transformers` | `5.5.0` | `glmocr` | 3 high: GHSA-p9cj-vqc4-6qf6, GHSA-x9r9-c232-4q39, GHSA-xrqw-3rrv-vx5w | It runs the layout model, so another release could change what the baseline detects | The SDK calls neither `save_pretrained` nor the `serve` command, and with `HF_HUB_OFFLINE=1` downloads no code |
| `torch` | `2.11.0` | `glmocr` | 1 low: GHSA-rrmf-rvhw-rf47 | It computes layout detection, so another release could change what the baseline detects | The flaw is in `torch.jit.script` on crafted code, run locally; no code from a page or the engine is compiled |
| `accelerate` | `1.13.0` | `glmocr` | 1 medium: GHSA-4j2p-28q2-5m79 | The advisory names no fixed release (it covers releases up to 1.14.0), and `accelerate` takes part in loading the layout model | The flaw is in loading a sharded checkpoint from an untrusted index; only the checked layout model is loaded |
| `setuptools` | `81.0.0` | `glmocr` | 1 medium: GHSA-h35f-9h28-mq5c. 1 low: GHSA-xmj3-9gf7-h52w | `torch` 2.11.0 needs it below 82, and lifting it takes `torch` back to 2.10.0 | Nothing builds a source distribution with it, and the other flaw is in installing a wheel with it on Windows |

### Refreshing the advisory table

The alerts' packages, advisories, severities and vulnerable ranges are committed in [`benchmarks/envs/advisories.tsv`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/benchmarks/envs/advisories.tsv), and `benchmarks/tests/test_known_advisories.py` holds the table to that file and to the locks, offline. It fails when a locked version that an alert covers has no row, when a row names a version that is not locked or not covered, when a listed package is also locked at another version, and when a row's counts differ. It cannot see an advisory published, or a range changed, after the file's date: GitHub raises a new one as a Dependabot alert, which names the lock it is in.

To take the file again, with a signed-in `gh` that can read the repository's alerts, then correct the table and its date:

```
uv run --locked python benchmarks/scripts/snapshot_advisories.py
```
