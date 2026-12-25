"""The authentication modes, the perimeter's refusals, what is sent again and
what is not, and that no credential comes back (C141, C143), against a stand-in
for each target's perimeter."""

import datetime
import ipaddress
import logging
import socket
import ssl
from collections.abc import Iterator, Mapping
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from mcp import Client
from mcp_types import CallToolResult

from mcp_calls import DOCUMENTS, FAST, Called, call, texts
from mcp_perimeter import Perimeter, Rule, perimeter
from mcp_targets import Memory, environment, memory, serving
from slm_ocr_contract.memory.app import create_app
from slm_ocr_mcp.server import build_server
from slm_ocr_mcp.settings import load_settings
from slm_ocr_mcp.target import Limits, Pacing

KEY = "canary-gateway-key"
MODAL_KEY = "canary-modal-id"
MODAL_SECRET = "canary-modal-secret"  # noqa: S105 - not a secret
CANARIES = (KEY, MODAL_KEY, MODAL_SECRET)

# Each mode: what the server is told, and what it must then send.
MODES: dict[str, tuple[dict[str, str], dict[str, str]]] = {
    "gateway": (
        {"AUTH": "gateway", "API_KEY": KEY},
        {"authorization": f"Bearer {KEY}"},
    ),
    "modal": (
        {"AUTH": "modal", "MODAL_KEY": MODAL_KEY, "MODAL_SECRET": MODAL_SECRET},
        {"modal-key": MODAL_KEY, "modal-secret": MODAL_SECRET},
    ),
    "none": ({"AUTH": "none"}, {}),
}
UNAVAILABLE = {"title": "x", "status": 503, "code": "service_unavailable"}


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    (tmp_path / "one-page.pdf").write_bytes((DOCUMENTS / "one-page.pdf").read_bytes())
    return tmp_path


@pytest.fixture
def target() -> Iterator[Memory]:
    with memory() as served:
        yield served


@pytest.fixture
def gateway(target: Memory) -> Iterator[Perimeter]:
    with perimeter(target.url, {"Authorization": f"Bearer {KEY}"}) as stand_in:
        yield stand_in


def settings(workspace: Path, url: str, **changed: str) -> Mapping[str, str]:
    mode, _ = MODES["gateway"]
    return environment(str(workspace), url, **{**mode, **changed})


def parse(
    workspace: Path,
    stand_in: Perimeter,
    *,
    times: int = 1,
    env: Mapping[str, str] | None = None,
    **server: Any,
) -> Called:
    """``times`` calls of the tool through ``stand_in``, none of whose answers
    holds a credential."""
    called = call(
        env or settings(workspace, stand_in.url),
        *([{"file_path": "one-page.pdf"}] * times),
        **server,
    )
    for answer in called.results:
        assert_no_canary(*texts(answer))
    assert_no_canary(*(message for _, message in called.progress))
    return called


def assert_no_canary(*written: str) -> None:
    for text in written:
        for canary in CANARIES:
            assert canary not in text


def error(result: CallToolResult) -> str:
    assert result.is_error
    [message] = texts(result)
    return message


@pytest.mark.parametrize("mode", MODES)
def test_each_mode_sends_exactly_its_headers(
    workspace: Path, target: Memory, mode: str
) -> None:
    told, sent = MODES[mode]
    with perimeter(target.url, sent) as stand_in:
        env = environment(str(workspace), stand_in.url, **told)
        [result] = parse(workspace, stand_in, env=env).results

    assert not result.is_error
    # The submission, the read of the job and the read of the result.
    assert len(stand_in.requests) >= 3
    for request in stand_in.requests:
        assert request.credentials == sent


def test_a_refused_credential_is_an_error_that_names_the_perimeter(
    workspace: Path, gateway: Perimeter, target: Memory
) -> None:
    env = settings(workspace, gateway.url, API_KEY="canary-wrong-key")

    [result] = parse(workspace, gateway, env=env).results

    assert error(result) == (
        "The target's perimeter refused the credentials (401). Check "
        "SLM_OCR_MCP_AUTH and the credential it sends. No job was made."
    )
    assert len(gateway.requests) == 1
    assert target.jobs == 0


