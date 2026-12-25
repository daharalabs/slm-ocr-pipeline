"""Calling ``parse_document`` through the SDK's MCP client, in this process."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
from mcp import Client
from mcp_types import CallToolResult, TextContent

from slm_ocr_mcp.server import build_server
from slm_ocr_mcp.settings import load_settings
from slm_ocr_mcp.target import Pacing

# The contract's fixtures, one of each accepted type.
DOCUMENTS = Path(__file__).resolve().parents[3] / "contracts" / "examples" / "documents"
# Polls fast enough for a test.
FAST = Pacing(first=0.05, growth=1.5, longest=0.2)


@dataclass
class Called:
    """What calls of the tool answered, and the progress each notified."""

    results: list[CallToolResult] = field(default_factory=list[CallToolResult])
    progress: list[tuple[float, str]] = field(default_factory=list[tuple[float, str]])


def texts(result: CallToolResult) -> list[str]:
    return [block.text for block in result.content if isinstance(block, TextContent)]


def call(
    env: Mapping[str, str],
    *calls: dict[str, Any],
    pacing: Pacing = FAST,
    before: Callable[[int], None] | None = None,
    **server: Any,
) -> Called:
    """Call ``parse_document`` once for each of ``calls``, its arguments, on one
    server."""
    called = Called()

    async def progress(
        progress: float, total: float | None, message: str | None
    ) -> None:
        called.progress.append((progress, message or ""))

    async def run() -> None:
        built = build_server(load_settings(env), pacing=pacing, **server)
        async with Client(built) as client:
            for number, arguments in enumerate(calls):
                if before is not None:
                    before(number)
                called.results.append(
                    await client.call_tool(
                        "parse_document", arguments, progress_callback=progress
                    )
                )

    anyio.run(run)
    return called
