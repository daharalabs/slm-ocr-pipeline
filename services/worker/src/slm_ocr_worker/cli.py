"""The ``slm-ocr-worker`` command: the worker, from its configuration to the
signal that stops it (``docs/worker.md``)."""

import asyncio
import logging
import os
import signal

from slm_ocr.engine import EngineClient
from slm_ocr_worker import logs
from slm_ocr_worker.config import Config, ConfigError, load_config
from slm_ocr_worker.loop import Stop, Worker, WorkerError
from slm_ocr_worker.parsing import Attempt, NotStarted, Parser
from slm_ocr_worker.store import JobStore

logger = logging.getLogger("slm_ocr_worker")


class _NoParseProcess:
    """Stands where the ``Parser`` that runs the parse process goes, which is
    task 8.3. No job is parsed by it: the first is handed back and the worker
    stops, as with any parse process that cannot be started."""

    async def parse(self, job_id: str, document: bytes) -> Attempt:
        return NotStarted("it is not built yet (task 8.3)")


async def _serve(config: Config, parser: Parser) -> int:
    stop = Stop()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.request)
    engine = config.pipeline.engine
    headers = {name: value.get_secret_value() for name, value in engine.headers.items()}
    async with (
        JobStore(config) as store,
        EngineClient(engine.base_url, engine.model, headers=headers) as client,
    ):
        worker = Worker(config, store, parser, client, stop)
        logger.info("the worker starts", extra={"consumer": worker.consumer})
        try:
            await worker.run()
        except WorkerError as error:
            logger.error("%s", error)
            return 1
    logger.info("the worker stopped")
    return 0


def main(parser: Parser | None = None) -> int:
    logs.configure()
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        logger.error("%s", error)
        return 2
    return asyncio.run(_serve(config, parser or _NoParseProcess()))