@pytest.mark.parametrize(
    "rule",
    [
        Rule("POST", status=429, times=2),
        Rule("POST", status=429, headers={"retry-after": "0"}),
        Rule("POST", status=503, body=UNAVAILABLE, times=2),
    ],
    ids=["429", "429-retry-after", "503"],
)
def test_a_submission_that_made_no_job_is_sent_again(
    workspace: Path, gateway: Perimeter, target: Memory, rule: Rule
) -> None:
    attempts = rule.times + 1
    gateway.rules.append(rule)

    called = parse(workspace, gateway)

    assert not called.results[0].is_error
    assert len(gateway.made("POST")) == attempts
    assert target.jobs == 1
    assert any("submitting again" in message for _, message in called.progress)


def test_a_submission_waits_the_time_a_429_asks_for(
    workspace: Path, gateway: Perimeter
) -> None:
    gateway.rules.append(Rule("POST", status=429, headers={"retry-after": "1"}))

    async def run() -> float:
        built = build_server(
            load_settings(settings(workspace, gateway.url)), pacing=FAST
        )
        async with Client(built) as client:
            started = anyio.current_time()
            result = await client.call_tool(
                "parse_document", {"file_path": "one-page.pdf"}
            )
            assert not result.is_error
            return anyio.current_time() - started

    assert anyio.run(run) >= 1


@pytest.mark.parametrize(
    ("retry_after", "asked"),
    [
        ("3600", True),
        (
            format_datetime(
                datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
            ),
            True,
        ),
        # Neither is a time, so the deadline passes with back-off.
        ("soon", False),
        ("", False),
    ],
)
def test_a_429_past_the_deadline_is_an_error_that_names_it(
    workspace: Path,
    gateway: Perimeter,
    target: Memory,
    retry_after: str,
    asked: bool,
) -> None:
    gateway.rules.append(
        Rule("POST", status=429, headers={"retry-after": retry_after}, times=1000)
    )
    env = settings(workspace, gateway.url, TIMEOUT="0.4")

    [result] = parse(workspace, gateway, env=env).results

    assert error(result) == (
        "The document was not submitted, and no job was made: the perimeter limits "
        "the rate of requests (429), and the deadline of 0.4 s leaves no time to "
        "try again."
    )
    assert (len(gateway.requests) == 1) is asked
    assert target.jobs == 0


# What the tool says once an attempt was answered 503.
MAY_EXIST = (
    "A job may have been made on the target, since an answer of 503 does not show "
    "that none was."
)


def test_a_503_until_the_deadline_leaves_the_outcome_unknown(
    workspace: Path, gateway: Perimeter
) -> None:
    gateway.rules.append(Rule("POST", status=503, body=UNAVAILABLE, times=1000))
    env = settings(workspace, gateway.url, TIMEOUT="0.4")

    [result] = parse(workspace, gateway, env=env).results

    assert error(result) == (
        "The submission's outcome is unknown: the target cannot take a document "
        "now (503), and the deadline of 0.4 s leaves no time to try again. "
        f"{MAY_EXIST} Calling parse_document again submits the document anew."
    )


@pytest.mark.parametrize(
    ("then", "answer"),
    [
        (
            Rule("POST", status=422, body={"code": "unreadable_document"}),
            "The target refused the document (422): unreadable_document.",
        ),
        (
            Rule("POST", status=401),
            "The target's perimeter refused the credentials (401). Check "
            "SLM_OCR_MCP_AUTH and the credential it sends.",
        ),
        (
            Rule("POST", status=404),
            "The submission was answered 404: SLM_OCR_MCP_URL may not be the "
            "target's base URL.",
        ),
    ],
    ids=["422", "401", "404"],
)
def test_a_refusal_after_a_503_does_not_say_that_no_job_was_made(
    workspace: Path, gateway: Perimeter, then: Rule, answer: str
) -> None:
    gateway.rules += [Rule("POST", status=503, body=UNAVAILABLE), then]

    [result] = parse(workspace, gateway).results

    assert error(result) == f"{answer} {MAY_EXIST}"


