# Milestone 3: Pipeline — task breakdown

| | |
|---|---|
| Version | v1.2 — 2026-12-26 (C27 amended for #198, decided by the owner; C28 amended for it too, decided by the owner's delegate). v1.1 — 2026-12-23 (agreed by the owner; revised after the review of #49) |
| Goal | A **document** becomes Markdown and **elements**, with no GPU involved |
| Exit evidence | `slm-ocr parse <file>` produces schema-valid output against the **simulator**; a failed **region** is reported as failed, never as empty success; golden-file tests cover assembly; `v0.3.0` tagged |
| Real GPU | None |

Tasks run in the order of the table. 3.1 comes first, because it fixes what the other tasks share: the types, the layout-detection and recogniser interfaces, the label table and a stand-in for each interface. The table and the stand-ins are there, and not in 3.3 and 3.4, so that no other task waits for those two: after 3.1, tasks 3.2, 3.3, 3.4 and 3.5 do not depend on each other and may run in any order or side by side. 3.6 needs all four, 3.7 needs 3.6, and 3.8 closes the milestone. Each task is one GitHub issue and one pull request. Decision IDs (D9, …) refer to `plans/01-decisions.md`, defect IDs (R8, …) to `plans/00-reference-analysis.md`, section 5, row IDs (V3, …) to `docs/deviations.md`, and C1–C15 to the [milestone 2 breakdown](milestone-02-contracts.md).

| Task | Issue | Status |
|---|---|---|
| 3.0 Write the milestone 3 task breakdown | #40 | Done (#49) |
| 3.1 Documents, pages and the pipeline's types | #41 | Done (#50) |
| 3.2 Page triage | #42 | Done (#51) |
| 3.3 Layout detection on CPU | #43 | Done (#52) |
| 3.4 Cropping and recognition | #44 | Done (#53) |
| 3.5 Assembly into elements and Markdown | #45 | Done (#54) |
| 3.6 The pipeline: both shapes, concurrency and failure | #46 | Done (#55) |
| 3.7 The `parse` command, end to end against the simulator | #47 | Done (#57) |
| 3.8 Close the milestone | #48 | Done (#59) |

GitHub issues are the live record of status; this table is a convenience and may lag.

## Where each piece lives

- `core/` (`slm_ocr`): the **pipeline**, as a subpackage `slm_ocr.pipeline`, beside the result types and the **engine** client it builds on (D11). One module per step: `documents` (opening, checking and rasterising), `triage`, `layout` (the interface, the label table and post-processing), `layout_onnx` (the PP-DocLayoutV3 adapter), `models` (fetching and checking weights), `recognition` (the interface, cropping, recogniser profiles and the engine-backed **recogniser**), `assembly` and `markdown`, and `cli`. Profiles ship as TOML files inside the package.
- `core/tests/`: unit tests; `pipeline_support.py` with the stand-in layout detector and the scripted recogniser (C26); golden files under `core/tests/golden/`; fixture documents under `core/tests/documents/`, written by `core/scripts/make_documents.py` so their licence is ours. The contract's fixtures in `contracts/examples/documents/` are reused where they fit.
- Layout weights are never committed. They are fetched by a command into a cache directory, at a pinned revision with a checked SHA-256 (C18), and CI caches that directory.
- No change to `contracts/`, `contract-suite/` or the Rust code.

## Choices this breakdown assumes

The IDs continue the project's numbering from C15, so that a C number means one thing across milestones. The owner agreed C16–C30 on 2026-12-23, with every question below answered as recommended except question 7, whose answer is written out there. None changes a settled decision; the questions for the owner are listed after the table. **ADR** marks a choice that is hard to reverse, surprising and a real trade-off, whose record goes in the named task's pull request.

| ID | Choice | Used by |
|---|---|---|
| C16 | The pipeline is a library first: a `Pipeline` built once (it loads the layout model and holds the engine client) and `await pipeline.parse(document_bytes) -> ParseOutcome`, which is the result (or the error of a failed parse), the outcome (`succeeded`, `partial`, `failed`, matching C3) and a parse report. The `slm-ocr parse` command is a thin wrapper on it, with `argparse` from the standard library, so no CLI dependency. The worker (milestone 8) and the Modal target (milestone 6) call the same library. A parse is a pure function of the document and the configuration, so it is safe to repeat (ADR 0003's at-least-once delivery). | all |
| C17 | **ADR.** Layout detection runs PP-DocLayoutV3's official ONNX export (`PaddlePaddle/PP-DocLayoutV3_onnx`) on ONNX Runtime's CPU provider, not the safetensors weights through PyTorch and `transformers` as the reference does. Same detections on the pages checked, with boxes within 2 px but for one that differs by 6 px, a sixth of the install size, two thirds of the memory, about twice the speed on Linux, and the box decoding and reading order are inside the graph (see "The layout check" below). No OpenCV anywhere: its wheels bundle FFmpeg under LGPL-2.1, which ADR 0005 excludes, so polygon outlines, which `transformers` computes with OpenCV, are not used; regions are boxes. | 3.3 |
| C18 | Weights are fetched only by an explicit command (`slm-ocr models fetch`, `just fetch-models`), from a URL that names the revision by commit, checked against a SHA-256 kept in the code, and written to a temporary name and renamed only after the check, so a partial or altered file is never used (S1 for the layout model; milestone 4 does the recognisers). `parse` never downloads anything and never contacts any host but the engine; missing or mismatched weights is an error that names the fetch command. | 3.3, 3.6 |
| C19 | Rasterising: PDFs with pypdfium2 at 200 DPI, page rotation applied; PNG and JPEG with Pillow, EXIF orientation applied, transparency composited on white, every mode converted to 8-bit RGB, with 16-bit greyscale scaled to 8 bits rather than clipped. The long side of a page image is capped at 3,500 px, for a rendered PDF page and for an image document alike (the reference's DPI and cap, both configurable). A page's size is in points for a PDF and pixels for an image, as displayed (contract), whether or not the page image was scaled down. Pages are rasterised one at a time as the pipeline reaches them, never all at once (C29). | 3.1 |
| C20 | The document checks are the contract's: signature at offset 0 (C15), at most 10 MiB (C5), refused as unreadable when it does not parse or needs a user password (C11), and refused when it has more pages than a configurable limit, with the code reserved for it, `too_many_pages`. An image of more than 89,478,485 pixels (Pillow's `MAX_IMAGE_PIXELS`, above which it warns and, at twice that, raises) is also refused as `unreadable_document`, before its pixels are decoded; milestone 7 settles the limit a target applies at submission. So is an image with a row longer than Pillow can decode, judged from its header too (issue #86; see [the pipeline](../docs/pipeline.md#the-limits-on-an-image)). Each check raises a typed error whose code is the contract's code, so a target maps it without translation (R7). | 3.1 |
| C21 | **Page triage** (D9) in its first version sends every page on to layout detection or recognition, and records, per page, the signals milestone 11's digital-page path will need: the number of characters in the PDF's text layer, the share of the page covered by image objects, and whether the page came from an image. The signals go in the parse report, not in the result, so `result.v1` does not change. | 3.2 |
| C22 | Each of PP-DocLayoutV3's 25 labels maps to an element type and a recognition kind (the table in 3.1). Page furniture is kept as typed elements and recognised, where the reference drops it, because the schema has types for it and a consumer can set it aside; it is left out of the document's Markdown (C27). Furniture is every `page_header`, `page_footer` and `page_number` element, every `footnote` element unless its `layout_label` is `vision_footnote` (the note under a table or figure, which stays in the Markdown), and the element whose `layout_label` is `aside_text`. Pictures, charts and seals become `figure` elements and are recognised with the plain-text prompt, so their text is the lettering in them, as the schema defines (owner question 2). Layout post-processing drops duplicate and nested boxes, so that text is not read twice (the rules and thresholds are in 3.3). | 3.1, 3.3 |
| C23 | A recogniser profile holds what depends on the recogniser: one prompt per recognition kind, the sampling fields, the crop geometry (the multiple a side is rounded to, the minimum and maximum pixels), the image encoding, the table format asked for, and the token limit. The first two profiles, GLM-OCR and Qwen 3.5 4B, are written from their model cards and are not tuned until real recognisers run in milestones 4 and 5. Nothing tuned for one recogniser is applied to another (P4). Every setting is read, and an unknown key is an error (P2). Owner's decision of 2026-12-23: Qwen's sampling departs from its card, decoding greedily (`temperature` 0, `presence_penalty` 0) for repeatable transcription (C16). | 3.4 |
| C24 | One explicit, configurable limit on recognition requests in flight, held by the `Pipeline` and shared by every parse it runs, so a worker running several jobs does not multiply the engine's load. Default 32. No other cap exists anywhere on the path: the engine client already sets no connection limit (P1). | 3.6 |
| C25 | Only the engine client's typed errors and a response cut off by the token limit make an element `failed`, with a message saying which; any other exception fails the parse, so a bug is never reported as a failed region (R8). The outcome is `succeeded` with no failed element, `partial` with at least one failed and at least one succeeded, and `failed` when the document cannot be processed or every element failed (owner question 4). A document whose pages hold no regions is `succeeded` with no elements. Decided 2026-12-23 in the review of #55, following the reason of question 4: the outcome is `failed` (`processing_failed`) when at least one element was sent and every element sent failed, whatever elements were not sent. | 3.4, 3.6 |
| C26 | Golden-file tests get different text per region from stand-ins at the pipeline's own interfaces: a stand-in layout detector that returns regions read from a file, and a scripted recogniser keyed by page and region. Not the simulator's SQLite dataset mode (see "The golden-file check" below); this settles the point milestone 2 left open. The simulator still runs end to end in echo mode, where each element's text carries the image its region was cropped to, which 3.7 checks. | 3.5, 3.6, 3.7 |
| C27 | Markdown is a pure function of the elements, for the whole document and for one page (milestone 5 writes one file per page). `title` is `#`, `section_heading` `##`, `list_item` `- `, a table its HTML or Markdown, a formula a `$$` block, `code` a fenced block, a figure its text as a paragraph when it has any, other types their text; page furniture (C22) is left out; a failed element is an HTML comment, `<!-- element <id> failed -->`, so a reader of the Markdown alone sees the gap. Recognised text cannot add raw HTML or a link to it: `<` and the brackets of link syntax are escaped (inside math spans and formula blocks a space is added instead, which LaTeX ignores), a code block's fence is longer than any run of backticks in it, and the only raw HTML is the table tags of C28's allow-list and the failed-element comments. Not covered: an element's own `text`, which is what was recognised and is for a consumer to escape before rendering it; a bare URL that a renderer turns into a link by itself; and the commands with which a math renderer makes links. Amended 2026-12-26, decided by the owner (#198): a `$ … $` span with a space or tab just inside each dollar is a math span too, so that inline math written that way is not escaped as text, which changes its LaTeX and fails olmOCR-bench's math tests. A span with no space inside its dollars keeps the rule it had, pandoc's [`tex_math_dollars`](https://pandoc.org/MANUAL.html#extension-tex_math_dollars): no space just inside, and no digit after the closing `$`. That rule reads a spaced span as text, as does [markdown-it-texmath](https://github.com/goessner/markdown-it-texmath); [mdit-py-plugins' dollarmath](https://mdit-py-plugins.readthedocs.io/en/latest/) takes it as math by default, and olmOCR-bench's math test takes whatever is between two dollars. So that prose with dollar amounts is not read as math, a spaced span is one only if it is on one line, neither of its dollars is half of a `$$`, its closing `$` is before no digit and does not open a span with no space inside, and it does not run from one amount to another (`$ 5 and $ 10`). Dollars pair in reading order, so a stray `$` before a spaced span can leave it text. A space on one side only is text. | 3.5 |
| C28 | Recognised text is normalised by type before it becomes an element. Code fences around a whole answer are removed, and a formula's math delimiters (the contract's rule, and the double wrapping of P4). From the other types without a `text_format`, except `code`, whose text is otherwise kept as it is, the markup a recogniser adds is removed: `#` heading markers at the start of a `title` or `section_heading`, a `-`, `*` or `+` bullet at the start of a `list_item`, `**…**` emphasis pairs, and a single `*…*` or `_…_` pair around the whole text. Everything else is taken as printed text and kept: numbering such as "3. Methods" or "1. Smith, J.", a footnote's leading `*`, a dash or asterisk that starts a paragraph, an unpaired `**kwargs`, `x**2 + y**2`, `__init__`. No marker rule alters a math span (`$…$`, `$$…$$`, `\(…\)`, `\[…\]`). A table's `text_format` is taken from what came back when it is recognisably HTML or a Markdown table, otherwise it is the format the profile asked for; table HTML is reduced to an allow-list of table tags and the `colspan` and `rowspan` attributes, with no blank line in it. Amended 2026-12-26, decided by the owner's delegate (#198): a spaced `$ … $` span, as C27 defines it, is a math span here too, so no marker rule alters it; the two `$` spans are defined once for both. Accepted with it: a `**…**` pair in prose between two dollars that read as such a span is kept. | 3.4 |
| C29 | Pages go through the pipeline as a stream. A page image lives from rasterisation until its regions are cropped, and at most a configurable number of page images (default 2) exist at once. The next page is rasterised only while this parse has fewer crops waiting or in recognition than the limit of C24, so the crops held are bounded by that limit and the regions of the pages in hand, and the images held do not grow with the page count. Layout detection runs in a worker thread so recognition of earlier pages continues. The document's bytes stay in memory; no file is written (R9). | 3.6 |
| C30 | `slm-ocr parse` writes the result JSON to standard output or `--output`, the Markdown to `--markdown`, and the parse report as JSON to standard error with `--report`. Exit codes: 0 succeeded, 3 partial, 1 failed, 2 a usage error, so a script cannot mistake a partial result for success; a failed parse writes its error code to standard error and no result. Configuration comes from flags and `SLM_OCR_*` environment variables only, a flag winning over its variable. Engine headers, which can be secrets such as Modal's proxy credentials (D22), are given with a repeatable flag or in `SLM_OCR_ENGINE_HEADERS`, one header a line. | 3.7 |

### Questions for the owner

Answered by the owner on 2026-12-23: each as recommended, except question 7, whose answer is written out.

1. **C17, the layout runtime.** Recommended: ONNX Runtime with the official export. The cost is that pre-processing (resize to 800 × 800, scale to [0, 1]) and the reading of the output rows are ours, against a less documented export, where `transformers` would give a documented model class. The benefit is a dependency the size of a small library instead of PyTorch, less memory per worker, and no OpenCV. Either way, the reference's NMS and merging heuristics are ours to write.
2. **C22, figures.** Recommended: recognise them with the plain-text prompt, because the schema says a figure's text is whatever can be read in it, and empty text from a skipped figure would claim there was nothing to read. The reference skips them, which is cheaper. The mapping is configuration, so milestone 10's numbers can change it.
3. **C22, page furniture.** Recommended: keep and recognise it, as typed elements left out of the Markdown. The reference drops it, which saves recognition calls; olmOCR-bench rewards dropping it from the Markdown, which C27 already does.
4. **C25, every element failed.** Recommended: the outcome is `failed` (code `processing_failed`), not `partial`, so that the worker's retry and dead-letter logic (milestone 8) acts on an engine that was down for the whole job, and a client is not handed a result with no text. The alternative keeps the failed elements visible as a `partial` result.
5. **C25, cut-off responses.** Recommended: a response cut off by the token limit makes its element `failed`, because a truncated table or paragraph is not the content (P5 is fixed properly in milestone 4).
6. **C20, the page limit's default.** The contract reserved `too_many_pages` and left the value to milestone 7. Recommended: the pipeline enforces a configurable limit with a default of 500 pages, and milestone 7's API uses the same value. A higher default lets a single job hold a worker for a long time.
7. **Inline math in plain text.** The contract says an element without a `text_format` holds plain text with no markup. A paragraph often holds inline math, which recognisers write as `$…$`. The owner's answer: no contract change. The `text` of such an element stays plain text, as released in `v0.2.0`. Where a recogniser writes inline math, such as `$x_i$`, those characters are kept verbatim as ordinary plain-text content, and a consumer shows them literally: there is no escaping rule and no version change. Inline math renders as math only in the document-level `markdown`. C28's marker rules never alter a math span.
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
- Every scope item and the exit evidence in `plans/02-milestones.md` section 3 is covered by a task's acceptance criteria: rasterising (3.1), page triage (3.2), layout detection on CPU (3.3), cropping regions (3.4), concurrent recognition through the engine client (3.4, 3.6), assembly into elements and Markdown (3.5), per-region failure reporting (3.6), the command (3.7), both shapes behind one interface (3.6), and R7 (3.1), R8 (3.6), R9 (3.6), P1 (3.6), P2 (3.4, 3.6), P4 (3.4), S3 (3.6).
- Each task has an issue under milestone 3.

## The layout check (done 2026-12-23)

`plans/02-milestones.md` asks for layout detection with PP-DocLayoutV3 running on CPU. The model was run on an Apple M6 (arm64, macOS 27.2, Python 3.12.16), both natively and in Docker 29.9 (`linux/arm64`), on three pages of 1,654 × 2,339 px: page 1 and page 4 of a 16-page A4 PDF rasterised at 200 DPI, and the model card's demo image. Times are wall-clock for one page, batch size 1; the first run includes warm-up. The PyTorch times include the image processor and the post-processing; the ONNX times are the session run alone, without pre-processing, which both feed the model at 800 × 800. The PyTorch times are for page 1 of the paper, the ONNX times for the demo image. They are measurements of this machine, not figures to publish.

- **Inputs.** The paper is [arXiv 2606.23344](https://arxiv.org/abs/2606.23344v1), version 1 (`paper.pdf`, SHA-256 `6331259d7f49aa70883a881b5aed5fd0cd7b9efead4bb69097f0ec612fda0d9a`). The demo image is <https://paddle-model-ecology.bj.bcebos.com/paddlex/imgs/demo_image/layout_demo.jpg> (SHA-256 `785b7d19f158dcb636342dd3378ed3a4cddb7333d2d71688f0baa5c25a88ad51`). Neither is committed.

| | PyTorch + `transformers` (the reference's way) | ONNX Runtime + the official ONNX export |
|---|---|---|
| Weights | `PaddlePaddle/PP-DocLayoutV3_safetensors` at `e4f489dc536556fc1be02b973ba06756e0d4a2ac`, `model.safetensors` 133,270,468 bytes, SHA-256 `5ea422c6cc5fe759a47e1357c35639b58173508e025a3131cbe4b6ac59e2b85e`; 33.2 M parameters, float32 | `PaddlePaddle/PP-DocLayoutV3_onnx` at `46bbdf188bb0a772c08aed74882ce7e51a8f1ea6`, `inference.onnx` 130,502,049 bytes, SHA-256 `45bf71750b00739a41fc209f132eb104a4d6b5bb29483c9078164d8b87cf28ba` |
| Licence | `apache-2.0` in the model card's metadata (both repositories); no `LICENSE` file in either; PaddleOCR is Apache-2.0 | same |
| Packages | `torch` 2.16.0, `torchvision` 0.29.2 (needed by the image processor), `transformers` 5.27.1 (support since 5.1.0, 2026-02-05; the reference pins 5.3.0); `post_process_object_detection` also needs OpenCV | `onnxruntime` 1.32.0 (needs `numpy`, `protobuf`, `flatbuffers`, `packaging`), Pillow and NumPy for pre-processing |
| Installed, Linux arm64 | 902 MB venv (`torch` 641 MB), CPU wheels from `download.pytorch.org/whl/cpu`; `uv sync` 60 s. PyPI's Linux `torch` wheel instead pulls the CUDA libraries | 143 MB venv with pypdfium2 and Pillow; `uv sync` 13 s |
| Load | 0.13–0.43 s | 0.21–0.26 s |
| Inference, macOS | 0.35–0.77 s at 2 threads, 0.24–0.32 s warm at 4 or 8 | 0.57–0.85 s, default threads |
| Inference, Linux arm64 (Docker) | 1.2–2.0 s at 2 or 4 threads | 0.54–0.64 s |
| Peak memory (macOS, RSS) | 2.1 GB (the forward pass adds about 1.4 GB to 0.4 GB loaded) | 1.3 GB |
| Output | logits, boxes, reading-order logits and masks for 300 queries; boxes, order and polygons decoded in Python | 300 rows of `[label, score, x0, y0, x1, y1, order]` in the input image's pixels, plus masks |

- **Parity.** On all three pages, both runtimes found the same regions (11, 13 and 13 above a score of 0.3) in the same reading order. On the paper's two pages, compared row by row by `onnx_vs_torch.py`, every box was within 2 px. On the demo image, compared from what the two runs printed, one footnote box differed by 6 px and the others by at most 2 px. The one difference in labels was a near tie: one header area scored as both `header` and `header_image` near 0.5, in opposite order.
- **Labels.** The ONNX export's `inference.yml` lists the 25 labels by name. The safetensors `config.json` collapses four pairs (`display_formula` and `inline_formula` to `formula`, `footer_image` to `footer`, `header_image` to `header`, `vertical_text` to `text`), which is why the GLM-OCR SDK overrides it with its own table.
- **What post-processing is ours either way.** The model returns overlapping boxes for one area under two labels (the header above) and inline formulas inside text regions (page 4). `transformers` applies no NMS; the GLM-OCR SDK applies its own (`layout_nms`, per-class merge modes). Hence the last sentence of C22.
- **OpenCV.** `opencv-python-headless` 5.1.0.95 is tagged Apache-2.0, but its wheel bundles `libavcodec`, `libavformat`, `libavutil` and `libswscale`, and its `LICENSE-3RD-PARTY.txt` says "FFmpeg is redistributed within all opencv-python packages" under the LGPL-2.1. ADR 0005 keeps LGPL out of what the project ships, so C17 avoids it.
- **CI.** A GitHub-hosted `ubuntu-24.04` runner has 4 vCPUs, 16 GB of memory and 14 GB of disk. The ONNX path needs about 140 MB of packages, which the uv cache keeps, and 130 MB of weights, which an `actions/cache` entry keyed on the SHA-256 keeps, saved on `main` only like the other caches. A miss downloads from Hugging Face.
- **Not done.** The real model was not run on an x86_64 runner; 3.3's CI run is that measurement.

<details>
<summary>Commands behind these measurements (zsh on macOS; scripts, environments and downloads in separate scratch directories)</summary>

From a scratch directory holding `scripts/` (the five scripts below), `data/dl/` (the two inputs), `hf-cache/` (the weights) and one directory for each environment, `probe/`, `linuxprobe/` and `linuxonnx/`, each with its `pyproject.toml` below:

```bash
# Model metadata, files, sizes and LFS checksums at a pinned revision
curl -s 'https://huggingface.co/api/models/PaddlePaddle/PP-DocLayoutV3_safetensors?blobs=true'
curl -s 'https://huggingface.co/api/models/PaddlePaddle/PP-DocLayoutV3_onnx/revision/46bbdf188bb0a772c08aed74882ce7e51a8f1ea6?blobs=true'
# First transformers release with the model
for v in v5.0.0 v5.1.0; do gh api "repos/huggingface/transformers/contents/src/transformers/models/pp_doclayout_v3?ref=$v" --jq length; done

# Inputs
curl -sL -o data/dl/paper.pdf https://arxiv.org/pdf/2606.23344v1
curl -sL -o data/dl/layout_demo.jpg https://paddle-model-ecology.bj.bcebos.com/paddlex/imgs/demo_image/layout_demo.jpg

# Native environment, and the weights
cd probe && uv sync
export HF_HOME=$PWD/../hf-cache
.venv/bin/python -I -c "from huggingface_hub import snapshot_download as s
s('PaddlePaddle/PP-DocLayoutV3_safetensors', revision='e4f489dc536556fc1be02b973ba06756e0d4a2ac', allow_patterns=['*.json', 'model.safetensors'])
s('PaddlePaddle/PP-DocLayoutV3_onnx', revision='46bbdf188bb0a772c08aed74882ce7e51a8f1ea6', allow_patterns=['inference.*'])"
export HF_HUB_OFFLINE=1
H=../hf-cache/hub
ST=$H/models--PaddlePaddle--PP-DocLayoutV3_safetensors/snapshots/e4f489dc536556fc1be02b973ba06756e0d4a2ac
ONNX=$H/models--PaddlePaddle--PP-DocLayoutV3_onnx/snapshots/46bbdf188bb0a772c08aed74882ce7e51a8f1ea6/inference.onnx
shasum -a 256 $ST/model.safetensors $ONNX

# PyTorch: time and peak memory on page 1; THREADS sets torch's threads
for t in 1 4 8; do THREADS=$t .venv/bin/python -I ../scripts/measure_layout.py ../data/dl/paper.pdf $ST; done
# The same on the demo image, which prints its rows, and where the memory goes
.venv/bin/python -I ../scripts/measure_layout.py ../data/dl/layout_demo.jpg $ST
.venv/bin/python -I ../scripts/mem_split.py ../data/dl/layout_demo.jpg $ST
# ONNX Runtime: time, peak memory and rows on the demo image
.venv/bin/python -I ../scripts/onnx_probe.py $ONNX ../data/dl/layout_demo.jpg
# Both runtimes, row by row, on page 1 and then page 4 (index 3)
.venv/bin/python -I ../scripts/onnx_vs_torch.py ../data/dl/paper.pdf $ONNX $ST ../scripts
.venv/bin/python -I ../scripts/onnx_vs_torch.py ../data/dl/paper.pdf $ONNX $ST ../scripts 3
cd ..

# Linux arm64: install size and time, PyTorch and then ONNX Runtime
linux() { docker run --rm -e UV_PROJECT_ENVIRONMENT=/opt/venv -e UV_LINK_MODE=copy -e HF_HUB_OFFLINE=1 \
  -v $PWD/$1:/w/proj -v $PWD/scripts:/w/scripts:ro -v $PWD/hf-cache:/w/hf:ro -v $PWD/data/dl:/w/dl:ro \
  -w /w/proj ghcr.io/astral-sh/uv:python3.12-bookworm-slim sh -c "uv sync -q && du -sh /opt/venv && $2"; }
ST=/w/hf/hub/models--PaddlePaddle--PP-DocLayoutV3_safetensors/snapshots/e4f489dc536556fc1be02b973ba06756e0d4a2ac
ONNX=/w/hf/hub/models--PaddlePaddle--PP-DocLayoutV3_onnx/snapshots/46bbdf188bb0a772c08aed74882ce7e51a8f1ea6/inference.onnx
linux linuxprobe "du -sh /opt/venv/lib/python3.12/site-packages/torch && for t in 2 4; do THREADS=\$t /opt/venv/bin/python -I /w/scripts/measure_layout.py /w/dl/paper.pdf $ST; done"
linux linuxonnx "/opt/venv/bin/python -I /w/scripts/onnx_probe.py $ONNX /w/dl/layout_demo.jpg"

# OpenCV's bundled libraries and licence notice
unzip -l opencv_python_headless-5.1.0.95-cp37-abi3-manylinux_2_28_x86_64.whl | grep -E 'libav|swscale'
unzip -p opencv_python_headless-5.1.0.95-cp37-abi3-manylinux_2_28_x86_64.whl '*LICENSE-3RD-PARTY.txt' | grep -n FFmpeg
```

</details>

<details>
<summary>Sources of the five scripts</summary>

`measure_layout.py`:

```python
"""Rasterise one page at 200 DPI with pypdfium2 and run PP-DocLayoutV3 on CPU."""
import os, sys, time, resource, platform, json
t0 = time.perf_counter()
import torch, transformers, pypdfium2 as pdfium, PIL
from PIL import Image
from transformers import AutoImageProcessor, AutoModelForObjectDetection
t_import = time.perf_counter() - t0

def rss_mb():
    # macOS ru_maxrss is bytes, Linux is KiB
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r / 1e6 if sys.platform == "darwin" else r / 1e3

src, model_dir = sys.argv[1], sys.argv[2]
threads = int(os.environ.get("THREADS", "0"))
if threads:
    torch.set_num_threads(threads)
print("python", platform.python_version(), platform.machine(), "torch", torch.__version__, "transformers", transformers.__version__,
      "pypdfium2", pdfium.version.PYPDFIUM_INFO, "pdfium", pdfium.version.PDFIUM_INFO, "threads", torch.get_num_threads())
print(f"import {t_import:.2f}s rss {rss_mb():.0f}MB")

t = time.perf_counter()
if src.endswith(".pdf"):
    pdf = pdfium.PdfDocument(src)
    page = pdf[0]
    w, h = page.get_size()
    scale = 200 / 72
    long_side = max(w, h) * scale
    if long_side > 3500:
        scale *= 3500 / long_side
    image = page.render(scale=scale).to_pil().convert("RGB")
    print(f"page size {w:.1f}x{h:.1f} pt rotation {page.get_rotation()}")
else:
    image = Image.open(src).convert("RGB")
t_raster = time.perf_counter() - t
print(f"raster {image.size} in {t_raster*1000:.0f} ms rss {rss_mb():.0f}MB")

t = time.perf_counter()
processor = AutoImageProcessor.from_pretrained(model_dir)
model = AutoModelForObjectDetection.from_pretrained(model_dir).eval()
t_load = time.perf_counter() - t
print(f"load {t_load:.2f}s params {sum(p.numel() for p in model.parameters())/1e6:.1f}M rss {rss_mb():.0f}MB")

def postprocess(processor, outputs, threshold, size):
    """Boxes, labels and reading order without polygons, so without OpenCV."""
    order = processor._get_order_seqs(outputs.order_logits)
    c, d = torch.split(outputs.pred_boxes, 2, dim=-1)
    boxes = torch.cat([c - 0.5 * d, c + 0.5 * d], dim=-1)
    h, w = size
    boxes = boxes * torch.tensor([w, h, w, h], dtype=boxes.dtype)
    logits = outputs.logits
    n, k = logits.shape[1], logits.shape[2]
    scores, index = torch.topk(torch.sigmoid(logits).flatten(1), n, dim=-1)
    labels, index = index % k, index // k
    boxes = boxes.gather(1, index.unsqueeze(-1).repeat(1, 1, 4))
    order = order.gather(1, index)
    keep = scores[0] >= threshold
    o, idx = torch.sort(order[0][keep])
    return [{"scores": scores[0][keep][idx], "labels": labels[0][keep][idx], "boxes": boxes[0][keep][idx], "order_seq": o}]

times = []
for i in range(4):
    t = time.perf_counter()
    with torch.inference_mode():
        inputs = processor(images=image, return_tensors="pt")
        outputs = model(**inputs)
        results = postprocess(processor, outputs, 0.3, image.size[::-1])
    times.append(time.perf_counter() - t)
print("inference s (first, then warm):", [round(x, 3) for x in times], f"peak rss {rss_mb():.0f}MB")
r = results[0]
print("detections", len(r["scores"]), "keys", list(r.keys()))
for idx, (s, l, b) in enumerate(zip(r["scores"], r["labels"], r["boxes"])):
    print(f"  {idx+1:2d} {model.config.id2label[l.item()]:18s} {s.item():.2f} {[round(v) for v in b.tolist()]}")
```

`onnx_probe.py`:

```python
import sys, time, resource
import numpy as np, onnxruntime as ort
from PIL import Image
rss = lambda: resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6
path, img_path = sys.argv[1], sys.argv[2]
t = time.perf_counter()
s = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
print("ort", ort.__version__, "load", round(time.perf_counter() - t, 2), "s rss", round(rss()))
for i in s.get_inputs(): print("in ", i.name, i.shape, i.type)
for o in s.get_outputs(): print("out", o.name, o.shape, o.type)
img = Image.open(img_path).convert("RGB"); w, h = img.size
x = np.asarray(img.resize((800, 800), Image.BICUBIC), dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
feeds = {}
for i in s.get_inputs():
    if i.name == "image": feeds[i.name] = x
    elif i.name == "scale_factor": feeds[i.name] = np.array([[800 / h, 800 / w]], dtype=np.float32)
    elif i.name == "im_shape": feeds[i.name] = np.array([[800, 800]], dtype=np.float32)
times = []
for _ in range(4):
    t = time.perf_counter(); out = s.run(None, feeds); times.append(round(time.perf_counter() - t, 3))
print("inference s", times, "peak rss", round(rss()))
for o, v in zip(s.get_outputs(), out): print(o.name, v.shape, v.dtype)
boxes = out[0]
keep = boxes[boxes[:, 1] >= 0.3] if boxes.ndim == 2 else boxes
print("rows >= 0.3:", len(keep)); print(np.round(keep[:15], 2))
```

`onnx_vs_torch.py`, which imports the post-processing of `measure_layout_pp.py`:

```python
"""Same page through both runtimes: compare labels, boxes and order."""
import sys, time, resource
import numpy as np, onnxruntime as ort, pypdfium2 as pdfium, torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModelForObjectDetection
sys.path.insert(0, sys.argv[4]); from measure_layout_pp import postprocess  # noqa
LABELS = ["abstract","algorithm","aside_text","chart","content","display_formula","doc_title","figure_title","footer","footer_image","footnote","formula_number","header","header_image","image","inline_formula","number","paragraph_title","reference","reference_content","seal","table","text","vertical_text","vision_footnote"]
src, onnx_path, tdir = sys.argv[1], sys.argv[2], sys.argv[3]
if src.endswith(".pdf"):
    img = pdfium.PdfDocument(src)[int(sys.argv[5]) if len(sys.argv) > 5 else 0].render(scale=200/72).to_pil().convert("RGB")
else:
    img = Image.open(src).convert("RGB")
w, h = img.size
s = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
x = np.asarray(img.resize((800, 800), Image.BICUBIC), dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
out = s.run(None, {"image": x, "im_shape": np.array([[800, 800]], np.float32), "scale_factor": np.array([[800/h, 800/w]], np.float32)})[0]
o = out[out[:, 1] >= 0.3]; o = o[np.argsort(o[:, 6])]
onnx_rows = [(LABELS[int(r[0])], round(float(r[1]), 2), [round(float(v)) for v in r[2:6]]) for r in o]
p = AutoImageProcessor.from_pretrained(tdir); m = AutoModelForObjectDetection.from_pretrained(tdir).eval()
with torch.inference_mode():
    r = postprocess(p, m(**p(images=img, return_tensors="pt")), 0.3, (h, w))[0]
torch_rows = [(LABELS[int(l)], round(float(sc), 2), [round(float(v)) for v in b]) for sc, l, b in zip(r["scores"], r["labels"], r["boxes"])]
print("image", img.size, "onnx", len(onnx_rows), "torch", len(torch_rows))
for i in range(max(len(onnx_rows), len(torch_rows))):
    a = onnx_rows[i] if i < len(onnx_rows) else None; b = torch_rows[i] if i < len(torch_rows) else None
    d = max(abs(u - v) for u, v in zip(a[2], b[2])) if a and b else None
    print(f"{i+1:2d} onnx {a}  | torch {b[0] if b else None} {b[1] if b else ''}  label_same={a and b and a[0]==b[0]} max_box_diff_px={d}")
```

`measure_layout_pp.py`:

```python
import torch
def postprocess(processor, outputs, threshold, size):
    """Boxes, labels and reading order without polygons, so without OpenCV."""
    order = processor._get_order_seqs(outputs.order_logits)
    c, d = torch.split(outputs.pred_boxes, 2, dim=-1)
    boxes = torch.cat([c - 0.5 * d, c + 0.5 * d], dim=-1)
    h, w = size
    boxes = boxes * torch.tensor([w, h, w, h], dtype=boxes.dtype)
    logits = outputs.logits
    n, k = logits.shape[1], logits.shape[2]
    scores, index = torch.topk(torch.sigmoid(logits).flatten(1), n, dim=-1)
    labels, index = index % k, index // k
    boxes = boxes.gather(1, index.unsqueeze(-1).repeat(1, 1, 4))
    order = order.gather(1, index)
    keep = scores[0] >= threshold
    o, idx = torch.sort(order[0][keep])
    return [{"scores": scores[0][keep][idx], "labels": labels[0][keep][idx], "boxes": boxes[0][keep][idx], "order_seq": o}]
```

`mem_split.py`:

```python
import sys, resource, torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModelForObjectDetection
rss = lambda: resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6
m = sys.argv[2]
img = Image.open(sys.argv[1]).convert("RGB")
p = AutoImageProcessor.from_pretrained(m); model = AutoModelForObjectDetection.from_pretrained(m).eval()
print("loaded", round(rss()))
with torch.inference_mode():
    x = p(images=img, return_tensors="pt"); print("preprocessed", {k: tuple(v.shape) for k, v in x.items()}, round(rss()))
    o = model(**x); print("forward", round(rss()), {k: tuple(getattr(o, k).shape) for k in ("logits", "pred_boxes", "order_logits", "out_masks")})
```

</details>

<details>
<summary>The three <code>pyproject.toml</code> files</summary>

`probe/` (macOS):

```toml
[project]
name = "layout-probe"
version = "0"
requires-python = "==3.12.*"
dependencies = ["torch==2.16.0", "transformers==5.27.1", "pypdfium2==5.16.0", "pillow==13.0.0", "psutil", "pypdf==7.4.2", "torchvision", "onnxruntime==1.32.0"]
```

`linuxprobe/`:

```toml
[project]
name = "layout-probe-linux"
version = "0"
requires-python = "==3.12.*"
dependencies = ["torch==2.16.0", "torchvision", "transformers==5.27.1", "pypdfium2==5.16.0", "pillow==13.0.0"]

[tool.uv.sources]
torch = [{ index = "pytorch-cpu" }]
torchvision = [{ index = "pytorch-cpu" }]

[[tool.uv.index]]
name = "pytorch-cpu"
url = "https://download.pytorch.org/whl/cpu"
explicit = true
```

`linuxonnx/`:

```toml
[project]
name = "onnx-probe-linux"
version = "0"
requires-python = "==3.12.*"
dependencies = ["onnxruntime==1.32.0", "pypdfium2==5.16.0", "pillow==13.0.0", "numpy"]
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
- `slm_ocr.pipeline` with what the other tasks build on, written first so they can proceed side by side:
  - the types: a document's pages (number, size and unit as displayed, the source kind); a rendered page image; a region (layout label, box in the page image's pixels, score, position in the page's reading order), or the whole page, which has no label; a recognition kind (`text`, `table`, `formula`, and `page` for a whole page read by a **single-stage** recogniser); a recognition, which is either the text, with its `text_format` when it has one, or a failure with a message that says whether the token limit cut the answer off, and in both cases the number of attempts; and the `Pipeline`'s configuration as pydantic models with unknown fields forbidden (P2);
  - the layout-detection interface (a page image in, regions out) and the **recogniser** interface (an image, a recognition kind and the element type to normalise for in, with a reference to the page and region that the engine never sees, so a stand-in can key on it; a recognition out). Changed in 3.6 to two steps, `prepare(image)`, which gives the resized and encoded payload, and `recognise(payload, …)`, which sends it, so that what waits to be sent is not raw pixels and C29 holds in both shapes;
  - `layout`: the label table below;
  - in `core/tests/pipeline_support.py`, a stand-in layout detector that returns regions read from a JSON file, and a scripted recogniser that answers from a table keyed by page and region and can fail a chosen region (C26).
- `documents`: open a document from bytes with the checks of C20 (R7), raising a typed error per contract code; list its pages; rasterise one page at a time as C19 sets out. pypdfium2 objects are closed deterministically, so none outlives the call that opened it.
- `core/scripts/make_documents.py` and the fixtures it writes under `core/tests/documents/`, all made by the project: a PDF with a page rotated 90°, a PDF with pages of two sizes, a PDF of 16 pages with text on every page, a PDF holding only a picture (a scanned page), a JPEG with EXIF orientation 6, a PNG with transparency, a CMYK JPEG, a 16-bit PNG, a palette PNG, and a text page with a title, two columns, a table and a displayed formula for the layout model to find (3.3, 3.7).
- New dependencies of `core/`: Pillow (MIT-CMU) and pypdfium2 (Apache-2.0 or BSD-3-Clause; PDFium BSD-3-Clause), with the licence check recorded in the pull request. pypdfium2 has no type information, so it is reached through this module only, with a stub under `typings/` for the calls used.

Proposed label table, to be settled in the pull request (kind `—` means the element is not sent to the recogniser; none is in this proposal):

| Label | Element type | Kind | | Label | Element type | Kind |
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
- For every fixture in `contracts/examples/documents/`, opening it gives the contract's verdict: accepted, `unsupported_document_type`, or `unreadable_document`, with the same expectations the contract suite has. A document of 10 MiB is accepted and one byte more is `document_too_large`. A PDF over the page limit is `too_many_pages`, and the limit is configurable.
- An image of more than 89,478,485 pixels is `unreadable_document` with a message naming its size, and neither Pillow's warning nor its `DecompressionBombError` escapes; a test covers one image just over that limit and one over twice it.
- The rotated page's size is reported as displayed (width and height swapped) and its image is rendered upright; the EXIF JPEG is reported and rendered at its displayed orientation; the transparent PNG's transparent pixels are white.
- Converted images are right in content, not only in mode: the 16-bit PNG's known greys come out scaled to 8 bits (30,000 of 65,535 is 117, give or take 1) and not clipped to white; the palette PNG's pixels have exactly their palette colours; the CMYK JPEG's colour patches are within 8 levels of the expected RGB; and every fixture renders as 8-bit RGB.
- A page rendered at 200 DPI has the size the DPI implies; a PDF page and an image whose long side would exceed the cap are both scaled so that the long side is exactly the cap, and the image's page size stays its own; the DPI and the cap are configurable; a test covers each.
- A test asserts that the label table holds the 25 labels, that every element type in it is in `result.v1`, and that every kind in it is a recognition kind. The stand-ins satisfy the two interfaces under pyright, and a scripted failure comes back as a failure.
- Opening and rendering a document creates no file: a test points `tempfile` at an empty directory and checks it is still empty afterwards, and the test run shows no warning about PDFium objects left open (pytest treats warnings as errors).
- `just check` passes, with pyright strict and no ignores in `slm_ocr.pipeline`.

## 3.2 Page triage

**Do**
- `triage`: a page-triage interface that takes a page and returns a decision (recognise, or, from milestone 11, read the page directly) with the signals of C21, and its first implementation, which always decides to recognise.
- Move the status of row V4 of `docs/deviations.md` to in place for the step, with the digital-page path planned for milestone 11.

**Accept when**
- The text fixture PDF's pages report a non-zero character count and a low image coverage; the picture-only PDF's page reports zero characters and an image coverage near 1; an image document's page reports that it came from an image; and every page is decided as recognise.
- Computing the signals for every page of the 16-page text PDF of 3.1 takes under 100 ms on the CI runner, measured in the test and printed.
- A test with a stand-in triage that decides "read directly" for a page shows the interface carries that decision, so milestone 11 adds an implementation and changes no signature.
- Row V4 has its new status, and every relative link in the changed documents resolves.

## 3.3 Layout detection on CPU

**Do**
- `layout`: the post-processing of C22 on what a detector returns, in this order, with every threshold configurable:
  1. drop rows under the score threshold (0.3, as the reference, with optional per-label thresholds);
  2. clamp boxes to the page and drop degenerate ones;
  3. duplicates: of two boxes whose intersection over union is 0.6 or more under one label, or 0.98 or more under two labels, keep the higher score (the thresholds of the reference's SDK);
  4. a `reference` box with at least 80 % of a `reference_content` box inside it is dropped and the content boxes are kept, so the list is not read twice; a `reference` box that holds none is kept, so its text is not lost;
  5. an `image` box over 82 % of a landscape page, or 93 % of a portrait one, is dropped when the page has other regions, so that it does not swallow them (the SDK's limits);
  6. containment: of two boxes with at least 80 % of the smaller one's area inside the larger, the smaller is dropped, unless it is an `image`, `chart` or `seal`. This covers inline formulas: an `inline_formula` box at least 80 % inside a region of any other label is dropped, because that region's recognition reads it, and any other inline formula is kept.
- `layout_onnx`: the PP-DocLayoutV3 adapter on ONNX Runtime (C17). Pre-processing to 800 × 800, scaled to [0, 1], with Pillow and NumPy; output rows read by their 25 label names from `inference.yml`; regions in the order the model predicts. One ONNX Runtime session per `Pipeline`, shared across threads; the thread count is configurable.
- `models` and `slm-ocr models fetch` (with `just fetch-models`): download `inference.onnx` and `inference.yml` from `PaddlePaddle/PP-DocLayoutV3_onnx` at revision `46bbdf188bb0a772c08aed74882ce7e51a8f1ea6`, check their SHA-256, and write them atomically under `SLM_OCR_MODELS_DIR`, default `~/.cache/slm-ocr/models` (C18). This task adds the package's `slm-ocr` console script, in `cli`; 3.7 adds `parse` to it.
- In CI's Python job: restore and, on `main`, save the models directory keyed on the checksums; run `just fetch-models` on a miss; set `SLM_OCR_REQUIRE_LAYOUT_MODEL=1`. Tests that need the real weights carry a `layout_model` marker and are skipped with a message when the weights are absent, unless that variable is set, as the simulator tests are.
- An ADR, "Layout detection runs on ONNX Runtime, not PyTorch" (C17), with the layout check's evidence, the OpenCV finding and the parity result. Move rows V19 (layout runtime) and V20 (labels kept as typed elements) of `docs/deviations.md` to in place, and record in `NOTICE` the model, its revision and its licence statement, and anything adapted from the GLM-OCR SDK's layout post-processing (Apache-2.0).
- New dependencies of `core/`: ONNX Runtime (MIT) and NumPy (BSD-3-Clause), with ONNX Runtime's own dependencies, protobuf (BSD-3-Clause), flatbuffers (Apache-2.0) and packaging (Apache-2.0 or BSD-2-Clause). NumPy's Linux wheels carry `libgfortran` under GPL-3.0 with the GCC Runtime Library Exception, which [ADR 0005](../docs/adr/0005-licence-and-terms-constraints.md) allows (amendment of 2026-12-23). ONNX Runtime has no type information, so it is reached through `layout_onnx` only, with a stub under `typings/`.

**Accept when**
- Unit tests of pre- and post-processing run on synthetic output rows, without the weights: the score thresholds; clamping and degenerate boxes; two boxes of one label above the duplicate threshold leave one and below it leave both; two labels on one area keep the higher score; a `reference` holding `reference_content` boxes is dropped and they are kept, and a `reference` alone is kept; a box 80 % or more inside a larger one is dropped and one less inside is kept, an image inside text is kept, and two nearly equal boxes leave exactly one; an inline formula inside a text region and one inside a table are dropped, and one outside every region is kept; a page-sized image is dropped only when there are other regions; and reading order is kept.
- The labels of the downloaded `inference.yml` are exactly the 25 of 3.1's table (`layout_model` marker).
- With the real weights (`layout_model` marker, run in CI, not skipped), the text fixture page of 3.1 yields regions that include a `doc_title`, a `table` and a `text`, every box inside the page, and the test prints the wall time of one page on the runner. (The fixture exists to exercise these labels; if the model does not find them, the fixture changes, not the test.)
- The parity of the layout check is reproduced with the committed adapter before the ADR records it: on the check's three pages, the adapter's regions before post-processing and those of the PyTorch path (the check's scripts, run outside the repository's environment) have the same labels in the same order, apart from the header near tie, with boxes within 6 px, the largest difference the check found. The pull request shows both outputs.
- The fetch command refuses a file whose SHA-256 does not match and leaves no file at the final path; with the weights absent, building a `Pipeline` raises an error that names the fetch command; loading the weights makes no network connection (a test blocks sockets).
- The ADR and the `NOTICE` entry are in the pull request, rows V19 and V20 are in place, and the CI run shows the layout-model tests executed.

## 3.4 Cropping and recognition

**Do**
- `recognition`: cropping a region from its page image with a configurable margin, resizing it to the profile's geometry, and encoding it, behind the recogniser interface of 3.1.
- An engine-backed recogniser on the engine client of 2.4: it takes its prompt, sampling fields, image encoding and token limit from a recogniser profile (C23), and normalises the answer by element type (C28). A response marked cut off, or an engine error, comes back as a failure with a message, never as text (C25).
- A change to the engine client: `Completion` and every `EngineError` say how many times the request was sent, as only `EngineUnavailableError` does today, so that a recognition carries its attempts and the report can count retries.
- Profiles for GLM-OCR and Qwen 3.5 4B as TOML in the package, each with the model card it was written from. Each has a prompt for the `page` kind (a whole page, `other` with `text_format` `markdown`), for 3.6.
- Add "recogniser profile" to `GLOSSARY.md`; move row V21 of `docs/deviations.md` to in place.

**Accept when**
- A crop of a known box from a fixture page has the expected size before and after resizing for each profile (multiples of 28 for GLM-OCR, 32 for Qwen 3.5 4B, within the minimum and maximum pixels), and a box at the page edge is cropped inside the page.
- Through `httpx.MockTransport`, the request for each recognition kind, `page` among them, carries that kind's prompt, the profile's sampling fields and token limit and the crop as a data URL of the profile's encoding, and nothing tuned for the other profile.
- A profile with an unknown key, or a configuration naming a profile that does not exist, is refused when loaded, with a message naming the key (P2). A test changes each key of a profile and sees the request, the crop or the normalised text change, and fails on a key it has no case for.
- Normalisation has a table-driven test per rule of C28: fences, each kind of formula delimiter, heading markers, list bullets, emphasis, table format detection, and table HTML with a `script` element, an event attribute and a link reduced to the allow-list. The table has the cases that must come through unchanged: a `code` element holding `# comment`, `- item`, `*ptr` and `__init__`; "3. Methods", "1. Smith, J." and a footnote's leading `*`; `x**2 + y**2` and `**kwargs`; and markers inside math spans, `$a_i * b$`, `$x_i$` and `\(a**b**\)`.
- Engine timeouts, unavailability, rejection, a malformed response and a cut-off response each come back as a failure whose message names the cause, and an exception that is not an engine error propagates.
- A request answered 503 twice and then 200 reports three attempts, and each kind of engine error reports how many attempts it made.
- Row V21 is in place and the glossary entry is in the pull request.

## 3.5 Assembly into elements and Markdown

**Do**
- `assembly`: turn each page's regions and recognitions into `result.v1` elements: IDs, reading order across the whole document (the page's order within pages in page order), bounding boxes as fractions of the page image, clamped and with `x0 < x1`, `y0 < y1`, element type and `layout_label` from the label table of 3.1, `text_format` from the recognition, and failed elements with their message and no text. A single-stage page becomes one `other` element with the whole page as its box (C4).
- `markdown`: C27, for the document and for one page, with its escaping.
- Golden-file tests (C26): each case is a document from 3.1's fixtures or the contract's, the stand-in layout's regions and the scripted recogniser's texts, with the expected result JSON and Markdown under `core/tests/golden/<case>/`. A `--update-golden` pytest option rewrites them, so a change shows up as a diff in review. Cases: two columns, a table in HTML and one in Markdown, a formula given with delimiters, a failed region, page furniture with `aside_text` and a `vision_footnote`, recognised text holding raw HTML and links, a figure with and without text, the rotated page, the EXIF JPEG, two pages, a blank page, and a single-stage document.

**Accept when**
- Every golden result validates against `contracts/result.v1.schema.json` and parses into the Python types with the semantic check, and every golden Markdown file matches what the code renders.
- The failed-region case has an element with status `failed`, an error message and no text, and its comment in the Markdown; no case has a failed element rendered as empty text.
- Regions labelled `header`, `header_image`, `footer`, `footer_image`, `number`, `footnote` and `aside_text` are elements and are not in the Markdown, and a `vision_footnote` is in both; reading-order positions are unique across pages; the rotated page's boxes are fractions of the page as displayed.
- With recognised text holding a `<script>` element, an unclosed `<!--`, a link and an image with a `javascript:` destination, a link reference definition, a bracket already escaped, and code with a run of backticks, parsing the document's `markdown` with a CommonMark parser (markdown-it-py, MIT, a test dependency) finds no link, no image and no HTML but the allow-listed table tags and the failed-element comments; the comment of a failed element that follows the `<!--` is still there; and `$a<b$` is still one math span.
- Without `--update-golden` the tests never write a file.

## 3.6 The pipeline: both shapes, concurrency and failure

**Do**
- `Pipeline` and `parse` (C16): open and check the document, then for each page triage, layout detection (**two-stage**) or the whole page with the `page` kind (**single-stage**), cropping, recognition, and assembly. The shape is configuration, and both go through the same recogniser interface.
- Pages streamed as C29 sets out, with layout detection in a worker thread. Recognition through one semaphore of the configured size, shared by every parse of the `Pipeline` (C24). Requests run in a task group, so cancelling a parse cancels its requests and leaves no task behind.
- The outcome and failure rules of C25, and a parse report: the configuration and versions used (package, profile, layout model revision), per-stage durations, pages, regions, recognition requests, retries, failures, and the triage signals (C21). No document text in the report or in logs.
- The engine client is the only thing that sends a request, to the configured base URL only; no environment variable changes where documents go (S3).
- Move the status of row V5 of `docs/deviations.md` to in place: the pipeline produces the schema's output.

**Accept when**
- With the stand-in layout and the scripted recogniser, the golden cases of 3.5 come out of `parse` from the document's bytes, each in the shape it was written for.
- With a scripted recogniser that records requests in flight and 600 regions: the peak equals the configured limit for 1, 32 and 512, never exceeds it, and two parses run at once on one `Pipeline` share the limit (P1).
- With a look-ahead of 2 pages, a limit of 8 and the recogniser blocked, a parse of a 50-page document with three regions a page rasterises no more than 5 pages, so it holds no more than 15 crops, and never more than 2 page images; unblocked, it finishes all 50 and still never holds more than 2 page images.
- A scripted failure of one region gives a `partial` outcome with that element failed and every other succeeded; a failure of every region gives the outcome `failed`, `processing_failed` and no result (question 4); an exception raised by a buggy stand-in propagates out of `parse` instead of becoming a failed element (R8).
- Cancelling a parse while requests are blocked leaves no running task, checked by the test.
- A parse creates no file anywhere (`tempfile` pointed at an empty directory and the working directory compared before and after) (R9).
- A document holding a known marker string, in its text layer and in what the engine returns, is parsed in a run that succeeds, one where a region fails on an engine error whose body quotes the marker, and one where every region fails: the marker is in no report and in no log record of any level.
- A test changes each field of the configuration and sees the requests, the images, the result or the report change, or the value refused, and fails on a field it has no case for (P2).
- With `ZHIPU_API_KEY`, `GLMOCR_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `HTTP_PROXY` and `HTTPS_PROXY` set, every request a parse makes goes to the configured base URL, through `httpx.MockTransport`, and the package imports neither `openai` nor `glmocr` (S3).
- Row V5 has its new status.

## 3.7 The `parse` command, end to end against the simulator

**Do**
- `slm-ocr parse <file>`, added to the console script of 3.3, as C30 sets out, with options for the engine URL and model, the profile, the shape, the concurrency limit, the DPI and long-side cap, the page limit, the models directory, engine headers and the token limit (`--max-tokens`, which overrides the profile's); `--wait-ready <seconds>` calls the engine client's readiness check first, for a **cold start** (milestone 4).
- End-to-end tests in CI's Python job, where the simulator and the cached layout weights are present: the command run as a subprocess on the text fixture and on a PNG, against the simulator. The simulator echoes the image it was sent, which at a normal token limit is cut off for a block-sized crop (a 1,096 × 939 px crop took 9,318 tokens and a 1,700 × 2,200 px page 10,812, both over the reference's 8,192), so the tests pass `--max-tokens 1000000`, well under the simulator's context window of 4,000,000 (`max-model-len`).
- `docs/pipeline.md`: the steps, the configuration, the profiles, fetching the layout model, running `parse`, what the outcome and exit codes mean, what the Markdown is and is not safe against (C27), and what the simulator can and cannot show. Add `just fetch-models` and `slm-ocr parse` to `CONTRIBUTING.md`.
- Move the status of row V3 of `docs/deviations.md` to in place for the pipeline, with the comparison against the GLM-OCR SDK **baseline** planned for milestone 5.

**Accept when**
- Against the simulator, `slm-ocr parse` exits 0 and its standard output validates against `result.v1` and the semantic check, for both fixtures, in both shapes, so no response was cut off and no request was over the simulator's 16 MB body limit. This is the milestone's first exit evidence; the pull request links the CI run.
- Each element's text, as echoed by the simulator, contains the data URL of an image whose size matches that element's bounding box after the profile's resizing, and no two elements carry the same image, so every region's answer reached its own element.
- With `X-Return-Error: 503` sent as an engine header, so that every request fails, the command exits 1, writes `processing_failed` to standard error and nothing to standard output.
- With a stand-in engine in the test that forwards to the simulator but answers one request with status 400, the command exits 3, and its output has exactly one element with status `failed`, with a message and no text, and every other succeeded: the second exit evidence.
- A document over 10 MiB, a text file named `.pdf` and the user-password PDF each exit 1 with the contract's code in the error on standard error and nothing on standard output.
- A missing file argument, an unknown option and `--concurrency 0` each exit 2 with a usage message on standard error and nothing on standard output.
- `--output` writes the result to the file and nothing to standard output; `--markdown` writes a file equal to the result's `markdown`.
- `--wait-ready 5` with nothing listening at the engine URL exits 1 after the wait, saying the engine was not ready; against the simulator the parse goes ahead.
- Every option but those naming the input and output files can be set by its `SLM_OCR_*` variable, and a flag wins over it; a test sets each through its variable and sees its effect.
- With `SLM_OCR_ENGINE_HEADERS` holding `X-Return-Error: 503` and no header flag, the run fails as with the flag, so headers reach the engine from the environment.
- `--report` prints a report that parses as JSON and names the profile, the layout model revision and the per-stage durations.
- Row V3 has its new status, and every relative link in the changed documents resolves.

## 3.8 Close the milestone

**Do**
- Check every deviation this milestone introduced has its row, with its status current (D29, D34): V3, V4 and V5 moved; V19, V20 and V21 in place.
- Update the README's status and link `docs/pipeline.md`.
- Mark this file's tasks done, then set the version in `core/pyproject.toml` and `services/api/Cargo.toml` to `0.3.0` and update `uv.lock` and `Cargo.lock`, following `CONTRIBUTING.md`'s release steps. `contract-suite/` stays at `0.0.0`.

**Accept when**
- Milestone 3 has no open issues other than this one, which the pull request closes.
- `just release-notes` lists the milestone's changes.
- After the owner merges and tags, the `v0.3.0` release exists with generated notes.
