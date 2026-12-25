"""Time one check of a document as the API pays it: spawn the **checker**, start
Python, import and open. `just image-check-cost` runs this inside the API's
image; it uses the standard library only.

With the image's compiled bytecode, and with none to use, which is what an
image without it would cost, as each process compiles the modules it imports and
on a read-only root file system can keep none
(plans/milestone-07-rust-api.md, "The checker's start-up and memory").
"""

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import sysconfig
import time
from pathlib import Path

DOCUMENT = Path("/measure/one-page.pdf")
RUNS = 50


def _milliseconds(
    command: list[str], document: bytes, environment: dict[str, str], runs: int
) -> list[float]:
    times: list[float] = []
    for run in range(runs + 1):
        start = time.perf_counter()
        ran = subprocess.run(  # noqa: S603 - the image's programs, on arguments from here
            command, input=document, env=environment, capture_output=True, check=True
        )
        taken = (time.perf_counter() - start) * 1000
        if command[0] == "slm-ocr-check-document":
            assert json.loads(ran.stdout)["verdict"] == "accepted", ran.stdout  # noqa: S101
        if run:  # The first warms the file cache.
            times.append(taken)
    return times


def _say(what: str, times: list[float]) -> None:
    p90 = statistics.quantiles(times, n=10)[-1]
    print(f"{what}: median {statistics.median(times):.0f} ms, p90 {p90:.0f} ms")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument(
        "--without-stdlib-bytecode",
        action="store_true",
        help="remove the standard library's bytecode first (needs root)",
    )
    options = parser.parse_args()
    document = DOCUMENT.read_bytes()
    environment = dict(os.environ)
    check = ["slm-ocr-check-document"]
    print(
        f"Python {platform.python_version()} on {platform.machine()}, "
        f"{os.cpu_count()} CPUs, {RUNS} runs each after one to warm the cache"
    )
    if options.without_stdlib_bytecode:
        stdlib = Path(sysconfig.get_path("stdlib"))
        for cache in stdlib.rglob("__pycache__"):
            shutil.rmtree(cache)
        _say(
            "a check, packages compiled and the standard library not",
            _milliseconds(check, document, environment, RUNS),
        )
        return
    _say(
        "python -c pass",
        _milliseconds([sys.executable, "-c", "pass"], document, environment, RUNS),
    )
    _say(
        "a check, with compiled bytecode",
        _milliseconds(check, document, environment, RUNS),
    )
    # A cache directory with nothing in it, where Python then looks for all of
    # its bytecode; with PYTHONDONTWRITEBYTECODE, set in the image, it stays so.
    environment["PYTHONPYCACHEPREFIX"] = "/nonexistent"
    _say(
        "a check, with no compiled bytecode",
        _milliseconds(check, document, environment, RUNS),
    )


if __name__ == "__main__":
    main()
