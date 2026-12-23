# Milestone 3: Pipeline — task breakdown

| | |
|---|---|
| Version | v1 — 2026-12-23 (agreed by the owner) |
| Goal | A **document** becomes Markdown and **elements**, with no GPU involved |
| Exit evidence | `slm-ocr parse <file>` produces schema-valid output against the **simulator**; a failed **region** is reported as failed, never as empty success; golden-file tests cover assembly; `v0.3.0` tagged |
| Real GPU | None |

Tasks run in the order of the table. 3.1 comes first, because it fixes the types the other tasks share. After it, 3.2, 3.3, 3.4 and 3.5 do not depend on each other and may run in any order or side by side. 3.6 needs all four, 3.7 needs 3.6, and 3.8 closes the milestone. Each task is one GitHub issue and one pull request. Decision IDs (D9, …) refer to `plans/01-decisions.md`, defect IDs (R8, …) to `plans/00-reference-analysis.md`, section 5, row IDs (V3, …) to `docs/deviations.md`, and C1–C15 to the [milestone 2 breakdown](milestone-02-contracts.md).

| Task | Issue | Status |
|---|---|---|
| 3.0 Write the milestone 3 task breakdown | #40 | In review |
| 3.1 Documents, pages and the pipeline's types | #41 | Open |
| 3.2 Page triage | #42 | Open |
| 3.3 Layout detection on CPU | #43 | Open |
| 3.4 Cropping and recognition | #44 | Open |
| 3.5 Assembly into elements and Markdown | #45 | Open |
| 3.6 The pipeline: both shapes, concurrency and failure | #46 | Open |
| 3.7 The `parse` command, end to end against the simulator | #47 | Open |
| 3.8 Close the milestone | #48 | Open |

GitHub issues are the live record of status; this table is a convenience and may lag.

## Where each piece lives

- `core/` (`slm_ocr`): the **pipeline**, as a subpackage `slm_ocr.pipeline`, beside the result types and the **engine** client it builds on (D11). One module per step: `documents` (opening, checking and rasterising), `triage`, `layout` (the interface, the label table and post-processing), `layout_onnx` (the PP-DocLayoutV3 adapter), `models` (fetching and checking weights), `recognition` (the interface, cropping, **recogniser profiles** and the engine-backed **recogniser**), `assembly` and `markdown`, and `cli`. Profiles ship as TOML files inside the package.
- `core/tests/`: unit tests; `pipeline_support.py` with the stand-in layout detector and the scripted recogniser (C26); golden files under `core/tests/golden/`; fixture documents under `core/tests/documents/`, written by `core/scripts/make_documents.py` so their licence is ours. The contract's fixtures in `contracts/examples/documents/` are reused where they fit.
- Layout weights are never committed. They are fetched by a command into a cache directory, at a pinned revision with a checked SHA-256 (C18), and CI caches that directory.
- No change to `contracts/`, `contract-suite/` or the Rust code, unless the owner settles one of the contract questions below by a patch to `contracts/README.md`.

## Choices this breakdown assumes

The IDs continue the project's numbering from C15, so that a C number means one thing across milestones. The owner agreed C16–C30 on 2026-12-23, with every question below answered as recommended. None changes a settled decision; the questions for the owner are listed after the table. **ADR** marks a choice that is hard to reverse, surprising and a real trade-off, whose record goes in the named task's pull request.

