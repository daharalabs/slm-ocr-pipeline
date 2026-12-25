# The image of the Kubernetes target's API (C92 of the milestone 9 breakdown):
# the Rust API and the locked environment of `slm-ocr`, which holds the checker.
# Built from the repository's root, by `just images`; docs/kubernetes.md says
# what it holds and runs as. Every base is pinned by its multi-platform index
# digest, and NOTICE names each.

FROM rust:1.100.1-slim-trixie@sha256:ad7ede69a91f2774ba938f9beeb7971568f056854f269b7be7b27cfb4d72062e AS api-build
WORKDIR /build
# The dependencies, in a layer of their own, built against empty sources, so
# that a change to the API's sources does not compile them again.
COPY Cargo.toml Cargo.lock ./
COPY services/api/Cargo.toml services/api/
RUN mkdir services/api/src \
    && touch services/api/src/lib.rs \
    && echo 'fn main() {}' > services/api/src/main.rs \
    && cargo build --release --locked --package slm-ocr-api
COPY services/api/src services/api/src
# Newer than what the empty sources built, so that Cargo builds these.
RUN touch services/api/src/lib.rs services/api/src/main.rs \
    && cargo build --release --locked --package slm-ocr-api

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS python-env
COPY --from=uv /uv /usr/local/bin/uv
# Compiled bytecode (without it every check compiles the modules again), the
# image's own Python, and no cache in the layer.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.12 \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /build
# The dependencies first. `uv sync --locked` reads every member of the
# workspace, so each one's manifest is here.
COPY pyproject.toml uv.lock ./
COPY benchmarks/pyproject.toml benchmarks/
COPY clients/mcp/pyproject.toml clients/mcp/
COPY contract-suite/pyproject.toml contract-suite/
COPY core/pyproject.toml core/
COPY services/worker/pyproject.toml services/worker/
COPY targets/modal/pyproject.toml targets/modal/
RUN uv sync --locked --no-dev --package slm-ocr --no-install-workspace
COPY core/src core/src
RUN uv sync --locked --no-dev --package slm-ocr --no-editable

FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
# The base ships the standard library without bytecode, and on a read-only root
# file system every process would compile it again.
RUN python -m compileall -q -j 0 /usr/local/lib/python3.12
COPY --from=python-env /opt/venv /opt/venv
COPY --from=api-build /build/target/release/slm-ocr-api /usr/local/bin/slm-ocr-api
# The checker, `slm-ocr-check-document`, is found on PATH.
ENV PATH=/opt/venv/bin:$PATH \
    ORT_DISABLE_TELEMETRY=1 \
    PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/slm-ocr-api"]
