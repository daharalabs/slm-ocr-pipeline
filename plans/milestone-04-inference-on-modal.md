# Milestone 4: Inference on Modal — task breakdown

| | |
|---|---|
| Version | v1 — 2026-12-23 (agreed by the owner), revised in review: CPU and memory limits on every function raise the ceiling from $6.42 to $6.84, which the owner approved on 2026-12-24 |
| Goal | Real **recognisers** behind real **engines**, at zero cost when idle |
| Exit evidence | `slm-ocr parse <file>` returns real Markdown through an engine on Modal, for each of vLLM with GLM-OCR, vLLM with Qwen 3.5 4B and SGLang with GLM-OCR; a recorded **cold-start** timeline (container start, weights loaded, engine ready, first token) for each of the three; the milestone's release tagged, with the next minor version in the order milestones close (owner question 11) |
| Real GPU | Planned about $2.40, ceiling about $6.85 (arithmetic in "What it costs"); inside the milestone plan's $5–10, the $50 monthly budget (D16) and the Starter plan's $30 monthly credit. Every task that spends runs only after the owner approves it in that session. Task 4.9, optional, spends nothing: it runs the pipeline on an Apple-silicon Mac with a local engine and needs no GPU account. |

This milestone is track B of the two tracks the owner agreed on 2026-12-23 (track A: milestones 7 → 8 → 9 → 12, no GPU; track B: 4 → 5 → 6 → 10 → 11, on Modal). Tasks run in the order of the table. 4.1 comes first, because it adds the package the others build in and the budget guard every spending task goes through. After 4.1, tasks 4.2 and 4.4 may run side by side; 4.3 needs the manifest, the marker and the check that 4.2 makes, so it merges after 4.2; 4.4 does not even need 4.1. 4.5 is the first task to start a GPU and needs 4.2, 4.3 and 4.4. 4.6 and 4.7 each need 4.5 and may run side by side, each in its own approved session. 4.8 closes the milestone. 4.9 is optional, was added on 2026-12-24 at the owner's request, spends nothing and needs nothing in this milestone: it runs the pipeline end to end on an Apple-silicon Mac through a local engine, as a smoke test, never a measurement (C66). It does not block 4.8; if its issue is still open when 4.8 runs, 4.8 moves it to milestone 5. Each task is one GitHub issue and one pull request. Decision IDs (D16, …) refer to `plans/01-decisions.md`, defect IDs (S1, …) to `plans/00-reference-analysis.md`, section 5, row IDs (V2, …) to `docs/deviations.md`, and C16–C30 to the [milestone 3 breakdown](milestone-03-pipeline.md).

| Task | Issue | Spends | Status |
|---|---|---|---|
| 4.0 Write the milestone 4 task breakdown | #65 | No | In review |
| 4.1 The Modal package and the budget guard | #72 | No | Open |
| 4.2 Weights on a Modal Volume, pinned and checked | #74 | CPU only, about $0.06 (ceiling $0.12) | Open |
| 4.3 Engine definitions, GPU-free | #75 | No | Open |
| 4.4 The engine client behind Modal's proxy | #76 | No | Open |
| 4.5 vLLM serving GLM-OCR on Modal | #77 | GPU, about $0.80 (ceiling $2.24) | Open |
| 4.6 vLLM serving Qwen 3.5 4B on Modal | #78 | GPU, about $0.80 (ceiling $2.24) | Open |
| 4.7 SGLang serving GLM-OCR on Modal | #79 | GPU, about $0.80 (ceiling $2.24) | Open |
| 4.8 Close the milestone | #80 | No | Open |
| 4.9 Try the pipeline on a Mac with a local engine (optional) | #99 | No | Open |

GitHub issues are the live record of status; this table is a convenience and may lag.

## Owner actions before the spending tasks

Only the owner can do these (question 2 below). No task that spends starts until they are done.

- Before 4.2: set Modal's workspace budget to $50 and set a spend limit.
- Before 4.2: confirm that a payment method is on file.
- Before 4.5: create a proxy token and keep it outside the repository.

## Where each piece lives