@pytest.mark.parametrize(
    "rule",
    [
        Rule("POST", status=500, body={"code": "internal_error"}),
        Rule("POST", status=502),
        Rule("POST", status=504),
        # A proxy's own 503 may follow a request that reached the target.
        Rule("POST", status=503, body=b"upstream connect error"),
        Rule("POST", status=303, headers={"location": "/elsewhere"}),
        Rule("POST", status=200, body={}),
        Rule("POST", status=202, body={"job_id": "../admin"}),
        Rule("POST", status=202, body=[]),
    ],
    ids=["500", "502", "504", "503", "303", "200", "bad-id", "no-id"],
)
def test_a_submission_whose_outcome_is_unknown_is_not_sent_again(
    workspace: Path, gateway: Perimeter, rule: Rule
) -> None:
    gateway.rules.append(rule)

    [result] = parse(workspace, gateway).results

    message = error(result)
    assert message.startswith("The submission's outcome is unknown (")
    assert "a job may exist" in message
    assert len(gateway.requests) == 1


def test_a_submission_whose_answer_is_lost_is_not_sent_again(
    workspace: Path, gateway: Perimeter, target: Memory
) -> None:
    gateway.rules.append(Rule("POST", lose=True))

    [result] = parse(workspace, gateway).results

    assert "outcome is unknown (" in error(result)
    assert "a job may exist" in error(result)
    assert len(gateway.made("POST")) == 1
    # The job that was made, and no other.
    assert target.jobs == 1


def test_a_submission_answered_past_the_read_limit_is_not_sent_again(
    workspace: Path, gateway: Perimeter, target: Memory
) -> None:
    gateway.rules.append(Rule("POST", delay=1.0))

    [result] = parse(workspace, gateway, limits=Limits(submission_read=0.2)).results

    assert "outcome is unknown (ReadTimeout): a job may exist" in error(result)
    assert len(gateway.made("POST")) == 1
    assert target.jobs == 1


def test_a_submission_answered_a_byte_at_a_time_is_given_up(
    workspace: Path, gateway: Perimeter, target: Memory
) -> None:
    # Each byte is within the read limit, and the whole answer is not.
    gateway.rules.append(Rule("POST", drip=0.2))
    limits = Limits(submission_read=1.0, submission_total=1.0)

    async def run() -> tuple[CallToolResult, float]:
        built = build_server(
            load_settings(settings(workspace, gateway.url)), limits=limits
        )
        async with Client(built) as client:
            started = anyio.current_time()
            result = await client.call_tool(
                "parse_document", {"file_path": "one-page.pdf"}
            )
            return result, anyio.current_time() - started

    result, taken = anyio.run(run)

    assert error(result).startswith(
        "The submission's outcome is unknown (no whole answer within 1 s): a job "
        "may exist on the target"
    )
    assert taken < 5
    assert len(gateway.made("POST")) == 1
    assert target.jobs == 1


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (
            422,
            {"code": "unreadable_document", "detail": f"seen {KEY}\non line two"},
            "The target refused the document (422): unreadable_document: seen "
            "[redacted] on line two. No job was made.",
        ),
        (400, b"not JSON", "The target refused the document (400). No job was made."),
        (
            404,
            {},
            "The submission was answered 404: SLM_OCR_MCP_URL may not be the "
            "target's base URL.",
        ),
    ],
)
def test_a_refused_document_is_an_error_with_the_targets_reason(
    workspace: Path, gateway: Perimeter, status: int, body: object, message: str
) -> None:
    gateway.rules.append(Rule("POST", status=status, body=body))

    [result] = parse(workspace, gateway).results

    assert error(result) == message
    assert len(gateway.requests) == 1


@pytest.mark.parametrize("status", [429, 502, 503, 504])
@pytest.mark.parametrize("read", ["", "/result"])
def test_a_read_is_repeated_on_what_may_pass(
    workspace: Path,
    gateway: Perimeter,
    target: Memory,
    status: int,
    read: str,
) -> None:
    rule = Rule("GET", suffix=read, status=status, times=2)
    gateway.rules.append(rule)

    [result] = parse(workspace, gateway).results

    assert not result.is_error
    assert rule.times == 0
    assert target.jobs == 1


