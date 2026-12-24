"""The ``slm-ocr-worker`` command: the worker, from its configuration to the
signal that stops it (``docs/worker.md``)."""

import asyncio
import logging
import os
import signal
from collections.abc import Awaitable, Callable

from slm_ocr.engine import EngineClient
from slm_ocr_worker import logs
from slm_ocr_worker.config import Config, ConfigError, load_config
from slm_ocr_worker.http import ListenError, listening, routes
from slm_ocr_worker.loop import Stop, Worker, WorkerError
from slm_ocr_worker.metrics import Metrics
from slm_ocr_worker.parsing import Parser, ParserCheckError, ProcessParser
from slm_ocr_worker.store import JobStore

logger = logging.getLogger("slm_ocr_worker")


def _parse_processes(
    config: Config,
) -> tuple[Parser, Callable[[], Awaitable[None]]]:
    """The ``Parser`` that runs each attempt in a parse process, and the check of
    it that the worker makes before it takes a job (C81)."""
    processes = ProcessParser(config)

    async def check() -> None:
        try:
            await processes.check()
        except ParserCheckError as error:
            raise WorkerError(str(error)) from None

    return processes, check


async def _serve(config: Config, parser: Parser | None) -> int:
    check = None
    if parser is None:
        parser, check = _parse_processes(config)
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
        metrics = Metrics()
        worker = Worker(
            config, store, parser, client, stop, check=check, metrics=metrics
        )
        endpoints = routes(worker.not_ready, metrics.exposition)
        try:
            # Listening before a job is read, and until the attempts have ended.
            async with listening(*config.listen_addr, endpoints) as addresses:
                logger.info(
                    "the worker starts",
                    extra={
                        "consumer": worker.consumer,
                        "listening": [f"{host}:{port}" for host, port in addresses],
                    },
                )
                await worker.run()
        except ListenError as error:
            logger.error("WORKER_LISTEN_ADDR: %s", error)
            return 1
        except WorkerError as error:
            logger.error("%s", error)
            return 1
    logger.info("the worker stopped")
    return 0


def main(parser: Parser | None = None) -> int:
    """Run the worker with ``parser``, or, as the command does, with a parse
    process for each attempt."""
    logs.configure()
    try:
        config = load_config(os.environ)
    except ConfigError as error:
        logger.error("%s", error)
        return 2
    return asyncio.run(_serve(config, parser))
