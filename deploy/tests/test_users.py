"""The job store's users on a Valkey of the image the cluster runs, in Docker:
what each may do, and that the worker's own module needs no more (C98). The
tests on kind check the users again, on the cluster's server."""

import asyncio
import shutil
import subprocess
import uuid
from collections.abc import Iterator, Sequence

import pytest
import redis
import yaml

from slm_kube import ROOT, kind_secrets
from slm_ocr_worker.config import Config, load_config
from slm_ocr_worker.store import DeadLetterReason, JobStore
from users_support import (
    ALLOWED,
    check_the_default_user_is_refused,
    check_users,
    demonstrated,
    granted,
)
from valkey_support import require_docker

IMAGE = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"][
    "valkey"
]["image"]


@pytest.mark.parametrize("user", list(ALLOWED))
def test_every_command_granted_is_checked(user: str) -> None:
    assert granted(user) == demonstrated(user)


class Server:
    """A running Valkey with the template's users."""

    def __init__(self, docker: str, name: str, url: str, passwords: dict[str, str]):
        self.docker = docker
        self.name = name
        self.url = url
        self.passwords = passwords

    def cli(self, user: str | None, lines: Sequence[str]) -> str:
        command = [self.docker, "exec", "--interactive"]
        if user is not None:
            command += ["--env", f"REDISCLI_AUTH={self.passwords[user]}"]
        command += [self.name, "valkey-cli"]
        if user is not None:
            command += ["--user", user]
        ran = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            command,
            input="\n".join(lines) + "\n",
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return ran.stdout + ran.stderr

    def url_for(self, user: str) -> str:
        return self.url.replace("redis://", f"redis://{user}:{self.passwords[user]}@")


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    require_docker()
    docker = shutil.which("docker")
    assert docker is not None
    directory = tmp_path_factory.mktemp("users")
    kind_secrets.write(directory)
    # Readable by the image's user, which is not this one.
    (directory / "users.acl").chmod(0o644)
    passwords = {u: kind_secrets.password(u, directory) for u in kind_secrets.USERS}
    name = f"slm-ocr-users-test-{uuid.uuid4().hex[:8]}"

    def run(*arguments: str) -> str:
        ran = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            [docker, *arguments],
            capture_output=True,
            text=True,
            timeout=300,
            check=True,
        )
        return ran.stdout.strip()

    run(
        "run",
        "--detach",
        "--name",
        name,
        "--publish",
        "127.0.0.1::6379",
        "--volume",
        f"{directory / 'users.acl'}:/etc/valkey-users/users.acl:ro",
        IMAGE,
        "valkey-server",
        "--aclfile",
        "/etc/valkey-users/users.acl",
    )
    try:
        address = run("port", name, "6379/tcp").splitlines()[0]
        running = Server(docker, name, f"redis://{address}/0", passwords)
        for _ in range(600):
            if running.cli("probe", ["PING"]).startswith("PONG"):
                break
        else:
            raise RuntimeError(f"Valkey did not answer:\n{run('logs', name)}")
        yield running
    finally:
        run("rm", "--force", "--volumes", name)


def test_the_default_user_is_refused(server: Server) -> None:
    check_the_default_user_is_refused(server.cli)


def test_each_user_runs_what_it_may_and_is_refused_the_rest(server: Server) -> None:
    check_users(server.cli)


def _refusals(server: Server) -> list[dict[str, object]]:
    with redis.Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        server.url_for("inspect"), decode_responses=True
    ) as client:
        return client.acl_log()  # pyright: ignore[reportUnknownMemberType, reportReturnType]


def _submit(server: Server, job_id: str) -> None:
    """Write a job as the API writes it, as the user ``api``."""
    with redis.Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        server.url_for("api")
    ) as api:
        api.execute_command("UNWATCH")  # pyright: ignore[reportUnknownMemberType]
        api.set(f"slm-ocr:job:{job_id}:document", b"%PDF-1.7", ex=60)
        with api.pipeline(transaction=True) as pipeline:  # pyright: ignore[reportUnknownMemberType]
            pipeline.hset(
                f"slm-ocr:job:{job_id}",
                mapping={"status": "queued", "created_at": "2026-12-25T00:00:00.000Z"},
            )
            pipeline.expire(f"slm-ocr:job:{job_id}", 60)
            pipeline.xadd("slm-ocr:jobs", {"job_id": job_id})
            pipeline.execute()


async def _work(config: Config, server: Server) -> None:
    """Every call the worker makes of the store, which includes each script."""
    async with JobStore(config) as store:
        await store.ping()
        await store.ensure_group()
        _submit(server, "one")
        entry = await store.read_new("worker-1", block=1)
        assert entry is not None
        assert await store.deliveries("worker-1", entry.id) == 1
        assert await store.start("one", entry.id) == "running"
        assert await store.documents.get("one") == b"%PDF-1.7"
        assert await store.touch("worker-1", entry.id)
        assert await store.touch("worker-1", entry.id, count=1)
        assert await store.release("worker-1", entry.id, 0)
        taken = await store.reclaim("worker-2")
        assert taken is not None
        assert await store.finish("one", taken.id, "succeeded", b"{}") == "succeeded"
        _submit(server, "two")
        entry = await store.read_new("worker-1", block=1)
        assert entry is not None
        answer = await store.dead_letter(
            "worker-1", entry, DeadLetterReason.CRASHED, "it crashed"
        )
        assert answer == "dead_lettered"
        assert await store.dead_letter_type() == "stream"
        await store.delete_idle_consumers()


def test_the_workers_store_is_refused_nothing(server: Server) -> None:
    with redis.Redis.from_url(  # pyright: ignore[reportUnknownMemberType]
        server.url_for("inspect")
    ) as inspect:
        # A reset needs no more than the log itself.
        inspect.execute_command("ACL LOG RESET")  # pyright: ignore[reportUnknownMemberType]
    config = load_config(
        {
            "WORKER_REDIS_URL": server.url_for("worker"),
            "SLM_OCR_ENGINE_URL": "http://127.0.0.1:18000",
            "SLM_OCR_MODEL": "test/recogniser",
            "SLM_OCR_PROFILE": "glm-ocr",
        }
    )
    asyncio.run(_work(config, server))
    assert [(e["username"], e["object"]) for e in _refusals(server)] == []