def test_a_read_that_is_lost_or_late_is_repeated(
    workspace: Path, gateway: Perimeter
) -> None:
    lost, late = Rule("GET", lose=True), Rule("GET", delay=0.6)
    gateway.rules += [lost, late]

    [result] = parse(workspace, gateway, limits=Limits(read=0.2)).results

    assert not result.is_error
    assert (lost.times, late.times) == (0, 0)


def test_a_read_waits_the_time_a_429_asks_for(
    workspace: Path, gateway: Perimeter
) -> None:
    rule = Rule("GET", status=429, headers={"retry-after": "0"})
    gateway.rules.append(rule)

    [result] = parse(workspace, gateway).results

    assert not result.is_error
    assert rule.times == 0


def test_an_answer_that_cannot_be_decoded_is_an_error(
    workspace: Path, gateway: Perimeter, target: Memory
) -> None:
    gateway.rules.append(
        Rule("GET", status=200, body=b"not gzip", headers={"content-encoding": "gzip"})
    )

    [result] = parse(workspace, gateway).results

    [job_id] = target.app.state.jobs
    assert error(result) == f"A read of job {job_id} failed: DecodingError."


def test_a_result_that_is_not_ready_is_read_again(
    workspace: Path, gateway: Perimeter
) -> None:
    rule = Rule("GET", suffix="/result", status=409, body={"code": "job_not_finished"})
    gateway.rules.append(rule)

    [result] = parse(workspace, gateway).results

    assert not result.is_error
    assert rule.times == 0


@pytest.mark.parametrize(
    "rule",
    [
        Rule("GET", status=503, times=1000),
        Rule("GET", status=429, headers={"retry-after": "3600"}, times=1000),
        Rule("GET", delay=2.0, times=1000),
    ],
    ids=["503", "retry-after", "no-answer"],
)
def test_reads_that_fail_until_the_deadline_give_the_job_id(
    workspace: Path, gateway: Perimeter, target: Memory, rule: Rule
) -> None:
    gateway.rules.append(rule)
    env = settings(workspace, gateway.url, TIMEOUT="0.5")

    [result] = parse(workspace, gateway, env=env).results

    [job_id] = target.app.state.jobs
    message = error(result)
    assert message.startswith(f"Job {job_id} had not finished after 0.5 s: ")
    assert "call parse_document again with the same file" in message


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        (
            Rule("GET", status=401),
            "The target's perimeter refused the credentials (401). Check "
            "SLM_OCR_MCP_AUTH and the credential it sends. Job {job} was made.",
        ),
        (
            Rule("GET", status=403),
            "The target's perimeter refused the credentials (403). Check "
            "SLM_OCR_MCP_AUTH and the credential it sends. Job {job} was made.",
        ),
        (
            Rule("GET", status=500, body={"code": "internal_error"}),
            "A read of job {job} was answered 500: internal_error.",
        ),
        (Rule("GET", status=404), "A read of job {job} was answered 404."),
        (
            Rule("GET", status=200, body={"status": "paused"}),
            "Job {job} has a status the tool does not know.",
        ),
    ],
    ids=["401", "403", "500", "404", "unknown-status"],
)
def test_a_read_that_cannot_be_repeated_keeps_the_job_for_the_next_call(
    workspace: Path, gateway: Perimeter, target: Memory, rule: Rule, message: str
) -> None:
    gateway.rules.append(rule)

    first, second = parse(workspace, gateway, times=2).results

    [job_id] = target.app.state.jobs
    assert error(first) == message.format(job=job_id)
    assert not second.is_error
    assert len(gateway.made("POST")) == 1