- `targets/modal/` (`slm_ocr_modal`, `src` layout): a new member of the uv workspace, in Python (D11), holding everything that runs on or talks to Modal. Milestone 6 adds the **Modal target** to the same package. Modules: `budget` (the guard), `session` (the launcher every spending command goes through), `weights` (the manifest, the download and the checks), `engines` (one specification per engine and recogniser, turned into a command line), `apps` (the Modal app definitions, thin and built from the specifications), and `timeline` (the wrapper that runs inside the engine's container and the command that times a cold start). The directory is not named `modal/`, so nothing can be mistaken for the `modal` package.
- `modal` (the Modal client) is a dependency of `slm_ocr_modal` only. `slm-ocr` (`core/`) gains no dependency; it changes only in 4.4 (the engine client) and, if the real engines call for it, in the recogniser profiles.
- `targets/modal/tests/`: GPU-free tests, run by `just check-python` in CI. CI holds no Modal credentials, and no test contacts Modal: defining the apps is lazy, and a test builds every app with `MODAL_SERVER_URL` pointing at a closed port.
- `results/cold-start/`: one JSON file per recorded cold start, with the engine, recogniser, versions, image digest, GPU, timestamps and the command. Milestone 5 settles the format of result files and may move them.
- `docs/modal.md`: running the engines on Modal, the budget guard, the proxy credentials, costs, and the cold-start timelines.
- `justfile`: `just modal-spend` (prints this month's spend; spends nothing), `just modal-weights` (both recognisers; spends CPU), `just modal-engine <engine>` (serves an engine for one session) and `just modal-cold-start <engine>` (records a timeline). Every recipe that can spend goes through the launcher, so through the budget guard.
- `scripts/mac_engine.py` and `scripts/tests/test_mac_engine.py` (task 4.9): the pinned local engine and weights, their checks and the engine's command line, behind `just mac-engine <profile>`; the section "Try it on a Mac" in `docs/pipeline.md`. Nothing in `core/` changes for it.
- No change to `contracts/`, `contract-suite/` or the Rust code.

## Choices this breakdown assumes

The IDs start at C51, not at C31 where the numbering left off. Track A's milestone 7 breakdown is being written at the same time and starts at C31, so each track takes its own block: C31–C50 for track A's current milestone, C51–C70 for this one. A C number still means one thing across milestones; owner question 12 asks how later breakdowns take their blocks. The owner agreed C51–C62 on 2026-12-23, with every question below answered as recommended. None changes a settled decision; question 6 adds an amendment to ADR 0005, made in the pull request that adds this file. C63–C66 were added on 2026-12-24 for the optional task 4.9, after the owner decided to add it, and wait for the owner's agreement in the pull request that adds them, with owner questions 14 and 15. **ADR** marks a choice that is hard to reverse, surprising and a real trade-off, whose record goes in the named task's pull request.

| ID | Choice | Used by |
|---|---|---|
| C51 | Everything that runs on or talks to Modal lives in `targets/modal/` (`slm_ocr_modal`), a workspace member that depends on `slm-ocr` and on `modal`, pinned through `uv.lock` (latest 1.7.x at the time of 4.1; 1.7.1 on 2026-12-23). It is typed and linted like `core/`. Milestone 6's Modal target joins it. | all |
| C52 | In this milestone every run on Modal is an *ephemeral* app started by our launcher, never `modal deploy`: D17 allows deploys only on release tags, with the owner's approval, and nothing here needs one. The launcher checks the budget (C53), starts the app, prints the engine's URL, and stops the app after a session limit (default 30 minutes, at most 90, set per run) or on Ctrl-C, so no container outlives the session. `modal serve` and `modal run` are not used directly. | 4.1, 4.2, 4.5–4.7 |
| C53 | **ADR.** The budget guard fails closed. Before any launch it reads this month's metered cost (before credits, which is what Modal's own workspace budget and D16's $50 count) and refuses to start when that cost plus the session's ceiling would pass the budget less a reserve (default budget $50 and reserve $5, both settable). The ceiling is the per-second price of every resource at the *limits* the session's functions set (GPU, cores, memory), times `max_containers`, times the session limit; a function that sets no CPU or memory limit is refused (C54). Prices come from a table in the code with its source and date, compared with `Workspace.billing.rates()` where the plan allows. A ledger on the owner's machine, outside the repository so that every clone and worktree reads the same one, records each session's ceiling **before** its app starts, under a lock that every launcher takes, so a killed launcher still counts and two side by side cannot both take the last of the budget. Where the month's cost comes from is a setting fixed by 4.1's result, never a run-time fallback. With the *billing reader*, it is Modal's billing summary plus the ceilings of the ledger's sessions that are still running or ended less than 24 hours ago, which the billing data may not hold yet; a failed read refuses. With the *ledger reader* (if the plan does not offer the read, owner question 3), it is the ceilings of all this month's sessions plus the owner's figure for this month's spend outside them. A missing or unreadable ledger refuses with either reader, and so, with the ledger reader, does an outside-spend figure not given for the month: nothing is not zero. The guard enforces the month only; the ceiling of a task (two 60-minute sessions) is held by the owner's approval, as C52 allows sessions of up to 90 minutes in any number. Modal's workspace budget, set to $50 by the owner, is the hard stop behind it. | 4.1 and every spending task |
| C54 | One GPU type, `L4` (24 GB, Ada, bfloat16; $0.000206 a second), with no fallback list, so every measurement names its hardware. Preemptible, as Modal runs every GPU function, and no region pinned (pinning costs 1.15–1.75 times as much). Each engine container requests 4 CPU cores and 16 GiB of memory and is limited to 4 cores and 24 GiB (`cpu=(4, 4)`, `memory=(16384, 24576)`), revisited after 4.5's measurements. Every function on Modal sets both limits: without them a container may use, and is billed for, 16 cores above its request and any amount of memory, and no ceiling would hold. The reference serves on one A100 80GB, so this is a deviation (owner question 7). | 4.3, 4.5–4.7 |
| C55 | Scale to zero: `min_containers` is never set, `buffer_containers` is 0, `max_containers` is 1 in this milestone (milestones 5 and 10 raise it), and `scaledown_window` is Modal's default 60 s, which the launcher lets a debugging session raise to at most 300 s. A test asserts each of these for every engine app. | 4.3 |
| C56 | An engine is served with `@modal.web_server(8000, startup_timeout=…, requires_proxy_auth=True)` and `@modal.concurrent(max_inputs=64)`, not with the newer `@app.server`. A request to a web function with no live container waits while one starts (with a 303 redirect after 150 s); a Modal Server answers 503 instead, and whether that request still wakes a container is not documented. Requests without `Modal-Key` and `Modal-Secret` are refused with 401 by Modal's proxy (D22). Milestone 6 may revisit this. | 4.3, 4.5 |
| C57 | Weights (S1): a CPU-only function downloads each recogniser's files at a pinned commit from `https://huggingface.co/<repo>/resolve/<commit>/<file>`, with TLS verification, into the Volume `slm-ocr-weights` (Volumes v2) under `/<repo>/<commit>/`. Every file is checked against a SHA-256 and size kept in the code, written under a temporary name and renamed only after the check, and a marker naming the manifest's own hash is written last. A file already present is hashed again, never trusted. Engines mount the Volume read-only, check the marker (not every file, which would cost GPU-seconds at each cold start), and run with `HF_HUB_OFFLINE=1` and without `--trust-remote-code`. Both repositories are public and ungated, so no Hugging Face token is needed. | 4.2, 4.3 |
| C58 | Images (S6): each engine image is the engine's official image pinned by digest (`vllm/vllm-openai:<version>@sha256:…`, `lmsysorg/sglang:<version>@sha256:…`) through `Image.from_registry`, with nothing installed on top unless a task shows the need, and then only as ADR 0005's amendment for engine images allows: a package that meets the licence rule itself and leaves every package in the image as it is. Every image the project defines sets `VLLM_NO_USAGE_STATS=1`, `DO_NOT_TRACK=1`, `HF_HUB_OFFLINE=1` (not on the download function's image), `HF_HUB_DISABLE_TELEMETRY=1` and `ORT_DISABLE_TELEMETRY=1`, the last for consistency with ADR 0007 although no engine imports ONNX Runtime. The download function's image is not an engine image: it is Modal's own Debian slim image (`Image.debian_slim`, with the Python version set), which Modal builds and which is not named by digest; every file it writes is checked against the manifest in the code. The engine versions are the current releases when 4.3 starts, if they serve both recognisers. On 2026-12-23 those are vLLM 0.35.0 (released 2026-12-08; image `vllm/vllm-openai:v0.35.0`, index digest `sha256:626d4b152473e627bf5e90e91e4e37a654e9e3701c27926e89acec55a6cc3c56`, CUDA 13.2, Python 3.14, about 10 GB compressed) and SGLang 1.0.1 (released 2026-12-22; image `lmsysorg/sglang:v1.0.1`, index digest `sha256:a5e89fd879e37fe08dedf8f764c3a9af54a018350b5e316b73f4dea3942f1850`, CUDA 13.4, Python 3.12, about 17.7 GB compressed). Modal's driver supports CUDA 13.5. SGLang 1.0.1 is a day old and does not list the L4 among the hardware its GLM-OCR page was checked on, so 4.7 falls back to 1.0.0 if it fails. The code that runs inside an engine's container (the wrapper of C60) uses the standard library and `modal` only, because it runs on the image's own Python, not the project's 3.12. | 4.3 |
| C59 | Engine settings, per engine and recogniser (P5, P3): the context length is at least the largest image a page can become at the 3,500 px cap (C19) after the profile's geometry, plus a prompt allowance of 256 tokens, plus the profile's `max_tokens` (8,192), rounded up to a multiple of 4,096. That gives 6,144 + 256 + 8,192 = 14,592, so 16,384, for GLM-OCR, and 11,881 + 256 + 8,192 = 20,329, so 20,480, for Qwen 3.5 4B (arithmetic in "The context-length check"). A GPU-free test recomputes the bound from the shipped profiles and fails when an engine's value is under it. The engine gets the weights as a local path, with `--served-model-name` set to the repository name, so it never looks anything up on the Hub. One image and no video per prompt; prefix caching and the multimodal processor cache off, because every crop is unique; speculative decoding and multi-token prediction off, although GLM-OCR's own recommended commands and SGLang's GLM-OCR page turn them on; `--gpu-memory-utilization` set to 0.90, as the reference does, rather than left to vLLM 0.35.0's default of 1.0 or 0.92, which depends on the driver; batching (`--max-num-batched-tokens`, `--max-num-seqs`) at the engine's defaults, with the reference's values reproduced as the "before" in milestone 11 (D2, owner question 8); Qwen's thinking off at the server as well as in each request. Of the reference's other vLLM flags, `--reasoning-parser qwen3` is not passed (owner question 10); `--load-format instanttensor` is not passed, so vLLM's default loader reads the safetensors; `--mm-encoder-tp-mode data` is not passed, as one GPU has no tensor parallelism to split the encoder over; and `--enable-chunked-prefill` is not passed, because vLLM 0.35.0 turns chunked prefill on by default for the models that support it. Sizing matters more than it looks: when the prompt plus `max_tokens` passes the context length, vLLM 0.35.0 quietly lowers `max_tokens` to what is left and reports a cut-off, while SGLang 1.0.1 refuses the request. | 4.3, 4.5–4.7 |
| C60 | A cold-start timeline has these points, each a UTC timestamp: request sent with no container running (client), container started (first line of the wrapper), engine process started, weights loaded (from the engine's log), engine ready (`/health` answers 200 inside the container), first token received (client, from a streamed request), last token received (client). The wrapper starts the engine as a child process, records its points and hands them to the timing command through a `modal.Dict`; the timing command adds its own and writes one JSON file. Each engine is recorded three times from zero: once with an empty compile cache, then twice with it. The cold starts are recorded before any parse, after the engine's compile cache is cleared, and each file says whether the cache was empty or filled. The three values are published, not a single number. Client and container clocks are both NTP-synchronised; the gap that leaves is stated. vLLM's `torch.compile` artifacts go in a Volume, `slm-ocr-engine-cache`, one directory per engine, as Modal's own vLLM example does. Memory and GPU snapshots are left out: Modal makes them only for deployed apps, GPU snapshots are alpha, and they are a milestone 11 experiment. | 4.3, 4.5–4.7 |
| C61 | The engine client follows Modal's 303 redirect for a request still running after 150 s with a `GET` of its `Location`, query included: the query names the running call, and sending the `POST` again would start a second generation. It follows only to the same scheme, host and port, so no header leaves the engine's origin, and at most 20 times for one request (about 50 minutes, Modal's own figure); a retry after a redirect repeats the `GET`. Its default read timeout rises from 120 s to 180 s, so that Modal's redirect arrives before the client gives up. The overall timeout of a call stays 300 s by default, which ends a call at its second redirect, so it becomes configurable: `slm-ocr parse` gains `--read-timeout` and `--overall-timeout`. Proxy credentials keep travelling as engine headers (C30). | 4.4 |
| C62 | The Markdown that shows real recognition is the output of the project's own fixture documents (`core/tests/documents/`, licence ours), committed under `results/smoke/` with the command and versions. A longer public paper, arXiv:1706.03762v7 ("Attention Is All You Need", all 15 pages), is parsed in the session for the cut-off rate and timings, and its output is not committed. | 4.5–4.7 |
| C63 | The local engine is llama.cpp's `llama-server`, from the official macOS arm64 build of a pinned release (`llama-b<N>-bin-macos-arm64.tar.gz` on [the release page](https://github.com/ggml-org/llama.cpp/releases)), checked against the SHA-256 GitHub publishes for that asset and unpacked under `~/.cache/slm-ocr/mac-engine/`. Nothing is installed system-wide, and Homebrew is not used, because a formula cannot be held at a version. The task takes the newest build when it starts, if it serves both recognisers; on 2026-12-24 that is b13681 (llama.cpp 1.2.0's libraries; 17,906,490 bytes, SHA-256 `7394369cf68fb72757fe7308c6a0546b1f764e6f152010f68e0888e8ee02f1fd`). The build is under the MIT licence (one `LICENSE`, "The ggml authors") and links only macOS's own libraries and frameworks, so ADR 0005 needs no amendment. llama.cpp supports both recognisers, with images through a separate projector file (`--mmproj`): GLM-OCR since [#19677](https://github.com/ggml-org/llama.cpp/pull/19677) (merged 2026-02-18) and Qwen 3.5 since [#19468](https://github.com/ggml-org/llama.cpp/pull/19468) (merged 2026-02-10). Its `/health` answers 503 while the model loads and 200 once it serves, as the client's `--wait-ready` expects. [`mlx-vlm`](https://github.com/Blaizzy/mlx-vlm) 0.8.6 (2026-12-21, MIT) also has both architectures (`glm_ocr`, `qwen3_5`) and an OpenAI-compatible server that takes a data-URL image, `chat_template_kwargs` and a server-wide `--max-pixels`, but it is not used (owner question 14): its `/health` answers 200 before the model is ready, with the state in the body, so `--wait-ready` would not wait; it depends on `opencv-python`, whose wheel carries FFmpeg under the LGPL; and pinning it pins only the top of a large tree (`transformers`, `datasets`, `mlx-audio`, `llguidance`). | 4.9 |
| C64 | Weights for the local engine are the GGUF conversions published by `ggml-org`, llama.cpp's own organisation on Hugging Face. Each file is downloaded from `https://huggingface.co/<repo>/resolve/<commit>/<file>`, with TLS verification, and checked against a size and SHA-256 kept in the code, as the layout model is; `llama-server` is given the local paths and run with `--offline`, never with `-hf`, which follows `main`. GLM-OCR: [`ggml-org/GLM-OCR-GGUF`](https://huggingface.co/ggml-org/GLM-OCR-GGUF) at `65a42de1148dbed2297e922b5dbc7d9b70c36578`, `GLM-OCR-f16.gguf` (1,785,771,648 bytes, SHA-256 `b06675e983db9593db78603b06f097e48c0cf078b37731c0a09612f4a249cf6f`) and `mmproj-GLM-OCR-Q8_0.gguf` (484,403,648 bytes, `9c4b58e33e316ed142eb5dcb41abec3844d3e6e5dc361ffb782c3fa9d175141f`). It was converted on 2026-02-17 from the same weights as the pinned revision (`model.safetensors`, object `a16eb0de98d1…`, has not changed since the first upload; the later commits change the model card and configuration metadata only), and its chat template was updated on 2026-03-10. Its card declares no licence; the weights it converts are MIT. The text model is cast from bfloat16 to float16, and the vision projector is quantised to 8 bits, the only projector this repository offers (owner question 15). Qwen 3.5 4B: [`ggml-org/Qwen3.5-4B-GGUF`](https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF) at `8d43d974efc48399cb58957ad49c8b26bf5a109c`, Apache-2.0, `Qwen3.5-4B-BF16.gguf` (8,424,393,664 bytes, `23ac53ca9a982b6e5f400a8d0efc97cf70734192e47ecd4babd8e7e0a53ed579`) and `mmproj-Qwen3.5-4B-BF16.gguf` (675,569,120 bytes, `aebc8a348f0be53d0eb7efc28fd2a42aa224c800a6c83fc9d42d5b96c7fa47c0`), converted at bfloat16 from exactly the pinned revision `851bf6e…` (its `.src_sha` and `convert.log`). The multi-token-prediction files are not downloaded. The downloads come to 2,270,175,296 bytes for GLM-OCR and 9,099,962,784 for Qwen. | 4.9 |
| C65 | No new recogniser profile. The local engine runs the shipped `glm-ocr` and `qwen3.5-4b` profiles unchanged, so nothing tuned for it reaches the measured runs, and `--profile` offers no third name that could pass for a measured one. The engine is set to match the profiles instead: served under the repository name (`--alias`), as on Modal (C59); a context per slot of at least C59's bound (16,384 for GLM-OCR, 20,480 for Qwen), with automatic fitting off (`--fit off`) so that it is never lowered quietly; image tokens bounded by the profile's geometry (`--image-min-tokens` and `--image-max-tokens`: 16 and 6,144 for GLM-OCR, 64 and 16,384 for Qwen, its `min_pixels` and `max_pixels` over the square of its `multiple`), so that an image the client has already resized is not resized again; prompt caching off (`--no-cache-prompt`), as C59 turns prefix caching off; no speculative decoding or multi-token prediction (llama.cpp's default); for Qwen, thinking off at the server as well as in each request (`--chat-template-kwargs '{"enable_thinking":false}'`); listening on `127.0.0.1:18080` only, with the built-in chat app off (`--no-webui`); and two slots (`--parallel 2`), with `slm-ocr parse --concurrency 2`, so that no request waits in the engine's queue past the client's read timeout. What stays different is stated, not tuned away: float16 and 8-bit weights where the L4 runs bfloat16 (C64), llama.cpp's own image decoding and preprocessing, its Metal kernels, and `repetition_penalty`, a vLLM field that llama.cpp does not read (its own `repeat_penalty` defaults to 1.0, the profile's value). If a profile does not run unchanged, the task stops and puts it to the owner. | 4.9 |
| C66 | The local run is a smoke test, not a measurement. No figure from it is published, in the docs, the README, `results/` or a pull request: no time, speed, memory, token count or accuracy. Its output is never set beside the Modal engines' (C54, C62), and its Markdown is not committed (`results/smoke/` holds the Modal engines' output only); the task's pull request shows the commands, the versions, that each parse exited 0 and validated, and short excerpts of the Markdown. The docs label the section "Not a benchmark". CI does not run it: GitHub's standard macOS arm64 runner has 7 GB of memory and 14 GB of disk ([GitHub's figures](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)), too little for Qwen at bfloat16; each run would download 2.3 GB to 9.1 GB; and it would check nothing about the pipeline's own logic that the simulator's tests (D15) do not. The task's code (the downloads, the checks and the engine's command line) has GPU-free tests that CI runs on Linux. It spends nothing and needs no account: D16 is unchanged, as a Mac is not a GPU cloud. | 4.9 |

### Questions for the owner

Answered by the owner on 2026-12-23: each as recommended.

1. **The spend.** Recommended: approve the plan in "What it costs": about $2.40 planned and about $6.50 at every ceiling, each spending task approved again in its own session. 4.2 spends CPU only (about $0.03); 4.5, 4.6 and 4.7 spend up to $2.12 each. (As asked and agreed. Review then added CPU and memory limits, without which these ceilings did not hold: the figures at the limits are $2.24 for each of 4.5–4.7 and $6.84 in all, in "What it costs"; the owner approved the $6.84 ceiling, with the engine's 24 GiB memory limit, on 2026-12-24.)
2. **Settings only the owner can change.** Before 4.2: set Modal's workspace budget (its usage limit, before credits) to $50 and the spend limit as you prefer; check a payment method is on file (Modal requires one for GPUs). Before 4.5: create a proxy token (dashboard, `/settings/proxy-auth-tokens`, or `modal workspace proxy-tokens create`), named for this project, and keep its secret outside the repository, for example in a file under `~/.config/slm-ocr/` read into `SLM_OCR_ENGINE_HEADERS`. Recommended: all three, as described.
3. **Can the guard read the month's spend?** `Workspace.billing.summary()` exists in client 1.6.4 and Modal says billing data arrives within minutes, but Modal's billing guide names programmatic billing exports as a Team and Enterprise feature, and does not say whether the summary works on Starter. Checking costs nothing: `modal billing summary --json` reads it and starts nothing. Recommended: let 4.1 run that one read in its session, with your agreement; if the plan refuses it, the guard uses the ledger of C53.
4. **What the $50 counts.** Recommended: metered cost before credits, which is what Modal's workspace budget limits and what D16's "roughly $80–130 before free credits" counts. The alternative, billed cost after the $30 credit, would let up to $80 of compute through in a month.
5. **D17 and this milestone.** Recommended: no `modal deploy` in milestone 4; every run is an ephemeral app that the launcher stops (C52). The first deploy waits for a release tag and your approval, as D17 says, and nothing before milestone 6 needs one.
6. **Engine images and ADR 0005.** The engine images are pulled unmodified from their publishers and not redistributed by the project, but they carry NVIDIA's CUDA libraries (NVIDIA's container and toolkit licences, not permissive), FFmpeg (Ubuntu's build under the GPL; the copy in OpenCV's wheel under the LGPL, which C17 kept out of the pipeline and which vLLM requires) and, in vLLM 0.35.0's amd64 image, CRIU under the GPL-2.0. No GPU engine runs without CUDA. Recommended: a third amendment to [ADR 0005](../docs/adr/0005-licence-and-terms-constraints.md), made with this breakdown: a third-party engine image used unmodified, pulled from its publisher at a pinned digest and never redistributed by the project, is allowed whatever it bundles; its notable contents are recorded in `NOTICE`, which 4.3 does when it picks and pins the images; what the project itself ships keeps the rule. (Corrected in review: as asked, this put all the FFmpeg under the LGPL-2.1, and Ubuntu's build is GPL.)
7. **The GPU.** Recommended: L4 only (C54): the cheapest GPU on Modal with bfloat16 and enough memory for both recognisers at their context lengths (Qwen 3.5 4B is about 9.3 GB of weights; its KV cache for one 20,480-token sequence is about 640 MiB, as only 8 of its 32 layers use full attention). The reference serves on an A100 80GB, at 3.6 times the price a second; milestone 10 can add an A100 run where a comparison with the reference needs it. A new row, V28, records this.
8. **Batching flags.** Recommended: the engines' defaults now, and the reference's `--max-num-batched-tokens 262144 --max-num-seqs 512` reproduced in milestone 11 as the "before" of P3's experiment (D2). Reproducing them now risks an engine that does not start on an L4, since vLLM sizes its memory profile from the batched-token limit.
9. **`@modal.web_server` or `@app.server`.** Recommended: `web_server` (C56), whose waiting behaviour on a cold start is documented. Modal's current examples use `@app.server`, which answers 503 when no container is live.
10. **Qwen's reasoning parser.** The reference passes `--reasoning-parser qwen3`. With thinking off it should change nothing, but if the model ever writes thinking without the closing tag, the parser could move the whole answer out of `content`. Recommended: leave it off, with a test in 4.6 that no answer starts with a thinking block.
11. **Version numbers across two tracks.** Each milestone ends with a tagged release (D29), and the two tracks now close milestones out of numerical order. Tagging `v0.<milestone>.0` would put `v0.7.0` before `v0.4.0` if track A finishes first, which breaks version order, the release notes (built from the previous tag) and the release check that the tag equals the package versions. Recommended: each milestone's close takes the next minor version in the order milestones close, whichever track it is on, and the release title and the README's status say which milestone it closes. Both tracks' close tasks edit the same version fields, so whichever closes second rebases. `slm_ocr_modal` stays at `0.0.0`, like `contract-suite/`, until milestone 6 deploys it.
12. **Choice numbering across tracks.** Recommended: each breakdown takes a block of 20 IDs when it is written, the next free one: C31–C50 for milestone 7, C51–C70 for this one, and C71 onwards for whichever breakdown comes next.
13. **The Modal client.** The client installed on this machine is 1.6.4; 1.7.1 is current (2026-12-16). Recommended: the project pins the latest 1.7.x in `uv.lock` and runs every Modal command through `uv run`, so the machine's own `modal` tool does not matter.

Asked on 2026-12-24, with task 4.9 (the owner decided that day to add it, and that track B stays on Modal under D16):

14. **Which local engine.** Recommended: llama.cpp's `llama-server` alone (C63). It is MIT throughout, one pinned and checksummed download, its readiness check works with `--wait-ready`, and `ggml-org` publishes both recognisers for it. `mlx-vlm` would run the original safetensors, but its `/health` does not say when the model is ready, and its dependencies bring FFmpeg under the LGPL (through `opencv-python`) and a tree that a version pin does not hold. If llama.cpp fails a recogniser in the task, the task stops and asks before trying `mlx-vlm`.
15. **GLM-OCR's vision projector at 8 bits.** `ggml-org/GLM-OCR-GGUF` offers its projector only as Q8_0. Recommended: accept it, stated as a limit (C64), since nothing from the run is published. The alternatives are a float16 projector from an individual's repository (`mradermacher/GLM-OCR-GGUF`), or converting one from the pinned revision with llama.cpp's `convert_hf_to_gguf.py`, which needs PyTorch.

## What it costs

Prices are Modal's of 2026-12-23 (<https://modal.com/pricing>): L4 $0.000206 a second, CPU $0.0000131 a physical core-second, memory $0.00000222 a GiB-second; CPU and memory are billed on the higher of request and use, and use cannot pass a limit, so planned figures are worked from the requests and ceilings from the limits (C54). Modal bills a container from its start, through loading, inputs and its 60 s scale-down window.

- **An engine container** (L4, 4 cores, 16 GiB; limits 4 cores, 24 GiB): at its requests $0.000206 + 4 × $0.0000131 + 16 × $0.00000222 = $0.00029392 a second, $1.06 an hour; at its limits $0.000206 + 4 × $0.0000131 + 24 × $0.00000222 = $0.00031168 a second, $1.12 an hour. With `max_containers` 1, a session of at most 60 minutes cannot cost more than 3,600 × $0.00031168 = $1.12.
- **4.2, weights**: a CPU function with 2 cores and 4 GiB (limits 2 cores, 8 GiB) and `max_containers` 1, one session of at most 15 minutes (`timeout` 900 s; Modal's default is 300 s) for both recognisers, about 12 GB (GLM-OCR 2,657,442,283 bytes, Qwen 3.5 4B 9,342,907,469 bytes). A session costs 900 × (2 × $0.0000131 + 4 × $0.00000222) = $0.032 at the requests and 900 × (2 × $0.0000131 + 8 × $0.00000222) = $0.040 at the limits. The task needs two (one writes, one confirms): planned $0.06; ceiling three, with one retry, $0.12. Storage is free under 1 TiB.
- **4.5, 4.6, 4.7, each**: planned about 45 minutes of container time (three cold starts from zero with their 60 s scale-down tails, the parses, and debugging): 2,700 × $0.00029392 = $0.79. Ceiling two sessions of 60 minutes at the limits: $2.24.
- **Total**: planned $0.06 + 3 × $0.79 = $2.43; ceiling $0.12 + 3 × $2.24 = $6.84.

Not known until measured, and checked against Modal's billing in 4.5: whether the time to pull an image on a cold start is billed, and what an image build costs. Neither is expected to move the total by more than cents.

## The context-length check (done 2026-12-23)

The largest image a page can become is set by the cap on its long side, 3,500 px (C19), and the profile's geometry (C23). `CropGeometry.resized` from `core/` was run on page shapes at the cap; tokens are (width ÷ 28) × (height ÷ 28) for GLM-OCR (patch 14, merge 2) and (width ÷ 32) × (height ÷ 32) for Qwen 3.5 4B (patch 16, merge 2), from each model's `config.json` at the pinned revision.

| Page at the cap | GLM-OCR: resized, tokens | Qwen 3.5 4B: resized, tokens |
|---|---|---|
| A4, 2,475 × 3,500 | 1,820 × 2,604, 6,045 | 2,464 × 3,488, 8,393 |
| US Letter, 2,705 × 3,500 | 1,904 × 2,492, 6,052 | 2,720 × 3,488, 9,265 |
| Square, 3,500 × 3,500 | 2,184 × 2,184, 6,084 | 3,488 × 3,488, 11,881 |
| A4 at 200 DPI, under the cap, 1,654 × 2,339 | 1,652 × 2,352, 4,956 | 1,664 × 2,336, 3,796 |

GLM-OCR's `max_pixels` (4,816,896) caps any image at 6,144 tokens. That figure rests on the profile's reading of the processor's `longest_edge` (9,633,792) as frames × height × width, with an image counted as two frames; read as height × width alone it would allow 12,288 tokens. The client resizes every image before sending it, so the engine never sees more than `max_pixels` and the bound holds under either reading. 4.5 tells the readings apart with an image above 4,816,896 px sent to the engine without that resize: 3,024 × 3,024 is 6,084 image tokens under the first and 11,664 under the second. GLM-OCR's bound is therefore 6,144 + 256 + 8,192 = 14,592. Qwen's `max_pixels` (16,777,216) allows 16,384 tokens, but the 3,500 px cap holds a page to 11,881, so its bound is 11,881 + 256 + 8,192 = 20,329. The reference's 16,384 for Qwen is exceeded by an A4 page at the cap plus 8,192 tokens (16,585 before the prompt): that is P5. Both models allow far more (`max_position_embeddings` 131,072 for GLM-OCR and 262,144 for Qwen 3.5 4B). The script that ran it was not kept; 4.3's test does the same from the shipped profiles.

## The weights (checked 2026-12-23)

From the Hugging Face API (`https://huggingface.co/api/models/<repo>?blobs=true`) and files downloaded at the pinned revisions. The revisions are those the recogniser profiles were written from.

| | GLM-OCR | Qwen 3.5 4B |
|---|---|---|
| Repository, revision | `zai-org/GLM-OCR` at `2e85a62840ccac27daa451df36c736c4636b8628` (the current head) | `Qwen/Qwen3.5-4B` at `851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a` (the current head) |
| Licence | `mit` in the card's metadata, and "The GLM-OCR model is released under the MIT License" in its README; no `LICENSE` file. The GLM-OCR SDK's GitHub repository is Apache-2.0, which covers the SDK, not the weights | `apache-2.0` in the card's metadata, with a `LICENSE` file (the Apache License 2.0, SHA-256 `bbedc3fda3305820b977265f01b8619d87570a6739de3a5582c3464840f1e57a`) |
| Gated | No | No |
| Architecture | `GlmOcrForConditionalGeneration` (`transformers` 5.17.0 in its config) | `Qwen3_5ForConditionalGeneration`; 24 of 32 text layers linear attention, 8 full |
| Weights | `model.safetensors`, 2,650,579,464 bytes, SHA-256 `a16eb0de98d199293371c560f95f83130d2a2c9612449df16839f08ff9498815` | `model.safetensors-00001-of-00002.safetensors`, 5,329,398,688 bytes, `26a93f066e1916adb13453dae5a0c707c0fbc71299ed98779571a907b8e74c61`; `…-00002-of-00002.safetensors`, 3,990,429,408 bytes, `cb544bd9bfae93dc59b0f22b292f5933573854a7f9b97835c67060d7d910e188` |
| All files | 2,657,442,283 bytes | 9,342,907,469 bytes |

The SHA-256s of the weights are the Git LFS object IDs the API reports. Qwen's `tokenizer.json` is in LFS too. The other small files (configuration, GLM-OCR's tokenizer, chat template, preprocessor) are not, so the API gives only their Git SHA-1; 4.2 computes their SHA-256 from the pinned revision into the manifest, as was done here.

---

## 4.0 Write the milestone 4 task breakdown

**Do**
- This file, after the checks above.
- Open one issue per task 4.1–4.8 under milestone 4, each with its acceptance criteria and, for a task that spends, its expected cost, once the owner agrees the breakdown.

**Accept when**
- The owner has agreed this file, including C51–C62 and the answers to the questions above.
- Every scope item and the exit evidence in `plans/02-milestones.md` section 4 is covered by a task's acceptance criteria: vLLM serving GLM-OCR (4.5) and Qwen 3.5 4B (4.6), SGLang serving GLM-OCR (4.7), weights on a Volume at pinned revisions with checksums (4.2), scale to zero (4.3, 4.5), proxy authentication (4.3, 4.5), the budget guard (4.1), real Markdown through Modal (4.5–4.7), the cold-start timelines (4.5–4.7); and S1 (4.2), S6 (4.3) and P5 (4.3, 4.6).
- Each task has an issue under milestone 4.

## 4.1 The Modal package and the budget guard

Spends nothing. Runs one read of the month's spend, `modal billing summary --json`, which the owner agreed on 2026-12-23 (owner question 3).

**Do**
- `targets/modal/` as a workspace member (C51): `pyproject.toml` with `slm-ocr` and `modal` as dependencies, `uv.lock` updated, covered by `just check` (ruff, pyright strict, pytest) and by CI's Python job.
- `budget` (C53): a `SpendReader` interface with two implementations, Modal's billing summary and the ledger; the guard, which takes a session's ceiling and refuses with a message naming the month's spend, the ceiling, the budget and the reserve; the ledger, its lock and the setting that names the reader; the price table with its source and date.
- `session` (C52): the launcher. Given an app and its session limit, it computes the ceiling, asks the guard, runs the app ephemerally, prints what it started and its URLs, and stops it at the limit or on Ctrl-C; it records the session's ceiling in the ledger before it starts the app, and its end afterwards.
- `just modal-spend`, which prints the month's metered and billed cost and what the guard would allow, and, only when asked to, creates the ledger or records this month's outside spend.
- `docs/modal.md`: what the guard does and does not cover (a raw `modal` command bypasses it; Modal's workspace budget does not), the settings the owner keeps (owner question 2), and how to run the recipes.
- ADR 0009 for C53. Move the budget-guard part of row V16 of `docs/deviations.md` to in place.

**Accept when**
- With a stand-in reader, the guard allows a session whose ceiling fits, refuses one that would pass the budget less the reserve, refuses when the reader fails without reading any other, and each refusal's message names the four figures, or says which one is missing.
- The ceiling of a session is computed from the functions' GPU, CPU limit, memory limit and `max_containers` and the session limit, and a test changes each and sees the ceiling change; a function with no CPU or memory limit is refused.
- With a missing or unreadable ledger, with either reader, and with the ledger reader and no outside-spend figure for the month, the guard refuses; no launch creates a ledger.
- With the billing reader, a session open in the ledger, or ended less than 24 hours ago, adds its ceiling to the month's cost; one that ended earlier does not.
- A launch whose app fails to start, or whose launcher is killed, is in the ledger, in a test; of two launches that together pass the budget, only one starts.
- A session limit above 90 minutes, or a `scaledown_window` above 300 s, is refused before anything starts.
- The ledger survives two launches and sums them, and a month boundary starts it afresh.
- The launcher's stop path runs on the limit and on an interrupt, in a test with a stand-in app.
- The result of the one billing read is in the pull request (the figures may be redacted), with which reader the guard uses as a result; or, if the plan refuses the read, the ledger is the default.
- ADR 0009 is in the pull request, row V16 is updated, and every relative link in the changed documents resolves.

## 4.2 Weights on a Modal Volume, pinned and checked

Spends CPU only: planned about $0.06, ceiling $0.12 (the two live runs below and one retry, each at most 15 minutes; arithmetic in "What it costs"), after the owner approves it in the session. Needs 4.1. May run beside 4.4.

**Do**
- `weights` (C57): a manifest per recogniser (repository, commit, and every file the engine needs with its size and SHA-256), the download (TLS verified, from `resolve/<commit>/`, temporary name, check, rename), the re-check of a file already present, and the marker written last. A function to check a mounted copy against its marker, for the engines.
- A CPU-only Modal function in `apps` that runs the download into `slm-ocr-weights` (Volumes v2), with the requests, limits and `max_containers` of "What it costs" and `timeout=900`, above Modal's 300 s default; behind `just modal-weights`, which runs it for both recognisers in one session of at most 15 minutes through the launcher.
- Add the two recognisers, their revisions and their licence statements to `NOTICE`.

**Accept when**
- Against a local HTTP server in the test, the download writes every file of a manifest; a file with one byte changed, or a short one, is refused with a message naming the file, leaves no file under the final name and no marker; a file already present and right is kept without a download; one present and wrong is replaced.
- A URL that does not name a commit (`resolve/main`), or a server whose certificate fails verification, is refused.
- The live run, in the approved session, writes both recognisers: the pull request shows the function's output with every file's size and SHA-256 matching the manifest, the marker, the wall-clock time and the cost from Modal's billing (or the ledger's ceiling, if the plan has no read).
- A second live run downloads nothing and confirms both copies.
- A test reads the download function's CPU and memory limits, `max_containers` 1 and `timeout` 900.
- The CPU and memory prices were compared with `rates()` by eye and recorded in the pull request.
- `NOTICE` names both recognisers with their revisions and licences.

## 4.3 Engine definitions, GPU-free

Spends nothing. Needs 4.1 and, for the manifest, the marker and its check, 4.2. May run beside 4.4.

**Do**
- `engines`: one specification for each of vLLM with GLM-OCR, vLLM with Qwen 3.5 4B and SGLang with GLM-OCR: the image and its digest (C58), the served model name (the repository name, which the pipeline's `--model` uses), the weights' path on the Volume, the context length (C59), and every flag, turned into the engine's command line by a pure function.
- `apps`: one Modal app per engine, built from its specification: L4 and the CPU and memory requests and limits of C54, a function `timeout` of one hour (Modal's default of 300 s would end a longer request), the scale-to-zero settings of C55, `@modal.web_server` with proxy authentication and `@modal.concurrent` (C56), the weights Volume read-only and the compile-cache Volume, the image's environment (C58), and a `startup_timeout` long enough for a first start with an empty cache (20 minutes to begin with; `web_server`'s default is 5 s).
- `timeline`, the container side (C60): the wrapper that starts the engine as a child process, passes its output through, checks the weights' marker before it starts the engine, records its points and writes them to the `modal.Dict`.
- Pick the current releases of vLLM and SGLang and pin their images by digest, after confirming from their release notes that they serve both recognisers' architectures; record the images' licences and notable contents.
- Add each pinned image to `NOTICE`, by digest, with its notable contents, as ADR 0005's amendment for engine images asks (owner question 6): for vLLM's, NVIDIA's CUDA base under NVIDIA's container licence, FFmpeg (Ubuntu's build under the GPL; the copy in OpenCV's wheel, `opencv-python-headless`, under the LGPL), and CRIU (GPL-2.0, with its library under LGPL-2.1) on amd64.
- Rows V27 (engine settings) and V28 (an L4 instead of an A100 80GB) were added as planned by the breakdown's pull request (D34); keep them current with what this task defines.

**Accept when**
- For each engine, the command line has the context length, one image and no video per prompt, prefix caching and the multimodal processor cache off, no speculative decoding or multi-token prediction, no `--trust-remote-code`, the served name, and, for Qwen, thinking off; a test fails on any flag it does not expect.
- The context-length test recomputes the bound of C59 from the shipped profiles and the cap of C19, and fails when an engine's context length is under it; raising a profile's `max_tokens` by 2,048 makes it fail.
- With `MODAL_SERVER_URL` at a closed port, every app builds, and a test reads from the specifications that `min_containers` is unset, `buffer_containers` is 0, `max_containers` is 1, `scaledown_window` is 60, the GPU is `L4` with no fallback, the CPU and memory limits of C54 are set on every function of every app, proxy authentication is required and the weights are mounted read-only.
- Every engine image names its digest, and its environment holds the variables of C58 (the download function's image is not named by digest, C58).
- With a small local HTTP server as the engine, the wrapper records its points in order, passes the engine's exit status on, and refuses to start the engine when the marker is missing or names another manifest.
- Rows V27 and V28 match what this task defines, and `NOTICE` names each engine image by its digest with its notable contents.

## 4.4 The engine client behind Modal's proxy

Spends nothing. Needs nothing in this milestone; may run beside 4.1, 4.2 and 4.3.

**Do**
- In `core/`'s engine client (C61): follow a 303 with a `GET` of its `Location`, to the same scheme, host and port only, up to 20 times for one request, for a completion and for the readiness check; raise the default read timeout to 180 s; add `--read-timeout`, `--overall-timeout` and their variables, `SLM_OCR_READ_TIMEOUT` and `SLM_OCR_OVERALL_TIMEOUT`, to `slm-ocr parse`.
- `docs/pipeline.md`: running `parse` against an engine on Modal, with the proxy headers in `SLM_OCR_ENGINE_HEADERS`, `--wait-ready` for a cold start and `--overall-timeout` for a call that outlasts 300 s.

**Accept when**
- Through `httpx.MockTransport`, a completion answered with a 303 to the same URL with a query parameter, and then 200, succeeds: the second request is a `GET` of that `Location`, query included, with the engine headers and no body, and one `POST` is sent in all. A connection error on the `GET` repeats the `GET`, not the `POST`.
- A 303 to another scheme, host or port is an error that names the status and sends nothing there; a 21st redirect of one request is an error.
- `wait_until_ready` follows the same redirects, and treats a 401 at once as an error, as any 4xx other than 408 and 429.
- `--read-timeout`, `--overall-timeout` and their variables set the client's read and overall timeouts, a flag winning over the variable, and a value of 0 or less is a usage error; a call that outlasts a short overall timeout fails where the same call under a longer one succeeds.
- The simulator tests still pass, and every relative link in the changed documents resolves.

## 4.5 vLLM serving GLM-OCR on Modal

Spends GPU: planned about 45 minutes of container time, $0.79; ceiling two 60-minute sessions, $2.24. Runs only after the owner approves it in the session. Needs 4.2, 4.3 and 4.4, and the proxy token of owner question 2.

**Do**
- `timeline`, the client side, and `just modal-cold-start <engine>` (C60): check that no container of the app is running, send a streamed request with a fixture crop, record the client's points, collect the container's from the `modal.Dict`, write the JSON file, with the state of the compile cache.
- In one approved session: serve the engine through `just modal-engine vllm-glm-ocr`; before any parse, clear the engine's compile cache and record three cold starts; then run `slm-ocr parse` on the fixtures, in both shapes, and on the public paper, with `--wait-ready` and the proxy headers. The paper is arXiv:1706.03762v7, all 15 pages (the file fetched from `https://arxiv.org/pdf/1706.03762v7` on 2026-12-23 has SHA-256 `bdfaa68d8984f0dc02beaca527b76f207d99b666d31d1da728ee0728182df697`); record the hash of the file parsed.
- Send the engine one 3,024 × 3,024 image directly, with the proxy headers and a small `max_tokens`, so that the client does not resize it: its prompt tokens say which reading of the processor in "The context-length check" holds.
- Check that a request without proxy credentials gets 401 and starts no container, and that the container stops within the scale-down window after the last request.
- Compare the session's cost in Modal's billing with the guard's ceiling.
- `docs/modal.md`: the engine, its versions, the commands, the timeline and what it cost. Move rows V2, V27 (for GLM-OCR on vLLM) and V28 to in place; add to V8 and V9 that GLM-OCR is served on vLLM; add to V13 that the engines require proxy authentication.

**Accept when**
- Before the task's first GPU spend, the guard refuses when Modal's rate for a priced resource is above the table's (an automatic comparison with `rates()`).
- `slm-ocr parse` through Modal exits 0 for each fixture in each shape, and its output validates against `result.v1`; the Markdown and the command are committed under `results/smoke/`. This is the milestone's first exit evidence for this engine.
- The parse report of the paper shows how many regions were cut off at 8,192 tokens and how many requests were retried; any cut-off is listed with its region's kind.
- Three cold-start files under `results/cold-start/`, recorded before any parse, one with an empty compile cache and two with it filled, each saying which, with every point of C60, the image digest, the GPU Modal reports, the engine version and the command.
- The prompt tokens the engine reports for the 3,024 × 3,024 image are within 1 % of 6,084 or of 11,664 plus the text prompt's, and `docs/modal.md` says which reading holds.
- An unauthenticated request got 401, and the app's container list showed no container started by it.
- The container stopped within 120 s of the last request, while the app was still served, shown by the container list.
- The session's cost from Modal's billing (or the ledger's ceiling if the plan has no read) is in the pull request beside the plan's figure.
- The rows are updated, and every relative link in the changed documents resolves.

## 4.6 vLLM serving Qwen 3.5 4B on Modal

Spends GPU: planned about 45 minutes, $0.79; ceiling $2.24. Runs only after the owner approves it in the session. Needs 4.5. May run beside 4.7.

**Do**
- As 4.5, for `vllm-qwen3.5-4b`, with the Qwen profile.
- P5 on a real engine: a single-stage parse of a square page image at the 3,500 px cap, which needs the full context length.
- Record the cut-off rate at `max_tokens` 8,192, as C23's note asks, and change the profile only if a real answer shows the need, with the reason in the profile's comments.
- Move V27 to in place for Qwen; add to V8 that both recognisers are served on real engines; add to V21 that Qwen's profile has run on a real engine.

**Accept when**
- Every acceptance criterion of 4.5 holds for this engine: the smoke parses, the paper's report, the three cold-start files, the 401 without credentials, the container stopping within 120 s, the session's cost beside the plan's figure, and the links, with the rows this task names (V27 for Qwen, V8, V21). The one exception is the probe of GLM-OCR's processor; the square page below stands in its place.
- The square page at the cap is recognised as a single-stage parse, its prompt tokens from the engine's answer are within 1 % of the 11,881 image tokens of C59 plus the prompt, and its prompt tokens plus 8,192 are within the context length, so vLLM did not lower `max_tokens` (C59).
- No answer begins with a thinking block, checked over every request of the session (owner question 10).
- The cut-off rate and the regions cut off are in `docs/modal.md`.

## 4.7 SGLang serving GLM-OCR on Modal

Spends GPU: planned about 45 minutes, $0.79; ceiling $2.24. Runs only after the owner approves it in the session. Needs 4.5. May run beside 4.6.

**Do**
- As 4.5, for `sglang-glm-ocr`.
- Confirm SGLang's `/health` answers success only once the engine serves, as the client's readiness check expects. Its source says the port refuses connections while the model loads, `/health` answers 503 until warm-up ends, and, when idle, each `/health` runs a one-token generation; the wrapper's and the client's polling must not keep the container from scaling down. If any of that is wrong on the real engine, the pull request says what was used instead.
- SGLang refuses a request whose prompt plus `max_tokens` passes the context length (C59): check that no fixture request was refused for it.
- Move V27 to in place for SGLang; add to V9 that SGLang serves GLM-OCR, with PaddleOCR-VL-1.6 on both engines planned for milestone 10.

**Accept when**
- Every acceptance criterion of 4.5 holds for this engine: the smoke parses, the paper's report, the three cold-start files, the probe of the processor, the 401 without credentials, the container stopping within 120 s (so SGLang's health checks do not keep it up), the session's cost beside the plan's figure, and the links, with the rows this task names (V27 for SGLang, V9).
- The same fixture's Markdown from vLLM and from SGLang is committed side by side; differences are listed, not judged (milestone 5 scores them).
- Row V9 has its new status.

## 4.8 Close the milestone

**Do**
- Check every deviation this milestone introduced has its row, with its status current (D29, D34): V2 in place; V8, V9, V13, V16 and V21 updated; V27 and V28 added and in place.
- `docs/modal.md`: a table of the three engines' cold-start timelines, with hardware, versions and commands, and the milestone's actual spend against this file's estimate.
- Update the README's status and link `docs/modal.md`.
- Mark this file's tasks done, then set the version (owner question 11) in `core/pyproject.toml`, `services/api/Cargo.toml` and, if milestone 7 has added it by then, `services/api-check/Cargo.toml`, and update `uv.lock` and `Cargo.lock`, following `CONTRIBUTING.md`'s release steps. `contract-suite/` and `targets/modal/` stay at `0.0.0`.
- Name the milestone in the release's title (owner question 11): tag with an annotated tag whose subject is, for example, `vX.Y.0: milestone 4, Inference on Modal`. Issue #84 changes `.github/workflows/release.yml` to read that subject, before either track's first close; this task depends on it.

**Accept when**
- Milestone 4 has no open issues other than this one, which the pull request closes, and 4.9, which is optional and, if still open, has been moved to milestone 5.
- No app of this project is running on Modal, shown by `modal app list`, and the Volumes are the two named here.
- `just release-notes` lists the milestone's changes.
- The release is titled with its annotated tag's subject, through #84's workflow.
- After the owner merges and tags, the release exists with generated notes, and its title names milestone 4.

## 4.9 Try the pipeline on a Mac with a local engine (optional)

Spends nothing and needs no GPU account. Optional: it does not block 4.8, and needs nothing in this milestone, as it uses the pipeline of milestone 3. A smoke test that anyone with an Apple-silicon Mac can run for free, never a measurement (C66). Prior art: the reference's unmerged `feat/local_dpl` branch runs Unlimited-OCR-2 on MLX in process and on llama.cpp in Docker; nothing is taken from it.

**Do**
- `scripts/mac_engine.py`, behind `just mac-engine <profile>` (`glm-ocr` or `qwen3.5-4b`): download the pinned `llama-server` build (C63) and the profile's GGUF files (C64) into `~/.cache/slm-ocr/mac-engine/` if they are not there, check each file's size and SHA-256 before it is used (a file already present is hashed again, never trusted; a download is written under a temporary name and renamed only after the check), then start `llama-server` in the foreground with the settings of C65 and `--offline`. It refuses, naming the reason, on anything but macOS on arm64, and before downloading anything. The recipe line stays valid in both of the `justfile`'s shells.
- The engine's command line is built by a pure function from the profile's name, the shipped profile and the pinned files, with the image-token bounds computed from the profile's geometry and the context from C59's bound, not typed in.
- In one session on an Apple-silicon Mac, with `just fetch-models` done: run `slm-ocr parse` on `core/tests/documents/text-page.pdf`, `scanned-page.pdf` and `text-page.png`, in both shapes, with each profile, against `http://127.0.0.1:18080`, with `--model` the repository name, `--concurrency 2` and `--wait-ready`.
- Check, in that session, that the engine does not resize again an image the client has already resized: for one crop, the prompt tokens the engine reports equal the image's tokens at the profile's geometry plus the text prompt's. Check that the chat template embedded in each GGUF file is the one at the recogniser's pinned revision, or state the difference.
- `docs/pipeline.md`, a section "Try it on a Mac", headed "Not a benchmark": what it is for, the commands, the disk the downloads need (C64), and every limit of C64 and C65, saying that its output may differ from the measured engines' and is not compared with them. No time, speed, memory or quality figure.
- `NOTICE`: the llama.cpp build (by tag and SHA-256, MIT, downloaded by the recipe and not included in the repository) and the two GGUF repositories (each with its revision, the revision of the original it was converted from, and its licence statement).
- No row in `docs/deviations.md`: the **reference** at its pinned commit has no local engine, and this task changes none of the reference's choices that the register records. The measured engines stay vLLM and SGLang on an L4 on Modal (V2, V9, V28), and the simulator stays the stand-in for development and CI (V10). The reference's local engines live only on its unmerged branch, which is not the reference.

**Accept when**
- Against a local HTTP server in the tests, the downloads write every file; a file with one byte changed, or a short one, is refused with a message naming it and leaves no file under its final name; a file already present and right is kept without a download; a URL that names no commit is refused. On a machine that is not macOS on arm64, `just mac-engine` refuses before it downloads anything.
- A test builds each profile's command line and fails on any flag of C65 that is missing, has another value, or is not expected; the context-length and image-token values follow the shipped profiles, so raising a profile's `max_tokens` by 2,048 raises the context.
- `llama-server --version` in the session reports the pinned build, and a second `just mac-engine` downloads nothing.
- In the session, each `slm-ocr parse` above exits 0 and its output validates against `result.v1`; any region that failed is listed in the pull request with its reason. The pull request shows the commands, the versions (llama.cpp build, GGUF revisions, `slm-ocr` commit, macOS and chip) and short excerpts of the Markdown, and no time, speed, memory, token count or accuracy figure (C66). Nothing is committed under `results/`.
- The resize check and the chat-template check passed, or the pull request states what differed and `docs/pipeline.md` names it as a limit.
- No Qwen answer in the session begins with a thinking block.
- `lsof -i -a -p <pid>` during the session shows the engine with its listening socket on 127.0.0.1 and no other connection.
- The section "Try it on a Mac" carries the "Not a benchmark" label and the limits of C64 and C65; `NOTICE` has the three entries; every relative link in the changed documents resolves.
- `just check` and `just hooks` pass, and CI, which does not run the engine, is green.
