# Permissive licences only, and comparisons only where terms allow

Every recogniser, layout model and library this project ships or defaults to carries a permissive licence (Apache-2.0, MIT or equivalent) with no revenue cap, non-commercial clause or copyleft. Hosted services are included in published comparisons only where their terms permit publishing results. CC0-1.0 counts as equivalent (decided by the owner on 2026-12-24); `notify`, a Rust crate that `watchfiles` links in, is the first such case.

This is a constraint the code cannot show, and it is one of the few advantages a small project can hold over better-funded tools whose model weights carry revenue caps or custom licences.

## Consequences

- Excluded as shipped recognisers regardless of score: OXR-1.0, Chandra, HunyuanOCR, Nanonets-OCR2 and any model with a non-commercial or revenue-capped licence. They may still be run for comparison where their licence allows research use.
- Excluded from published comparisons: Reducto and Datalab's hosted API (terms forbid it for a competing project) and LlamaParse (requires written consent).
- Benchmark datasets with research-only licences are downloaded at run time and never redistributed.
- A new dependency's licence, and a new comparison target's terms, are checked before it is added.

## Amendment, 2026-12-23: unmodified dependencies under file-level copyleft

The rule above stands, with one allowance. A dependency under a file-level copyleft licence (MPL-2.0) is allowed when it is used unmodified, because such a licence's obligations reach only changes to its own files.

- `certifi`, the Mozilla CA bundle that `httpx` and `httpcore` require, is the first such case.
- Strong and library-level copyleft (GPL, AGPL, LGPL) stays excluded from what the project ships.
- A dependency that is modified falls back to the rule.

## Amendment, 2026-12-23: GPL with the GCC Runtime Library Exception

The rule above stands, with one further allowance. Code under GPL-3.0 with the GCC Runtime Library Exception is allowed, because the exception releases the combined work from the GPL's terms.

- `libgfortran`, which NumPy's wheels carry inside their OpenBLAS library, is the first such case.
- GPL without the exception, AGPL and LGPL stay excluded from what the project ships.

## Amendment, 2026-12-23: third-party engine container images

The rule above stands, with one further allowance. A third-party engine container image (vLLM, SGLang) is allowed when it is pulled from its publisher at a pinned digest, used unmodified and never redistributed by the project, even though it carries components the rule would otherwise exclude.

- The vLLM and SGLang images carry components such as NVIDIA's CUDA under NVIDIA's licences and FFmpeg (Ubuntu's build under the GPL; the copy in OpenCV's wheel under the LGPL), and vLLM's amd64 image carries CRIU under the GPL-2.0.
- Unmodified means that no third-party package in the image is replaced, upgraded, removed or patched. Setting environment variables and adding the project's own code alongside does not modify it. A package the project installs on top must meet the rule itself and leave the image's packages as they are.
- Each image's notable contents are recorded in `NOTICE`, in the pull request that pins its digest.
- What the project itself ships keeps the rule.

## Amendment, 2026-12-24: the job store's server image

The rule above stands, and the allowance for third-party images extends to one more, the job store's server: the official `valkey/valkey` image. It is allowed when it is pulled from its publisher at a pinned digest, used unmodified and never redistributed by the project, even though it carries components the rule would otherwise exclude. The owner decided this after the review of [pull request #89](https://github.com/daharalabs/slm-ocr-pipeline/pull/89).

- The image is built on Debian and carries GNU tools under the GPL, Bash, coreutils, grep, gzip, sed, tar and findutils among them. Valkey itself is under BSD-3-Clause.
- Unmodified means what it means for an engine image.
- The image's notable contents are recorded in `NOTICE`, by digest.
- What the project itself ships keeps the rule.

## Amendment, 2026-12-25: infrastructure images, and images the project does not publish

The rule above stands, with two further allowances. The owner agreed them with the [milestone 9 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-09-kubernetes.md) (owner question 2). Debian's C library cannot be avoided in the project's own images, since ONNX Runtime publishes no wheel for musl.

**Infrastructure images.** The third-party images named here are allowed when each is pulled from its publisher at a pinned digest, used unmodified and never redistributed by the project, with its notable contents recorded in `NOTICE`:

- the simulator
- Valkey
- KEDA
- the Prometheus Operator
- Prometheus
- Grafana, in the kind platform only
- CNCF Distribution's registry
- kind's node image, and what kind installs

Their copyleft may be in the base system (the C library, the shell and core tools, such as glibc, GNU tools and BusyBox) and, where this amendment names it, in the main program itself: Grafana, under the AGPL-3.0.