@pytest.mark.parametrize(
    ("rule", "message"),
    [
        (
            Rule("GET", status=404, body={"code": "job_not_found"}),
            "is not on the target any more (job_not_found)",
        ),
        (
            Rule("GET", suffix="/result", status=409, body={"code": "job_failed"}),
            "failed, so it has no result",
        ),
        (
            Rule(
                "GET",
                status=200,
                body={"status": "failed", "error": {"message": f"sent {KEY}"}},
            ),
            "failed: : sent [redacted]",
        ),
        (Rule("GET", status=200, body={"status": "failed"}), "failed: : "),
    ],
    ids=["expired", "no-result", "failed", "failed-without-error"],
)
def test_a_job_that_is_over_is_forgotten(
    workspace: Path, gateway: Perimeter, rule: Rule, message: str
) -> None:
    gateway.rules.append(rule)

    first, second = parse(workspace, gateway, times=2).results

    assert message in error(first)
    assert not second.is_error
    assert len(gateway.made("POST")) == 2


@pytest.mark.parametrize(
    "body",
    [
        b"not JSON",
        {"markdown": "x", "pages": [], "elements": ["x"]},
        {"markdown": 1, "pages": [], "elements": []},
        {"markdown": "x", "elements": []},
    ],
)
def test_a_result_the_tool_cannot_read_is_an_error(
    workspace: Path, gateway: Perimeter, body: object
) -> None:
    gateway.rules.append(Rule("GET", suffix="/result", status=200, body=body))

    first, second = parse(workspace, gateway, times=2).results

    assert error(first) == "The target's result is not one the tool can read."
    # The job is kept: the next call reads its result again.
    assert not second.is_error
    assert len(gateway.made("POST")) == 1


def test_a_credential_in_a_document_is_not_returned(
    workspace: Path, gateway: Perimeter
) -> None:
    body: dict[str, object] = {"markdown": f"key: {KEY}", "pages": [], "elements": []}
    gateway.rules.append(Rule("GET", suffix="/result", status=200, body=body))

    [result] = parse(workspace, gateway).results

    assert texts(result)[1] == "key: [redacted]"


@pytest.mark.parametrize("content", [b"%PDF-".ljust(10 * 1024 * 1024 + 1), b"GIF89a"])
def test_a_file_too_large_or_of_another_type_is_refused_before_any_request(
    workspace: Path, gateway: Perimeter, content: bytes
) -> None:
    (workspace / "one-page.pdf").write_bytes(content)

    [result] = parse(workspace, gateway).results

    assert result.is_error
    assert gateway.requests == []


class _Recording(httpx.AsyncHTTPTransport):
    """What each request was sent with."""

    def __init__(self) -> None:
        super().__init__(trust_env=False)
        self.sent: list[tuple[str, object]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.sent.append((request.method, request.extensions["timeout"]))
        return await super().handle_async_request(request)


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_nothing_for_this_machine_is_sent_to_the_environments_proxy(
    workspace: Path,
    target: Memory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scheme: str,
) -> None:
    authority, context = _authority(tmp_path)
    tls = context if scheme == "https" else None
    changed = {"CA_FILE": str(authority)} if tls else {}
    # A proxy that only listens: a connection to it waits to be accepted.
    with socket.create_server(("127.0.0.1", 0)) as proxy:
        address = f"http://127.0.0.1:{proxy.getsockname()[1]}"
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, address)
            monkeypatch.setenv(name.lower(), address)
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        with perimeter(target.url, MODES["gateway"][1], tls=tls) as stand_in:
            env = settings(workspace, stand_in.url, **changed)
            [result] = parse(
                workspace,
                stand_in,
                env=env,
                limits=Limits(connect=2.0, submission_read=2.0, read=2.0),
            ).results

        proxy.settimeout(0)
        with pytest.raises(BlockingIOError):
            proxy.accept()
    assert not result.is_error


def test_each_request_has_its_time_limits(workspace: Path, gateway: Perimeter) -> None:
    transport = _Recording()

    parse(workspace, gateway, transport=transport)

    limits = {"connect": 10.0, "pool": 10.0, "write": 30.0}
    assert transport.sent[0] == ("POST", {**limits, "read": 75.0})
    assert transport.sent[1:]
    for sent in transport.sent[1:]:
        assert sent == ("GET", {**limits, "read": 30.0})


