"""The ``slm-ocr-worker`` command.

It checks its configuration and stops: the loop that takes jobs is task 8.2
(``docs/worker.md``).
"""

import logging
import os

from slm_ocr_worker import logs
from slm_ocr_worker.config import ConfigError, load_config

logger = logging.getLogger("slm_ocr_worker")


def main() -> int:
    logs.configure()
    try:
        load_config(os.environ)
    except ConfigError as error:
        logger.error("%s", error)
        return 2
    logger.error("this version of the worker takes no job: its loop is not built")
    return 1
