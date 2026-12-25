"""A test program to give a worker as ``WORKER_PARSER`` (C86): a **parse
process** that fails as a marked document says, and is ``slm-ocr-parse-job`` for
any other. No real document that harms the parser is needed.

Each run for a marked document adds the job's ID, a line of its own, to the file
that ``FAULTY_PARSE_JOB_RUNS`` names.
"""

import os
import resource
import signal
import sys
import tempfile
import time
from pathlib import Path

# The documents that are marked: what each does is what it says.
CRASHES = b"fault: the parse process crashes"
NEVER_ENDS = b"fault: the parse process never ends"
KILLS_ITS_WORKER = b"fault: the parse process kills its worker"
RUNS_VARIABLE = "FAULTY_PARSE_JOB_RUNS"


def _option(arguments: list[str], name: str) -> str:
    [value] = [
        argument.removeprefix(f"{name}=")
        for argument in arguments
        if argument.startswith(f"{name}=")
    ]
    return value


def _fail(mark: bytes, worker: int) -> None:
    if mark == CRASHES:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        signal.signal(signal.SIGSEGV, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGSEGV)
    elif mark == KILLS_ITS_WORKER:
        os.kill(worker, signal.SIGKILL)
    else:
        # For as long as its worker lives, which kills it at the time limit; an
        # orphan would outlive the test.
        while os.getppid() == worker:
            time.sleep(0.1)


def main() -> None:
    arguments = sys.argv[1:]
    document = sys.stdin.buffer.read()
    if document in (CRASHES, NEVER_ENDS, KILLS_ITS_WORKER):
        with Path(os.environ[RUNS_VARIABLE]).open("a") as runs:
            runs.write(f"{_option(arguments, '--job-id')}\n")
        _fail(document, int(_option(arguments, "--worker-pid")))
        return
    # The same process from here on, so that the worker's kill and the kernel's
    # reach it. It has read the document, so it gives it back on standard input.
    program = str(Path(sys.executable).with_name("slm-ocr-parse-job"))
    with tempfile.TemporaryFile() as held:
        held.write(document)
        held.seek(0)
        os.dup2(held.fileno(), 0)
        os.execv(program, [program, *arguments])  # noqa: S606 - the project's own


if __name__ == "__main__":
    main()