def test_the_pauses_start_at_one_second_and_grow_by_half_to_ten() -> None:
    pauses = Pacing().pauses()

    assert [next(pauses) for _ in range(8)] == [
        1.0,
        1.5,
        2.25,
        3.375,
        5.0625,
        7.59375,
        10.0,
        10.0,
    ]


def test_a_submission_refused_at_connect_is_sent_again_and_makes_one_job(
    workspace: Path,
) -> None:
    # A port that nothing listens on, so that the first connection is refused.
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    app = create_app()
    messages: list[str] = []
    refused = anyio.Event()

    async def progress(
        progress: float, total: float | None, message: str | None
    ) -> None:
        messages.append(message or "")
        refused.set()

    async def run() -> CallToolResult:
        built = build_server(
            load_settings(environment(str(workspace), url)),
            pacing=Pacing(first=1.0, longest=1.0),
        )
        results: list[CallToolResult] = []
        async with Client(built) as client, anyio.create_task_group() as group:

            async def one() -> None:
                results.append(
                    await client.call_tool(
                        "parse_document",
                        {"file_path": "one-page.pdf"},
                        progress_callback=progress,
                    )
                )

            group.start_soon(one)
            await refused.wait()
            # Listens, and serves, from here on.
            with serving(app, socket.create_server(("127.0.0.1", port))):
                while not results:
                    await anyio.sleep(0.05)
        return results[0]

    result = anyio.run(run)

    assert messages[0] == "the target could not be reached; submitting again"
    assert not result.is_error
    assert len(app.state.jobs) == 1


def test_a_cancelled_call_stops_polling_and_keeps_its_job(workspace: Path) -> None:
    async def run(url: str, stand_in: Perimeter) -> None:
        built = build_server(load_settings(settings(workspace, url)), pacing=FAST)
        async with Client(built) as client:
            waiting = anyio.CancelScope()

            async def cancelled() -> None:
                with waiting:
                    await client.call_tool(
                        "parse_document", {"file_path": "one-page.pdf"}
                    )

            async with anyio.create_task_group() as group:
                group.start_soon(cancelled)
                # Cancelled while the submission waits for its answer: only
                # once the target has it.
                with anyio.fail_after(10):
                    while not stand_in.made("POST"):
                        await anyio.sleep(0.01)
                waiting.cancel()
            seen = len(stand_in.requests)
            await anyio.sleep(0.5)
            assert len(stand_in.requests) == seen
            result = await client.call_tool(
                "parse_document", {"file_path": "one-page.pdf"}
            )
            assert not result.is_error

    with memory(delay_before_end=1.0) as target:
        with perimeter(target.url) as stand_in:
            stand_in.rules.append(Rule("POST", delay=1.0))
            anyio.run(run, stand_in.url, stand_in)

            assert len(stand_in.made("POST")) == 1
        assert target.jobs == 1


