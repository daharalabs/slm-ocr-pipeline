# The image of the Kubernetes target's worker (C92 of the milestone 9
# breakdown): the locked environment of `slm-ocr-worker`, and the layout model's
# weights. Built from the repository's root, by `just images`;
# docs/kubernetes.md says what it holds and runs as. Every base is pinned by its
# multi-platform index digest, and NOTICE names each.

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

# The dependencies, in a stage of their own: the weights and the environment are
# each built on it.
FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS dependencies
COPY --from=uv /uv /usr/local/bin/uv
# Compiled bytecode (without it every parse process compiles the modules again),
# the image's own Python, and no cache in the layer.
ENV ORT_DISABLE_TELEMETRY=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.12 \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /build
# `uv sync --locked` reads every member of the workspace, so each one's manifest
# is here.
COPY pyproject.toml uv.lock ./
COPY benchmarks/pyproject.toml benchmarks/
COPY clients/mcp/pyproject.toml clients/mcp/
COPY contract-suite/pyproject.toml contract-suite/
COPY core/pyproject.toml core/
COPY services/worker/pyproject.toml services/worker/
COPY targets/modal/pyproject.toml targets/modal/
RUN uv sync --locked --no-dev --package slm-ocr-worker --no-install-workspace

# The layout model's weights, downloaded at build time and written only if their
# SHA-256 is the one the code holds (`slm_ocr.pipeline.models`). That module
# alone is copied, which imports the standard library and httpx, so that a change
# to any other source does not download the weights again.
FROM dependencies AS weights
WORKDIR /fetch
COPY core/src/slm_ocr/pipeline/models.py .
RUN SLM_OCR_MODELS_DIR=/opt/models /opt/venv/bin/python -c \
    'from models import fetch_layout_model; fetch_layout_model()'

FROM dependencies AS python-env
COPY core/src core/src
COPY services/worker/src services/worker/src
RUN uv sync --locked --no-dev --package slm-ocr-worker --no-editable

FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
# The base ships the standard library without bytecode, and on a read-only root
# file system every process would compile it again.
RUN python -m compileall -q -j 0 /usr/local/lib/python3.12
COPY --from=python-env /opt/venv /opt/venv
COPY --from=weights /opt/models /opt/models
# The parse process, `slm-ocr-parse-job`, is found on PATH.
ENV PATH=/opt/venv/bin:$PATH \
    ORT_DISABLE_TELEMETRY=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SLM_OCR_MODELS_DIR=/opt/models
USER 10001:10001
ENTRYPOINT ["/opt/venv/bin/slm-ocr-worker"]