- Unmodified means what it means for an engine image.
- This does not cover recognisers, layout models or weights, which keep the rule as it stands.
- An image not on the list is not covered; adding one needs a further amendment.

**The project's own images.** An image the project builds from its own Dockerfiles may use an official Debian-based base pinned by digest, as long as the project does not publish the image. Publishing is a separate decision with its own licence review. What the project adds to an image keeps the rule.

## Amendment, 2026-12-25: tools run only to measure

The rule above stands, with one further allowance, proposed in the [milestone 5 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-05-evaluation-harness.md) (C113, owner question 2). A tool run only to measure, such as a benchmark's official scorer, a baseline or a compared toolkit, is allowed whatever its licence, provided that licence permits the use, when it runs in an isolated environment of its own, is never imported by the workspace's packages or by anything the project ships, and is never redistributed by the project. A driver script of the project's that runs only inside the tool's environment may import it.

- The first such cases: OmniDocBench's scorer, which needs `Levenshtein` (GPL-2.0-or-later) and `func-timeout` (LGPL-2.1), and the image its formula metric runs in, which carries TeX Live, ImageMagick and Ghostscript (AGPL-3.0); the GLM-OCR SDK, which imports PyMuPDF (AGPL-3.0); and olmOCR-bench's scorer, whose `wordfreq` carries data under CC BY-SA 4.0, with the Chromium build that Playwright downloads for its math tests.
- An isolated environment is one of: a locked uv project under `benchmarks/envs/`, outside the uv workspace; a third-party image pulled at a pinned digest and run unmodified, in the sense the engine images' amendment gives; or a tool fetched by a pinned installer, such as Playwright's Chromium, fixed by the Playwright version the lock pins. The pin is recorded in every result file the tool helped produce, and the project's packages read only the files the tool writes.
- A tool's licence, and each notable dependency's, is recorded on the benchmark page when the tool is added.
- The allowance is about licences only. It changes nothing about the terms rule for publishing comparisons: a hosted service whose terms forbid publishing results stays out of published comparisons, and a dataset's terms still govern what is published from it, whatever this allows.
- What the project itself ships keeps the rule.

## Amendment, 2026-12-25: BuildKit

The rule above stands. The named infrastructure images of the amendment on infrastructure images, above, gain one, agreed by the owner: BuildKit's official image, `moby/buildkit`, which the CI job `images` runs to build the project's two images.

- The same terms hold. It is pulled from its publisher at a pinned digest, used unmodified and never redistributed by the project, with its notable contents recorded in `NOTICE`. It is used only for the project's own builds, and nothing in it is shipped inside the project's images.
- The repository runs the pinned image only as the `docker-container` builder of CI's `images` job, which builds the two images and the throwaway build-context check of `deploy/tests/test_images.py`. A local build uses the BuildKit built into Docker's engine, which involves no `moby/buildkit` image, or, if it uses the image, creates its builder with the `driver-opts` value that CI pins.
- BuildKit itself is under the Apache License, Version 2.0. The image is built on Alpine Linux, with BusyBox and apk-tools under the GPL-2.0 in its base system.
- Its copyleft also reaches programs that the image carries beside BuildKit, which this amendment names: QEMU's user-mode emulators (GPL-2.0, statically linked with GLib under the LGPL-2.1), Git (GPL-2.0), iptables (GPL-2.0), FUSE 3 (GPL-2.0, its library LGPL-2.1), util-linux's tools (GPL and LGPL) and XZ Utils (its scripts GPL-2.0-or-later), with the libraries these programs link, among them libnftnl, libmnl, libidn2 and libunistring (GPL or LGPL). The image's `runc` is statically linked with libseccomp (LGPL-2.1).

## Amendment, 2026-12-25: the gateway's images

The rule above stands. The named infrastructure images of the amendment on infrastructure images, above, gain two. The owner agreed them on 2026-12-26 with the [milestone 12 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-12-gateway.md) (C131, owner question 2). Each is allowed on the terms of the amendment on infrastructure images: pulled from its publisher at a pinned digest, used unmodified and never redistributed by the project, with its notable contents recorded in `NOTICE`.

- Envoy Gateway's image, `envoyproxy/gateway` (Apache-2.0), which runs the gateway's controller, its certificate job and the proxies' shutdown manager. It is built on Google's distroless `base-nossl` image, which carries the GNU C library (LGPL-2.1).
- Envoy's distroless image, `envoyproxy/envoy` (Apache-2.0), which runs the proxies. It is built on distroless `base-nossl-debian13`, which carries the GNU C library too.

Their copyleft is in the base system only. Unmodified means what it means for an engine image. What the project itself ships keeps the rule.
