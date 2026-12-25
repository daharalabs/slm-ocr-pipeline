# The Kubernetes target

The Kubernetes **target** is the Rust [API](api.md), the [worker](worker.md), an **engine** and the [job store](job-store.md). The [milestone 9 breakdown](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/plans/milestone-09-kubernetes.md) sets out how it is deployed and scaled. This page begins with the two images the project builds; the cluster, its layout, scaling, security and metrics are added as they are built.

## The images

| Image | Built from | Holds | Starts |
| --- | --- | --- | --- |
| `slm-ocr-api` | [`services/api/Dockerfile`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/api/Dockerfile) | The API, a Rust binary built with `cargo build --release --locked`, and the locked Python environment of `slm-ocr`, which holds the **checker**, `slm-ocr-check-document`. | `slm-ocr-api` |
| `slm-ocr-worker` | [`services/worker/Dockerfile`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/services/worker/Dockerfile) | The locked Python environment of `slm-ocr-worker`, with the **parse process**, `slm-ocr-parse-job`, and the layout model's weights in `/opt/models`. | `slm-ocr-worker` |

Neither image is published: no registry holds them, and nothing pushes one. Publishing is a decision of its own, with a licence review of what the images carry.

### Building them

```sh
just images        # both, for this machine
just test-images   # check what was built
```

Both are built from the repository's root and need Docker with Buildx. [`docker-bake.hcl`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/docker-bake.hcl) is the one definition of the builds: `just images` runs it with `docker buildx bake`, and CI with `docker/bake-action`. Each is tagged with the commit, as `slm-ocr-api:<12 digits of the commit>`, with `-dirty` added when the tree differs from the commit. Both build for `linux/amd64` and `linux/arm64`; CI builds and checks `linux/amd64`, and `just images` builds for the machine it runs on. The build downloads the base images, the crates and packages of the lock files, and the layout model's weights, which are kept only if their SHA-256 is the one the code holds.

[`.dockerignore`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/.dockerignore) lets in the manifests, the lock files and the sources, and nothing that Git ignores.

### What they are built on

Both run on `python:3.12-slim-trixie`. The API's binary is compiled in `rust:1.100.1-slim-trixie`, the toolchain that [`rust-toolchain.toml`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/rust-toolchain.toml) pins, and the environments are installed by uv from `uv.lock`, without development dependencies, editable installs or a download of Python. Every `FROM` names a multi-platform index digest beside its tag, and [`NOTICE`](https://github.com/daharalabs/slm-ocr-pipeline/blob/main/NOTICE) names each with what it carries, as [ADR 0005](adr/0005-licence-and-terms-constraints.md) asks. Dependabot watches both Dockerfiles; a new minor version of Python, Rust or uv is taken by hand.

**Compiled bytecode.** The environment is installed with `UV_COMPILE_BYTECODE=1`, and the standard library, which the base ships without bytecode, is compiled as the image is built. Without both, every check of a document and every parse process would compile what it imports again, and on a read-only root file system could keep none of it; `just image-check-cost` measures the difference for a check.

### What they run as

- UID and GID 10001, set as the image's `USER`.
- They need no writable file system: the tests run each with a read-only root file system, every capability dropped and no new privileges.
- `ORT_DISABLE_TELEMETRY=1` and `PYTHONDONTWRITEBYTECODE=1` are set; the worker's image also sets `SLM_OCR_MODELS_DIR=/opt/models`.
- The program itself is the entry point, with no shell and no init process: the API waits for every checker it starts, and the worker for every parse process.

Neither image sets where its program listens. By default the API listens on `127.0.0.1:8080` and the worker answers [its health](worker.md#health-and-readiness) on `127.0.0.1:8081`, so a container that is to be reached sets `API_LISTEN_ADDR=0.0.0.0:8080` or `WORKER_LISTEN_ADDR=0.0.0.0:8081`. The other settings are the programs' own: [the API's](api.md) and [the worker's](worker.md).
