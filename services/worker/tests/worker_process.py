"""``slm-ocr-worker`` with a ``Parser`` of the tests' own, for a test that sends
it signals: each attempt takes ``TEST_ATTEMPT_SECONDS`` and succeeds."""

import asyncio
import os
import sys

from slm_ocr_worker import cli
from slm_ocr_worker.parsing import Attempt, Parsed


class _Slow:
    async def parse(self, job_id: str, document: bytes) -> Attempt:
        await asyncio.sleep(float(os.environ["TEST_ATTEMPT_SECONDS"]))
        return Parsed("succeeded", b"{}")


if __name__ == "__main__":
    sys.exit(cli.main(_Slow()))