def _authority(folder: Path) -> tuple[Path, ssl.SSLContext]:
    """A certificate authority of the test's own, and a server's context with a
    certificate it signed for the loopback address."""
    now = datetime.datetime.now(datetime.UTC)
    day = datetime.timedelta(days=1)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test authority")])
    certificates: list[x509.Certificate] = []
    for subject, public_key, is_ca in (
        (name, ca_key.public_key(), True),
        (x509.Name([]), key.public_key(), False),
    ):
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(name)
            .public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - day)
            .not_valid_after(now + day)
            .add_extension(x509.BasicConstraints(is_ca, None), critical=True)
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                critical=False,
            )
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=is_ca,
                    crl_sign=is_ca,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
        )
        if not is_ca:
            address = x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
            builder = builder.add_extension(
                x509.SubjectAlternativeName([address]), critical=True
            ).add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
            )
        certificates.append(builder.sign(ca_key, hashes.SHA256()))
    authority, certificate = certificates
    pem = serialization.Encoding.PEM
    (folder / "ca.pem").write_bytes(authority.public_bytes(pem))
    (folder / "server.pem").write_bytes(
        certificate.public_bytes(pem)
        + key.private_bytes(
            pem,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "server.pem")
    return folder / "ca.pem", context


def test_a_private_certificate_authority_is_trusted_only_when_named(
    workspace: Path, target: Memory, tmp_path: Path
) -> None:
    authority, context = _authority(tmp_path)
    sent = MODES["gateway"][1]
    with perimeter(target.url, sent, tls=context) as stand_in:
        untrusted = settings(workspace, stand_in.url)
        [refused] = parse(workspace, stand_in, env=untrusted).results
        assert stand_in.requests == []
        trusted = settings(workspace, stand_in.url, CA_FILE=str(authority))
        [result] = parse(workspace, stand_in, env=trusted).results

    assert error(refused) == (
        "The target's certificate could not be verified. For a private certificate "
        "authority, set SLM_OCR_MCP_CA_FILE."
    )
    assert not result.is_error


def test_no_credential_reaches_the_log(
    workspace: Path, gateway: Perimeter, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    body = {"code": "unreadable_document", "detail": "a detail"}
    gateway.rules.append(Rule("POST", status=422, body=body))

    parse(workspace, gateway, times=2)

    assert "job" in caplog.text
    assert_no_canary(caplog.text)


# A key with what JSON and ``repr`` write differently.
AWKWARD = 'canary-"quoted\\slashed-key-0123456789'


def _cut_case(
    where: str,
) -> tuple[list[Rule], dict[str, str], dict[str, Any]]:
    """The stand-in's rules, the settings and the call's arguments that put
    ``AWKWARD`` where the tool cuts or serialises a target's text."""
    arguments: dict[str, Any] = {"file_path": "one-page.pdf"}
    across = "d" * 480 + AWKWARD
    result: dict[str, object] = {"markdown": "", "pages": [], "elements": []}
    if where == "markdown-cap":
        result["markdown"] = "x" * 80 + AWKWARD + " tail"
        rule = Rule("GET", suffix="/result", status=200, body=result)
        return [rule], {"MAX_CHARS": "110"}, arguments
    if where == "refusal":
        body = {"code": across, "detail": across}
        return [Rule("POST", status=422, body=body)], {}, arguments
    if where == "failed-job":
        failed = {"status": "failed", "error": {"code": across, "message": across}}
        return [Rule("GET", status=200, body=failed)], {}, arguments
    if where == "failed-read":
        body = {"code": across}
        return [Rule("GET", status=500, body=body)], {}, arguments
    element = {
        "id": AWKWARD,
        "page": AWKWARD,
        "status": "failed",
        AWKWARD: [{"markdown": AWKWARD}],
    }
    result["elements"] = [element]
    rule = Rule("GET", suffix="/result", status=200, body=result)
    return [rule], {}, {**arguments, "include_elements": True}


@pytest.mark.parametrize(
    "where", ["markdown-cap", "refusal", "failed-job", "failed-read", "elements"]
)
def test_no_part_of_a_credential_is_returned_however_it_is_cut_or_written(
    workspace: Path, target: Memory, caplog: pytest.LogCaptureFixture, where: str
) -> None:
    caplog.set_level(logging.INFO)
    rules, changed, arguments = _cut_case(where)
    with perimeter(target.url, {"Authorization": f"Bearer {AWKWARD}"}) as stand_in:
        stand_in.rules += rules
        env = settings(workspace, stand_in.url, API_KEY=AWKWARD, **changed)
        [result] = call(env, arguments).results

    answered = "\n".join(texts(result))
    # No answer holds even the key's first word.
    assert "canary" not in answered
    assert "canary" not in caplog.text
    assert "[red" in answered


def test_a_credential_in_a_path_is_not_returned_when_the_path_is_shown_escaped(
    workspace: Path, gateway: Perimeter
) -> None:
    env = settings(workspace, gateway.url, API_KEY=AWKWARD)

    [result] = call(env, {"file_path": f"{AWKWARD}\n.pdf"}).results

    # Windows says why it takes no file by such a name; POSIX, that none is there.
    assert error(result).startswith(r"'[redacted]\n.pdf'")
    assert "canary" not in error(result)
