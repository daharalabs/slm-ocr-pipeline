"""``slm-ocr-mcp`` started as an agent starts it, over stdio (C145): each
outcome of a job, the deadline, and what reaches standard output and standard
error."""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp_types import CallToolResult

from mcp_calls import DOCUMENTS, texts
from mcp_perimeter import Rule, perimeter
from mcp_targets import environment, memory
from slm_ocr_contract.outcomes import Outcome

KEY = "canary-gateway-key"


def command() -> str:
    """The console script of the environment the tests run in."""
    found = shutil.which("slm-ocr-mcp", path=str(Path(sys.executable).parent))
    assert found, "slm-ocr-mcp is not installed: run uv sync"
    return found


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    folder = tmp_path / "workspace"
    folder.mkdir()
    for name in ("one-page.pdf", "image.png", "image.jpg"):
        (folder / name).write_bytes((DOCUMENTS / name).read_bytes())
    return folder


@dataclass
class Session:
    results: list[CallToolResult] = field(default_factory=list[CallToolResult])
    progress: list[str] = field(default_factory=list[str])
    # What the server wrote to standard error.
    log: str = ""


def session(env: Mapping[str, str], log: Path, *files: str) -> Session:
    """Start the server, list its tools and call ``parse_document`` for each of
    ``files``."""
    done = Session()

    async def progress(
        progress: float, total: float | None, message: str | None
    ) -> None:
        done.progress.append(message or "")

    async def run() -> None:
        parameters = StdioServerParameters(command=command(), env=dict(env))
        with log.open("w", encoding="utf-8") as errlog:
            transport = stdio_client(parameters, errlog=errlog)
            async with Client(transport) as client:
                [tool] = (await client.list_tools()).tools
                assert tool.name == "parse_document"
                for file_path in files:
                    done.results.append(
                        await client.call_tool(
                            "parse_document",
                            {"file_path": file_path},
                            progress_callback=progress,
                        )
                    )

    anyio.run(run)
    done.log = log.read_text(encoding="utf-8")
    return done


@pytest.mark.parametrize("outcome", ["succeeded", "partial", "failed"])
def test_each_outcome_of_a_job_slower_than_the_first_poll(
    workspace: Path, tmp_path: Path, outcome: Outcome
) -> None:
    with memory(outcome, delay_before_end=1.5) as target:
        env = environment(str(workspace), target.url)
        done = session(env, tmp_path / "log", "one-page.pdf")

        [job_id] = target.app.state.jobs
    [result] = done.results
    assert result.is_error is (outcome == "failed")
    assert job_id in texts(result)[0]
    if outcome != "failed":
        assert f"Status: {outcome}" in texts(result)[0]
        assert texts(result)[1]
    assert any(f"job {job_id} is " in message for message in done.progress)


def test_each_accepted_type_returns_its_markdown(
    workspace: Path, tmp_path: Path
) -> None:
    files = ("one-page.pdf", "image.png", "image.jpg")
    with memory() as target:
        env = environment(str(workspace), target.url)
        done = session(env, tmp_path / "log", *files)

        jobs = list(target.app.state.jobs)
    assert len(jobs) == len(files)
    for job_id, result in zip(jobs, done.results, strict=True):
        assert not result.is_error
        assert job_id in texts(result)[0]
        assert texts(result)[1]


def test_a_deadline_shorter_than_the_job_is_continued_by_the_next_call(
    workspace: Path, tmp_path: Path
) -> None:
    with memory(delay_before_end=2.5) as target:
        env = environment(str(workspace), target.url, TIMEOUT="2")
        done = session(env, tmp_path / "log", "one-page.pdf", "one-page.pdf")

        [job_id] = target.app.state.jobs
    first, second = done.results
    assert first.is_error
    assert texts(first)[0].startswith(f"Job {job_id} had not finished after 2 s: ")
    assert not second.is_error
    assert job_id in texts(second)[0]


def test_no_credential_reaches_a_result_or_standard_error(
    workspace: Path, tmp_path: Path
) -> None:
    body = {"code": "unreadable_document", "detail": f"sent Bearer {KEY}"}
    with (
        memory() as target,
        perimeter(target.url, {"Authorization": f"Bearer {KEY}"}) as stand_in,
    ):
        stand_in.rules += [
            Rule("POST", status=429),
            Rule("POST", status=422, body=body),
            Rule("GET", status=401),
        ]
        env = environment(str(workspace), stand_in.url, AUTH="gateway", API_KEY=KEY)
        done = session(
            env,
            tmp_path / "log",
            "one-page.pdf",
            "image.png",
            "image.png",
            "../outside.pdf",
        )

    assert [result.is_error for result in done.results] == [True, True, False, True]
    written = [text for result in done.results for text in texts(result)]
    for text in [*written, *done.progress, done.log]:
        assert "canary" not in text
    # The log is written to, and holds the job's ID.
    assert "submitted" in done.log


def test_standard_output_carries_the_protocol_alone(workspace: Path) -> None:
    def message(number: int | None, method: str, params: dict[str, Any]) -> str:
        sent: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if number is not None:
            sent["id"] = number
        return json.dumps(sent) + "\n"

    opening = message(
        1,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    )
    calls = message(None, "notifications/initialized", {}) + message(
        2,
        "tools/call",
        {"name": "parse_document", "arguments": {"file_path": "one-page.pdf"}},
    )
    with memory() as target:
        env = environment(str(workspace), target.url)
        with subprocess.Popen(  # noqa: S603 - the package's own script
            [command()],
            env={**os.environ, **env},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
        ) as server:
            assert server.stdin
            assert server.stdout
            server.stdin.write(opening)
            server.stdin.flush()
            answers = [server.stdout.readline()]
            server.stdin.write(calls)
            server.stdin.flush()
            answers.append(server.stdout.readline())
            rest, log = server.communicate(timeout=30)

    lines = [*answers, *rest.splitlines()]
    assert [json.loads(line)["id"] for line in lines] == [1, 2]
    assert all(json.loads(line)["jsonrpc"] == "2.0" for line in lines)
    assert json.loads(lines[1])["result"]["isError"] is False
    assert "submitted" in log
    assert server.returncode == 0


@pytest.mark.parametrize(
    ("changed", "variable"),
    [
        ({"WORKSPACE": "."}, "SLM_OCR_MCP_WORKSPACE"),
        ({"URL": "http://api.example.com"}, "SLM_OCR_MCP_URL"),
        ({"URL": "https://api.example.com"}, "SLM_OCR_MCP_AUTH"),
    ],
)
def test_a_wrong_setting_stops_the_server_with_a_message_naming_it(
    workspace: Path, changed: dict[str, str], variable: str
) -> None:
    env = {**environment(str(workspace), "http://127.0.0.1:9")}
    env |= {f"SLM_OCR_MCP_{name}": value for name, value in changed.items()}

    done = subprocess.run(  # noqa: S603 - the package's own script
        [command()],
        env={**os.environ, **env},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )

    assert done.returncode == 2
    assert done.stdout == ""
    assert done.stderr.startswith(f"slm-ocr-mcp: {variable}")
