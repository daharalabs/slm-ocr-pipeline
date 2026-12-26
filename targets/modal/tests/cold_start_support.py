"""An example cold-start file of each kind, as made-up documents."""

from typing import Any

COMMIT = "0" * 40
DIGEST = "sha256:" + "a" * 64


def _document(kind: str, points: dict[str, str]) -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "kind": kind,
        "id": "0a1b2c3d",
        "commit": COMMIT,
        "command": f"just modal-target-cold-start '<base-url>' --run-of {kind}",
        "app": "slm-ocr-target",
        "engine": {"name": "vllm-glm-ocr", "version": "0.35.0"},
        "images": {
            "engine": DIGEST,
            "base": "sha256:" + "b" * 64,
            "uv": "sha256:" + "c" * 64,
        },
        "gpu": "NVIDIA L4",
        "client": {
            "architecture": "arm64",
            "processor": "Apple M0",
            "operating_system": "macOS 27.0",
        },
        "compile_cache": "filled",
        "points": points,
    }


def engine_document() -> dict[str, Any]:
    return _document(
        "engine",
        {
            "request_sent": "2027-01-05T10:00:00Z",
            "container_started": "2027-01-05T10:00:20Z",
            "engine_process_started": "2027-01-05T10:00:21Z",
            "weights_loaded": "2027-01-05T10:01:30Z",
            "engine_ready": "2027-01-05T10:02:00Z",
            "first_token_received": "2027-01-05T10:02:03Z",
            "last_token_received": "2027-01-05T10:02:05.250Z",
        },
    )


def end_to_end_document() -> dict[str, Any]:
    return _document(
        "end-to-end",
        {
            "request_sent": "2027-01-05T10:00:00Z",
            "accepted": "2027-01-05T10:00:04Z",
            "container_started": "2027-01-05T10:00:20Z",
            "weights_loaded": "2027-01-05T10:01:30Z",
            "engine_ready": "2027-01-05T10:02:00Z",
            "job_started": "2027-01-05T10:02:02Z",
            "job_finished": "2027-01-05T10:02:30Z",
            "result_received": "2027-01-05T10:02:33Z",
        },
    )


DOCUMENTS = {"engine": engine_document, "end-to-end": end_to_end_document}