| ID | Choice | Used by |
|---|---|---|
| C16 | The pipeline is a library first: a `Pipeline` built once (it loads the layout model and holds the engine client) and `await pipeline.parse(document_bytes) -> ParseOutcome`, which is the result (or the error of a failed parse), the outcome (`succeeded`, `partial`, `failed`, matching C3) and a parse report. The `slm-ocr parse` command is a thin wrapper on it, with `argparse` from the standard library, so no CLI dependency. The worker (milestone 8) and the Modal target (milestone 6) call the same library. A parse is a pure function of the document and the configuration, so it is safe to repeat (ADR 0003's at-least-once delivery). | all |
| C17 | **ADR.** Layout detection runs PP-DocLayoutV3's official ONNX export (`PaddlePaddle/PP-DocLayoutV3_onnx`) on ONNX Runtime's CPU provider, not the safetensors weights through PyTorch and `transformers` as the reference does. Same detections within 2 px on the pages checked, a fifth of the install size, two thirds of the memory, about twice the speed on Linux, and the box decoding and reading order are inside the graph (see "The layout check" below). No OpenCV anywhere: its wheels bundle FFmpeg under LGPL-2.1, which ADR 0005 excludes, so polygon outlines, which `transformers` computes with OpenCV, are not used; regions are boxes. | 3.3 |
| C18 | Weights are fetched only by an explicit command (`slm-ocr models fetch`, `just fetch-models`), from a URL that names the revision by commit, checked against a SHA-256 kept in the code, and written to a temporary name and renamed only after the check, so a partial or altered file is never used (S1 for the layout model; milestone 4 does the recognisers). `parse` never downloads anything and never contacts any host but the engine; missing or mismatched weights is an error that names the fetch command. | 3.3, 3.6 |
| C19 | Rasterising: PDFs with pypdfium2 at 200 DPI, with the long side capped at 3,500 px (the reference's settings, both configurable), page rotation applied; PNG and JPEG with Pillow, EXIF orientation applied, transparency composited on white, every mode converted to 8-bit RGB. A page's size is in points for a PDF and pixels for an image, as displayed (contract). Pages are rasterised one at a time as the pipeline reaches them, never all at once (C29). | 3.1 |
| C20 | The document checks are the contract's: signature at offset 0 (C15), at most 10 MiB (C5), refused as unreadable when it does not parse or needs a user password (C11), and refused when it has more pages than a configurable limit, with the code reserved for it, `too_many_pages`. Each check raises a typed error whose code is the contract's code, so a target maps it without translation (R7). | 3.1 |
| C21 | **Page triage** (D9) in its first version sends every page on to layout detection or recognition, and records, per page, the signals milestone 11's digital-page path will need: the number of characters in the PDF's text layer, the share of the page covered by image objects, and whether the page came from an image. The signals go in the parse report, not in the result, so `result.v1` does not change. | 3.2 |
| C22 | Each of PP-DocLayoutV3's 25 labels maps to an element type and to what recognition does with it (the table in 3.3). Page furniture (header, footer, page number, footnote, side text) is kept as typed elements and recognised, where the reference drops it, because the schema has types for it and a consumer can set it aside; it is left out of the document's Markdown (C27). Pictures, charts and seals become `figure` elements and are recognised with the plain-text prompt, so their text is the lettering in them, as the schema defines (owner question 2). Overlapping detections of one area under two labels keep the higher score, and an inline formula inside a text region is dropped, since the text region's recognition reads it. | 3.3 |
| C23 | A **recogniser profile** holds what depends on the recogniser: one prompt per recognition task, the sampling fields, the crop geometry (the multiple a side is rounded to, the minimum and maximum pixels), the image encoding, the table format asked for, and the token limit. The first two profiles, GLM-OCR and Qwen 3.5 4B, are written from their model cards and are not tuned until real recognisers run in milestones 4 and 5. Nothing tuned for one recogniser is applied to another (P4). Every setting is read, and an unknown key is an error (P2). | 3.4 |
| C24 | One explicit, configurable limit on recognition requests in flight, held by the `Pipeline` and shared by every parse it runs, so a worker running several jobs does not multiply the engine's load. Default 32. No other cap exists anywhere on the path: the engine client already sets no connection limit (P1). | 3.6 |
| C25 | Only the engine client's typed errors and a response cut off by the token limit make an element `failed`, with a message saying which; any other exception fails the parse, so a bug is never reported as a failed region (R8). The outcome is `succeeded` with no failed element, `partial` with at least one failed and at least one succeeded, and `failed` when the document cannot be processed or every element failed (owner question 4). A document whose pages hold no regions is `succeeded` with no elements. | 3.4, 3.6 |
| C26 | Golden-file tests get different text per region from stand-ins at the pipeline's own interfaces: a stand-in layout detector that returns regions read from a file, and a scripted recogniser keyed by page and region. Not the simulator's SQLite dataset mode (see "The golden-file check" below); this settles the point milestone 2 left open. The simulator still runs end to end in echo mode, where each element's text carries the image its region was cropped to, which 3.7 checks. | 3.5, 3.6, 3.7 |
| C27 | Markdown is a pure function of the elements, for the whole document and for one page (milestone 5 writes one file per page). `title` is `#`, `section_heading` `##`, `list_item` `- `, a table its HTML or Markdown, a formula a `$$` block, `code` a fenced block, a figure its text as a paragraph when it has any, other types their text; page furniture is left out; a failed element is an HTML comment, `<!-- element <id> failed -->`, so a reader of the Markdown alone sees the gap. | 3.5 |
| C28 | Recognised text is normalised by type before it becomes an element: code fences around a whole answer removed; a formula's math delimiters removed (the contract's rule, and the double wrapping of P4); heading, list and emphasis markers removed from types without a `text_format`; a table's `text_format` taken from what came back when it is recognisably HTML or a Markdown table, otherwise the format the profile asked for; table HTML reduced to an allow-list of table tags and the `colspan` and `rowspan` attributes, so no script or link from a recogniser reaches a consumer. | 3.4 |
| C29 | Pages go through the pipeline as a stream: at most a configurable number of pages (default 2) are rasterised ahead of recognition, layout detection runs in a worker thread so recognition of earlier pages continues, and memory does not grow with the page count. The document's bytes stay in memory; no file is written (R9). | 3.6 |
| C30 | `slm-ocr parse` writes the result JSON to standard output or `--output`, the Markdown to `--markdown`, and the parse report as JSON to standard error with `--report`. Exit codes: 0 succeeded, 3 partial, 1 failed, 2 a usage error, so a script cannot mistake a partial result for success. Configuration comes from flags and `SLM_OCR_*` environment variables only; engine headers, which can be secrets such as Modal's proxy credentials (D22), are read from the environment as well as from repeatable flags. | 3.7 |

### Questions for the owner

Answered by the owner on 2026-12-23: each as recommended.

1. **C17, the layout runtime.** Recommended: ONNX Runtime with the official export. The cost is that pre-processing (resize to 800 × 800, scale to [0, 1]) and the reading of the output rows are ours, against a less documented export, where `transformers` would give a documented model class. The benefit is a dependency the size of a small library instead of PyTorch, less memory per worker, and no OpenCV. Either way, the reference's NMS and merging heuristics are ours to write.
2. **C22, figures.** Recommended: recognise them with the plain-text prompt, because the schema says a figure's text is whatever can be read in it, and empty text from a skipped figure would claim there was nothing to read. The reference skips them, which is cheaper. The mapping is configuration, so milestone 10's numbers can change it.
3. **C22, page furniture.** Recommended: keep and recognise it, as typed elements left out of the Markdown. The reference drops it, which saves recognition calls; olmOCR-bench rewards dropping it from the Markdown, which C27 already does.
4. **C25, every element failed.** Recommended: the outcome is `failed` (code `processing_failed`), not `partial`, so that the worker's retry and dead-letter logic (milestone 8) acts on an engine that was down for the whole job, and a client is not handed a result with no text. The alternative keeps the failed elements visible as a `partial` result.
5. **C25, cut-off responses.** Recommended: a response cut off by the token limit makes its element `failed`, because a truncated table or paragraph is not the content (P5 is fixed properly in milestone 4).
6. **C20, the page limit's default.** The contract reserved `too_many_pages` and left the value to milestone 7. Recommended: the pipeline enforces a configurable limit with a default of 500 pages, and milestone 7's API uses the same value. A higher default lets a single job hold a worker for a long time.
7. **Inline math in plain text.** The contract says an element without a `text_format` holds plain text with no markup. A paragraph often holds inline math, which recognisers write as `$…$`. Recommended: a patch to `contracts/README.md` saying that inline math written as LaTeX between single `$` is content, not markup, and may appear in plain text; C28 then leaves it alone. Without it, C28 must either drop the delimiters (losing what is math) or break the rule.
8. **C21, triage signals outside the result.** Recommended: keep them in the parse report until milestone 11 knows which ones matter; adding a field to the result later is a minor version (C9).
9. **Dependencies in `core/`.** Recommended: Pillow, pypdfium2, NumPy and ONNX Runtime become plain dependencies of `slm-ocr`, not an optional extra, since every user of the pipeline needs them and together they add about 140 MB installed on Linux. `contract-suite/` depends on `slm-ocr` for the result types and so installs them too.
10. **The model's licence statement.** Both Hugging Face repositories (`PP-DocLayoutV3_onnx` and `_safetensors`) declare `apache-2.0` in their model card's metadata and link a `LICENSE` file that is not in the repository; PaddleOCR, which publishes the model, is Apache-2.0. Recommended: accept, and record the model, the revision and where the licence is stated in `NOTICE` and in the ADR.

---

## 3.0 Write the milestone 3 task breakdown

**Do**
- This file, after the checks below.
- Open one issue per task 3.1–3.8 under milestone 3, each with its acceptance criteria, once the owner agrees the breakdown.

**Accept when**
- The owner has agreed this file, including C16–C30 and the answers to the questions above.
- Every scope item and the exit evidence in `plans/02-milestones.md` section 3 is covered by a task's acceptance criteria: rasterising (3.1), page triage (3.2), layout detection on CPU (3.3), cropping regions (3.4), concurrent recognition through the engine client (3.4, 3.6), assembly into elements and Markdown (3.5), per-region failure reporting (3.6), the command (3.7), both shapes behind one interface (3.6), and R7 (3.1), R8 (3.6), R9 (3.6), P1 (3.6), P2 (3.4), P4 (3.4), S3 (3.6).
- Each task has an issue under milestone 3.

## The layout check (done 2026-12-23)

`plans/02-milestones.md` asks for layout detection with PP-DocLayoutV3 running on CPU. The model was run on an Apple M6 (arm64, macOS 27.2, Python 3.12.16), both natively and in Docker 29.9 (`linux/arm64`), on page 1 and page 4 of a 16-page A4 PDF rasterised at 200 DPI (1,654 × 2,339 px) and on the model card's demo image (1,654 × 2,339 px). Times are wall-clock for one page, batch size 1; the first run includes warm-up. They are measurements of this machine, not figures to publish.

| | PyTorch + `transformers` (the reference's way) | ONNX Runtime + the official ONNX export |
|---|---|---|
| Weights | `PaddlePaddle/PP-DocLayoutV3_safetensors` at `e4f489dc536556fc1be02b973ba06756e0d4a2ac`, `model.safetensors` 133,270,468 bytes, SHA-256 `5ea422c6cc5fe759a47e1357c35639b58173508e025a3131cbe4b6ac59e2b85e`; 33.2 M parameters, float32 | `PaddlePaddle/PP-DocLayoutV3_onnx` at `46bbdf188bb0a772c08aed74882ce7e51a8f1ea6`, `inference.onnx` 130,502,049 bytes, SHA-256 `45bf71750b00739a41fc209f132eb104a4d6b5bb29483c9078164d8b87cf28ba` |
| Licence | `apache-2.0` in the model card's metadata (both repositories); no `LICENSE` file in either; PaddleOCR is Apache-2.0 | same |
| Packages | `torch` 2.16.0, `torchvision` 0.29.2 (needed by the image processor), `transformers` 5.27.1 (support since 5.1.0, 2026-02-05; the reference pins 5.3.0); `post_process_object_detection` also needs OpenCV | `onnxruntime` 1.32.0 (needs `numpy`, `protobuf`, `flatbuffers`, `packaging`), Pillow and NumPy for pre-processing |
| Installed, Linux arm64 | 902 MB venv (`torch` 641 MB), CPU wheels from `download.pytorch.org/whl/cpu`; `uv sync` 60 s. PyPI's Linux `torch` wheel instead pulls the CUDA libraries | 143 MB venv with pypdfium2 and Pillow; `uv sync` 13 s |
| Load | 0.13–0.43 s | 0.21–0.26 s |
| Inference, macOS | 0.35–0.77 s at 2 threads, 0.25–0.30 s at 4 or 8 | 0.57–0.85 s, default threads |
| Inference, Linux arm64 (Docker) | 1.2–1.6 s at 2 or 4 threads | 0.54–0.64 s |
| Peak memory (macOS, RSS) | 2.1 GB (the forward pass adds about 1.4 GB to 0.4 GB loaded) | 1.3 GB |
| Output | logits, boxes, reading-order logits and masks for 300 queries; boxes, order and polygons decoded in Python | 300 rows of `[label, score, x0, y0, x1, y1, order]` in the input image's pixels, plus masks |

- **Parity.** On all three pages, both runtimes found the same regions (11, 13 and 13 above a score of 0.3) in the same reading order, with boxes within 2 px. The one difference was a near tie: one header area scored as both `header` and `header_image` near 0.5, in opposite order.
- **Labels.** The ONNX export's `inference.yml` lists the 25 labels by name. The safetensors `config.json` collapses four pairs (`display_formula` and `inline_formula` to `formula`, `footer_image` to `footer`, `header_image` to `header`, `vertical_text` to `text`), which is why the GLM-OCR SDK overrides it with its own table.
- **What post-processing is ours either way.** The model returns overlapping boxes for one area under two labels (the header above) and inline formulas inside text regions (page 4). `transformers` applies no NMS; the GLM-OCR SDK applies its own (`layout_nms`, per-class merge modes). Hence the last sentence of C22.
- **OpenCV.** `opencv-python-headless` 5.1.0.95 is tagged Apache-2.0, but its wheel bundles `libavcodec`, `libavformat`, `libavutil` and `libswscale`, and its `LICENSE-3RD-PARTY.txt` says "FFmpeg is redistributed within all opencv-python packages" under the LGPL-2.1. ADR 0005 keeps LGPL out of what the project ships, so C17 avoids it.
- **CI.** A GitHub-hosted `ubuntu-24.04` runner has 4 vCPUs, 16 GB of memory and 14 GB of disk. The ONNX path needs about 140 MB of packages, which the uv cache keeps, and 130 MB of weights, which an `actions/cache` entry keyed on the SHA-256 keeps, saved on `main` only like the other caches. A miss downloads from Hugging Face.
- **Not done.** The real model was not run on an x86_64 runner; 3.3's CI run is that measurement.

<details>
<summary>Commands behind these measurements (zsh on macOS; scripts and data in separate scratch directories)</summary>

```bash
# Model metadata, files, sizes and LFS checksums at a pinned revision
curl -s 'https://huggingface.co/api/models/PaddlePaddle/PP-DocLayoutV3_safetensors?blobs=true'
curl -s 'https://huggingface.co/api/models/PaddlePaddle/PP-DocLayoutV3_onnx/revision/46bbdf188bb0a772c08aed74882ce7e51a8f1ea6?blobs=true'
# First transformers release with the model
for v in v5.0.0 v5.1.0; do gh api "repos/huggingface/transformers/contents/src/transformers/models/pp_doclayout_v3?ref=$v" --jq length; done

# Native environment (pyproject dependencies):
#   torch==2.16.0 torchvision transformers==5.27.1 pypdfium2==5.16.0 pillow==13.0.0 onnxruntime==1.32.0 pypdf==7.4.2
uv sync
export HF_HOME=$PWD/../hf-cache
.venv/bin/python -I -c "from huggingface_hub import snapshot_download as s
s('PaddlePaddle/PP-DocLayoutV3_safetensors', revision='e4f489dc536556fc1be02b973ba06756e0d4a2ac', allow_patterns=['*.json', 'model.safetensors'])
s('PaddlePaddle/PP-DocLayoutV3_onnx', revision='46bbdf188bb0a772c08aed74882ce7e51a8f1ea6', allow_patterns=['inference.*'])"
shasum -a 256 ../hf-cache/hub/models--PaddlePaddle--*/snapshots/*/{model.safetensors,inference.onnx}

# measure_layout.py: rasterise page 1 at 200 DPI (long side <= 3500), load, infer four times,
# post-process boxes and order without OpenCV, print ru_maxrss. THREADS sets torch's threads.
for t in 1 4 8; do THREADS=$t HF_HUB_OFFLINE=1 .venv/bin/python -I measure_layout.py paper.pdf "$SAFETENSORS_DIR"; done
# onnx_probe.py: same page through onnxruntime; onnx_vs_torch.py: both runtimes, row by row
.venv/bin/python -I onnx_probe.py "$ONNX_DIR/inference.onnx" layout_demo.jpg
.venv/bin/python -I onnx_vs_torch.py paper.pdf "$ONNX_DIR/inference.onnx" "$SAFETENSORS_DIR" . 3

# Linux arm64: the same scripts in ghcr.io/astral-sh/uv:python3.12-bookworm-slim, torch from
# https://download.pytorch.org/whl/cpu (an explicit uv index); du -sh on the environment
docker run --rm -v "$PWD":/w/proj -w /w/proj ghcr.io/astral-sh/uv:python3.12-bookworm-slim sh -c 'uv sync -q && du -sh /opt/venv'

# OpenCV's bundled libraries and licence notice
unzip -l opencv_python_headless-5.1.0.95-cp37-abi3-manylinux_2_28_x86_64.whl | grep -E 'libav|swscale'
unzip -p opencv_python_headless-5.1.0.95-cp37-abi3-manylinux_2_28_x86_64.whl '*LICENSE-3RD-PARTY.txt' | grep -n FFmpeg
```

</details>

## The rasterising check (done 2026-12-23)

With pypdfium2 5.16.0 (PDFium 161.0.8216.0) and Pillow 13.0.0, in the environment above:

- **Rotation.** For a page given `/Rotate 90` with pypdf, `PdfPage.get_size()` returned 841.9 × 595.3 pt (the mediabox stays 595.3 × 841.9) and `render()` returned 2,339 × 1,654 px, so both follow the page as displayed, as the contract asks. The text layer's character boxes stay in unrotated page space, which milestone 11 must transform.
- **Speed.** A 200 DPI render of an A4 page took 11–40 ms after the first (152 ms, including loading).
- **Triage signal.** Counting the text layer's characters on all 16 pages took 13 ms in total (2,218–3,378 per page, 328 on the last). A PDF holding one picture had 0 characters and one image object.
- **The contract's fixtures.** pypdfium2 and Pillow reached the contract's verdict on every file in `contracts/examples/documents/`: the owner-password PDF opens, the user-password PDF fails ("Incorrect password error"), `no-structure.pdf` fails ("Data format error"), the truncated PNG and JPEG fail.
- **EXIF.** A JPEG stored as 400 × 100 with orientation 6 is 100 × 400 after `ImageOps.exif_transpose`.
- **Licence.** pypdfium2 is Apache-2.0 or BSD-3-Clause (its documentation CC-BY-4.0); PDFium is BSD-3-Clause; the wheel ships the licences of PDFium's bundled libraries (FreeType, HarfBuzz, ICU, libjpeg-turbo, libpng, OpenJPEG, zlib and others), all permissive. The ICU notice quotes a GPL-2.0 Autoconf macro used only to build ICU, with Autoconf's exception, which is not in the binary. pypdfium2's own README warns that its musl builds may link `libgcc`; the project's images and CI use glibc (manylinux) wheels. The alternatives that render PDFs are PyMuPDF (AGPL-3.0) and Poppler through `pdf2image` (GPL), both excluded by ADR 0005; pypdf reads but does not render.

## The golden-file check (done 2026-12-23)

Milestone 2 left open how golden-file tests get different text for each region. Read in `llm-d-inference-sim` v1.1.0 (`docs/response_generation.md`, `docs/configuration.md`, `docs/dataset_tool.md`, `docs/tokenization.md`, `pkg/dataset/custom_dataset.go`):

- Dataset responses exist only in **random** mode; the project's simulator runs in echo mode (C8), so a second service would be needed.
- A response is found by a hash of the tokenised conversation. Without `--render-url`, tokenisation is the simulator's own regex and FNV-32a hashes, and building the SQLite file needs the project's `ds-tool` with a running vLLM render server for a real model's tokenizer. Every crop's base64 bytes would be part of the hashed prompt, so any change to cropping or encoding, or to Pillow's encoder, would invalidate the dataset.
- When the hash is not found, the simulator returns **a random response from the dataset**, with no error, so a stale dataset gives wrong text silently.

**Choice:** C26, stand-ins at the pipeline's interfaces. They key text by page and region, which survives changes to cropping, and they can fail a chosen region. The simulator in echo mode still covers the real engine path in 3.7, where each element's text holds the data URL of the image its region was sent as, so the test can check that every element got its own crop.

---

## 3.1 Documents, pages and the pipeline's types

**Do**
- `slm_ocr.pipeline` with the types the other tasks build on, written first so they can proceed side by side: a document's pages (number, size and unit as displayed, the source kind), a rendered page image, a region (layout label, box in the page image's pixels, score, position in the page's reading order), a recognition task (`text`, `table`, `formula`), a recognition (text, cut off or not), and the `Pipeline`'s configuration as pydantic models with unknown fields forbidden (P2).
- `documents`: open a document from bytes with the checks of C20 (R7), raising a typed error per contract code; list its pages; rasterise one page at a time as C19 sets out. pypdfium2 objects are closed deterministically, so none outlives the call that opened it.
- `core/scripts/make_documents.py` and the fixtures it writes under `core/tests/documents/`, all made by the project: a PDF with a page rotated 90°, a PDF with pages of two sizes, a PDF holding only a picture (a scanned page), a JPEG with EXIF orientation 6, a PNG with transparency, a CMYK JPEG, a 16-bit PNG, a palette PNG, and a text page with a title, two columns, a table and a displayed formula for the layout model to find (3.3, 3.7).
- New dependencies of `core/`: Pillow (MIT-CMU) and pypdfium2 (Apache-2.0 or BSD-3-Clause; PDFium BSD-3-Clause), with the licence check recorded in the pull request. pypdfium2 has no type information, so it is reached through this module only, with a stub under `typings/` for the calls used.

**Accept when**
- For every fixture in `contracts/examples/documents/`, opening it gives the contract's verdict: accepted, `unsupported_document_type`, or `unreadable_document`, with the same expectations the contract suite has. A document of 10 MiB is accepted and one byte more is `document_too_large`. A PDF over the page limit is `too_many_pages`, and the limit is configurable.
- The rotated page's size is reported as displayed (width and height swapped) and its image is rendered upright; the EXIF JPEG is reported and rendered at its displayed orientation; the transparent PNG's transparent pixels are white; every fixture renders as 8-bit RGB.
- A page rendered at 200 DPI has the size the DPI implies, and one whose long side would exceed the cap is scaled so its long side is exactly the cap, with both values configurable; a test covers each.
- Opening and rendering a document creates no file: a test points `tempfile` at an empty directory and checks it is still empty afterwards, and the test run shows no warning about PDFium objects left open (pytest treats warnings as errors).
- `just check` passes, with pyright strict and no ignores in `slm_ocr.pipeline`.

## 3.2 Page triage

**Do**
- `triage`: a page-triage interface that takes a page and returns a decision (recognise, or, from milestone 11, read the page directly) with the signals of C21, and its first implementation, which always decides to recognise.
- Move the status of row V4 of `docs/deviations.md` to in place for the step, with the digital-page path planned for milestone 11.

**Accept when**
- The text fixture PDF's pages report a non-zero character count and a low image coverage; the picture-only PDF's page reports zero characters and an image coverage near 1; an image document's page reports that it came from an image; and every page is decided as recognise.
- Computing the signals for every page of a 16-page text PDF takes under 100 ms on the CI runner, measured in the test and printed.
- A test with a stand-in triage that decides "read directly" for a page shows the interface carries that decision, so milestone 11 adds an implementation and changes no signature.
- Row V4 has its new status, and every relative link in the changed documents resolves.

## 3.3 Layout detection on CPU

**Do**
- `layout`: the layout-detection interface (a page image in, regions out), the label table below, and the post-processing of C22: a score threshold (0.3, as the reference, configurable, with optional per-label thresholds), overlap suppression across labels, dropping an inline formula inside a text region, clamping boxes to the page and dropping degenerate ones.
- `layout_onnx`: the PP-DocLayoutV3 adapter on ONNX Runtime (C17). Pre-processing to 800 × 800, scaled to [0, 1], with Pillow and NumPy; output rows read by their 25 label names from `inference.yml`; regions in the order the model predicts. One ONNX Runtime session per `Pipeline`, shared across threads; the thread count is configurable.
- `models` and `slm-ocr models fetch` (with `just fetch-models`): download `inference.onnx` and `inference.yml` from `PaddlePaddle/PP-DocLayoutV3_onnx` at revision `46bbdf188bb0a772c08aed74882ce7e51a8f1ea6`, check their SHA-256, and write them atomically under `SLM_OCR_MODELS_DIR`, default `~/.cache/slm-ocr/models` (C18).
- A stand-in layout detector in `core/tests/pipeline_support.py` that returns regions read from a JSON file, for the other tasks' tests (C26).
- In CI's Python job: restore and, on `main`, save the models directory keyed on the checksums; run `just fetch-models` on a miss; set `SLM_OCR_REQUIRE_LAYOUT_MODEL=1`. Tests that need the real weights carry a `layout_model` marker and are skipped with a message when the weights are absent, unless that variable is set, as the simulator tests are.
- An ADR, "Layout detection runs on ONNX Runtime, not PyTorch" (C17), with the layout check's evidence, the OpenCV finding and the parity result. Add row V19 to `docs/deviations.md` (layout runtime) and row V20 (labels kept as typed elements, C22), and the model, its revision and its licence statement to `NOTICE`. Record in the pull request anything adapted from the GLM-OCR SDK's layout post-processing (Apache-2.0).
- New dependencies of `core/`: ONNX Runtime (MIT) and NumPy (BSD-3-Clause), with ONNX Runtime's own dependencies, protobuf (BSD-3-Clause) and flatbuffers (Apache-2.0). ONNX Runtime has no type information, so it is reached through `layout_onnx` only, with a stub under `typings/`.

Proposed label table, to be settled in the pull request (task `—` means the element is not sent to the recogniser; none is in this proposal):

| Label | Element type | Task | | Label | Element type | Task |
|---|---|---|---|---|---|---|
| `abstract` | `paragraph` | text | | `header_image` | `page_header` | text |
| `algorithm` | `code` | text | | `image` | `figure` | text |
| `aside_text` | `other` | text | | `inline_formula` | `formula` | formula |
| `chart` | `figure` | text | | `number` | `page_number` | text |
| `content` (table of contents) | `other` | text | | `paragraph_title` | `section_heading` | text |
| `display_formula` | `formula` | formula | | `reference` | `paragraph` | text |
| `doc_title` | `title` | text | | `reference_content` | `paragraph` | text |
| `figure_title` | `caption` | text | | `seal` | `figure` | text |
| `footer` | `page_footer` | text | | `table` | `table` | table |
| `footer_image` | `page_footer` | text | | `text` | `paragraph` | text |
| `footnote` | `footnote` | text | | `vertical_text` | `paragraph` | text |
| `formula_number` | `other` | text | | `vision_footnote` | `footnote` | text |
| `header` | `page_header` | text | | | | |

**Accept when**
- Unit tests of pre- and post-processing run on synthetic output rows, without the weights: thresholds, overlap suppression across labels keeping the higher score, the inline formula inside a text region dropped and one outside kept, clamping, degenerate boxes dropped, and reading order kept.
- A test asserts that all 25 labels of `inference.yml` are in the table and that every element type in it is in `result.v1`.
- With the real weights (`layout_model` marker, run in CI, not skipped), the text fixture page of 3.1 yields regions that include a `doc_title`, a `table` and a `text`, every box inside the page, and the test prints the wall time of one page on the runner. (The fixture exists to exercise these labels; if the model does not find them, the fixture changes, not the test.)
- The fetch command refuses a file whose SHA-256 does not match and leaves no file at the final path; with the weights absent, building a `Pipeline` raises an error that names the fetch command; loading the weights makes no network connection (a test blocks sockets).
- The ADR, rows V19 and V20 and the `NOTICE` entry are in the pull request, and the CI run shows the layout-model tests executed.

## 3.4 Cropping and recognition

**Do**
- `recognition`: the recogniser interface (an image and a recognition task in, a recognition out, with a reference to the page and region that the engine never sees, so a stand-in can key on it), cropping a region from its page image with a configurable margin, resizing it to the profile's geometry, and encoding it.
- An engine-backed recogniser on the engine client of 2.4: it takes its prompt, sampling fields, image encoding and token limit from a recogniser profile (C23), and normalises the answer by element type (C28). A response marked cut off, or an engine error, comes back as a failure with a message, never as text (C25).
- Profiles for GLM-OCR and Qwen 3.5 4B as TOML in the package, each with the model card it was written from. A single-stage recognition task (a whole page, `other` with `text_format` `markdown`) is part of the profile, for 3.6.
- A scripted recogniser in `core/tests/pipeline_support.py` that answers from a table keyed by page and region and can fail a chosen region, for golden-file tests (C26).
- Add **recogniser profile** to `GLOSSARY.md`; add row V21 to `docs/deviations.md`: the reference applies GLM-OCR's prompts, sampling and 28 px geometry to Qwen 3.5 4B; this project keeps them per recogniser (P4).

**Accept when**
- A crop of a known box from a fixture page has the expected size before and after resizing for each profile (multiples of 28 for GLM-OCR, 32 for Qwen 3.5 4B, within the minimum and maximum pixels), and a box at the page edge is cropped inside the page.
- Through `httpx.MockTransport`, the request for each recognition task carries that task's prompt, the profile's sampling fields and the crop as a data URL of the profile's encoding, and nothing tuned for the other profile.
- A profile with an unknown key, or a configuration naming a profile that does not exist, is refused when loaded, with a message naming the key (P2).
- Normalisation has a table-driven test per rule of C28: fences, each kind of formula delimiter, heading, list and emphasis markers, table format detection, and table HTML with a `script` element, an event attribute and a link reduced to the allow-list.
- Engine timeouts, unavailability, rejection, a malformed response and a cut-off response each come back as a failure whose message names the cause, and an exception that is not an engine error propagates.
- Row V21 and the glossary entry are in the pull request.

## 3.5 Assembly into elements and Markdown

**Do**
- `assembly`: turn each page's regions and recognitions into `result.v1` elements: IDs, reading order across the whole document (the page's order within pages in page order), bounding boxes as fractions of the page image, clamped and with `x0 < x1`, `y0 < y1`, element type and `layout_label` from the label table, `text_format` from recognition, and failed elements with their message and no text. A single-stage page becomes one `other` element with the whole page as its box (C4).
- `markdown`: C27, for the document and for one page.
- Golden-file tests (C26): each case is a document from 3.1's fixtures or the contract's, the stand-in layout's regions and the scripted recogniser's texts, with the expected result JSON and Markdown under `core/tests/golden/<case>/`. A `--update-golden` pytest option rewrites them, so a change shows up as a diff in review. Cases: two columns, a table in HTML and one in Markdown, a formula given with delimiters, a failed region, page furniture, a figure with and without text, the rotated page, the EXIF JPEG, two pages, a blank page, and a single-stage document.

**Accept when**
- Every golden result validates against `contracts/result.v1.schema.json` and parses into the Python types with the semantic check, and every golden Markdown file matches what the code renders.
- The failed-region case has an element with status `failed`, an error message and no text, and its comment in the Markdown; no case has a failed element rendered as empty text.
- Page furniture is in the elements and not in the Markdown; reading-order positions are unique across pages; the rotated page's boxes are fractions of the page as displayed.
- Without `--update-golden` the tests never write a file.

## 3.6 The pipeline: both shapes, concurrency and failure

**Do**
- `Pipeline` and `parse` (C16): open and check the document, then for each page triage, layout detection (two-stage) or a whole-page region (single-stage), cropping, recognition, and assembly. The shape is configuration, and both go through the same recogniser interface.
- Pages streamed with bounded look-ahead and layout detection in a worker thread (C29). Recognition through one semaphore of the configured size, shared by every parse of the `Pipeline` (C24). Requests run in a task group, so cancelling a parse cancels its requests and leaves no task behind.
- The outcome and failure rules of C25, and a parse report: the configuration and versions used (package, profile, layout model revision), per-stage durations, pages, regions, recognition requests, retries, failures, and the triage signals (C21). No document text in the report or in logs.
- The engine client is the only thing that sends a request, to the configured base URL only; no environment variable changes where documents go (S3).
- Move the status of row V5 of `docs/deviations.md` to in place: the pipeline produces the schema's output.

**Accept when**
- With the stand-in layout and the scripted recogniser, the golden cases of 3.5 come out of `parse` from the document's bytes, in both shapes.
- With a scripted recogniser that records requests in flight and 600 regions: the peak equals the configured limit for 1, 32 and 512, never exceeds it, and two parses run at once on one `Pipeline` share the limit (P1).
- A scripted failure of one region gives a `partial` outcome with that element failed and every other succeeded; a failure of every region gives the outcome the owner chooses for question 4; an exception raised by a buggy stand-in propagates out of `parse` instead of becoming a failed element (R8).
- No more page images are alive at once than the look-ahead plus the pages in recognition, checked with a counting stand-in on a 50-page document.
- Cancelling a parse while requests are blocked leaves no running task, checked by the test.
- A parse creates no file anywhere (`tempfile` pointed at an empty directory and the working directory compared before and after) (R9).
- With `ZHIPU_API_KEY`, `GLMOCR_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `HTTP_PROXY` and `HTTPS_PROXY` set, every request a parse makes goes to the configured base URL, through `httpx.MockTransport`, and the package imports neither `openai` nor `glmocr` (S3).
- Row V5 has its new status.

## 3.7 The `parse` command, end to end against the simulator

**Do**
- `slm-ocr parse <file>` as the package's console script, as C30 sets out, with options for the engine URL and model, the profile, the shape, the concurrency limit, the DPI and long-side cap, the page limit, the models directory and engine headers; `--wait-ready <seconds>` calls the engine client's readiness check first, for a **cold start** (milestone 4).
- End-to-end tests in CI's Python job, where the simulator and the cached layout weights are present: the command run as a subprocess on the text fixture and on a PNG, against the simulator.
- `docs/pipeline.md`: the steps, the configuration, the profiles, fetching the layout model, running `parse`, what the outcome and exit codes mean, and what the simulator can and cannot show. Add `just fetch-models` and `slm-ocr parse` to `CONTRIBUTING.md`.
- Move the status of row V3 of `docs/deviations.md` to in place for the pipeline, with the comparison against the GLM-OCR SDK **baseline** planned for milestone 5.

**Accept when**
- Against the simulator, `slm-ocr parse` exits 0 and its standard output validates against `result.v1` and the semantic check, for both fixtures, in both shapes. This is the milestone's first exit evidence; the pull request links the CI run.
- Each element's text, as echoed by the simulator, contains the data URL of an image whose size matches that element's bounding box after the profile's resizing, and no two elements carry the same image, so every region's answer reached its own element.
- With `X-Return-Error: 503` sent as an engine header, every element is `failed` with a message, the outcome and exit code are those of question 4's answer, and no element has text: the second exit evidence.
- A document over 10 MiB, a text file named `.pdf` and the user-password PDF each exit 1 with the contract's code in the error on standard error.
- `--report` prints a report that parses as JSON and names the profile, the layout model revision and the per-stage durations.
- Row V3 has its new status, and every relative link in the changed documents resolves.

## 3.8 Close the milestone

**Do**
- Check every deviation this milestone introduced has its row, with its status current (D29, D34): V3, V4 and V5 moved; V19, V20 and V21 added.
- Update the README's status and link `docs/pipeline.md`.
- Mark this file's tasks done, then set the version in `core/pyproject.toml` and `services/api/Cargo.toml` to `0.3.0` and update `uv.lock` and `Cargo.lock`, following `CONTRIBUTING.md`'s release steps. `contract-suite/` stays at `0.0.0`.

**Accept when**
- Milestone 3 has no open issues other than this one, which the pull request closes.
- `just release-notes` lists the milestone's changes.
- After the owner merges and tags, the `v0.3.0` release exists with generated notes.
