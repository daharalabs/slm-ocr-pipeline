# Milestone 5: Evaluation harness — task breakdown

| | |
|---|---|
| Version | v1 draft — 2026-12-25 (for the owner's sign-off in the pull request of 5.0) |
| Goal | Numbers we can defend: runners for OmniDocBench and olmOCR-bench that call their official scorers, a throughput and cost runner, result files in a stable format, charts and a benchmark page generated from those files, and the docs site's skeleton |
| Exit evidence | The harness reproduces the GLM-OCR **baseline**'s published OmniDocBench v1.6 score within the tolerance of C120 (5.10); our **pipeline** with the same **recogniser** and **engine** matches the baseline's quality as C121 defines it (5.11); the first accuracy-versus-cost chart is generated from committed result files (5.12); the milestone's release tagged, as the next minor version in the order milestones close (owner question 11 of milestone 4) |
| Real GPU | Planned about $4.85, ceiling about $15.15 (arithmetic in "What it costs"); inside the milestone plan's $10–20 and, with milestone 4's ceiling of $6.84, inside the $25 that a budget of $30 less the $5 reserve lets the guard allow in January. Only 5.10 and 5.11 spend, each after the owner approves it in that session. Every other task is GPU-free and can be built now. |

This milestone is track B's second (4 → 5 → 6 → 10 → 11). On 2026-12-25 the owner decided to start it **now, alongside milestone 9** (track A), while milestone 4's GPU tasks (4.2, 4.5–4.8) wait for January, when the main Modal workspace's monthly credits renew and the budget guard runs with `SLM_OCR_MODAL_BUDGET=30`. So milestone 5 is built GPU-free first, against the **simulator** (D15) and, for a rehearsal that publishes nothing, the optional Mac engine of task 4.9 (`just mac-engine`, C66), and its GPU-dependent exit evidence runs after milestone 4's vLLM engine for GLM-OCR (4.5) exists. Three milestones are then current at once; this pull request amends the two-track paragraph of [`plans/02-milestones.md`](02-milestones.md) to record it. No settled decision changes.

Decision IDs (D18, …) refer to [`plans/01-decisions.md`](01-decisions.md), defect IDs (Q5, …) to [`plans/00-reference-analysis.md`](00-reference-analysis.md), section 5, row IDs (V3, …) to [`docs/deviations.md`](../docs/deviations.md), C16–C30 to the [milestone 3 breakdown](milestone-03-pipeline.md), C51–C66 to the [milestone 4 breakdown](milestone-04-inference-on-modal.md) and C71–C90 to the [milestone 8 breakdown](milestone-08-worker.md).

## Ordering: what can be built now, and what waits for January

Tasks 5.1–5.9 spend nothing and need no GPU account; they can all be built now. 5.10 and 5.11 spend and need milestone 4's engine; 5.12 and 5.13 follow them.

- **5.1** comes first: it adds the package, the result-file format and the README's status change that the others build on.
- **5.2** (datasets) needs 5.1. **5.3** (OmniDocBench), **5.4** (olmOCR-bench) and **5.5** (the GLM-OCR SDK baseline) each need 5.1 and 5.2, and may run side by side. **5.6** (throughput and cost) needs 5.1 and may run beside 5.2–5.5.
- **5.7** (charts and the benchmark page) needs 5.1 and may run beside 5.2–5.6. **5.8** (the docs site's skeleton) needs nothing but 5.7's page for its benchmark section; it may start beside 5.7 and merge after it.
- **5.9** (a rehearsal on a Mac, no figures) needs 5.3–5.6.
- **5.10** (the baseline's reproduction) needs 5.3, 5.5, 5.6 and 5.9 here, and milestone 4's 4.2, 4.3 and 4.5, and the owner's approval in its session. **5.11** (our pipeline against the baseline) needs 5.10. **5.12** (the first chart from committed results) needs 5.11. **5.13** closes the milestone and cannot close before milestone 4 does (C130).

Each task is one GitHub issue and one pull request.

| Task | Issue | Spends | When | Status |
|---|---|---|---|---|
| 5.0 Write the milestone 5 task breakdown | #125 | No | Now | Open |
| 5.1 The benchmarks package and the result-file format | #126 | No | Now | Open |
| 5.2 Benchmark datasets, pinned and checked | #127 | No | Now | Open |
| 5.3 The OmniDocBench runner | #128 | No | Now | Open |
| 5.4 The olmOCR-bench runner | #129 | No | Now | Open |
| 5.5 The GLM-OCR SDK baseline runner | #130 | No | Now | Open |
| 5.6 The throughput and cost runner | #131 | No | Now | Open |
| 5.7 Charts and the benchmark page from result files | #132 | No | Now | Open |
| 5.8 The docs site's skeleton | #133 | No | Now | Open |
| 5.9 A rehearsal on a Mac, with no figures | #134 | No | Now, after 5.3–5.6 | Open |
| 5.10 Reproduce the baseline's published score | #135 | GPU, about $1.15 (ceiling $3.37) | January, after 4.5 | Open |
| 5.11 Our pipeline against the baseline, and its cost | #136 | GPU, about $3.68 (ceiling $11.78) | January, after 5.10 | Open |
| 5.12 The first accuracy-versus-cost chart | #137 | No | After 5.11 | Open |
| 5.13 Close the milestone | #138 | No | After 5.12 and milestone 4 | Open |

GitHub issues are the live record of status; this table is a convenience and may lag.

## Where each piece lives

- `benchmarks/` (`slm-ocr-bench`, package `slm_ocr_bench`, `src` layout): a new member of the uv workspace, in Python (D11), typed and linted like `core/` (C111). Modules: `results` (the result file's models and writer), `datasets` (the pinned manifests and the fetch), `pages` (driving the pipeline over a benchmark's pages, resumably), `omnidocbench`, `olmocrbench`, `baseline_glmocr`, `throughput`, `cost` and `charts`. One console script, `slm-ocr-bench`.
- `benchmarks/envs/<name>/`: one isolated, locked environment per scorer and baseline (`omnidocbench`, `olmocrbench`, `glmocr`), each a uv project of its own with its own `pyproject.toml` and `uv.lock`, **not** a workspace member, and a small driver script that runs inside it (C113).
- `benchmarks/tests/`: GPU-free tests, run by `just check-python` in CI; `benchmarks/tests/fixtures/`: benchmark-format fixtures written by the project from its own documents (C125).
- `results/`: the committed result files (C112): `results/schema/result.v1.schema.json`, `results/README.md`, and `results/<benchmark>/<system>/<run>.json`. Milestone 4's `results/cold-start/` and `results/smoke/` stay where they are, in their own formats (C112).
- `docs/benchmarks.md`: the benchmark page, generated from result files (C123), and the method: pins, commands, how cost is counted (C122), the tolerance (C120) and what is not committed (C127).
- `mkdocs.yml` and the `docs` dependency group: the docs site's skeleton (C124); `.github/workflows/pages.yml`, which builds the site and deploys it only with the owner's approval (owner question 7).
- `docs/assets/readme_assets.py`: README figure 7 drawn from result files when any exist (C123).
- `justfile`: `just bench-fetch <benchmark>`, `just bench-run <benchmark> <system> …`, `just bench-throughput …`, `just bench-chart`, `just docs-serve` and `just docs-build`.
- `.github/workflows/ci.yml`: a job `benchmarks`, required by `ci-ok`, that runs the scorers' environments on the fixtures (C125), and `mkdocs build --strict` in the `hooks` job or a job of its own (5.8).
- No change to `contracts/`, `core/`'s pipeline, the Rust code or the worker. The engines are milestone 4's (`targets/modal/`), used as they are.

## Choices this breakdown assumes

The IDs are C111–C130, the block assigned to this breakdown so that it cannot clash with milestone 9's, being written at the same time from C91 (question 12 of the milestone 4 breakdown: a block of 20 per breakdown). None changes a settled decision; owner question 2 adds an amendment to ADR 0005, made in the pull request that adds this file, as milestone 4's question 6 did. No new ADR is planned; if a task finds a choice that needs one, its number is provisionally 0013 onward, and a new deviation row's V35 onward, reconciled with milestone 9's numbering when the pull requests merge (the next free today are ADR 0011 and V31). **ADR** marks a choice that is hard to reverse, surprising and a real trade-off.

| ID | Choice | Used by |
|---|---|---|
| C111 | The harness is a workspace member of its own, `benchmarks/` (`slm-ocr-bench`), that depends on `slm-ocr` (the pipeline, called as a library so that pages run side by side and each parse report is kept) and on `slm-ocr-modal` (for the price table of C53, so that the guard and the cost of a run read one table). It imports no scorer and no baseline: those run in the isolated environments of C113, as subprocesses, and their answers come back as files. `slm-ocr` gains no dependency. The package stays at `0.0.0`, as `contract-suite/` and `targets/modal/` do: it is a tool of the repository, not a release artefact. | all |
| C112 | **Result files.** One JSON file per run, under `results/<benchmark>/<system>/<YYYY-MM-DD>-<run id>.json`, validated by a JSON Schema (2020-12), `results/schema/result.v1.schema.json`, which the package's models are tested against, as `contracts/result.v1.schema.json` is. A file holds: the schema version; the run's kind (`accuracy` or `throughput`); the **benchmark** (name, version, dataset repository and revision, the page set and its hash, the scorer's repository, commit and environment, its configuration); the system (for our pipeline: `slm-ocr`'s commit and version, shape, **recogniser profile**, layout model revision, the configuration from the parse report; for a baseline: the tool, its version and configuration); the engine (kind, engine and version, image digest, recogniser repository and revision, served name, GPU as Modal reports it, `max_containers`, the client's machine and operating system); the run's command lines, start and end times; the scores (overall and every sub-metric the scorer reports, per category where it has categories, with its confidence interval where it gives one); per-page records (page name, outcome, the page's metrics, seconds) with no recognised text; failures and their counts; throughput and cost (C122) where measured; and the checksum of the predictions it scored (C127). The engine's kind is `modal`, `simulator` or `mac-local`; only `modal` files are allowed under `results/`, and a test fails on any other there, so that no figure from the simulator or a laptop can be committed as a result (D15, C66). Milestone 4's cold-start and smoke files keep their own format (C60, C62); `results/README.md` indexes them. A field is never filled with an estimate: an unknown is absent, and the schema says which fields may be. | 5.1, all runners |
| C113 | **Isolated environments for measuring tools.** Each official scorer and the baseline runs in its own uv project under `benchmarks/envs/`, locked, installed from a pinned commit or release, run as `uv run --project benchmarks/envs/<name> --locked …` with a driver script of ours that runs inside it and writes its answer as JSON. They are never imported by the workspace's code, never a dependency of anything the project ships, and never redistributed. This keeps their dependencies, some of which ADR 0005's rule excludes, out of what the project ships: OmniDocBench's scorer needs `Levenshtein` (GPL-2.0-or-later) and `func-timeout` (LGPL-2.1), and its formula metric Ghostscript (AGPL-3.0); the GLM-OCR SDK imports PyMuPDF (AGPL-3.0); olmOCR-bench's `wordfreq` includes data under CC BY-SA 4.0, and its PDF tools call Poppler (GPL). Owner question 2 proposes the amendment to ADR 0005 that allows this. | 5.3–5.5 |
| C114 | **OmniDocBench pins.** Version v1.6 (D18): the dataset [`opendatalab/OmniDocBench`](https://huggingface.co/datasets/opendatalab/OmniDocBench) at revision `aa1ee96d106dbe53d0ae59474d75c6e6d9b53fec` (its `OmniDocBench.json` and `images/` last changed in `d386947f7f`, "add v1.6", 2026-04-10; 1,651 pages); the scorer, [`opendatalab/OmniDocBench`](https://github.com/opendatalab/OmniDocBench) at `66489b1cba746369d3312e8238248143e086d130` (`main` on 2026-12-17; its `src/` unchanged since `be7a44d371e43801fabd2e31e02976f106b6aa16`, 2026-04-10; package version 1.6.0; no release or tag exists). Python 3.11 (the scorer needs `>=3.10,<3.12`). End-to-end evaluation with `configs/end2end.yaml`'s metrics and `quick_match`, run as `python pdf_validation.py --config <ours>`, with the worker counts and timeouts recorded and the run summary's fallback and timeout counts copied into the result file. The overall score is the scorer's `overall_notebook`, which is the leaderboard's ((1 − text edit distance) × 100 + table TEDS + formula CDM) ÷ 3; TEDS-S and reading-order edit distance are reported beside it, as the leaderboard does. A run on fewer pages gives the scorer a ground-truth file holding exactly those pages (a missing prediction counts as an empty page), and its result file says it is a subset, which no comparison with a published figure may use. The open scorer bug [#238](https://github.com/opendatalab/OmniDocBench/issues/238) (a predicted table where the ground truth has only text is dropped) is stated with every published figure while it is open. | 5.2, 5.3 |
| C115 | **OmniDocBench's formula metric.** CDM needs TeX Live, ImageMagick and Ghostscript. The scored runs use the image the scorer's README names for reproducible evaluation, `ghcr.io/zeng-weijun/omnidocbench-eval:repro-ubuntu2204`, pinned by its digest `sha256:6116ad72172e763b5c43e963d5efebf2093f2362b975f58156ce4f6c9142e617` (built 2026-04-08; linux/amd64 only; 13,650,069,890 bytes compressed), run unmodified with the pinned scorer's code mounted in, on the owner's Mac under Docker's amd64 emulation (owner question 4). It is not redistributed and runs only to measure (C113). The isolated uv environment of `benchmarks/envs/omnidocbench` runs everything but CDM, natively and in CI, on the fixtures; a result file says which environment scored it, and only a run scored with CDM can carry an overall score. | 5.3, 5.10, 5.11 |
| C116 | **olmOCR-bench pins.** The dataset [`allenai/olmOCR-bench`](https://huggingface.co/datasets/allenai/olmOCR-bench) at `54a96a6fb6a2bd3b297e59869491db4d3625b711` (2026-02-19; ODC-BY-1.0; 1,403 single-page PDFs, 7,010 tests in seven categories, plus a baseline test per PDF that the scorer adds); the scorer from [`allenai/olmocr`](https://github.com/allenai/olmocr) at `main`'s `f7cfe4c22098b154c76b6ec950d1c0a464eecf8d` (2026-03-25), not the PyPI release 0.4.27 (`1e139a5`), whose scorer is 200 commits older and cannot score one category alone; installed with its `bench` extra and `numpy`, which the scorer imports and the extra does not list; Python 3.12; Playwright's Chromium for the math tests. The driver calls the scorer's own evaluation, seeds NumPy before its bootstrap (1,000 samples, 95 %, the scorer's defaults) so that the interval can be reproduced, and writes overall, per-category and per-test results as JSON, since the scorer prints them only. Overall is the scorer's: the unweighted mean of the per-category pass rates, the baseline counted as one. The mean without `headers_footers` is reported beside it, labelled, because that is the form of GLM-OCR's published 75.2 (its model card's `.eval_results/olmocrbench.yaml`: "Excluding Headers & Footers category. Using ZAI API."). | 5.2, 5.4 |
| C117 | **What is scored.** OmniDocBench's pages are images, parsed as image **documents** as they are, with no re-encoding; olmOCR-bench's PDFs at the pipeline's default 200 DPI, which is also the GLM-OCR SDK's `pdf_dpi`. The prediction for a page is the result's `markdown`, exactly as `slm-ocr parse` writes it: escaped as C27 requires, with page furniture left out and a failed element's comment in place. No separate rendering is made to suit a scorer, so what is measured is what a user gets (owner question 11). A page whose parse fails as a whole gets an empty prediction and is counted as failed. | 5.3, 5.4, 5.11 |
| C118 | **Running a benchmark's pages.** `pages` drives the pipeline over a page set with a bounded number of documents at once (so that layout detection on the client keeps the engine busy), writes each prediction and a per-page record (outcome, exit code, seconds, the parse report without the configuration repeated) to a run directory outside the repository (`~/.cache/slm-ocr/runs/<run id>/`), and is **resumable**: a page whose record exists for the same input hash and configuration hash is not parsed again. So a run can span several sessions, each at most 90 minutes (C52), and a killed client loses nothing done. The result file is written only when every page has an outcome. The run directory, not the repository, holds predictions (C127). A long run on the Mac is started under `caffeinate -i`, so the machine does not sleep mid-session. | 5.3–5.6, 5.10, 5.11 |
| C119 | **The GLM-OCR SDK baseline.** `glmocr[selfhosted]` 0.1.5 (2026-04-08, Apache-2.0, tag `v0.1.5` at `98ef9846c7045774ff5391a50139e5cbe2850b54`) in its own environment (C113), run as `glmocr parse <dir> --output <out> --config <ours>`, the SDK's own batch command. Its configuration is generated: self-hosted mode (`pipeline.maas.enabled: false`, whose default is the vendor's cloud), the engine's URL, the served name and the proxy headers (`pipeline.ocr_api`), layout on CPU, and **every other setting at the SDK's defaults** (`max_tokens` 8,192, greedy, `repetition_penalty` 1.1, `pdf_dpi` 200, layout threshold 0.3, formula numbers merged, text blocks merged), so the baseline is the SDK as shipped (owner question 8). Its engine is milestone 4's vLLM with GLM-OCR (4.5), the same as ours, with multi-token prediction off (C59); an independent v1.6 run found GLM-OCR's score the same with and without it ([GravityOCR, arXiv 2609.26638](https://arxiv.org/abs/2609.26638), Table 1). Because the SDK switches to the vendor's cloud API when its key is in the environment (ADR 0002), the runner starts it with an environment that holds only what it needs and refuses a configuration with the cloud mode on; a test checks both. Its output, `<out>/<stem>/<stem>.md`, is flattened to one file per page; a page with no output is counted. `main` carries an unreleased fix, "prevent arbitrary file reads" (`0288f96bb9`, 2026-10-14); 5.5 reads it and either shows that the command line we run is not affected or stops and asks before pinning that commit instead. | 5.5, 5.10 |
| C120 | **The reproduction target and its tolerance.** The published score is GLM-OCR's row on OmniDocBench's own v1.6 leaderboard at the pinned scorer commit: overall **95.22** (text edit distance 0.044, formula CDM 97.18, table TEDS 92.83, TEDS-S 95.39, reading-order edit distance 0.133). It is the only published v1.6 figure for GLM-OCR; the vendor's 94.62 is on v1.5 ([arXiv 2603.10910](https://arxiv.org/abs/2603.10910), Table 4), which D18 does not use. **Tolerance: ±1.0 on the overall score**, with whether it also falls within ±0.5 stated; sub-metrics are reported and not gated. The grounds, all other people's figures: a GLM-OCR collaborator put their own reproductions "within ±0.5" ([GLM-OCR #37](https://github.com/zai-org/GLM-OCR/issues/37)); an independent v1.6 run got 95.48, +0.26 (GravityOCR, above); OmniDocBench's v1.5 row for GLM-OCR, 94.35, is 0.27 under the vendor's 94.62; and the vendor reported 94.14 self-hosted against 94.53 through its cloud on v1.5, a gap of 0.39 ([GLM-OCR #47](https://github.com/zai-org/GLM-OCR/issues/47#issuecomment-4169309262)). Which pipeline produced the 95.22 is not stated: OmniDocBench's inference script for GLM-OCR calls the vendor's cloud API, which uses another layout model, so a self-hosted SDK may land lower for reasons the vendor named (the formula-number merge, which CDM penalises, and the `transformers` port of PP-DocLayoutV3). A run outside the tolerance is committed as it is, and the task stops and puts it to the owner; nothing is tuned to reach the number. | 5.10 |
| C121 | **"Matches the baseline's quality".** On the same pages, scorer, environment, engine and recogniser, our pipeline's overall OmniDocBench score is at least the baseline's *measured* overall less 1.0, the tolerance of C120. Each sub-metric and each page attribute (`data_source`, `language`, `layout`) is listed beside the baseline's, so that a shortfall is located, not averaged away. Being higher is reported, not claimed as better: ADR 0002 also asks for throughput before any such claim, and milestone 10 makes it. | 5.11 |
| C122 | **Throughput and cost.** A throughput run sends a fixed page set (the first 300 pages of OmniDocBench's list in the pinned order, enough for several minutes of steady work) at a stated concurrency to an engine that is ready, discards the first 20 pages as warm-up, and measures over the rest: pages per second (pages ÷ wall seconds of the window), and per-page latency, from submission to result in the runner, at the 50th, 90th and 99th percentiles. **Cost per 1,000 pages** is the engine container's price a second at its requests (C54: L4 $0.000206 + 4 cores × $0.0000131 + 16 GiB × $0.00000222 = $0.00029392), from the price table of C53 with its source and date, times the window's wall seconds, ÷ pages, × 1,000, with `max_containers` 1. The price at the limits ($0.00031168) is stated beside it as the upper bound, since CPU and memory are billed on the higher of request and use. That is the engine's cost alone, warm, before credits: layout detection runs on the client's CPU and is reported in seconds with the machine, not priced, until milestone 6 runs the pipeline on Modal (owner question 9); cold start is milestone 4's timeline, reported apart. The session's metered cost from Modal's billing summary (before and after; ADR 0009's reader) is recorded beside the computed figure as a check, never in its place. This follows the shape of olmOCR's own figure (GPU price times batch wall-clock, divided by pages; [arXiv 2502.18443v3](https://arxiv.org/html/2502.18443v3), Appendix B) and the glossary's definition. The accuracy runs record their own wall time and pages per second too, labelled with their conditions, but the chart's cost comes from the throughput run (C123). | 5.6, 5.11 |
| C123 | **Charts and the benchmark page come only from result files.** A pure function of the files under `results/` draws the accuracy-versus-cost chart, light and dark, as SVG (D31), and writes the benchmark page's tables: one point per system and engine, its accuracy from an accuracy run and its cost from a throughput run of the same system, engine and recogniser revision, each named in the page with links to both files and their commands. The generator refuses a file that fails the schema, a file whose engine is not `modal`, an accuracy run on a subset beside a published figure, and a point whose two runs differ in system, engine or revision. README figure 7 is drawn by the same code: as now while no result exists, and from the results once they do, so `just readme-check` and CI keep checking it byte for byte. Published figures beside ours (the 95.22, the 75.2) are drawn only as labelled reference marks with their source, never as points of ours. | 5.7, 5.12 |
| C124 | **The docs site's skeleton.** MkDocs Material, as D31 settles: `mkdocs` 1.6.1 and `mkdocs-material` 9.8.3 (MIT; 2026-12-17), pinned in a `docs` dependency group of the workspace, with `mkdocs.yml` at the root and `docs/` as its folder, `docs/assets/`'s code and tests excluded. No plugin but Material's built-in ones and no hooks, so that [Zensical](https://zensical.org/docs/compatibility/mkdocs/), which builds an existing `mkdocs.yml` but not hooks or arbitrary plugins, stays a drop-in replacement: Material for MkDocs reaches end of life on 2027-05-05 and MkDocs 1.x is unmaintained (owner question 6). The benchmark page is the Markdown C123 generates, not a plugin. `mkdocs build --strict` runs in CI, which fails on a broken link. Deploying to GitHub Pages is an outward action: the workflow exists, and deploys only after the owner approves it (owner question 7). Every licence in the group is checked against ADR 0005 when it is added (`pathspec`, MPL-2.0, is allowed unmodified by its first amendment). | 5.8 |
| C125 | **GPU-free tests.** Fixtures in each benchmark's format are written by the project from its own documents (`core/tests/documents/`, licence ours): an OmniDocBench-style ground-truth file with two or three pages and their images, and an olmOCR-bench-style folder with a few single-page PDFs and tests in its JSONL format. Nothing is copied from the datasets. Two checks run through the **official scorers' code** in their environments: predictions written from the fixture's own ground truth score at or near the top (the plumbing works and the adapter loses nothing), and a run of our pipeline against the simulator gives a schema-valid result file with the scores its echo earns. CI's `benchmarks` job runs both, OmniDocBench without CDM (C115). Real-recognition rehearsal uses the Mac engine (5.9), and nothing from it is published or committed (C66). | 5.1–5.9 |
| C126 | **Spending.** Every GPU run goes through milestone 4's launcher and budget guard (C52, C53), with `SLM_OCR_MODAL_BUDGET=30` and the default $5 reserve, in sessions of at most 90 minutes, with one engine container (`max_containers` 1, C55). Each of 5.10 and 5.11 runs only after the owner approves it in its session, with the figures of "What it costs". The January order puts the exit evidence first: the baseline on OmniDocBench (5.10), then, in 5.11, ours on OmniDocBench, the throughput run, ours on olmOCR-bench, and last the baseline on olmOCR-bench, which moves to milestone 10 if the guard would refuse it (owner question 5). | 5.10, 5.11 |
| C127 | **What is committed.** Result files: scores, per-page metrics keyed by page name, timings, configuration, versions and commands. Not committed, and not published anywhere: OmniDocBench's predictions or the scorer's per-sample files, which hold the dataset's text (research use only, ADR 0005); olmOCR-bench's predictions, which ODC-BY would allow with attribution, until milestone 10 decides on publishing raw outputs (owner question 10). Each result file records the SHA-256 of a deterministic archive of the predictions it scored, so a later rescoring can be matched to them. The datasets are downloaded at run time and never redistributed (ADR 0005). | 5.1, 5.3, 5.4, 5.10, 5.11 |
| C128 | **Datasets are pinned and checked.** `slm-ocr-bench fetch <benchmark>` downloads each file from `https://huggingface.co/datasets/<repo>/resolve/<revision>/<path>` with TLS verification into `~/.cache/slm-ocr/benchmarks/<name>/<revision>/`, checks it against a size and SHA-256 kept in the code (the Git LFS object IDs the Hub's API reports; files not in LFS hashed when the manifest is made), writes under a temporary name and renames only after the check, and hashes a present file again rather than trusting it, as C57 does for weights. A URL that names no revision is refused. OmniDocBench is 1,550,688,430 bytes at the pinned revision (1,651 images, 1,446,322,066 bytes; `OmniDocBench.json`, 42,208,096 bytes, SHA-256 `a45cd84b04ad8b793e775089640e6b681209abea33ead54c1828ddca35fae496`); olmOCR-bench's tree is 356,940,588 bytes. Neither is downloaded to build or test the harness: 5.2's tests use a local HTTP server, and the real download happens when 5.9 or 5.10 needs it. | 5.2 |
| C129 | **Three current milestones.** The two-track paragraph of `plans/02-milestones.md` records that milestone 5 became current beside milestone 4 on the owner's decision of 2026-12-25, with milestone 4's GPU tasks waiting for January; the README's status shows it once the figure generator, which allows one current milestone per track, allows two on track B (5.1). | 5.0, 5.1 |
| C130 | **Closing.** Milestone 5's close takes the next minor version in the order milestones close (owner question 11 of milestone 4), its release title names the milestone, and it closes after milestone 4: its exit evidence runs on milestone 4's engine, and a track takes its milestones in order. | 5.13 |

### Questions for the owner

1. **The reproduction target and tolerance (C120).** Recommended: GLM-OCR's 95.22 on OmniDocBench v1.6 (OmniDocBench's own leaderboard at `66489b1`), with a tolerance of ±1.0 on the overall score and ±0.5 reported, reproduced with the GLM-OCR SDK 0.1.5 self-hosted on milestone 4's vLLM engine on an L4. The alternatives are the vendor's 94.62, which is on v1.5 (D18 names v1.6, and v1.5's pages and matcher differ), and GravityOCR's 95.48 on v1.6, which used its own pipeline, not the SDK. If the run misses, the result is committed as it is and the task stops for your decision.
2. **Measuring tools under licences the project does not ship (C113).** OmniDocBench's scorer needs `Levenshtein` (GPL-2.0-or-later) and `func-timeout` (LGPL-2.1), its formula metric Ghostscript (AGPL-3.0); the GLM-OCR SDK imports PyMuPDF (AGPL-3.0); olmOCR-bench's `wordfreq` carries CC BY-SA 4.0 data and its PDF tools call Poppler (GPL). Recommended: a fifth amendment to [ADR 0005](../docs/adr/0005-licence-and-terms-constraints.md), made in this pull request: a tool run only to measure (a benchmark's official scorer, a baseline or a compared toolkit), in an isolated environment, never imported by or shipped with the project's code and never redistributed, is allowed whatever its licence, provided that licence permits the use; what the project ships keeps the rule. Without it, neither benchmark's official scorer and not the baseline can be run, which D18 and D19 require.
3. **OmniDocBench's dataset licence.** Its card says "The dataset is for research purposes only and not for commercial use", with no licence tag. Recommended: proceed, as ADR 0005 already provides: scoring a public, Apache-2.0 project's pipeline and publishing the scores is research use; the dataset is downloaded at run time, never redistributed, and no prediction or per-sample file (which hold its text) is committed or published (C127). olmOCR-bench (ODC-BY-1.0) is credited in `NOTICE` and on the benchmark page.
4. **The image for OmniDocBench's formula metric (C115).** The README's image is 13.65 GB compressed, amd64 only, published under an individual's namespace, with no Dockerfile (the maintainers say they provide none). Recommended: use it, pinned by digest and unmodified, for the scored runs, on your Mac under Docker's amd64 emulation (scoring is CPU work and costs nothing; 5.9 shows it runs and how long a fixture takes). The alternatives are building our own image, which may score formulas differently from the leaderboard, or leaving CDM out, which leaves the overall score undefined.
5. **Which pages, within the budget (C126).** Recommended: the full sets, because a published score can be compared only with a full run: OmniDocBench (1,651 pages) for the baseline and for ours, olmOCR-bench (1,403 PDFs) for ours and then for the baseline, and one throughput run of 300 pages at two concurrencies. Planned $4.85, ceiling $15.15, in the order of C126, with the baseline's olmOCR-bench run moved to milestone 10 if the guard would refuse it.
6. **The docs site's tool (C124).** D31 names MkDocs Material, which reaches end of life on 2027-05-05 (security fixes until then; "7 - Inactive" on PyPI), and MkDocs 1.x itself is unmaintained, while MkDocs 2.0, unreleased, is announced as incompatible. Recommended: keep D31's tool, pinned (1.6.1 and 9.8.3), with no hooks or third-party plugins, so that Zensical (MIT, 0.1.8, beta, from the same authors; it reads `mkdocs.yml`) can take over unchanged; revisit in milestone 13, before the end-of-life date. Changing the tool now would change D31.
7. **Publishing comparisons and the site.** `CLAUDE.md` makes publishing comparisons and deploying wait for your approval of the exact draft. Recommended: yes for every benchmark page, chart and README figure that sets our results beside the baseline's or a published figure: each is shown to you as the draft in its pull request, and merging it is the approval; the first deploy of the site to GitHub Pages waits for your approval, through a `github-pages` environment that requires you as reviewer, which only you can set, with Pages enabled for the repository.
8. **The baseline's settings (C119).** The SDK's defaults merge formula numbers into the formula, which the vendor says lowers CDM ([#47](https://github.com/zai-org/GLM-OCR/issues/47)). Recommended: the SDK as shipped, defaults included, for the reproduction; a second run with merging off only if the first misses the tolerance, with your approval for its spend.
9. **What cost counts (C122).** Recommended: the engine container alone, warm, at its requests, from the price table, with the price at its limits as the upper bound and the session's billed cost as a check; layout detection on the client reported in seconds, not priced, until milestone 6; cold start reported apart from milestone 4's timelines.
10. **Raw outputs.** Recommended: commit and publish none in this milestone; each result file records the checksum of what it scored. Milestone 10 decides whether to publish olmOCR-bench's predictions (allowed by ODC-BY with attribution); OmniDocBench's are never published.
11. **Which Markdown is scored (C117).** Recommended: exactly what `slm-ocr parse` writes, escaping and all. If the gap to the baseline turns out to come from the escaping (5.11 can tell by scoring both on the run's own predictions, labelled as a diagnostic), that is a finding for milestone 11, not a reason to score something users do not get.

## What it costs

Prices are Modal's of 2026-12-25 (<https://modal.com/pricing>), the same as the price table of C53 (checked 2026-12-23): L4 $0.000206 a second, CPU $0.0000131 a physical core-second, memory $0.00000222 a GiB-second. The engine container is milestone 4's (C54): at its requests $0.00029392 a second ($1.06 an hour); at its limits $0.00031168 a second, so a 90-minute session cannot cost more than 5,400 × $0.00031168 = $1.68.

The planned figures assume **0.5 pages a second** through one L4, the middle of the reference analysis's planning range of 0.3–1 (section 12.4, an assumption, not a measurement), plus 600 s per run for start, readiness and the scale-down tail; the ceilings assume half that speed, 0.25 pages a second, with every session at its 90-minute limit.

- **5.10, the baseline on OmniDocBench**: 1,651 ÷ 0.5 + 600 = 3,902 s, × $0.00029392 = $1.15. Ceiling: at 0.25 pages a second the run is 7,204 s, two sessions: $3.37.
- **5.11, ours, then the baseline on olmOCR-bench**: ours on OmniDocBench, $1.15; the throughput run, two concurrencies of 600 s each plus 600 s, 1,800 s, $0.53; ours on olmOCR-bench, 1,403 ÷ 0.5 + 600 = 3,406 s, $1.00; the baseline on olmOCR-bench, $1.00, last and droppable (C126). Planned $3.68. Ceiling: two sessions for each benchmark run (at 0.25 pages a second, 7,204 s and 6,212 s) and one for the throughput run, seven in all: $11.78.
- **Total**: planned $4.83, about $4.85; ceiling $15.15. With milestone 4's ceiling of $6.84, $21.99, inside the $25 that `SLM_OCR_MODAL_BUDGET=30` less the $5 reserve allows. The guard checks every session against the month's actual spend, so a ceiling not reached leaves room, and a session it would refuse does not start.

What the estimate does not know: the real speed of either system on an L4. The baseline runs PP-DocLayoutV3 under `transformers` on the client's CPU, which may hold the engine idle; 5.9 times layout detection for both systems on the fixtures, GPU-free, and 5.10 plans its sessions from that. Scoring, the datasets and the docs site cost nothing.

---

## 5.0 Write the milestone 5 task breakdown

**Do**
- This file, after the research it records.
- Amend the two-track paragraph of `plans/02-milestones.md` to record that milestone 5 started on 2026-12-25 beside milestone 9, on the owner's decision, while milestone 4's GPU tasks wait for January (C129).
- The fifth amendment to ADR 0005 that owner question 2 recommends.
- Open one issue per task 5.1–5.13 under milestone 5, each with its acceptance criteria and, for a task that spends, its expected cost.

**Accept when**
- The owner has agreed this file, including C111–C130 and the answers to the questions above.
- Every scope item and the exit evidence in `plans/02-milestones.md` section 5 is covered by a task's acceptance criteria: runners for OmniDocBench (5.3) and olmOCR-bench (5.4) that call their official scorers; a throughput and cost runner (5.6); result files in a stable format (5.1); chart generation from result files (5.7); the docs site's skeleton with a benchmark page (5.7, 5.8); the baseline's published score reproduced within a stated tolerance (5.5, 5.10); our pipeline matching the baseline's quality (5.11); the first accuracy-versus-cost chart from committed result files (5.12); and Q5 (5.3–5.7, 5.10–5.12).
- Each task has an issue under milestone 5.

## 5.1 The benchmarks package and the result-file format

Spends nothing. Comes first.

**Do**
- `benchmarks/` as a workspace member (C111): `pyproject.toml`, `uv.lock` updated, covered by `just check` (ruff, pyright strict, pytest) and CI's Python job; the console script `slm-ocr-bench` with its subcommands stubbed as the later tasks fill them.
- `results/schema/result.v1.schema.json` and the package's models and writer (C112); `results/README.md`: the layout, the schema, what is and is not committed (C127), and an index of milestone 4's cold-start and smoke files.
- A test that every file under `results/` validates against its schema and that no committed result's engine is anything but `modal`.
- `GLOSSARY.md`: **Result file** and **Run** (one pass of a system over a page set, with its result file), unless the glossary already holds a term for either.
- The README figure generator: allow two current milestones on one track, mark milestone 5 current in `showcase.toml`, and regenerate (`just readme-figures`, C129).

**Accept when**
- The models and the schema agree, in a test that validates a file written by the writer against the schema, and a file with a missing required field, an unknown field or an engine kind outside the list is refused.
- A result file under `results/` with engine kind `simulator` or `mac-local` fails the test, as does one that does not validate.
- `results/README.md` says what is committed and what is not, with the reasons of C127, and every relative link in it resolves.
- The README's status shows milestones 4 and 5 current on track B, and `just readme-check` passes.

## 5.2 Benchmark datasets, pinned and checked

Spends nothing and downloads no dataset to build or test. Needs 5.1.

**Do**
- `datasets` (C128): a manifest per benchmark at its pinned revision (C114, C116), every file with its path, size and SHA-256, generated by a script from the Hub's API and committed; the fetch, the re-check of a present file, the temporary name and rename. `slm-ocr-bench fetch <benchmark>` and `just bench-fetch`.
- The script that makes a manifest reads only the API; files outside LFS are hashed by downloading those small files alone (the JSONL tests and the READMEs), never the images or PDFs.
- `docs/benchmarks.md`, a first section: what each benchmark is, its licence and the pinned revisions, the disk each needs, and that datasets are downloaded at run time and never redistributed (ADR 0005).

**Accept when**
- Against a local HTTP server in the tests, the fetch writes every file of a small manifest; a file with one byte changed, or a short one, is refused with a message naming it and leaves nothing under its final name; a present, right file is kept without a download; a present, wrong one is replaced.
- A URL without a revision, or a server whose certificate fails verification, is refused.
- The committed manifests name the revisions of C114 and C116, hold 1,662 files for OmniDocBench and 1,418 for olmOCR-bench (as the Hub listed them on 2026-12-25; a different count stops the task), and `OmniDocBench.json`'s entry has the SHA-256 of C128.
- Nothing is written under the repository by a fetch; the cache path is printed.

## 5.3 The OmniDocBench runner

Spends nothing. Needs 5.1 and 5.2.

**Do**
- `benchmarks/envs/omnidocbench`: the scorer at the commit of C114, its dependencies pinned as its requirements pin them, Python 3.11, and a driver that writes the configuration (ground truth, predictions, `quick_match`, worker counts, timeouts), runs `pdf_validation.py` in a scratch directory, and returns the overall, sub-metric, per-attribute and per-page figures and the fallback counts as JSON.
- `omnidocbench` and `pages` (C117, C118): page images in, one prediction per page named as the scorer expects (`<image name without extension>.md`), resumable; then scoring, in the uv environment (no CDM) or in the image of C115 (with CDM), and the result file.
- A subset is a ground-truth file with exactly its pages, and the result file marks it.
- The fixtures of C125 in OmniDocBench's format.
- `docs/benchmarks.md`: how to run it, its commands, and its pins.

**Accept when**
- Through the official scorer, on the fixture, predictions written from the fixture's own ground truth score a text edit distance of 0 and table TEDS of 100 (or as close as the scorer's own normalisation allows, with the difference explained in the pull request).
- A run of the pipeline against the simulator on the fixture writes a result file that validates, with every page's record, and a second run with the same configuration parses nothing again.
- A page missing from the predictions is reported as missing before scoring, not scored silently as empty.
- With the image of C115 on a machine that has it, the fixture is scored with CDM and the result file names the image's digest; without it, the result file has no overall score and says CDM did not run.
- CI's `benchmarks` job runs the fixture through the scorer's environment, and `just check` passes.

## 5.4 The olmOCR-bench runner

Spends nothing. Needs 5.1 and 5.2.

**Do**
- `benchmarks/envs/olmocrbench`: `olmocr[bench]` at the commit of C116 with `numpy`, Python 3.12, Playwright's Chromium, and a driver that calls the scorer's evaluation with NumPy seeded and writes overall, per-category, confidence interval and per-test results as JSON.
- `olmocrbench`: PDFs in at 200 DPI, one prediction per PDF at `<candidate>/<folder>/<stem>_pg1_repeat1.md`, resumable (C118); scoring; the result file, with the mean without `headers_footers` labelled beside the overall (C116).
- The fixtures of C125 in olmOCR-bench's format.
- `docs/benchmarks.md`: how to run it, its commands and its pins.

**Accept when**
- On the fixture, predictions that hold each test's expected text pass every test, and an empty prediction fails the baseline test, through the official scorer.
- The same seed gives the same interval twice; the seed is in the result file.
- A run of the pipeline against the simulator on the fixture writes a result file that validates, and resumes without parsing again.
- A run limited to one category scores only that category's PDFs and the result file marks it a subset.
- CI's `benchmarks` job runs the fixture through the scorer's environment, and `just check` passes.

## 5.5 The GLM-OCR SDK baseline runner

Spends nothing. Needs 5.1 and 5.2; its runs use 5.3's and 5.4's scoring.

**Do**
- `benchmarks/envs/glmocr`: `glmocr[selfhosted]` 0.1.5 (C119), Python 3.12, its PP-DocLayoutV3 weights fetched at a pinned revision with checksums, as C57 does.
- `baseline_glmocr`: the generated configuration (self-hosted, engine URL, served name, proxy headers, layout on CPU, everything else at the SDK's defaults), a clean environment for the SDK's process, the run over a page set with the SDK's own batch command, flattening of its output, and a result file whose system is the SDK with its version and configuration.
- Read `main`'s unreleased fix (`0288f96bb9`) and record in the pull request whether the command line we run is affected (C119).
- Record the SDK's licence and that of each notable dependency in `docs/benchmarks.md` (C113).

**Accept when**
- A test reads the generated configuration and fails if the cloud mode is on, a sampling or geometry setting differs from the SDK's default, or the engine's headers are missing.
- The SDK's process gets no variable but those the runner names, and a test shows that the vendor's API key set in the runner's own environment does not reach it.
- Against the simulator on the OmniDocBench fixture, the SDK runs end to end and the flattened predictions are named as 5.3 expects; a page with no output is counted.
- The time the SDK's layout detection takes per fixture page on CPU is in the pull request, for 5.10's planning, with the machine and versions.
- The finding on the unreleased fix is in the pull request, and `just check` passes.

## 5.6 The throughput and cost runner

Spends nothing. Needs 5.1.

**Do**
- `throughput` (C122): a fixed page set at a stated concurrency to a ready engine, the warm-up discarded, pages per second and latency percentiles over the window, and the result file.
- `cost`: cost per 1,000 pages from the window's seconds and the price table of `slm_ocr_modal.budget` (its source and date copied into the result file), at the requests and at the limits; the session's metered cost from the billing summary before and after, recorded beside it.
- `docs/benchmarks.md`: how cost is counted, what it includes and leaves out (C122).

**Accept when**
- Against the simulator with a set time to first token, the runner's pages per second and percentiles match the figures computed by hand from the per-page records of the same run.
- The cost of a known window is computed to the cent from the table in a test, at the requests and at the limits, and a GPU with no price in the table is refused.
- A run whose window has fewer pages than the warm-up plus 100 is refused.
- The result file states the concurrency, warm-up, window, client machine, layout seconds and that layout is not priced, and `just check` passes.

## 5.7 Charts and the benchmark page from result files

Spends nothing. Needs 5.1.

**Do**
- `charts` (C123): the accuracy-versus-cost chart, light and dark SVG, and the benchmark page's tables, from `results/`, each point linked to its two result files and their commands; published figures as labelled reference marks only.
- README figure 7 drawn by the same code: unchanged while no result exists.
- `just bench-chart`, and the check of the generated page and chart in `just readme-check`, so CI compares them byte for byte.

**Accept when**
- With fixture result files in the tests (not under `results/`), the chart and page are generated and stable byte for byte across runs.
- The generator refuses a file that fails the schema, one whose engine is not `modal`, a subset run beside a published figure, and a point whose two runs differ in system, engine or recogniser revision, each with a message naming the file.
- With no result under `results/`, README figure 7 is byte for byte what it is today, and `just readme-check` passes.

## 5.8 The docs site's skeleton

Spends nothing. May start beside 5.7; merges after it.

**Do**
- `mkdocs.yml` and the `docs` dependency group (C124): Material's theme, navigation over the existing docs and decision records, the benchmark page, light and dark palettes, no external fonts (D31), no plugin but Material's built-in ones and no hooks.
- `just docs-serve`, `just docs-build`; `mkdocs build --strict` in CI.
- `.github/workflows/pages.yml`: build on every push to `main`, deploy through the `github-pages` environment, which waits for the owner's approval (owner question 7). Enabling Pages and the environment's reviewer are the owner's settings; the pull request lists them.
- Check every licence in the group against ADR 0005, and record the end-of-life date and the Zensical path in `docs/benchmarks.md` or the site's README.

**Accept when**
- `mkdocs build --strict` passes in CI, and a deliberately broken link in a test copy fails it.
- The built site loads no resource from another host (a test scans the built HTML for external `src` and `href` on scripts, styles and fonts).
- The workflow cannot deploy without the environment's approval, as its YAML shows, and the pull request states the settings the owner has to make.
- Every package in the `docs` group has a licence ADR 0005 allows, listed in the pull request.

## 5.9 A rehearsal on a Mac, with no figures

Spends nothing. Needs 5.3–5.6, and task 4.9's `just mac-engine`. A rehearsal, never a measurement (C66).

**Do**
- On the owner's Mac, with `just mac-engine glm-ocr`: fetch both datasets (C128), run our pipeline and the SDK on a handful of pages of each benchmark (under ten), and score them, to find format and plumbing faults before any GPU spend.
- Pull the image of C115 and score the handful with CDM under emulation, to show it runs.
- Time layout detection for both systems on CPU over the fixtures, for the planning of 5.10 (a time on the owner's Mac is a planning input, stated with the machine, never a published figure).

**Accept when**
- Both runners and the baseline produce predictions the scorers accept, for both benchmarks; every fault found is fixed in this pull request or has an issue.
- The image of C115 scores the handful with CDM on the Mac, or the pull request says why it cannot and the task stops for the owner.
- The pull request holds the commands, versions, exit codes and that each output validated, and no score, time, speed or token figure from the Mac engine (C66); nothing is committed under `results/`.
- The layout-detection timings are in the pull request with the machine and versions, labelled as planning inputs.

## 5.10 Reproduce the baseline's published score

Spends GPU: planned about $1.15; ceiling two 90-minute sessions, $3.37. Runs only after the owner approves it in the session, in January. Needs 5.3, 5.5, 5.6 and 5.9, and milestone 4's 4.2, 4.3 and 4.5.

**Do**
- Serve vLLM with GLM-OCR through `just modal-engine vllm-glm-ocr` (milestone 4), the guard at `SLM_OCR_MODAL_BUDGET=30`; run the SDK baseline over all 1,651 pages of OmniDocBench v1.6, in as many sessions as it takes, resuming (C118).
- Score with CDM in the image of C115; commit the result file. (The baseline's olmOCR-bench run comes last, in 5.11, C126.)
- `docs/benchmarks.md`: the reproduction, its figure beside 95.22 with the tolerance, and every pin.
- Move row V3's "Planned (milestone 5)" part to in place; add to V12 that the harness has reproduced a published score, or that it has not.

**Accept when**
- The result file is committed, validates, scores all 1,651 pages with CDM in the pinned image, and holds every pin of C114, C115 and C119, the engine's image digest and the GPU Modal reports.
- Its overall is within ±1.0 of 95.22, with whether it is within ±0.5 stated; or, if not, it is committed as it is, the gap is broken down by sub-metric and attribute, and the task has stopped and put it to the owner (C120).
- Each session's ceiling, the guard's answer and the metered cost from the billing summary are in the pull request beside the plan's figure.
- No app of the project is running on Modal at the end, shown by `modal app list`.
- The rows are updated, and every relative link in the changed documents resolves.

## 5.11 Our pipeline against the baseline, and its cost

Spends GPU: planned about $3.68; ceiling seven 90-minute sessions, $11.78. Runs only after the owner approves it in the session. Needs 5.10.

**Do**
- On the same engine: our pipeline, two-stage, profile `glm-ocr`, over all 1,651 OmniDocBench pages, scored as 5.10 was; then the throughput run of C122 at two concurrencies (32, the pipeline's default, and 64, the engine's `max_inputs`); then our pipeline over olmOCR-bench; last, if the guard allows it (C126), the baseline over olmOCR-bench, or else move that run to milestone 10 and say so.
- Compare with 5.10's result as C121 defines it.
- `docs/benchmarks.md`: both systems' scores side by side, per sub-metric and attribute, and our cost per 1,000 pages with its conditions.

**Accept when**
- The accuracy result files are committed, validate, and differ from the baseline's only in the system; the baseline's olmOCR-bench result is committed too, or the pull request says it moved to milestone 10 and why.
- Our overall OmniDocBench score is at least the baseline's measured overall less 1.0 (C121), or the task stops and puts the shortfall to the owner with its breakdown.
- The throughput result files hold pages per second, the latency percentiles and cost per 1,000 pages at the requests and the limits, with the price table's source and date, the warm-up and window, the concurrency and the metered cost of the session beside the computed figure.
- Each session's ceiling, the guard's answer and the metered cost are in the pull request beside the plan's figure; no app is left running.
- Every relative link in the changed documents resolves.

## 5.12 The first accuracy-versus-cost chart

Spends nothing. Needs 5.11.

**Do**
- Generate the chart, the benchmark page and README figure 7 from the committed result files (C123).
- Show the drafts to the owner in the pull request (owner question 7), with each figure's sources.
- Move row V11's milestone 5 part to in place.

**Accept when**
- The chart and page are generated from `results/` by `just bench-chart`, and `just readme-check` passes with figure 7 drawn from the results.
- Every figure on the page and in the README links to its result file, configuration and command, and no figure appears that is not in a result file or labelled with its published source.
- The owner has approved the drafts, in the pull request.

## 5.13 Close the milestone

**Do**
- Check every deviation row the milestone touched is current (D29, D34): V3, V11 and V12.
- `docs/benchmarks.md` and the README: the milestone's results and its actual spend against this file's estimate.
- Mark this file's finished tasks done, then set the version (owner question 11 of milestone 4) in every package that takes the release's version (on 2026-12-25, `core/pyproject.toml`, `services/worker/pyproject.toml` and `services/api/Cargo.toml`, as milestone 8's close did), and update `uv.lock` and `Cargo.lock`, following `CONTRIBUTING.md`'s release steps. `benchmarks/`, `contract-suite/` and `targets/modal/` stay at `0.0.0`.
- Tag with an annotated tag whose subject names the milestone, for example `vX.Y.0: milestone 5, Evaluation harness`.

**Accept when**
- Milestone 4 has closed, and milestone 5 has no open issue but this one, which the pull request closes.
- No app of this project is running on Modal, shown by `modal app list`.
- `just release-notes` lists the milestone's changes.
- After the owner merges and tags, the release exists with generated notes, and its title names milestone 5.
