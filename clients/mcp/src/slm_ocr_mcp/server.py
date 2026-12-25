"""The MCP server and its one tool, ``parse_document``.

The server keeps, for its lifetime, the job of each call that did not finish, by
the SHA-256 of the document, so that the same call continues the job in place of
submitting the document again (C141). One server has one target.
"""

import hashlib
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from importlib.metadata import version
from typing import Any

import anyio
import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult, TextContent

from slm_ocr_mcp.redaction import redact
from slm_ocr_mcp.refusal import RefusedError
from slm_ocr_mcp.rendering import render
from slm_ocr_mcp.settings import Settings
from slm_ocr_mcp.target import (
    Call,
    Deadline,
    JobOverError,
    Limits,
    Pacing,
    TargetError,
)

_log = logging.getLogger("slm_ocr_mcp")

_DESCRIPTION = """\
Parse a PDF, PNG or JPEG in the workspace folder into Markdown.

file_path is relative to the workspace; a file outside it, of another type or
over 10 MiB is refused. The answer is a summary (job ID, status, pages,
elements), then the document's Markdown and, with include_elements, its
elements as JSON: each with its type, page, bounding box and text. A call waits
while a target that was idle starts. If it gives up with a job ID, call it
again with the same file to continue that job.
"""


class _Parser:
    """The calls of one server."""

    def __init__(
        self,
        settings: Settings,
        limits: Limits,
        pacing: Pacing,
        transport: httpx.AsyncBaseTransport | None,
    ) -> None:
        self._settings = settings
        self._limits = limits
        self._pacing = pacing
        self._transport = transport
        # The unfinished job of each document, and who may submit it.
        self._jobs: dict[str, str] = {}
        self._locks: dict[str, anyio.Lock] = {}

    async def parse(
        self,
        document: bytes,
        include_elements: bool,
        report: Callable[[float, str], Awaitable[None]],
    ) -> list[str]:
        settings = self._settings
        deadline = Deadline(settings.timeout)

        async def progress(message: str) -> None:
            await report(deadline.elapsed(), redact(message, settings.secrets))

        async with httpx.AsyncClient(
            headers={
                "User-Agent": f"slm-ocr-mcp/{version('slm-ocr-mcp')}",
                **settings.headers,
            },
            verify=settings.ssl_context or True,
            trust_env=settings.trust_env,
            transport=self._transport,
        ) as client:
            call = Call(
                client,
                settings.url,
                limits=self._limits,
                pacing=self._pacing,
                deadline=deadline,
                report=progress,
                secrets=settings.secrets,
            )
            key = hashlib.sha256(document).hexdigest()
            async with self._locks.setdefault(key, anyio.Lock()):
                job_id = self._jobs.get(key)
                continued = job_id is not None
                if job_id is None:
                    job_id = await call.submit(document)
                    self._jobs[key] = job_id
                    _log.info("job %s: submitted", job_id)
            try:
                status = await call.finished(job_id, continued=continued)
                result = await call.result(job_id)
            except JobOverError:
                self._forget(key, job_id)
                raise
            # Forgotten only once it can be returned: a result the tool cannot
            # read leaves the job, so that another call makes no second one.
            answer = render(
                job_id,
                status,
                result,
                include_elements=include_elements,
                max_chars=settings.max_chars,
                secrets=settings.secrets,
            )
            self._forget(key, job_id)
            _log.info("job %s: %s", job_id, status)
            return answer

    def _forget(self, key: str, job_id: str) -> None:
        if self._jobs.get(key) == job_id:
            del self._jobs[key]


def build_server(
    settings: Settings,
    *,
    limits: Limits | None = None,
    pacing: Pacing | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> MCPServer:
    """The server for ``settings``. ``limits``, ``pacing`` and ``transport`` are
    for the tests: the defaults are what the server runs with."""
    server = MCPServer(
        "slm-ocr-mcp",
        version=version("slm-ocr-mcp"),
        # The command sets up the logging: the SDK's would log every request's
        # URL through the HTTP client.
        log_level=None,
    )
    parser = _Parser(settings, limits or Limits(), pacing or Pacing(), transport)

    def answer(texts: list[str], *, failed: bool = False) -> CallToolResult:
        return CallToolResult(
            content=[
                TextContent(type="text", text=redact(text, settings.secrets))
                for text in texts
            ],
            is_error=failed,
        )

    @server.tool(
        name="parse_document", description=_DESCRIPTION, structured_output=False
    )
    async def parse_document(
        file_path: str,
        context: Context[Any, Any],
        include_elements: bool = False,
    ) -> CallToolResult:
        async def report(elapsed: float, message: str) -> None:
            await context.report_progress(elapsed, message=message)

        try:
            document = await anyio.to_thread.run_sync(
                partial(settings.workspace.read, file_path, secrets=settings.secrets)
            )
            return answer(await parser.parse(document, include_elements, report))
        except (RefusedError, TargetError) as error:
            _log.warning("%s", error)
            return answer([str(error)], failed=True)

    return server
