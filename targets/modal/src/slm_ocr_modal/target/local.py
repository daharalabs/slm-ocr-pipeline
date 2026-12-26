"""Serve the Modal target's application here: ``just serve-modal-local``.

The store is in this process's memory, and the delivery runs the body of
``parse`` in this process, so a document is parsed as on Modal, with the
simulator (``just sim``) as the engine, and nothing of Modal is used (C180). The
target's and the parse's settings are read from the environment, as on Modal.
"""

import argparse
import os
import signal
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import datetime
from types import FrameType

import httpx
import uvicorn

from slm_ocr.pipeline.settings import SettingsError as ParseSettingsError
from slm_ocr_modal.target.delivery import LocalDelivery
from slm_ocr_modal.target.http import create_app
from slm_ocr_modal.target.parse import Limits, parse_body, parse_settings
from slm_ocr_modal.target.settings import Settings, SettingsError
from slm_ocr_modal.target.store import MemoryDictionary, Store
from slm_ocr_worker import logs
from slm_ocr_worker.config import ConfigError

# The engine where none is named: the simulator of ``just sim``, as for
# ``just worker``.
_SIMULATOR = {
    "SLM_OCR_ENGINE_URL": "http://127.0.0.1:18000",
    "SLM_OCR_MODEL": "test/recogniser",
    "SLM_OCR_PROFILE": "glm-ocr",
}
# The hosts an engine may be at here: this machine.
_LOOPBACK = ("127.0.0.1", "::1", "localhost")
# Besides Ctrl-C, what asks the server to stop: ``kill``, a supervisor, and a
# closed terminal (SIGHUP, which Windows lacks).
_STOP_SIGNALS = tuple(
    each for each in signal.Signals if each.name in ("SIGTERM", "SIGHUP")
)


def local_delivery(
    environ: Mapping[str, str],
    store: Store,
    *,
    stop_at: datetime | None = None,
    limits: Limits | None = None,
) -> LocalDelivery:
    """The local delivery of the body of ``parse``, in the environment
    ``environ``, whose engine is the simulator. A setting that cannot be used
    raises here.

    An engine that is not on this machine is refused: a shell that still names a
    real one would otherwise have documents and its headers sent there.
    """
    _, config = parse_settings(environ, simulator=True)
    if httpx.URL(config.pipeline.engine.base_url).host not in _LOOPBACK:
        # The URL is not quoted: it can name a workspace, or hold a password.
        raise ParseSettingsError(
            "SLM_OCR_ENGINE_URL: the engine here is the simulator, on this "
            "machine: 127.0.0.1, ::1 or localhost"
        )

    async def run(job_id: str) -> None:
        async with parse_body(
            environ, store, simulator=True, stop_at=stop_at, limits=limits
        ) as body:
            await body.run(job_id)

    return LocalDelivery(run)


def _stop(number: int, frame: FrameType | None) -> None:
    raise SystemExit(128 + number)


@contextmanager
def _closing(delivery: LocalDelivery) -> Generator[None]:
    """Close ``delivery`` however the server stops, which ends its parse
    processes: each has a process group of its own, and would outlive the server.

    uvicorn shuts down on SIGTERM and then raises the signal again, which by
    default ends the process where it is, with no block left. Here it raises
    ``SystemExit`` instead.
    """
    # One that is ignored, as SIGHUP is under ``nohup``, stays ignored.
    before = {
        each: signal.signal(each, _stop)
        for each in _STOP_SIGNALS
        if signal.getsignal(each) is not signal.SIG_IGN
    }
    try:
        yield
    finally:
        # Closing is not cut short by a second signal.
        before.setdefault(signal.SIGINT, signal.getsignal(signal.SIGINT))
        for each in before:
            signal.signal(each, signal.SIG_IGN)
        try:
            delivery.close()
        finally:
            for each, handler in before.items():
                signal.signal(each, handler)


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18040)
    options = parser.parse_args(arguments)
    try:
        settings = Settings.from_env(os.environ)
    except SettingsError as error:
        parser.error(str(error))

    logs.configure()
    store = Store(MemoryDictionary())
    environ = dict(os.environ)
    environ |= {
        name: value for name, value in _SIMULATOR.items() if not environ.get(name)
    }
    try:
        delivery = local_delivery(environ, store, stop_at=settings.stop_at)
    except (ParseSettingsError, ConfigError) as error:
        parser.error(str(error))
    with _closing(delivery):
        uvicorn.run(
            create_app(store, delivery, settings),
            host=options.host,
            port=options.port,
            # The server's own lines go through the logs as they are configured,
            # and none of a request's line.
            log_config=None,
            access_log=False,
        )


if __name__ == "__main__":
    main()
