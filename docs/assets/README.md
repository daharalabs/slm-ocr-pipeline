# README assets

Every figure and recording in the [README](../../README.md) is generated from source kept here (D31). Nothing is drawn by hand in an image editor, and nothing is loaded from another site: no badge services, no hotlinked images, no web fonts.

## What is here

| Path | What it is | Made by |
|---|---|---|
| `*-light.svg`, `*-dark.svg` | The README's figures, one per theme | [`readme_assets.py`](readme_assets.py) |
| [`showcase.toml`](showcase.toml) | What the figures show that the plans do not hold: each milestone's status, a short title for each defect, the measured figures with their sources, the stack | edited by hand |
| [`logos/`](logos/) | Logos from Simple Icons, byte for byte, and [`icons.toml`](logos/icons.toml), their record | copied from the Simple Icons package |
| [`tapes/`](tapes/) | [`vhs`](https://github.com/charmbracelet/vhs) tapes, one per terminal recording | edited by hand |
| `terminal/*.gif` | The terminal recordings | `vhs`, from the tapes |
| `terminal/*-pending.svg` | A stand-in for a recording whose tape cannot run yet | [`readme_assets.py`](readme_assets.py) |
| [`tests/`](tests/) | Tests of the generator, run by `just check` | |

## Rebuilding and checking

| Recipe | What it does |
|---|---|
| `just readme-figures` | Rewrites every SVG from its sources, in about a second. Needs only `uv sync`. |
| `just readme-gifs` | Records every GIF from its tape, then shrinks them with [`gifsicle`](https://www.lcdf.org/gifsicle/) (`-O3 --lossy=50 --colors 64`; the recording of `just check` goes from about 2.9 MB to about 1 MB). Needs [`vhs`](https://github.com/charmbracelet/vhs) (with `ttyd` and `ffmpeg`), `gifsicle`, Docker, `jq`, and the layout model (`just fetch-models`); `check.tape` runs the checks, which take a few minutes. |
| `just readme-assets` | Both of the above: every asset. |
| `just readme-check` | Changes nothing. Fails if a figure differs from what its sources give, a logo differs from the Simple Icons file recorded for it, a tape has no committed GIF (unless it is listed as pending), or a relative link or image in the README, `CONTRIBUTING.md` or this file does not resolve, anchors included. |

The same check runs as the `readme-check` pre-commit hook, so `just hooks` and CI's `hooks` job run it, and as a test, so `just check` and CI's `python` job run it too.

**What CI compares byte for byte, and what it does not.** The SVGs are a pure function of their sources, so CI rebuilds them and compares. The GIFs are not checked byte for byte: a recording captures real commands with real timings, so two recordings of the same tape always differ. CI checks instead that every tape has its GIF. Re-record the GIFs when what a tape shows changes, such as the output of `just check` or the contract suite.

To change a figure, edit its source and run `just readme-figures`:

- **Status** (the hero's status line, figures 4 and 5, the parse step in figure 6): `showcase.toml`. A milestone's name, order and GPU use come from [`plans/02-milestones.md`](../../plans/02-milestones.md).
- **Defects** (figure 4): the register in [`plans/00-reference-analysis.md`](../../plans/00-reference-analysis.md), section 5, and the `**Fixes.**` line of each milestone in the plan. A defect the plan does not list goes under `extra_fix`, with where its fix is recorded. The build fails if a defect has no short title, or a title names no defect.
- **By the numbers**: `[[figure]]` in `showcase.toml`, each with its source; the count of deviations comes from the rows of [`docs/deviations.md`](../deviations.md).
- **The output** (figure 2): [`contracts/examples/valid/two-stage-pdf.json`](../../contracts/examples/valid/two-stage-pdf.json); its Markdown is rendered by the pipeline's `to_markdown`, so a change to the Markdown rules shows up here.
- **The stack** (figure 8): `[[stack]]` in `showcase.toml`.
- **The pipeline, the targets, the benchmarks** (figures 1, 3 and 7): the drawing code in `readme_assets.py`.
- **The path of a change** (figure 9): `CHANGE_PATH` in `readme_assets.py`, which follows [`CONTRIBUTING.md`](../../CONTRIBUTING.md); a change to the workflow updates it too.

**When a pending recording can be made** (the `parse` command of task 3.7): run `vhs docs/assets/tapes/parse.tape`, delete its `[[pending_tape]]` entry, add the tape to the `readme-gifs` recipe, point the README at `terminal/parse.gif`, and run `just readme-figures`, which removes the stand-in.

## Figures and the numbers rule

Only measured figures are published, each with what produced it (the Numbers rule in [`CLAUDE.md`](../../CLAUDE.md)):

| Figure | Source |
|---|---|
| 2,076 tests (2,072 Python, 4 Rust), 99% line and branch coverage | `just check` on `main` at `0aae217` plus the README figure tests of #56, Apple M6, macOS 27.2.1, Python 3.12.16, Rust 1.100.1, 2026-12-23 |
| 143 MB installed, against 902 MB | [ADR 0007](../adr/0007-layout-detection-on-onnx-runtime.md): `du -sh` of each environment in Docker, `linux/arm64` |
| 0.57–1.16 s of layout detection per page | ADR 0007: two GitHub-hosted `ubuntu-24.04` runs, AMD EPYC 9V45 and 9V74, 4 vCPUs, `onnxruntime` 1.32.0, `test_the_time_of_one_page` |
| 22 deviations, 32 defects, 30 of them scheduled | Counted from `docs/deviations.md`, the defect register and the milestone plan when the figures are built |

There are no accuracy, throughput or cost figures yet; figure 7 says what will be measured and in which milestone.

## Design

- **Two themes.** Each figure is drawn twice, with a light and a dark palette, and the README chooses with `<picture>` and `prefers-color-scheme`, which GitHub maps to the reader's theme. The terminal recordings are dark in both.
- **Motion.** Animation is CSS inside the SVG, which GitHub renders in an `<img>`. Under `prefers-reduced-motion: reduce` nothing moves: every element shows in its final state, and the purely decorative moving parts are hidden.
- **Type.** System font stacks only (a serif for headlines, the system sans for text, the system monospace for code), so nothing is fetched and the figures render offline.
- **Status is never colour alone.** A tick, a half disc, a ring or a dash marks done, in progress, planned and not scheduled, beside words that say the same.
- **Accessibility.** Every SVG has `role="img"`, a `<title>` and a `<desc>`, and every image in the README has alt text that says what the figure shows.

## Logos

The logos are from [Simple Icons](https://simpleicons.org/) 16.41.0, copied byte for byte from the npm package [`simple-icons-16.41.0.tgz`](https://registry.npmjs.org/simple-icons/-/simple-icons-16.41.0.tgz) (SHA-256 `1c3449241d3069e6cdb778f64477ac7e4ebc5fff3e315a46b06d5386eceb42c1`). [`logos/icons.toml`](logos/icons.toml) records each file's SHA-256, the brand colour, the source and, where Simple Icons gives them, the brand guidelines and a licence; `just readme-check` fails if a file differs from its record.

**Licences.** Simple Icons is released under [CC0 1.0](https://github.com/simple-icons/simple-icons/blob/develop/LICENSE.md). One icon here has a licence of its own in Simple Icons' data:

| Logo | Licence | Attribution |
|---|---|---|
| Rust (`logos/rust.svg`) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | The Rust logo, by the Rust Foundation, from [rust-lang.org](https://www.rust-lang.org/policies/media-guide), via Simple Icons; used unmodified |

Every other logo in `logos/` carries no licence of its own in Simple Icons' data (Docker, Envoy Proxy, GitHub Actions, Grafana, Hugging Face, just, Kubernetes, Modal, NumPy, ONNX, OpenAPI Initiative, pre-commit, Prometheus, Pydantic, pytest, Python, Redis, Ruff, Tokio, uv, vLLM). As [Simple Icons' disclaimer](https://github.com/simple-icons/simple-icons/blob/develop/DISCLAIMER.md) says, that does not mean an icon is free of other rights.

**Trademarks.** Each logo is a trademark or a mark of its owner. It is used only to name the technology it stands for, which the project uses or has settled to use (marked "planned"), and implies no endorsement. The shapes are not altered. Each is filled with the brand colour Simple Icons records, or with the figure's text colour where that colour would all but vanish into the background, a contrast below 1.6:1 (just, NumPy, Rust and Tokio, black or near-black, on the dark theme; Ruff, Hugging Face and Modal, pale yellow and green, on the light one). Every logo sits beside its name, so none is the only way to tell what it stands for.

**The lettered marks** (Pd, Pi, hx, {}, St, Pr, Ax, SG, K) are the project's own, drawn for technologies with no Simple Icons logo: PDFium, Pillow, HTTPX, JSON Schema, Schemathesis, Pyright, Axum, SGLang and KEDA. They are not those projects' logos.
