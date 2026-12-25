# Layout detection runs on ONNX Runtime, not PyTorch

Layout detection uses PP-DocLayoutV3, as the reference does, but runs the model's official ONNX export (`PaddlePaddle/PP-DocLayoutV3_onnx`) on ONNX Runtime's CPU provider instead of the safetensors weights on PyTorch and `transformers`. It gives the same detections for a small fraction of the install, and box decoding and reading order are inside the graph. This is choice C17 of the [milestone 3 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-03-pipeline.md).

## The evidence

The layout check of the milestone 3 breakdown ran both runtimes on an Apple M6 (macOS 27.2, Python 3.12.16) and in Docker (`linux/arm64`), with `torch` 2.16.0, `transformers` 5.27.1 and `onnxruntime` 1.32.0; its commands and scripts are in the breakdown.

| | PyTorch and `transformers` | ONNX Runtime and the ONNX export |
|---|---|---|
| Installed, Linux arm64 | 902 MB | 143 MB |
| Peak memory, macOS | 2.1 GB | 1.3 GB |

Installed is `du -sh` of the virtual environment in Docker, each with pypdfium2 and Pillow. Peak memory is the peak RSS of one process, from the check's `measure_layout.py` on page 1 of the paper (PyTorch) and `onnx_probe.py` on the model card's demo image (ONNX Runtime). The table has no time per page: the check's two timings did not measure the same work (PyTorch's included pre- and post-processing, at set thread counts; ONNX Runtime's was the session alone, at default threads, on a different image).

- **On x86_64, with the committed adapter.** Two runs on GitHub-hosted `ubuntu-24.04` runners (4 vCPUs, Python 3.12.3, `onnxruntime` 1.32.0), which were given different processors, timed one page of 1,653 × 2,339 px four times each, at ONNX Runtime's default threads, pre-processing included: 0.57–0.68 s on an AMD EPYC 9V45, with loading at 0.34 s ([run](https://github.com/daharalabs/slm-ocr-pipeline/actions/runs/51323780297)), and 1.08–1.16 s on an AMD EPYC 9V74, with loading at 0.41 s ([run](https://github.com/daharalabs/slm-ocr-pipeline/actions/runs/51324136605)). The command is `just check-python`; the test is `test_the_time_of_one_page`.
- **Parity, with the committed adapter.** On the check's three pages (pages 1 and 4 of arXiv 2606.23344v1 and the model card's demo image), rasterised by the pipeline and compared before post-processing (Apple M6; the scripts are in the description of [pull request #52](https://github.com/daharalabs/slm-ocr-pipeline/pull/52)), both runtimes found the same regions (11, 13 and 13 scoring 0.3 or more) with the same labels in the same order, except that one header area, scored both `header` and `header_image` near 0.5, came out with the two in the other order. Every box was within 2 px on the paper's pages, and within 6 px on the demo image, where one footnote box differed by that much.
- **OpenCV.** The `transformers` path needs OpenCV for `post_process_object_detection`. OpenCV's wheels bundle FFmpeg under the LGPL-2.1, which [ADR 0005](0005-licence-and-terms-constraints.md) excludes from what the project ships.

## Considered options

- **PyTorch and `transformers`, as the reference.** A documented model class, against several times the dependencies, more memory per worker, and OpenCV.
- **PaddlePaddle.** The model's native runtime, a second deep-learning framework to ship for one model.

## Consequences

- Resizing to 800 × 800, scaling to [0, 1] and reading the output rows (`[label, score, x0, y0, x1, y1, order]`) are ours, against a less documented export. Label names come from the export's `inference.yml`, which lists all 25; the safetensors `config.json` folds four pairs into one.
- Regions are boxes. Polygon outlines, which `transformers` computes with OpenCV, are not used.
- The order column is not unique over the model's 300 rows, because one guess can appear under several labels, so the adapter ranks the rows itself: by the model's order, then by score.
- **ONNX Runtime's official builds send telemetry to Microsoft over HTTPS by default** ([privacy notice](https://github.com/microsoft/onnxruntime/blob/v1.32.0/docs/Privacy.md)), starting when the package is imported, and keep a device identifier and a queue of events in the home directory. That would break the rule that a parse contacts no host but the engine (C18) and writes no file (R9), so the adapter sets `ORT_DISABLE_TELEMETRY=1` before it imports ONNX Runtime, and the tests fail if that import, or reading a page, leaves a file in the home directory. ONNX Runtime also sends nothing when it detects a CI system. Setting the variable has no effect once ONNX Runtime has started, so the adapter warns a process that imported it first without the variable, and every image of a target sets `ORT_DISABLE_TELEMETRY=1` in its environment: the Modal target's (milestone 6) and the worker's (milestone 8).
- ONNX Runtime has no type information, so it is reached through `layout_onnx` only, with a stub under `typings/`.
- The model's licence is stated only in its model card's metadata (`apache-2.0`), with a `LICENSE` link to a file the repository does not contain. [`NOTICE`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/NOTICE) records the model, the revision and that statement.
- ONNX Runtime (MIT) statically links, among others, Eigen (MPL-2.0, unmodified, allowed by ADR 0005's amendment), SQLite, curl, zlib and Mbed TLS (used under Apache-2.0).
