"""A stand-in for ``slm-ocr-check-document`` that ends as it is told.

The command line is what to do, followed by the options the target gives the
real checker.
"""

import json
import os
import signal
import sys
import time
from pathlib import Path


def _fail(quoted: str) -> None:
    # What a quoted document could hold, made to look like a traceback's lines.
    forged = f'  File "{quoted}", line 1, in {quoted}\n{quoted}: {quoted}'
    try:
        raise KeyError(quoted)
    except KeyError as cause:
        said = f"{quoted}\n{forged}\nTraceback (most recent call last):\n{forged}"
        raise ValueError(said) from cause


def main() -> None:
    how, *arguments = sys.argv[1:]
    if how == "arguments":
        sys.stdin.buffer.read()
        said = json.dumps(arguments)
        print(json.dumps({"verdict": "unreadable_document", "message": said}))
    elif how.startswith("says="):
        sys.stdin.buffer.read()
        sys.stderr.write(how.removeprefix("says="))
    elif how.startswith("raise="):
        # Fails as a checker would that met something no one expected, with a
        # message that quotes what it was reading.
        sys.stdin.buffer.read()
        _fail(how.removeprefix("raise="))
    elif how == "group":
        sys.stdin.buffer.read()
        said = f"{os.getpid()} {os.getpgrp()}"
        print(json.dumps({"verdict": "unreadable_document", "message": said}))
    elif how == "environment":
        sys.stdin.buffer.read()
        names = " ".join(sorted(os.environ))
        print(json.dumps({"verdict": "unreadable_document", "message": names}))
    elif how.startswith("answer="):
        sys.stdin.buffer.read()
        sys.stdout.write(how.removeprefix("answer="))
    elif how.startswith("signal="):
        os.kill(os.getpid(), getattr(signal, how.removeprefix("signal=")))
        time.sleep(30)
    elif how.startswith("exit="):
        sys.exit(int(how.removeprefix("exit=")))
    elif how == "without-reading":
        print(json.dumps({"verdict": "accepted", "pages": 1}))
    elif how.startswith("wait="):
        # Says that it has started, then waits for the file `release`.
        directory = Path(how.removeprefix("wait="))
        (directory / str(os.getpid())).touch()
        sys.stdin.buffer.read()
        while not (directory / "release").exists():
            time.sleep(0.01)
        print(json.dumps({"verdict": "accepted", "pages": 1}))


if __name__ == "__main__":
    main()
