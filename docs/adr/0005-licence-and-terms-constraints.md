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

The rule above stands, with two further allowances. The owner agreed them with the [milestone 9 breakdown](../../plans/milestone-09-kubernetes.md) (owner question 2). Debian's C library cannot be avoided in the project's own images, since ONNX Runtime publishes no wheel for musl.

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
- An image not on the list is covered only if its copyleft is confined to its base system. Any other needs a further amendment.

**The project's own images.** An image the project builds from its own Dockerfiles may use an official Debian-based base pinned by digest, as long as the project does not publish the image. Publishing is a separate decision with its own licence review. What the project adds to an image keeps the rule.
