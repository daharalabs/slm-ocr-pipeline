"""The **checker**, ``slm-ocr-check-document``: it judges one **document** and
exits.

The API runs it in a process of its own for every submission (C36 and C37 of the
milestone 7 breakdown, ``docs/api.md``). It reads the document on standard input,
opens it with the pipeline's own ``open_document``, so that the API and the
pipeline give one verdict, and writes one JSON object, the verdict, to standard
output:

    {"verdict": "accepted", "pages": 2}
    {"verdict": "unreadable_document", "message": "..."}

A refusal carries the contract's code, and an allocation that is refused is a
refusal too: a document that needs more memory than a check may use is
unreadable here. Any other error ends the checker without a verdict, which the
API takes for a fault of the deployment, not of the document.

Before it reads, the checker caps its own CPU time and, on Linux, its address
space, so that no document can take more of the host than that. It writes no
core dump, so that a crash leaves no copy of the document: it caps the size of a
core file at 0 and, on Linux, makes its process undumpable.
"""

import argparse
import ctypes
import json
import signal
import sys
from collections.abc import Sequence

from slm_ocr.pipeline.documents import (
    DocumentConfig,
    DocumentError,
    ErrorCode,
    open_document,
)

# The defaults of the API, so that a run by hand is bounded as the API's are.
_CPU_SECONDS = 10
_ADDRESS_SPACE = 2 * 1024**3

# PR_SET_DUMPABLE of <linux/prctl.h>.
_PR_SET_DUMPABLE = 4


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="slm-ocr-check-document",
        description="Judge the document on standard input and write the verdict "
        "as JSON.",
    )
    parser.add_argument(
        "--page-limit",
        type=int,
        default=DocumentConfig().max_pages,
        help="a PDF with more pages is refused (default: %(default)s)",
    )
    parser.add_argument(
        "--cpu-seconds",
        type=int,
        default=_CPU_SECONDS,
        help="the CPU time the check may take (default: %(default)s)",
    )
    parser.add_argument(
        "--address-space",
        type=int,
        default=_ADDRESS_SPACE,
        metavar="BYTES",
        help="the address space the check may use, on Linux (default: %(default)s)",
    )
    return parser


def _make_undumpable() -> None:
    """Have the kernel write no core dump of this process, neither to a file nor
    to the program that ``core_pattern`` may name, which a limit of 0 on the
    size of a core file does not stop."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_DUMPABLE, 0) failed")


def _cap(cpu_seconds: int, address_space: int) -> None:
    """Cap what this process may use, for the rest of its life."""
    if sys.platform == "win32":
        return  # Windows, a development platform only, has none of these limits.
    import resource  # Not there on Windows.

    def lower(kind: int, limit: int, margin: int = 0) -> None:
        """Set the soft limit of ``kind`` to ``limit`` and the hard one
        ``margin`` above it, raising neither over one the process already has."""
        soft, hard = resource.getrlimit(kind)
        if soft != resource.RLIM_INFINITY:
            limit = min(limit, soft)
        above = limit + margin
        if hard != resource.RLIM_INFINITY:
            limit = min(limit, max(hard - margin, 0))
            above = min(limit + margin, hard)
        resource.setrlimit(kind, (limit, above))

    # A crash must not leave the document on disk in a core dump.
    lower(resource.RLIMIT_CORE, 0)
    # The soft limit below the hard one, so that this cap ends the process with
    # SIGXCPU and not with SIGKILL, which is also how an out-of-memory killer
    # ends one: the API puts only the first down to the document. SIGXCPU may
    # have been inherited as ignored.
    signal.signal(signal.SIGXCPU, signal.SIG_DFL)
    lower(resource.RLIMIT_CPU, cpu_seconds, margin=1)
    if sys.platform == "linux":
        _make_undumpable()
        lower(resource.RLIMIT_AS, address_space)  # macOS refuses this cap.


def _judge(config: DocumentConfig) -> dict[str, str | int]:
    try:
        document = open_document(sys.stdin.buffer.read(), config)
    except DocumentError as error:
        return {"verdict": error.code.value, "message": str(error)}
    except MemoryError:
        return {
            "verdict": ErrorCode.UNREADABLE_DOCUMENT.value,
            "message": "the document needs more memory than a check may use",
        }
    return {"verdict": "accepted", "pages": len(document.pages)}


def main(argv: Sequence[str] | None = None) -> None:
    """Run the checker on the command line ``argv``, or the process's own."""
    options = _parser().parse_args(argv)
    _cap(options.cpu_seconds, options.address_space)
    verdict = _judge(DocumentConfig(max_pages=options.page_limit))
    json.dump(verdict, sys.stdout)
