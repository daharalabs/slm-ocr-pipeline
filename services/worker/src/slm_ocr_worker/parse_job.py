"""The **parse process**, the ``slm-ocr-parse-job`` command (C72).

It parses nothing yet: that is task 8.3 (``docs/worker.md``). It exits without an
answer.
"""

import sys


def main() -> int:
    print("slm-ocr-parse-job: not built yet, so no document is read", file=sys.stderr)
    return 1
