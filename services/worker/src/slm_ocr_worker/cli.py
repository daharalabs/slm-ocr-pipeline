"""The ``slm-ocr-worker`` command.

It checks its configuration and its parse process, and stops: the loop that takes
jobs is task 8.2 (``docs/worker.md``).
"""

import asyncio
import logging
import os

from slm_ocr_worker import logs
from slm_ocr_worker.config import ConfigError, load_config
from slm_ocr_worker.parsing import ParserCheckError, ProcessParser

logger = logging.getLogger("slm_ocr_worker")


def main() -> int:
    logs.configure()
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        logger.error("%s", error)
        return 2
    try:
        # Before any job is taken, so that a broken parse process stops the
        # worker and does not use up jobs' attempts (C81).
        asyncio.run(ProcessParser(config).check())
    except ParserCheckError as error:
        logger.error("%s", error)
        return 1
    logger.error("this version of the worker takes no job: its loop is not built")
    return 1
