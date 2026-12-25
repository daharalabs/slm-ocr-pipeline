"""The job store on kind: its users, its probe, its configuration, and a job
that outlives its pod (C97, C98)."""

import time
import uuid
from collections.abc import Iterator

import pytest

from kind_support import (
    delete_pod,
    get,
    kubectl,
    pods,
    read_pod,
    scale,
    valkey_cli,
    wait_until,
)
from slm_kube import NAMESPACE, kind_secrets
from users_support import check_the_default_user_is_refused, check_users

pytestmark = pytest.mark.kubernetes


@pytest.fixture(scope="module", autouse=True)
def workers_stopped() -> Iterator[None]:
    """No worker while these write entries to the job stream, which one would
    take."""
    running = len(pods("worker"))
    scale("deployment/worker", 0)
    try:
        yield
    finally:
        scale("deployment/worker", running)


def test_the_default_user_is_refused() -> None:
    check_the_default_user_is_refused(valkey_cli)


def test_each_user_runs_what_it_may_and_is_refused_the_rest() -> None:
    check_users(valkey_cli)


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        (["VALKEYCLI_AUTH={password}"], 0),
        (["VALKEYCLI_AUTH=wrong"], 1),
        (["--unset=VALKEYCLI_AUTH"], 1),
    ],
    ids=["password", "wrong", "none"],
)
def test_the_readiness_probe_passes_only_with_the_probes_password(
    environment: list[str], expected: int
) -> None:
    command = get("statefulset", "valkey", "--namespace", NAMESPACE)["spec"][
        "template"
    ]["spec"]["containers"][0]["readinessProbe"]["exec"]["command"]
    password = kind_secrets.password("probe")
    ran = kubectl(
        "exec",
        "--namespace",
        NAMESPACE,
        "valkey-0",
        "--",
        "env",
        *[item.format(password=password) for item in environment],
        *command,
        check=False,
    )
    assert ran.returncode == expected, ran.stdout + ran.stderr


def _setting(name: str) -> str:
    [found, value] = valkey_cli("inspect", [f"CONFIG GET {name}"]).splitlines()
    assert found == name
    return value


def test_the_server_runs_with_the_settings_of_the_manifests() -> None:
    assert _setting("appendonly") == "yes"
    assert _setting("appendfsync") == "always"
    assert _setting("maxmemory") == str(512 * 1024**2)
    assert _setting("maxmemory-policy") == "noeviction"


def _ready_again(uid: str) -> str | None:
    pods = get(
        "pods",
        "--namespace",
        NAMESPACE,
        "--selector",
        "app.kubernetes.io/name=valkey",
    )["items"]
    for found in pods:
        conditions = found["status"].get("conditions", [])
        if found["metadata"]["uid"] != uid and any(
            c["type"] == "Ready" and c["status"] == "True" for c in conditions
        ):
            return found["metadata"]["uid"]
    return None


def test_a_submitted_job_outlives_the_servers_pod() -> None:
    job = uuid.uuid4().hex
    key = f"slm-ocr:job:{job}"
    created = "2026-12-25T00:00:00.000Z"
    # As the API writes a job (docs/job-store.md, "Submitting a job").
    submitted = valkey_cli(
        "api",
        [
            f"SET {key}:document %PDF-1.7-{job} EX 600",
            "MULTI",
            f"HSET {key} status queued created_at {created}",
            f"EXPIRE {key} 600",
            f"XADD slm-ocr:jobs * job_id {job}",
            "EXEC",
        ],
    )
    entry = submitted.split()[-1]
    assert "-" in entry, submitted
    valkey_cli("worker", ["XGROUP CREATE slm-ocr:jobs workers 0 MKSTREAM"])
    try:
        read = valkey_cli(
            "worker",
            ["XREADGROUP GROUP workers survivor COUNT 100 STREAMS slm-ocr:jobs >"],
        )
        assert entry in read, read

        uid = read_pod("valkey-0")["metadata"]["uid"]
        began = time.monotonic()
        delete_pod("valkey-0")
        wait_until("the job store to be back", lambda: _ready_again(uid))
        print(f"the job store's pod was back after {time.monotonic() - began:.0f} s")

        assert valkey_cli("inspect", [f"GET {key}:document"]).strip() == (
            f"%PDF-1.7-{job}"
        )
        record = valkey_cli("inspect", [f"HGETALL {key}"]).split()
        assert record == ["status", "queued", "created_at", created]
        pending = valkey_cli(
            "inspect", [f"XPENDING slm-ocr:jobs workers {entry} {entry} 1 survivor"]
        ).split()
        assert pending[:2] == [entry, "survivor"], pending
    finally:
        valkey_cli(
            "worker",
            [
                f"XACK slm-ocr:jobs workers {entry}",
                f"XDEL slm-ocr:jobs {entry}",
                f"DEL {key} {key}:document",
            ],
        )
