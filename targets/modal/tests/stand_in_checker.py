"""A stand-in for ``slm-ocr-check-document`` that ends as it is told.

The command line is what to do, followed by the options the target gives the
real checker, which are written to standard error for a test to read.
"""

import json
import os
import signal
import sys
import time
from pathlib import Path


def main() -> None:
    how, *arguments = sys.argv[1:]
    sys.stderr.write(json.dumps(arguments))
    if how == "environment":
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
